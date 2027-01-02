import {
  AlertTriangle,
  ChevronLeft,
  ChevronRight,
  CircleDashed,
  FileBox,
  Info,
  Play,
  Zap,
} from "lucide-react";
import { type KeyboardEvent, type PointerEvent, useEffect, useId, useRef, useState } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import type { WorkflowNodeData } from "../types";
import styles from "./NodeFace.module.css";
import { compact, fraction, snap, toggleStrength } from "./strengths";
import type {
  CasesView,
  CompileIssue,
  ExperimentReport,
  ModelView,
  NodeInspection,
  ObjectiveView,
  SideView,
  WordsView,
} from "./types";
import {
  formatVisits,
  modelVisits,
  tokenRule,
  type Visit,
  visitKey,
  visitsBetween,
} from "./visits";
import { QUANTITY_LABELS, visibleText } from "./words";

export function SimulatedBadge({ children = "Simulated" }: { children?: string }) {
  return (
    <span
      className={cx(styles, "simulated")}
      title="These numbers come from a small hand-written network, not a real language model."
    >
      {children}
    </span>
  );
}

interface FaceProps {
  data: WorkflowNodeData;
  inspection?: NodeInspection;
}

/** Whether a field takes its value from a wire, which makes the face read-only for it. */
function wired(data: WorkflowNodeData, field: string): boolean {
  const mode = data.controlPorts[field];
  return mode === "input" || mode === "passthrough";
}

function CheckpointFace({ inspection }: FaceProps) {
  const model = inspection?.view?.model as ModelView | undefined;
  if (!model) return null;
  const loop = model.repeated_layers;
  return (
    <div className={cx(styles, "model")}>
      <div className={cx(styles, "facts")}>
        {model.simulated && <SimulatedBadge />}
        <span>{model.layers} layers</span>
        <span>{model.vocabulary_size.toLocaleString("en-US")} tokens</span>
      </div>
      {loop.length > 0 && (
        <p>
          Layers {Math.min(...loop)}–{Math.max(...loop)} run {model.passes} times
        </p>
      )}
    </div>
  );
}

function differs(side: SideView, other: SideView | null, index: number): boolean {
  if (!other) return false;
  return !other.tokens.some((token) => token.text === side.tokens[index].text);
}

function CaseLine({
  side,
  other,
  label,
}: {
  side: SideView;
  other: SideView | null;
  label: string;
}) {
  return (
    <p className={cx(styles, "case-line")}>
      <i>{label}</i>
      <span>
        {side.tokens.map((token, index) => (
          <b key={index} className={cx(styles, differs(side, other, index) && "is-different")}>
            {token.text}
          </b>
        ))}
      </span>
    </p>
  );
}

function CasesFace({ inspection }: FaceProps) {
  const view = inspection?.view as unknown as CasesView | undefined;
  if (!view?.cases) return null;
  const shown = view.cases.slice(0, 3);
  return (
    <div className={cx(styles, "cases")}>
      <ol>
        {shown.map((item, index) => (
          <li key={index}>
            <CaseLine side={item.target} other={item.source} label="target" />
            {item.source && <CaseLine side={item.source} other={item.target} label="source" />}
          </li>
        ))}
      </ol>
      {view.count > shown.length && <small>and {view.count - shown.length} more</small>}
    </div>
  );
}

function TokenRow({
  side,
  label,
  disabled,
  onPick,
}: {
  side: SideView;
  label: string;
  disabled: boolean;
  onPick: (index: number) => void;
}) {
  return (
    <fieldset className={cx(styles, "token-row")} aria-label={`${label} tokens`}>
      <i>{label}</i>
      <div>
        {side.tokens.map((token, index) => (
          <button
            type="button"
            key={index}
            className={cx(styles, "token", index === side.index && "is-chosen")}
            aria-pressed={index === side.index}
            aria-label={`Token ${index}: ${token.text.trim() || "space"}`}
            title={`Token ${index} · id ${token.id}`}
            disabled={disabled}
            onClick={() => onPick(index)}
          >
            {visibleText(token.text)}
          </button>
        ))}
      </div>
    </fieldset>
  );
}

/** Layers run left to right and passes top to bottom, so the repeated block stands out. */
export function VisitGrid({
  model,
  chosen,
  point,
  disabled = false,
  onChange,
}: {
  model: ModelView;
  chosen: Visit[];
  point: string;
  disabled?: boolean;
  onChange: (visits: Visit[]) => void;
}) {
  const visits = modelVisits(model);
  const [focus, setFocus] = useState(() => chosen[0] ?? visits[0]);
  // A drag is previewed here and written once, so it undoes in one step.
  const [draft, setDraft] = useState<{ start: Visit; visits: Visit[] }>();
  const grid = useRef<HTMLTableElement>(null);
  const keys = new Set((draft?.visits ?? chosen).map(visitKey));
  const offers = (layer: number) =>
    model.sites.find((site) => site.layer_index === layer)?.points.includes(point) ?? false;
  const choose = (next: Visit[]) => {
    if (!disabled && next.length > 0) onChange(next);
  };
  const toggle = (visit: Visit) =>
    choose(
      keys.has(visitKey(visit))
        ? chosen.filter((item) => visitKey(item) !== visitKey(visit))
        : [...chosen, visit],
    );
  const press = (event: PointerEvent, visit: Visit) => {
    if (event.button !== 0) return;
    setFocus(visit);
    if (event.shiftKey || event.ctrlKey || event.metaKey) {
      toggle(visit);
      return;
    }
    setDraft({ start: visit, visits: [visit] });
  };
  const settle = useRef<(keep: boolean) => void>(undefined);
  settle.current = (keep) => {
    if (keep && draft) choose(draft.visits);
    setDraft(undefined);
  };
  const dragging = draft !== undefined;
  useEffect(() => {
    if (!dragging) return;
    const finish = () => settle.current?.(true);
    const abandon = () => settle.current?.(false);
    window.addEventListener("pointerup", finish);
    window.addEventListener("pointercancel", abandon);
    return () => {
      window.removeEventListener("pointerup", finish);
      window.removeEventListener("pointercancel", abandon);
    };
  }, [dragging]);
  const move = (event: KeyboardEvent, visit: Visit) => {
    const step = {
      ArrowLeft: [-1, 0],
      ArrowRight: [1, 0],
      ArrowUp: [0, -1],
      ArrowDown: [0, 1],
    }[event.key];
    if (step) {
      event.preventDefault();
      event.stopPropagation();
      const next =
        visits.find(
          (item) => item.layer === visit.layer + step[0] && item.pass === visit.pass + step[1],
        ) ?? visits.find((item) => step[0] !== 0 && item.layer === visit.layer + step[0]);
      if (!next) return;
      setFocus(next);
      grid.current?.querySelector<HTMLButtonElement>(`[data-visit="${visitKey(next)}"]`)?.focus();
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      event.stopPropagation();
      if (event.shiftKey) toggle(visit);
      else choose([visit]);
    }
  };
  const deep = model.layers > 12;
  const layers = Array.from({ length: model.layers }, (_, layer) => layer);
  const passes = Array.from({ length: model.passes }, (_, index) => index + 1);
  return (
    <div className={cx(styles, "visit-scroll", "nowheel")} data-deep={deep || undefined}>
      <table
        ref={grid}
        className={cx(styles, "visit-grid", deep && "is-deep")}
        aria-label="Layers and passes"
      >
        <thead>
          <tr>
            <td />
            {layers.map((layer) => (
              <th key={layer} scope="col">
                <button
                  type="button"
                  tabIndex={-1}
                  disabled={disabled}
                  aria-label={`Every pass of layer ${layer}`}
                  onClick={() => choose(visits.filter((visit) => visit.layer === layer))}
                >
                  {deep && layer % 4 !== 0 ? "·" : layer}
                </button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {passes.map((pass) => (
            <tr key={pass}>
              <th scope="row">
                <button
                  type="button"
                  tabIndex={-1}
                  disabled={disabled}
                  aria-label={`Every layer on pass ${pass}`}
                  onClick={() => choose(visits.filter((visit) => visit.pass === pass))}
                >
                  pass {pass}
                </button>
              </th>
              {layers.map((layer) => {
                const visit = { layer, pass };
                const key = visitKey(visit);
                if (!visits.some((item) => visitKey(item) === key)) {
                  return <td key={layer} aria-hidden="true" />;
                }
                const active = keys.has(key);
                return (
                  <td key={layer}>
                    <button
                      type="button"
                      data-visit={key}
                      className={cx(
                        styles,
                        "visit",
                        active && "is-chosen",
                        model.repeated_layers.includes(layer) && "is-repeated",
                      )}
                      aria-pressed={active}
                      aria-label={`Layer ${layer}, pass ${pass}`}
                      title={`Layer ${layer}, pass ${pass}`}
                      tabIndex={visitKey(focus ?? visit) === key ? 0 : -1}
                      disabled={disabled || !offers(layer)}
                      onPointerDown={(event) => press(event, visit)}
                      onPointerEnter={() => {
                        if (draft) {
                          setDraft({
                            ...draft,
                            visits: visitsBetween(draft.start, visit, model),
                          });
                        }
                      }}
                      onKeyDown={(event) => move(event, visit)}
                    />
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

function SiteFace({ data, inspection }: FaceProps) {
  const view = inspection?.view as unknown as
    | (CasesView & { model: ModelView; visits: [number, number][] })
    | undefined;
  const [position, setPosition] = useState(0);
  if (!view?.cases) return null;
  const index = Math.min(position, view.cases.length - 1);
  const shown = view.cases[index];
  const pick = (side: SideView, at: number) => data.onUpdateFields?.(tokenRule(side.tokens, at));
  const locked = ["token", "match", "occurrence", "index"].some((name) => wired(data, name));
  const chosen = view.visits.map(([layer, pass]) => ({ layer, pass }));
  const point = String(data.config.point ?? view.model.points[0]?.id);
  return (
    <div className={cx(styles, "site")}>
      {view.cases.length > 1 && (
        <div className={cx(styles, "pager")}>
          <button
            type="button"
            aria-label="Previous case"
            disabled={index === 0}
            onClick={() => setPosition(index - 1)}
          >
            <ChevronLeft size={11} />
          </button>
          <span>
            case {index + 1} of {view.count}
          </span>
          <button
            type="button"
            aria-label="Next case"
            disabled={index >= view.cases.length - 1}
            onClick={() => setPosition(index + 1)}
          >
            <ChevronRight size={11} />
          </button>
        </div>
      )}
      <TokenRow
        side={shown.target}
        label="target"
        disabled={locked}
        onPick={(at) => pick(shown.target, at)}
      />
      {shown.source && (
        <TokenRow
          side={shown.source}
          label="source"
          disabled={locked}
          onPick={(at) => pick(shown.source as SideView, at)}
        />
      )}
      <VisitGrid
        model={view.model}
        chosen={chosen}
        point={point}
        disabled={wired(data, "visits")}
        onChange={(visits) => data.onUpdateFields?.({ visits: formatVisits(visits, view.model) })}
      />
      {view.model.points.length > 1 && (
        <label className={cx(styles, "point")}>
          <span>point</span>
          <select
            aria-label={`Point in the layer for ${data.title}`}
            value={point}
            disabled={wired(data, "point")}
            onChange={(event) => data.onUpdateFields?.({ point: event.target.value })}
          >
            {!view.model.points.some((item) => item.id === point) && (
              <option value={point}>{point} (not offered here)</option>
            )}
            {view.model.points.map((item) => (
              <option key={item.id} value={item.id} title={item.description}>
                {item.label}
              </option>
            ))}
          </select>
        </label>
      )}
      <small className={cx(styles, "axis-note")}>
        layer → · {chosen.length === 1 ? "drag or Shift-click for more" : `${chosen.length} places`}
      </small>
    </div>
  );
}

function EditFace({ data, inspection }: FaceProps) {
  const view = inspection?.view as
    | { values: number[]; visits: [number, number][]; direction: string | null }
    | undefined;
  const track = useRef<HTMLDivElement>(null);
  const minimum = Number(data.config.minimum ?? 0);
  const maximum = Number(data.config.maximum ?? 1);
  if (!view?.values) return null;
  const locked = wired(data, "values");
  const write = (values: number[]) =>
    data.onUpdateFields?.({ values: values.map((value) => String(value)).join(", ") });
  const meaning = (value: number): string => {
    if (data.config.operation === "add_direction") {
      if (value === 0) return "none";
      return value > 0 ? (view.direction ?? "direction") : "opposite";
    }
    const [zero, one] =
      data.config.operation === "attenuate" ? ["untouched", "removed"] : ["target", "source"];
    return value === 0 ? zero : value === 1 ? one : "";
  };
  return (
    <div className={cx(styles, "strengths")}>
      {/* The pointer adds values here. The ticks below are ordinary buttons for the keyboard. */}
      <div
        ref={track}
        className={cx(styles, "track", locked && "is-locked")}
        title={locked ? "Strengths come from a wire." : "Click to add or remove a strength"}
        onPointerDown={(event) => {
          const bounds = track.current?.getBoundingClientRect();
          if (locked || event.button !== 0 || !bounds || event.target !== track.current) return;
          write(
            toggleStrength(
              view.values,
              snap((event.clientX - bounds.left) / bounds.width, minimum, maximum),
            ),
          );
        }}
      >
        {view.values.slice(0, 60).map((value) => (
          <button
            type="button"
            key={value}
            className={cx(styles, "tick")}
            style={{ left: `${fraction(value, minimum, maximum) * 100}%` }}
            aria-label={`Strength ${compact(value)}. Press to remove.`}
            disabled={locked}
            title={compact(value)}
            onClick={() => write(toggleStrength(view.values, value))}
          />
        ))}
      </div>
      <div className={cx(styles, "ends")}>
        <span>
          {compact(minimum)} {meaning(minimum)}
        </span>
        <span>
          {compact(maximum)} {meaning(maximum)}
        </span>
      </div>
    </div>
  );
}

function WordsFace({ data, inspection }: FaceProps) {
  const view = inspection?.view as WordsView | undefined;
  const [draft, setDraft] = useState("");
  const locked = wired(data, "words");
  const words = String(data.config.words ?? "")
    .split("\n")
    .filter((word) => word.length > 0);
  const write = (next: string[]) => data.onUpdateFields?.({ words: next.join("\n") });
  const add = () => {
    const extra = draft
      .split(",")
      .map((word) => word.trim())
      .filter((word) => word && !words.includes(word));
    if (extra.length > 0) write([...words, ...extra]);
    setDraft("");
  };
  const shown = locked ? (view?.words ?? []).map((word) => word.text) : words;
  return (
    <div className={cx(styles, "words")}>
      <ul aria-label={`Words in ${data.title}`}>
        {shown.map((word) => {
          const pieces =
            view?.words?.find((item) => item.text.trim() === word.trim())?.pieces ?? [];
          return (
            <li key={word} className={cx(styles, pieces.length > 1 && "is-split")}>
              <span
                title={
                  pieces.length > 1
                    ? `${pieces.length} tokens: ${pieces.map(visibleText).join(" ")}`
                    : undefined
                }
              >
                {word}
                {pieces.length > 1 && <sup>{pieces.length}</sup>}
              </span>
              {!locked && (
                <button
                  type="button"
                  aria-label={`Remove ${word}`}
                  onClick={() => write(words.filter((item) => item !== word))}
                >
                  ×
                </button>
              )}
            </li>
          );
        })}
      </ul>
      {!locked && (
        <input
          value={draft}
          placeholder="add a word"
          aria-label={`Add a word to ${data.title}`}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={add}
          onKeyDown={(event) => {
            if (event.key === "Enter" || event.key === ",") {
              event.preventDefault();
              add();
            } else if (event.key === "Backspace" && !draft && words.length > 0) {
              write(words.slice(0, -1));
            }
          }}
        />
      )}
    </div>
  );
}

const GOAL_TEXT: Record<string, (amount: number) => string> = {
  match_source: () => "should match the source",
  reach: (amount) => `should reach ${compact(amount)}`,
  shift: (amount) => `should shift by ${amount > 0 ? "+" : ""}${compact(amount)}`,
  hold: () => "should stay where it is",
};

function ComparisonFace({ data, inspection }: FaceProps) {
  const view = inspection?.view as { a: WordsView | null; b: WordsView | null } | undefined;
  if (!view?.a && !view?.b) return null;
  return (
    <p className={cx(styles, "sentence")}>
      <b>{view.a?.title ?? "A"}</b> − <b>{view.b?.title ?? "B"}</b>
      <span>{GOAL_TEXT[String(data.config.goal)]?.(Number(data.config.amount ?? 0))}</span>
    </p>
  );
}

function ObjectiveFace({ inspection }: FaceProps) {
  const view = inspection?.view as ObjectiveView | undefined;
  if (!view?.relations) return null;
  return (
    <ul className={cx(styles, "terms")}>
      {view.relations.map((relation) => (
        <li key={`${relation.a}-${relation.b}-${relation.goal}-${relation.amount}`}>
          <em>+{compact(relation.weight * relation.term_weight)}</em>
          <span>
            {relation.a} − {relation.b} {GOAL_TEXT[relation.goal]?.(relation.amount)}
          </span>
        </li>
      ))}
      {view.penalties.map((penalty) => (
        <li key={penalty.quantity} className={cx(styles, "is-price")}>
          <em>−{compact(penalty.weight)}</em>
          <span>
            per unit of {(QUANTITY_LABELS[penalty.quantity] ?? penalty.quantity).toLowerCase()}
          </span>
        </li>
      ))}
    </ul>
  );
}

function ExperimentFace({ data, report }: FaceProps & { report?: ExperimentReport }) {
  const question = String(data.config.question ?? "").trim();
  const ready = Boolean(report?.ok && report.workers.some((worker) => worker.eligible));
  const act = data.onExperimentAction;
  const held = report?.cases.held_out ?? 0;
  return (
    <div className={cx(styles, "experiment")}>
      {question && <p className={cx(styles, "question")}>{question}</p>}
      {report && (
        <div className={cx(styles, "facts")}>
          {report.simulated && <SimulatedBadge />}
          <strong>
            {report.trial_count.toLocaleString("en-US")} trial{report.trial_count === 1 ? "" : "s"}
          </strong>
          {held > 0 && <span>{held} held-out cases sealed</span>}
        </div>
      )}
      <div className={cx(styles, "actions")}>
        <button
          type="button"
          className={cx(styles, "is-primary")}
          disabled={!ready || (report?.parameters.length ?? 0) === 0}
          onClick={() => act?.("play")}
          title="Change the edit by hand and watch the scores move"
        >
          <Zap size={12} /> Play
        </button>
        <button
          type="button"
          disabled={!ready}
          onClick={() => act?.("run")}
          title="Run every trial in the plan"
        >
          <Play size={11} /> Run all
        </button>
        <button
          type="button"
          disabled={!report?.experiment_digest}
          onClick={() => act?.("payload")}
          title="See and download exactly what a worker receives"
        >
          <FileBox size={12} /> Payload
        </button>
      </div>
    </div>
  );
}

const FACES = {
  checkpoint: CheckpointFace,
  cases: CasesFace,
  site: SiteFace,
  edit: EditFace,
  words: WordsFace,
  comparison: ComparisonFace,
  objective: ObjectiveFace,
  experiment: ExperimentFace,
} as const;

function NodeFeedback({ inspection }: { inspection?: NodeInspection }) {
  const id = useId();
  if (!inspection) return null;
  const messages: Pick<CompileIssue, "severity" | "message">[] = [
    ...(inspection.status === "error"
      ? [{ severity: "error" as const, message: inspection.message ?? "" }]
      : []),
    ...(inspection.issues ?? []),
  ];
  const waiting = inspection.status !== "ready" && inspection.status !== "error";
  if (messages.length === 0 && !waiting) return null;
  const order = { error: 0, warning: 1, info: 2 };
  const shown = messages
    .filter(
      (item, index) => messages.findIndex((other) => other.message === item.message) === index,
    )
    .sort((left, right) => order[left.severity] - order[right.severity]);
  return (
    <div className={cx(styles, "feedback")} role="status">
      {waiting && shown.length === 0 && (
        <p className={cx(styles, "is-waiting")}>
          <CircleDashed size={11} aria-hidden="true" /> {inspection.message}
        </p>
      )}
      {shown.slice(0, 3).map((item) => (
        <p key={`${id}-${item.message}`} className={cx(styles, `is-${item.severity}`)}>
          {item.severity === "info" ? (
            <Info size={11} aria-hidden="true" />
          ) : (
            <AlertTriangle size={11} aria-label={item.severity} />
          )}{" "}
          {item.message}
        </p>
      ))}
      {shown.length > 3 && <p>and {shown.length - 3} more in the inspector</p>}
    </div>
  );
}

/** The live part of an experiment node: what it means right now, drawn so it can be changed. */
export function NodeFace({ data }: { data: WorkflowNodeData }) {
  const Face = data.definition.face ? FACES[data.definition.face] : undefined;
  return (
    <section className={cx(styles, "face", "nodrag", "nopan")} aria-label={`${data.title} details`}>
      {Face && <Face data={data} inspection={data.inspection} report={data.report} />}
      <NodeFeedback inspection={data.inspection} />
    </section>
  );
}
