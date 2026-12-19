import { expect, test } from "@playwright/test";

import {
  experienceScore,
  formatScoreScale,
  satisfactionHeadline,
  turkishPossessiveSuffix,
} from "@/lib/satisfaction";

test("separates empty, zero, rare, nearly all and all-negative views", () => {
  expect(satisfactionHeadline(0, 0)).toBeNull();
  expect(satisfactionHeadline(0, 8)).toEqual({ kind: "none", band: "fine" });
  expect(satisfactionHeadline(1, 1000)).toEqual({ kind: "few", band: "fine", pct: 1 });
  expect(satisfactionHeadline(49, 1000)).toEqual({ kind: "few", band: "fine", pct: 5 });
  expect(satisfactionHeadline(95, 100)).toEqual({
    kind: "nearlyAll",
    band: "complaint",
    pct: 95,
  });
  expect(satisfactionHeadline(999, 1000)).toEqual({
    kind: "nearlyAll",
    band: "complaint",
    pct: 100,
  });
  expect(satisfactionHeadline(8, 8)).toEqual({ kind: "all", band: "complaint" });
});

test("takes the first fraction within five points, independently of the colour band", () => {
  for (const [pct, k, n] of [
    [78, 3, 4],
    [50, 1, 2],
    [33, 1, 3],
    [62, 2, 3],
    [40, 2, 5],
    [12, 1, 10],
    [17, 1, 5],
    [93, 9, 10],
    [5, 1, 10],
    [15, 1, 5],
    [19, 1, 5],
    [20, 1, 4],
    [55, 1, 2],
    [94, 9, 10],
  ] as const) {
    expect(satisfactionHeadline(pct, 100), `${pct}% negative`).toEqual({
      kind: "fraction",
      band: pct < 20 ? "mostlyFine" : "complaint",
      k,
      n,
      pct,
    });
  }
});

test("uses the spoken ending of Turkish counts and percentages", () => {
  for (const [n, suffix] of [
    [2, "si"],
    [3, "ü"],
    [5, "i"],
    [24, "ü"],
    [100, "ü"],
    [120, "si"],
    [200, "ü"],
    [1000, "i"],
    [2189, "u"],
  ] as const) {
    expect(turkishPossessiveSuffix(n)).toBe(suffix);
  }
});

test("uses the displayed two-decimal balance before rounding the score", () => {
  expect(experienceScore(4, 78, 100)).toEqual({ difference: -74, x: -0.74, score: 13 });
  expect(experienceScore(2, 0, 7)).toEqual({ difference: 2, x: 0.29, score: 65 });
  expect(experienceScore(0, 11, 20)).toEqual({ difference: -11, x: -0.55, score: 23 });
  expect(experienceScore(0, 1, 1000)).toEqual({ difference: -1, x: 0, score: 50 });
});

test("shows the exact product before rounding only for half-point scores", () => {
  const integer = experienceScore(4, 78, 100);
  const half = experienceScore(5, 78, 100);
  expect(formatScoreScale(integer, "tr-TR")).toBe("13");
  expect(formatScoreScale(integer, "en-US")).toBe("13");
  expect(formatScoreScale(half, "tr-TR")).toBe("13,5 → 14");
  expect(formatScoreScale(half, "en-US")).toBe("13.5 → 14");
});

test("neutral reviews pull the score toward 50 and the endpoints stay in range", () => {
  expect(experienceScore(0, 4, 4).score).toBe(0);
  expect(experienceScore(0, 4, 8).score).toBe(25);
  expect(experienceScore(0, 0, 8).score).toBe(50);
  expect(experienceScore(4, 4, 8).score).toBe(50);
  expect(experienceScore(4, 0, 4).score).toBe(100);
  expect(experienceScore(0, 0, 0).score).toBe(50);
});
