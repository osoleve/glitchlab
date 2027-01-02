import { useEffect, useState } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import * as api from "./api";
import { type Corner, type Lens, readTrial, type SurfaceCell } from "./interaction";
import type { Measure } from "./resultsModel";
import styles from "./Surface.module.css";
import { STATE_MARKS } from "./SurfaceGrid";
import { compact, signed } from "./strengths";
import type { ExperimentView, TrialRow, TrialScores } from "./types";
import { visibleText } from "./words";

const NEEDED: Record<Lens, Corner[]> = {
  raw: ["here"],
  change: ["here", "origin"],
  interaction: ["here", "xOnly", "yOnly", "origin"],
};

const SIGNS: Record<Corner, string> = { here: "", xOnly: "−", yOnly: "−", origin: "+" };

const exact = (value: number): string => value.toFixed(6).replace("-", "−");

/** The cells a number came from, and the sum that made it. */
export function CellEvidence({
  cell,
  measure,
  lens,
  names,
  onOpenTrial,
}: {
  cell: SurfaceCell;
  measure: Measure;
  lens: Lens;
  names: { x: string; y: string };
  onOpenTrial?: (trial: number) => void;
}) {
  const [group, setGroup] = useState(0);
  const contrast = cell.contrasts[Math.min(group, cell.contrasts.length - 1)];
  const unit = measure.unit ?? "";
  if (!contrast) return <p className={cx(styles, "why")}>{cell.reason}</p>;
  const labels: Record<Corner, [string, string]> = {
    here: ["Both edits", `${compact(cell.x)}, ${compact(cell.y)}`],
    xOnly: [`Only ${names.x}`, `${compact(cell.x)}, 0`],
    yOnly: [`Only ${names.y}`, `0, ${compact(cell.y)}`],
    origin: ["Neither", "0, 0"],
  };
  if (lens === "raw") labels.here[0] = "Measured here";
  const needed = NEEDED[lens];
  const onAxis = lens === "interaction" && (cell.x === 0 || cell.y === 0);
  return (
    <div className={cx(styles, "evidence")}>
      {cell.contrasts.length > 1 && (
        <p>
          <label>
            <select
              aria-label="Matched group"
              value={Math.min(group, cell.contrasts.length - 1)}
              onChange={(event) => setGroup(Number(event.target.value))}
            >
              {cell.contrasts.map((item, index) => (
                <option key={item.key} value={index}>
                  Group {index + 1} of {cell.contrasts.length}
                  {item.value === undefined ? ", not usable" : `: ${signed(item.value, 3)}`}
                </option>
              ))}
            </select>
          </label>{" "}
          The cell averages {cell.eligible} of {cell.contrasts.length} matched groups.
        </p>
      )}
      <table aria-label="Where this number comes from">
        <tbody>
          {needed.map((corner) => {
            const reading = contrast.corners[corner];
            const sign = lens === "change" && corner === "origin" ? "−" : SIGNS[corner];
            return (
              <tr key={corner} className={cx(styles, reading.value === undefined && "is-blocked")}>
                <td>{sign}</td>
                <th scope="row">
                  {labels[corner][0]} <small>({labels[corner][1]})</small>
                </th>
                <td>
                  {reading.trial !== undefined &&
                    (onOpenTrial ? (
                      <button type="button" onClick={() => onOpenTrial(reading.trial ?? 0)}>
                        trial {reading.trial}
                      </button>
                    ) : (
                      `step ${reading.trial + 1}`
                    ))}
                </td>
                <td>
                  {reading.value === undefined
                    ? STATE_MARKS[reading.state].label.toLowerCase()
                    : exact(reading.value)}
                </td>
              </tr>
            );
          })}
          {needed.length > 1 && (
            <tr className={cx(styles, "total")}>
              <td>=</td>
              <th scope="row">{lens === "change" ? "Change" : "Interaction"}</th>
              <td>{unit}</td>
              <td>{contrast.value === undefined ? "not available" : exact(contrast.value)}</td>
            </tr>
          )}
        </tbody>
      </table>
      {contrast.reason && <p className={cx(styles, "why")}>{contrast.reason}</p>}
      {lens === "interaction" && contrast.value !== undefined && (
        <p>
          {onAxis
            ? "One strength is 0 here, so there is nothing to interact with. This is 0 by definition."
            : Math.abs(contrast.value) < 1e-9
              ? "The two edits simply add up here."
              : `Together they left ${measure.label} ${exact(Math.abs(contrast.value))} ${unit} ${contrast.value < 0 ? "below" : "above"} the sum of their separate effects. That is a departure from additivity on this scale. It does not say which path inside the model carried it.`}
        </p>
      )}
    </div>
  );
}

/** Everything else measured at the same cell, so the chosen quantity is not read alone. */
export function CellReadings({
  rows,
  measures,
  current,
  onMeasure,
}: {
  rows: TrialRow[];
  measures: Measure[];
  current: string;
  onMeasure: (id: string) => void;
}) {
  return (
    <ul className={cx(styles, "readings")} aria-label="Measured at this cell">
      {measures
        .filter((measure) => !measure.secondary || measure.id === current)
        .map((measure) => {
          const readings = rows.map((row) => readTrial(measure, row, "this cell"));
          const values = readings.flatMap((item) => (item.value === undefined ? [] : [item.value]));
          const mean = values.reduce((total, value) => total + value, 0) / values.length;
          return (
            <li key={measure.id}>
              <button
                type="button"
                aria-pressed={measure.id === current}
                title={`Show ${measure.label} on the surface`}
                onClick={() => onMeasure(measure.id)}
              >
                <span>{measure.label}</span>
                <b>
                  {values.length === 0
                    ? STATE_MARKS[readings[0]?.state ?? "missing"].label.toLowerCase()
                    : measure.kind === "signed"
                      ? signed(mean, 3)
                      : compact(mean, 4)}
                </b>
              </button>
            </li>
          );
        })}
    </ul>
  );
}

/** Follow group scores down to the raw score of every word in them. */
export function TokenTrace({
  runId,
  trial,
  experiment,
}: {
  runId: string;
  trial: number;
  experiment: ExperimentView;
}) {
  const [open, setOpen] = useState(false);
  const [found, setFound] = useState<TrialScores>();
  const [error, setError] = useState<string>();
  useEffect(() => {
    if (!open) return;
    let current = true;
    setFound(undefined);
    setError(undefined);
    api
      .fetchTrialScores(runId, trial)
      .then((scores) => current && setFound(scores))
      .catch((reason: unknown) => current && setError(String(reason)));
    return () => {
      current = false;
    };
  }, [open, runId, trial]);
  const score = experiment.score_space === "logit" ? "logit" : "log probability";
  return (
    <details
      className={cx(styles, "trace")}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>Raw token scores in trial {trial}</summary>
      {error && <p className={cx(styles, "why")}>{error}</p>}
      {found?.unavailable && <p className={cx(styles, "why")}>{found.unavailable}</p>}
      {found?.groups.map((group) => (
        <table key={group.id} aria-label={`${group.label} words`}>
          <thead>
            <tr>
              <th scope="col">{group.label}</th>
              <th scope="col">token</th>
              <th scope="col">{score}</th>
            </tr>
          </thead>
          <tbody>
            {group.words.map((word) => (
              <tr key={word.token_ids.join()}>
                <th scope="row">
                  <code>{word.text ? visibleText(word.text) : "·"}</code>
                </th>
                <td>{word.token_ids.join(", ")}</td>
                <td>{exact(word.after)}</td>
              </tr>
            ))}
            <tr className={cx(styles, "total")}>
              <th scope="row" colSpan={2}>
                log of the summed exponentials
              </th>
              <td>{exact(group.after)}</td>
            </tr>
          </tbody>
        </table>
      ))}
    </details>
  );
}
