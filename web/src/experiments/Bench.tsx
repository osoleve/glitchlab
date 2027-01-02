import { FlaskConical, LoaderCircle, Play, X } from "lucide-react";
import { type KeyboardEvent, useCallback, useEffect, useRef, useState } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import type { GraphSpec } from "../types";
import * as api from "./api";
import styles from "./Bench.module.css";
import { HistoryView } from "./HistoryView";
import { SimulatedBadge } from "./NodeFace";
import { PayloadView } from "./PayloadView";
import { PlayView } from "./PlayView";
import { Notice } from "./parts";
import { ResultsView } from "./ResultsView";
import type { SurfaceMemory } from "./SurfaceExplorer";
import type { CompiledExperiment, RunSummary, Settings } from "./types";

export type BenchTab = "play" | "results" | "history" | "payload";

export interface BenchRequest {
  tab: BenchTab;
  /** The Experiment node to compile. Without one, the bench opens on past runs. */
  nodeId?: string;
  /** Start every planned trial as soon as the experiment is ready. */
  start?: boolean;
}

const TABS: { id: BenchTab; label: string }[] = [
  { id: "play", label: "Play" },
  { id: "results", label: "Results" },
  { id: "payload", label: "Payload" },
  { id: "history", label: "History" },
];
const WORKER_KEY = "glitchlab.experiment-worker";

/** The full-window workspace for one experiment: play with it, run it, read it, hand it over. */
export function Bench({
  graph,
  request,
  onClose,
  onOpenGraph,
}: {
  graph: GraphSpec;
  request: BenchRequest;
  onClose: () => void;
  onOpenGraph: (graph: GraphSpec) => void;
}) {
  const [tab, setTab] = useState<BenchTab>(request.tab);
  const [compiled, setCompiled] = useState<CompiledExperiment>();
  const [worker, setWorker] = useState("");
  const [runId, setRunId] = useState<string>();
  const [run, setRun] = useState<RunSummary>();
  const [play, setPlay] = useState<{
    key: number;
    initial?: { case: string; settings: Settings };
    sessionId?: string;
  }>({ key: 0 });
  const [memory, setMemory] = useState<SurfaceMemory>({});
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(Boolean(request.nodeId));
  const dialog = useRef<HTMLDivElement>(null);
  // The bench keeps the experiment it was opened with, even if the canvas changes behind it.
  const [source, setSource] = useState<api.ExperimentSource | undefined>(() =>
    request.nodeId ? { graph, node_id: request.nodeId } : undefined,
  );

  const report = useCallback((reason: unknown) => {
    setError(reason instanceof Error ? reason.message : String(reason));
  }, []);
  const load = useCallback(async (from: api.ExperimentSource) => {
    setBusy(true);
    setError(undefined);
    try {
      const found = await api.compileExperiment(from);
      const able = found.report.workers.filter((item) => item.eligible).map((item) => item.name);
      const remembered = window.localStorage.getItem(WORKER_KEY) ?? "";
      const chosen = able.includes(remembered) ? remembered : (able[0] ?? "");
      setCompiled(found);
      setWorker(chosen);
      return { found, worker: chosen };
    } finally {
      setBusy(false);
    }
  }, []);
  const launch = useCallback(
    async (from: api.ExperimentSource, on: string) => {
      setError(undefined);
      try {
        const started = await api.startRun(from, on);
        setRun(started);
        setRunId(started.id);
        setTab("results");
      } catch (reason) {
        report(reason);
      }
    },
    [report],
  );

  const opened = useRef(false);
  useEffect(() => {
    dialog.current?.focus();
    if (opened.current || !source) return;
    opened.current = true;
    load(source)
      .then(async ({ found, worker: on }) => {
        if (request.start && on) return launch(source, on);
        // Reopening an experiment brings back its latest run.
        const { runs } = await api.fetchRuns();
        const latest = runs.find((item) => item.experiment_digest === found.experiment.digest);
        if (latest) {
          setRun(latest);
          setRunId(latest.id);
        }
      })
      .catch(report);
  }, [launch, load, report, request.start, source]);

  const openStored = async (digest: string, next: BenchTab) => {
    const from = { experiment_digest: digest };
    setSource(from);
    try {
      await load(from);
      setTab(next);
    } catch (reason) {
      report(reason);
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      onClose();
      return;
    }
    // Canvas shortcuts must not reach the graph behind the bench.
    event.stopPropagation();
    if (event.key !== "Tab") return;
    const stops = [
      ...(dialog.current?.querySelectorAll<HTMLElement>(
        'a[href], button:not(:disabled), input:not(:disabled):not([hidden]), select:not(:disabled), summary, [tabindex="0"]',
      ) ?? []),
    ].filter((element) => element.offsetParent !== null);
    const [first, last] = [stops[0], stops[stops.length - 1]];
    if (event.shiftKey && (document.activeElement === first || event.target === dialog.current)) {
      event.preventDefault();
      last?.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first?.focus();
    }
  };
  const moveTab = (event: KeyboardEvent) => {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!step) return;
    event.preventDefault();
    const available = TABS.filter((item) => usable(item.id));
    const index = available.findIndex((item) => item.id === tab);
    const next = available[(index + step + available.length) % available.length];
    setTab(next.id);
    dialog.current?.querySelector<HTMLElement>(`#bench-tab-${next.id}`)?.focus();
  };
  const usable = (id: BenchTab): boolean =>
    id === "history" || (id === "results" ? Boolean(runId || compiled) : Boolean(compiled));

  const view = compiled?.experiment;
  const simulated = view?.simulated ?? run?.simulated ?? false;
  return (
    <div
      ref={dialog}
      className={cx(styles, "bench")}
      role="dialog"
      aria-modal="true"
      aria-label={view ? `Experiment: ${view.title}` : "Experiments"}
      tabIndex={-1}
      onKeyDown={onKeyDown}
    >
      <header className={cx(styles, "bench-header")}>
        <span className={cx(styles, "mark")} aria-hidden="true">
          <FlaskConical size={18} />
        </span>
        <div className={cx(styles, "bench-title")}>
          <h2>
            {view?.title ?? "Experiments"}{" "}
            {simulated && <SimulatedBadge>Simulated model</SimulatedBadge>}
          </h2>
          {view?.question && <p>{view.question}</p>}
        </div>
        <div className={cx(styles, "tabs")} role="tablist" aria-label="Experiment views">
          {TABS.map((item) => (
            <button
              key={item.id}
              id={`bench-tab-${item.id}`}
              type="button"
              role="tab"
              aria-selected={tab === item.id}
              tabIndex={tab === item.id ? 0 : -1}
              disabled={!usable(item.id)}
              onClick={() => setTab(item.id)}
              onKeyDown={moveTab}
            >
              {item.label}
            </button>
          ))}
        </div>
        {compiled && (
          <div className={cx(styles, "launch")}>
            <select
              aria-label="Worker"
              value={worker}
              onChange={(event) => {
                window.localStorage.setItem(WORKER_KEY, event.target.value);
                setWorker(event.target.value);
              }}
            >
              {compiled.report.workers.map((item) => (
                <option key={item.name} value={item.name} disabled={!item.eligible}>
                  {item.label}
                </option>
              ))}
            </select>
            <button
              type="button"
              className={cx(styles, "primary")}
              disabled={!worker || !source || ["running", "stopping"].includes(run?.status ?? "")}
              onClick={() => source && void launch(source, worker)}
            >
              <Play size={12} fill="currentColor" /> Run{" "}
              {compiled.experiment.trials.toLocaleString("en-US")} trial
              {compiled.experiment.trials === 1 ? "" : "s"}
            </button>
          </div>
        )}
        <button
          type="button"
          className={cx(styles, "icon-button")}
          aria-label="Back to the canvas"
          title="Back to the canvas (Esc)"
          onClick={onClose}
        >
          <X size={16} />
        </button>
      </header>
      <div
        className={cx(styles, "bench-body")}
        role="tabpanel"
        aria-labelledby={`bench-tab-${tab}`}
      >
        {error && <Notice tone="error">{error}</Notice>}
        {busy && (
          <p className={cx(styles, "loading")} role="status">
            <LoaderCircle size={15} className={cx(styles, "spin")} /> Compiling the experiment
          </p>
        )}
        {tab === "play" &&
          compiled &&
          view &&
          (view.parameters.length === 0 ? (
            <Notice>This experiment has no edit, so there is nothing to play with.</Notice>
          ) : worker ? (
            <PlayView
              key={`${view.digest}-${worker}-${play.key}`}
              experiment={view}
              digest={view.digest}
              worker={worker}
              initial={play.initial}
              sessionId={play.sessionId}
            />
          ) : (
            <Notice tone="warning">No worker can run this experiment. See Payload for why.</Notice>
          ))}
        {tab === "results" &&
          (runId ? (
            <ResultsView
              key={runId}
              runId={runId}
              memory={memory}
              onRemember={setMemory}
              onRunChange={(found) => setRun(found.run)}
              onPlay={(initial) => {
                setPlay({ key: play.key + 1, initial });
                setTab("play");
              }}
            />
          ) : (
            <p className={cx(styles, "loading")}>
              This experiment has not run yet. Press Run to try every planned trial.
            </p>
          ))}
        {tab === "payload" && compiled && <PayloadView compiled={compiled} />}
        {tab === "history" && (
          <HistoryView
            current={view?.digest}
            onOpenRun={(chosen) => {
              setRun(chosen);
              setRunId(chosen.id);
              void openStored(chosen.experiment_digest, "results");
            }}
            onOpenSession={(session) => {
              setRunId(undefined);
              setPlay({ key: play.key + 1, sessionId: session.id });
              void openStored(session.experiment_digest, "play").then(() =>
                setWorker(session.worker),
              );
            }}
            onOpenExperiment={(digest) => {
              setRunId(undefined);
              void openStored(digest, "payload");
            }}
            onOpenGraph={onOpenGraph}
          />
        )}
      </div>
    </div>
  );
}
