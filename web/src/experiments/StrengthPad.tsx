import { type KeyboardEvent, type PointerEvent, useRef } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import { useWidth } from "./charts";
import styles from "./Surface.module.css";
import { cellText, type Scale, scaleColor } from "./SurfaceGrid";
import { compact, fraction } from "./strengths";

export interface Visit {
  x: number;
  y: number;
  /** Missing when that visit gave no usable number. */
  value?: number;
  step: number;
}

export interface PadAxis {
  label: string;
  minimum: number;
  maximum: number;
  /** Strengths the experiment plans to test. The pad catches on them. */
  marks: number[];
}

const EDGE = 16;

/** Settle on a planned strength when close to one, and otherwise on hundredths of the range. */
export function settle(share: number, axis: PadAxis, reach = 0.02): number {
  const span = axis.maximum - axis.minimum;
  const raw = axis.minimum + Math.min(1, Math.max(0, share)) * span;
  const near = [...axis.marks, 0]
    .filter((mark) => mark >= axis.minimum && mark <= axis.maximum)
    .sort((a, b) => Math.abs(a - raw) - Math.abs(b - raw))[0];
  if (near !== undefined && Math.abs(near - raw) <= reach * span) return near;
  return Number(
    (axis.minimum + (Math.round(((raw - axis.minimum) / span) * 100) / 100) * span).toFixed(6),
  );
}

/**
 * Two strengths on one surface. It shows only places that were really visited. The space
 * between them stays empty, because nothing was measured there.
 */
export function StrengthPad({
  x,
  y,
  requested,
  evaluated,
  pending,
  visits,
  scale,
  disabled = false,
  joined = true,
  onMove,
  onStep,
}: {
  x: PadAxis;
  y: PadAxis;
  requested: { x: number; y: number };
  evaluated?: { x: number; y: number };
  pending: boolean;
  visits: Visit[];
  scale: Scale;
  disabled?: boolean;
  /** Draw the order of the visits. */
  joined?: boolean;
  onMove: (x: number, y: number) => void;
  /** Take arrow keys as a direction instead of a distance. */
  onStep?: (dx: number, dy: number) => void;
}) {
  const [ref, width] = useWidth(320);
  const svg = useRef<SVGSVGElement>(null);
  const height = Math.min(width, 300);
  const px = (value: number) => EDGE + fraction(value, x.minimum, x.maximum) * (width - 2 * EDGE);
  const py = (value: number) =>
    height - EDGE - fraction(value, y.minimum, y.maximum) * (height - 2 * EDGE);
  const point = (event: PointerEvent) => {
    const bounds = svg.current?.getBoundingClientRect();
    if (!bounds) return;
    const next = {
      x: settle((event.clientX - bounds.left - EDGE) / (bounds.width - 2 * EDGE), x),
      y: settle(1 - (event.clientY - bounds.top - EDGE) / (bounds.height - 2 * EDGE), y),
    };
    if (next.x !== requested.x || next.y !== requested.y) onMove(next.x, next.y);
  };
  const onKeyDown = (event: KeyboardEvent) => {
    const size = event.shiftKey ? 0.01 : 0.05;
    const step: Record<string, [number, number]> = {
      ArrowLeft: [-size, 0],
      ArrowRight: [size, 0],
      ArrowUp: [0, size],
      ArrowDown: [0, -size],
    };
    const by = step[event.key];
    if (event.key === "Home") {
      event.preventDefault();
      onMove(
        settle(fraction(0, x.minimum, x.maximum), x),
        settle(fraction(0, y.minimum, y.maximum), y),
      );
    } else if (by) {
      event.preventDefault();
      if (onStep) {
        onStep(Math.sign(by[0]), Math.sign(by[1]));
        return;
      }
      onMove(
        settle(fraction(requested.x, x.minimum, x.maximum) + by[0], x, 0.004),
        settle(fraction(requested.y, y.minimum, y.maximum) + by[1], y, 0.004),
      );
    }
  };
  const where = (at: { x: number; y: number }) =>
    `${x.label} ${compact(at.x)}, ${y.label} ${compact(at.y)}`;
  // The newest visit to a place is drawn, and drawn last.
  const latest = [...new Map(visits.map((visit) => [`${visit.x}|${visit.y}`, visit])).values()];
  return (
    <div>
      <p className={cx(styles, "pad-ticks")}>
        <b>↑ {y.label}</b>
        <span>
          {compact(y.minimum)} to {compact(y.maximum)}
        </span>
      </p>
      <div
        ref={ref}
        className={cx(styles, "pad")}
        role="slider"
        aria-label={`${x.label} across and ${y.label} up`}
        aria-valuemin={x.minimum}
        aria-valuemax={x.maximum}
        aria-valuenow={requested.x}
        aria-valuetext={`${where(requested)}${pending ? ", waiting for a result" : ""}`}
        aria-disabled={disabled}
        tabIndex={disabled ? -1 : 0}
        onKeyDown={disabled ? undefined : onKeyDown}
        onPointerDown={(event) => {
          if (disabled) return;
          event.currentTarget.setPointerCapture?.(event.pointerId);
          point(event);
        }}
        onPointerMove={(event) => {
          if (!disabled && event.buttons & 1) point(event);
        }}
      >
        <svg
          ref={svg}
          width={width}
          height={height}
          viewBox={`0 0 ${width} ${height}`}
          aria-hidden="true"
        >
          {x.marks.map((mark) => (
            <line
              key={`x${mark}`}
              className={cx(styles, mark === 0 ? "origin" : "tick")}
              x1={px(mark)}
              x2={px(mark)}
              y1={0}
              y2={height}
            />
          ))}
          {y.marks.map((mark) => (
            <line
              key={`y${mark}`}
              className={cx(styles, mark === 0 ? "origin" : "tick")}
              x1={0}
              x2={width}
              y1={py(mark)}
              y2={py(mark)}
            />
          ))}
          {joined && (
            <polyline
              className={cx(styles, "trail")}
              points={visits.map((visit) => `${px(visit.x)},${py(visit.y)}`).join(" ")}
            />
          )}
          {latest.map((visit) => (
            <circle
              key={visit.step}
              className={cx(styles, "visit")}
              cx={px(visit.x)}
              cy={py(visit.y)}
              r={6.5}
              fill={visit.value === undefined ? "none" : scaleColor(visit.value, scale)}
            >
              <title>
                {`Step ${visit.step + 1}: ${where(visit)}: ${visit.value === undefined ? "no number" : cellText(visit.value, scale)}`}
              </title>
            </circle>
          ))}
          {evaluated && (
            <circle
              className={cx(styles, "evaluated")}
              cx={px(evaluated.x)}
              cy={py(evaluated.y)}
              r={11}
            />
          )}
          <g className={cx(styles, "requested", pending && "is-pending")}>
            <circle cx={px(requested.x)} cy={py(requested.y)} r={pending ? 15 : 0} />
            {pending && (
              <path
                d={`M${px(requested.x) - 15} ${py(requested.y)}h30M${px(requested.x)} ${py(requested.y) - 15}v30`}
              />
            )}
          </g>
        </svg>
      </div>
      <p className={cx(styles, "pad-ticks")}>
        <span>
          {compact(x.minimum)} to {compact(x.maximum)}
        </span>
        <b>{x.label} →</b>
      </p>
      <p className={cx(styles, "pad-status")} role="status">
        {pending ? (
          <>
            <i className={cx(styles, "is-requested")} /> Asked for {compact(requested.x)},{" "}
            {compact(requested.y)}.{" "}
            {evaluated && (
              <>
                <i /> Showing {compact(evaluated.x)}, {compact(evaluated.y)} until it arrives.
              </>
            )}
          </>
        ) : (
          evaluated && (
            <>
              <i /> Measured at {compact(evaluated.x)}, {compact(evaluated.y)}. {latest.length}{" "}
              place
              {latest.length === 1 ? "" : "s"} visited.
            </>
          )
        )}
      </p>
    </div>
  );
}
