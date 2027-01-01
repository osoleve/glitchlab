import { AlertTriangle, Info } from "lucide-react";
import type { ReactNode } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import styles from "./Bench.module.css";
import { compact, fraction } from "./strengths";
import type { ExperimentView, ParameterSetting, ParameterView } from "./types";

export function Notice({
  tone = "info",
  children,
}: {
  tone?: "info" | "warning" | "error";
  children: ReactNode;
}) {
  return (
    <div className={cx(styles, "notice", `is-${tone}`)} role={tone === "error" ? "alert" : "note"}>
      {tone === "info" ? <Info size={14} /> : <AlertTriangle size={14} />}
      <span>{children}</span>
    </div>
  );
}

const OPERATIONS: Record<string, string> = {
  interpolate: "Move toward the source",
  add_direction: "Add a direction",
  attenuate: "Turn it down",
};

/** Small map of the places a control may act. One press moves it there. */
export function SitePicker({
  experiment,
  allowed,
  chosen,
  disabled = false,
  onPick,
}: {
  experiment: ExperimentView;
  allowed: string[];
  chosen: string[];
  disabled?: boolean;
  onPick?: (site: string) => void;
}) {
  const sites = experiment.sites.filter((site) => allowed.includes(site.id));
  const layers = [...new Set(sites.map((site) => site.layer_index))].sort((a, b) => a - b);
  const passes = [...new Set(sites.map((site) => site.pass_number))].sort((a, b) => a - b);
  return (
    <div className={cx(styles, "site-scroll")}>
      <table className={cx(styles, "sites")}>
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
                return (
                  <td key={layer}>
                    {site && (
                      <button
                        type="button"
                        aria-label={`Layer ${layer}, pass ${pass}`}
                        title={`Layer ${layer}, pass ${pass}`}
                        aria-pressed={chosen.includes(site.id)}
                        disabled={disabled || !onPick}
                        onClick={() => onPick?.(site.id)}
                      />
                    )}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** One edit: how strong it is and where it acts. */
export function StrengthControl({
  parameter,
  experiment,
  setting,
  disabled,
  onChange,
}: {
  parameter: ParameterView;
  experiment: ExperimentView;
  setting: ParameterSetting | undefined;
  disabled: boolean;
  onChange: (setting: ParameterSetting) => void;
}) {
  const value = setting?.value ?? 0;
  const sites = setting?.sites ?? [];
  const names = sites.map((id) => experiment.sites.find((site) => site.id === id)?.label ?? id);
  const step = (parameter.maximum - parameter.minimum) / 200;
  return (
    <section className={cx(styles, "control")} aria-label={parameter.label}>
      <header>
        <div>
          <h3>{parameter.label}</h3>
          <small>
            {OPERATIONS[parameter.operation] ?? parameter.operation} at {parameter.anchor_label}
          </small>
        </div>
        <input
          type="number"
          aria-label={`Strength of ${parameter.label}`}
          min={parameter.minimum}
          max={parameter.maximum}
          step={step * 2}
          value={Number(value.toFixed(6))}
          disabled={disabled}
          onChange={(event) => {
            const next = Number(event.target.value);
            if (!Number.isFinite(next)) return;
            onChange({
              sites,
              value: Math.min(parameter.maximum, Math.max(parameter.minimum, next)),
            });
          }}
        />
      </header>
      <div className={cx(styles, "slider")}>
        <input
          type="range"
          aria-label={`${parameter.label} strength slider`}
          min={parameter.minimum}
          max={parameter.maximum}
          step={step}
          value={value}
          disabled={disabled}
          style={
            {
              "--share": `${fraction(value, parameter.minimum, parameter.maximum) * 100}%`,
            } as React.CSSProperties
          }
          onChange={(event) => onChange({ sites, value: Number(event.target.value) })}
        />
        <div aria-hidden="true">
          {parameter.values.slice(0, 40).map((mark) => (
            <i
              key={mark}
              style={{
                left: `${fraction(mark, parameter.minimum, parameter.maximum) * 100}%`,
              }}
            />
          ))}
        </div>
        <p>
          <span>{compact(parameter.minimum)}</span>
          <span>{compact(parameter.maximum)}</span>
        </p>
      </div>
      {parameter.sites.length > 1 ? (
        <SitePicker
          experiment={experiment}
          allowed={parameter.sites}
          chosen={sites}
          disabled={disabled}
          onPick={
            parameter.site_mode === "each"
              ? (site) => onChange({ value, sites: [site] })
              : undefined
          }
        />
      ) : (
        <small>{names.join(", ")}</small>
      )}
    </section>
  );
}
