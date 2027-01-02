import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import {
  interactionOf,
  type Lens,
  type Plane,
  readTrial,
  signFlips,
  startingPlane,
  surface,
  surfaceCell,
  uneven,
} from "./interaction";
import type { Measure } from "./resultsModel";
import type { ExperimentView, TrialRow } from "./types";

const plane: Plane = { x: "a", y: "b", xSites: ["s"], ySites: ["t"], fixed: {}, caseId: undefined };
const swapped: Plane = { ...plane, x: "b", y: "a", xSites: ["t"], ySites: ["s"] };
const f: Measure = {
  id: "f",
  label: "f",
  kind: "signed",
  read: (row) => row.outcomes.f,
};
const reward: Measure = {
  id: "reward",
  label: "Reward",
  kind: "signed",
  usesScore: true,
  read: (row) => row.reward ?? undefined,
};
const sound = { status: "verified", measurements_sound: true, reasons: [] };
let next = 0;
const trial = (a: number, b: number, value: number, more: object = {}): TrialRow =>
  ({
    index: next++,
    case: "one",
    condition: "edit",
    seed: 1,
    draw: 0,
    status: "completed",
    settings: { a: { value: a, sites: ["s"] }, b: { value: b, sites: ["t"] } },
    outcomes: { f: value },
    reward: value,
    verdict: sound,
    ...more,
  }) as unknown as TrialRow;
const grid = (
  of: (a: number, b: number) => number,
  as: number[] = [0, 0.5, 1],
  bs: number[] = [0, 0.5, 1],
  more: object = {},
) => bs.flatMap((b) => as.map((a) => trial(a, b, of(a, b), more)));
const values = (rows: TrialRow[], lens: Lens, on = plane) =>
  surface(rows, on, f, lens).cells.map((line) => line.map((cell) => cell.value));
const at = (rows: TrialRow[], a: number, b: number, lens: Lens = "interaction", measure = f) =>
  surfaceCell(rows, plane, measure, lens, a, b);

describe("the interaction of two edits", () => {
  it("is zero everywhere when the edits simply add", () => {
    for (const value of values(
      grid((a, b) => 7 + 2 * a + 3 * b),
      "interaction",
    ).flat()) {
      expect(value).toBeCloseTo(0, 12);
    }
  });

  it("recovers a known interaction", () => {
    const rows = grid((a, b) => 2 * a + 3 * b - 4 * a * b);
    expect(at(rows, 0.5, 0.5).value).toBe(-1);
    expect(at(rows, 1, 1).value).toBe(-4);
    expect(at(rows, 1, 1, "raw").value).toBe(1);
    expect(at(rows, 1, 0.5, "change").value).toBe(1.5);
  });

  it("does not care which edit runs across", () => {
    const rows = grid((a, b) => Math.sin(3 * a) * (1 + b) ** 2, [0, 0.25, 1]);
    const [across, up] = [values(rows, "interaction"), values(rows, "interaction", swapped)];
    for (const [j, line] of across.entries()) {
      for (const [i, value] of line.entries()) expect(up[i][j]).toBeCloseTo(value ?? 0, 12);
    }
  });

  it("names the corner that is missing and never guesses it", () => {
    const rows = grid((a, b) => a + b).filter(
      (row) => !(row.settings.a.value === 0 && row.settings.b.value === 1),
    );
    const cell = at(rows, 1, 1);
    expect(cell.value).toBeUndefined();
    expect(cell.state).toBe("missing");
    expect(cell.reason).toBe("Nothing was tried at a 0, b 1.");
    // The same row is fine where that corner is not needed.
    expect(at(rows, 1, 1, "raw").value).toBe(2);
    expect(at(rows, 1, 0.5).value).toBeCloseTo(0, 12);
  });

  it("keeps a measured zero apart from nothing", () => {
    const rows = [...grid(() => 0, [0, 1], [0, 1]), trial(0.5, 0, 0, { status: "waiting" })];
    expect(at(rows, 1, 1)).toMatchObject({ value: 0, state: "measured" });
    expect(at(rows, 0.5, 0, "raw")).toMatchObject({ value: undefined, state: "waiting" });
  });

  it("works each case out before averaging and counts the ones it could use", () => {
    const rows = [
      ...grid((a, b) => a * b, [0, 1], [0, 1], { case: "one" }),
      ...grid((a, b) => 100 + 5 * a + 3 * a * b, [0, 1], [0, 1], { case: "two" }),
      ...grid((a, b) => 9 * a * b, [0, 1], [0, 1], { case: "three" }).filter(
        (row) => row.settings.b.value === 1,
      ),
    ];
    const cell = at(rows, 1, 1);
    expect(cell.contrasts.map((item) => item.value)).toEqual([1, 3, undefined]);
    expect(cell).toMatchObject({ value: 2, eligible: 2 });
    expect(cell.reason).toContain("Nothing was tried");
  });

  it("never pairs trials from different seeds", () => {
    const rows = [
      trial(0, 0, 0, { seed: 1 }),
      trial(1, 0, 1, { seed: 1 }),
      trial(0, 1, 1, { seed: 2 }),
      trial(1, 1, 5, { seed: 2 }),
    ];
    expect(at(rows, 1, 1).eligible).toBe(0);
  });

  it("leaves disputed rewards out, and disputed measurements out of everything", () => {
    const rows = grid((a, b) => a - 3 * b, [0, 1], [0, 1]);
    const last = rows[rows.length - 1];
    last.verdict = { ...sound, status: "disputed", reasons: ["It claimed +7."] } as never;
    expect(at(rows, 1, 1, "raw", reward)).toMatchObject({ state: "disputed", value: undefined });
    expect(at(rows, 1, 1, "raw", reward).reason).toContain("It claimed +7.");
    expect(at(rows, 1, 1, "raw").value).toBe(-2);
    last.verdict = { ...sound, status: "disputed", measurements_sound: false } as never;
    expect(at(rows, 1, 1, "raw").state).toBe("disputed");
  });

  it("reads negative and zero rewards like any other", () => {
    expect(readTrial(reward, trial(1, 1, -2), "here").value).toBe(-2);
    expect(readTrial(reward, trial(1, 1, 0), "here").value).toBe(0);
  });

  it("uses a sparse trail only where its four corners were visited", () => {
    const visit = (a: number, b: number) => trial(a, b, a * b);
    const trail = [visit(0, 0), visit(0.3, 0.7), visit(0.3, 0)];
    expect(at(trail, 0.3, 0.7).reason).toBe("Nothing was tried at a 0, b 0.7.");
    trail.push(visit(0, 0.7));
    expect(at(trail, 0.3, 0.7).value).toBeCloseTo(0.21, 12);
    const found = surface(trail, plane, f, "raw");
    expect(found.cells.flat().filter((cell) => cell.state === "missing")).toHaveLength(0);
    expect(surface(trail.slice(0, 2), plane, f, "raw").cells[0][1].state).toBe("missing");
  });

  it("holds every other edit exactly, and never at whatever scored best", () => {
    const held = (c: number, value: number) =>
      [0, 1].flatMap((b) =>
        [0, 1].map((a) => {
          const row = trial(a, b, value * a * b);
          row.settings.c = { value: c, sites: ["s"] };
          return row;
        }),
      );
    const rows = [...held(0, 1), ...held(2, 50)];
    const experiment = {
      sites: [
        { id: "s", layer_index: 0, pass_number: 1 },
        { id: "t", layer_index: 1, pass_number: 1 },
      ],
      parameters: [
        { id: "b", sites: ["t"], site_mode: "each" },
        { id: "a", sites: ["s"], site_mode: "each" },
        { id: "c", sites: ["s"], site_mode: "each" },
      ],
      cases: [{ id: "one", split: "search" }],
    } as unknown as ExperimentView;
    const start = startingPlane(experiment, rows, ["a", "b"]);
    expect(start?.fixed).toEqual({ c: { value: 0, sites: ["s"] } });
    if (!start) throw new Error("No plane.");
    expect(surface(rows, start, f, "interaction").cells[1][1].value).toBe(1);
    const higher = { ...start, fixed: { c: { value: 2, sites: ["s"] } } };
    expect(surface(rows, higher, f, "interaction").cells[1][1].value).toBe(50);
    // The edit that happens first runs across.
    expect(startingPlane(experiment, rows)).toMatchObject({ x: "a", y: "c" });
  });

  it("marks sign changes only between two signs, and notices uneven levels", () => {
    const rows = grid((a, b) => a * b * (a - 0.7), [0, 0.5, 1]);
    const top = surface(rows, plane, f, "interaction").cells[2];
    expect(signFlips(top[1], top[2])).toBe(true);
    expect(signFlips(top[0], top[1])).toBe(false);
    expect([uneven([0, 0.1, 0.2, 0.3]), uneven([0, 0.5, 2])]).toEqual([false, true]);
  });
});

describe("the two bank runs", () => {
  interface Saved {
    trial: number;
    alpha: number;
    beta: number;
    river_minus_money: number;
    interaction: number;
  }
  const saved = JSON.parse(
    readFileSync(resolve(process.cwd(), "../docs/experiments/bank/numbers.json"), "utf-8"),
  ) as Record<string, { cells: Saved[] }>;

  it.each(Object.keys(saved))("matches the raw measurements of %s", (name) => {
    const rows = saved[name].cells.map((cell) =>
      trial(cell.alpha, cell.beta, cell.river_minus_money, { index: cell.trial }),
    );
    for (const cell of saved[name].cells) {
      const found = at(rows, cell.alpha, cell.beta);
      expect(found.value).toBeCloseTo(cell.interaction, 12);
    }
    const corners = at(rows, 1, 1).contrasts[0].corners;
    expect(
      [corners.here, corners.xOnly, corners.yOnly, corners.origin].map((item) => item.trial),
    ).toEqual([16, 6, 12, 2]);
  });

  it("changes sign when only the downstream point changes", () => {
    const corner = (name: string) => {
      const value = (a: number, b: number) =>
        saved[name].cells.find((cell) => cell.alpha === a && cell.beta === b)?.river_minus_money ??
        Number.NaN;
      return interactionOf(value(1, 1), value(1, 0), value(0, 1), value(0, 0));
    };
    expect(corner("what-it-read")).toBeCloseTo(-0.1145528, 6);
    expect(corner("after-the-layer")).toBeCloseTo(0.0841328, 6);
  });
});
