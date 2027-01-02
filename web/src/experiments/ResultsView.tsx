import {
  AlertTriangle,
  CheckCircle2,
  Download,
  LoaderCircle,
  Play,
  Square,
  X,
  XCircle,
  Zap,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import * as api from "./api";
import styles from "./Bench.module.css";
import { CurveChart, VisitHeatmap } from "./charts";
import { CaseTokens, Notice, VerdictNote, WatchedPlaces } from "./parts";
import {
  curve,
  measuresOf,
  placesTried,
  responseSeries,
  rowsHolding,
  sameSetting,
  settingText,
} from "./resultsModel";
import { Goals, OutcomeScale, RewardBreakdown, TopTokens } from "./ScoreReadout";
import { SurfaceExplorer, type SurfaceMemory } from "./SurfaceExplorer";
import { compact, signed } from "./strengths";
import type { RunResults, Settings, TrialRecord, TrialRow } from "./types";
import { CONDITION_LABELS, STATUS_LABELS } from "./words";

const LIVE = new Set(["queued", "running", "stopping"]);
const PAGE = 100;
const STATE_WORDS: Record<string, string> = {
  failed: "failed",
  unscorable: "could not be scored",
  completed: "",
};

function TrialDetail({
  runId,
  row,
  results,
  onClose,
  onPlay,
}: {
  runId: string;
  row: TrialRow;
  results: RunResults;
  onClose: () => void;
  onPlay: () => void;
}) {
  const [record, setRecord] = useState<TrialRecord>();
  const [error, setError] = useState<string>();
  const { experiment } = results;
  useEffect(() => {
    let current = true;
    setRecord(undefined);
    setError(undefined);
    if (row.status === "waiting") return;
    api
      .fetchTrial(runId, row.index)
      .then((found) => current && setRecord(found))
      .catch((reason: unknown) => current && setError(String(reason)));
    return () => {
      current = false;
    };
  }, [runId, row.index, row.status]);
  const item = experiment.cases.find((entry) => entry.id === row.case);
  const receipt = record?.receipt;
  const verdict = record?.verdict ?? row.verdict;
  const trusted = verdict?.status === "verified";
  const names = new Map(experiment.sites.map((site) => [site.id, site.label]));
  return (
    <aside className={cx(styles, "trial")} aria-label={`Trial ${row.index}`}>
      <header>
        <div>
          <h3>
            Trial {row.index}: {CONDITION_LABELS[row.condition]}
          </h3>
          <small>
            {row.condition === "untouched"
              ? "No edit"
              : settingText(row.settings, experiment, compact)}
          </small>
        </div>
        <button
          type="button"
          className={cx(styles, "icon-button")}
          aria-label="Close trial"
          onClick={onClose}
        >
          <X size={14} />
        </button>
      </header>
      {item && <CaseTokens item={item} experiment={experiment} />}
      {(error || row.error) && <Notice tone="error">{error ?? row.error}</Notice>}
      {row.status === "waiting" && <p>This trial has not run yet.</p>}
      {receipt?.measurements && (
        <>
          <VerdictNote verdict={verdict} />
          {record?.conflicts.map((other, index) => (
            <Notice key={other.result_sha256} tone="warning">
              The worker also sent another result for this trial
              {other.score?.reward !== null &&
                other.score?.reward !== undefined &&
                `, with a reward of ${signed(other.score.reward, 6)}`}
              . Both are kept{index === 0 ? " in the export" : ""}.
            </Notice>
          ))}
          <OutcomeScale experiment={experiment} measurements={receipt.measurements} />
          <TopTokens measurements={receipt.measurements} />
          <WatchedPlaces experiment={experiment} observations={receipt.measurements.observations} />
          {receipt.score && trusted && (
            <>
              <Goals experiment={experiment} score={receipt.score} />
              <RewardBreakdown experiment={experiment} score={receipt.score} />
            </>
          )}
          <details className={cx(styles, "raw")}>
            <summary>Edits, arrays, and digests</summary>
            {receipt.edits.map((edit) => (
              <p key={`${edit.parameter}-${edit.site}-${edit.position}`}>
                {names.get(edit.site) ?? edit.site}, token {edit.position}:{" "}
                {edit.value === 0
                  ? "strength 0, skipped"
                  : `moved ${compact(edit.displacement_norm)}`}{" "}
                <code>
                  {edit.before_sha256.slice(0, 12)} → {edit.after_sha256.slice(0, 12)}
                </code>
              </p>
            ))}
            {receipt.evidence.map((item) => (
              <p key={item.name}>
                {item.name} <code>{item.sha256.slice(0, 12)}</code> {item.shape.join("×")}{" "}
                {item.dtype}
              </p>
            ))}
            <p>
              Trial key <code>{receipt.trial_key}</code>
            </p>
            <p>
              Seed {receipt.trial.seed}, identity rules {receipt.identity_version ?? 1}
            </p>
            <p>
              Result <code>{receipt.result_sha256}</code>
            </p>
          </details>
          {row.condition === "edit" && (
            <button type="button" className={cx(styles, "primary")} onClick={onPlay}>
              <Zap size={13} /> Play from here
            </button>
          )}
        </>
      )}
    </aside>
  );
}

/** Read one run: the answer first, then how it depends on each choice, then every trial. */
export function ResultsView({
  runId,
  memory,
  onRemember,
  onRunChange,
  onPlay,
}: {
  runId: string;
  /** The view of the surface, kept while moving between runs. */
  memory: SurfaceMemory;
  onRemember: (memory: SurfaceMemory) => void;
  onRunChange: (results: RunResults) => void;
  onPlay: (start: { case: string; settings: Settings }) => void;
}) {
  const [results, setResults] = useState<RunResults>();
  const [error, setError] = useState<string>();
  const [tick, setTick] = useState(0);
  const [measureId, setMeasureId] = useState<string>();
  const [controlId, setControlId] = useState<string>();
  const [caseId, setCaseId] = useState<string>();
  const [chosen, setChosen] = useState<Settings>();
  const [openTrial, setOpenTrial] = useState<number>();
  const [filter, setFilter] = useState("all");
  const [sort, setSort] = useState<"index" | "reward">("index");
  const [shown, setShown] = useState(PAGE);
  const [alone, setAlone] = useState(false);
  const [inCell, setInCell] = useState<Settings>();

  // biome-ignore lint/correctness/useExhaustiveDependencies: a new tick asks for another read
  useEffect(() => {
    const controller = new AbortController();
    let timer = 0;
    const asked = performance.now();
    api
      .fetchResults(runId, controller.signal)
      .then((found) => {
        setResults(found);
        setError(undefined);
        onRunChange(found);
        if (LIVE.has(found.run.status)) {
          // Large runs take longer to read, so read them less often and let the worker work.
          const pause = Math.max(400, (performance.now() - asked) * 5);
          timer = window.setTimeout(() => setTick(tick + 1), pause);
        }
      })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) {
          setError(reason instanceof Error ? reason.message : String(reason));
        }
      });
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [runId, tick]);

  const measures = useMemo(() => (results ? measuresOf(results) : []), [results]);
  const rows = useMemo(() => {
    const list = (results?.rows ?? []).filter(
      (row) =>
        filter === "all" ||
        row.condition === filter ||
        row.status === filter ||
        row.verdict?.status === filter,
    );
    return sort === "index"
      ? list
      : [...list].sort(
          (left, right) =>
            (right.reward ?? Number.NEGATIVE_INFINITY) - (left.reward ?? Number.NEGATIVE_INFINITY),
        );
  }, [filter, results, sort]);

  if (!results) {
    return (
      <div className={cx(styles, "results")}>
        {error ? (
          <Notice tone="error">{error}</Notice>
        ) : (
          <p className={cx(styles, "loading")} role="status">
            <LoaderCircle size={15} className={cx(styles, "spin")} /> Reading results
          </p>
        )}
      </div>
    );
  }

  const { run, experiment } = results;
  const live = LIVE.has(run.status);
  const best = results.settings[0];
  const rests = (found: Settings) => Object.values(found).every((item) => item.value === 0);
  // When nothing beats leaving the model alone, look at the best edit that did something.
  const nothingHelped = best !== undefined && rests(best.settings);
  const busiest = results.settings.find((item) => !rests(item.settings));
  const paired = experiment.parameters.length > 1;
  // With one edit there is nothing hidden to hold, so start where it did most. With more, start
  // from the cell in view, and never from whichever hidden setting happened to score best.
  const held =
    chosen ??
    (paired ? inCell : (nothingHelped ? busiest : best)?.settings) ??
    best?.settings ??
    {};
  const control =
    experiment.parameters.find((item) => item.id === controlId) ?? experiment.parameters[0];
  const measure = measures.find((item) => item.id === measureId) ?? measures[0];
  const places = control ? placesTried(experiment, control.id) : [];
  const usable = control ? rowsHolding(results.rows, control.id, held, caseId) : [];
  const setting = control ? held[control.id] : undefined;
  const place = setting?.sites ?? places[0] ?? [];
  const change = (action: "stop" | "resume") => {
    api
      .changeRun(runId, action)
      .then(() => setTick(tick + 1))
      .catch((reason: unknown) =>
        setError(reason instanceof Error ? reason.message : String(reason)),
      );
  };
  const choose = (next: { value?: number; sites?: string[] }) => {
    if (!control) return;
    setChosen({
      ...held,
      [control.id]: {
        value: next.value ?? setting?.value ?? 0,
        sites: next.sites ?? place,
      },
    });
  };
  const series =
    control && measure ? responseSeries(experiment, usable, control.id, place, measure) : [];
  const references = (() => {
    if (!measure?.id.startsWith("gap:")) return [];
    const relation = experiment.relations.find(
      (item) => `gap:${item.a}:${item.b}` === measure.id && item.goal === "match_source",
    );
    const baselines = Object.entries(results.baselines)
      .filter(([id]) => caseId === undefined || id === caseId)
      .flatMap(([, item]) => (item.source ? [item.source.outcomes] : []));
    if (!relation || baselines.length === 0) return [];
    const mean =
      baselines.reduce((total, scores) => total + scores[relation.a] - scores[relation.b], 0) /
      baselines.length;
    return [{ value: mean, label: "Source" }];
  })();
  const heat =
    control && measure && control.site_mode === "each" && places.length > 1
      ? places.map(([site]) => ({
          site,
          value: curve(usable, control.id, [site], measure).find(
            (point) => point.value === (setting?.value ?? 0),
          )?.mean,
        }))
      : undefined;
  const searched = experiment.cases.filter((item) => item.split === "search");
  const open = results.rows.find((row) => row.index === openTrial);
  const conditions = [...new Set(results.rows.map((row) => row.condition))];

  return (
    <div className={cx(styles, "results", open && "has-trial", paired && !alone && "is-paired")}>
      <div className={cx(styles, "report")}>
        <div className={cx(styles, "run-bar")}>
          <b>{STATUS_LABELS[run.status]}</b>
          <progress max={run.trials} value={run.committed} aria-label="Trials finished" />
          <span>
            {run.committed.toLocaleString("en-US")} of {run.trials.toLocaleString("en-US")} trials
            on {run.worker_label}
            {run.failed > 0 && `, ${run.failed} failed`}
            {run.unscorable > 0 && `, ${run.unscorable} could not be scored`}
          </span>
          {live && (
            <button type="button" onClick={() => change("stop")}>
              <Square size={11} fill="currentColor" /> Stop
            </button>
          )}
          {!live && run.committed < run.trials && (
            <button type="button" onClick={() => change("resume")}>
              <Play size={11} fill="currentColor" /> Resume
            </button>
          )}
          <a href={api.runArchiveUrl(runId)} download>
            <Download size={13} /> Export run
          </a>
        </div>
        {error && <Notice tone="error">{error}</Notice>}
        {run.message && <Notice tone="warning">{run.message}</Notice>}
        {run.disputed > 0 && (
          <Notice tone="error">
            {run.disputed === 1 ? "One trial is" : `${run.disputed} trials are`} disputed. What the
            worker claimed does not follow from what it measured, so{" "}
            {run.disputed === 1 ? "it is" : "they are"} left out of every ranking, average, plot and
            search.{" "}
            <button
              type="button"
              className={cx(styles, "link")}
              onClick={() => {
                setFilter("disputed");
                setOpenTrial(results.rows.find((row) => row.verdict?.status === "disputed")?.index);
              }}
            >
              Look at {run.disputed === 1 ? "it" : "them"}
            </button>
          </Notice>
        )}

        {paired && (
          <div className={cx(styles, "view-switch")}>
            <button type="button" aria-pressed={!alone} onClick={() => setAlone(false)}>
              Two edits at once
            </button>
            <button type="button" aria-pressed={alone} onClick={() => setAlone(true)}>
              One edit at a time
            </button>
          </div>
        )}
        {paired && !alone && (
          <SurfaceExplorer
            results={results}
            memory={memory}
            onRemember={onRemember}
            onOpenTrial={setOpenTrial}
            onPlay={onPlay}
            onSelected={setInCell}
          />
        )}
        <section className={cx(styles, "answer")}>
          <div>
            {best && nothingHelped ? (
              <>
                <h3>No edit helped</h3>
                <p>
                  Leaving the model alone scored best.
                  {busiest &&
                    ` The closest edit was ${settingText(busiest.settings, experiment, compact)}, with a reward of ${signed(busiest.mean_reward)}.`}
                </p>
              </>
            ) : best ? (
              <>
                <small>
                  {results.settings.length === 1 ? "The setting" : "Best setting tried"}
                </small>
                <h3>{settingText(best.settings, experiment, compact)}</h3>
                <p>
                  Reward <b>{signed(best.mean_reward)}</b>
                  {best.cases > 1 &&
                    ` on average over ${best.cases} cases, from ${signed(best.lowest_reward)} to ${signed(best.highest_reward)}`}
                  {!best.admissible && ", but over a limit"}
                </p>
                <button
                  type="button"
                  onClick={() => onPlay({ case: searched[0]?.id ?? "", settings: best.settings })}
                >
                  <Zap size={13} /> Play from here
                </button>
              </>
            ) : (
              <p>{live ? "Waiting for the first scored trial." : "No trial has a reward."}</p>
            )}
          </div>
          <ul className={cx(styles, "checks")}>
            {results.controls.map((check) => (
              <li key={check.kind} className={cx(styles, !check.ok && "is-bad")}>
                {check.ok ? (
                  <CheckCircle2 size={14} aria-label="Passed" />
                ) : (
                  <XCircle size={14} aria-label="Failed" />
                )}
                {check.message}
              </li>
            ))}
            {results.remarks.map((remark) => (
              <li key={remark} className={cx(styles, "is-remark")}>
                {remark}
              </li>
            ))}
          </ul>
        </section>

        {control && measure && (!paired || alone) && (
          <section className={cx(styles, "explore")}>
            <div className={cx(styles, "filters")}>
              <label className={cx(styles, "select")}>
                <span>Show</span>
                <select value={measure.id} onChange={(event) => setMeasureId(event.target.value)}>
                  {measures.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.label}
                    </option>
                  ))}
                </select>
              </label>
              {experiment.parameters.length > 1 && (
                <label className={cx(styles, "select")}>
                  <span>As this changes</span>
                  <select value={control.id} onChange={(event) => setControlId(event.target.value)}>
                    {experiment.parameters.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.label}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {searched.length > 1 && (
                <label className={cx(styles, "select")}>
                  <span>Case</span>
                  <select
                    value={caseId ?? ""}
                    onChange={(event) => setCaseId(event.target.value || undefined)}
                  >
                    <option value="">Average of all {searched.length}</option>
                    {searched.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.target}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
            {experiment.parameters.length > 1 && (
              <p className={cx(styles, "held-note")}>
                Other edits held at{" "}
                {settingText(
                  Object.fromEntries(Object.entries(held).filter(([id]) => id !== control.id)),
                  experiment,
                  compact,
                )}
                .
              </p>
            )}
            <div className={cx(styles, "plots", heat && "has-heat")}>
              {heat && (
                <VisitHeatmap
                  experiment={experiment}
                  cells={heat}
                  kind={measure.kind}
                  label={`${measure.label} at strength ${compact(setting?.value ?? 0)}`}
                  selected={place[0]}
                  onSelect={(site) => choose({ sites: [site] })}
                />
              )}
              <CurveChart
                title={`${measure.label} as strength changes`}
                xLabel={`Strength of ${control.label}`}
                yLabel={
                  measure.id === "reward"
                    ? "reward"
                    : measure.kind === "signed"
                      ? experiment.score_space === "logit"
                        ? "score units"
                        : "nats"
                      : ""
                }
                series={series}
                references={references}
                selected={setting?.value}
                onSelect={(value) => choose({ value })}
              />
            </div>
          </section>
        )}

        <section className={cx(styles, "trials")}>
          <div className={cx(styles, "filters")}>
            <h3>Trials</h3>
            <label className={cx(styles, "select")}>
              <span>Kind</span>
              <select
                value={filter}
                onChange={(event) => {
                  setFilter(event.target.value);
                  setShown(PAGE);
                }}
              >
                <option value="all">All {results.rows.length}</option>
                {conditions.map((condition) => (
                  <option key={condition} value={condition}>
                    {CONDITION_LABELS[condition]}
                  </option>
                ))}
                {(
                  [
                    ["failed", "Failed"],
                    ["unscorable", "Could not be scored"],
                    ["disputed", "Disputed"],
                    ["unverified", "Could not be checked"],
                    ["waiting", "Waiting"],
                  ] as const
                ).map(([id, label]) => {
                  const count = results.rows.filter(
                    (row) => row.status === id || row.verdict?.status === id,
                  ).length;
                  return (
                    (count > 0 || filter === id) && (
                      <option key={id} value={id}>
                        {label} {count}
                      </option>
                    )
                  );
                })}
              </select>
            </label>
            <label className={cx(styles, "select")}>
              <span>Order</span>
              <select value={sort} onChange={(event) => setSort(event.target.value as "index")}>
                <option value="index">As planned</option>
                <option value="reward">Best reward first</option>
              </select>
            </label>
          </div>
          <div className={cx(styles, "table-scroll")}>
            <table className={cx(styles, "table")}>
              <thead>
                <tr>
                  <th scope="col">Trial</th>
                  <th scope="col">Case</th>
                  <th scope="col">Setting</th>
                  {experiment.has_objective && <th scope="col">Reward</th>}
                  {experiment.relations.slice(0, 2).map((relation) => (
                    <th scope="col" key={`${relation.a}-${relation.b}-${relation.goal}`}>
                      {experiment.outcomes[relation.a]} − {experiment.outcomes[relation.b]}
                    </th>
                  ))}
                  <th scope="col">Unrelated change</th>
                </tr>
              </thead>
              <tbody>
                {rows.slice(0, shown).map((row) => (
                  <tr
                    key={row.index}
                    className={cx(
                      styles,
                      row.index === openTrial && "is-open",
                      row.condition === "edit" &&
                        Object.keys(held).length > 0 &&
                        Object.keys(held).every((id) => sameSetting(row.settings[id], held[id])) &&
                        "is-held",
                    )}
                  >
                    <th scope="row">
                      <button type="button" onClick={() => setOpenTrial(row.index)}>
                        {row.index}
                      </button>
                    </th>
                    <td>
                      {experiment.cases.find((item) => item.id === row.case)?.target ?? row.case}
                    </td>
                    <td>
                      {row.condition !== "edit" && `${CONDITION_LABELS[row.condition]} `}
                      {row.condition !== "untouched" &&
                        settingText(row.settings, experiment, compact)}
                    </td>
                    {experiment.has_objective && (
                      <td>
                        {row.verdict?.status === "disputed" ? (
                          <span
                            className={cx(styles, "disputed")}
                            title={row.verdict.reasons.join(" ")}
                          >
                            <AlertTriangle size={12} aria-hidden="true" /> disputed
                            {row.verdict.recomputed_reward !== null && (
                              <small>
                                claimed {signed(row.verdict.claimed_reward ?? 0)}, recalculated{" "}
                                {signed(row.verdict.recomputed_reward)}
                              </small>
                            )}
                          </span>
                        ) : row.reward === null || row.reward === undefined ? (
                          row.status === "waiting" ? (
                            "…"
                          ) : row.verdict?.status === "unverified" ? (
                            "not checked"
                          ) : (
                            (STATE_WORDS[row.status] ?? row.status)
                          )
                        ) : (
                          <>
                            {signed(row.reward)}
                            {!row.admissible && <em> over a limit</em>}
                          </>
                        )}
                      </td>
                    )}
                    {experiment.relations.slice(0, 2).map((relation) => {
                      const gap = row.outcomes[relation.a] - row.outcomes[relation.b];
                      return (
                        <td key={`${relation.a}-${relation.b}-${relation.goal}`}>
                          {Number.isFinite(gap) ? signed(gap) : ""}
                        </td>
                      );
                    })}
                    <td>
                      {row.quantities.unrelated_drift === undefined
                        ? ""
                        : compact(row.quantities.unrelated_drift)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {rows.length > shown && (
            <button type="button" onClick={() => setShown(shown + PAGE * 5)}>
              Show more of {rows.length.toLocaleString("en-US")}
            </button>
          )}
        </section>
      </div>
      {open && (
        <TrialDetail
          runId={runId}
          row={open}
          results={results}
          onClose={() => setOpenTrial(undefined)}
          onPlay={() => onPlay({ case: open.case, settings: open.settings })}
        />
      )}
    </div>
  );
}
