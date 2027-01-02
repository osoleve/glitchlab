"""The worker side of the protocol, independent of any model runtime."""

from __future__ import annotations

import base64
import binascii
import json
import platform
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, TextIO

from pydantic import TypeAdapter, ValidationError

from .activation_engine import ActivationEngine
from .bundle import (
    MANIFEST_PATH,
    MAX_BUNDLE_BYTES,
    BundleError,
    ExperimentBundle,
    compatibility_problems,
    setting_problems,
    verify_files,
)
from .canonical import canonical_bytes, digest_of, sha256_hex
from .evidence import IDENTITY_VERSION, evidence_sizes, megabytes
from .runner import TrialOutcome, TrialRunner
from .schema import (
    AcceptedReply,
    CancelledReply,
    CancelRequest,
    CloseSessionRequest,
    DescribedReply,
    DescribeRequest,
    ErrorReply,
    ExecutedReply,
    ExecuteRequest,
    FetchedReply,
    FetchRequest,
    Message,
    ObservationReply,
    OpenSessionRequest,
    PreparedReply,
    PrepareRequest,
    Receipt,
    SessionReply,
    StagedReply,
    StageRequest,
    StatusReply,
    StatusRequest,
    StepRequest,
    TokenizedReply,
    TokenizeRequest,
    Trial,
    TrialCommittedReply,
    TrialStartedReply,
    WorkerDescription,
    WorkerLimits,
    WorkerRequest,
    plain,
)
from .scoring import UnscorableError

OPERATIONS = [
    "control.random_direction/1",
    "control.self_patch/1",
    "direction.contrast/1",
    "direction.vector/1",
    "edit.add_direction/1",
    "edit.attenuate/1",
    "edit.interpolate/1",
    "episode.fixed_prefix/1",
    "measure.drift/1",
    "objective.graph_distance/1",
    "observe.site/1",
    "readout.continuation/1",
    "readout.log_probability/1",
    "readout.logit/1",
]
#: Replies that leave a request open. Everything else finishes it.
STREAMING_REPLIES = {"accepted", "trial_started", "trial_committed"}
REQUESTS: TypeAdapter[WorkerRequest] = TypeAdapter(WorkerRequest)
MAX_HELD_EVIDENCE = 256 * 1024 * 1024
MAX_PREPARED = 32


class RequestRefusedError(ValueError):
    """A request the worker will not carry out, with a stable code."""

    def __init__(self, code: str, message: str, details: list[str] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or []


def measurement_key(bundle: ExperimentBundle, trial: Trial) -> str:
    """Identify what was measured, apart from how it is scored.

    Two experiments that differ only in their objective share these keys.
    """

    return digest_of(measurement_record(bundle, trial))


def measurement_record(bundle: ExperimentBundle, trial: Trial) -> dict[str, Any]:
    """Return what ``measurement_key`` hashes."""

    plan = plain(bundle.plan)
    for name in (
        "objective",
        "constraints",
        "strategy",
        "controls",
        "budget",
        "retention",
        "numerics",
    ):
        plan.pop(name, None)
    record = plain(trial)
    for name in ("index", "pair"):
        record.pop(name, None)
    return {
        "plan": plan,
        "case": plain(bundle.case_by_id[trial.case]),
        "references": [plain(case) for case in bundle.cases if case.split == "reference"],
        "trial": record,
    }


@dataclass
class _Run:
    experiment_digest: str
    sequence: int = 0
    committed: OrderedDict[str, tuple[int, Receipt]] = field(default_factory=OrderedDict)
    evidence_bytes: int = 0
    #: Requests heard and not yet finished. A cancel covers all of them, and none that follow.
    waiting: int = 0
    computing: bool = False
    epoch: int = 0
    cancelling: bool = False


@dataclass
class _Array:
    dtype: str
    shape: list[int]
    payload: bytes
    #: The run still owed this array. Cleared once it has been collected.
    owed_to: str | None


class Cancellation:
    """Remembers which cancels a request has already outlived."""

    def __init__(self, run: _Run) -> None:
        self.run = run
        self.epoch = run.epoch

    @property
    def requested(self) -> bool:
        """Say whether a cancel arrived after this request was heard."""

        return self.run.epoch != self.epoch


@dataclass
class _Session:
    runner: TrialRunner
    mode: str
    update: int = 0


class WorkerService:
    """Validate requests, hold prepared experiments, and run trials on one engine."""

    def __init__(
        self,
        engine: ActivationEngine,
        *,
        max_trials_per_execute: int = 256,
        max_held_evidence: int = MAX_HELD_EVIDENCE,
    ) -> None:
        self.engine = engine
        self.limits = WorkerLimits(
            max_trials_per_execute=max_trials_per_execute,
            max_bundle_bytes=MAX_BUNDLE_BYTES,
            max_sessions=8,
        )
        self._models = engine.models()
        self._staged: dict[str, bytes] = {}
        self._prepared: OrderedDict[str, TrialRunner] = OrderedDict()
        self._runs: dict[str, _Run] = {}
        self._sessions: dict[str, _Session] = {}
        self._arrays: OrderedDict[str, _Array] = OrderedDict()
        self._max_held = max_held_evidence
        self._array_bytes = 0
        # Status and cancel must answer while a trial is computing, so the engine has its own lock.
        self._state = threading.RLock()
        self._compute = threading.Lock()

    def description(self) -> WorkerDescription:
        """Return this worker's identity and capabilities."""

        runtime = {**self.engine.runtime, "platform": platform.machine()}
        return WorkerDescription(
            worker_id=self.engine.worker_id,
            label=self.engine.label,
            simulated=self.engine.simulated,
            device=self.engine.device,
            runtime=runtime,
            runtime_digest=digest_of({"runtime": runtime, "numerics": self.engine.numerics}),
            numerics=self.engine.numerics,
            isolation=self.engine.isolation,
            operations=OPERATIONS,
            models=self._models,
            limits=self.limits,
        )

    def hear(self, message: Any) -> Cancellation | None:
        """Note an ``execute`` the moment it arrives, before it waits for a turn.

        A transport that queues work must call this while reading, and pass the result to
        ``handle``. Otherwise a cancel sent while the work was queued would be forgotten.
        """

        if not isinstance(message, dict) or message.get("type") != "execute":
            return None
        run_id, digest = message.get("run_id"), message.get("experiment_digest")
        if not isinstance(run_id, str) or not isinstance(digest, str):
            return None
        with self._state:
            run = self._runs.setdefault(run_id, _Run(digest))
            run.waiting += 1
            return Cancellation(run)

    def handle(
        self, message: Any, cancellation: Cancellation | None = None
    ) -> Iterator[dict[str, Any]]:
        """Answer one request with one or more plain JSON replies."""

        cancellation = cancellation or self.hear(message)
        try:
            yield from self._answer(message, cancellation)
        finally:
            if cancellation is not None:
                with self._state:
                    run = cancellation.run
                    run.waiting -= 1
                    run.cancelling = run.cancelling and run.waiting > 0
                    if not (run.waiting or run.sequence):
                        # Nothing ever started, so the name is free for another experiment.
                        self._forget(run)

    def _forget(self, run: _Run) -> None:
        for name, known in list(self._runs.items()):
            if known is run:
                del self._runs[name]

    def _answer(self, message: Any, cancellation: Cancellation | None) -> Iterator[dict[str, Any]]:

        request_id = message.get("id", "") if isinstance(message, dict) else ""
        request_id = request_id if isinstance(request_id, str) else ""
        try:
            try:
                request = REQUESTS.validate_python(message)
            except ValidationError as exc:
                raise RequestRefusedError(
                    "invalid_request",
                    "The request does not match protocol version 1.",
                    [
                        f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                        for error in exc.errors()[:8]
                    ],
                ) from exc
            for reply in self._dispatch(request, cancellation):
                yield plain(reply.model_copy(update={"id": request_id}))
        except RequestRefusedError as exc:
            yield plain(
                ErrorReply(id=request_id, code=exc.code, message=str(exc), details=exc.details)
            )
        except UnscorableError as exc:
            yield plain(ErrorReply(id=request_id, code="unscorable", message=str(exc)))
        except Exception as exc:  # noqa: BLE001 - one bad request must not end the worker
            yield plain(
                ErrorReply(
                    id=request_id, code="worker_failure", message=f"{type(exc).__name__}: {exc}"
                )
            )

    def _dispatch(
        self, request: WorkerRequest, cancellation: Cancellation | None
    ) -> Iterator[Message]:
        if isinstance(request, DescribeRequest):
            yield DescribedReply(worker=self.description())
        elif isinstance(request, TokenizeRequest):
            if request.model not in {model.ref for model in self._models}:
                raise RequestRefusedError("unknown_model", f"No model named {request.model!r}.")
            yield TokenizedReply(
                pieces=[self.engine.tokenize(request.model, text) for text in request.texts]
            )
        elif isinstance(request, StageRequest):
            yield self._stage(request)
        elif isinstance(request, PrepareRequest):
            yield self._prepare(request)
        elif isinstance(request, ExecuteRequest):
            assert cancellation is not None
            yield from self._execute(request, cancellation)
        elif isinstance(request, StatusRequest):
            yield self._status(request)
        elif isinstance(request, CancelRequest):
            yield self._cancel(request)
        elif isinstance(request, FetchRequest):
            yield self._fetch(request)
        elif isinstance(request, OpenSessionRequest):
            yield self._open(request)
        elif isinstance(request, StepRequest):
            yield self._step(request)
        elif isinstance(request, CloseSessionRequest):
            with self._state:
                self._sessions.pop(request.session_id, None)
            yield SessionReply(session_id=request.session_id, open=False)

    # --- staging ---------------------------------------------------------------------

    def _stage(self, request: StageRequest) -> StagedReply:
        try:
            payload = base64.b64decode(request.data_base64, validate=True)
        except binascii.Error as exc:
            raise RequestRefusedError("invalid_request", "The file is not valid base64.") from exc
        if sha256_hex(payload) != request.sha256:
            raise RequestRefusedError("digest_mismatch", "The file does not match its digest.")
        with self._state:
            held = sum(len(value) for value in self._staged.values())
            if held + len(payload) > self.limits.max_bundle_bytes:
                raise RequestRefusedError("too_large", "Staged files exceed this worker's limit.")
            self._staged[request.sha256] = payload
        return StagedReply(sha256=request.sha256)

    def _prepare(self, request: PrepareRequest) -> PreparedReply:
        manifest = request.manifest
        entries = [*manifest.files, *manifest.assets]
        if sum(entry.bytes for entry in entries) > self.limits.max_bundle_bytes:
            raise RequestRefusedError("too_large", "This bundle exceeds the worker's limit.")
        effective = {**self.engine.numerics, "device": self.engine.device}
        with self._state:
            if manifest.experiment_digest not in self._prepared:
                missing = sorted(
                    {entry.sha256 for entry in entries if entry.sha256 not in self._staged}
                )
                if missing:
                    return PreparedReply(ready=False, missing=missing)
                files = {entry.path: self._staged[entry.sha256] for entry in entries}
                files[MANIFEST_PATH] = canonical_bytes(plain(manifest))
                try:
                    bundle = verify_files(files)
                except BundleError as exc:
                    raise RequestRefusedError(
                        "invalid_bundle", "The bundle failed verification.", exc.problems
                    ) from exc
                problems = compatibility_problems(
                    bundle.plan, bundle.cases, OPERATIONS, self._models
                )
                if problems:
                    raise RequestRefusedError(
                        "incompatible", "This worker cannot run the experiment.", problems
                    )
                self._prepared[bundle.digest] = TrialRunner(bundle, self.engine)
                for entry in entries:
                    self._staged.pop(entry.sha256, None)
                while len(self._prepared) > MAX_PREPARED:
                    self._prepared.popitem(last=False)
            self._prepared.move_to_end(manifest.experiment_digest)
        return PreparedReply(
            ready=True, experiment_digest=manifest.experiment_digest, effective=effective
        )

    def _runner(self, experiment_digest: str) -> TrialRunner:
        runner = self._prepared.get(experiment_digest)
        if runner is None:
            raise RequestRefusedError(
                "not_prepared", "Prepare this experiment before asking for trials."
            )
        return runner

    # --- batch execution -------------------------------------------------------------

    def _execute(self, request: ExecuteRequest, cancellation: Cancellation) -> Iterator[Message]:
        run = cancellation.run
        with self._state:
            runner = self._runner(request.experiment_digest)
            if len(request.trial_keys) > self.limits.max_trials_per_execute:
                raise RequestRefusedError(
                    "too_many_trials",
                    f"Ask for at most {self.limits.max_trials_per_execute} trials at a time.",
                )
            unknown = [key for key in request.trial_keys if key not in runner.bundle.trial_by_key]
            if unknown:
                raise RequestRefusedError(
                    "unknown_trial", "A trial key is not part of this experiment.", unknown[:8]
                )
            if run.experiment_digest != request.experiment_digest:
                raise RequestRefusedError("run_mismatch", "That run ID belongs to another plan.")
            if run.computing:
                raise RequestRefusedError("busy", "This run is already executing.")
            run.computing = True
        committed = 0
        try:
            yield AcceptedReply(run_id=request.run_id, trials=len(request.trial_keys))
            for key in request.trial_keys:
                if cancellation.requested:
                    break
                with self._state:
                    known = run.committed.get(key)
                if known is not None:
                    yield TrialCommittedReply(
                        run_id=request.run_id, sequence=known[0], receipt=known[1]
                    )
                    committed += 1
                    continue
                size = sum(evidence_sizes(runner.plan, runner.bundle.trial_by_key[key]).values())
                limit = runner.plan.budget.max_evidence_bytes
                if size and run.evidence_bytes + size > limit:
                    raise RequestRefusedError(
                        "evidence_limit",
                        "The next trial would pass this experiment's evidence limit.",
                        [
                            f"{megabytes(run.evidence_bytes)} kept, {megabytes(size)} more "
                            f"needed, {megabytes(limit)} allowed."
                        ],
                    )
                if not self._make_room(size, request.run_id):
                    if committed:
                        # The caller collects what it was sent, then asks for the rest.
                        break
                    raise RequestRefusedError(
                        "evidence_full",
                        "This worker cannot hold more arrays until earlier ones are collected.",
                    )
                with self._state:
                    run.sequence += 1
                    sequence = run.sequence
                yield TrialStartedReply(run_id=request.run_id, sequence=sequence, trial_key=key)
                receipt = self._attempt(runner, request, key, cancellation)
                if receipt is None:
                    break
                with self._state:
                    run.sequence += 1
                    sequence = run.sequence
                    run.committed[key] = (sequence, receipt)
                    run.evidence_bytes += sum(item.bytes for item in receipt.evidence)
                committed += 1
                yield TrialCommittedReply(run_id=request.run_id, sequence=sequence, receipt=receipt)
            yield ExecutedReply(
                run_id=request.run_id, committed=committed, cancelled=cancellation.requested
            )
        finally:
            with self._state:
                run.computing = False

    def _attempt(
        self,
        runner: TrialRunner,
        request: ExecuteRequest,
        key: str,
        cancellation: Cancellation,
    ) -> Receipt | None:
        """Run one trial, or return nothing when a cancel arrived before its turn came."""

        trial = runner.bundle.trial_by_key[key]
        started = time.perf_counter()
        outcome: TrialOutcome | None = None
        status, error = "completed", None
        try:
            with self._compute:
                if cancellation.requested:
                    return None
                outcome = runner.run(trial)
        except UnscorableError as exc:
            status, error = "unscorable", str(exc)
        except Exception as exc:  # noqa: BLE001 - a failed trial is a recorded result
            status, error = "failed", f"{type(exc).__name__}: {exc}"
        if outcome is not None:
            self._hold(outcome, request.run_id)
        return Receipt(
            identity_version=IDENTITY_VERSION,
            run_id=request.run_id,
            experiment_digest=request.experiment_digest,
            trial_key=key,
            measurement_key=measurement_key(runner.bundle, trial),
            attempt_id=request.attempt_id,
            trial=trial,
            status=status,
            simulated=self.engine.simulated,
            error=error,
            edits=outcome.edits if outcome else [],
            measurements=outcome.measurements if outcome else None,
            score=outcome.score if outcome else None,
            evidence=outcome.evidence if outcome else [],
            environment={
                "worker": self.engine.worker_id,
                "device": self.engine.device,
                **self.engine.runtime,
                **self.engine.numerics,
            },
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
            result_sha256=(
                outcome.fingerprint() if outcome else digest_of({"status": status, "error": error})
            ),
        )

    def _make_room(self, size: int, run_id: str) -> bool:
        """Drop arrays nobody is owed until ``size`` more bytes fit, or say that they will not.

        An array a live run has not collected is never dropped.
        """

        with self._state:
            if self._array_bytes + size <= self._max_held:
                return True
            for digest, held in list(self._arrays.items()):
                owner = self._runs.get(held.owed_to) if held.owed_to else None
                if held.owed_to == run_id or (owner is not None and owner.waiting):
                    continue
                del self._arrays[digest]
                self._array_bytes -= len(held.payload)
                if self._array_bytes + size <= self._max_held:
                    return True
            # One trial larger than the whole allowance still has to be held once.
            return not self._arrays

    def _hold(self, outcome: TrialOutcome, run_id: str) -> None:
        """Keep a trial's arrays until they are collected."""

        with self._state:
            for digest, (dtype, shape, payload) in outcome.arrays.items():
                held = self._arrays.get(digest)
                if held is None:
                    self._arrays[digest] = _Array(dtype, shape, payload, run_id)
                    self._array_bytes += len(payload)
                else:
                    held.owed_to = run_id
                    self._arrays.move_to_end(digest)

    def _status(self, request: StatusRequest) -> StatusReply:
        with self._state:
            run = self._runs.get(request.run_id)
            if run is None:
                return StatusReply(
                    run_id=request.run_id, known=False, last_sequence=0, committed={}, receipts=[]
                )
            return StatusReply(
                run_id=request.run_id,
                known=True,
                state=(
                    "cancelling"
                    if run.cancelling
                    else "running"
                    if run.computing
                    else "queued"
                    if run.waiting
                    else "idle"
                ),
                last_sequence=run.sequence,
                committed={
                    key: receipt.result_sha256 for key, (_, receipt) in run.committed.items()
                },
                receipts=[
                    receipt
                    for sequence, receipt in run.committed.values()
                    if sequence > request.after_sequence
                ],
            )

    def _cancel(self, request: CancelRequest) -> CancelledReply:
        with self._state:
            run = self._runs.get(request.run_id)
            pending = run is not None and run.waiting > 0
            if run is not None and pending:
                run.epoch += 1
                run.cancelling = True
            last = next(reversed(run.committed), None) if run else None
        return CancelledReply(run_id=request.run_id, last_committed=last, pending=pending)

    def _fetch(self, request: FetchRequest) -> FetchedReply:
        with self._state:
            held = self._arrays.get(request.sha256)
            if held is None:
                raise RequestRefusedError("not_held", "This worker no longer holds that array.")
            held.owed_to = None
        return FetchedReply(
            sha256=request.sha256,
            dtype=held.dtype,
            shape=held.shape,
            data_base64=base64.b64encode(held.payload).decode(),
        )

    # --- live sessions ---------------------------------------------------------------

    def _open(self, request: OpenSessionRequest) -> SessionReply:
        with self._state:
            runner = self._runner(request.experiment_digest)
            if (
                request.session_id not in self._sessions
                and len(self._sessions) >= self.limits.max_sessions
            ):
                raise RequestRefusedError("busy", "Every live session on this worker is in use.")
            self._sessions[request.session_id] = _Session(runner, request.mode)
        return SessionReply(session_id=request.session_id, open=True)

    def _step(self, request: StepRequest) -> ObservationReply:
        with self._state:
            session = self._sessions.get(request.session_id)
            if session is None:
                raise RequestRefusedError("no_session", "This live session is not open.")
            if request.update <= session.update:
                raise RequestRefusedError(
                    "stale_update",
                    f"Update {request.update} arrived after update {session.update}.",
                )
            session.update = request.update
        bundle = session.runner.bundle
        case = bundle.case_by_id.get(request.case)
        if case is None or case.split == "reference":
            raise RequestRefusedError("unknown_case", "That case cannot be played.")
        if case.split == "held_out" and session.mode != "evaluate":
            raise RequestRefusedError(
                "sealed_case", "Held-out cases open only for evaluating a frozen setting."
            )
        trial = Trial(
            index=0,
            case=request.case,
            condition=request.condition,
            settings=request.settings,
            seed=request.seed,
        )
        problems = setting_problems(bundle.plan, trial)
        if problems:
            raise RequestRefusedError("action_out_of_bounds", f"The action {problems[0]}", problems)
        started = time.perf_counter()
        with self._compute:
            outcome = session.runner.run(trial)
        return ObservationReply(
            identity_version=IDENTITY_VERSION,
            session_id=request.session_id,
            update=request.update,
            case=request.case,
            simulated=self.engine.simulated,
            edits=outcome.edits,
            measurements=outcome.measurements,
            score=outcome.score,
            evidence=outcome.evidence,
            result_sha256=outcome.fingerprint(),
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
        )


def serve_lines(service: WorkerService, source: TextIO, sink: TextIO) -> None:
    """Serve newline-delimited JSON, as used over a pipe or an SSH connection.

    Requests that compute wait in two queues of their own, one for trials and one for live steps.
    Everything else is answered from the reading loop, so status and cancel never wait for a
    model. Each request is noted as it is read, so a cancel reaches work that is still queued.
    """

    write_lock = threading.Lock()

    def answer(message: Any, cancellation: Cancellation | None = None) -> None:
        for reply in service.handle(message, cancellation):
            with write_lock:
                sink.write(canonical_bytes(reply).decode() + "\n")
                sink.flush()

    # One thread per queue keeps requests in the order they were sent.
    with (
        ThreadPoolExecutor(max_workers=1) as trials,
        ThreadPoolExecutor(max_workers=1) as steps,
    ):
        for line in source:
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except ValueError:
                message = None
            kind = message.get("type") if isinstance(message, dict) else None
            if kind == "execute":
                trials.submit(answer, message, service.hear(message))
            elif kind in {"step", "close_session"}:
                steps.submit(answer, message)
            else:
                answer(message)


def main() -> None:
    """Serve the toy network over standard input and output."""

    from .toy_engine import ToyEngine

    precision = "float32" if "--float32" in sys.argv[1:] else "float64"
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stdin.reconfigure(encoding="utf-8")
    serve_lines(
        WorkerService(ToyEngine(worker_id=f"toy-{precision}-process", precision=precision)),
        sys.stdin,
        sys.stdout,
    )


if __name__ == "__main__":
    main()
