import {
  CheckCircle2,
  Dices,
  LoaderCircle,
  Lock,
  Pause,
  Play,
  RotateCcw,
  Square,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import * as api from "./api";
import styles from "./Bench.module.css";
import { CurveChart } from "./charts";
import { PlaySurface } from "./PlaySurface";
import { CaseTokens, Notice, StrengthControl, VerdictNote, WatchedPlaces } from "./parts";
import {
  measuresOf,
  responseSeries,
  rowsFromSteps,
  rowsHolding,
  settingText,
} from "./resultsModel";
import { Goals, OutcomeScale, RewardBreakdown, TopTokens } from "./ScoreReadout";
import { compact, signed } from "./strengths";
import type {
  Evaluation,
  ExperimentView,
  ReplayResult,
  SessionSummary,
  Settings,
  StepRecord,
} from "./types";

export function startingSettings(experiment: ExperimentView): Settings {
  return Object.fromEntries(
    experiment.parameters.map((parameter) => [
      parameter.id,
      {
        value: Math.min(parameter.maximum, Math.max(parameter.minimum, 0)),
        sites: parameter.site_mode === "together" ? parameter.sites : parameter.sites.slice(0, 1),
      },
    ]),
  );
}

interface Action {
  case: string;
  settings: Settings;
  condition: "edit" | "random_direction";
}

function actionOf(step: StepRecord): Action {
  const action = step.action as unknown as Partial<Action>;
  return {
    case: String(action.case ?? ""),
    settings: action.settings ?? {},
    condition: action.condition ?? "edit",
  };
}

const who = (actor: string): string =>
  actor === "person" ? "by hand" : `by ${actor.replace(/[_:]/g, " ")}`;

/** The recorded session as bars of reward, with a slider to move through it. */
function Timeline({
  steps,
  cursor,
  experiment,
  onMove,
}: {
  steps: StepRecord[];
  cursor: number;
  experiment: ExperimentView;
  onMove: (index: number) => void;
}) {
  const [playing, setPlaying] = useState(false);
  useEffect(() => {
    if (!playing) return;
    if (cursor >= steps.length - 1) {
      setPlaying(false);
      return;
    }
    const timer = window.setTimeout(() => onMove(cursor + 1), 260);
    return () => window.clearTimeout(timer);
  }, [cursor, onMove, playing, steps.length]);
  // A disputed step keeps its place in the strip and shows no bar.
  const rewards = steps.map((step) => step.verdict?.reward ?? 0);
  const limit = Math.max(...rewards.map(Math.abs), 1e-9);
  const current = steps[cursor];
  const reward = current?.verdict?.reward;
  return (
    <section className={cx(styles, "timeline")} aria-label="Recorded steps">
      <button
        type="button"
        className={cx(styles, "icon-button")}
        aria-label={playing ? "Pause the recording" : "Play the recording"}
        disabled={steps.length < 2}
        onClick={() => {
          if (!playing && cursor >= steps.length - 1) onMove(0);
          setPlaying(!playing);
        }}
      >
        {playing ? <Pause size={14} /> : <Play size={14} />}
      </button>
      <div className={cx(styles, "strip")}>
        <div aria-hidden="true">
          {steps.slice(-240).map((step, index) => {
            const at = Math.max(0, steps.length - 240) + index;
            const size = (Math.abs(rewards[at]) / limit) * 50;
            return (
              <i
                key={step.step}
                className={cx(
                  styles,
                  at === cursor && "is-current",
                  step.actor !== "person" && "is-search",
                  step.verdict?.status === "disputed" && "is-disputed",
                )}
              >
                <b
                  className={cx(styles, rewards[at] < 0 && "is-cost")}
                  style={
                    rewards[at] < 0
                      ? { top: "50%", height: `${size}%` }
                      : { bottom: "50%", height: `${size}%` }
                  }
                />
              </i>
            );
          })}
        </div>
        <input
          type="range"
          aria-label="Recorded step"
          min={0}
          max={Math.max(0, steps.length - 1)}
          value={Math.max(0, cursor)}
          disabled={steps.length < 2}
          onChange={(event) => {
            setPlaying(false);
            onMove(Number(event.target.value));
          }}
        />
      </div>
      <p>
        {current ? (
          <>
            <b>
              Step {cursor + 1} of {steps.length}
            </b>{" "}
            {who(current.actor)}
            <span>
              {settingText(actionOf(current).settings, experiment, (value) => compact(value, 3))}
              {reward !== undefined && reward !== null && `, reward ${signed(reward)}`}
              {current.verdict?.status === "disputed" && ", reward disputed"}
            </span>
          </>
        ) : (
          "Every change you make is recorded here."
        )}
      </p>
    </section>
  );
}

function HeldOutResult({
  evaluation,
  experiment,
  onClose,
}: {
  evaluation: Evaluation;
  experiment: ExperimentView;
  onClose: () => void;
}) {
  const scored = evaluation.cases.flatMap((item) =>
    item.verdict.reward === null
      ? []
      : [{ reward: item.verdict.reward, random: item.random_reward }],
  );
  const mean = scored.reduce((total, item) => total + item.reward, 0) / Math.max(1, scored.length);
  const compared = scored.filter((item) => item.random !== null);
  const beaten = compared.filter((item) => item.reward > (item.random ?? 0)).length;
  const doubtful = evaluation.cases.filter((item) => item.verdict.status === "disputed").length;
  return (
    <section className={cx(styles, "held-out")} aria-label="Held-out results">
      <header>
        <h3>Held-out results</h3>
        <button
          type="button"
          className={cx(styles, "icon-button")}
          aria-label="Close held-out results"
          onClick={onClose}
        >
          <X size={14} />
        </button>
      </header>
      <p>
        {settingText(evaluation.settings, experiment, compact)}.{" "}
        {scored.length === 0 ? (
          "No case has a reward that could be used."
        ) : (
          <>
            Mean reward <b>{signed(mean)}</b> over {scored.length} case
            {scored.length === 1 ? "" : "s"}, ahead of an equally large random push in {beaten} of{" "}
            {compared.length}.
          </>
        )}
      </p>
      {doubtful > 0 && (
        <Notice tone="error">
          {doubtful} case
          {doubtful === 1 ? " has a disputed reward and is" : "s have disputed rewards and are"}{" "}
          left out of the average.
        </Notice>
      )}
      {evaluation.times_opened > 1 && (
        <Notice>
          These cases have been opened {evaluation.times_opened} times for this question. Each look
          makes them a little less independent.
        </Notice>
      )}
      <table className={cx(styles, "table")}>
        <thead>
          <tr>
            <th scope="col">Case</th>
            <th scope="col">Reward</th>
            <th scope="col">Random push</th>
          </tr>
        </thead>
        <tbody>
          {evaluation.cases.map((item) => (
            <tr key={item.case}>
              <th scope="row">
                {experiment.cases.find((entry) => entry.id === item.case)?.target ?? item.case}
              </th>
              <td>
                {item.verdict.reward === null ? item.verdict.status : signed(item.verdict.reward)}
              </td>
              <td>
                {item.random_reward === null
                  ? (item.random_verdict?.status ?? "—")
                  : signed(item.random_reward)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

/** Take the controls of one experiment, with every move recorded. */
export function PlayView({
  experiment,
  digest,
  worker,
  initial,
  sessionId,
}: {
  experiment: ExperimentView;
  digest: string;
  worker: string;
  initial?: { case: string; settings: Settings };
  /** Reopen a recorded session to look at it. New moves go into a fresh one. */
  sessionId?: string;
}) {
  const searchable = experiment.cases.filter((item) => item.split === "search");
  const held = experiment.cases.filter((item) => item.split === "held_out").length;
  const [caseId, setCaseId] = useState(initial?.case ?? searchable[0]?.id ?? "");
  const [settings, setSettings] = useState<Settings>(
    () => initial?.settings ?? startingSettings(experiment),
  );
  const [session, setSession] = useState<SessionSummary>();
  const [steps, setSteps] = useState<StepRecord[]>([]);
  const [cursor, setCursor] = useState(-1);
  const [random, setRandom] = useState(false);
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState<"opening" | "search" | "replay" | "held-out">();
  const [search, setSearch] = useState<{ method: "climb" | "random"; steps: number }>({
    method: "climb",
    steps: 24,
  });
  const [replayed, setReplayed] = useState<ReplayResult>();
  const [evaluation, setEvaluation] = useState<Evaluation>();
  const [confirming, setConfirming] = useState(false);
  const [active, setActive] = useState(experiment.parameters[0]?.id);
  const [measureId, setMeasureId] = useState<string>();
  const [pending, setPending] = useState(false);
  const queue = useRef<{ working: boolean; next?: Action; session?: string; follow: boolean }>({
    working: false,
    follow: true,
  });
  const searching = useRef<AbortController>(undefined);

  const report = useCallback((reason: unknown) => {
    setError(reason instanceof Error ? reason.message : String(reason));
  }, []);

  const record = useCallback((step: StepRecord, follow = true) => {
    setSteps((current) => {
      if (follow) setCursor(current.length);
      return [...current, step];
    });
    if (follow) setError(step.error ?? undefined);
  }, []);

  /** Send moves one at a time. While one is running, only the newest waiting move is kept. */
  const act = useCallback(
    async (action: Action) => {
      const line = queue.current;
      line.next = action;
      line.follow = true;
      setReplayed(undefined);
      if (line.working || !line.session) return;
      line.working = true;
      setPending(true);
      try {
        while (line.next && line.session) {
          const move: Action = line.next;
          line.next = undefined;
          const step = await api.takeStep(line.session, { ...move, seed: 151 });
          // An answer for a session that was closed or swapped meanwhile belongs nowhere here.
          if (queue.current !== line) return;
          // Someone who went back to read an earlier step is not pulled away from it.
          record(step, line.follow);
        }
      } catch (reason) {
        line.next = undefined;
        if (queue.current === line) report(reason);
      } finally {
        line.working = false;
        if (queue.current === line) setPending(false);
      }
    },
    [record, report],
  );

  // Opening depends on which experiment and worker this is, and not on the opening position.
  // biome-ignore lint/correctness/useExhaustiveDependencies: see above
  useEffect(() => {
    let current = true;
    queue.current = { working: false, follow: true };
    setPending(false);
    setBusy("opening");
    setSteps([]);
    setCursor(-1);
    setError(undefined);
    const ready = async () => {
      if (sessionId) {
        const found = await api.fetchSession(sessionId);
        if (!current) return;
        setSession(found.session);
        setSteps(found.steps);
        setCursor(found.steps.length - 1);
        const last = found.steps.at(-1);
        if (last) {
          setCaseId(actionOf(last).case);
          setSettings(actionOf(last).settings);
        }
        queue.current.session = found.session.id;
        return;
      }
      const opened = await api.openSession({ experiment_digest: digest }, worker);
      if (!current) return;
      setSession(opened.session);
      queue.current.session = opened.session.id;
      await act({ case: caseId, settings, condition: "edit" });
    };
    ready()
      .catch((reason: unknown) => current && report(reason))
      .finally(() => current && setBusy(undefined));
    return () => {
      current = false;
      queue.current = { working: false, follow: true };
      searching.current?.abort();
    };
  }, [digest, worker, sessionId]);

  const move = (next: Partial<Action>) => {
    const action: Action = {
      case: next.case ?? caseId,
      settings: next.settings ?? settings,
      condition: next.condition ?? (random ? "random_direction" : "edit"),
    };
    setCaseId(action.case);
    setSettings(action.settings);
    void act(action);
  };

  const show = useCallback(
    (index: number) => {
      const step = steps[index];
      if (!step) return;
      // Drop a move that has not been sent, and let one already sent be recorded quietly.
      queue.current.next = undefined;
      queue.current.follow = false;
      setCursor(index);
      const action = actionOf(step);
      setCaseId(action.case);
      setSettings(action.settings);
      setRandom(action.condition === "random_direction");
      setError(step.error ?? undefined);
    },
    [steps],
  );

  const runSearch = async () => {
    if (!session) return;
    const controller = new AbortController();
    searching.current = controller;
    setBusy("search");
    setRandom(false);
    setReplayed(undefined);
    let best: StepRecord | undefined;
    try {
      await api.streamSearch(
        session.id,
        { ...search, case: caseId, settings },
        (step) => {
          record(step);
          const action = actionOf(step);
          setSettings(action.settings);
          // Only a verified reward may choose where the search ends.
          const reward = step.verdict?.reward;
          const top = best?.verdict?.reward;
          if (
            step.verdict?.admissible &&
            reward !== undefined &&
            reward !== null &&
            (top === undefined || top === null || reward > top)
          ) {
            best = step;
          }
        },
        controller.signal,
      );
    } catch (reason) {
      if (!controller.signal.aborted) report(reason);
    } finally {
      setBusy(undefined);
      // End where the search did best. That step is already recorded, so nothing is sent.
      if (best) {
        const found = best;
        setSteps((current) => {
          const index = current.findIndex((step) => step.step === found.step);
          if (index >= 0) setCursor(index);
          return current;
        });
        setSettings(actionOf(best).settings);
      }
    }
  };

  /** Visit a few points because someone asked, then return to where they were. */
  const visit = async (places: Settings[]) => {
    const line = queue.current;
    if (!line.session || line.working) return;
    const home = cursor;
    line.working = true;
    setPending(true);
    try {
      for (const place of places) {
        const step = await api.takeStep(line.session, {
          case: caseId,
          settings: place,
          condition: "edit",
          seed: 151,
        });
        if (queue.current !== line) return;
        record(step, false);
      }
      setCursor(home);
    } catch (reason) {
      if (queue.current === line) report(reason);
    } finally {
      line.working = false;
      if (queue.current === line) setPending(false);
    }
  };

  const replay = async () => {
    if (!session) return;
    setBusy("replay");
    try {
      setReplayed(await api.replaySession(session.id));
    } catch (reason) {
      report(reason);
    } finally {
      setBusy(undefined);
    }
  };

  const openHeldOut = async () => {
    setConfirming(false);
    setBusy("held-out");
    try {
      setEvaluation(
        await api.evaluateSetting({
          worker,
          experiment_digest: digest,
          settings,
          parent: session?.id,
        }),
      );
    } catch (reason) {
      report(reason);
    } finally {
      setBusy(undefined);
    }
  };

  const shown = steps[cursor];
  const observation = shown?.observation;
  // The axis only grows within a case, so a dot moving always means a score moving.
  const range = useMemo<[number, number] | undefined>(() => {
    const values = steps
      .filter((step) => actionOf(step).case === caseId && step.observation)
      .flatMap((step) => Object.values(step.observation?.measurements.after.outcomes ?? {}));
    return values.length > 0 ? [Math.min(...values), Math.max(...values)] : undefined;
  }, [caseId, steps]);
  const rows = useMemo(() => rowsFromSteps(steps), [steps]);
  const measures = useMemo(
    () =>
      measuresOf({
        experiment,
        rows: rows.slice(0, 1),
        baselines: Object.fromEntries(
          steps.flatMap((step) =>
            step.observation ? [[actionOf(step).case, step.observation.measurements]] : [],
          ),
        ),
      }),
    [experiment, rows, steps],
  );
  const measure = measures.find((item) => item.id === measureId) ?? measures[0];
  const control = experiment.parameters.find((item) => item.id === active);
  const setting = control && settings[control.id];
  const current = experiment.cases.find((item) => item.id === caseId);
  const paired = experiment.parameters.length > 1;
  const surfaceMeasures = measures.filter((item) => !item.id.startsWith("change:"));
  const trusted = shown?.verdict ? shown.verdict.status === "verified" : false;
  const occupied = busy === "search" || busy === "replay" || busy === "held-out";

  return (
    <div className={cx(styles, "play")}>
      <aside className={cx(styles, "controls")} aria-label="Controls">
        {searchable.length > 1 && (
          <label className={cx(styles, "select")}>
            <span>Case</span>
            <select
              value={caseId}
              disabled={occupied}
              onChange={(event) => move({ case: event.target.value })}
            >
              {searchable.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.target}
                </option>
              ))}
            </select>
          </label>
        )}
        {experiment.parameters.map((parameter) => (
          <StrengthControl
            key={parameter.id}
            parameter={parameter}
            experiment={experiment}
            setting={settings[parameter.id]}
            disabled={occupied}
            onChange={(setting) => {
              setActive(parameter.id);
              move({ settings: { ...settings, [parameter.id]: setting } });
            }}
          />
        ))}
        <div className={cx(styles, "button-row")}>
          <button
            type="button"
            disabled={occupied}
            onClick={() => {
              setRandom(false);
              move({ settings: startingSettings(experiment), condition: "edit" });
            }}
          >
            <RotateCcw size={13} /> Reset
          </button>
          <button
            type="button"
            aria-pressed={random}
            disabled={occupied}
            title="Move the state just as far, but in a random direction"
            onClick={() => {
              setRandom(!random);
              move({ condition: random ? "edit" : "random_direction" });
            }}
          >
            <Dices size={13} /> Random push
          </button>
        </div>
        {random && (
          <Notice>
            The state moves just as far, in a random direction. If this works as well as your edit,
            the edit is not special.
          </Notice>
        )}
        {experiment.has_objective && (
          <section className={cx(styles, "search")}>
            <h3>Let a search play</h3>
            <div>
              <select
                aria-label="Search method"
                value={search.method}
                disabled={occupied}
                onChange={(event) =>
                  setSearch({ ...search, method: event.target.value as "climb" | "random" })
                }
              >
                <option value="climb">Climb from here</option>
                <option value="random">Random settings</option>
              </select>
              <input
                type="number"
                aria-label="Number of steps"
                min={1}
                max={500}
                value={search.steps}
                disabled={occupied}
                onChange={(event) =>
                  setSearch({
                    ...search,
                    steps: Math.min(500, Math.max(1, Math.round(Number(event.target.value)) || 1)),
                  })
                }
              />
              {busy === "search" ? (
                <button type="button" onClick={() => searching.current?.abort()}>
                  <Square size={11} fill="currentColor" /> Stop
                </button>
              ) : (
                <button
                  type="button"
                  disabled={occupied || !session}
                  onClick={() => void runSearch()}
                >
                  <Play size={11} fill="currentColor" /> Go
                </button>
              )}
            </div>
          </section>
        )}
        {held > 0 && (
          <section className={cx(styles, "search")}>
            <h3>
              <Lock size={12} aria-hidden="true" /> {held} held-out case{held === 1 ? "" : "s"}
            </h3>
            {confirming ? (
              <>
                <p>
                  This freezes the current setting and opens the cases. Glitchlab counts how often
                  they are opened.
                </p>
                <div>
                  <button type="button" onClick={() => void openHeldOut()}>
                    Open them
                  </button>
                  <button type="button" onClick={() => setConfirming(false)}>
                    Not yet
                  </button>
                </div>
              </>
            ) : (
              <button
                type="button"
                disabled={occupied || !session}
                onClick={() => setConfirming(true)}
              >
                Test this setting
              </button>
            )}
          </section>
        )}
      </aside>

      <div className={cx(styles, "stage")}>
        {current && <CaseTokens item={current} experiment={experiment} />}
        {error && <Notice tone="error">{error}</Notice>}
        {evaluation && (
          <HeldOutResult
            evaluation={evaluation}
            experiment={experiment}
            onClose={() => setEvaluation(undefined)}
          />
        )}
        {observation ? (
          <>
            <VerdictNote verdict={shown.verdict} quiet />
            {paired && (
              <PlaySurface
                experiment={experiment}
                rows={rows}
                measures={surfaceMeasures}
                caseId={caseId}
                requested={settings}
                evaluated={
                  actionOf(shown).condition === "edit" ? actionOf(shown).settings : undefined
                }
                pending={pending}
                disabled={occupied}
                measureId={measureId}
                onMeasure={setMeasureId}
                onMove={(next) => {
                  setRandom(false);
                  move({ settings: next, condition: "edit" });
                }}
                onMeasureCorners={(places) => void visit(places)}
              />
            )}
            <OutcomeScale
              experiment={experiment}
              measurements={observation.measurements}
              range={range}
            />
            {trusted && <Goals experiment={experiment} score={observation.score} />}
            {!paired && measure && control && setting && (
              <section className={cx(styles, "trail")} aria-label="Where you have been">
                <label className={cx(styles, "select")}>
                  <span>Your trail of</span>
                  <select value={measure.id} onChange={(event) => setMeasureId(event.target.value)}>
                    {measures.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.label}
                      </option>
                    ))}
                  </select>
                </label>
                <CurveChart
                  title={`${measure.label} at every strength you tried`}
                  series={responseSeries(
                    experiment,
                    rowsHolding(rows, control.id, settings, caseId),
                    control.id,
                    setting.sites,
                    measure,
                  ).filter((item) => item.points.length > 0)}
                  xLabel={`Strength of ${control.label}`}
                  yLabel=""
                  domain={[control.minimum, control.maximum]}
                  selected={setting.value}
                  height={220}
                />
              </section>
            )}
          </>
        ) : (
          !error && (
            <p className={cx(styles, "loading")} role="status">
              <LoaderCircle size={15} className={cx(styles, "spin")} /> Opening the experiment
            </p>
          )
        )}
      </div>

      <aside className={cx(styles, "details")} aria-label="Reward and tokens">
        {observation && (
          <>
            {trusted ? (
              <>
                <RewardBreakdown experiment={experiment} score={observation.score} />
                <VerdictNote verdict={shown.verdict} />
              </>
            ) : (
              experiment.has_objective && (
                <section aria-label="Reward">
                  <h3>Reward</h3>
                  <p>No usable reward for this step.</p>
                </section>
              )
            )}
            <TopTokens measurements={observation.measurements} />
            <WatchedPlaces
              experiment={experiment}
              observations={observation.measurements.observations}
            />
            <section className={cx(styles, "search")}>
              <h3>Recording</h3>
              <button
                type="button"
                disabled={occupied || steps.length === 0}
                title="Do every recorded step again on this worker and compare"
                onClick={() => void replay()}
              >
                {busy === "replay" ? (
                  <LoaderCircle size={13} className={cx(styles, "spin")} />
                ) : (
                  <RotateCcw size={13} />
                )}{" "}
                Repeat all {steps.length} steps and compare
              </button>
              {replayed &&
                (replayed.identical ? (
                  <p role="status">
                    <CheckCircle2 size={13} aria-hidden="true" /> All {replayed.steps.length} gave
                    identical results.
                  </p>
                ) : (
                  <Notice tone="error">
                    {replayed.steps.filter((step) => !step.identical).length} of{" "}
                    {replayed.steps.length} steps came out differently, by up to{" "}
                    {compact(Math.max(...replayed.steps.map((step) => step.largest_difference)))}.
                  </Notice>
                ))}
            </section>
          </>
        )}
      </aside>
      <Timeline steps={steps} cursor={cursor} experiment={experiment} onMove={show} />
    </div>
  );
}
