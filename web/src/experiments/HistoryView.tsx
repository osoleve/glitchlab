import { ArrowLeftRight, Download, GitFork, LoaderCircle, Upload } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import type { GraphSpec } from "../types";
import * as api from "./api";
import styles from "./Bench.module.css";
import { SimulatedBadge } from "./NodeFace";
import { Notice } from "./parts";
import { compact, signed } from "./strengths";
import type { RunComparison, RunSummary, SessionSummary } from "./types";
import { STATUS_LABELS, shortTime } from "./words";

function Comparison({ comparison }: { comparison: RunComparison }) {
  const { left, right } = comparison;
  const changed = comparison.matched.filter((item) => !item.identical);
  return (
    <section className={cx(styles, "comparison")} aria-label="Comparison">
      <h3>
        {left.title} <ArrowLeftRight size={13} aria-label="against" /> {right.title}
      </h3>
      <p>
        {comparison.same_experiment
          ? "Both ran the same experiment."
          : comparison.same_question
            ? "They ask the same question in different ways."
            : "They ask different questions."}{" "}
        {comparison.matched.length.toLocaleString("en-US")} trials match
        {comparison.matched.length > 0 &&
          (changed.length === 0
            ? ", all identical"
            : `, and ${changed.length} gave different scores, by up to ${compact(comparison.largest_difference)}`)}
        .
      </p>
      {comparison.remarks.map((remark) => (
        <Notice key={remark}>{remark}</Notice>
      ))}
      {comparison.differences.length > 0 && (
        <table className={cx(styles, "table", "is-wrapped")}>
          <thead>
            <tr>
              <th scope="col">What differs</th>
              <th scope="col">{shortTime(left.created_at)}</th>
              <th scope="col">{shortTime(right.created_at)}</th>
            </tr>
          </thead>
          <tbody>
            {comparison.differences.map((item) => (
              <tr key={item.aspect}>
                <th scope="row">{item.aspect}</th>
                <td>{item.left}</td>
                <td>{item.right}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {comparison.matched.length > 0 && (
        <details className={cx(styles, "raw")}>
          <summary>Matching trials</summary>
          <table className={cx(styles, "table")}>
            <thead>
              <tr>
                <th scope="col">Trial</th>
                <th scope="col">Left reward</th>
                <th scope="col">Right reward</th>
                <th scope="col">Largest score difference</th>
              </tr>
            </thead>
            <tbody>
              {comparison.matched.slice(0, 200).map((item) => (
                <tr key={`${item.left}-${item.right}`}>
                  <th scope="row">{item.label}</th>
                  <td>{item.left_reward === null ? "—" : signed(item.left_reward)}</td>
                  <td>{item.right_reward === null ? "—" : signed(item.right_reward)}</td>
                  <td>{item.identical ? "identical" : compact(item.largest_difference)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </section>
  );
}

/** Every run and recorded session, with import, comparison and a way back to the canvas. */
export function HistoryView({
  current,
  onOpenRun,
  onOpenSession,
  onOpenExperiment,
  onOpenGraph,
}: {
  /** Digest of the experiment on the bench, so its own history can be marked. */
  current?: string;
  onOpenRun: (run: RunSummary) => void;
  onOpenSession: (session: SessionSummary) => void;
  onOpenExperiment: (digest: string) => void;
  onOpenGraph: (graph: GraphSpec) => void;
}) {
  const [runs, setRuns] = useState<RunSummary[]>();
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [picked, setPicked] = useState<string[]>([]);
  const [comparison, setComparison] = useState<RunComparison>();
  const [error, setError] = useState<string>();
  const [notice, setNotice] = useState<string>();
  const file = useRef<HTMLInputElement>(null);

  const report = (reason: unknown) =>
    setError(reason instanceof Error ? reason.message : String(reason));
  const load = useCallback(() => {
    api
      .fetchRuns()
      .then((found) => {
        setRuns(found.runs);
        setSessions(found.sessions.filter((session) => session.steps > 0));
      })
      .catch((reason: unknown) => {
        setRuns([]);
        setError(reason instanceof Error ? reason.message : String(reason));
      });
  }, []);
  useEffect(load, [load]);

  const importFile = async (chosen: File) => {
    setError(undefined);
    setNotice(undefined);
    try {
      const found = await api.importArchive(chosen);
      if (found.kind === "run") {
        setNotice("Run imported and verified.");
        load();
      } else {
        onOpenExperiment(found.experiment_digest);
      }
    } catch (reason) {
      const details = reason instanceof api.ExperimentError ? reason.details : [];
      setError(
        [reason instanceof Error ? reason.message : String(reason), ...details.slice(0, 3)].join(
          " ",
        ),
      );
    }
  };
  const fork = async (run: RunSummary) => {
    try {
      const history = await api.fetchHistory(run.id);
      if (history.graph) onOpenGraph(history.graph as GraphSpec);
    } catch (reason) {
      report(reason);
    }
  };

  return (
    <div className={cx(styles, "history")}>
      <div className={cx(styles, "filters")}>
        <h3>Runs</h3>
        <button
          type="button"
          disabled={picked.length !== 2}
          onClick={() => {
            // The older run goes on the left, so changes read forward in time.
            const order = [...picked].sort(
              (a, b) =>
                (runs?.findIndex((run) => run.id === b) ?? 0) -
                (runs?.findIndex((run) => run.id === a) ?? 0),
            );
            api.compareRuns(order[0], order[1]).then(setComparison).catch(report);
          }}
        >
          <ArrowLeftRight size={13} />{" "}
          {picked.length === 2 ? "Compare these two" : "Tick two to compare"}
        </button>
        <button type="button" onClick={() => file.current?.click()}>
          <Upload size={13} /> Import a payload or run
        </button>
        <input
          ref={file}
          type="file"
          accept=".zip,application/zip"
          hidden
          aria-label="Import a payload or run"
          onChange={(event) => {
            const chosen = event.target.files?.[0];
            event.target.value = "";
            if (chosen) void importFile(chosen);
          }}
        />
      </div>
      {error && <Notice tone="error">{error}</Notice>}
      {notice && <Notice>{notice}</Notice>}
      {comparison && <Comparison comparison={comparison} />}
      {!runs && (
        <p className={cx(styles, "loading")} role="status">
          <LoaderCircle size={15} className={cx(styles, "spin")} /> Reading history
        </p>
      )}
      {runs?.length === 0 && (
        <p>No runs yet. Press Run on an Experiment card, or import one that someone sent you.</p>
      )}
      {runs && runs.length > 0 && (
        <div className={cx(styles, "table-scroll")}>
          <table className={cx(styles, "table")}>
            <thead>
              <tr>
                <th scope="col">Compare</th>
                <th scope="col">Experiment</th>
                <th scope="col">When</th>
                <th scope="col">Trials</th>
                <th scope="col">Worker</th>
                <td />
              </tr>
            </thead>
            <tbody>
              {runs.map((run) => (
                <tr
                  key={run.id}
                  className={cx(styles, run.experiment_digest === current && "is-held")}
                >
                  <td>
                    <input
                      type="checkbox"
                      aria-label={`Compare ${run.title} from ${shortTime(run.created_at)}`}
                      checked={picked.includes(run.id)}
                      onChange={(event) =>
                        setPicked(
                          event.target.checked
                            ? [...picked, run.id].slice(-2)
                            : picked.filter((id) => id !== run.id),
                        )
                      }
                    />
                  </td>
                  <th scope="row">
                    <button type="button" onClick={() => onOpenRun(run)}>
                      {run.title}
                    </button>{" "}
                    <code title="Experiment digest">{run.experiment_digest.slice(0, 8)}</code>
                  </th>
                  <td>{shortTime(run.created_at)}</td>
                  <td>
                    {run.committed} of {run.trials}
                    {run.status !== "completed" && `, ${STATUS_LABELS[run.status].toLowerCase()}`}
                  </td>
                  <td>
                    {run.worker_label} {run.simulated && <SimulatedBadge />}
                  </td>
                  <td className={cx(styles, "row-actions")}>
                    {run.has_graph && (
                      <button
                        type="button"
                        title="Open the graph that made this run in a new tab"
                        onClick={() => void fork(run)}
                      >
                        <GitFork size={13} /> Open graph
                      </button>
                    )}
                    <a href={api.runArchiveUrl(run.id)} download aria-label={`Export ${run.title}`}>
                      <Download size={13} />
                    </a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {sessions.length > 0 && (
        <>
          <h3>Recorded play</h3>
          <div className={cx(styles, "table-scroll")}>
            <table className={cx(styles, "table")}>
              <thead>
                <tr>
                  <th scope="col">Experiment</th>
                  <th scope="col">When</th>
                  <th scope="col">Steps</th>
                  <th scope="col">Worker</th>
                </tr>
              </thead>
              <tbody>
                {sessions.map((session) => (
                  <tr key={session.id}>
                    <th scope="row">
                      <button type="button" onClick={() => onOpenSession(session)}>
                        {session.title}
                      </button>{" "}
                      {session.mode === "evaluate" && "held-out test"}
                    </th>
                    <td>{shortTime(session.opened_at)}</td>
                    <td>{session.steps}</td>
                    <td>
                      {session.worker} {session.simulated && <SimulatedBadge />}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
