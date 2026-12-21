"""4 eksenli sınıflandırıcı değerlendirmesi — ÜRETİM yolu üzerinden.

Referans setini (duygu, skor bandı, kategori, deneyim) gerçek üretim
sınıflandırıcısıyla (gerçek kimlik + taksonomi payload'ı + parse)
koşturur; her prompt/model değişikliği canlıya çıkmadan önce burada
puanlanır. api konteyneri içinde çalışır:

    docker exec imga-prod-api python /tmp/eval_classifier.py \
        /tmp/gold4.csv [--prompt-file /tmp/aday_prompt.txt] [--tenant "Navlungo Test"]

Çıktı: eksen bazında doğruluk + karışıklık + /tmp/eval4_out.csv.
2026-08-10 hedef çalışması — kalıcı regresyon kapısı.

2026-09-02 (corrections-quality dalgası, scout item 2 — RC5) —
``--with-corrections`` bayrağı: tenant'ın kayıtlı düzeltmelerini
(``CorrectionStore.recent_examples``) prompt'a few-shot olarak
enjekte eder, üretim yolunun (batch_analyzer._few_shot_for_chunk /
tenant_analyze) yaptığının AYNISI. ÖNEMLİ SINIR: bu mod yalnız
"en-güncel N" katmanını (``recent_examples``) ölçer — gold satırları
hiçbir zaman embed edilmez, bu yüzden anlamsal-en-yakın
(``nearest_corrections``) ve anlamsal-doğrudan-override
(``semantic_override_lookup``) katmanlarının etkisini ÖLÇMEZ. Bu
bayrağın sonucunu "RAG'ın tamamı işe yarıyor/yaramıyor" diye okumayın
— yalnız "geçmiş insan kararlarını örnek göstermek prompt'u
iyileştiriyor mu" sorusuna cevap verir. gold4-500 hiçbir düzeltmeden
doğmadığı için (bağımsız örneklem) anlamsal katmanların gerçek
etkisini ölçmek ayrı bir "düzeltme-genelleme" referans seti ister
(bkz. docs/analysis/2026-09-02-duygu-kategori-iyilestirme-analizi.md).
"""

from __future__ import annotations

import argparse
import asyncio
import csv
from collections import Counter

SC_BANDS: tuple[tuple[float, float, str], ...] = (
    (-1.01, -0.65, "guclu_neg"),
    (-0.65, -0.35, "orta_neg"),
    (-0.35, -0.07, "hafif_neg"),
    (-0.07, 0.07, "notr"),
    (0.07, 0.35, "hafif_poz"),
    (0.35, 0.65, "orta_poz"),
    (0.65, 1.01, "guclu_poz"),
)


def band_of(score: float) -> str:
    for lo, hi, name in SC_BANDS:
        if lo <= score < hi:
            return name
    return "guclu_poz"


def band_distance(a: str, b: str) -> int:
    order = [name for _, _, name in SC_BANDS]
    return abs(order.index(a) - order.index(b))


async def main() -> None:
    from imga_core.categories.taxonomy import (
        CATEGORY_DESCRIPTIONS_TR,
        GLOBAL_CATEGORY_CODES,
    )
    from imga_core.llm.prompts import build_tenant_context, tenant_context_rule
    from imga_core.llm.unified_classifier import FewShotExample, GeminiUnifiedEngine
    from imga_db import create_engine, create_session_factory
    from imga_db.session import set_current_tenant
    from sqlalchemy import text as sql_text

    from imga_api.services.correction_store import load_correction_store
    from imga_api.services.data_quality import classification_quality_flag
    from imga_api.services.llm_credentials import load_active_llm_keys
    from imga_api.services.llm_provider_factory import resolve_model_name
    from imga_api.workers.batch_analyzer import _load_taxonomy_payload

    ap = argparse.ArgumentParser()
    ap.add_argument("gold_csv")
    ap.add_argument("--prompt-file", default=None)
    ap.add_argument("--tenant", default="Navlungo Test")
    ap.add_argument("--out", default="/tmp/eval4_out.csv")
    # Model benchmark'lari icin: kurumun kayitli kimligindeki anahtar
    # kullanilir ama model kimligi buradan ezilebilir (ayni saglayici).
    ap.add_argument("--model", default=None)
    # Muhakemeli modeller (ör. Qwen) buyuk partilerde 240s zaman
    # asimina takiliyor — parti kucultme imkani. Dar rate-limit'li
    # saglayicilar icin esz. dusurme.
    ap.add_argument("--call-batch-size", type=int, default=None)
    ap.add_argument("--concurrency", type=int, default=4)
    # 2026-09-02 (scout item 2, RC5) — tenant'in kayitli duzeltmelerini
    # (en-guncel N) few-shot olarak enjekte eder; uretim yolunun
    # kullandigi ayni CorrectionStore.recent_examples'i okur. Bkz. modul
    # docstring'indeki sinir: yalnizca bu katmani olcer, anlamsal
    # RAG katmanlarini degil.
    ap.add_argument("--with-corrections", action="store_true")
    args = ap.parse_args()

    rows = list(csv.DictReader(open(args.gold_csv, encoding="utf-8")))
    print(f"referans: {len(rows)} satir", flush=True)

    system_prompt: str | None = None
    if args.prompt_file:
        system_prompt = open(args.prompt_file, encoding="utf-8").read()
        print(f"aday prompt: {args.prompt_file} ({len(system_prompt)} kr)", flush=True)

    engine = create_engine("admin")
    factory = create_session_factory(engine)
    async with factory() as session:
        tid, name, description = (
            await session.execute(
                sql_text(
                    "SELECT id, name, business_description FROM tenants WHERE name = :n"
                ),
                {"n": args.tenant},
            )
        ).one()
        tenant_context = build_tenant_context(name, description)
        await set_current_tenant(session, tid)
        selection = await load_active_llm_keys(session, tid)
        snapshot = await _load_taxonomy_payload(session, tid)
        few_shot: tuple[FewShotExample, ...] = ()
        if args.with_corrections:
            store = await load_correction_store(session, tid)
            few_shot = tuple(
                FewShotExample(
                    text=e.text,
                    sentiment_label=e.sentiment_label,
                    category=e.category,
                    reason=e.reason,
                )
                for e in store.recent_examples
            )
    await engine.dispose()
    assert selection is not None, "aktif LLM kimligi yok"
    if args.with_corrections:
        print(
            f"few-shot: {len(few_shot)} ornek yuklendi (yalniz en-guncel katman, "
            f"anlamsal RAG katmanlari bu modda olculmuyor)",
            flush=True,
        )

    model = args.model or resolve_model_name(selection.provider, selection.model)
    print(f"model: {selection.provider}/{model}", flush=True)
    diger_codes = {code for code, _ in snapshot.perspective_options.get("diger", [])}
    context_used = tenant_context_rule(tenant_context, diger_codes) is not None
    print(
        f"Kurum bağlamı: {'kullanıldı' if context_used else 'kullanılmadı'}", flush=True
    )

    engine_kwargs: dict[str, object] = {}
    if args.call_batch_size:
        engine_kwargs["call_batch_size"] = args.call_batch_size
    ue = GeminiUnifiedEngine(
        selection.keys,
        model_name=model,
        concurrency=args.concurrency,
        provider=selection.provider,
        system_prompt=system_prompt,
        tenant_context=tenant_context,
        **engine_kwargs,  # type: ignore[arg-type]
    )
    preds, stats = await ue.classify_unified_batch_async(
        [r["text"] for r in rows],
        available_categories=list(GLOBAL_CATEGORY_CODES),
        few_shot=few_shot,
        perspective_options=snapshot.perspective_options,
        category_descriptions=CATEGORY_DESCRIPTIONS_TR,
    )

    s_hit = c_hit = e_hit = e_total = band_exact = band_adjacent = 0
    belirsiz = diger = employees = genuine_questions = off_topic = 0
    diger_subcategories: Counter[str] = Counter()
    s_conf: Counter[tuple[str, str]] = Counter()
    with open(args.out, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "id",
                "gold_s",
                "pred_s",
                "gold_sc",
                "pred_sc",
                "gold_c",
                "pred_c",
                "gold_e",
                "pred_e",
                "pred_w",
                "pred_q",
            ]
        )
        for r, p in zip(rows, preds):
            gs, gc = r["s"], r["c"]
            ge = (r.get("e") or "").strip()
            gsc = float(r["sc"])
            pe = getattr(p, "experience_type", None) or ""
            s_conf[(gs, p.sentiment_label)] += 1
            s_hit += p.sentiment_label == gs
            c_hit += p.category == gc
            if p.category == "belirsiz":
                belirsiz += 1
            if p.category == "diger":
                diger += 1
                diger_subcategories[p.perspective_code or "(yok)"] += 1
                flag = classification_quality_flag(
                    p.category, p.perspective_code, p.employee_voice
                )
                off_topic += flag == "off_topic"
            employees += p.employee_voice is True
            genuine_questions += p.genuine_question is True
            d = band_distance(band_of(gsc), band_of(p.sentiment_score))
            band_exact += d == 0
            band_adjacent += d <= 1
            if ge:
                e_total += 1
                e_hit += pe == ge
            w.writerow(
                [
                    r["id"],
                    gs,
                    p.sentiment_label,
                    f"{gsc:.2f}",
                    f"{p.sentiment_score:.2f}",
                    gc,
                    p.category,
                    ge,
                    pe,
                    {True: "1", False: "0"}.get(p.employee_voice, ""),
                    {True: "1", False: "0"}.get(p.genuine_question, ""),
                ]
            )

    n = len(rows)
    print(f"DUYGU     : {s_hit}/{n} = {s_hit / n:.3f}", flush=True)
    print(
        f"SKOR BANDI: ayni={band_exact / n:.3f} komsu-dahil={band_adjacent / n:.3f}",
        flush=True,
    )
    print(
        f"KATEGORI  : {c_hit}/{n} = {c_hit / n:.3f} "
        f"(belirsiz orani {belirsiz / n:.3f})",
        flush=True,
    )
    print(f"DIGER     : {diger}/{n} = {diger / n:.3f}", flush=True)
    print(f"OFF_TOPIC : {off_topic}/{n} = {off_topic / n:.3f}", flush=True)
    print("DIGER alt kategorileri:", flush=True)
    for code, count in diger_subcategories.most_common():
        print(f"  {code}: {count}/{diger} = {count / diger:.3f}", flush=True)
    print(f"CALISAN   : {employees}/{n} = {employees / n:.3f}", flush=True)
    print(
        f"GERCEK SORU: {genuine_questions}/{n} = {genuine_questions / n:.3f}",
        flush=True,
    )
    if e_total:
        print(f"DENEYIM   : {e_hit}/{e_total} = {e_hit / e_total:.3f}", flush=True)
    else:
        print("DENEYIM   : referans yok / model e uretmiyor", flush=True)
    print("duygu karisikligi (gold -> pred):", flush=True)
    for (g, p_), cnt in sorted(s_conf.items()):
        print(f"  {g:8s} -> {p_:8s}: {cnt}", flush=True)
    print(
        f"calls={stats.calls} in={stats.input_tokens} out={stats.output_tokens}",
        flush=True,
    )
    print("EVAL4_OK", flush=True)


asyncio.run(main())
