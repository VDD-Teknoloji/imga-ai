from imga_api.services.trial_analysis_service import _pick_mixed_samples
from imga_core.models import AnalysisResult, CategoryClassification


def test_samples_prefer_category_then_length_and_preserve_ties() -> None:
    reviews = [
        ("u" * 39, None),
        ("v" * 40, "belirsiz"),
        ("a" * 39, "kargo"),
        ("b" * 301, "destek"),
        ("c" * 40, "kargo"),
        ("d" * 300, "kargo"),
    ]
    results = [
        AnalysisResult(
            text=text,
            sentiment_label="NEGATIF",
            sentiment_score=-1,
            categorization=(
                CategoryClassification(primary=code, primary_confidence=1)
                if code is not None
                else None
            ),
        )
        for text, code in reviews
    ]
    results.extend(
        [
            AnalysisResult(text="İyi", sentiment_label="POZITIF", sentiment_score=1),
            AnalysisResult(text="Normal", sentiment_label="NÖTR", sentiment_score=0),
        ]
    )

    expected = ["c" * 40, "İyi", "Normal", "d" * 300, "a" * 39, "b" * 300, "v" * 40, "u" * 39]
    assert [s["text"] for s in _pick_mixed_samples(results, 5)] == expected[:5]
    assert [s["text"] for s in _pick_mixed_samples(results, 10)] == expected
