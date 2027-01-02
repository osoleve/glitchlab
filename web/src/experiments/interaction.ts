import type { Measure } from "./resultsModel";
import type { ExperimentView, ParameterSetting, Settings, TrialRow } from "./types";

/**
 * How two edits act together, read only from trials that were run.
 *
 * Nothing here fits, smooths or fills in. A value exists when every trial behind it was
 * measured and can be trusted, and otherwise the reason is kept beside the gap.
 */

/** Raw shows the measurement, change subtracts the origin, interaction asks what is left over. */
export type Lens = "raw" | "change" | "interaction";

export type CellState =
  | "measured"
  | "missing"
  | "waiting"
  | "failed"
  | "unscorable"
  | "disputed"
  | "unverified"
  | "unavailable";

/** One trial looked up for one quantity. */
export interface Reading {
  state: CellState;
  value?: number;
  trial?: number;
  reason?: string;
}

/** Two edits to draw, and where every other choice is held. */
export interface Plane {
  x: string;
  y: string;
  xSites: string[];
  ySites: string[];
  /** The setting of every edit that is not on an axis. */
  fixed: Settings;
  /** One case, or every case averaged. */
  caseId?: string;
}

export type Corner = "here" | "xOnly" | "yOnly" | "origin";

/** The same case, seed and draw at the four places an interaction needs. */
export interface Contrast {
  key: string;
  case: string;
  seed: number;
  draw: number;
  corners: Record<Corner, Reading>;
  value?: number;
  reason?: string;
}

export interface SurfaceCell {
  x: number;
  y: number;
  state: CellState;
  value?: number;
  reason?: string;
  contrasts: Contrast[];
  /** How many matched groups the value averages, out of those planned. */
  eligible: number;
}

export interface Surface {
  xs: number[];
  ys: number[];
  /** Rows follow `ys`, columns follow `xs`. Both rise. */
  cells: SurfaceCell[][];
}

const sitesKey = (sites: readonly string[] | undefined): string =>
  [...(sites ?? [])].sort().join("+");

const sameValue = (left: number, right: number): boolean => left === right;

function matches(found: ParameterSetting | undefined, wanted: ParameterSetting): boolean {
  return (
    found !== undefined &&
    sameValue(found.value, wanted.value) &&
    sitesKey(found.sites) === sitesKey(wanted.sites)
  );
}

/** Keep the trials that lie in the plane: these places, these held settings, real edits only. */
export function rowsInPlane(rows: readonly TrialRow[], plane: Plane): TrialRow[] {
  return rows.filter(
    (row) =>
      row.condition === "edit" &&
      (plane.caseId === undefined || row.case === plane.caseId) &&
      sitesKey(row.settings[plane.x]?.sites) === sitesKey(plane.xSites) &&
      sitesKey(row.settings[plane.y]?.sites) === sitesKey(plane.ySites) &&
      Object.entries(plane.fixed).every(([id, setting]) => matches(row.settings[id], setting)),
  );
}

/** Read one quantity from one trial, or say why it cannot be used. */
export function readTrial(measure: Measure, row: TrialRow | undefined, place: string): Reading {
  if (!row) return { state: "missing", reason: `Nothing was tried at ${place}.` };
  const trial = row.index;
  const verdict = row.verdict;
  if (row.status === "waiting") {
    return { state: "waiting", trial, reason: `Trial ${trial} at ${place} has not finished.` };
  }
  if (row.status === "failed") {
    return {
      state: "failed",
      trial,
      reason: `Trial ${trial} at ${place} failed${row.error ? `: ${row.error}` : "."}`,
    };
  }
  if (verdict && !verdict.measurements_sound) {
    return {
      state: "disputed",
      trial,
      reason: `Trial ${trial} at ${place} is disputed. ${verdict.reasons[0] ?? ""}`.trim(),
    };
  }
  if (measure.usesScore && verdict && verdict.status !== "verified") {
    return {
      state: verdict.status,
      trial,
      reason:
        verdict.status === "disputed"
          ? `The reward of trial ${trial} at ${place} is disputed. ${verdict.reasons[0] ?? ""}`.trim()
          : `The reward of trial ${trial} at ${place} could not be checked.`,
    };
  }
  const value = measure.read(row);
  if (value === undefined || !Number.isFinite(value)) {
    return row.status === "unscorable"
      ? { state: "unscorable", trial, reason: `Trial ${trial} at ${place} could not be scored.` }
      : {
          state: "unavailable",
          trial,
          reason: `Trial ${trial} at ${place} has no “${measure.label}”.`,
        };
  }
  return { state: "measured", trial, value };
}

const replicateOf = (row: TrialRow): string => `${row.case}|${row.seed}|${row.draw}`;

/** f(α,β) − f(α,0) − f(0,β) + f(0,0) */
export function interactionOf(here: number, xOnly: number, yOnly: number, origin: number): number {
  return here - xOnly - yOnly + origin;
}

/** Work one contrast out from its corners, naming the first one that cannot be used. */
function resolve(lens: Lens, corners: Record<Corner, Reading>): Pick<Contrast, "value" | "reason"> {
  const needed: Corner[] =
    lens === "raw"
      ? ["here"]
      : lens === "change"
        ? ["here", "origin"]
        : ["here", "xOnly", "yOnly", "origin"];
  const broken = needed.filter((corner) => corners[corner].value === undefined);
  if (broken.length > 0) {
    return { reason: [...new Set(broken.map((corner) => corners[corner].reason))].join(" ") };
  }
  const [here, xOnly, yOnly, origin] = [
    corners.here.value ?? 0,
    corners.xOnly.value ?? 0,
    corners.yOnly.value ?? 0,
    corners.origin.value ?? 0,
  ];
  if (lens === "raw") return { value: here };
  if (lens === "change") return { value: here - origin };
  return { value: interactionOf(here, xOnly, yOnly, origin) };
}

/** Which state a cell with no value is in, from the corner that stopped it. */
function blockedState(contrasts: Contrast[]): CellState {
  for (const contrast of contrasts) {
    for (const corner of ["here", "xOnly", "yOnly", "origin"] as const) {
      const { state } = contrast.corners[corner];
      if (state !== "measured") return state;
    }
  }
  return "missing";
}

/** Read one cell. Every matched group is worked out on its own, and only then averaged. */
export function surfaceCell(
  rows: readonly TrialRow[],
  plane: Plane,
  measure: Measure,
  lens: Lens,
  x: number,
  y: number,
  names: { x: string; y: string } = { x: plane.x, y: plane.y },
): SurfaceCell {
  const found = new Map<string, Map<string, TrialRow>>();
  for (const row of rows) {
    const key = replicateOf(row);
    const places = found.get(key) ?? new Map<string, TrialRow>();
    // Later rows win, which only matters in Play, where a place can be visited twice.
    places.set(`${row.settings[plane.x].value}|${row.settings[plane.y].value}`, row);
    found.set(key, places);
  }
  const contrasts = [...found].map(([key, places]) => {
    const read = (atX: number, atY: number) =>
      readTrial(measure, places.get(`${atX}|${atY}`), `${names.x} ${atX}, ${names.y} ${atY}`);
    const corners = { here: read(x, y), xOnly: read(x, 0), yOnly: read(0, y), origin: read(0, 0) };
    const [any] = places.values();
    return {
      key,
      case: any.case,
      seed: any.seed,
      draw: any.draw,
      corners,
      ...resolve(lens, corners),
    };
  });
  const usable = contrasts.flatMap((item) => (item.value === undefined ? [] : [item.value]));
  const broken = contrasts.find((item) => item.value === undefined);
  return {
    x,
    y,
    contrasts,
    eligible: usable.length,
    state: usable.length > 0 ? "measured" : blockedState(contrasts),
    value:
      usable.length > 0
        ? usable.reduce((total, value) => total + value, 0) / usable.length
        : undefined,
    // Kept beside a value too, so an average that is short of some cases says which.
    reason:
      contrasts.length === 0
        ? `Nothing was tried at ${names.x} ${x}, ${names.y} ${y}.`
        : broken?.reason,
  };
}

/** Lay out every tested pair of strengths. */
export function surface(
  rows: readonly TrialRow[],
  plane: Plane,
  measure: Measure,
  lens: Lens,
  names?: { x: string; y: string },
): Surface {
  const inside = rowsInPlane(rows, plane);
  const levels = (id: string) =>
    [...new Set(inside.map((row) => row.settings[id].value))].sort((a, b) => a - b);
  const [xs, ys] = [levels(plane.x), levels(plane.y)];
  return {
    xs,
    ys,
    cells: ys.map((y) => xs.map((x) => surfaceCell(inside, plane, measure, lens, x, y, names))),
  };
}

/** The largest distance from zero on a surface, for a scale that treats both signs alike. */
export function surfaceLimit(found: Surface): number {
  return Math.max(0, ...found.cells.flat().map((cell) => Math.abs(cell.value ?? 0)));
}

/** True when two neighbors have opposite signs. Zero has no sign, so it starts no boundary. */
export function signFlips(left: SurfaceCell | undefined, right: SurfaceCell | undefined): boolean {
  return (left?.value ?? 0) * (right?.value ?? 0) < 0;
}

/** True when tested levels are not evenly apart, which equal-width columns would hide. */
export function uneven(levels: readonly number[]): boolean {
  if (levels.length < 3) return false;
  const gaps = levels.slice(1).map((level, index) => level - levels[index]);
  return gaps.some((gap) => Math.abs(gap - gaps[0]) > 1e-9 * Math.max(1, Math.abs(gaps[0])));
}

/** Where an edit acts, when it may act in several places. */
export function placesOf(experiment: ExperimentView, id: string): string[][] {
  const control = experiment.parameters.find((item) => item.id === id);
  if (!control) return [];
  return control.site_mode === "together" ? [control.sites] : control.sites.map((site) => [site]);
}

/** Order edits by when they happen in the model, so the earlier one runs across. */
export function editsInOrder(experiment: ExperimentView): string[] {
  // Layers past the repeated ones run once, after every pass, though their pass number is 1.
  const lastRepeated = Math.max(
    -1,
    ...experiment.sites.filter((site) => site.pass_number > 1).map((site) => site.layer_index),
  );
  const order = (id: string): number => {
    const first = placesOf(experiment, id)[0]?.[0];
    const site = experiment.sites.find((item) => item.id === first);
    if (!site) return Number.POSITIVE_INFINITY;
    const pass = lastRepeated >= 0 && site.layer_index > lastRepeated ? 1e3 : site.pass_number;
    return pass * 1e6 + site.layer_index;
  };
  return experiment.parameters.map((item) => item.id).sort((a, b) => order(a) - order(b));
}

/**
 * Choose axes and hold everything else. Held edits start switched off when that was tried,
 * and otherwise at their first tested strength. They are never picked by how well they did.
 */
export function startingPlane(
  experiment: ExperimentView,
  rows: readonly TrialRow[],
  axes?: [string, string],
): Plane | undefined {
  const order = editsInOrder(experiment);
  const [x, y] = axes ?? [order[0], order[1]];
  if (!x || !y) return undefined;
  const fixed: Settings = {};
  for (const id of order) {
    if (id === x || id === y) continue;
    const tried = [
      ...new Set(rows.flatMap((row) => (row.settings[id] ? [row.settings[id].value] : []))),
    ].sort((a, b) => a - b);
    fixed[id] = {
      value: tried.includes(0) ? 0 : (tried[0] ?? 0),
      sites: placesOf(experiment, id)[0] ?? [],
    };
  }
  return {
    x,
    y,
    xSites: placesOf(experiment, x)[0] ?? [],
    ySites: placesOf(experiment, y)[0] ?? [],
    fixed,
    caseId: experiment.cases.find((item) => item.split === "search")?.id,
  };
}

/** Turn a plane to face another experiment that asks the same thing in a different place. */
export function carryPlane(
  plane: Plane,
  from: ExperimentView,
  to: ExperimentView,
): Plane | undefined {
  const partner = (id: string): string | undefined => {
    const label = from.parameters.find((item) => item.id === id)?.label;
    return (
      to.parameters.find((item) => item.id === id) ??
      to.parameters.find((item) => item.label === label)
    )?.id;
  };
  const place = (id: string, sites: string[]): string[] => {
    const offered = placesOf(to, id);
    return offered.find((item) => sitesKey(item) === sitesKey(sites)) ?? offered[0] ?? [];
  };
  const [x, y] = [partner(plane.x), partner(plane.y)];
  if (!x || !y || to.parameters.length !== from.parameters.length) return undefined;
  const fixed: Settings = {};
  for (const [id, setting] of Object.entries(plane.fixed)) {
    const other = partner(id);
    if (!other) return undefined;
    fixed[other] = { value: setting.value, sites: place(other, setting.sites) };
  }
  const text = from.cases.find((item) => item.id === plane.caseId)?.target;
  return {
    x,
    y,
    xSites: place(x, plane.xSites),
    ySites: place(y, plane.ySites),
    fixed,
    caseId:
      plane.caseId === undefined
        ? undefined
        : (
            to.cases.find((item) => item.id === plane.caseId) ??
            to.cases.find((item) => item.target === text)
          )?.id,
  };
}

/** The full setting of one cell. */
export function cellSettings(plane: Plane, x: number, y: number): Settings {
  return {
    ...plane.fixed,
    [plane.x]: { value: x, sites: plane.xSites },
    [plane.y]: { value: y, sites: plane.ySites },
  };
}
