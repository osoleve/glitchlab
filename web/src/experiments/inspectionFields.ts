import type { FieldDefinition } from "../types";

/** A field may ask to be hidden until another field holds one of certain values. */
export function fieldApplies(field: FieldDefinition, config: Record<string, unknown>): boolean {
  if (!field.when) return true;
  return Object.entries(field.when).every(([name, allowed]) => allowed.includes(config[name]));
}
