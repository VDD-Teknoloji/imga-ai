"use client";

// WS4 (2026-08-18) — /compare sayfası: iki bağımsız dönemi
// karşılaştırır (GET /tenants/me/analytics/period-comparison).
//
// URL state Path B (?a_from,a_to,b_from,b_to — YYYY-MM-DD, dördü de
// zorunlu; bkz. docs/agent-rules/url-state-patterns.md). Varsayılan:
// A = önceki ay, B = bu ay — URL boşken; ilk preset/serbest-aralık
// etkileşiminde URL materialize olur (bare /compare F5'te temiz kalır).
//
// Ay gezginindeki "şu an gezilen ay" cursor'ı URL'e YAZILMAZ — kullanıcı
// "Uygula"ya basana kadar taahhüt edilmemiş bir taslak (url-state-
// patterns.md'nin "Form draft input'ları" istisnası ile aynı kategori).

import { ChevronLeft, ChevronRight } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState } from "react";
import { Cell, Pie, PieChart, ResponsiveContainer } from "recharts";

import {
  Table,
  TableHeader,
  TableRow,
  TableHead,
  TableBody,
  TableCell,
} from "@/components/ui/table";
import {
  categoryShare,
  compareMetric,
  periodName,
  rankChanges,
  type Metric,
} from "@/lib/period-comparison";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { DateField } from "@/components/ui/date-field";
import { useCategories } from "@/hooks/use-categories";
import {
  type DateRange,
  type PeriodComparisonResponse,
  isComparisonRangeValid,
  monthRange,
  monthRangeFor,
  usePeriodComparison,
  weekRange,
} from "@/hooks/use-period-comparison";
import { useTranslation } from "@/lib/i18n/use-translation";

const SENTIMENT_ORDER = ["NEGATIF", "NÖTR", "POZITIF"] as const;
// 2026-09-01 — globals.css'teki --sentiment-negative/-neutral/-positive
// token'larına işaret eder (bkz. insights/page.tsx'teki SENTIMENT_COLOURS
// ve operations-tab.tsx'teki OPS_SENTIMENT_COLOURS — üçü de artık aynı
// token'ları kullanıyor, ayrı hex kopyası yok).
const SENTIMENT_COLOURS: Record<string, string> = {
  NEGATIF: "var(--sentiment-negative)",
  NÖTR: "var(--sentiment-neutral)",
  POZITIF: "var(--sentiment-positive)",
};

const EXPERIENCE_BUCKET_KEYS = ["dijital", "operasyonel", "atanmamis"] as const;

function defaultA(): DateRange {
  return monthRange(-1);
}
function defaultB(): DateRange {
  return monthRange(0);
}

// Sprint 8.3.4 round-2 pattern — Suspense wrapper zorunlu, useSearchParams
// Next.js 16'da bunu bekliyor (aksi halde hidration race).
export default function ComparePage() {
  return (
    <Suspense fallback={<PageSkeleton />}>
      <CompareContent />
    </Suspense>
  );
}

function PageSkeleton() {
  const { t } = useTranslation();
  return (
    <main className="mx-auto w-full max-w-6xl min-w-0 space-y-6 px-4 py-6 wrap-anywhere md:px-8 md:py-10">
      <header className="space-y-1.5">
        <h1 className="text-2xl font-semibold tracking-tight md:text-3xl">
          {t("compare.page.title")}
        </h1>
        <p className="text-muted-foreground text-sm">{t("common.loading")}</p>
      </header>
    </main>
  );
}

function CompareContent() {
  const { t, locale } = useTranslation();
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();

  const [aFrom, setAFromState] = useState<string>(
    () => searchParams.get("a_from") ?? defaultA().from,
  );
  const [aTo, setAToState] = useState<string>(() => searchParams.get("a_to") ?? defaultA().to);
  const [bFrom, setBFromState] = useState<string>(
    () => searchParams.get("b_from") ?? defaultB().from,
  );
  const [bTo, setBToState] = useState<string>(() => searchParams.get("b_to") ?? defaultB().to);

  // Path B mirror — URL → state senkronizasyonu (back/forward, deep
  // link, F5 hidration). Aynı varsayımlar her iki tarafta da (lazy
  // init + effect) kullanılıyor ki F5 sonrası davranış tutarlı olsun.
  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    const urlAFrom = searchParams.get("a_from") ?? defaultA().from;
    setAFromState((prev) => (prev === urlAFrom ? prev : urlAFrom));
    const urlATo = searchParams.get("a_to") ?? defaultA().to;
    setAToState((prev) => (prev === urlATo ? prev : urlATo));
    const urlBFrom = searchParams.get("b_from") ?? defaultB().from;
    setBFromState((prev) => (prev === urlBFrom ? prev : urlBFrom));
    const urlBTo = searchParams.get("b_to") ?? defaultB().to;
    setBToState((prev) => (prev === urlBTo ? prev : urlBTo));
    // INTENT: URL kaynak-of-truth; back/forward + deep-link navigasyonu
    // burada local state'e yansır (Path B pattern, url-state-patterns.md).
  }, [searchParams]);
  /* eslint-enable react-hooks/set-state-in-effect */

  function pushParams(updates: Record<string, string | null>) {
    const params = new URLSearchParams(searchParams.toString());
    for (const [k, v] of Object.entries(updates)) {
      if (v === null || v === "") params.delete(k);
      else params.set(k, v);
    }
    const qs = params.toString();
    router.push(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  }

  function setBothPeriods(a: DateRange, b: DateRange) {
    setAFromState(a.from);
    setAToState(a.to);
    setBFromState(b.from);
    setBToState(b.to);
    pushParams({ a_from: a.from, a_to: a.to, b_from: b.from, b_to: b.to });
  }
  const params = useMemo(() => ({ aFrom, aTo, bFrom, bTo }), [aFrom, aTo, bFrom, bTo]);
  const rangeValid = isComparisonRangeValid(params);
  const comparison = usePeriodComparison(params);

  const categories = useCategories();
  const categoryLabelMap = useMemo(() => {
    const m = new Map<string, string>();
    for (const c of categories.data ?? [])
      m.set(c.code, locale === "en" ? (c.label_en ?? c.label_tr) : c.label_tr);
    return m;
  }, [categories.data, locale]);

  const data = comparison.data;
  const firstName = periodName(
    data?.period_a.date_from ?? aFrom,
    data?.period_a.date_to ?? aTo,
    locale,
  );
  const secondName = periodName(
    data?.period_b.date_from ?? bFrom,
    data?.period_b.date_to ?? bTo,
    locale,
  );

  return (
    <main className="mx-auto w-full max-w-6xl min-w-0 space-y-6 px-4 py-6 wrap-anywhere md:px-8 md:py-10">
      <header className="space-y-1.5">
        <h1 className="text-2xl font-semibold tracking-tight md:text-3xl">
          {t("compare.page.title")}
        </h1>
        <p className="text-muted-foreground text-sm">{t("compare.page.subtitle")}</p>
      </header>

      <PairPresets onSelect={setBothPeriods} />

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <PeriodPickerGroup
          groupLabel={firstName || t("compare.custom.label")}
          from={aFrom}
          to={aTo}
          onPreset={(range) => setBothPeriods(range, { from: bFrom, to: bTo })}
        />
        <PeriodPickerGroup
          groupLabel={secondName || t("compare.custom.label")}
          from={bFrom}
          to={bTo}
          onPreset={(range) => setBothPeriods({ from: aFrom, to: aTo }, range)}
        />
      </div>

      {!rangeValid && (
        <div className="bg-muted/40 border-border rounded-2xl border px-4 py-2.5 text-xs">
          <span className="text-muted-foreground">{t("compare.state.incompleteRange")}</span>
        </div>
      )}

      {rangeValid && comparison.error && (
        <Card>
          <CardContent className="p-6 text-sm">
            <p className="text-destructive">
              {t("compare.state.loadError", {
                message: comparison.error.message,
              })}
            </p>
          </CardContent>
        </Card>
      )}

      {rangeValid && !comparison.error && (comparison.isLoading || !comparison.data) && (
        <Card>
          <CardContent className="text-muted-foreground p-6 text-sm">
            {t("compare.state.loading")}
          </CardContent>
        </Card>
      )}

      {rangeValid && data && (
        <CompareResults
          data={data}
          names={[firstName, secondName]}
          categoryLabelMap={categoryLabelMap}
        />
      )}
    </main>
  );
}

// --- dönem seçim UI --------------------------------------------------

function PairPresets({ onSelect }: { onSelect: (a: DateRange, b: DateRange) => void }) {
  const { t } = useTranslation();
  return (
    <div
      className="flex flex-wrap items-center gap-2"
      role="group"
      aria-label={t("compare.pair.label")}
    >
      <span className="text-muted-foreground text-sm font-medium">{t("compare.pair.label")}</span>
      <Button variant="outline" size="sm" onClick={() => onSelect(monthRange(-1), monthRange(0))}>
        {t("compare.pair.lastMonthVsThisMonth")}
      </Button>
      <Button variant="outline" size="sm" onClick={() => onSelect(weekRange(-1), weekRange(0))}>
        {t("compare.pair.lastWeekVsThisWeek")}
      </Button>
    </div>
  );
}

function PeriodPickerGroup({
  groupLabel,
  from,
  to,
  onPreset,
}: {
  groupLabel: string;
  from: string;
  to: string;
  onPreset: (range: DateRange) => void;
}) {
  const { t, locale } = useTranslation();
  const now = new Date();
  // Ay gezgini kendi taslak cursor'ını taşır (bkz. dosya başı notu) —
  // URL'e yazılmaz, yalnız "Uygula" tıklanınca onPreset ile taahhüt edilir.
  const [navYear, setNavYear] = useState<number>(
    () => Number(from.slice(0, 4)) || now.getFullYear(),
  );
  const [navMonth, setNavMonth] = useState<number>(
    () => Number(from.slice(5, 7)) || now.getMonth() + 1,
  );

  function stepMonth(delta: number) {
    let m = navMonth + delta;
    let y = navYear;
    if (m < 1) {
      m = 12;
      y -= 1;
    } else if (m > 12) {
      m = 1;
      y += 1;
    }
    setNavMonth(m);
    setNavYear(y);
  }

  const navRange = monthRangeFor(navYear, navMonth);
  return (
    <Card
      role="group"
      aria-label={t("compare.group.aria", { period: groupLabel })}
      className="min-w-0"
    >
      <CardContent className="space-y-4">
        <h2 className="text-lg font-semibold">{groupLabel}</h2>

        <div className="flex flex-wrap gap-1.5">
          <Button variant="outline" size="sm" onClick={() => onPreset(monthRange(0))}>
            {t("compare.preset.thisMonth")}
          </Button>
          <Button variant="outline" size="sm" onClick={() => onPreset(monthRange(-1))}>
            {t("compare.preset.lastMonth")}
          </Button>
          <Button variant="outline" size="sm" onClick={() => onPreset(weekRange(0))}>
            {t("compare.preset.thisWeek")}
          </Button>
          <Button variant="outline" size="sm" onClick={() => onPreset(weekRange(-1))}>
            {t("compare.preset.lastWeek")}
          </Button>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={t("compare.monthNav.prevAria", { period: groupLabel })}
            onClick={() => stepMonth(-1)}
          >
            <ChevronLeft className="size-4" aria-hidden />
          </Button>
          <span className="min-w-[7rem] text-center text-sm font-medium tabular-nums">
            {periodName(navRange.from, navRange.to, locale)}
          </span>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={t("compare.monthNav.nextAria", { period: groupLabel })}
            onClick={() => stepMonth(1)}
          >
            <ChevronRight className="size-4" aria-hidden />
          </Button>
          <Button type="button" variant="secondary" size="sm" onClick={() => onPreset(navRange)}>
            {t("compare.monthNav.apply")}
          </Button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span className="text-muted-foreground w-full text-xs font-medium">
            {t("compare.custom.label")}
          </span>
          <DateField
            value={from}
            max={to || undefined}
            aria-label={t("compare.custom.fromAria", { period: groupLabel })}
            onChange={(e) => onPreset({ from: e.target.value, to })}
          />

          <DateField
            value={to}
            min={from || undefined}
            aria-label={t("compare.custom.toAria", { period: groupLabel })}
            onChange={(e) => onPreset({ from, to: e.target.value })}
          />
        </div>
      </CardContent>
    </Card>
  );
}

const METRICS: Metric[] = ["total", "average", "negative", "nps"];

function CompareResults({
  data,
  names,
  categoryLabelMap,
}: {
  data: PeriodComparisonResponse;
  names: [string, string];
  categoryLabelMap: Map<string, string>;
}) {
  const { t, locale } = useTranslation();
  const { period_a: first, period_b: second } = data;
  const periods = [first, second];
  const numberLocale = locale === "tr" ? "tr-TR" : "en-US";
  const nf = new Intl.NumberFormat(numberLocale);
  const share = new Intl.NumberFormat(numberLocale, { style: "percent", maximumFractionDigits: 1 });
  const signed = new Intl.NumberFormat(numberLocale, {
    signDisplay: "exceptZero",
    maximumFractionDigits: 1,
  });
  const noData = t("compare.state.noPeriodData");
  const comparable = first.total_reviews > 0 && second.total_reviews > 0;
  const sortCounts = second.total_reviews ? second.category_counts : first.category_counts;
  const rows = Array.from(
    new Set([...Object.keys(first.category_counts), ...Object.keys(second.category_counts)]),
    (code) => ({
      code,
      label: categoryLabelMap.get(code) ?? code,
      diff: comparable ? categoryShare(second, code) - categoryShare(first, code) : 0,
    }),
  ).sort((a, b) => (sortCounts[b.code] ?? 0) - (sortCounts[a.code] ?? 0));
  const changes = rankChanges(rows);
  const periodHeaders = names.map((name, i) => (
    <TableHead key={i} scope="col" className="text-right whitespace-normal">
      {name}
    </TableHead>
  ));
  const pointText = (value: number) =>
    t("compare.points", { value: signed.format(value).replace("-", "−") });
  return (
    <div className="space-y-6">
      <section
        className="grid grid-cols-1 gap-4 md:grid-cols-2"
        aria-label={t("compare.section.metrics")}
      >
        {METRICS.map((metric) => {
          const result = compareMetric(first, second, metric, locale);
          const { direction, amount, percent } = result;
          return (
            <Card key={metric} className="min-w-0 gap-3">
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base">{t(`compare.kpi.${metric}`)}</h2>
                </CardTitle>
                <p className="text-muted-foreground text-sm">
                  {t(`compare.description.${metric}`)}
                </p>
              </CardHeader>
              <CardContent className="space-y-2 tabular-nums">
                <p className="leading-relaxed">
                  {t("compare.values", {
                    first: names[0],
                    before: result.first ?? noData,
                    second: names[1],
                    after: result.second ?? noData,
                  })}
                </p>
                {direction && (
                  <p className="text-xl font-semibold tracking-tight">
                    {direction === "flat"
                      ? t("compare.flat")
                      : t(`compare.change.${metric === "nps" ? "average" : metric}.${direction}`, {
                          amount: amount!,
                          percent: percent ?? "",
                        })}
                  </p>
                )}
              </CardContent>
            </Card>
          );
        })}
      </section>

      <Card className="min-w-0">
        <CardHeader>
          <CardTitle>
            <h2 className="text-base">{t("compare.section.sentiment")}</h2>
          </CardTitle>
        </CardHeader>
        <CardContent className="grid grid-cols-1 gap-5 md:grid-cols-2">
          {periods.map((period, i) => {
            const slices = SENTIMENT_ORDER.map((label) => ({
              label,
              count: period.sentiment_counts[label] ?? 0,
            }));
            return (
              <section key={i} className="min-w-0">
                <h3 className="font-medium">{names[i]}</h3>
                {!period.total_reviews ? (
                  <p className="text-muted-foreground mt-2">{noData}</p>
                ) : (
                  <div className="flex flex-wrap items-center gap-3">
                    <div className="w-32" aria-hidden>
                      <ResponsiveContainer width="100%" height={132}>
                        <PieChart>
                          <Pie
                            data={slices}
                            dataKey="count"
                            nameKey="label"
                            innerRadius={37}
                            outerRadius={58}
                          >
                            {slices.map((row) => (
                              <Cell key={row.label} fill={SENTIMENT_COLOURS[row.label]} />
                            ))}
                          </Pie>
                        </PieChart>
                      </ResponsiveContainer>
                    </div>
                    <ul className="min-w-0 flex-1 basis-36 space-y-2">
                      {slices.map(({ label, count }) => (
                        <li
                          key={label}
                          className="flex flex-wrap items-center justify-between gap-1"
                        >
                          <span className="inline-flex items-center gap-2">
                            <span
                              className="size-2.5 rounded-full"
                              aria-hidden
                              style={{ backgroundColor: SENTIMENT_COLOURS[label] }}
                            />
                            {t(`compare.sentiment.${label}`)}
                          </span>
                          <span className="tabular-nums">
                            {t("compare.reviews", { count: nf.format(count) })}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </section>
            );
          })}
        </CardContent>
      </Card>

      <Card className="min-w-0">
        <CardHeader>
          <CardTitle>
            <h2 className="text-base">{t("compare.section.category")}</h2>
          </CardTitle>
          <p className="text-muted-foreground">
            {t("compare.section.categoryNote", {
              name: second.total_reviews ? names[1] : names[0],
            })}
          </p>
        </CardHeader>
        <CardContent className="min-w-0">
          {!rows.length ? (
            <p className="text-muted-foreground">{t("compare.category.empty")}</p>
          ) : (
            <Table className="min-w-[36rem] tabular-nums">
              <TableHeader>
                <TableRow>
                  <TableHead scope="col">{t("compare.category")}</TableHead>
                  {periodHeaders}
                  <TableHead scope="col" className="text-right">
                    {t("compare.shareChange")}
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.slice(0, 8).map((row) => (
                  <TableRow key={row.code}>
                    <th scope="row" className="max-w-60 p-2 text-left font-medium">
                      {row.label}
                    </th>
                    {periods.map((period, i) => {
                      const count = period.category_counts[row.code] ?? 0;
                      return (
                        <TableCell key={i} className="text-right">
                          {period.total_reviews
                            ? t("compare.categoryValue", {
                                count: nf.format(count),
                                share: share.format(categoryShare(period, row.code) / 100),
                              })
                            : noData}
                        </TableCell>
                      );
                    })}
                    <TableCell className="text-right">
                      {comparable ? pointText(row.diff) : "—"}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Card className="min-w-0">
        <CardHeader>
          <CardTitle>
            <h2 className="text-base">{t("compare.section.experience")}</h2>
          </CardTitle>
        </CardHeader>
        <CardContent className="min-w-0">
          <Table className="min-w-[36rem] tabular-nums">
            <TableHeader>
              <TableRow>
                <TableHead scope="col">{t("compare.experience")}</TableHead>
                {periodHeaders}
                <TableHead scope="col" className="text-right">
                  {t("compare.countChange")}
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {EXPERIENCE_BUCKET_KEYS.map((key) => (
                <TableRow key={key}>
                  <th scope="row" className="p-2 text-left font-medium">
                    {t(`compare.experience.${key}`)}
                  </th>
                  {periods.map((period, i) => {
                    const bucket = period.experience[key];
                    return (
                      <TableCell key={i} className="text-right">
                        {period.total_reviews
                          ? t("compare.experienceValue", {
                              count: nf.format(bucket.total),
                              negative: nf.format(bucket.negatif),
                            })
                          : noData}
                      </TableCell>
                    );
                  })}
                  <TableCell className="text-right">
                    {comparable
                      ? t("compare.reviews", {
                          count: signed
                            .format(second.experience[key].total - first.experience[key].total)
                            .replace("-", "−"),
                        })
                      : "—"}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>
            <h2 className="text-base">{t("compare.strip.title")}</h2>
          </CardTitle>
          <p className="text-muted-foreground">
            {t("compare.strip.subtitle", { first: names[0], second: names[1] })}
          </p>
        </CardHeader>
        <CardContent className="grid grid-cols-1 gap-6 md:grid-cols-2">
          {(["rising", "falling"] as const).map((direction) => (
            <section key={direction}>
              <h3 className="font-semibold">{t(`compare.strip.${direction}`)}</h3>
              {changes[direction].length === 0 ? (
                <p className="text-muted-foreground mt-2">
                  {comparable ? t(`compare.strip.${direction}Empty`) : t("compare.strip.noData")}
                </p>
              ) : (
                <ul className="mt-1 divide-y">
                  {changes[direction].map((row) => (
                    <li key={row.code} className="flex items-center justify-between gap-3 py-2">
                      <span>{row.label}</span>
                      <span className="shrink-0 font-medium tabular-nums">
                        {pointText(row.diff)}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}
