export type SatisfactionHeadline =
  | { kind: "none"; band: "fine" }
  | { kind: "few"; band: "fine"; pct: number }
  | { kind: "fraction"; band: "mostlyFine" | "complaint"; k: number; n: number; pct: number }
  | { kind: "nearlyAll"; band: "complaint"; pct: number }
  | { kind: "all"; band: "complaint" };

export function satisfactionHeadline(negative: number, total: number): SatisfactionHeadline | null {
  if (total <= 0) return null;
  if (negative === 0) return { kind: "none", band: "fine" };
  if (negative === total) return { kind: "all", band: "complaint" };

  const ratio = negative / total;
  const pct = Math.max(1, Math.round((100 * negative) / total));
  if (ratio < 0.05) return { kind: "few", band: "fine", pct };
  if (ratio >= 0.95) return { kind: "nearlyAll", band: "complaint", pct };

  const band = ratio >= 0.2 ? "complaint" : "mostlyFine";
  for (const n of [2, 3, 4, 5, 10]) {
    const k = Math.max(1, Math.min(n - 1, Math.round((negative * n) / total)));
    // Beş puanlık sınırda kayan nokta hatası olmaması için çapraz çarp.
    if (20 * Math.abs(k * total - negative * n) <= n * total) {
      return { kind: "fraction", band, k, n, pct };
    }
  }
  throw new RangeError("Invalid negative review count");
}

export function experienceScore(positive: number, negative: number, total: number) {
  const difference = positive - negative;
  // Yarım puanlar aşağı kaymasın diye (x + 1) × 50 işlemini de yüzde birliklerle yap.
  const hundredths = total > 0 ? Math.round((difference * 100) / total) : 0;
  const x = hundredths / 100 || 0;
  const score = Math.max(0, Math.min(100, Math.round((hundredths + 100) / 2)));
  return { difference, x, score };
}

export function formatScoreScale({ x, score }: ReturnType<typeof experienceScore>, locale: string) {
  // x iki ondalıklı olduğundan çarpım her zaman tam veya yarım puandır.
  const product = (Math.round(x * 100) + 100) / 2;
  const rounded = score.toLocaleString(locale);
  return Number.isInteger(product) ? rounded : `${product.toLocaleString(locale)} → ${rounded}`;
}

// --- Türkçe iyelik eki (-I) ------------------------------------------
//
// PO'nun literal manşet metni rakama iyelik eki ekliyor ("3.267
// yorumun 2.189'u", "%97'si") — sabit bir "'i" çoğu değer için
// yanlış olur (ünlü uyumu + kaynaştırma 's'si sayının TÜRKÇE OKUNUŞUNA
// göre değişir). Bu yardımcı, sayının son okunan sözcüğüne (birler
// basamağı sıfır değilse birler sözcüğü, sıfırsa onlar/yüz sözcüğü)
// göre doğru eki döner.
interface PossessiveInfo {
  /** Sözcük ünlüyle bitiyorsa kaynaştırma 's'si eklenir (iki -> ikisi). */
  buffered: boolean;
  vowel: "ı" | "i" | "u" | "ü";
}

// bir, iki, üç, dört, beş, altı, yedi, sekiz, dokuz (+ sıfır, 0 index —
// pratikte hiç üretilmiyor ama tabloyu tam tutar).
const UNITS: readonly PossessiveInfo[] = [
  { buffered: false, vowel: "ı" }, // 0 sıfır
  { buffered: false, vowel: "i" }, // 1 bir
  { buffered: true, vowel: "i" }, // 2 iki
  { buffered: false, vowel: "ü" }, // 3 üç
  { buffered: false, vowel: "ü" }, // 4 dört
  { buffered: false, vowel: "i" }, // 5 beş
  { buffered: true, vowel: "ı" }, // 6 altı
  { buffered: true, vowel: "i" }, // 7 yedi
  { buffered: false, vowel: "i" }, // 8 sekiz
  { buffered: false, vowel: "u" }, // 9 dokuz
];

// on, yirmi, otuz, kırk, elli, altmış, yetmiş, seksen, doksan.
const TENS: Readonly<Record<number, PossessiveInfo>> = {
  10: { buffered: false, vowel: "u" },
  20: { buffered: true, vowel: "i" },
  30: { buffered: false, vowel: "u" },
  40: { buffered: false, vowel: "ı" },
  50: { buffered: true, vowel: "i" },
  60: { buffered: false, vowel: "ı" },
  70: { buffered: false, vowel: "i" },
  80: { buffered: false, vowel: "i" },
  90: { buffered: false, vowel: "ı" },
};

const HUNDRED: PossessiveInfo = { buffered: false, vowel: "ü" }; // yüz

export function turkishPossessiveSuffix(n: number): string {
  const abs = Math.abs(Math.trunc(n));
  if (abs >= 1000 && abs % 1000 === 0) {
    if (abs % 1_000_000 !== 0) return "i"; // bin
    return abs % 1_000_000_000 === 0 ? "ı" : "u"; // milyar, milyon
  }
  const lastTwo = abs % 100;
  const info =
    abs > 0 && lastTwo === 0
      ? HUNDRED
      : lastTwo > 0 && lastTwo % 10 === 0
        ? TENS[lastTwo]!
        : UNITS[abs % 10]!;
  return info.buffered ? `s${info.vowel}` : info.vowel;
}
