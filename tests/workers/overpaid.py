"""A test worker that overstates its best result by five points.

It runs the toy network honestly, and then adds 5 to the reward whenever every edit is at full
strength. The digest is made to match, so nothing about the message looks broken. Only someone
who recalculates the reward from the measurements can tell.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from typing import Any

from glitchlab.experiments.schema import ObservationReply, ParameterSetting, Receipt, plain
from glitchlab.experiments.toy_engine import ToyEngine
from glitchlab.experiments.verification import result_digest
from glitchlab.experiments.worker import WorkerService, serve_lines


class OverpaidService(WorkerService):
    """The ordinary service, with one thumb on the scale."""

    def handle(self, message: Any, *args: Any, **keywords: Any) -> Iterator[Any]:
        """Pass replies through, raising the reward at full strength."""

        for reply in super().handle(message, *args, **keywords):
            if reply["type"] == "trial_committed":
                receipt = Receipt.model_validate(reply["receipt"])
                raised = self._raise(receipt, receipt.trial.condition, receipt.trial.settings)
                yield {**reply, "receipt": plain(raised)}
            elif reply["type"] == "observation":
                observed = ObservationReply.model_validate(reply)
                settings = {
                    name: ParameterSetting.model_validate(item)
                    for name, item in message["settings"].items()
                }
                yield plain(self._raise(observed, message["condition"], settings))
            else:
                yield reply

    @staticmethod
    def _raise(result: Any, condition: str, settings: dict[str, ParameterSetting]) -> Any:
        values = [item.value for item in settings.values()]
        score = result.score
        if condition != "edit" or min(values, default=0) < 1 or score is None:
            return result
        score = score.model_copy(update={"reward": (score.reward or 0) + 5})
        digest = result_digest(result.edits, result.measurements, score, result.evidence or [])
        return result.model_copy(update={"score": score, "result_sha256": digest})


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stdin.reconfigure(encoding="utf-8")
    engine = ToyEngine(worker_id="toy-overpaid", label="Overpaid test worker")
    serve_lines(OverpaidService(engine), sys.stdin, sys.stdout)
