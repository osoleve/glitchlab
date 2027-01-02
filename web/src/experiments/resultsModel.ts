import type { Series } from "./charts";
import type { ExperimentView, RunResults, Settings, StepRecord, TrialRow } from "./types";
import { QUANTITY_LABELS, QUANTITY_MEANINGS, QUANTITY_UNITS } from "./words";

/** Something a trial can be plotted by. */
export interface Measure {
  id: string;
  label: string;
  /** Signed measures are drawn around zero. Amounts start at zero. */
  kind: "signed" | "amount";
  read: (row: TrialRow) => number | undefined;
  /** The reward needs a verified score. Everything else only needs sound measurements. */
  usesScore?: boolean;
  unit?: string;
  /** Worth offering, but left out of short lists. */
  secondary?: boolean;
  /** What a larger number means, in a sentence. */
  meaning?: string;
}

export interface CurvePoint {
  value: number;
  mean: number;
  low: number;
  high: number;
  trials: number[];
}

/** Every measure an experiment offers, most useful first. */
export function measuresOf(
  results: Pick<RunResults, "experiment" | "rows" | "baselines">,
): Measure[] {
  const { experiment, rows, baselines } = results;
  const measures: Measure[] = [];
  const space = experiment.score_space === "logit" ? "log-score" : "log-probability";
  if (experiment.has_objective) {
    measures.push({
      id: "reward",
      label: "Reward",
      kind: "signed",
      read: (row) => row.reward ?? undefined,
      usesScore: true,
      unit: "reward",
      meaning:
        "What the objective pays: distance closed toward its goals, minus its prices. Checked against the measurements. Higher is better.",
    });
  }
  const ids = Object.keys(experiment.outcomes);
  // Comparisons the objective makes come first, then the other pairs.
  const pairs = [
    ...experiment.relations.map((item) => [item.a, item.b]),
    ...(ids.length <= 6 ? ids.flatMap((a, i) => ids.slice(i + 1).map((b) => [a, b])) : []),
  ];
  const seen = new Set<string>();
  for (const [index, [a, b]] of pairs.entries()) {
    if (seen.has(`${a}:${b}`) || seen.has(`${b}:${a}`)) continue;
    seen.add(`${a}:${b}`);
    const [first, second] = [experiment.outcomes[a], experiment.outcomes[b]];
    measures.push({
      id: `gap:${a}:${b}`,
      label: `${first} − ${second}`,
      kind: "signed",
      read: (row) => difference(row.outcomes[a], row.outcomes[b]),
      secondary: experiment.relations.length > 0 && index >= experiment.relations.length,
      unit: "nats",
      meaning: `How far the ${first} ${space} is above the ${second} one. Positive favors ${first}. This is measured directly and is not the reward.`,
    });
  }
  for (const [id, label] of Object.entries(experiment.outcomes)) {
    measures.push({
      id: `score:${id}`,
      label: `${label} score`,
      kind: "signed",
      read: (row) => row.outcomes[id],
      unit: "nats",
      meaning: `Log-sum-exp of the next-token ${space === "log-score" ? "logits" : "log probabilities"} of every ${label} word. Higher means the model leans toward them.`,
    });
  }
  for (const [id, label] of Object.entries(experiment.outcomes)) {
    measures.push({
      id: `change:${id}`,
      label: `Change in ${label}`,
      kind: "signed",
      read: (row) => difference(row.outcomes[id], baselines[row.case]?.before.outcomes[id]),
      unit: "nats",
      meaning: `${label} score minus its untouched value.`,
    });
  }
  const quantities = new Set(rows.flatMap((row) => Object.keys(row.quantities ?? {})));
  for (const id of ["unrelated_drift", ...quantities]) {
    if (!quantities.delete(id)) continue;
    measures.push({
      id,
      label: QUANTITY_LABELS[id] ?? id,
      kind: "amount",
      read: (row) => row.quantities[id],
      secondary: id !== "unrelated_drift",
      unit: QUANTITY_UNITS[id] ?? "",
      meaning: QUANTITY_MEANINGS[id],
    });
  }
  for (const place of experiment.watched ?? []) {
    measures.push({
      id: `watch:${place.id}`,
      label: `${place.label}: movement`,
      kind: "amount",
      read: (row) => row.observations?.[place.id]?.displacement_norm,
      unit: "activation units",
      meaning: `How far the watched state at ${place.site} ended from where it was untouched. Zero means it did not move.`,
    });
  }
  return measures;
}

function difference(left?: number, right?: number): number | undefined {
  return left === undefined || right === undefined ? undefined : left - right;
}

const sitesKey = (sites: readonly string[]): string => [...sites].sort().join("+");

export function sameSetting(
  left: { value: number; sites: string[] } | undefined,
  right: { value: number; sites: string[] } | undefined,
): boolean {
  return (
    left?.value === right?.value && sitesKey(left?.sites ?? []) === sitesKey(right?.sites ?? [])
  );
}

/** Keep the trials where every control but one is at the chosen setting. */
export function rowsHolding(
  rows: TrialRow[],
  free: string,
  held: Settings,
  caseId: string | undefined,
): TrialRow[] {
  return rows.filter(
    (row) =>
      (caseId === undefined || row.case === caseId) &&
      Object.keys(held).every(
        (name) => name === free || sameSetting(row.settings[name], held[name]),
      ),
  );
}

/** Average a measure over cases at each strength, keeping the spread. */
export function curve(
  rows: TrialRow[],
  parameter: string,
  sites: string[],
  measure: Measure,
  condition: TrialRow["condition"] = "edit",
): CurvePoint[] {
  const groups = new Map<number, { total: number; low: number; high: number; trials: number[] }>();
  for (const row of rows) {
    const setting = row.settings[parameter];
    const amount = measure.read(row);
    if (row.condition !== condition || !setting || amount === undefined) continue;
    if (sitesKey(setting.sites) !== sitesKey(sites)) continue;
    const group = groups.get(setting.value);
    if (group) {
      group.total += amount;
      group.low = Math.min(group.low, amount);
      group.high = Math.max(group.high, amount);
      group.trials.push(row.index);
    } else {
      groups.set(setting.value, { total: amount, low: amount, high: amount, trials: [row.index] });
    }
  }
  return [...groups]
    .map(([value, group]) => ({
      value,
      mean: group.total / group.trials.length,
      low: group.low,
      high: group.high,
      trials: group.trials,
    }))
    .sort((left, right) => left.value - right.value);
}

/** The distinct places one control was tried, in model order. */
export function placesTried(experiment: ExperimentView, parameter: string): string[][] {
  const control = experiment.parameters.find((item) => item.id === parameter);
  if (!control) return [];
  return control.site_mode === "together" ? [control.sites] : control.sites.map((site) => [site]);
}

/** The response at the chosen place, what a random push does there, and every other place. */
export function responseSeries(
  experiment: ExperimentView,
  rows: TrialRow[],
  parameter: string,
  place: string[],
  measure: Measure,
): Series[] {
  const name = (sites: string[]) =>
    sites.length > 3
      ? `${sites.length} places together`
      : sites.map((id) => experiment.sites.find((site) => site.id === id)?.label ?? id).join(" + ");
  const random = curve(rows, parameter, place, measure, "random_direction");
  return [
    ...placesTried(experiment, parameter)
      .filter((sites) => sitesKey(sites) !== sitesKey(place))
      .map((sites) => ({
        id: sitesKey(sites),
        label: name(sites),
        color: "",
        muted: true,
        points: curve(rows, parameter, sites, measure),
      })),
    {
      id: "edit",
      label: name(place),
      color: "#138759",
      points: curve(rows, parameter, place, measure),
    },
    ...(random.length > 0
      ? [
          {
            id: "random",
            label: "Random push of the same size",
            color: "#8f5bb8",
            points: random,
          },
        ]
      : []),
  ];
}

/** Read recorded play as trials, so one chart serves both. */
export function rowsFromSteps(steps: StepRecord[]): TrialRow[] {
  return steps.flatMap((step, index) => {
    const seen = step.observation;
    if (!seen) return [];
    const action = step.action as unknown as {
      case: string;
      settings: Settings;
      condition: TrialRow["condition"];
      seed?: number;
    };
    return [
      {
        index,
        key: seen.result_sha256,
        case: action.case,
        condition: action.condition ?? "edit",
        pair: "",
        draw: 0,
        seed: action.seed ?? 0,
        settings: action.settings,
        status: "completed",
        error: null,
        verdict: step.verdict,
        reward: step.verdict?.reward ?? null,
        admissible: step.verdict?.admissible ?? false,
        contributions: {},
        outcomes: seen.measurements.after.outcomes,
        probabilities: seen.measurements.after.probabilities,
        quantities: seen.measurements.quantities,
        observations: seen.measurements.observations,
      },
    ];
  });
}

/** Round limits outward to tidy tick positions. */
export function niceTicks(low: number, high: number, wanted = 5): number[] {
  if (low === high) {
    const pad = Math.abs(low) || 1;
    return niceTicks(low - pad / 2, high + pad / 2, wanted);
  }
  const raw = (high - low) / wanted;
  const size = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((unit) => unit * size).find((unit) => unit >= raw) ?? raw;
  const first = Math.floor(low / step + 1e-9);
  const last = Math.ceil(high / step - 1e-9);
  return Array.from({ length: last - first + 1 }, (_, index) =>
    Number(((first + index) * step).toPrecision(12)),
  );
}

/** Describe a full setting in one line. */
export function settingText(
  settings: Settings,
  experiment: ExperimentView,
  format: (value: number) => string,
): string {
  const names = new Map(experiment.sites.map((site) => [site.id, site.label]));
  const parts = experiment.parameters
    .filter((parameter) => settings[parameter.id])
    .map((parameter) => {
      const setting = settings[parameter.id];
      const sites = setting.sites.map((site) => names.get(site) ?? site);
      const where = sites.length > 3 ? `${sites.length} places` : sites.join(" + ");
      const name = experiment.parameters.length > 1 ? `${parameter.label}: ` : "";
      return `${name}${where} at ${format(setting.value)}`;
    });
  return parts.join(", ") || "No edit";
}

/** Blue above zero, red below it, and gray in the middle, by distance from zero. */
export function divergingColor(value: number, limit: number): string {
  const share = limit > 0 ? Math.min(1, Math.abs(value) / limit) : 0;
  const pole = value >= 0 ? "#2b78c2" : "#d9532f";
  // Stopping short of full strength keeps dark text readable on every cell.
  return `color-mix(in oklab, ${pole} ${Math.round(share * 76)}%, #e9eae1)`;
}

/** One hue, from the surface up. */
export function amountColor(value: number, limit: number): string {
  const share = limit > 0 ? Math.min(1, Math.max(0, value) / limit) : 0;
  return `color-mix(in oklab, #138759 ${Math.round(share * 76)}%, #ebefe3)`;
}

/** Word groups keep one color everywhere, in a fixed order checked for color blindness. */
const SERIES = [
  "#138759",
  "#8f5bb8",
  "#dd5a33",
  "#2b78c2",
  "#b27c00",
  "#c2468a",
  "#5f8f1f",
  "#6a5fc1",
];

export function outcomeColor(experiment: ExperimentView, id: string): string {
  return SERIES[Object.keys(experiment.outcomes).indexOf(id)] ?? "#6b7d73";
}
