import { ChevronRight, Gauge, GitBranch, PanelRightClose, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { ComparePreviewValue } from "./ComparePreviewValue";
import { ErrorBoundary, PreviewErrorFallback } from "./ErrorBoundary";
import { InspectorFeedback } from "./experiments/InspectorFeedback";
import { fieldApplies } from "./experiments/inspectionFields";
import styles from "./Inspector.module.css";
import { moduleClassNames as cx } from "./moduleClassNames";
import { PreviewValue } from "./PreviewValue";
import { loadRecentValues, type RecentValueKind, rememberRecentValue } from "./recentValues";
import type {
  ControlPortMode,
  FieldDefinition,
  GlitchlingDescriptor,
  NodeRunResult,
  RunResponse,
  WorkflowEdge,
  WorkflowNode,
} from "./types";

interface InspectorProps {
  selectedNode?: WorkflowNode;
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  glitchlings: GlitchlingDescriptor[];
  run?: RunResponse;
  error?: string;
  onUpdateTitle: (value: string) => void;
  onUpdateField: (field: string, value: unknown) => void;
  onUpdateControlPort: (field: string, mode?: ControlPortMode) => void;
  onOpenNodeEditor?: () => void;
  onDelete: () => void;
  onClose: () => void;
}

interface InspectorTextInputProps {
  ariaLabel: string;
  onChange: (value: string) => void;
  placeholder?: string;
  recentKind?: RecentValueKind;
  value: string;
}

function InspectorTextInput({
  ariaLabel,
  onChange,
  placeholder,
  recentKind,
  value,
}: InspectorTextInputProps) {
  const [draft, setDraft] = useState(value);
  const [recentValues, setRecentValues] = useState<string[]>(() =>
    recentKind ? loadRecentValues(recentKind) : [],
  );

  useEffect(() => {
    setDraft(value);
  }, [value]);

  const remember = () => {
    if (recentKind) setRecentValues(rememberRecentValue(recentKind, draft));
  };

  return (
    <div className={cx(styles, "recent-text-control")}>
      <input
        aria-label={ariaLabel}
        value={draft}
        placeholder={placeholder}
        onChange={(event) => {
          const nextValue = event.target.value;
          setDraft(nextValue);
          onChange(nextValue);
        }}
        onBlur={remember}
        onKeyDown={(event) => {
          if (event.key === "Enter") remember();
        }}
      />
      {recentKind && recentValues.length > 0 && (
        <select
          value=""
          aria-label={`Recent ${recentKind === "endpoint" ? "endpoint URLs" : "model IDs"}`}
          onChange={(event) => {
            const nextValue = event.target.value;
            if (!nextValue) return;
            setDraft(nextValue);
            onChange(nextValue);
            setRecentValues(rememberRecentValue(recentKind, nextValue));
          }}
        >
          <option value="">Recent…</option>
          {recentValues.map((recentValue) => (
            <option value={recentValue} key={recentValue}>
              {recentValue}
            </option>
          ))}
        </select>
      )}
    </div>
  );
}

function recentKindForField(kind: string, fieldName: string): RecentValueKind | undefined {
  if (kind === "endpoint" && fieldName === "base_url") return "endpoint";
  if (kind === "model" && fieldName === "model_id") return "model";
  return undefined;
}

function ControlPortSelector({
  field,
  mode,
  onChange,
}: {
  field: FieldDefinition;
  mode?: ControlPortMode;
  onChange: (mode?: ControlPortMode) => void;
}) {
  return (
    // biome-ignore lint/a11y/useSemanticElements: compact segmented control is not a form fieldset
    <div
      className={cx(styles, "control-port-selector")}
      role="group"
      aria-label={`${field.label} port mode`}
    >
      <button
        type="button"
        className={cx(styles, !mode && "is-active")}
        aria-label={`Keep ${field.label} local`}
        aria-pressed={!mode}
        onClick={() => onChange(undefined)}
      >
        Local
      </button>
      <button
        type="button"
        className={cx(styles, mode === "input" && "is-active")}
        aria-label={`Expose ${field.label} as input port`}
        aria-pressed={mode === "input"}
        onClick={() => onChange("input")}
      >
        In
      </button>
      <button
        type="button"
        className={cx(styles, mode === "output" && "is-active")}
        aria-label={`Expose ${field.label} as output port`}
        aria-pressed={mode === "output"}
        onClick={() => onChange("output")}
      >
        Out
      </button>
      <button
        type="button"
        className={cx(styles, mode === "passthrough" && "is-active")}
        aria-label={`Expose ${field.label} as input and output ports`}
        aria-pressed={mode === "passthrough"}
        onClick={() => onChange("passthrough")}
      >
        I/O
      </button>
    </div>
  );
}

function displayValue(field: FieldDefinition, value: unknown): string | number {
  if (field.control === "json") {
    return typeof value === "string" ? value : JSON.stringify(value, null, 2);
  }
  if (value === null || value === undefined) {
    return "";
  }
  return typeof value === "number" ? value : String(value);
}

function ResultView({
  result,
  terminal,
  itemLabels,
  kind,
}: {
  result?: NodeRunResult;
  terminal?: Record<string, unknown>;
  itemLabels?: string[];
  kind?: string;
}) {
  const value = result?.outputs ?? terminal;
  if (!value) {
    return <p className={cx(styles, "empty-copy")}>Run the graph to inspect this node’s output.</p>;
  }
  return (
    <div className={cx(styles, "result-block")}>
      {result && (
        <div className={cx(styles, "result-runtime")}>
          <span>Completed in {result.duration_ms.toFixed(1)} ms</span>
        </div>
      )}
      <ErrorBoundary fallback={(error) => <PreviewErrorFallback error={error} />}>
        {kind === "compare_preview" ? (
          <ComparePreviewValue value={value} labels={itemLabels} />
        ) : (
          <PreviewValue value={value} itemLabels={itemLabels} />
        )}
      </ErrorBoundary>
    </div>
  );
}

function collectionSourceLabels(
  selectedNode: WorkflowNode | undefined,
  nodes: WorkflowNode[],
  edges: WorkflowEdge[],
): string[] | undefined {
  if (!selectedNode) return undefined;
  const byId = new Map(nodes.map((node) => [node.id, node]));
  if (selectedNode.data.kind === "compare_preview") {
    const labels = edges
      .filter(
        (edge) =>
          edge.target === selectedNode.id &&
          (edge.targetHandle === "series" || edge.targetHandle === undefined),
      )
      .map((edge) => byId.get(edge.source)?.data.title)
      .filter((label): label is string => Boolean(label));
    return labels.length > 0 ? labels : undefined;
  }
  let collectionNode = selectedNode.data.kind === "collect" ? selectedNode : undefined;

  if (selectedNode.data.kind === "preview") {
    const sourceEdge = edges.find(
      (edge) =>
        edge.target === selectedNode.id &&
        (edge.targetHandle === "value" || edge.targetHandle === undefined),
    );
    const sourceNode = sourceEdge ? byId.get(sourceEdge.source) : undefined;
    if (sourceNode?.data.kind === "collect") collectionNode = sourceNode;
  }

  if (!collectionNode) return undefined;
  const labels = edges
    .filter(
      (edge) =>
        edge.target === collectionNode.id &&
        (edge.targetHandle === "item" || edge.targetHandle === undefined),
    )
    .map((edge) => byId.get(edge.source)?.data.title)
    .filter((label): label is string => Boolean(label));
  return labels.length > 0 ? labels : undefined;
}

export function Inspector({
  selectedNode,
  nodes,
  edges,
  glitchlings,
  run,
  error,
  onUpdateTitle,
  onUpdateField,
  onUpdateControlPort,
  onOpenNodeEditor,
  onDelete,
  onClose,
}: InspectorProps) {
  const [activeTab, setActiveTab] = useState<"configure" | "output">("configure");
  const selectedResult = useMemo(
    () => run?.nodes.find((result) => result.node_id === selectedNode?.id),
    [run, selectedNode],
  );
  const selectedTerminal = selectedNode ? run?.terminal_outputs[selectedNode.id] : undefined;
  const selectedGlitchling =
    selectedNode?.data.kind === "glitchling"
      ? glitchlings.find((item) => item.name === String(selectedNode.data.config.name ?? ""))
      : undefined;
  const hasOutput = Boolean(selectedResult?.outputs ?? selectedTerminal);
  const itemLabels = useMemo(
    () => collectionSourceLabels(selectedNode, nodes, edges),
    [edges, nodes, selectedNode],
  );

  // Selecting another node of the same kind must still reset the inspector tab.
  // biome-ignore lint/correctness/useExhaustiveDependencies(selectedNode?.id): trigger-only dependency
  useEffect(() => {
    setActiveTab(selectedNode?.data.kind === "preview" || hasOutput ? "output" : "configure");
  }, [hasOutput, selectedNode?.data.kind, selectedNode?.id]);

  return (
    <aside className={cx(styles, "inspector")} aria-label="Inspector">
      <div className={cx(styles, "inspector-heading")}>
        <div>
          <span>Inspector</span>
          <small>{selectedNode?.data.title ?? "Graph telemetry"}</small>
        </div>
        <button
          type="button"
          className={cx(styles, "panel-close-button")}
          onClick={onClose}
          aria-label="Close inspector"
          title="Close inspector"
        >
          <PanelRightClose size={15} />
        </button>
      </div>
      {run?.client?.stale && (
        <p className={cx(styles, "stale-run-notice")}>
          Prior output — the graph changed after this run was submitted.
        </p>
      )}
      {selectedNode ? (
        <>
          <div className={cx(styles, "inspector-tabs")} role="tablist" aria-label="Inspector view">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "configure"}
              className={cx(styles, activeTab === "configure" && "is-active")}
              onClick={() => setActiveTab("configure")}
            >
              Configure
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "output"}
              className={cx(styles, activeTab === "output" && "is-active")}
              onClick={() => setActiveTab("output")}
            >
              Output
              {hasOutput && <i role="img" aria-label="Output available" />}
            </button>
          </div>
          {activeTab === "configure" ? (
            <div role="tabpanel">
              <section className={cx(styles, "inspector-section")}>
                <div className={cx(styles, "inspector-node-meta")}>
                  <span>{selectedNode.data.definition.category}</span>
                  <span
                    className={cx(
                      styles,
                      "inspector-status",
                      `status-${selectedNode.data.runStatus}`,
                    )}
                  >
                    <i />
                    {selectedNode.data.runStatus === "completed"
                      ? "complete"
                      : selectedNode.data.runStatus}
                  </span>
                </div>
                <div className={cx(styles, "field")}>
                  <span>Node title</span>
                  <InspectorTextInput
                    ariaLabel="Node title"
                    value={selectedNode.data.title}
                    onChange={onUpdateTitle}
                  />
                </div>
                <p className={cx(styles, "node-description")}>
                  {selectedNode.data.definition.description}
                </p>
              </section>
              {selectedNode.data.inspection && (
                <InspectorFeedback inspection={selectedNode.data.inspection} />
              )}
              <section className={cx(styles, "inspector-section fields-section")}>
                <h2>Configuration</h2>
                {selectedNode.data.definition.fields.length > 0 && (
                  <p className={cx(styles, "control-port-help")}>
                    Keep a control local, promote it to a typed input or output, or use I/O as a
                    pass-through. Inputs fall back to the local value when unconnected and can
                    become saved workflow boundaries.
                  </p>
                )}
                {selectedNode.data.definition.fields.length === 0 && (
                  <p className={cx(styles, "empty-copy")}>This node has no local controls.</p>
                )}
                {selectedNode.data.definition.fields.map((field) => {
                  if (!fieldApplies(field, selectedNode.data.config)) return null;
                  const value = selectedNode.data.config[field.name] ?? field.default;
                  const portMode = selectedNode.data.controlPorts[field.name];
                  const acceptsInput = portMode === "input" || portMode === "passthrough";
                  const inputHelp =
                    portMode === "passthrough"
                      ? "Unconnected uses this default; a connected value also passes to the output socket."
                      : "Used as the default while the input socket is unconnected.";
                  if (field.control === "checkbox") {
                    return (
                      <div className={cx(styles, "config-control")} key={field.name}>
                        <div className={cx(styles, "config-control-heading")}>
                          <span>{field.label}</span>
                          <ControlPortSelector
                            field={field}
                            mode={portMode}
                            onChange={(mode) => onUpdateControlPort(field.name, mode)}
                          />
                        </div>
                        <label className={cx(styles, "check-field")}>
                          <input
                            type="checkbox"
                            checked={Boolean(value)}
                            onChange={(event) => onUpdateField(field.name, event.target.checked)}
                          />
                          <span>Enabled</span>
                        </label>
                        {field.help && <small>{field.help}</small>}
                        {acceptsInput && <small>{inputHelp}</small>}
                      </div>
                    );
                  }
                  if (field.control === "select") {
                    return (
                      <div className={cx(styles, "config-control")} key={field.name}>
                        <div className={cx(styles, "config-control-heading")}>
                          <span>{field.label}</span>
                          <ControlPortSelector
                            field={field}
                            mode={portMode}
                            onChange={(mode) => onUpdateControlPort(field.name, mode)}
                          />
                        </div>
                        <select
                          aria-label={field.label}
                          value={String(value ?? "")}
                          onChange={(event) => onUpdateField(field.name, event.target.value)}
                        >
                          {/* A setting nobody offers now must not pass for the first one in the list. */}
                          {value !== undefined &&
                            !field.options.some((option) => option.value === String(value)) && (
                              <option value={String(value)}>
                                {String(value) || "not set"} (not offered here)
                              </option>
                            )}
                          {field.options.map((option) => (
                            <option value={option.value} key={option.value}>
                              {option.label}
                            </option>
                          ))}
                        </select>
                        {field.help && <small>{field.help}</small>}
                        {acceptsInput && <small>{inputHelp}</small>}
                      </div>
                    );
                  }
                  const multiline = field.control === "textarea" || field.control === "json";
                  return (
                    <div className={cx(styles, "config-control")} key={field.name}>
                      <div className={cx(styles, "config-control-heading")}>
                        <span>{field.label}</span>
                        <ControlPortSelector
                          field={field}
                          mode={portMode}
                          onChange={(mode) => onUpdateControlPort(field.name, mode)}
                        />
                      </div>
                      {multiline ? (
                        <textarea
                          aria-label={field.label}
                          rows={field.control === "json" ? 5 : 3}
                          value={displayValue(field, value)}
                          placeholder={field.placeholder}
                          spellCheck={field.control !== "json"}
                          onChange={(event) => onUpdateField(field.name, event.target.value)}
                        />
                      ) : field.control === "text" ? (
                        <InspectorTextInput
                          ariaLabel={field.label}
                          value={String(value ?? "")}
                          placeholder={field.placeholder}
                          onChange={(nextValue) => onUpdateField(field.name, nextValue)}
                          recentKind={recentKindForField(selectedNode.data.kind, field.name)}
                        />
                      ) : (
                        <input
                          aria-label={field.label}
                          type={
                            field.control === "number" || field.control === "number_optional"
                              ? "number"
                              : "text"
                          }
                          value={displayValue(field, value)}
                          placeholder={field.placeholder}
                          onChange={(event) =>
                            onUpdateField(
                              field.name,
                              field.control === "number"
                                ? Number(event.target.value)
                                : field.control === "number_optional"
                                  ? event.target.value === ""
                                    ? null
                                    : Number(event.target.value)
                                  : event.target.value,
                            )
                          }
                        />
                      )}
                      {field.help && <small>{field.help}</small>}
                      {acceptsInput && <small>{inputHelp}</small>}
                    </div>
                  );
                })}
                {selectedGlitchling && selectedGlitchling.parameters.length > 0 && (
                  <details className={cx(styles, "schema-details")}>
                    <summary>
                      Constructor schema <ChevronRight size={14} />
                    </summary>
                    <ul>
                      {selectedGlitchling.parameters.map((parameter) => (
                        <li key={parameter.name}>
                          <code>{parameter.name}</code>
                          <span>{parameter.annotation ?? "value"}</span>
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
              </section>
              {selectedNode.data.definition.editor === "loom" && (
                <button
                  type="button"
                  className={cx(styles, "open-node-editor-button")}
                  onClick={onOpenNodeEditor}
                >
                  <GitBranch size={15} /> Open loom
                </button>
              )}
              <button type="button" className={cx(styles, "delete-button")} onClick={onDelete}>
                <Trash2 size={15} /> Delete node
              </button>
            </div>
          ) : (
            <section className={cx(styles, "inspector-section result-section")} role="tabpanel">
              <ResultView
                result={selectedResult}
                terminal={selectedTerminal}
                itemLabels={itemLabels}
                kind={selectedNode.data.kind}
              />
            </section>
          )}
        </>
      ) : (
        <section className={cx(styles, "inspector-section")}>
          <div className={cx(styles, "empty-inspector-mark")} aria-hidden="true">
            <Gauge size={18} />
          </div>
          <h2>Graph telemetry</h2>
          <p className={cx(styles, "empty-copy")}>
            Select an instrument to tune its controls and inspect its latest output.
          </p>
          {run && (
            <div className={cx(styles, "run-summary")}>
              <span>{run.client?.stale ? "Prior run · stale" : "Last run"}</span>
              <code>{run.manifest.run_id.slice(0, 8)}</code>
              <strong>
                {run.nodes.length} nodes completed ·{" "}
                {run.manifest.scope.mode === "targets"
                  ? `${run.manifest.scope.target_node_ids.length} target${
                      run.manifest.scope.target_node_ids.length === 1 ? "" : "s"
                    }`
                  : "full graph"}
              </strong>
            </div>
          )}
          {error && <p className={cx(styles, "error-copy")}>{error}</p>}
        </section>
      )}
    </aside>
  );
}
