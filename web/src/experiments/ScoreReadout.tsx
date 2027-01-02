import { AlertTriangle } from "lucide-react";
import { moduleClassNames as cx } from "../moduleClassNames";
import { useWidth } from "./charts";
import { niceTicks, outcomeColor } from "./resultsModel";
import styles from "./ScoreReadout.module.css";
import { compact, fraction, signed } from "./strengths";
import type { ExperimentView, Measurements, ScoreCard } from "./types";
import { QUANTITY_LABELS, visibleText } from "./words";

/** Scores of every word group: hollow is untouched, solid is edited, a diamond is the source. */
export function OutcomeScale({
  experiment,
  measurements,
  range,
}: {
  experiment: ExperimentView;
  measurements: Measurements;
  range?: [number, number];
}) {
  const [ref, width] = useWidth(480);
  const ids = Object.keys(experiment.outcomes);
  if (ids.length === 0) return null;
  const { before, after, source } = measurements;
  const all = ids.flatMap((id) => [
    before.outcomes[id],
    after.outcomes[id],
    ...(source ? [source.outcomes[id]] : []),
  ]);
  const ticks = niceTicks(
    Math.min(...all, range?.[0] ?? Number.POSITIVE_INFINITY),
    Math.max(...all, range?.[1] ?? Number.NEGATIVE_INFINITY),
  );
  const [low, high] = [ticks[0], ticks[ticks.length - 1]];
  const edge = 14;
  const x = (value: number) => edge + fraction(value, low, high) * (width - 2 * edge);
  return (
    <section className={cx(styles, "scale")} aria-label="Word group scores">
      <header>
        <h3>
          {experiment.score_space === "logit" ? "Scores" : "Log probability"} before and after
        </h3>
        <ul>
          <li>
            <svg viewBox="0 0 12 12" aria-hidden="true">
              <circle cx="6" cy="6" r="4" className={cx(styles, "hollow")} />
            </svg>
            untouched
          </li>
          <li>
            <svg viewBox="0 0 12 12" aria-hidden="true">
              <circle cx="6" cy="6" r="5" className={cx(styles, "solid")} />
            </svg>
            edited
          </li>
          {source && (
            <li>
              <svg viewBox="0 0 12 12" aria-hidden="true">
                <path d="M6 1 11 6 6 11 1 6Z" className={cx(styles, "hollow")} />
              </svg>
              source
            </li>
          )}
        </ul>
      </header>
      <div ref={ref}>
        {ids.map((id) => {
          const color = outcomeColor(experiment, id);
          const [first, last] = [x(before.outcomes[id]), x(after.outcomes[id])];
          const reading = `${experiment.outcomes[id]}: ${compact(before.outcomes[id])} untouched, ${compact(after.outcomes[id])} edited${source ? `, ${compact(source.outcomes[id])} on the source` : ""}`;
          return (
            <div key={id} className={cx(styles, "outcome")} title={reading}>
              <p>
                <b>{experiment.outcomes[id]}</b>
                <span>
                  {compact(before.outcomes[id], 2)} →{" "}
                  <strong>{compact(after.outcomes[id], 2)}</strong>
                </span>
                <em>{(after.probabilities[id] * 100).toFixed(1)}% likely</em>
              </p>
              <svg width={width} height={28} role="img" aria-label={reading}>
                {ticks.map((tick) => (
                  <line
                    key={tick}
                    x1={x(tick)}
                    x2={x(tick)}
                    y1={0}
                    y2={28}
                    className={cx(styles, "grid")}
                  />
                ))}
                <line
                  x1={first}
                  x2={last}
                  y1={14}
                  y2={14}
                  stroke={color}
                  strokeWidth={2}
                  opacity={0.6}
                />
                {source && (
                  <path
                    d={`M${x(source.outcomes[id])} 7l7 7-7 7-7-7Z`}
                    className={cx(styles, "hollow")}
                    style={{ stroke: color }}
                  />
                )}
                <circle
                  cx={first}
                  cy={14}
                  r={5}
                  className={cx(styles, "hollow")}
                  style={{ stroke: color }}
                />
                <circle cx={last} cy={14} r={7} fill={color} className={cx(styles, "dot")} />
              </svg>
            </div>
          );
        })}
        <svg width={width} height={16} className={cx(styles, "axis")} aria-hidden="true">
          {ticks.map((tick) => (
            <text key={tick} x={x(tick)} y={11} textAnchor="middle">
              {compact(tick)}
            </text>
          ))}
        </svg>
      </div>
    </section>
  );
}

/** How far each comparison has travelled toward what the objective asks for. */
export function Goals({ experiment, score }: { experiment: ExperimentView; score: ScoreCard }) {
  const relations = score.components
    .flatMap((component) => component.relations)
    .sort((left, right) => right.weight - left.weight);
  if (relations.length === 0) return null;
  // Every goal shares one scale, so a small drift never looks like a large one.
  const amounts = relations.flatMap((item) => [item.gap_before, item.gap_after, item.gap_target]);
  const ticks = niceTicks(Math.min(...amounts), Math.max(...amounts), 4);
  return (
    <section className={cx(styles, "goals")} aria-label="Goals">
      <h3>Goals</h3>
      {relations.map((relation, index) => {
        const start = relation.gap_before;
        const at = (value: number) =>
          `${fraction(value, ticks[0], ticks[ticks.length - 1]) * 100}%`;
        const name = `${experiment.outcomes[relation.a]} − ${experiment.outcomes[relation.b]}`;
        const reading = `${name}: ${compact(start, 2)} before, ${compact(relation.gap_after, 2)} now, ${compact(relation.gap_target, 2)} wanted`;
        return (
          <div
            key={`${relation.a}-${relation.b}-${relation.goal}-${index}`}
            className={cx(styles, "goal")}
          >
            <p>
              <b>{name}</b>
              <span>
                {compact(start, 2)} → <strong>{compact(relation.gap_after, 2)}</strong>, wanted{" "}
                {compact(relation.gap_target, 2)}
              </span>
            </p>
            <div className={cx(styles, "track")} role="img" aria-label={reading} title={reading}>
              <i className={cx(styles, "target")} style={{ left: at(relation.gap_target) }} />
              <i className={cx(styles, "start")} style={{ left: at(start) }} />
              <i className={cx(styles, "now")} style={{ left: at(relation.gap_after) }} />
            </div>
          </div>
        );
      })}
      <div className={cx(styles, "goal-axis")} aria-hidden="true">
        {ticks.map((tick) => (
          <span
            key={tick}
            style={{ left: `${fraction(tick, ticks[0], ticks[ticks.length - 1]) * 100}%` }}
          >
            {compact(tick)}
          </span>
        ))}
      </div>
    </section>
  );
}

/** The reward and the sum that makes it. */
export function RewardBreakdown({
  experiment,
  score,
}: {
  experiment: ExperimentView;
  score: ScoreCard;
}) {
  if (score.reward === null) return null;
  const limit = Math.max(...score.components.map((item) => Math.abs(item.contribution)), 1e-9);
  return (
    <section className={cx(styles, "reward")} aria-label="Reward">
      <header>
        <h3>Reward</h3>
        <strong>{signed(score.reward)}</strong>
      </header>
      <ul>
        {score.components.map((item) => {
          const share = (Math.abs(item.contribution) / limit) * 50;
          const label =
            item.kind === "penalty"
              ? (QUANTITY_LABELS[item.quantity ?? ""] ?? item.id)
              : (experiment.components[item.id] ?? item.id);
          return (
            <li key={item.id}>
              <p>
                <span>{label}</span>
                <b>{signed(item.contribution)}</b>
              </p>
              <div className={cx(styles, "bar")}>
                <i
                  className={cx(styles, item.contribution < 0 ? "is-cost" : "is-gain")}
                  style={
                    item.contribution < 0
                      ? { right: "50%", width: `${share}%` }
                      : { left: "50%", width: `${share}%` }
                  }
                />
              </div>
              <small>
                {item.kind === "penalty"
                  ? `−${compact(item.weight)} × ${compact(item.value)}`
                  : `${compact(item.weight)} × (distance ${compact(item.distance_before ?? 0)} − ${compact(item.distance_after ?? 0)})`}
              </small>
            </li>
          );
        })}
      </ul>
      {score.constraints.map((limitResult) => (
        <p
          key={limitResult.id}
          className={cx(styles, "limit", !limitResult.satisfied && "is-broken")}
        >
          {!limitResult.satisfied && <AlertTriangle size={13} aria-hidden="true" />}
          {QUANTITY_LABELS[limitResult.quantity]}: {compact(limitResult.value)} of at most{" "}
          {compact(limitResult.maximum)}
          {!limitResult.satisfied && ". Over the limit."}
        </p>
      ))}
    </section>
  );
}

/** The likeliest next tokens, each with its probability before and after. */
export function TopTokens({
  measurements,
  limit: most,
}: {
  measurements: Measurements;
  limit?: number;
}) {
  const tokens = measurements.top_tokens.slice(0, most);
  if (tokens.length === 0) return null;
  const limit = Math.max(
    ...tokens.map((token) => Math.max(token.probability_before, token.probability_after)),
  );
  return (
    <section className={cx(styles, "tokens")} aria-label="Likeliest next tokens">
      <h3>Likeliest next tokens</h3>
      <table>
        <thead>
          <tr>
            <th scope="col">Token</th>
            <th scope="col">Before</th>
            <th scope="col">After</th>
            <td />
          </tr>
        </thead>
        <tbody>
          {tokens.map((token) => (
            <tr key={token.token_id}>
              <th scope="row">
                <code>{visibleText(token.text)}</code>
              </th>
              <td>{(token.probability_before * 100).toFixed(1)}%</td>
              <td>{(token.probability_after * 100).toFixed(1)}%</td>
              <td className={cx(styles, "pair")}>
                <i style={{ width: `${(token.probability_before / limit) * 100}%` }} />
                <i style={{ width: `${(token.probability_after / limit) * 100}%` }} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
