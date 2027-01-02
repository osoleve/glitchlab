import { AlertTriangle, Info } from "lucide-react";
import { moduleClassNames as cx } from "../moduleClassNames";
import styles from "./InspectorFeedback.module.css";
import { SimulatedBadge } from "./NodeFace";
import type { ModelView, NodeInspection } from "./types";

/** Everything the check found about the selected node, and what its model can do. */
export function InspectorFeedback({ inspection }: { inspection: NodeInspection }) {
  const model = inspection.view?.model as ModelView | undefined;
  const issues = [
    ...(inspection.status === "ready"
      ? []
      : [
          {
            severity: inspection.status === "error" ? "error" : "info",
            message: inspection.message ?? "",
          },
        ]),
    ...(inspection.issues ?? []),
  ].filter(
    (item, index, all) => all.findIndex((other) => other.message === item.message) === index,
  );
  if (issues.length === 0 && !model) return null;
  return (
    <section className={cx(styles, "feedback")}>
      {issues.length > 0 && (
        <ul aria-label="What needs attention">
          {issues.map((issue) => (
            <li key={issue.message} className={cx(styles, `is-${issue.severity}`)}>
              {issue.severity === "info" ? (
                <Info size={13} aria-hidden="true" />
              ) : (
                <AlertTriangle size={13} aria-label={issue.severity} />
              )}
              <span>{issue.message}</span>
            </li>
          ))}
        </ul>
      )}
      {model && (
        <details open={model.simulated && inspection.view?.cases === undefined}>
          <summary>
            About {model.label} {model.simulated && <SimulatedBadge />}
          </summary>
          <p>{model.description}</p>
          <p>
            {model.layers} layers, {model.width} numbers per state,{" "}
            {model.vocabulary_size.toLocaleString("en-US")} tokens.
          </p>
          {model.notes.map((note) => (
            <p key={note}>{note}</p>
          ))}
          {model.points.map((point) => (
            <p key={point.id}>
              <b>{point.label}</b> {point.description}
            </p>
          ))}
        </details>
      )}
    </section>
  );
}
