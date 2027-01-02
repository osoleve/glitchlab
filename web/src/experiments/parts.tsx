import { AlertTriangle, CheckCircle2, Info } from "lucide-react";
import type { ReactNode } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import styles from "./Bench.module.css";
import { compact, fraction, signed } from "./strengths";
import type {
  CaseView,
  ExperimentView,
  Measurements,
  ParameterSetting,
  ParameterView,
  Verdict,
} from "./types";
import { visibleText } from "./words";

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

/** Whether a reward was checked, and both numbers when it does not hold up. */
export function VerdictNote({
  verdict,
  quiet = false,
}: {
  verdict: Verdict | null | undefined;
  /** Say nothing when everything is in order. */
  quiet?: boolean;
}) {
  if (!verdict) return null;
  if (verdict.status === "verified") {
    if (quiet || verdict.recomputed_reward === null) return null;
    return (
      <p className={cx(styles, "verified")}>
        <CheckCircle2 size={13} aria-hidden="true" /> Recalculated from its measurements, and it
        matches.
      </p>
    );
  }
  const disputed = verdict.status === "disputed";
  return (
    <Notice tone={disputed ? "error" : "warning"}>
      <b>{disputed ? "Disputed reward, not used." : "Unchecked reward, not used."}</b>{" "}
      {verdict.claimed_reward !== null && (
        <>
          The worker claimed <b>{signed(verdict.claimed_reward, 6)}</b>.{" "}
        </>
      )}
      {verdict.recomputed_reward !== null && (
        <>
          Recalculated here from the same measurements:{" "}
          <b>{signed(verdict.recomputed_reward, 6)}</b>.{" "}
        </>
      )}
      {/* The two rewards are already side by side above. */}
      {verdict.reasons
        .filter(
          (reason) =>
            verdict.recomputed_reward === null || !reason.startsWith("The worker claimed a reward"),
        )
        .map((reason) => (
          <span key={reason} className={cx(styles, "reason")}>
            {reason}
          </span>
        ))}
    </Notice>
  );
}

/** One sentence as its numbered tokens, with the ones an experiment reaches marked. */
function TokenRow({
  label,
  text,
  tokens,
  marks,
}: {
  label: string;
  text: string;
  tokens: string[];
  marks: Map<number, string[]>;
}) {
  if (tokens.length === 0 || tokens.length > 40) {
    return (
      <p>
        <i>{label}</i> {text}
      </p>
    );
  }
  return (
    <p>
      <i>{label}</i>{" "}
      <span className={cx(styles, "token-row")}>
        {tokens.map((token, index) => {
          const why = marks.get(index);
          return (
            <span
              key={index}
              className={cx(styles, why && "is-marked")}
              title={`Token ${index}${why ? `: ${why.join(", ")}` : ""}`}
            >
              {visibleText(token)}
              <small>{index}</small>
            </span>
          );
        })}
      </span>
    </p>
  );
}

/** A case with token indexes, marking what is edited, watched and read. */
export function CaseTokens({ item, experiment }: { item: CaseView; experiment: ExperimentView }) {
  const marks = (side: "target" | "source") => {
    const found = new Map<number, string[]>();
    const add = (anchor: string, why: string) => {
      const index = item.anchors?.[anchor]?.[side];
      if (index === null || index === undefined) return;
      found.set(index, [...new Set([...(found.get(index) ?? []), why])]);
    };
    for (const edit of experiment.parameters) {
      if (side === "target") add(edit.anchor, edit.label);
      else if (edit.operation === "interpolate") add(edit.anchor, `read by ${edit.label}`);
    }
    if (side === "target") {
      for (const place of experiment.watched ?? []) add(place.anchor, place.label);
      add(experiment.readout_anchor, "scores read here");
    }
    return found;
  };
  return (
    <div className={cx(styles, "case-banner")}>
      <TokenRow
        label="target"
        text={item.target}
        tokens={item.target_tokens ?? []}
        marks={marks("target")}
      />
      {item.source && (
        <TokenRow
          label="source"
          text={item.source}
          tokens={item.source_tokens ?? []}
          marks={marks("source")}
        />
      )}
    </div>
  );
}

/** How far every watched state moved, and where it is. */
export function WatchedPlaces({
  experiment,
  observations,
}: {
  experiment: ExperimentView;
  observations: Measurements["observations"];
}) {
  const places = (experiment.watched ?? []).filter((place) => observations[place.id]);
  if (places.length === 0) return null;
  return (
    <section className={cx(styles, "watched")} aria-label="Watched places">
      <h3>Watched places</h3>
      {places.map((place) => {
        const seen = observations[place.id];
        const site = experiment.sites.find((item) => item.id === place.site);
        return (
          <p key={place.id}>
            <b>{place.label}</b> moved <b>{compact(seen.displacement_norm, 4)}</b>
            <small>
              {site?.label ?? place.site}, {place.anchor_label}. Length{" "}
              {compact(seen.norm_before, 4)} → {compact(seen.norm_after, 4)}
              {seen.projection_before !== null &&
                `. Along the direction ${compact(seen.projection_before)} → ${compact(seen.projection_after ?? 0)}`}
            </small>
          </p>
        );
      })}
    </section>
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
