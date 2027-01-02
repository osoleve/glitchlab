import { type KeyboardEvent, useRef } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import {
  type CellState,
  type Lens,
  type Surface,
  type SurfaceCell,
  signFlips,
} from "./interaction";
import { amountColor, divergingColor, type Measure } from "./resultsModel";
import styles from "./Surface.module.css";
import { compact, signed } from "./strengths";

export const LENSES: { id: Lens; label: string; explain: string }[] = [
  { id: "raw", label: "Raw", explain: "The measurement itself." },
  {
    id: "change",
    label: "Change from baseline",
    explain: "The measurement minus the cell where both strengths are 0.",
  },
  {
    id: "interaction",
    label: "Interaction",
    explain:
      "What both edits did together, beyond adding what each did alone. Zero means they simply add.",
  },
];

/** Marks for cells that hold no number, so a gap is never mistaken for zero. */
export const STATE_MARKS: Record<CellState, { mark: string; label: string }> = {
  measured: { mark: "", label: "Measured" },
  missing: { mark: "·", label: "Not tried" },
  waiting: { mark: "…", label: "Waiting" },
  failed: { mark: "×", label: "Failed" },
  unscorable: { mark: "∅", label: "Could not be scored" },
  disputed: { mark: "!", label: "Disputed" },
  unverified: { mark: "?", label: "Could not be checked" },
  unavailable: { mark: "–", label: "Not measured" },
};

export interface Scale {
  limit: number;
  digits: number;
  diverging: boolean;
}

export function scaleColor(value: number, scale: Scale): string {
  return scale.diverging ? divergingColor(value, scale.limit) : amountColor(value, scale.limit);
}

export function cellText(value: number, scale: Scale): string {
  return scale.diverging ? signed(value, scale.digits) : value.toFixed(scale.digits);
}

/** Pick one of the three ways to read a surface. */
export function LensPicker({ lens, onChange }: { lens: Lens; onChange: (lens: Lens) => void }) {
  return (
    <fieldset className={cx(styles, "lenses")} aria-label="Read it as">
      {LENSES.map((item) => (
        <button
          key={item.id}
          type="button"
          aria-pressed={lens === item.id}
          title={item.explain}
          onClick={() => onChange(item.id)}
        >
          {item.label}
        </button>
      ))}
    </fieldset>
  );
}

/** What the colors mean, with the limit in numbers. */
export function ScaleKey({
  scale,
  unit,
  states = [],
}: {
  scale: Scale;
  unit: string;
  states?: CellState[];
}) {
  const stops = scale.diverging ? [-1, -0.5, 0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1];
  return (
    <div className={cx(styles, "key")}>
      <span>
        {scale.diverging ? cellText(-scale.limit, scale) : "0"}
        <i
          style={{
            background: `linear-gradient(90deg, ${stops
              .map((stop) => scaleColor(stop * scale.limit, scale))
              .join(", ")})`,
          }}
        />
        {cellText(scale.limit, scale)} {unit}
      </span>
      {states.map((state) => (
        <span key={state}>
          <b className={cx(styles, "swatch", `is-${state}`)}>{STATE_MARKS[state].mark}</b>{" "}
          {STATE_MARKS[state].label}
        </span>
      ))}
    </div>
  );
}

/** Every tested pair of strengths as one cell, with its number printed on it. */
export function SurfaceGrid({
  found,
  measure,
  scale,
  label,
  selected,
  onSelect,
  onOpen,
}: {
  found: Surface;
  measure: Measure;
  scale: Scale;
  label: string;
  selected?: { x: number; y: number };
  onSelect: (x: number, y: number) => void;
  /** Enter opens the trial behind the cell. */
  onOpen?: (cell: SurfaceCell) => void;
}) {
  const table = useRef<HTMLTableElement>(null);
  const { xs, ys, cells } = found;
  if (xs.length === 0) {
    return <p className={cx(styles, "empty")}>No trial lies in this slice.</p>;
  }
  const at = {
    column: Math.max(0, xs.indexOf(selected?.x ?? Number.NaN)),
    row: Math.max(0, ys.indexOf(selected?.y ?? Number.NaN)),
  };
  const move = (column: number, row: number) => {
    const next = {
      column: Math.min(xs.length - 1, Math.max(0, column)),
      row: Math.min(ys.length - 1, Math.max(0, row)),
    };
    onSelect(xs[next.column], ys[next.row]);
    table.current?.querySelector<HTMLElement>(`[data-cell="${next.column}-${next.row}"]`)?.focus();
  };
  const onKeyDown = (event: KeyboardEvent, cell: SurfaceCell, column: number, row: number) => {
    const steps: Record<string, [number, number]> = {
      ArrowLeft: [column - 1, row],
      ArrowRight: [column + 1, row],
      ArrowUp: [column, row + 1],
      ArrowDown: [column, row - 1],
      Home: [0, row],
      End: [xs.length - 1, row],
      PageUp: [column, ys.length - 1],
      PageDown: [column, 0],
    };
    const step = steps[event.key];
    if (step) {
      event.preventDefault();
      move(...step);
    } else if (event.key === "Enter" && onOpen) {
      event.preventDefault();
      onOpen(cell);
    }
  };
  const roomy = xs.length <= 12;
  return (
    <div className={cx(styles, "grid-scroll")}>
      <table ref={table} aria-label={label} className={cx(styles, "grid")}>
        <tbody>
          {ys
            .map((y, row) => ({ y, row }))
            .reverse()
            .map(({ y, row }) => (
              <tr key={y}>
                <th scope="row">{compact(y)}</th>
                {cells[row].map((cell, column) => {
                  const chosen = column === at.column && row === at.row && selected !== undefined;
                  const partial = cell.value !== undefined && cell.eligible < cell.contrasts.length;
                  const reading =
                    cell.value === undefined
                      ? `${STATE_MARKS[cell.state].label}. ${cell.reason ?? ""}`
                      : `${cellText(cell.value, scale)}${partial ? `, from ${cell.eligible} of ${cell.contrasts.length} matched groups` : ""}`;
                  return (
                    <td
                      key={cell.x}
                      className={cx(
                        styles,
                        signFlips(cell, cells[row][column + 1]) && "flips-right",
                        signFlips(cell, cells[row + 1]?.[column]) && "flips-up",
                      )}
                    >
                      <button
                        type="button"
                        data-cell={`${column}-${row}`}
                        tabIndex={column === at.column && row === at.row ? 0 : -1}
                        aria-pressed={chosen}
                        aria-label={`Across ${compact(cell.x)}, up ${compact(cell.y)}: ${reading}`}
                        title={`${measure.label} at ${compact(cell.x)}, ${compact(cell.y)}: ${reading}`}
                        className={cx(styles, cell.value === undefined && `is-${cell.state}`)}
                        style={
                          cell.value === undefined
                            ? undefined
                            : { background: scaleColor(cell.value, scale) }
                        }
                        onClick={() => onSelect(cell.x, cell.y)}
                        onDoubleClick={() => onOpen?.(cell)}
                        onKeyDown={(event) => onKeyDown(event, cell, column, row)}
                      >
                        {cell.value === undefined
                          ? STATE_MARKS[cell.state].mark
                          : roomy
                            ? cellText(cell.value, scale)
                            : ""}
                        {partial && roomy && (
                          <small>
                            {cell.eligible}/{cell.contrasts.length}
                          </small>
                        )}
                      </button>
                    </td>
                  );
                })}
              </tr>
            ))}
        </tbody>
        <tfoot>
          <tr>
            <td />
            {xs.map((x) => (
              <th key={x} scope="col">
                {compact(x)}
              </th>
            ))}
          </tr>
        </tfoot>
      </table>
    </div>
  );
}
