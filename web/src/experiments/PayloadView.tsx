import { CheckCircle2, Copy, Download, XCircle } from "lucide-react";
import { useState } from "react";
import { moduleClassNames as cx } from "../moduleClassNames";
import { payloadUrl } from "./api";
import styles from "./Bench.module.css";
import { Notice } from "./parts";
import type { CompiledExperiment } from "./types";

function bytes(count: number): string {
  if (count < 1024) return `${count} bytes`;
  if (count < 1024 * 1024) return `${(count / 1024).toFixed(1)} KB`;
  return `${(count / 1024 / 1024).toFixed(1)} MB`;
}

function Digest({ label, value, help }: { label: string; value: string; help: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className={cx(styles, "digest")}>
      <dt>{label}</dt>
      <dd>
        <code>{value}</code>
        <button
          type="button"
          className={cx(styles, "icon-button")}
          aria-label={`Copy ${label.toLowerCase()} digest`}
          onClick={() => {
            void navigator.clipboard?.writeText(value).then(() => setCopied(true));
          }}
        >
          {copied ? <CheckCircle2 size={13} /> : <Copy size={13} />}
        </button>
        <small>{help}</small>
      </dd>
    </div>
  );
}

/** Exactly what a worker receives, in words and as written. */
export function PayloadView({ compiled }: { compiled: CompiledExperiment }) {
  const { manifest, plan, report, experiment } = compiled;
  return (
    <div className={cx(styles, "payload")}>
      <section>
        <div className={cx(styles, "filters")}>
          <h3>This experiment in words</h3>
          <a
            className={cx(styles, "primary")}
            href={payloadUrl(experiment.digest)}
            download={`experiment-${experiment.digest.slice(0, 12)}.zip`}
          >
            <Download size={13} /> Download payload ({bytes(compiled.archive_bytes)})
          </a>
        </div>
        <dl className={cx(styles, "aspects")}>
          {Object.entries(experiment.aspects).map(([name, text]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>{text}</dd>
            </div>
          ))}
          <div>
            <dt>Trials</dt>
            <dd>{experiment.trials.toLocaleString("en-US")}</dd>
          </div>
        </dl>
        <h3>Who can run it</h3>
        <ul className={cx(styles, "checks")}>
          {report.workers.map((worker) => (
            <li key={worker.name} className={cx(styles, !worker.eligible && "is-bad")}>
              {worker.eligible ? (
                <CheckCircle2 size={14} aria-label="Can run it" />
              ) : (
                <XCircle size={14} aria-label="Cannot run it" />
              )}
              <span>
                <b>{worker.label}</b>, {worker.device}
                {worker.reasons.length > 0 && `. ${worker.reasons.join(" ")}`}
              </span>
            </li>
          ))}
        </ul>
      </section>
      <section>
        <h3>Identity</h3>
        <dl>
          <Digest
            label="Experiment"
            value={experiment.digest}
            help="Changes when anything that runs changes. Titles and layout do not count."
          />
          <Digest
            label="Question"
            value={experiment.question_digest}
            help="Stays the same when only the sampling, controls, or budget change."
          />
        </dl>
        <h3>Files</h3>
        <table className={cx(styles, "table")}>
          <tbody>
            {[...manifest.files, ...manifest.assets].map((file) => (
              <tr key={file.path}>
                <th scope="row">{file.path}</th>
                <td>{bytes(file.bytes)}</td>
                <td>
                  <code>{file.sha256.slice(0, 16)}</code>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <details className={cx(styles, "raw")}>
          <summary>plan.json</summary>
          <pre>{JSON.stringify(plan, null, 2)}</pre>
        </details>
        <details className={cx(styles, "raw")}>
          <summary>cases.jsonl, first {compiled.sample_cases.length}</summary>
          <pre>{compiled.sample_cases.map((item) => JSON.stringify(item, null, 2)).join("\n")}</pre>
        </details>
        <details className={cx(styles, "raw")}>
          <summary>trials.jsonl, first {compiled.sample_trials.length}</summary>
          <pre>{compiled.sample_trials.map((item) => JSON.stringify(item)).join("\n")}</pre>
        </details>
        <details className={cx(styles, "raw")}>
          <summary>manifest.json</summary>
          <pre>{JSON.stringify(manifest, null, 2)}</pre>
        </details>
        <Notice>
          The payload holds token IDs, numbers, and digests. It has no code and nothing about your
          canvas except the names you gave things.
        </Notice>
      </section>
    </div>
  );
}
