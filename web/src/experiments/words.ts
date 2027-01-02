/** Labels shared by the cards and the bench. */
export const QUANTITY_LABELS: Record<string, string> = {
  edit_cost: "Squared size of the edit",
  edit_norm: "Size of the edit",
  total_drift: "Change in the whole prediction",
  unrelated_drift: "Change in unrelated words",
  outside_probability: "Probability outside every word group",
};

export const QUANTITY_UNITS: Record<string, string> = {
  edit_norm: "activation units",
  total_drift: "nats",
  unrelated_drift: "nats",
};

export const QUANTITY_MEANINGS: Record<string, string> = {
  edit_cost: "The sum of squared distances every edited state was moved.",
  edit_norm: "How far the edited states were moved in all.",
  total_drift: "KL divergence from the untouched next-token distribution. Zero means no change.",
  unrelated_drift:
    "KL divergence over tokens outside every word group. Lower means fewer side effects.",
  outside_probability: "Chance that the next token is in none of the word groups.",
};

export const CONDITION_LABELS: Record<string, string> = {
  untouched: "Untouched",
  self_patch: "Self-patch",
  edit: "Edit",
  random_direction: "Random push",
};

export const STATUS_LABELS: Record<string, string> = {
  queued: "Waiting to start",
  running: "Running",
  completed: "Finished",
  interrupted: "Interrupted",
  stopping: "Stopping after the trial in progress",
  stopped: "Stopped",
  over_evidence_limit: "Stopped at the evidence limit",
  failed: "Failed",
};

/** Space characters matter to a tokenizer, so make a leading one visible. */
export function visibleText(text: string): string {
  return text.replace(/^ /, "·").replace(/\n/g, "↵").replace(/\t/g, "⇥");
}

export function shortTime(stamp: string): string {
  const date = new Date(stamp);
  return Number.isNaN(date.getTime())
    ? stamp
    : date.toLocaleString(undefined, {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      });
}
