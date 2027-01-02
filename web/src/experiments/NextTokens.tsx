import { useEffect, useState } from "react";
import * as api from "./api";
import { TopTokens } from "./ScoreReadout";
import type { Measurements } from "./types";

/** The likeliest next tokens of one finished trial, fetched when it is looked at. */
export function NextTokens({ runId, trial }: { runId: string; trial: number }) {
  const [found, setFound] = useState<Measurements>();
  useEffect(() => {
    let current = true;
    setFound(undefined);
    api
      .fetchTrial(runId, trial)
      .then(({ receipt }) => current && setFound(receipt.measurements ?? undefined))
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [runId, trial]);
  return found ? <TopTokens measurements={found} limit={5} /> : null;
}
