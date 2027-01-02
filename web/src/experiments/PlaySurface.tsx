import { LoaderCircle, Target } from "lucide-react";
import { useState } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import { CellEvidence } from "./CellEvidence";
import {
  editsInOrder,
  type Lens,
  type Plane,
  placesOf,
  rowsInPlane,
  surfaceCell,
} from "./interaction";
import type { Measure } from "./resultsModel";
import { type PadAxis, StrengthPad, type Visit } from "./StrengthPad";
import styles from "./Surface.module.css";
import { LENSES, LensPicker, type Scale, ScaleKey } from "./SurfaceGrid";
import { compact, decimalsFor } from "./strengths";
import type { ExperimentView, Settings, TrialRow } from "./types";

/** The pad in Play, and the sum behind the point it last measured. */
export function PlaySurface({
  experiment,
  rows,
  measures,
  caseId,
  requested,
  evaluated,
  pending,
  disabled,
  measureId,
  onMeasure,
  onMove,
  onMeasureCorners,
}: {
  experiment: ExperimentView;
  /** Every recorded step, as trials. Only these are ever drawn. */
  rows: TrialRow[];
  measures: Measure[];
  caseId: string;
  requested: Settings;
  evaluated?: Settings;
  pending: boolean;
  disabled: boolean;
  measureId?: string;
  onMeasure: (id: string) => void;
  onMove: (settings: Settings) => void;
  /** Visit these settings, then come back. */
  onMeasureCorners: (settings: Settings[]) => void;
}) {
  const order = editsInOrder(experiment);
  const [axes, setAxes] = useState<[string, string]>([order[0], order[1]]);
  const [lens, setLens] = useState<Lens>("raw");
  const measure = measures.find((item) => item.id === measureId) ?? measures[0];
  const [xId, yId] = axes;
  const control = (id: string) => experiment.parameters.find((item) => item.id === id);
  const [across, up] = [control(xId), control(yId)];
  if (!measure || !across || !up) return null;
  const sitesOf = (settings: Settings, id: string) =>
    settings[id]?.sites ?? placesOf(experiment, id)[0] ?? [];
  // The picture belongs to what was measured last, so its held edits are those of that step.
  const basis = evaluated ?? requested;
  const plane: Plane = {
    x: xId,
    y: yId,
    xSites: sitesOf(basis, xId),
    ySites: sitesOf(basis, yId),
    fixed: Object.fromEntries(Object.entries(basis).filter(([id]) => id !== xId && id !== yId)),
    caseId,
  };
  const names = { x: across.label, y: up.label };
  const inside = rowsInPlane(rows, plane);
  const cellAt = (x: number, y: number) => surfaceCell(inside, plane, measure, lens, x, y, names);
  const visits: Visit[] = inside.map((row) => {
    const [x, y] = [row.settings[xId].value, row.settings[yId].value];
    return { x, y, step: row.index, value: cellAt(x, y).value };
  });
  const limit = Math.max(0, ...visits.map((visit) => Math.abs(visit.value ?? 0)));
  const scale: Scale = {
    limit,
    digits: decimalsFor(limit),
    diverging: lens !== "raw" || measure.kind === "signed",
  };
  const axis = (id: string): PadAxis => {
    const found = control(id);
    return {
      label: found?.label ?? id,
      minimum: found?.minimum ?? 0,
      maximum: found?.maximum ?? 1,
      marks: found?.values ?? [],
    };
  };
  const at = { x: basis[xId]?.value ?? 0, y: basis[yId]?.value ?? 0 };
  const cell = cellAt(at.x, at.y);
  const corners = cell.contrasts[0]?.corners;
  const wanted: [number, number][] =
    lens === "interaction"
      ? [
          [at.x, 0],
          [0, at.y],
          [0, 0],
        ]
      : lens === "change"
        ? [[0, 0]]
        : [];
  const gone = wanted.filter(
    ([x, y], index) =>
      corners?.[lens === "change" ? "origin" : (["xOnly", "yOnly", "origin"] as const)[index]]
        .state === "missing" && wanted.findIndex(([a, b]) => a === x && b === y) === index,
  );
  const reachable = [across, up].every((item) => item.minimum <= 0 && item.maximum >= 0);
  const withStrengths = (x: number, y: number): Settings => ({
    ...basis,
    [xId]: { value: x, sites: plane.xSites },
    [yId]: { value: y, sites: plane.ySites },
  });
  const fixed = Object.entries(plane.fixed);
  return (
    <section className={cx(styles, "play-surface")} aria-label="Both strengths at once">
      <div className={cx(styles, "bar")}>
        <label>
          <span>Show</span>
          <select value={measure.id} onChange={(event) => onMeasure(event.target.value)}>
            {measures.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
        <LensPicker lens={lens} onChange={setLens} />
        {order.length > 2 &&
          ([0, 1] as const).map((side) => (
            <label key={side}>
              <span>{side === 0 ? "Across" : "Up"}</span>
              <select
                value={axes[side]}
                onChange={(event) => {
                  const next = event.target.value;
                  const kept = axes[1 - side] === next ? axes[side] : axes[1 - side];
                  setAxes(side === 0 ? [next, kept] : [kept, next]);
                }}
              >
                {order.map((id) => (
                  <option key={id} value={id}>
                    {control(id)?.label}
                  </option>
                ))}
              </select>
            </label>
          ))}
      </div>
      {fixed.length > 0 && (
        <p className={cx(styles, "meaning")}>
          Held at{" "}
          {fixed
            .map(([id, setting]) => `${control(id)?.label ?? id} ${compact(setting.value)}`)
            .join(", ")}
          . Move their sliders to change that.
        </p>
      )}
      <div className={cx(styles, "play-split")}>
        <div>
          <StrengthPad
            x={axis(xId)}
            y={axis(yId)}
            requested={{ x: requested[xId]?.value ?? 0, y: requested[yId]?.value ?? 0 }}
            evaluated={evaluated ? at : undefined}
            pending={pending}
            visits={visits}
            scale={scale}
            disabled={disabled}
            onMove={(x, y) =>
              onMove({
                ...requested,
                [xId]: { value: x, sites: sitesOf(requested, xId) },
                [yId]: { value: y, sites: sitesOf(requested, yId) },
              })
            }
          />
          <ScaleKey scale={scale} unit={measure.unit ?? ""} />
        </div>
        <div className={cx(styles, "cell")}>
          <header>
            <small>
              {names.x} {compact(at.x)}, {names.y} {compact(at.y)}
            </small>
            <strong>
              {cell.value === undefined ? "No number" : compactSigned(cell.value, measure, lens)}
              {cell.value !== undefined && measure.unit && <small> {measure.unit}</small>}
            </strong>
            <span>
              {measure.label}, {LENSES.find((item) => item.id === lens)?.label.toLowerCase()}
            </span>
          </header>
          {evaluated && <CellEvidence cell={cell} measure={measure} lens={lens} names={names} />}
          {gone.length > 0 &&
            (reachable ? (
              <button
                type="button"
                disabled={disabled || pending}
                onClick={() => onMeasureCorners(gone.map(([x, y]) => withStrengths(x, y)))}
              >
                {pending ? (
                  <LoaderCircle size={13} className={cx(styles, "spin")} />
                ) : (
                  <Target size={13} />
                )}{" "}
                Measure the {gone.length} missing point{gone.length === 1 ? "" : "s"}
              </button>
            ) : (
              <p className={cx(styles, "why")}>
                One of these edits cannot be set to 0, so an interaction cannot be measured.
              </p>
            ))}
        </div>
      </div>
    </section>
  );
}

function compactSigned(value: number, measure: Measure, lens: Lens): string {
  const text = value.toFixed(4).replace("-", "−");
  const shown = Number(value.toFixed(4)) === 0 ? "0.0000" : text;
  return (lens !== "raw" || measure.kind === "signed") && Number(value.toFixed(4)) > 0
    ? `+${shown}`
    : shown;
}
