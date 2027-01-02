"""Check any worker against the protocol, using nothing but the protocol."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Literal

from ..engine import GraphEngine
from ..models import GraphSpec
from .bundle import ExperimentBundle, assemble
from .canonical import sha256_hex
from .evidence import evidence_sizes
from .inspection import inspect_graph
from .inventory import WorkerError, WorkerInventory, WorkerTransport
from .schema import ModelDescriptor, Receipt, plain
from .verification import judge
from .worker import measurement_key

TARGET = "Mira played the bass."
SOURCE = "Mira caught the bass."
HELD_TARGET = "Jonas played the bass."
HELD_SOURCE = "Jonas caught the bass."


@dataclass(frozen=True)
class Finding:
    """One guarantee and whether the worker kept it."""

    name: str
    status: Literal["passed", "failed", "skipped"]
    detail: str = ""


class _Failure(Exception):
    """The worker broke the guarantee being checked."""


class _Skip(Exception):
    """The worker does not offer what this check needs."""


def _need(condition: bool, message: str) -> None:
    if not condition:
        raise _Failure(message)


def _difference(left: dict[str, float], right: dict[str, float]) -> float:
    return max((abs(value - right[name]) for name, value in left.items()), default=0.0)


def _graph(model: ModelDescriptor) -> GraphSpec:
    """Draw a small experiment from whatever the model offers."""

    editable = next((site for site in model.sites if len(site.passes) > 1), model.sites[0])
    visits = f"L{editable.layer_index}P{editable.passes[0]}"
    if len(editable.passes) > 1:
        visits += f", L{editable.layer_index}P{editable.passes[1]}"
    point = editable.points[0]
    last_only = editable.positions == "last_input_token"
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    def node(name: str, kind: str, **config: Any) -> None:
        nodes.append({"id": name, "kind": kind, "config": config})

    def wire(*pairs: str) -> None:
        for pair in pairs:
            source, target = pair.split(" ")
            first, out = source.split(".")
            second, into = target.split(".")
            edges.append(
                {
                    "id": f"e{len(edges)}",
                    "source": first,
                    "source_port": out,
                    "target": second,
                    "target_port": into,
                }
            )

    node("model", "checkpoint", model=model.ref)
    for name, target, source, split in (
        ("search", TARGET, SOURCE, "search"),
        ("held", HELD_TARGET, HELD_SOURCE, "held_out"),
    ):
        node(f"{name}-t", "text_input", text=target)
        node(f"{name}-s", "text_input", text=source)
        node(name, "freeze_cases", split=split)
        wire(
            f"{name}-t.text {name}.target",
            f"{name}-s.text {name}.source",
            f"model.checkpoint {name}.checkpoint",
            f"{name}.cases experiment.cases",
        )
    node(
        "site",
        "activation_site",
        token="last" if last_only else "match",
        match="bass",
        visits=visits,
        point=point,
    )
    node("edit", "edit_activation", values="0, 0.5, 1")
    node("a", "outcome_group", words="guitar\ndrums")
    node("b", "outcome_group", words="trout\nsalmon")
    node("goal", "compare_outcomes", goal="match_source")
    node("price", "penalty", quantity="unrelated_drift", weight=0.1)
    node("objective", "objective")
    node("watch", "observe_activation")
    node("experiment", "experiment", random_draws=1, retention="vectors")
    wire(
        "search.cases site.cases",
        "site.site edit.site",
        "site.site watch.site",
        "model.checkpoint a.checkpoint",
        "model.checkpoint b.checkpoint",
        "a.outcome goal.a",
        "b.outcome goal.b",
        "goal.criterion objective.criteria",
        "price.criterion objective.criteria",
        "edit.edit experiment.edits",
        "objective.objective experiment.objective",
        "watch.measurement experiment.measurements",
    )
    return GraphSpec.model_validate({"nodes": nodes, "edges": edges})


class _Session:
    """State shared by the checks on one model."""

    def __init__(self, worker: WorkerTransport, model: ModelDescriptor) -> None:
        self.worker = worker
        self.model = model
        self.bundle: ExperimentBundle | None = None
        self.receipts: dict[str, Receipt] = {}

    @property
    def ready(self) -> ExperimentBundle:
        if self.bundle is None:
            raise _Skip("The worker never accepted the experiment.")
        return self.bundle

    def refused(self, code: str, message: dict[str, Any]) -> None:
        """Insist on one particular refusal."""

        try:
            self.worker.request(message)
        except WorkerError as exc:
            _need(exc.code == code, f"Expected {code!r}, got {exc.code!r}: {exc}")
            return
        raise _Failure(f"The worker accepted a request it should refuse as {code!r}.")

    def execute(self, run_id: str, keys: list[str]) -> dict[str, Receipt]:
        found = {}
        for reply in self.worker.stream(
            {
                "type": "execute",
                "run_id": run_id,
                "experiment_digest": self.ready.digest,
                "trial_keys": keys,
                "attempt_id": "conformance",
            }
        ):
            if reply.type == "trial_committed":
                found[reply.receipt.trial_key] = reply.receipt
        return found


def _tokenizer(session: _Session) -> str:
    texts = [TARGET, " leading and trailing ", "line\nbreak", "naïve — 東京"]
    pieces = session.worker.request(
        {"type": "tokenize", "model": session.model.ref, "texts": texts}
    ).pieces
    for text, found in zip(texts, pieces, strict=True):
        _need(bool(found), f"{text!r} produced no tokens.")
        _need(all(piece.start <= piece.end for piece in found), "A token ends before it starts.")
        covered = {index for piece in found for index in range(piece.start, piece.end)}
        _need(covered >= set(range(len(text))), f"Part of {text!r} belongs to no token.")
        _need(
            max(piece.id for piece in found) < session.model.vocabulary_size,
            "A token ID is outside the vocabulary.",
        )
    return f"{len(texts)} texts, nothing lost"


def _tampering(session: _Session) -> str:
    bundle = session.bundle
    assert bundle is not None
    for path, payload in bundle.files.items():
        if path != "manifest.json":
            session.worker.request(
                {
                    "type": "stage",
                    "sha256": sha256_hex(payload),
                    "data_base64": base64.b64encode(payload).decode(),
                }
            )
    manifest = json.loads(bundle.files["manifest.json"])
    session.refused(
        "invalid_bundle",
        {"type": "prepare", "manifest": {**manifest, "question_digest": "0" * 64}},
    )
    session.refused("digest_mismatch", {"type": "stage", "sha256": "0" * 64, "data_base64": "aGk="})
    return "a changed manifest and a mislabeled file were refused"


def _prepare(session: _Session) -> str:
    bundle = session.ready
    request = {"type": "prepare", "manifest": plain(bundle.manifest)}
    reply = session.worker.request(request)
    for path, payload in bundle.files.items():
        if sha256_hex(payload) in reply.missing:
            session.worker.request(
                {
                    "type": "stage",
                    "sha256": sha256_hex(payload),
                    "data_base64": base64.b64encode(payload).decode(),
                }
            )
            _need(path != "manifest.json", "The worker asked for the manifest it was given.")
    reply = session.worker.request(request)
    _need(reply.ready and reply.experiment_digest == bundle.digest, "It did not become ready.")
    return f"ready with {', '.join(f'{k} {v}' for k, v in sorted(reply.effective.items()))}"


def _trials(session: _Session) -> str:
    bundle = session.ready
    session.receipts = session.execute("conformance-1", list(bundle.trial_by_key))
    for key, trial in bundle.trial_by_key.items():
        receipt = session.receipts.get(key)
        _need(receipt is not None, f"Trial {trial.index} has no receipt.")
        assert receipt is not None
        _need(receipt.status == "completed", f"Trial {trial.index}: {receipt.error}")
        _need(receipt.trial == trial, f"Trial {trial.index} came back as a different trial.")
        verdict = judge(bundle, receipt)
        _need(verdict.status == "verified", f"Trial {trial.index}: {' '.join(verdict.reasons)}")
        _need(
            receipt.measurement_key == measurement_key(bundle, trial),
            f"Trial {trial.index}'s measurement key does not follow the published recipe.",
        )
        _need(
            {item.name: item.bytes for item in receipt.evidence}
            == evidence_sizes(bundle.plan, trial),
            f"Trial {trial.index} did not return exactly the arrays it was asked to keep.",
        )
    return f"{len(session.receipts)} trials, every reward recomputed"


def _stopping(session: _Session) -> str:
    """Check that status answers mid-run and that a cancel covers only what came before it."""

    keys = list(session.ready.trial_by_key)
    request = {
        "type": "execute",
        "run_id": "conformance-stop",
        "experiment_digest": session.ready.digest,
        "trial_keys": keys,
        "attempt_id": "conformance",
    }
    ending, heard = None, None
    for reply in session.worker.stream(request):
        if reply.type == "trial_started" and heard is None:
            about = {"run_id": "conformance-stop"}
            status = session.worker.request({"type": "status", **about})
            _need(status.known, "Status does not know a run that is under way.")
            heard = session.worker.request({"type": "cancel", **about})
        if reply.type == "executed":
            ending = reply
    _need(ending is not None, "The run never reported that it had ended.")
    assert ending is not None and heard is not None
    if heard.pending:
        _need(ending.cancelled, "A cancel was heard and never took effect.")
    idle = session.worker.request({"type": "cancel", "run_id": "conformance-stop"})
    _need(not idle.pending, "A cancel with nothing to stop says something is pending.")
    rest = session.execute("conformance-stop", keys)
    _need(set(rest) == set(keys), "An old cancel stopped work that was asked for later.")
    return f"stopped after {ending.committed} of {len(keys)}, then finished"


def _unsupported(session: _Session) -> str:
    """Ask for a point the model does not have."""

    bundle = session.ready
    sites = [site.model_copy(update={"point": "no_such_point"}) for site in bundle.plan.sites]
    strange = assemble(
        bundle.plan.model_copy(update={"sites": sites}),
        bundle.cases,
        bundle.trials,
        {},
        bundle.manifest.annotations,
    )
    for path, payload in strange.files.items():
        if path != "manifest.json":
            session.worker.request(
                {
                    "type": "stage",
                    "sha256": sha256_hex(payload),
                    "data_base64": base64.b64encode(payload).decode(),
                }
            )
    session.refused("incompatible", {"type": "prepare", "manifest": plain(strange.manifest)})
    return "an unknown point in a layer was refused before anything ran"


def _controls(session: _Session) -> str:
    tolerance = session.ready.plan.numerics.control_tolerance
    checked, moved = 0, 0.0
    for receipt in session.receipts.values():
        trial, measured = receipt.trial, receipt.measurements
        assert measured is not None
        still = trial.condition in {"untouched", "self_patch"} or (
            trial.condition == "edit" and not any(item.value for item in trial.settings.values())
        )
        if still:
            checked += 1
            condition = trial.condition.replace("_", "-")
            worst = _difference(measured.before.outcomes, measured.after.outcomes)
            _need(worst <= tolerance, f"A {condition} moved a score by {worst:.3g}.")
            spill = max(
                (measured.quantities.get(name, 0.0) for name in ("total_drift", "unrelated_drift")),
            )
            _need(
                spill <= tolerance,
                f"A {condition} disturbed the rest of the vocabulary by {spill:.3g}.",
            )
        else:
            moved = max(moved, measured.quantities["edit_norm"])
    _need(checked > 0, "No control trials came back.")
    _need(moved > 0, "No edit changed any activation.")
    return f"{checked} conditions left the model alone, and real edits did not"


def _order(session: _Session) -> str:
    again = session.execute("conformance-2", list(reversed(list(session.ready.trial_by_key))))
    worst = 0.0
    for key, receipt in session.receipts.items():
        first, second = receipt.measurements, again[key].measurements
        assert first is not None and second is not None
        worst = max(
            worst,
            _difference(first.before.outcomes, second.before.outcomes),
            _difference(first.after.outcomes, second.after.outcomes),
            _difference(first.quantities, second.quantities),
        )
    _need(
        worst <= session.ready.plan.numerics.control_tolerance,
        f"Running trials in reverse changed a score by {worst:.3g}. Something leaks between them.",
    )
    same = all(
        again[key].result_sha256 == item.result_sha256 for key, item in session.receipts.items()
    )
    return "bit-identical in reverse order" if same else f"equal to within {worst:.2g}"


def _repeat(session: _Session) -> str:
    again = session.execute("conformance-1", list(session.ready.trial_by_key))
    _need(again == session.receipts, "Repeating a request did not return the stored receipts.")
    status = session.worker.request({"type": "status", "run_id": "conformance-1"})
    _need(
        status.known and set(status.committed) == set(session.receipts),
        "Status does not list the committed trials.",
    )
    unknown = session.worker.request({"type": "status", "run_id": "never-started"})
    _need(not unknown.known, "The worker claims to know a run that never started.")
    return "repeated requests return the same receipts"


def _evidence(session: _Session) -> str:
    references = {
        item.sha256: item for receipt in session.receipts.values() for item in receipt.evidence
    }
    _need(bool(references), "The experiment asked for arrays and got none.")
    for digest in list(references)[:8]:
        reply = session.worker.request({"type": "fetch", "sha256": digest})
        _need(
            sha256_hex(base64.b64decode(reply.data_base64)) == digest,
            "An array does not match its digest.",
        )
    return f"{len(references)} arrays kept, {min(8, len(references))} checked"


def _live(session: _Session) -> str:
    bundle = session.ready
    worker = session.worker
    worker.request(
        {
            "type": "open_session",
            "session_id": "conformance",
            "experiment_digest": bundle.digest,
            "mode": "play",
        }
    )
    receipt = next(
        item
        for item in session.receipts.values()
        if item.trial.condition == "edit"
        and any(setting.value for setting in item.trial.settings.values())
    )
    settings = {name: plain(item) for name, item in receipt.trial.settings.items()}
    step = {"type": "step", "session_id": "conformance", "settings": settings}
    seen = worker.request({**step, "update": 3, "case": receipt.trial.case})
    assert receipt.measurements is not None
    worst = max(
        abs(seen.measurements.after.outcomes[name] - value)
        for name, value in receipt.measurements.after.outcomes.items()
    )
    _need(
        worst <= bundle.plan.numerics.control_tolerance,
        f"A live action differs from the same trial by {worst:.3g}.",
    )
    session.refused("stale_update", {**step, "update": 2, "case": receipt.trial.case})
    held = next(case.id for case in bundle.cases if case.split == "held_out")
    session.refused("sealed_case", {**step, "update": 4, "case": held})
    wild = {name: {**item, "value": 1e6} for name, item in settings.items()}
    session.refused(
        "action_out_of_bounds",
        {**step, "update": 5, "case": receipt.trial.case, "settings": wild},
    )
    worker.request({"type": "close_session", "session_id": "conformance"})
    session.refused("no_session", {**step, "update": 6, "case": receipt.trial.case})
    return "live actions match trials, and limits hold"


CHECKS: list[tuple[str, Callable[[_Session], str]]] = [
    ("Tokenizer loses nothing", _tokenizer),
    ("Tampered payloads are refused", _tampering),
    ("A good payload is accepted", _prepare),
    ("Every trial returns a sound receipt", _trials),
    ("A point it lacks is refused", _unsupported),
    ("Stopping is honest", _stopping),
    ("Controls leave the model alone", _controls),
    ("Trials do not affect each other", _order),
    ("Repeated requests are safe", _repeat),
    ("Arrays match their digests", _evidence),
    ("Live play follows the same rules", _live),
]


async def check_worker(worker: WorkerTransport) -> Iterator[Finding]:
    """Run every check against every model a worker offers."""

    inventory = WorkerInventory([worker])
    description = inventory.describe(worker.name)
    findings = []
    for model in description.models:
        prefix = f"{model.ref}: " if len(description.models) > 1 else ""
        session = _Session(worker, model)
        engine = GraphEngine(worker_inventory=inventory)
        response, compiled = await inspect_graph(_graph(model), engine)
        result = compiled.get("experiment")
        if result is None or result.bundle is None:
            reasons = [item.message for item in response.nodes.values() if item.status == "error"]
            findings.append(
                Finding(f"{prefix}An experiment compiles", "failed", "; ".join(reasons))
            )
            continue
        session.bundle = result.bundle
        for name, check in CHECKS:
            try:
                findings.append(Finding(prefix + name, "passed", check(session)))
            except _Skip as exc:
                findings.append(Finding(prefix + name, "skipped", str(exc)))
            except (_Failure, WorkerError, KeyError, StopIteration) as exc:
                findings.append(Finding(prefix + name, "failed", str(exc)))
    return iter(findings)
