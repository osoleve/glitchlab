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
    return digest_of(
        {
            "plan": plan,
            "case": plain(bundle.case_by_id[trial.case]),
            "references": [plain(case) for case in bundle.cases if case.split == "reference"],
            "trial": record,
        }
    )


@dataclass
class _Run:
    experiment_digest: str
    sequence: int = 0
    committed: OrderedDict[str, tuple[int, Receipt]] = field(default_factory=OrderedDict)
    cancelled: bool = False
    active: bool = False


@dataclass
class _Session:
    runner: TrialRunner
    mode: str
    update: int = 0


class WorkerService:
    """Validate requests, hold prepared experiments, and run trials on one engine."""

    def __init__(self, engine: ActivationEngine, *, max_trials_per_execute: int = 256) -> None:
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
        self._arrays: OrderedDict[str, tuple[str, list[int], bytes]] = OrderedDict()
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

    def handle(self, message: Any) -> Iterator[dict[str, Any]]:
        """Answer one request with one or more plain JSON replies."""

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
            for reply in self._dispatch(request):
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

    def _dispatch(self, request: WorkerRequest) -> Iterator[Message]:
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
            yield from self._execute(request)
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

    def _execute(self, request: ExecuteRequest) -> Iterator[Message]:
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
            run = self._runs.setdefault(request.run_id, _Run(request.experiment_digest))
            if run.experiment_digest != request.experiment_digest:
                raise RequestRefusedError("run_mismatch", "That run ID belongs to another plan.")
            if run.active:
                raise RequestRefusedError("busy", "This run is already executing.")
            run.active = True
            run.cancelled = False
        committed = 0
        try:
            yield AcceptedReply(run_id=request.run_id, trials=len(request.trial_keys))
            for key in request.trial_keys:
                if run.cancelled:
                    break
                with self._state:
                    known = run.committed.get(key)
                if known is not None:
                    yield TrialCommittedReply(
                        run_id=request.run_id, sequence=known[0], receipt=known[1]
                    )
                    committed += 1
                    continue
                with self._state:
                    run.sequence += 1
                    sequence = run.sequence
                yield TrialStartedReply(run_id=request.run_id, sequence=sequence, trial_key=key)
                receipt = self._attempt(runner, request, key)
                with self._state:
                    run.sequence += 1
                    sequence = run.sequence
                    run.committed[key] = (sequence, receipt)
                committed += 1
                yield TrialCommittedReply(run_id=request.run_id, sequence=sequence, receipt=receipt)
            yield ExecutedReply(run_id=request.run_id, committed=committed, cancelled=run.cancelled)
        finally:
            run.active = False

    def _attempt(self, runner: TrialRunner, request: ExecuteRequest, key: str) -> Receipt:
        trial = runner.bundle.trial_by_key[key]
        started = time.perf_counter()
        outcome: TrialOutcome | None = None
        status, error = "completed", None
        try:
            with self._compute:
                outcome = runner.run(trial)
        except UnscorableError as exc:
            status, error = "unscorable", str(exc)
        except Exception as exc:  # noqa: BLE001 - a failed trial is a recorded result
            status, error = "failed", f"{type(exc).__name__}: {exc}"
        if outcome is not None:
            self._hold(outcome)
        return Receipt(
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

    def _hold(self, outcome: TrialOutcome) -> None:
        """Keep arrays for collection, dropping the oldest when memory runs short."""

        with self._state:
            for digest, value in outcome.arrays.items():
                if digest not in self._arrays:
                    self._arrays[digest] = value
                    self._array_bytes += len(value[2])
            while self._array_bytes > MAX_HELD_EVIDENCE:
                _, (_, _, payload) = self._arrays.popitem(last=False)
                self._array_bytes -= len(payload)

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
            if run is not None:
                run.cancelled = True
            last = next(reversed(run.committed), None) if run else None
        return CancelledReply(run_id=request.run_id, last_committed=last)

    def _fetch(self, request: FetchRequest) -> FetchedReply:
        with self._state:
            value = self._arrays.get(request.sha256)
        if value is None:
            raise RequestRefusedError("not_held", "This worker no longer holds that array.")
        dtype, shape, payload = value
        return FetchedReply(
            sha256=request.sha256,
            dtype=dtype,
            shape=shape,
            data_base64=base64.b64encode(payload).decode(),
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
        self._hold(outcome)
        return ObservationReply(
            session_id=request.session_id,
            update=request.update,
            case=request.case,
            simulated=self.engine.simulated,
            edits=outcome.edits,
            measurements=outcome.measurements,
            score=outcome.score,
            result_sha256=outcome.fingerprint(),
            duration_ms=round((time.perf_counter() - started) * 1000, 3),
        )


def serve_lines(service: WorkerService, source: TextIO, sink: TextIO) -> None:
    """Serve newline-delimited JSON, as used over a pipe or an SSH connection."""

    write_lock = threading.Lock()

    def answer(message: Any) -> None:
        for reply in service.handle(message):
            with write_lock:
                sink.write(canonical_bytes(reply).decode() + "\n")
                sink.flush()

    # Long executions run aside so status, cancel and live steps still get through.
    with ThreadPoolExecutor(max_workers=4) as pool:
        for line in source:
            if not line.strip():
                continue
            try:
                message = json.loads(line)
            except ValueError:
                message = None
            if isinstance(message, dict) and message.get("type") == "execute":
                pool.submit(answer, message)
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
