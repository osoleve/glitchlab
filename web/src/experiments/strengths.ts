/** Shorten a number for a label without hiding small values. */
export function compact(value: number, digits = 3): string {
  if (!Number.isFinite(value)) return "—";
  const size = Math.abs(value);
  if (size !== 0 && (size < 10 ** -digits || size >= 1e6)) return value.toExponential(1);
  return String(Number(value.toFixed(digits))).replace("-", "−");
}

/** Show a change with its sign, using a real minus. */
export function signed(value: number, digits = 2): string {
  if (!Number.isFinite(value)) return "—";
  const text = Math.abs(value).toFixed(digits);
  if (Number(text) === 0) return (0).toFixed(digits);
  return `${value < 0 ? "−" : "+"}${text}`;
}

/** Where a value sits in a range, from 0 to 1. */
export function fraction(value: number, minimum: number, maximum: number): number {
  return maximum > minimum ? Math.min(1, Math.max(0, (value - minimum) / (maximum - minimum))) : 0;
}

/** Snap a clicked position to twentieths of the range. */
export function snap(share: number, minimum: number, maximum: number): number {
  const steps = Math.round(Math.min(1, Math.max(0, share)) * 20);
  return Number((minimum + ((maximum - minimum) * steps) / 20).toFixed(6));
}

/** Add a strength, or remove it when it is already there. At least one always stays. */
export function toggleStrength(values: number[], value: number): number[] {
  const rest = values.filter((item) => Math.abs(item - value) > 1e-9);
  if (rest.length === values.length) return [...values, value].sort((a, b) => a - b);
  return rest.length > 0 ? rest : values;
}

/** Enough decimals that the largest number on a scale shows three figures. */
export function decimalsFor(limit: number): number {
  if (!Number.isFinite(limit) || limit <= 0) return 2;
  return Math.min(6, Math.max(1, 2 - Math.floor(Math.log10(limit))));
}
