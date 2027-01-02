import { ArrowLeftRight, Zap } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import * as api from "./api";
import { CellEvidence, CellReadings, TokenTrace } from "./CellEvidence";
import { CurveChart } from "./charts";
import {
  carryPlane,
  cellSettings,
  editsInOrder,
  type Lens,
  type Plane,
  placesOf,
  readTrial,
  rowsInPlane,
  type Surface,
  startingPlane,
  surface,
  surfaceLimit,
  uneven,
} from "./interaction";
import { NextTokens } from "./NextTokens";
import { Notice } from "./parts";
import { type Measure, measuresOf, sameSetting } from "./resultsModel";
import { StrengthPad, type Visit } from "./StrengthPad";
import styles from "./Surface.module.css";
import { cellText, LENSES, LensPicker, type Scale, ScaleKey, SurfaceGrid } from "./SurfaceGrid";
import { compact, decimalsFor } from "./strengths";
import type { ExperimentView, RunResults, RunSummary, Settings, TrialRow } from "./types";
import { CONDITION_LABELS, shortTime } from "./words";

/** What carries over when you look at another run: the view, and never the numbers. */
export interface SurfaceMemory {
  measure?: string;
  lens?: Lens;
  limit?: number;
  cell?: { x: number; y: number };
}

const nameOf = (experiment: ExperimentView, id: string): string =>
  experiment.parameters.find((item) => item.id === id)?.label ?? id;

const placeText = (experiment: ExperimentView, sites: string[]): string =>
  sites.length > 3
    ? `${sites.length} places together`
    : sites.map((id) => experiment.sites.find((site) => site.id === id)?.label ?? id).join(" + ");

/** Where an axis acts, with the token indexes it landed on. */
function axisText(experiment: ExperimentView, id: string, sites: string[]): string {
  const control = experiment.parameters.find((item) => item.id === id);
  if (!control) return "";
  const indexes = [
    ...new Set(
      experiment.cases.flatMap((item) => {
        const index = item.anchors[control.anchor]?.target;
        return index === null || index === undefined ? [] : [index];
      }),
    ),
  ].sort((a, b) => a - b);
  const token = indexes.length > 0 ? `, token ${indexes.slice(0, 4).join(", ")}` : "";
  return `${placeText(experiment, sites)}, at ${control.anchor_label}${token}`;
}

function scaleFor(found: Surface[], measure: Measure, lens: Lens, limit?: number): Scale {
  const natural = Math.max(0, ...found.map(surfaceLimit));
  const top = limit ?? natural;
  return {
    limit: top,
    digits: decimalsFor(natural),
    diverging: lens !== "raw" || measure.kind === "signed",
  };
}

const visitsOf = (found: Surface): Visit[] =>
  found.cells.flat().flatMap((cell) => {
    const trial = cell.contrasts[0]?.corners.here.trial;
    return trial === undefined ? [] : [{ x: cell.x, y: cell.y, value: cell.value, step: trial }];
  });

/** Random strengths share almost no rows or columns, so a grid would be nearly all gaps. */
function scattered(found: Surface): boolean {
  const places = found.xs.length * found.ys.length;
  return places > 60 && places > 4 * visitsOf(found).length;
}

/** The tested points of a random design, each where it was really tested. */
function ScatteredCells({
  found,
  names,
  scale,
  selected,
  onSelect,
}: {
  found: Surface;
  names: { x: string; y: string };
  scale: Scale;
  selected?: { x: number; y: number };
  onSelect: (x: number, y: number) => void;
}) {
  const visits = visitsOf(found);
  const axis = (label: string, levels: number[]) => ({
    label,
    minimum: Math.min(0, levels[0]),
    maximum: Math.max(0, levels[levels.length - 1]),
    marks: [0],
  });
  const [across, up] = [axis(names.x, found.xs), axis(names.y, found.ys)];
  const gap = (a: { x: number; y: number }, b: { x: number; y: number }) =>
    Math.hypot(
      (a.x - b.x) / (across.maximum - across.minimum || 1),
      (a.y - b.y) / (up.maximum - up.minimum || 1),
    );
  const nearest = (to: { x: number; y: number }, among: Visit[]) => {
    const found = [...among].sort((a, b) => gap(a, to) - gap(b, to))[0];
    if (found) onSelect(found.x, found.y);
  };
  const at = selected ?? visits[0];
  return (
    <StrengthPad
      x={across}
      y={up}
      requested={at}
      evaluated={at}
      pending={false}
      visits={visits}
      joined={false}
      scale={scale}
      onMove={(x, y) => nearest({ x, y }, visits)}
      onStep={(dx, dy) =>
        nearest(
          at,
          visits.filter((visit) => (visit.x - at.x) * dx + (visit.y - at.y) * dy > 0),
        )
      }
    />
  );
}

/** One run's surface, with its axes named and its controls kept outside the grid. */
function RunSurface({
  results,
  plane,
  found,
  measure,
  lens,
  scale,
  selected,
  heading,
  onSelect,
  onOpenTrial,
}: {
  results: RunResults;
  plane: Plane;
  found: Surface;
  measure: Measure;
  lens: Lens;
  scale: Scale;
  selected?: { x: number; y: number };
  heading?: string;
  onSelect: (x: number, y: number) => void;
  onOpenTrial?: (trial: number) => void;
}) {
  const { experiment, rows } = results;
  const controls = rows.filter(
    (row) =>
      (row.condition === "untouched" || row.condition === "self_patch") &&
      (plane.caseId === undefined || row.case === plane.caseId),
  );
  const origin = found.cells[found.ys.indexOf(0)]?.[found.xs.indexOf(0)];
  const rested = Object.values(plane.fixed).every((setting) => setting.value === 0);
  const untouched = controls.find(
    (row) => row.condition === "untouched" && row.case === origin?.contrasts[0]?.case,
  );
  const atOrigin = origin?.contrasts[0]?.corners.here.value;
  const atRest = untouched ? readTrial(measure, untouched, "rest").value : undefined;
  const spacing = [
    ...(uneven(found.xs) ? [nameOf(experiment, plane.x)] : []),
    ...(uneven(found.ys) ? [nameOf(experiment, plane.y)] : []),
  ];
  return (
    <div className={cx(styles, "run")}>
      {heading && <h4>{heading}</h4>}
      <p className={cx(styles, "axis")}>
        <b>↑ {nameOf(experiment, plane.y)}</b>{" "}
        <span>{axisText(experiment, plane.y, plane.ySites)}</span>
      </p>
      {scattered(found) ? (
        <ScatteredCells
          found={found}
          names={{ x: nameOf(experiment, plane.x), y: nameOf(experiment, plane.y) }}
          scale={scale}
          selected={selected}
          onSelect={onSelect}
        />
      ) : (
        <SurfaceGrid
          found={found}
          measure={measure}
          scale={scale}
          label={`${measure.label}, ${LENSES.find((item) => item.id === lens)?.label}: ${nameOf(experiment, plane.x)} across, ${nameOf(experiment, plane.y)} up${heading ? `, ${heading}` : ""}`}
          selected={selected}
          onSelect={onSelect}
          onOpen={(cell) => {
            const trial = cell.contrasts[0]?.corners.here.trial;
            if (trial !== undefined) onOpenTrial?.(trial);
          }}
        />
      )}
      <p className={cx(styles, "axis", "is-across")}>
        <b>{nameOf(experiment, plane.x)} →</b>{" "}
        <span>{axisText(experiment, plane.x, plane.xSites)}</span>
      </p>
      {spacing.length > 0 && (
        <p className={cx(styles, "aside")}>
          Cells are tested levels of {spacing.join(" and ")}, which are not evenly spaced.
        </p>
      )}
      {controls.length > 0 && (
        <div className={cx(styles, "controls")}>
          <span>Controls, outside the grid{lens === "raw" ? "" : " (raw values)"}</span>
          {controls.slice(0, 6).map((row) => {
            const reading = readTrial(measure, row, "the control");
            return (
              <button
                key={row.index}
                type="button"
                disabled={!onOpenTrial}
                title={reading.reason ?? `Open trial ${row.index}`}
                onClick={() => onOpenTrial?.(row.index)}
              >
                {CONDITION_LABELS[row.condition]}{" "}
                <b>{reading.value === undefined ? reading.state : compact(reading.value, 4)}</b>
              </button>
            );
          })}
          {rested && atOrigin !== undefined && atRest !== undefined && (
            <small>
              {atOrigin === atRest
                ? "The 0, 0 cell matches the untouched control exactly."
                : `The 0, 0 cell is ${compact(Math.abs(atOrigin - atRest), 6)} away from the untouched control.`}
            </small>
          )}
        </div>
      )}
    </div>
  );
}

/** Two strengths at once: the whole grid, and what stands behind the chosen cell. */
export function SurfaceExplorer({
  results,
  memory,
  onRemember,
  onOpenTrial,
  onPlay,
  onSelected,
}: {
  results: RunResults;
  memory: SurfaceMemory;
  onRemember: (memory: SurfaceMemory) => void;
  onOpenTrial: (trial: number) => void;
  onPlay: (start: { case: string; settings: Settings }) => void;
  /** The setting under the cursor, for marking its rows in the trial list. */
  onSelected?: (settings: Settings | undefined) => void;
}) {
  const { experiment, rows, run } = results;
  const [chosenPlane, setChosenPlane] = useState<Plane>();
  const [siblings, setSiblings] = useState<RunSummary[]>([]);
  const [besideId, setBesideId] = useState("");
  const [beside, setBeside] = useState<RunResults>();
  const [error, setError] = useState<string>();
  const [along, setAlong] = useState<"x" | "y">("x");

  const plane = useMemo(
    () => chosenPlane ?? startingPlane(experiment, rows),
    [chosenPlane, experiment, rows],
  );
  const measures = useMemo(
    () => measuresOf(results).filter((item) => !item.id.startsWith("change:")),
    [results],
  );
  const measure = measures.find((item) => item.id === memory.measure) ?? measures[0];
  const lens = memory.lens ?? "raw";
  const names = plane && {
    x: nameOf(experiment, plane.x),
    y: nameOf(experiment, plane.y),
  };
  const found = useMemo(
    () =>
      plane && measure
        ? surface(rows, plane, measure, lens, {
            x: nameOf(experiment, plane.x),
            y: nameOf(experiment, plane.y),
          })
        : undefined,
    [experiment, lens, measure, plane, rows],
  );
  const facing = useMemo(
    () => (beside && plane ? carryPlane(plane, experiment, beside.experiment) : undefined),
    [beside, experiment, plane],
  );
  const other = useMemo(
    () =>
      beside && facing && measure
        ? surface(beside.rows, facing, measure, lens, {
            x: nameOf(beside.experiment, facing.x),
            y: nameOf(beside.experiment, facing.y),
          })
        : undefined,
    [beside, facing, lens, measure],
  );

  useEffect(() => {
    let current = true;
    api
      .fetchRuns()
      .then(
        ({ runs }) =>
          current &&
          setSiblings(
            runs.filter((item) => item.id !== run.id && item.title === run.title).slice(0, 20),
          ),
      )
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [run.id, run.title]);
  useEffect(() => {
    setBeside(undefined);
    setError(undefined);
    if (!besideId) return;
    const controller = new AbortController();
    api
      .fetchResults(besideId, controller.signal)
      .then(setBeside)
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) {
          setError(reason instanceof Error ? reason.message : String(reason));
        }
      });
    return () => controller.abort();
  }, [besideId]);

  const wanted = memory.cell;
  // Until someone picks a cell, show the far corner, where both edits are strongest. A random
  // design has nothing there, so it starts at the first point it tested.
  const loose = found && scattered(found) ? visitsOf(found) : undefined;
  const picked = loose
    ? (loose.find((visit) => visit.x === wanted?.x && visit.y === wanted?.y) ?? loose[0])
    : found && found.xs.length > 0
      ? {
          x: wanted && found.xs.includes(wanted.x) ? wanted.x : found.xs[found.xs.length - 1],
          y: wanted && found.ys.includes(wanted.y) ? wanted.y : found.ys[found.ys.length - 1],
        }
      : undefined;
  const [pickedX, pickedY] = [picked?.x, picked?.y];
  const settings = useMemo(
    () =>
      plane && pickedX !== undefined && pickedY !== undefined
        ? cellSettings(plane, pickedX, pickedY)
        : undefined,
    [plane, pickedX, pickedY],
  );
  useEffect(() => onSelected?.(settings), [onSelected, settings]);

  if (!plane || !measure || !found || !names) return null;
  const order = editsInOrder(experiment);
  const shownCell = picked && found.cells[found.ys.indexOf(picked.y)][found.xs.indexOf(picked.x)];
  const scale = scaleFor(other ? [found, other] : [found], measure, lens, memory.limit);
  const cellRows: TrialRow[] = settings
    ? rowsInPlane(rows, plane).filter((row) =>
        Object.keys(settings).every((id) => sameSetting(row.settings[id], settings[id])),
      )
    : [];
  // A trial still waiting has nothing to fetch yet.
  const trial = shownCell?.contrasts.find(
    ({ corners }) => corners.here.trial !== undefined && corners.here.state !== "waiting",
  )?.corners.here.trial;
  const states = [
    ...new Set(
      [found, ...(other ? [other] : [])].flatMap((item) =>
        item.cells.flat().flatMap((cell) => (cell.value === undefined ? [cell.state] : [])),
      ),
    ),
  ];
  const searched = experiment.cases.filter((item) => item.split === "search");
  const select = (x: number, y: number) => onRemember({ ...memory, cell: { x, y } });
  const reface = (next: Partial<Plane>) => setChosenPlane({ ...plane, ...next });
  const face = (x: string, y: string) => {
    const next = startingPlane(experiment, rows, [x, y]);
    if (next) setChosenPlane({ ...next, caseId: plane.caseId });
    onRemember({ ...memory, cell: undefined });
  };
  const levelsOf = (id: string) =>
    [...new Set(rows.flatMap((row) => (row.settings[id] ? [row.settings[id].value] : [])))].sort(
      (a, b) => a - b,
    );
  const matching = other?.cells.flat().find((cell) => cell.x === picked?.x && cell.y === picked?.y);

  const levels = along === "x" ? found.ys : found.xs;
  const holding = along === "x" ? picked?.y : picked?.x;
  const slices = levels.map((level, index) => ({
    id: String(level),
    label: `${along === "x" ? names.y : names.x} at ${compact(level)}`,
    color: "#138759",
    muted: level !== holding,
    points: (along === "x" ? found.cells[index] : found.cells.map((line) => line[index])).flatMap(
      (cell) =>
        cell.value === undefined
          ? []
          : [
              {
                value: along === "x" ? cell.x : cell.y,
                mean: cell.value,
                low: cell.value,
                high: cell.value,
                trials: [],
              },
            ],
    ),
  }));

  return (
    <section className={cx(styles, "explorer")} aria-label="Both strengths at once">
      <div className={cx(styles, "bar")}>
        <label>
          <span>Show</span>
          <select
            value={measure.id}
            onChange={(event) => onRemember({ ...memory, measure: event.target.value })}
          >
            {measures.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <LensPicker lens={lens} onChange={(next) => onRemember({ ...memory, lens: next })} />
        {order.length === 2 ? (
          <button type="button" onClick={() => face(plane.y, plane.x)} title="Swap the two axes">
            <ArrowLeftRight size={13} /> Swap axes
          </button>
        ) : (
          (["x", "y"] as const).map((axis) => (
            <label key={axis}>
              <span>{axis === "x" ? "Across" : "Up"}</span>
              <select
                value={plane[axis]}
                onChange={(event) => {
                  const next = event.target.value;
                  const kept = axis === "x" ? plane.y : plane.x;
                  const rest = kept === next ? plane[axis] : kept;
                  face(axis === "x" ? next : rest, axis === "x" ? rest : next);
                }}
              >
                {order.map((id) => (
                  <option key={id} value={id}>
                    {nameOf(experiment, id)}
                  </option>
                ))}
              </select>
            </label>
          ))
        )}
        {(["x", "y"] as const).map((axis) => {
          const places = placesOf(experiment, plane[axis]);
          const sites = axis === "x" ? plane.xSites : plane.ySites;
          return (
            places.length > 1 && (
              <label key={`${axis}-place`}>
                <span>{names[axis]} at</span>
                <select
                  value={sites.join("+")}
                  onChange={(event) => {
                    const next = places.find((item) => item.join("+") === event.target.value);
                    if (next) reface(axis === "x" ? { xSites: next } : { ySites: next });
                  }}
                >
                  {places.map((item) => (
                    <option key={item.join("+")} value={item.join("+")}>
                      {placeText(experiment, item)}
                    </option>
                  ))}
                </select>
              </label>
            )
          );
        })}
        {searched.length > 1 && (
          <label>
            <span>Case</span>
            <select
              value={plane.caseId ?? ""}
              onChange={(event) => reface({ caseId: event.target.value || undefined })}
            >
              {searched.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.target}
                </option>
              ))}
              <option value="">Average of all {searched.length}</option>
            </select>
          </label>
        )}
        {siblings.length > 0 && (
          <label>
            <span>Beside</span>
            <select value={besideId} onChange={(event) => setBesideId(event.target.value)}>
              <option value="">no other run</option>
              {siblings.map((item) => (
                <option key={item.id} value={item.id}>
                  {shortTime(item.created_at)},{" "}
                  {item.experiment_digest === run.experiment_digest
                    ? `same experiment on ${item.worker_label}`
                    : `experiment ${item.experiment_digest.slice(0, 8)}`}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      {Object.keys(plane.fixed).length > 0 && (
        <div className={cx(styles, "bar", "held")}>
          <span>Every other edit is held at</span>
          {Object.entries(plane.fixed).map(([id, setting]) => {
            const change = (next: Partial<typeof setting>) =>
              reface({ fixed: { ...plane.fixed, [id]: { ...setting, ...next } } });
            const places = placesOf(experiment, id);
            return (
              <label key={id}>
                <span>{nameOf(experiment, id)}</span>
                <select
                  value={setting.value}
                  onChange={(event) => change({ value: Number(event.target.value) })}
                >
                  {levelsOf(id).map((level) => (
                    <option key={level} value={level}>
                      {compact(level)}
                    </option>
                  ))}
                </select>
                {places.length > 1 ? (
                  <select
                    aria-label={`Place of ${nameOf(experiment, id)}`}
                    value={setting.sites.join("+")}
                    onChange={(event) =>
                      change({
                        sites:
                          places.find((item) => item.join("+") === event.target.value) ??
                          setting.sites,
                      })
                    }
                  >
                    {places.map((item) => (
                      <option key={item.join("+")} value={item.join("+")}>
                        {placeText(experiment, item)}
                      </option>
                    ))}
                  </select>
                ) : (
                  <small>{placeText(experiment, setting.sites)}</small>
                )}
              </label>
            );
          })}
        </div>
      )}
      {error && <Notice tone="error">{error}</Notice>}
      {beside && !facing && (
        <Notice tone="warning">
          That run does not have the same edits, so it has no surface to match.
        </Notice>
      )}
      <p className={cx(styles, "meaning")}>
        {measure.meaning} {lens !== "raw" && LENSES.find((item) => item.id === lens)?.explain}
      </p>
      <div className={cx(styles, "split")}>
        <div>
          <div className={cx(styles, "runs", other && "is-pair")}>
            <RunSurface
              results={results}
              plane={plane}
              found={found}
              measure={measure}
              lens={lens}
              scale={scale}
              selected={picked}
              heading={other ? `This run, ${shortTime(run.created_at)}` : undefined}
              onSelect={select}
              onOpenTrial={onOpenTrial}
            />
            {beside && facing && other && (
              <RunSurface
                results={beside}
                plane={facing}
                found={other}
                measure={measure}
                lens={lens}
                scale={scale}
                selected={picked}
                heading={`Beside it, ${shortTime(beside.run.created_at)}`}
                onSelect={select}
              />
            )}
          </div>
          <div className={cx(styles, "bar", "scale")}>
            <ScaleKey scale={scale} unit={measure.unit ?? ""} states={states} />
            <label title="Fix the color scale to compare pictures. Empty fits the data.">
              <span>Scale to ±</span>
              <input
                type="number"
                aria-label="Color scale limit"
                min={0}
                step="any"
                placeholder="fit"
                value={memory.limit ?? ""}
                onChange={(event) => {
                  const limit = Number(event.target.value);
                  onRemember({ ...memory, limit: limit > 0 ? limit : undefined });
                }}
              />
            </label>
          </div>
        </div>
        <aside className={cx(styles, "cell")} aria-label="Selected cell">
          {shownCell && (
            <>
              <header>
                <small>
                  {names.x} {compact(shownCell.x)}, {names.y} {compact(shownCell.y)}
                </small>
                <strong>
                  {shownCell.value === undefined
                    ? "No number"
                    : cellText(shownCell.value, { ...scale, digits: Math.max(4, scale.digits) })}
                  {shownCell.value !== undefined && measure.unit && <small> {measure.unit}</small>}
                </strong>
                <span>
                  {measure.label}, {LENSES.find((item) => item.id === lens)?.label.toLowerCase()}
                </span>
              </header>
              <CellEvidence
                cell={shownCell}
                measure={measure}
                lens={lens}
                names={names}
                onOpenTrial={onOpenTrial}
              />
              {other && (
                <p>
                  The other run has{" "}
                  <b>
                    {matching?.value === undefined
                      ? "no number"
                      : cellText(matching.value, { ...scale, digits: Math.max(4, scale.digits) })}
                  </b>{" "}
                  at this cell.
                </p>
              )}
              <CellReadings
                rows={cellRows}
                measures={measures}
                current={measure.id}
                onMeasure={(id) => onRemember({ ...memory, measure: id })}
              />
              {trial !== undefined && (
                <>
                  <NextTokens runId={run.id} trial={trial} />
                  <TokenTrace runId={run.id} trial={trial} experiment={experiment} />
                  <div className={cx(styles, "bar")}>
                    <button type="button" onClick={() => onOpenTrial(trial)}>
                      Open trial {trial}
                    </button>
                    {settings && (
                      <button
                        type="button"
                        onClick={() =>
                          onPlay({
                            case: shownCell.contrasts[0]?.case ?? searched[0]?.id ?? "",
                            settings,
                          })
                        }
                      >
                        <Zap size={13} /> Play from here
                      </button>
                    )}
                  </div>
                </>
              )}
            </>
          )}
        </aside>
      </div>
      <div className={cx(styles, "slices")}>
        <div className={cx(styles, "bar")}>
          <label>
            <span>Slice along</span>
            <select value={along} onChange={(event) => setAlong(event.target.value as "x" | "y")}>
              <option value="x">{names.x}</option>
              <option value="y">{names.y}</option>
            </select>
          </label>
          <label>
            <span>holding {along === "x" ? names.y : names.x} at</span>
            <select
              value={holding}
              onChange={(event) => {
                const level = Number(event.target.value);
                if (picked)
                  select(
                    ...((along === "x" ? [picked.x, level] : [level, picked.y]) as [
                      number,
                      number,
                    ]),
                  );
              }}
            >
              {levels.map((level) => (
                <option key={level} value={level}>
                  {compact(level)}
                </option>
              ))}
            </select>
          </label>
        </div>
        <CurveChart
          title={`${measure.label}${lens === "raw" ? "" : lens === "change" ? ", change from 0, 0" : ", interaction"}`}
          xLabel={`Strength of ${along === "x" ? names.x : names.y}`}
          yLabel={measure.unit ?? ""}
          series={slices}
          mutedLabel={`other tested levels of ${along === "x" ? names.y : names.x}`}
          selected={along === "x" ? picked?.x : picked?.y}
          onSelect={(value) => {
            if (!picked) return;
            if (along === "x") select(value, picked.y);
            else select(picked.x, value);
          }}
          height={230}
        />
      </div>
    </section>
  );
}
