import { useEffect, useMemo, useRef, useState } from "react";
import { semanticExecutionFingerprint } from "../graphTraversal";
import type { GraphSpec } from "../types";
import { inspectGraph } from "./api";
import type { Inspection } from "./types";

const PAUSE_MS = 160;
const EMPTY: Inspection = { nodes: {}, experiments: {} };

/**
 * Keep a live check of every experiment node in the graph. The last answer stays visible while
 * a newer one is on its way, so the cards never blink while someone types.
 */
export function useInspection(
  graph: GraphSpec,
  experimentKinds: ReadonlySet<string>,
): { inspection: Inspection; error?: string } {
  // Titles are not part of a graph's meaning, but the checks quote them.
  const titles = graph.nodes
    .filter((node) => experimentKinds.has(node.kind))
    .map((node) => node.title);
  const key = titles.length > 0 ? semanticExecutionFingerprint(graph) + JSON.stringify(titles) : "";
  const latest = useRef(graph);
  latest.current = graph;
  const [inspection, setInspection] = useState<Inspection>(EMPTY);
  const [error, setError] = useState<string>();

  useEffect(() => {
    if (!key) {
      setInspection(EMPTY);
      setError(undefined);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      inspectGraph(latest.current, controller.signal)
        .then((next) => {
          setInspection(next);
          setError(undefined);
        })
        .catch((reason: unknown) => {
          if (controller.signal.aborted) return;
          setError(reason instanceof Error ? reason.message : String(reason));
        });
    }, PAUSE_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [key]);

  return useMemo(() => ({ inspection, error }), [inspection, error]);
}
