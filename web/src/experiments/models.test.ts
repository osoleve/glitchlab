import { describe, expect, it } from "vitest";
import { curve, niceTicks, responseSeries, rowsHolding, settingText } from "./resultsModel";
import { compact, signed, snap, toggleStrength } from "./strengths";
import type { ExperimentView, ModelView, TrialRow } from "./types";
import { formatVisits, modelVisits, tokenRule, visitsBetween } from "./visits";

/** Three layers, where only the middle one repeats. */
const model = {
  layers: 3,
  passes: 2,
  repeated_layers: [1],
  sites: [
    { layer_index: 0, passes: [1], points: ["residual_after_layer"] },
    { layer_index: 1, passes: [1, 2], points: ["residual_after_layer"] },
    { layer_index: 2, passes: [1], points: ["residual_after_layer"] },
  ],
} as unknown as ModelView;

describe("places in a model", () => {
  it("offers only visits the model makes", () => {
    expect(modelVisits(model)).toHaveLength(4);
    expect(visitsBetween({ layer: 2, pass: 2 }, { layer: 0, pass: 2 }, model)).toEqual([
      { layer: 1, pass: 2 },
    ]);
  });

  it("writes visits the way a person would type them", () => {
    expect(formatVisits([{ layer: 1, pass: 2 }], model)).toBe("L1P2");
    expect(formatVisits(modelVisits(model), model)).toBe("all");
  });
});

describe("clicking a token", () => {
  const tokens = ["The", " bass", " heard", " the", " bass", "."].map((text) => ({ text }));

  it("prefers a word, so the rule still works in other sentences", () => {
    expect(tokenRule(tokens, 4)).toEqual({ token: "match", match: "bass", occurrence: "last" });
    expect(tokenRule(tokens, 1)).toEqual({ token: "match", match: "bass", occurrence: "first" });
  });

  it("counts plain-text matches inside longer words, as the matcher does", () => {
    const sentence = ["They", " saw", " the", " then"].map((text) => ({ text }));
    expect(tokenRule(sentence, 2)).toEqual({ token: "match", match: "the", occurrence: "first" });
  });

  it("falls back to position for punctuation", () => {
    expect(tokenRule(tokens, 5)).toEqual({ token: "last" });
    expect(tokenRule([{ text: "…" }, { text: " a" }], 0)).toEqual({ token: "index", index: 0 });
  });
});

describe("strengths", () => {
  it("adds, removes, and always keeps one", () => {
    expect(toggleStrength([0, 1], 0.5)).toEqual([0, 0.5, 1]);
    expect(toggleStrength([0, 0.1 + 0.2], 0.3)).toEqual([0]);
    expect(toggleStrength([1], 1)).toEqual([1]);
  });

  it("snaps to twentieths of any range", () => {
    expect(snap(0.52, 0, 1)).toBe(0.5);
    expect(snap(0.26, -2, 2)).toBe(-1);
    expect(snap(7, -2, 2)).toBe(2);
  });

  it("writes numbers people can read", () => {
    expect(compact(-0.25)).toBe("−0.25");
    expect(compact(0.00001)).toBe("1.0e-5");
    expect(signed(0.001)).toBe("0.00");
    expect(signed(-2)).toBe("−2.00");
  });
});

const experiment = {
  sites: [
    { id: "a", label: "Layer 0 · pass 1", layer_index: 0, pass_number: 1 },
    { id: "b", label: "Layer 1 · pass 1", layer_index: 1, pass_number: 1 },
  ],
  parameters: [
    { id: "push", label: "Push", sites: ["a", "b"], site_mode: "each" },
    { id: "dim", label: "Dim", sites: ["a"], site_mode: "each" },
  ],
} as unknown as ExperimentView;

function row(
  index: number,
  site: string,
  push: number,
  dim: number,
  reward: number | null,
  condition: TrialRow["condition"] = "edit",
): TrialRow {
  return {
    index,
    case: index % 2 ? "odd" : "even",
    condition,
    reward,
    settings: { push: { value: push, sites: [site] }, dim: { value: dim, sites: ["a"] } },
  } as unknown as TrialRow;
}

const reward = {
  id: "reward",
  label: "Reward",
  kind: "signed" as const,
  read: (item: TrialRow) => item.reward ?? undefined,
};
const rows = [
  row(0, "a", 1, 0, 2),
  row(1, "a", 1, 0, 4),
  row(2, "a", 0.5, 0, 1),
  row(3, "a", 1, 1, 100),
  row(4, "b", 1, 0, -1),
  row(5, "a", 1, 0, -3, "random_direction"),
  row(6, "a", 2, 0, null),
];
const held = { push: { value: 1, sites: ["a"] }, dim: { value: 0, sites: ["a"] } };

describe("reading a response", () => {
  it("averages over cases at one strength and keeps the spread", () => {
    const free = rowsHolding(rows, "push", held, undefined);
    expect(curve(free, "push", ["a"], reward)).toEqual([
      { value: 0.5, mean: 1, low: 1, high: 1, trials: [2] },
      { value: 1, mean: 3, low: 2, high: 4, trials: [0, 1] },
    ]);
  });

  it("never mixes in trials where another control moved", () => {
    expect(rowsHolding(rows, "push", held, undefined).map((item) => item.index)).not.toContain(3);
    expect(rowsHolding(rows, "push", held, "odd").map((item) => item.index)).toEqual([1, 5]);
  });

  it("keeps random pushes and other places apart from the edit", () => {
    const series = responseSeries(
      experiment,
      rowsHolding(rows, "push", held, undefined),
      "push",
      ["a"],
      reward,
    );
    expect(series.map((item) => [item.id, item.muted ?? false])).toEqual([
      ["b", true],
      ["edit", false],
      ["random", false],
    ]);
    expect(series[2].points[0].mean).toBe(-3);
  });

  it("names a setting by where and how strong", () => {
    expect(settingText(held, experiment, compact)).toBe(
      "Push: Layer 0 · pass 1 at 1, Dim: Layer 0 · pass 1 at 0",
    );
    expect(settingText({}, experiment, compact)).toBe("No edit");
  });
});

describe("axis ticks", () => {
  it("cover the data with round steps", () => {
    expect(niceTicks(-0.3, 4.1)).toEqual([-1, 0, 1, 2, 3, 4, 5]);
    expect(niceTicks(0, 0.3)).toEqual([0, 0.1, 0.2, 0.3]);
  });

  it("still gives a scale when every value is the same", () => {
    const ticks = niceTicks(3, 3);
    expect(ticks[0]).toBeLessThan(3);
    expect(ticks[ticks.length - 1]).toBeGreaterThan(3);
  });
});
