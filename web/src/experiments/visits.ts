import type { ModelView } from "./types";

/** One pass through one layer. */
export interface Visit {
  layer: number;
  pass: number;
}

export const visitKey = (visit: Visit): string => `L${visit.layer}P${visit.pass}`;

/** Every visit a model makes, in the order it makes them for one layer at a time. */
export function modelVisits(model: ModelView): Visit[] {
  return model.sites.flatMap((site) =>
    site.passes.map((pass) => ({ layer: site.layer_index, pass })),
  );
}

/** Write a set of visits compactly, in the notation the field accepts when typed by hand. */
export function formatVisits(visits: Visit[], model: ModelView): string {
  const chosen = new Set(visits.map(visitKey));
  const all = modelVisits(model);
  if (all.length > 0 && all.every((visit) => chosen.has(visitKey(visit)))) return "all";
  return all
    .filter((visit) => chosen.has(visitKey(visit)))
    .map(visitKey)
    .join(", ");
}

/** Pick every real visit inside the rectangle between two cells. */
export function visitsBetween(start: Visit, end: Visit, model: ModelView): Visit[] {
  const [left, right] = [Math.min(start.layer, end.layer), Math.max(start.layer, end.layer)];
  const [top, bottom] = [Math.min(start.pass, end.pass), Math.max(start.pass, end.pass)];
  return modelVisits(model).filter(
    (visit) =>
      visit.layer >= left && visit.layer <= right && visit.pass >= top && visit.pass <= bottom,
  );
}

const OCCURRENCES = ["first", "second", "third", "fourth"];

/**
 * Turn a clicked token into site settings that still mean something in other cases.
 * A word becomes a word match. Anything else falls back to its position.
 */
export function tokenRule(tokens: { text: string }[], index: number): Record<string, unknown> {
  const text = tokens.map((token) => token.text).join("");
  const raw = tokens[index]?.text ?? "";
  const word = raw.trim();
  const before = tokens
    .slice(0, index)
    .map((token) => token.text)
    .join("").length;
  const start = before + raw.indexOf(word);
  // The matcher looks for plain text, so "the" is also found inside "then".
  const starts: number[] = [];
  for (
    let found = text.indexOf(word);
    word && found >= 0;
    found = text.indexOf(word, found + word.length)
  ) {
    starts.push(found);
  }
  const order = starts.indexOf(start);
  if (/^[\p{L}\p{N}]+$/u.test(word) && order >= 0) {
    if (order === starts.length - 1) return { token: "match", match: word, occurrence: "last" };
    if (order < OCCURRENCES.length) {
      return { token: "match", match: word, occurrence: OCCURRENCES[order] };
    }
  }
  if (index === tokens.length - 1) return { token: "last" };
  return { token: "index", index };
}
