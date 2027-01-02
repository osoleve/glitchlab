"""Drive workers: batch runs that survive interruption, and live sessions."""

from __future__ import annotations

import base64
import logging
import math
import threading
import uuid
from collections import OrderedDict
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..config import state_directory
from .bundle import MANIFEST_PATH, ExperimentBundle
from .canonical import sha256_hex
from .evidence import megabytes, planned_bytes
from .inventory import (
    WorkerError,
    WorkerInventory,
    WorkerTransport,
    WorkerUnreachableError,
    get_inventory,
)
from .library import LIVE_STATUSES, EvidenceLimitError, ExperimentLibrary
from .sampling import derived_seed, uniform
from .schema import ObservationReply, ParameterSetting, Receipt, plain
from .verification import ScoreVerdict, array_problems, conflict_problems, judge

LOGGER = logging.getLogger(__name__)
BATCH = 16


class StepRecord(BaseModel):
    """One recorded action, who chose it, and what came back."""

    step: int
    at: str
    actor: str
    action: dict[str, Any]
    observation: ObservationReply | None = None
    verdict: ScoreVerdict | None = None
    error: str | None = None


class SearchRequest(BaseModel):
    """Let a simple search choose the actions instead of a person."""

    method: Literal["random", "climb"] = "climb"
    case: str
    settings: dict[str, ParameterSetting]
    steps: int = Field(default=24, ge=1, le=500)
    seed: int = Field(default=151, ge=0, lt=2**53)


class ReplayCheck(BaseModel):
    """One recorded step compared with the same action done again."""

    step: int
    identical: bool
    largest_difference: float
    error: str | None = None


class EvaluatedCase(BaseModel):
    """One held-out case under a frozen setting."""

    case: str
    observation: ObservationReply
    verdict: ScoreVerdict
    random_verdict: ScoreVerdict | None = None
    random_reward: float | None = Field(
        default=None, description="The random edit's reward, only when it could be verified."
    )


class Evaluation(BaseModel):
    """A frozen setting tried on cases nobody tuned on."""

    session_id: str
    settings: dict[str, ParameterSetting]
    cases: list[EvaluatedCase]
    times_opened: int


def largest_difference(left: ObservationReply, right: ObservationReply) -> float:
    """Return the largest gap between two observations' word-group scores."""

    first, second = left.measurements.after.outcomes, right.measurements.after.outcomes
    return max((abs(first[name] - second[name]) for name in first), default=0.0)


def record_doubts(library: ExperimentLibrary, bundle: ExperimentBundle, receipt: Receipt) -> None:
    """Check one stored result every way its evidence allows, and keep what is wrong with it."""

    if receipt.status != "completed":
        return
    others = [
        item for item in library.conflicts(receipt.run_id) if item.trial_key == receipt.trial_key
    ]
    wrong, _ = array_problems(bundle, receipt, library.read_evidence)
    doubts = [*conflict_problems(bundle, receipt, others), *wrong]
    verdict = judge(bundle, receipt, known_problems=doubts)
    if verdict.status == "verified":
        return
    library.add_dispute(receipt.run_id, receipt.trial_key, "measurements", doubts)
    if verdict.status == "disputed":
        library.add_dispute(receipt.run_id, receipt.trial_key, "score", verdict.reasons)
        library.add_event(
            receipt.run_id,
            "score_disagreement",
            {
                "trial": receipt.trial.index,
                "claimed": verdict.claimed_reward,
                "recomputed": verdict.recomputed_reward,
                "reasons": verdict.reasons,
            },
        )


class Bench:
    """Connect the library of records to the workers that fill it."""

    def __init__(self, library: ExperimentLibrary, inventory: WorkerInventory) -> None:
        self.library = library
        self.inventory = inventory
        self._threads: dict[str, threading.Thread] = {}
        self._stopping: set[str] = set()
        self._lock = threading.Lock()
        self._session_locks: dict[str, threading.Lock] = {}
        # Sessions open on each worker, the most idle first.
        self._seated: dict[str, OrderedDict[str, None]] = {}
        self._updates: dict[str, int] = {}
        self._bundles: dict[str, ExperimentBundle] = {}

    def _bundle(self, digest: str) -> ExperimentBundle:
        """Load a stored experiment, keeping the last few so live steps stay quick."""

        found = self._bundles.get(digest)
        if found is None:
            found = self.library.bundle(digest)
            while len(self._bundles) >= 8:
                self._bundles.pop(next(iter(self._bundles)), None)
            self._bundles[digest] = found
        return found

    # --- preparing -------------------------------------------------------------------

    def _prepare(self, worker: WorkerTransport, bundle: ExperimentBundle) -> None:
        """Send a worker whichever files it lacks, then have it verify the whole bundle."""

        request = {"type": "prepare", "manifest": plain(bundle.manifest)}
        reply = worker.request(request)
        if not reply.ready:
            by_digest = {
                sha256_hex(payload): payload
                for path, payload in bundle.files.items()
                if path != MANIFEST_PATH
            }
            for digest in reply.missing:
                if digest not in by_digest:
                    raise WorkerError(f"{worker.name} asked for a file this bundle lacks.")
                worker.request(
                    {
                        "type": "stage",
                        "sha256": digest,
                        "data_base64": base64.b64encode(by_digest[digest]).decode(),
                    }
                )
            reply = worker.request(request)
        if not reply.ready or reply.experiment_digest != bundle.digest:
            raise WorkerError(f"{worker.name} did not confirm the experiment it was given.")

    # --- runs ------------------------------------------------------------------------

    def start(
        self,
        bundle: ExperimentBundle,
        worker: str,
        *,
        graph: dict[str, Any] | None = None,
        graph_digest: str | None = None,
        node_id: str | None = None,
    ) -> str:
        """Record a run and begin it in the background."""

        plan = bundle.plan
        planned = planned_bytes(plan, bundle.trials)
        if planned > plan.budget.max_evidence_bytes:
            raise ValueError(
                f"This experiment would keep {megabytes(planned)} of arrays, over its own limit of "
                f"{megabytes(plan.budget.max_evidence_bytes)}. Keep less, or raise Most evidence, "
                "then run it again."
            )
        description = self.inventory.describe(worker)
        self.library.add_bundle(bundle)
        run_id = self.library.create_run(
            bundle,
            worker=worker,
            worker_description=description.model_dump(mode="json", exclude={"models"}),
            graph=graph,
            graph_digest=graph_digest,
            node_id=node_id,
        )
        self._launch(run_id)
        return run_id

    def resume(self, run_id: str) -> None:
        """Continue a run that stopped, asking only for trials without a result."""

        run = self.library.run(run_id)
        if run.status in LIVE_STATUSES:
            raise ValueError("This run is already going.")
        if run.committed >= run.trials:
            raise ValueError("Every trial in this run already has a result.")
        self.library.set_status(run_id, "queued")
        self._launch(run_id)

    def _launch(self, run_id: str) -> None:
        thread = threading.Thread(target=self._drive, args=(run_id,), daemon=True, name=run_id)
        with self._lock:
            self._stopping.discard(run_id)
            self._threads[run_id] = thread
        thread.start()

    def stop(self, run_id: str) -> None:
        """Ask a run to stop after the trial in progress. Finished trials are kept.

        The run says ``stopping`` until the worker has really ended, then ``stopped``.
        """

        run = self.library.run(run_id)
        if run.status not in LIVE_STATUSES:
            return
        with self._lock:
            self._stopping.add(run_id)
        self.library.request_stop(run_id)
        self._cancel(run_id)

    def _cancel(self, run_id: str) -> None:
        worker = self.library.run(run_id).worker
        try:
            self.inventory.get(worker).request({"type": "cancel", "run_id": run_id})
        except WorkerError as exc:
            LOGGER.info("Could not pass the stop request to %s: %s", worker, exc)

    def wait(self, run_id: str, timeout: float | None = None) -> None:
        """Block until a run started here is no longer going."""

        thread = self._threads.get(run_id)
        if thread is not None:
            thread.join(timeout)

    def _drive(self, run_id: str) -> None:
        try:
            self._run_trials(run_id)
        except WorkerUnreachableError as exc:
            self.library.set_status(run_id, "interrupted", str(exc))
        except EvidenceLimitError:
            self._cancel(run_id)
            self._report_limit(run_id)
        except WorkerError as exc:
            if exc.code == "evidence_limit":
                self._report_limit(run_id)
                return
            if exc.code == "not_prepared":
                # Every run prepares first, so a worker that forgot was replaced in between.
                self.library.set_status(
                    run_id, "interrupted", "The worker restarted partway. Nothing kept was lost."
                )
                return
            details = f" {exc.details[0]}" if exc.details else ""
            self.library.set_status(run_id, "failed", f"{exc}{details}")
        except Exception as exc:
            LOGGER.exception("Run %s failed", run_id)
            self.library.set_status(run_id, "failed", f"{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                self._threads.pop(run_id, None)
                self._stopping.discard(run_id)

    def _report_limit(self, run_id: str) -> None:
        """Say that the evidence limit ended a run, and what to do about it."""

        run = self.library.run(run_id)
        limit = self.library.bundle(run.experiment_digest).plan.budget.max_evidence_bytes
        self.library.set_status(
            run_id,
            "over_evidence_limit",
            f"{run.committed} of {run.trials} trials kept {megabytes(run.evidence_bytes)}, and the "
            f"next one would pass the limit of {megabytes(limit)}. Everything kept so far is safe. "
            "To finish, raise Most evidence or keep less on the Experiment card, and run again.",
        )

    def _run_trials(self, run_id: str) -> None:
        run = self.library.run(run_id)
        bundle = self.library.bundle(run.experiment_digest)
        worker = self.inventory.get(run.worker)
        if run_id not in self._stopping:
            self.library.set_status(run_id, "running")
        self._prepare(worker, bundle)

        # The worker may have finished trials whose receipts never arrived.
        status = worker.request({"type": "status", "run_id": run_id})
        for receipt in status.receipts:
            self._accept(run_id, bundle, worker, receipt, recovered=True)

        attempt = f"attempt-{uuid.uuid4().hex[:12]}"
        while run_id not in self._stopping:
            done = self.library.committed_keys(run_id)
            missing = [key for key in bundle.trial_by_key if key not in done]
            if not missing:
                break
            arrived = 0
            for reply in worker.stream(
                {
                    "type": "execute",
                    "run_id": run_id,
                    "experiment_digest": bundle.digest,
                    "trial_keys": missing[:BATCH],
                    "attempt_id": attempt,
                }
            ):
                if reply.type == "trial_committed":
                    self._accept(run_id, bundle, worker, reply.receipt)
                    arrived += 1
            # A worker may end a batch early so its arrays can be collected, but not for nothing.
            if not arrived:
                break
        final = self.library.run(run_id)
        if final.committed >= final.trials:
            self.library.set_status(run_id, "completed")
        elif run_id in self._stopping:
            self.library.set_status(run_id, "stopped", "Stopped by you.")
        else:
            self.library.set_status(
                run_id, "interrupted", "The worker ended early without an error."
            )

    def _accept(
        self,
        run_id: str,
        bundle: ExperimentBundle,
        worker: WorkerTransport,
        receipt: Receipt,
        *,
        recovered: bool = False,
    ) -> None:
        """Check a receipt against the experiment, then store it and its arrays."""

        expected = bundle.trial_by_key.get(receipt.trial_key)
        if (
            receipt.run_id != run_id
            or receipt.experiment_digest != bundle.digest
            or expected is None
            or expected != receipt.trial
        ):
            raise WorkerError(f"{worker.name} returned a result for a different trial.")
        outcome = self.library.commit(receipt, evidence_limit=bundle.plan.budget.max_evidence_bytes)
        if outcome == "conflict":
            self.library.add_event(run_id, "conflict", {"trial": receipt.trial.index})
            record_doubts(self.library, bundle, self.library.receipt(run_id, receipt.trial.index))
        if outcome != "new":
            return
        if recovered:
            self.library.add_event(run_id, "recovered", {"trial": receipt.trial.index})
        gone: WorkerUnreachableError | None = None
        for reference in receipt.evidence:
            if self.library.has_evidence(reference.sha256):
                continue
            try:
                if gone:
                    raise gone
                reply = worker.request({"type": "fetch", "sha256": reference.sha256})
            except WorkerError as exc:
                if isinstance(exc, WorkerUnreachableError):
                    gone = exc
                self.library.add_event(
                    run_id,
                    "evidence_missing",
                    {"trial": receipt.trial.index, "name": reference.name, "reason": str(exc)},
                )
                continue
            self.library.add_evidence(
                reference.sha256, base64.b64decode(reply.data_base64, validate=True)
            )
        record_doubts(self.library, bundle, receipt)
        if gone:
            raise gone

    # --- live sessions ---------------------------------------------------------------

    def open_session(
        self,
        bundle: ExperimentBundle,
        worker: str,
        *,
        mode: Literal["play", "evaluate"] = "play",
        parent: str | None = None,
    ) -> str:
        """Keep an experiment resident on a worker so actions come back quickly."""

        description = self.inventory.describe(worker)
        self.library.add_bundle(bundle)
        session_id = self.library.create_session(
            bundle, worker=worker, mode=mode, simulated=description.simulated, parent=parent
        )
        self._attach(session_id)
        return session_id

    def _attach(self, session_id: str) -> None:
        session = self.library.session(session_id)
        worker = self.inventory.get(session.worker)
        self._prepare(worker, self.library.bundle(session.experiment_digest))
        self._seat(worker, session_id, session.experiment_digest, session.mode)

    def _seat(self, worker: WorkerTransport, session_id: str, digest: str, mode: str) -> None:
        """Open a session on a worker, giving up this bench's most idle one if it is full.

        A session given up is not lost. Its record is here, and its next step opens it again.
        """

        request = {
            "type": "open_session",
            "session_id": session_id,
            "experiment_digest": digest,
            "mode": mode,
        }
        while True:
            try:
                worker.request(request)
                break
            except WorkerError as exc:
                with self._lock:
                    seated = self._seated.setdefault(worker.name, OrderedDict())
                    idle = next((name for name in seated if name != session_id), None)
                    if exc.code != "busy" or idle is None:
                        raise
                    del seated[idle]
                worker.request({"type": "close_session", "session_id": idle})
        self._used(worker, session_id)

    def _used(self, worker: WorkerTransport, session_id: str) -> None:
        with self._lock:
            seated = self._seated.setdefault(worker.name, OrderedDict())
            seated[session_id] = None
            seated.move_to_end(session_id)

    def _unseat(self, worker: WorkerTransport, session_id: str) -> None:
        with self._lock:
            self._seated.get(worker.name, {}).pop(session_id, None)
        worker.request({"type": "close_session", "session_id": session_id})

    def _ask(self, session_id: str, worker: WorkerTransport, message: dict[str, Any]) -> Any:
        """Send one step, reopening the session once if the worker has lost it."""

        request = {"type": "step", "session_id": session_id, **message}
        try:
            reply = worker.request(request)
            self._used(worker, session_id)
            return reply
        except WorkerUnreachableError:
            pass
        except WorkerError as exc:
            if exc.code != "no_session":
                raise
        self._attach(session_id)
        return worker.request(request)

    def close_session(self, session_id: str) -> None:
        """Release a worker's resident state. The record stays."""

        session = self.library.session(session_id)
        self._unseat(self.inventory.get(session.worker), session_id)

    def step(
        self,
        session_id: str,
        case: str,
        settings: dict[str, ParameterSetting],
        *,
        actor: str = "person",
        condition: Literal["edit", "random_direction"] = "edit",
        seed: int = 0,
    ) -> StepRecord:
        """Apply one action. People, searches and programs all come through here."""

        session = self.library.session(session_id)
        bundle = self._bundle(session.experiment_digest)
        worker = self.inventory.get(session.worker)
        action = {
            "case": case,
            "settings": {name: plain(setting) for name, setting in settings.items()},
            "condition": condition,
            "seed": seed,
        }
        with self._lock:
            lock = self._session_locks.setdefault(session_id, threading.Lock())
        with lock:
            number = self._updates.get(session_id)
            if number is None:
                number = max((item["step"] for item in self.library.steps(session_id)), default=0)
            number += 1
            self._updates[session_id] = number
            observation, error = None, None
            try:
                observation = self._ask(session_id, worker, {"update": number, **action})
            except WorkerError as exc:
                error = exc.details[0] if exc.details else str(exc)
            at = self.library.add_step(
                session_id,
                number,
                actor=actor,
                action=action,
                observation=plain(observation) if observation else None,
                error=error,
            )
        return StepRecord(
            step=number,
            at=at,
            actor=actor,
            action=action,
            observation=observation,
            verdict=judge(bundle, observation) if observation else None,
            error=error,
        )

    def steps(self, session_id: str) -> list[StepRecord]:
        """Return a recorded trajectory, with every reward checked again."""

        bundle = self._bundle(self.library.session(session_id).experiment_digest)
        found = [StepRecord.model_validate(item) for item in self.library.steps(session_id)]
        for record in found:
            if record.observation:
                record.verdict = judge(bundle, record.observation)
        return found

    def search(self, session_id: str, request: SearchRequest) -> Iterator[StepRecord]:
        """Let a seeded search act. It sees only what a person in the same seat would see."""

        session = self.library.session(session_id)
        plan = self.library.bundle(session.experiment_digest).plan
        if plan.objective is None:
            raise ValueError("A search needs an objective to improve.")
        parameters = {item.id: item for item in plan.parameters}
        if not parameters:
            raise ValueError("A search needs at least one edit to adjust.")
        actor = f"search:{request.method}"

        def draw(name: str, index: int) -> ParameterSetting:
            parameter = parameters[name]
            fraction = uniform(request.seed, f"{name}/value", index)
            sites = parameter.sites
            if parameter.site_mode == "each":
                pick = int(uniform(request.seed, f"{name}/site", index) * len(sites))
                sites = [sites[pick]]
            value = parameter.minimum + fraction * (parameter.maximum - parameter.minimum)
            return ParameterSetting(value=round(value, 6), sites=sites)

        def act(settings: dict[str, ParameterSetting], index: int) -> StepRecord:
            return self.step(
                session_id,
                request.case,
                settings,
                actor=actor,
                seed=derived_seed(request.seed, f"step/{index}"),
            )

        def worth(record: StepRecord) -> float:
            # Only a reward that follows from its measurements may steer the search.
            verdict = record.verdict
            if verdict is None or verdict.reward is None or not verdict.admissible:
                return -math.inf
            return verdict.reward

        if request.method == "random":
            for index in range(request.steps):
                yield act({name: draw(name, index) for name in parameters}, index)
            return

        # Coordinate climbing: move one thing at a time, keep what helps, then look closer.
        best = dict(request.settings)
        record = act(best, 0)
        yield record
        best_worth = worth(record)
        names = sorted(parameters)
        reach = dict.fromkeys(names, 0.25)
        seen = {_fingerprint(best)}
        used, turn, idle = 1, 0, 0
        while used < request.steps and idle < 6 * len(names):
            name = names[turn % len(names)]
            parameter = parameters[name]
            turn += 1
            options = []
            for direction in (1, -1):
                value = best[name].value + direction * reach[name] * (
                    parameter.maximum - parameter.minimum
                )
                value = round(min(parameter.maximum, max(parameter.minimum, value)), 6)
                options.append(ParameterSetting(value=value, sites=best[name].sites))
            if parameter.site_mode == "each" and len(parameter.sites) > 1:
                position = parameter.sites.index(best[name].sites[0])
                for offset in (1, -1):
                    site = parameter.sites[(position + offset) % len(parameter.sites)]
                    options.append(ParameterSetting(value=best[name].value, sites=[site]))
            improved = False
            for option in options:
                candidate = {**best, name: option}
                if used >= request.steps or _fingerprint(candidate) in seen:
                    continue
                seen.add(_fingerprint(candidate))
                record = act(candidate, used)
                used += 1
                yield record
                if worth(record) > best_worth:
                    best, best_worth, improved = candidate, worth(record), True
            idle = 0 if improved else idle + 1
            if not improved:
                reach[name] /= 2

    def replay(self, session_id: str) -> list[ReplayCheck]:
        """Do every recorded action again in a fresh session and compare the results."""

        session = self.library.session(session_id)
        worker = self.inventory.get(session.worker)
        bundle = self.library.bundle(session.experiment_digest)
        self._prepare(worker, bundle)
        name = f"replay-{uuid.uuid4().hex[:16]}"
        self._seat(worker, name, bundle.digest, session.mode)
        checks = []
        try:
            for index, record in enumerate(self.steps(session_id), 1):
                try:
                    again = worker.request(
                        {"type": "step", "session_id": name, "update": index, **record.action}
                    )
                    self._used(worker, name)
                except WorkerUnreachableError:
                    raise
                except WorkerError as exc:
                    error = exc.details[0] if exc.details else str(exc)
                    checks.append(
                        ReplayCheck(
                            step=record.step,
                            identical=record.error == error,
                            largest_difference=0,
                            error=error,
                        )
                    )
                    continue
                before = record.observation
                checks.append(
                    ReplayCheck(
                        step=record.step,
                        identical=before is not None
                        and before.result_sha256 == again.result_sha256,
                        largest_difference=largest_difference(before, again) if before else 0,
                        error=None if before else "This step failed when it was recorded.",
                    )
                )
        finally:
            self._unseat(worker, name)
        return checks

    def evaluate(
        self,
        bundle: ExperimentBundle,
        worker: str,
        settings: dict[str, ParameterSetting],
        *,
        parent: str | None = None,
    ) -> Evaluation:
        """Try one frozen setting on every held-out case, next to a random edit of equal size."""

        held_out = [case.id for case in bundle.cases if case.split == "held_out"]
        if not held_out:
            raise ValueError("This experiment has no held-out cases.")
        session_id = self.open_session(bundle, worker, mode="evaluate", parent=parent)
        results = []
        try:
            for case in held_out:
                record = self.step(session_id, case, settings, actor="evaluation")
                if record.observation is None:
                    raise ValueError(record.error or "A held-out case could not be evaluated.")
                control = self.step(
                    session_id,
                    case,
                    settings,
                    actor="evaluation",
                    condition="random_direction",
                    seed=derived_seed(bundle.plan.strategy.seed, f"evaluate/{case}"),
                )
                assert record.verdict is not None
                results.append(
                    EvaluatedCase(
                        case=case,
                        observation=record.observation,
                        verdict=record.verdict,
                        random_verdict=control.verdict,
                        random_reward=control.verdict.reward if control.verdict else None,
                    )
                )
        finally:
            self.close_session(session_id)
        return Evaluation(
            session_id=session_id,
            settings=settings,
            cases=results,
            times_opened=self.library.evaluations(bundle.manifest.question_digest),
        )


def _fingerprint(settings: dict[str, ParameterSetting]) -> str:
    return repr(sorted((name, item.value, tuple(item.sites)) for name, item in settings.items()))


# lru_cache can run its factory more than once on concurrent misses. Serialize
# lookup and creation so the first requests share one ledger owner and sessions.
_bench_lock = threading.Lock()


@lru_cache(maxsize=8)
def _bench_for(root: Path) -> Bench:
    return Bench(ExperimentLibrary(root), get_inventory())


def get_bench(workspace: Path) -> Bench:
    """Return the shared bench for a workspace's state folder."""

    root = state_directory(workspace) / "experiments"
    with _bench_lock:
        return _bench_for(root)
