"""Compare question detection before and after confirmation in the API container.

    python scripts/eval_questions.py gold.csv --tenant "Kurum" --out results.csv

Runs the tenant's production batch pipeline once, including its usual few-shot
selection. Both scores use the same main predictions. No reviews are stored.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import logging
import os
from collections import Counter, defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from imga_core.models import AnalysisResult
    from imga_core.questions import QuestionDecision


class Sample(NamedTuple):
    id: str
    text: str
    gold: bool
    borderline: bool


class Result(NamedTuple):
    id: str
    gold: bool
    borderline: bool
    candidate: bool
    q_main: bool | None
    g_second: bool | None
    old_question: bool
    new_question: bool


def read_samples(path: Path) -> list[Sample]:
    samples = []
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        reader.fieldnames = [name.strip() for name in reader.fieldnames or ()]
        if not set(Sample._fields).issubset(reader.fieldnames):
            raise SystemExit("Expected columns id, text, gold, borderline")
        for row in reader:
            gold = (row["gold"] or "").strip()
            borderline = (row["borderline"] or "").strip()
            if gold not in ("0", "1") or borderline not in ("0", "1"):
                raise SystemExit(
                    f"Expected 0 or 1 for gold and borderline on line {reader.line_num}"
                )
            if not row["id"] or row["text"] is None:
                raise SystemExit(f"Missing id or text on line {reader.line_num}")
            samples.append(
                Sample(row["id"], row["text"], gold == "1", borderline == "1")
            )
    return samples


def score(
    sample: Sample, analysis: AnalysisResult, decision: QuestionDecision
) -> Result:
    from imga_api.services.data_quality import detect_content_type, review_content_type

    old = detect_content_type(
        analysis.text,
        genuine_question=decision.q_main,
        analysis_profile=analysis.analysis_profile,
    )
    return Result(
        sample.id,
        sample.gold,
        sample.borderline,
        decision.candidate,
        decision.q_main,
        decision.g_second,
        old == "question",
        review_content_type(analysis) == "question",
    )


async def evaluate(
    samples: list[Sample], tenant: str
) -> tuple[list[Result], Counter[str]]:
    from cachetools import TTLCache
    from imga_db.models import Tenant
    from sqlalchemy import select

    from imga_api.dependencies import build_pipeline
    from imga_api.settings import Settings
    from imga_api.workers.batch_analyzer import (
        _build_unified_context,
        _few_shot_for_chunk,
        build_worker_context,
    )

    settings = Settings.from_env()
    context = await build_worker_context(
        pipeline=build_pipeline(settings),
        tenant_config_cache=TTLCache(maxsize=1000, ttl=300),
        settings=settings.batch,
    )
    results: list[Result] = []
    totals: Counter[str] = Counter()
    try:
        async with context.admin_session_factory() as session:
            query = select(Tenant.id).where(
                Tenant.name == tenant, Tenant.deleted_at.is_(None)
            )
            tenant_id = (await session.execute(query)).scalar_one()
        unified = await _build_unified_context(tenant_id, context)
        if unified is None:
            raise SystemExit(
                "Unified classification unavailable. Check credentials and settings."
            )
        size = max(1, settings.batch.chunk_size)
        for offset in range(0, len(samples), size):
            chunk = samples[offset : offset + size]
            texts = [row.text for row in chunk]
            examples, _ = await _few_shot_for_chunk(unified, texts, context, tenant_id)
            stats: dict[str, int] = {}
            decisions: list[QuestionDecision] = []
            analyses = await context.pipeline.analyze_batch_unified_async(
                texts,
                engine=unified.engine,
                available_categories=unified.available_categories,
                few_shot=examples,
                perspective_options=unified.perspective_options,
                category_descriptions=unified.category_descriptions,
                stats_sink=stats,
                question_sink=decisions,
            )
            totals.update(stats)
            results.extend(
                score(row, analysis, decision)
                for row, analysis, decision in zip(
                    chunk, analyses, decisions, strict=True
                )
            )
    finally:
        await context.dispose()
    return results, totals


def print_metrics(group: str, rows: list[Result]) -> None:
    positives = sum(row.gold for row in rows)
    for label, predictions in (
        ("old", [row.old_question for row in rows]),
        ("new", [row.new_question for row in rows]),
    ):
        tp = sum(row.gold and pred for row, pred in zip(rows, predictions, strict=True))
        fp = sum(predictions) - tp
        fn = positives - tp
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / positives if positives else 0.0
        print(
            f"{group} {label} n={len(rows)} TP={tp} FP={fp} FN={fn} "
            f"precision={precision:.3f} recall={recall:.3f}"
        )


def report(rows: list[Result], stats: Counter[str]) -> None:
    clear = [row for row in rows if not row.borderline]
    print_metrics("clear", clear)
    groups: dict[str, list[Result]] = defaultdict(list)
    for row in clear:
        groups[row.id.partition("-")[0]].append(row)
    for prefix, group in sorted(groups.items()):
        print_metrics(f"clear prefix={prefix}", group)
    borderline = [row for row in rows if row.borderline]
    print(
        f"borderline n={len(borderline)} "
        f"old={sum(row.old_question for row in borderline)} "
        f"new={sum(row.new_question for row in borderline)}"
    )
    calls = stats["question_calls"]
    failed = stats["question_failed_calls"]
    inputs = stats["question_input_tokens"]
    outputs = stats["question_output_tokens"]
    print(
        f"second pass candidates={stats['question_candidates']} "
        f"calls={calls} failed_calls={failed} attempts={calls + failed} "
        f"input_tokens={inputs} output_tokens={outputs} tokens={inputs + outputs}"
    )


def write_results(path: Path, rows: list[Result]) -> None:
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(Result._fields)
        for row in rows:
            writer.writerow(
                int(cell) if isinstance(cell, bool) else cell for cell in row
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--out", type=Path, default=Path("/tmp/eval_questions_out.csv"))
    args = parser.parse_args()
    if args.csv.resolve() == args.out.resolve():
        parser.error("Choose an output file different from the input CSV")

    # Provider errors and retry logs can contain excerpts of the original messages.
    logging.disable(logging.CRITICAL)
    os.environ["IMGA_QUESTION_CONFIRM"] = "true"
    try:
        rows, stats = asyncio.run(evaluate(read_samples(args.csv), args.tenant))
    except Exception as exc:
        raise SystemExit(f"Evaluation failed ({type(exc).__name__})") from None
    write_results(args.out, rows)
    report(rows, stats)


if __name__ == "__main__":
    main()
