"""HTTP endpoints for checking, running, playing with and reading experiments."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ..engine import GraphEngine, _canonical_digest
from ..models import GraphSpec
from .bench import (
    Bench,
    Evaluation,
    ReplayCheck,
    SearchRequest,
    StepRecord,
    get_bench,
)
from .bundle import (
    MAX_BUNDLE_BYTES,
    BundleError,
    ExperimentBundle,
    decode_array,
    read_archive,
    verify_files,
)
from .compiler import ExperimentReport, report_for
from .inspection import InspectionResponse, inspect_graph
from .inventory import WorkerError, WorkerUnreachableError
from .library import RunEventRecord, RunSummary, SessionSummary
from .results import (
    ARCHIVE_LIMIT,
    ExperimentView,
    RunComparison,
    RunRecord,
    RunResults,
    TrialScores,
    compare_runs,
    describe_experiment,
    export_run,
    import_run,
    load_record,
    read_results,
    read_run_archive,
    trial_scores,
)
from .schema import ExperimentPlan, Manifest, ParameterSetting, Receipt, WorkerDescription
from .verification import ScoreVerdict

router = APIRouter(prefix="/api/experiments", tags=["experiments"])


class WorkerStatus(BaseModel):
    """One configured worker and whether it answers."""

    name: str
    reachable: bool
    message: str = ""
    worker: WorkerDescription | None = None


class WorkerListResponse(BaseModel):
    """Every configured worker."""

    workers: list[WorkerStatus]


class InspectRequest(BaseModel):
    """A graph to check as it stands."""

    graph: GraphSpec


class ExperimentSource(BaseModel):
    """An experiment, either drawn on a canvas or already stored."""

    graph: GraphSpec | None = None
    node_id: str | None = None
    experiment_digest: str | None = None


class CompiledExperimentResponse(BaseModel):
    """A stored experiment with its contents."""

    report: ExperimentReport
    experiment: ExperimentView
    manifest: Manifest
    plan: ExperimentPlan
    sample_cases: list[dict[str, Any]]
    sample_trials: list[dict[str, Any]]
    archive_bytes: int


class StartExperimentRunRequest(ExperimentSource):
    """Run an experiment on one worker."""

    worker: str


class ExperimentRunResponse(BaseModel):
    """One run's current state."""

    run: RunSummary


class ExperimentRunListResponse(BaseModel):
    """Recent runs and live sessions."""

    runs: list[RunSummary]
    sessions: list[SessionSummary]


class ReceiptResponse(BaseModel):
    """One trial in full."""

    receipt: Receipt
    verdict: ScoreVerdict
    conflicts: list[Receipt]
    collected: list[str]


class ExperimentRunHistoryResponse(BaseModel):
    """What happened during a run, and the graph it came from."""

    events: list[RunEventRecord]
    graph: GraphSpec | None
    graph_digest: str | None
    node_id: str | None
    worker: dict[str, Any]


class EvidenceResponse(BaseModel):
    """One collected array."""

    sha256: str
    values: list[float]


class OpenSessionRequest(ExperimentSource):
    """Start playing with an experiment on one worker."""

    worker: str


class SessionResponse(BaseModel):
    """A live session, its experiment and its recorded steps."""

    session: SessionSummary
    experiment: ExperimentView
    steps: list[StepRecord]


class StepRequest(BaseModel):
    """One action."""

    case: str
    settings: dict[str, ParameterSetting] = Field(default_factory=dict)
    condition: Literal["edit", "random_direction"] = "edit"
    seed: int = Field(default=0, ge=0, lt=2**53)
    actor: str = Field(default="person", max_length=80, pattern=r"^[\w:.\- ]+$")


class ReplayResponse(BaseModel):
    """A recorded session done again."""

    steps: list[ReplayCheck]
    identical: bool


class EvaluateRequest(BaseModel):
    """Freeze a setting and open the held-out cases."""

    worker: str
    experiment_digest: str
    settings: dict[str, ParameterSetting]
    parent: str | None = None


class ImportResponse(BaseModel):
    """What an uploaded file turned out to hold."""

    kind: Literal["experiment", "run"]
    experiment_digest: str
    run_id: str | None = None


def _bench() -> Bench:
    return get_bench(GraphEngine().workspace)


def _refuse(exc: Exception) -> HTTPException:
    """Turn a domain error into a response people can act on."""

    if isinstance(exc, WorkerError):
        status = 503 if isinstance(exc, WorkerUnreachableError) else 409
        return HTTPException(
            status_code=status, detail={"message": str(exc), "details": exc.details}
        )
    if isinstance(exc, BundleError):
        return HTTPException(
            status_code=422, detail={"message": str(exc), "details": exc.problems[:20]}
        )
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail={"message": str(exc.args[0])})
    return HTTPException(status_code=422, detail={"message": str(exc)})


DOMAIN_ERRORS = (WorkerError, BundleError, KeyError, ValueError)


def _tokens(bench: Bench, bundle: ExperimentBundle) -> dict[str, list[str]]:
    """Look up token text for display. Without the model, views fall back to whole inputs."""

    wanted = bundle.plan.model
    try:
        descriptor = bench.inventory.model(wanted.ref)
        if descriptor.tokenizer_digest != wanted.tokenizer_digest:
            return {}
        texts = list(
            dict.fromkeys(
                value.text
                for case in bundle.cases[:200]
                for value in (case.target, case.source)
                if value is not None
            )
        )
        pieces = bench.inventory.tokenize(descriptor, texts)
    except (WorkerError, ValueError):
        return {}
    return {
        text: [piece.text for piece in found] for text, found in zip(texts, pieces, strict=True)
    }


async def _resolve(
    source: ExperimentSource, bench: Bench
) -> tuple[ExperimentBundle, dict[str, Any] | None]:
    """Find a stored experiment, or compile one Experiment node from a graph."""

    if source.experiment_digest:
        return bench.library.bundle(source.experiment_digest), None
    if source.graph is None:
        raise ValueError("Send a graph or the digest of a stored experiment.")
    response, compiled = await inspect_graph(source.graph, GraphEngine())
    candidates = [
        node.id
        for node in source.graph.nodes
        if node.kind == "experiment" and source.node_id in {None, node.id}
    ]
    if not candidates:
        raise ValueError("This graph has no Experiment node.")
    if len(candidates) > 1:
        raise ValueError("This graph has several Experiment nodes. Choose one.")
    node_id = candidates[0]
    result = compiled.get(node_id)
    if result is None:
        blocked = next(
            (
                found
                for found in response.nodes.values()
                if found.status in {"error", "incomplete", "needs_run"}
            ),
            response.nodes[node_id],
        )
        raise ValueError(blocked.message or "This experiment is not finished.")
    if result.bundle is None:
        problem = next(item for item in result.report.issues if item.severity == "error")
        raise ValueError(problem.message)
    graph = source.graph.model_dump(mode="json")
    bench.library.add_bundle(result.bundle)
    return result.bundle, {
        "graph": graph,
        "graph_digest": _canonical_digest(graph),
        "node_id": node_id,
    }


@router.get("/workers", response_model=WorkerListResponse)
def list_workers(refresh: bool = False) -> WorkerListResponse:
    """Describe every configured worker."""

    found = _bench().inventory.reachable(refresh=refresh)
    return WorkerListResponse(
        workers=[
            WorkerStatus(name=name, reachable=True, worker=value)
            if isinstance(value, WorkerDescription)
            else WorkerStatus(name=name, reachable=False, message=str(value))
            for name, value in found.items()
        ]
    )


@router.post("/inspect", response_model=InspectionResponse)
async def inspect(request: InspectRequest) -> InspectionResponse:
    """Check a graph as it is being drawn. Nothing here runs a trial or calls a service."""

    response, _ = await inspect_graph(request.graph, GraphEngine())
    return response


@router.post("/compile", response_model=CompiledExperimentResponse)
async def compile_graph(request: ExperimentSource) -> CompiledExperimentResponse:
    """Compile and store an experiment, returning what its payload contains."""

    bench = _bench()
    try:
        bundle, _ = await _resolve(request, bench)
        return CompiledExperimentResponse(
            report=report_for(bundle, bench.inventory, []),
            experiment=describe_experiment(bundle, _tokens(bench, bundle)),
            manifest=bundle.manifest,
            plan=bundle.plan,
            sample_cases=[case.model_dump(mode="json") for case in bundle.cases[:3]],
            sample_trials=[trial.model_dump(mode="json") for trial in bundle.trials[:5]],
            archive_bytes=len(bundle.archive()),
        )
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


@router.get("/bundles/{digest}/archive", response_class=Response)
def download_bundle(digest: str) -> Response:
    """Download the exact payload a worker receives."""

    try:
        payload = _bench().library.bundle(digest).archive()
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc
    return Response(
        payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="experiment-{digest[:12]}.zip"'},
    )


@router.post("/import", response_model=ImportResponse)
async def import_archive(request: Request) -> ImportResponse:
    """Add an exported payload or run. The body is the zip itself."""

    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > min(MAX_BUNDLE_BYTES, ARCHIVE_LIMIT):
            raise HTTPException(status_code=413, detail={"message": "This file is too large."})
        chunks.append(chunk)
    payload = b"".join(chunks)
    bench = _bench()
    try:
        # A run archive carries a run.json. Anything else must be a bare payload.
        if b"run.json" in payload and b"experiment.zip" in payload:
            archive = read_run_archive(payload)
            run_id = import_run(bench.library, archive)
            return ImportResponse(
                kind="run", experiment_digest=archive.bundle.digest, run_id=run_id
            )
        bundle = verify_files(read_archive(payload))
        bench.library.add_bundle(bundle, origin="import")
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc
    return ImportResponse(kind="experiment", experiment_digest=bundle.digest)


@router.get("/runs", response_model=ExperimentRunListResponse)
def list_runs() -> ExperimentRunListResponse:
    """List recent runs and live sessions."""

    library = _bench().library
    return ExperimentRunListResponse(runs=library.runs(), sessions=library.sessions())


@router.post("/runs", status_code=201, response_model=ExperimentRunResponse)
async def start_run(request: StartExperimentRunRequest) -> ExperimentRunResponse:
    """Compile if needed, then start the run in the background."""

    bench = _bench()
    try:
        bundle, source = await _resolve(request, bench)
        run_id = bench.start(bundle, request.worker, **(source or {}))
        return ExperimentRunResponse(run=bench.library.run(run_id))
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


@router.get("/runs/{run_id}", response_model=ExperimentRunResponse)
def get_run(run_id: str) -> ExperimentRunResponse:
    """Return a run's progress."""

    try:
        return ExperimentRunResponse(run=_bench().library.run(run_id))
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


@router.get("/runs/{run_id}/results", response_model=RunResults)
def get_results(run_id: str) -> RunResults:
    """Read everything a run has produced so far."""

    bench = _bench()
    try:
        record = load_record(bench.library, run_id)
        return read_results(record, _tokens(bench, record.bundle))
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


@router.get("/runs/{run_id}/trials/{index}", response_model=ReceiptResponse)
def get_receipt(run_id: str, index: int) -> ReceiptResponse:
    """Return one trial's full receipt."""

    library = _bench().library
    try:
        run = library.run(run_id)
        receipt = library.receipt(run_id, index)
        conflicts = [
            item for item in library.conflicts(run_id) if item.trial_key == receipt.trial_key
        ]
        record = RunRecord(
            run,
            library.bundle(run.experiment_digest),
            [receipt],
            conflicts,
            library.disputes(run_id),
        )
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc
    return ReceiptResponse(
        receipt=receipt,
        verdict=record.verdicts[receipt.trial_key],
        conflicts=conflicts,
        collected=[item.sha256 for item in receipt.evidence if library.has_evidence(item.sha256)],
    )


@router.get("/runs/{run_id}/trials/{index}/scores", response_model=TrialScores)
def get_trial_scores(run_id: str, index: int) -> TrialScores:
    """Trace one trial's group scores back to the raw scores of their words."""

    library = _bench().library
    try:
        bundle = library.bundle(library.run(run_id).experiment_digest)
        return trial_scores(bundle, library.receipt(run_id, index), library.read_evidence)
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


@router.get("/runs/{run_id}/history", response_model=ExperimentRunHistoryResponse)
def get_history(run_id: str) -> ExperimentRunHistoryResponse:
    """Return a run's events and the graph that produced it."""

    library = _bench().library
    try:
        return ExperimentRunHistoryResponse(
            events=library.events(run_id), **library.run_source(run_id)
        )
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


@router.post("/runs/{run_id}/stop", response_model=ExperimentRunResponse)
def stop_run(run_id: str) -> ExperimentRunResponse:
    """Stop after the trial in progress."""

    bench = _bench()
    try:
        bench.stop(run_id)
        bench.wait(run_id, timeout=2)
        return ExperimentRunResponse(run=bench.library.run(run_id))
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


@router.post("/runs/{run_id}/resume", response_model=ExperimentRunResponse)
def resume_run(run_id: str) -> ExperimentRunResponse:
    """Continue with the trials that have no result."""

    bench = _bench()
    try:
        bench.resume(run_id)
        return ExperimentRunResponse(run=bench.library.run(run_id))
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


@router.get("/runs/{run_id}/archive", response_class=Response)
def download_run(run_id: str) -> Response:
    """Download a run with its payload, results, evidence and a readable report."""

    try:
        payload = export_run(_bench().library, run_id)
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc
    return Response(
        payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{run_id}.zip"'},
    )


@router.get("/compare", response_model=RunComparison)
def compare(left: str, right: str) -> RunComparison:
    """Say how two runs differ."""

    library = _bench().library
    try:
        return compare_runs(load_record(library, left), load_record(library, right))
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


@router.get("/evidence/{digest}", response_model=EvidenceResponse)
def get_evidence(digest: str) -> EvidenceResponse:
    """Return one collected array. Arrays are never sent unless asked for."""

    try:
        payload = _bench().library.read_evidence(digest)
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc
    return EvidenceResponse(sha256=digest, values=decode_array(payload, "float64"))


@router.post("/sessions", status_code=201, response_model=SessionResponse)
async def open_session(request: OpenSessionRequest) -> SessionResponse:
    """Keep an experiment resident on a worker and start playing."""

    bench = _bench()
    try:
        bundle, _ = await _resolve(request, bench)
        session_id = bench.open_session(bundle, request.worker)
        return _session_response(bench, session_id)
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


def _session_response(bench: Bench, session_id: str) -> SessionResponse:
    session = bench.library.session(session_id)
    bundle = bench.library.bundle(session.experiment_digest)
    return SessionResponse(
        session=session,
        experiment=describe_experiment(bundle, _tokens(bench, bundle)),
        steps=bench.steps(session_id),
    )


@router.get("/sessions/{session_id}", response_model=SessionResponse)
def get_session(session_id: str) -> SessionResponse:
    """Return a session and everything done in it."""

    try:
        return _session_response(_bench(), session_id)
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


@router.post("/sessions/{session_id}/steps", response_model=StepRecord)
def take_step(session_id: str, request: StepRequest) -> StepRecord:
    """Apply one action. The browser and any other controller use this same endpoint."""

    try:
        return _bench().step(
            session_id,
            request.case,
            request.settings,
            actor=request.actor,
            condition=request.condition,
            seed=request.seed,
        )
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc


class NDJSONResponse(JSONResponse):
    """Describe a stream of JSON lines to API readers."""

    media_type = "application/x-ndjson"


@router.post(
    "/sessions/{session_id}/search",
    response_class=NDJSONResponse,
    responses={200: {"model": StepRecord, "description": "One recorded step per line."}},
)
def search(session_id: str, request: SearchRequest) -> StreamingResponse:
    """Let a simple search act, streaming each step as it happens."""

    bench = _bench()
    steps = bench.search(session_id, request)
    try:
        first = next(steps, None)
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc

    def lines() -> Iterator[bytes]:
        if first is not None:
            yield (json.dumps(first.model_dump(mode="json")) + "\n").encode()
        for record in steps:
            yield (json.dumps(record.model_dump(mode="json")) + "\n").encode()

    return StreamingResponse(
        lines(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/sessions/{session_id}/replay", response_model=ReplayResponse)
def replay(session_id: str) -> ReplayResponse:
    """Do a recorded session again and check that the results are the same."""

    try:
        steps = _bench().replay(session_id)
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc
    return ReplayResponse(steps=steps, identical=all(step.identical for step in steps))


@router.post("/evaluate", response_model=Evaluation)
def evaluate(request: Annotated[EvaluateRequest, ...]) -> Evaluation:
    """Open the held-out cases for one frozen setting."""

    bench = _bench()
    try:
        bundle = bench.library.bundle(request.experiment_digest)
        return bench.evaluate(bundle, request.worker, request.settings, parent=request.parent)
    except DOMAIN_ERRORS as exc:
        raise _refuse(exc) from exc
