/** Labels shared by the cards and the bench. */
export const QUANTITY_LABELS: Record<string, string> = {
  edit_cost: "Squared size of the edit",
  edit_norm: "Size of the edit",
  total_drift: "Change in the whole prediction",
  unrelated_drift: "Change in unrelated words",
  outside_probability: "Probability outside every word group",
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
  stopped: "Stopped",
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
