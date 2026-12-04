"""BERT batching and prediction order with an offline pipeline."""

from collections.abc import Iterator
from unittest.mock import Mock, patch

import pytest

from imga_core.analyzers.base import AnalyzerPrediction
from imga_core.analyzers.bert import BertSentimentAnalyzer
from imga_core.config import LABEL_NEGATIVE, LABEL_POSITIVE


def _classify(texts: list[str], **kwargs: object) -> list[dict[str, str | float]]:
    return [
        {"label": "negative" if text.startswith("-") else "positive", "score": position / 100}
        for position, text in enumerate(texts, start=1)
    ]


@pytest.fixture
def pipeline() -> Iterator[Mock]:
    runner = Mock(side_effect=_classify)
    with patch("imga_core.analyzers.bert.hf_pipeline", return_value=runner):
        yield runner


def test_predictions_follow_input_order(pipeline: Mock) -> None:
    predictions = BertSentimentAnalyzer().analyze_batch(["pear", "-plum", "x", "-no"])

    assert predictions == [
        AnalyzerPrediction(LABEL_POSITIVE, 0.03),
        AnalyzerPrediction(LABEL_NEGATIVE, -0.04),
        AnalyzerPrediction(LABEL_POSITIVE, 0.01),
        AnalyzerPrediction(LABEL_NEGATIVE, -0.02),
    ]


def test_pipeline_receives_one_sorted_call_with_defaults(pipeline: Mock) -> None:
    texts = ["x" * length for length in range(18, 0, -1)]
    BertSentimentAnalyzer().analyze_batch(texts)

    pipeline.assert_called_once_with(list(reversed(texts)), batch_size=16, truncation=True)


def test_custom_batch_size_reaches_pipeline(pipeline: Mock) -> None:
    BertSentimentAnalyzer(batch_size=3).analyze_batch(["ok"])

    pipeline.assert_called_once_with(["ok"], batch_size=3, truncation=True)


def test_equal_lengths_are_stable_and_duplicates_are_preserved(pipeline: Mock) -> None:
    predictions = BertSentimentAnalyzer().analyze_batch(["pear", "go", "-fig", "go", "kiwi", "a"])

    pipeline.assert_called_once_with(
        ["a", "go", "go", "pear", "-fig", "kiwi"], batch_size=16, truncation=True
    )
    assert predictions == [
        AnalyzerPrediction(LABEL_POSITIVE, 0.04),
        AnalyzerPrediction(LABEL_POSITIVE, 0.02),
        AnalyzerPrediction(LABEL_NEGATIVE, -0.05),
        AnalyzerPrediction(LABEL_POSITIVE, 0.03),
        AnalyzerPrediction(LABEL_POSITIVE, 0.06),
        AnalyzerPrediction(LABEL_POSITIVE, 0.01),
    ]


def test_empty_batch_never_loads_pipeline() -> None:
    with patch("imga_core.analyzers.bert.hf_pipeline") as factory:
        assert BertSentimentAnalyzer().analyze_batch([]) == []
        factory.assert_not_called()


def test_invalid_entries_keep_their_positions(pipeline: Mock) -> None:
    texts: list[str] = ["-long", None, "ok", "", 7, "  "]  # type: ignore[list-item]
    predictions = BertSentimentAnalyzer().analyze_batch(texts)

    pipeline.assert_called_once_with(
        [" ", " ", " ", "ok", "  ", "-long"], batch_size=16, truncation=True
    )
    assert predictions == [
        AnalyzerPrediction(LABEL_NEGATIVE, -0.06),
        AnalyzerPrediction(LABEL_POSITIVE, 0.01),
        AnalyzerPrediction(LABEL_POSITIVE, 0.04),
        AnalyzerPrediction(LABEL_POSITIVE, 0.02),
        AnalyzerPrediction(LABEL_POSITIVE, 0.03),
        AnalyzerPrediction(LABEL_POSITIVE, 0.05),
    ]


@pytest.mark.parametrize("mutation", ["remove", "append"])
def test_predictions_use_input_snapshot(pipeline: Mock, mutation: str) -> None:
    caller_texts = ["pear", "x", "-no"]

    def mutate_and_classify(
        sorted_texts: list[str], **kwargs: object
    ) -> list[dict[str, str | float]]:
        if mutation == "remove":
            caller_texts.pop()
        else:
            caller_texts.append("new")
        return _classify(sorted_texts, **kwargs)

    pipeline.side_effect = mutate_and_classify
    predictions = BertSentimentAnalyzer().analyze_batch(caller_texts)

    assert predictions == [
        AnalyzerPrediction(LABEL_POSITIVE, 0.03),
        AnalyzerPrediction(LABEL_POSITIVE, 0.01),
        AnalyzerPrediction(LABEL_NEGATIVE, -0.02),
    ]
