import type { GraphSpec } from "../types";
import type {
  CompiledExperiment,
  Evaluation,
  Inspection,
  ReplayResult,
  RunComparison,
  RunHistory,
  RunResults,
  RunSummary,
  SessionResponse,
  SessionSummary,
  Settings,
  StepRecord,
  TrialRecord,
  TrialScores,
  WorkerStatus,
} from "./types";

const ROOT = "/api/experiments";

/** An experiment named by the graph that draws it, or by the digest of a stored payload. */
export type ExperimentSource =
  | { graph: GraphSpec; node_id: string }
  | { experiment_digest: string };

export class ExperimentError extends Error {
  readonly details: string[];

  constructor(message: string, details: string[] = []) {
    super(message);
    this.details = details;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function failure(response: Response, label: string): Promise<ExperimentError> {
  const payload: unknown = await response.json().catch(() => undefined);
  const detail = isRecord(payload) ? payload.detail : undefined;
  if (isRecord(detail) && typeof detail.message === "string") {
    return new ExperimentError(
      detail.message,
      Array.isArray(detail.details) ? detail.details.map(String) : [],
    );
  }
  if (Array.isArray(detail) && isRecord(detail[0])) {
    return new ExperimentError(`${label} was refused: ${String(detail[0].msg)}`);
  }
  return new ExperimentError(`${label} failed (${response.status}).`);
}

async function request<T>(
  label: string,
  path: string,
  required: string[],
  init?: RequestInit & { json?: unknown },
): Promise<T> {
  const { json, ...options } = init ?? {};
  const response = await fetch(`${ROOT}${path}`, {
    ...options,
    ...(json === undefined
      ? {}
      : {
          method: options.method ?? "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(json),
        }),
  });
  if (!response.ok) throw await failure(response, label);
  const payload: unknown = await response.json().catch(() => undefined);
  if (!isRecord(payload) || required.some((name) => !(name in payload))) {
    throw new ExperimentError(`${label} returned an unexpected response.`);
  }
  return payload as T;
}

const at = encodeURIComponent;

export function inspectGraph(graph: GraphSpec, signal?: AbortSignal): Promise<Inspection> {
  return request("Checking the graph", "/inspect", ["nodes", "experiments"], {
    json: { graph },
    signal,
  });
}

export async function fetchWorkers(refresh = false): Promise<WorkerStatus[]> {
  const path = refresh ? "/workers?refresh=true" : "/workers";
  return (await request<{ workers: WorkerStatus[] }>("Listing workers", path, ["workers"])).workers;
}

export function compileExperiment(source: ExperimentSource): Promise<CompiledExperiment> {
  return request("Compiling", "/compile", ["report", "manifest", "plan"], { json: source });
}

export function fetchRuns(): Promise<{ runs: RunSummary[]; sessions: SessionSummary[] }> {
  return request("Listing runs", "/runs", ["runs", "sessions"]);
}

export async function startRun(source: ExperimentSource, worker: string): Promise<RunSummary> {
  const payload = { ...source, worker };
  return (
    await request<{ run: RunSummary }>("Starting the run", "/runs", ["run"], { json: payload })
  ).run;
}

export async function changeRun(runId: string, change: "stop" | "resume"): Promise<RunSummary> {
  const label = change === "stop" ? "Stopping the run" : "Resuming the run";
  return (
    await request<{ run: RunSummary }>(label, `/runs/${at(runId)}/${change}`, ["run"], {
      method: "POST",
    })
  ).run;
}

export function fetchResults(runId: string, signal?: AbortSignal): Promise<RunResults> {
  return request("Reading results", `/runs/${at(runId)}/results`, ["run", "rows", "experiment"], {
    signal,
  });
}

export function fetchTrial(runId: string, index: number): Promise<TrialRecord> {
  return request("Reading the trial", `/runs/${at(runId)}/trials/${index}`, ["receipt", "verdict"]);
}

/** The raw score of every word, for following a group score down to its tokens. */
export function fetchTrialScores(runId: string, index: number): Promise<TrialScores> {
  return request("Reading the scores", `/runs/${at(runId)}/trials/${index}/scores`, ["groups"]);
}

export function fetchHistory(runId: string): Promise<RunHistory> {
  return request("Reading run history", `/runs/${at(runId)}/history`, ["events"]);
}

export function compareRuns(left: string, right: string): Promise<RunComparison> {
  return request("Comparing runs", `/compare?left=${at(left)}&right=${at(right)}`, ["matched"]);
}

export function importArchive(
  file: Blob,
): Promise<{ kind: "experiment" | "run"; experiment_digest: string; run_id: string | null }> {
  return request("Importing", "/import", ["kind", "experiment_digest"], {
    method: "POST",
    headers: { "Content-Type": "application/zip" },
    body: file,
  });
}

export function openSession(source: ExperimentSource, worker: string): Promise<SessionResponse> {
  return request("Opening the experiment", "/sessions", ["session", "experiment", "steps"], {
    json: { ...source, worker },
  });
}

export function fetchSession(sessionId: string): Promise<SessionResponse> {
  return request("Reading the session", `/sessions/${at(sessionId)}`, ["session", "steps"]);
}

export function takeStep(
  sessionId: string,
  step: {
    case: string;
    settings: Settings;
    condition?: "edit" | "random_direction";
    seed?: number;
  },
): Promise<StepRecord> {
  return request("This change", `/sessions/${at(sessionId)}/steps`, ["step", "action"], {
    json: step,
  });
}

/** Let a search play, handing over each step as soon as it is recorded. */
export async function streamSearch(
  sessionId: string,
  search: { method: "random" | "climb"; case: string; settings: Settings; steps: number },
  onStep: (step: StepRecord) => void,
  signal: AbortSignal,
): Promise<void> {
  const response = await fetch(`${ROOT}/sessions/${at(sessionId)}/search`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(search),
    signal,
  });
  if (!response.ok || !response.body) throw await failure(response, "The search");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let rest = "";
  for (;;) {
    const { done, value } = await reader.read();
    rest += decoder.decode(value, { stream: !done });
    const lines = rest.split("\n");
    rest = lines.pop() ?? "";
    for (const line of lines) if (line.trim()) onStep(JSON.parse(line) as StepRecord);
    if (done) break;
  }
}

export function replaySession(sessionId: string): Promise<ReplayResult> {
  return request("Replaying", `/sessions/${at(sessionId)}/replay`, ["steps", "identical"], {
    method: "POST",
  });
}

export function evaluateSetting(body: {
  worker: string;
  experiment_digest: string;
  settings: Settings;
  parent?: string;
}): Promise<Evaluation> {
  return request("The held-out test", "/evaluate", ["cases", "times_opened"], { json: body });
}

export const payloadUrl = (digest: string): string => `${ROOT}/bundles/${at(digest)}/archive`;
export const runArchiveUrl = (runId: string): string => `${ROOT}/runs/${at(runId)}/archive`;
