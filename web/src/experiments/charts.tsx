import { type KeyboardEvent, useEffect, useState } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import styles from "./charts.module.css";
import { amountColor, type CurvePoint, divergingColor, niceTicks } from "./resultsModel";
import { compact, fraction } from "./strengths";
import type { ExperimentView } from "./types";

/** Follow an element's width so a chart can lay itself out in real pixels. */
export function useWidth(fallback: number): [(element: HTMLElement | null) => void, number] {
  const [element, setElement] = useState<HTMLElement | null>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry.contentRect.width > 0) setWidth(entry.contentRect.width);
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [element]);
  return [setElement, width];
}

export interface Series {
  id: string;
  label: string;
  color: string;
  points: CurvePoint[];
  /** Context lines recede and share one legend entry. */
  muted?: boolean;
}

const MARGIN = { top: 24, right: 18, bottom: 38, left: 52 };

/** How a measure responds as one strength changes. */
export function CurveChart({
  title,
  series,
  xLabel,
  yLabel,
  references = [],
  selected,
  domain,
  onSelect,
  height = 270,
}: {
  title: string;
  series: Series[];
  xLabel: string;
  yLabel: string;
  references?: { value: number; label: string }[];
  selected?: number;
  /** Show this whole range, even where nothing was tried. */
  domain?: [number, number];
  onSelect?: (value: number) => void;
  height?: number;
}) {
  const [ref, width] = useWidth(560);
  const [hover, setHover] = useState<number>();
  const lines = series.filter((item) => item.points.length > 0);
  const xs = [...new Set(lines.flatMap((item) => item.points.map((point) => point.value)))].sort(
    (left, right) => left - right,
  );
  if (xs.length === 0) return <p className={cx(styles, "empty")}>Nothing to plot yet.</p>;
  const amounts = [
    ...lines.flatMap((item) => item.points.flatMap((point) => [point.low, point.high])),
    ...references.map((line) => line.value),
    0,
  ];
  const yTicks = niceTicks(Math.min(...amounts), Math.max(...amounts));
  const [low, high] = [yTicks[0], yTicks[yTicks.length - 1]];
  const [left, right] = domain ?? [xs[0], xs[xs.length - 1]];
  const inner = {
    width: width - MARGIN.left - MARGIN.right,
    height: height - MARGIN.top - MARGIN.bottom,
  };
  const x = (value: number) =>
    MARGIN.left + (left === right ? 0.5 : fraction(value, left, right)) * inner.width;
  const y = (value: number) => MARGIN.top + (1 - fraction(value, low, high)) * inner.height;
  const xTicks =
    xs.length <= 7 && !domain ? xs : niceTicks(left, right).filter((t) => t >= left && t <= right);
  const nearest = (clientX: number, bounds: DOMRect) => {
    const at = clientX - bounds.left;
    return xs.reduce((best, value) =>
      Math.abs(x(value) - at) < Math.abs(x(best) - at) ? value : best,
    );
  };
  const active = hover ?? selected;
  const bright = lines.filter((item) => !item.muted);
  const muted = lines.filter((item) => item.muted);
  const onKeyDown = (event: KeyboardEvent) => {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (step) {
      event.preventDefault();
      const index = active === undefined ? 0 : xs.indexOf(active) + step;
      setHover(xs[Math.min(xs.length - 1, Math.max(0, index))]);
    } else if (event.key === "Enter" && active !== undefined) {
      event.preventDefault();
      onSelect?.(active);
    }
  };
  return (
    <figure className={cx(styles, "chart")}>
      <figcaption>
        <strong>{title}</strong>
        {(bright.length > 1 || muted.length > 0) && (
          <ul className={cx(styles, "legend")}>
            {bright.map((item) => (
              <li key={item.id}>
                <i style={{ background: item.color }} /> {item.label}
              </li>
            ))}
            {muted.length > 0 && (
              <li>
                <i className={cx(styles, "is-muted")} />{" "}
                {muted.length === 1 ? muted[0].label : `${muted.length} other places`}
              </li>
            )}
          </ul>
        )}
      </figcaption>
      {/* The plot is one stop for the keyboard. Arrow keys move the readout along it. */}
      <div
        ref={ref}
        className={cx(styles, "plot")}
        role="slider"
        aria-label={`${title}. ${xLabel}`}
        aria-valuemin={left}
        aria-valuemax={right}
        aria-valuenow={active ?? left}
        aria-valuetext={
          active === undefined
            ? undefined
            : `${xLabel} ${compact(active)}: ${bright
                .map((item) => {
                  const point = item.points.find((entry) => entry.value === active);
                  return point ? `${item.label} ${compact(point.mean)}` : "";
                })
                .filter(Boolean)
                .join(", ")}`
        }
        tabIndex={0}
        onKeyDown={onKeyDown}
        onBlur={() => setHover(undefined)}
        onPointerMove={(event) =>
          setHover(nearest(event.clientX, event.currentTarget.getBoundingClientRect()))
        }
        onPointerLeave={() => setHover(undefined)}
        onClick={(event) =>
          onSelect?.(nearest(event.clientX, event.currentTarget.getBoundingClientRect()))
        }
      >
        <svg width={width} height={height} aria-hidden="true">
          {yTicks.map((tick) => (
            <g key={tick}>
              <line
                x1={MARGIN.left}
                x2={width - MARGIN.right}
                y1={y(tick)}
                y2={y(tick)}
                className={cx(styles, tick === 0 ? "zero" : "grid")}
              />
              <text x={MARGIN.left - 8} y={y(tick) + 4} textAnchor="end">
                {compact(tick)}
              </text>
            </g>
          ))}
          {xTicks.map((tick) => (
            <text key={tick} x={x(tick)} y={height - MARGIN.bottom + 18} textAnchor="middle">
              {compact(tick)}
            </text>
          ))}
          <text x={MARGIN.left + inner.width / 2} y={height - 4} textAnchor="middle">
            {xLabel}
          </text>
          {references.map((line) => (
            <g key={line.label}>
              <line
                x1={MARGIN.left}
                x2={width - MARGIN.right}
                y1={y(line.value)}
                y2={y(line.value)}
                className={cx(styles, "reference")}
              />
              <text x={MARGIN.left + 5} y={y(line.value) - 5}>
                {line.label} {compact(line.value, 2)}
              </text>
            </g>
          ))}
          {active !== undefined && (
            <line
              x1={x(active)}
              x2={x(active)}
              y1={MARGIN.top}
              y2={height - MARGIN.bottom}
              className={cx(styles, "crosshair")}
            />
          )}
          {[...muted, ...bright].map((item) => (
            <g key={item.id} className={cx(styles, item.muted && "is-context")}>
              {!item.muted && item.points.some((point) => point.high > point.low) && (
                <path
                  className={cx(styles, "band")}
                  fill={item.color}
                  d={`M${item.points.map((point) => `${x(point.value)},${y(point.high)}`).join("L")}L${[
                    ...item.points,
                  ]
                    .reverse()
                    .map((point) => `${x(point.value)},${y(point.low)}`)
                    .join("L")}Z`}
                />
              )}
              <path
                className={cx(styles, "line")}
                stroke={item.muted ? undefined : item.color}
                d={`M${item.points.map((point) => `${x(point.value)},${y(point.mean)}`).join("L")}`}
              />
              {!item.muted &&
                item.points.map((point) => (
                  <circle
                    key={point.value}
                    cx={x(point.value)}
                    cy={y(point.mean)}
                    r={point.value === active ? 5.5 : item.points.length > 24 ? 3 : 4}
                    fill={item.color}
                  />
                ))}
            </g>
          ))}
          <text x={0} y={10}>
            {yLabel}
          </text>
        </svg>
        {hover !== undefined && (
          <div
            className={cx(styles, "tooltip")}
            style={
              x(hover) > width / 2
                ? { right: width - x(hover) + 12, top: MARGIN.top }
                : { left: x(hover) + 12, top: MARGIN.top }
            }
          >
            <small>
              {xLabel} {compact(hover)}
            </small>
            {bright.map((item) => {
              const point = item.points.find((entry) => entry.value === hover);
              if (!point) return null;
              return (
                <p key={item.id}>
                  <i style={{ background: item.color }} />
                  <b>{compact(point.mean)}</b> {item.label}
                  {point.high > point.low && (
                    <em>
                      {compact(point.low, 2)} to {compact(point.high, 2)}
                    </em>
                  )}
                </p>
              );
            })}
          </div>
        )}
      </div>
    </figure>
  );
}

export interface HeatCell {
  site: string;
  value: number | undefined;
}

/** One number per place in the model, with layers across and passes down. */
export function VisitHeatmap({
  experiment,
  cells,
  kind,
  label,
  selected,
  onSelect,
}: {
  experiment: ExperimentView;
  cells: HeatCell[];
  kind: "signed" | "amount";
  label: string;
  selected?: string;
  onSelect: (site: string) => void;
}) {
  const sites = experiment.sites.filter((site) => cells.some((cell) => cell.site === site.id));
  const layers = [...new Set(sites.map((site) => site.layer_index))].sort((a, b) => a - b);
  const passes = [...new Set(sites.map((site) => site.pass_number))].sort((a, b) => a - b);
  const values = cells.map((cell) => cell.value).filter((value) => value !== undefined);
  const limit = Math.max(...values.map(Math.abs), 0);
  const color = kind === "signed" ? divergingColor : amountColor;
  const stops = kind === "signed" ? [-1, -0.5, 0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1];
  return (
    <figure className={cx(styles, "chart")}>
      <figcaption>
        <strong>{label} by place</strong>
        <span className={cx(styles, "scale")}>
          {compact(kind === "signed" ? -limit : 0, 2)}
          <i
            style={{
              background: `linear-gradient(90deg, ${stops
                .map((stop) => color(stop * limit, limit))
                .join(", ")})`,
            }}
          />
          {compact(limit, 2)}
        </span>
      </figcaption>
      <div className={cx(styles, "heat-scroll")}>
        <table className={cx(styles, "heat")}>
          <thead>
            <tr>
              <td />
              {layers.map((layer) => (
                <th key={layer} scope="col">
                  {layer}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {passes.map((pass) => (
              <tr key={pass}>
                <th scope="row">pass {pass}</th>
                {layers.map((layer) => {
                  const site = sites.find(
                    (item) => item.layer_index === layer && item.pass_number === pass,
                  );
                  const cell = cells.find((item) => item.site === site?.id);
                  if (!site || !cell) return <td key={layer} />;
                  const strong = Math.abs(cell.value ?? 0) > limit * 0.55;
                  return (
                    <td key={layer}>
                      <button
                        type="button"
                        aria-pressed={site.id === selected}
                        aria-label={`Layer ${layer}, pass ${pass}: ${
                          cell.value === undefined ? "no result" : compact(cell.value)
                        }`}
                        title={`Layer ${layer}, pass ${pass}: ${
                          cell.value === undefined ? "no result" : compact(cell.value)
                        }`}
                        style={
                          cell.value === undefined
                            ? undefined
                            : {
                                background: color(cell.value, limit),
                                color: strong ? "#fffef3" : "#10281e",
                              }
                        }
                        className={cx(styles, cell.value === undefined && "is-missing")}
                        onClick={() => onSelect(site.id)}
                      >
                        {cell.value === undefined
                          ? "·"
                          : layers.length <= 14
                            ? compact(cell.value, Math.abs(cell.value) >= 10 ? 1 : 2)
                            : ""}
                      </button>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
        <small>layer →</small>
      </div>
    </figure>
  );
}
