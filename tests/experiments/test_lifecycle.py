"""From a graph to results: worker protocol, interruption, live play, archives and HTTP."""

from __future__ import annotations

import base64
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from glitchlab.experiments import inventory
from glitchlab.experiments.bench import Bench, SearchRequest, get_bench
from glitchlab.experiments.canonical import sha256_hex
from glitchlab.experiments.inventory import (
    LocalTransport,
    ProcessTransport,
    WorkerError,
    WorkerInventory,
    WorkerUnreachableError,
)
from glitchlab.experiments.library import ExperimentLibrary
from glitchlab.experiments.results import (
    compare_runs,
    export_run,
    import_run,
    load_record,
    read_results,
    read_run_archive,
)
from glitchlab.experiments.schema import ParameterSetting
from glitchlab.experiments.toy_engine import ToyEngine
from glitchlab.experiments.worker import WorkerService

from .conftest import add_held_out, bass_graph


def test_concurrent_first_requests_share_one_bench(tmp_path, monkeypatch):
    monkeypatch.setenv("GLITCHLAB_STATE_DIR", str(tmp_path))
    start = threading.Barrier(8)

    def first_request():
        start.wait(timeout=10)
        return get_bench(tmp_path)

    with ThreadPoolExecutor(max_workers=start.parties) as pool:
        requests = [pool.submit(first_request) for _ in range(start.parties)]
        benches = [request.result() for request in requests]
    assert all(bench is benches[0] for bench in benches)


def test_concurrent_first_requests_share_one_inventory():
    """A second inventory would start a second copy of every worker process."""

    inventory._shared_inventory.cache_clear()
    start = threading.Barrier(8)

    def first_request(_):
        start.wait(timeout=10)
        return inventory.get_inventory()

    with ThreadPoolExecutor(max_workers=start.parties) as pool:
        found = list(pool.map(first_request, range(start.parties)))
    assert all(item is found[0] for item in found)


class CuttableTransport(LocalTransport):
    """A connection that drops after a set number of replies to one execute request."""

    def __init__(self, name: str, service: WorkerService) -> None:
        super().__init__(name, service)
        self.cut_after: int | None = None
        self.executed: list[str] = []

    def stream(self, message):
        if message["type"] == "execute":
            self.executed.extend(message["trial_keys"])
        for count, reply in enumerate(super().stream(message)):
            if message["type"] == "execute" and count == self.cut_after:
                raise WorkerUnreachableError("The cable was pulled.")
            yield reply


@pytest.fixture
def worker() -> CuttableTransport:
    return CuttableTransport("first", WorkerService(ToyEngine()))


@pytest.fixture
def bench(tmp_path: Path, worker) -> Bench:
    return Bench(ExperimentLibrary(tmp_path / "library"), WorkerInventory([worker]))


def finish(bench: Bench, run_id: str):
    bench.wait(run_id, timeout=30)
    return bench.library.run(run_id)


def settings_of(bundle, value: float) -> dict[str, ParameterSetting]:
    return {
        item.id: ParameterSetting(value=value, sites=item.sites[:1])
        for item in bundle.plan.parameters
    }


def test_a_run_goes_from_graph_to_results(bass, compile_bundle, bench) -> None:
    bundle = compile_bundle(bass)
    run = finish(bench, bench.start(bundle, "first"))
    assert (run.status, run.committed, run.failed, run.simulated) == ("completed", 5, 0, True)

    results = read_results(load_record(bench.library, run.id))
    assert all(check.ok for check in results.controls)
    assert next(iter(results.settings[0].settings.values())).value == 1
    assert any("simulated" in remark for remark in results.remarks)
    assert any("one case" in remark for remark in results.remarks)


def test_a_cut_connection_resumes_without_repeating_work(
    bass, compile_bundle, bench, worker
) -> None:
    bundle = compile_bundle(bass)
    # accepted, started, committed, started, [cut before the second receipt arrives]
    worker.cut_after = 4
    run_id = bench.start(bundle, "first")
    run = finish(bench, run_id)
    assert (run.status, run.committed) == ("interrupted", 1)
    assert "cable" in run.message

    worker.cut_after = None
    worker.executed.clear()
    bench.resume(run_id)
    run = finish(bench, run_id)
    assert (run.status, run.committed) == ("completed", 5)
    assert len(worker.executed) == 3, "the finished trial whose receipt was lost is recovered"
    assert "recovered" in {event.type for event in bench.library.events(run_id)}


def test_resuming_on_a_restarted_worker_gives_identical_results(
    bass, compile_bundle, tmp_path
) -> None:
    bundle = compile_bundle(bass)
    inventory = WorkerInventory([CuttableTransport("first", WorkerService(ToyEngine()))])
    bench = Bench(ExperimentLibrary(tmp_path / "a"), inventory)
    whole = finish(bench, bench.start(bundle, "first"))

    inventory.transports["first"].cut_after = 5
    partial = bench.start(bundle, "first")
    finish(bench, partial)
    inventory.transports["first"] = CuttableTransport("first", WorkerService(ToyEngine()))
    bench.resume(partial)
    assert finish(bench, partial).status == "completed"
    digests = [
        [receipt.result_sha256 for receipt in bench.library.receipts(run_id)]
        for run_id in (whole.id, partial)
    ]
    assert digests[0] == digests[1]


def test_stopping_keeps_finished_trials(bass, compile_bundle, tmp_path) -> None:
    bass.config("site")["visits"] = "all"
    bundle = compile_bundle(bass)
    service = WorkerService(ToyEngine(latency_ms=4))
    bench = Bench(
        ExperimentLibrary(tmp_path / "library"), WorkerInventory([LocalTransport("first", service)])
    )
    run_id = bench.start(bundle, "first")
    while bench.library.run(run_id).committed < 2:
        time.sleep(0.005)
    bench.stop(run_id)
    run = finish(bench, run_id)
    assert run.status == "stopped"
    assert 2 <= run.committed < run.trials
    with pytest.raises(ValueError, match="already"):
        bench.resume(run_id)
        bench.resume(run_id)


def test_a_crashed_process_leaves_an_interrupted_run(bass, compile_bundle, tmp_path) -> None:
    library = ExperimentLibrary(tmp_path)
    bundle = compile_bundle(bass)
    library.add_bundle(bundle)
    run_id = library.create_run(bundle, worker="first", worker_description={"simulated": True})
    assert ExperimentLibrary(tmp_path).run(run_id).status == "interrupted"


def test_disagreeing_results_are_kept_and_reported(bass, compile_bundle, bench) -> None:
    bundle = compile_bundle(bass)
    run = finish(bench, bench.start(bundle, "first"))
    receipt = bench.library.receipts(run.id)[0]
    assert bench.library.commit(receipt) == "duplicate"
    assert bench.library.commit(receipt.model_copy(update={"result_sha256": "0" * 64})) == (
        "conflict"
    )
    run = bench.library.run(run.id)
    assert run.conflicts == 1
    assert bench.library.receipts(run.id)[0] == receipt
    remarks = read_results(load_record(bench.library, run.id)).remarks
    assert any("already had one" in remark for remark in remarks)


# --- the worker protects itself --------------------------------------------------------


def ask(worker, **message):
    with pytest.raises(WorkerError) as caught:
        worker.request(message)
    return caught.value.code


def test_the_worker_refuses_what_it_should(bass, compile_bundle, bench, worker) -> None:
    add_held_out(bass, "Lena played the bass.", "Lena caught the bass.")
    bundle = compile_bundle(bass)
    key = next(iter(bundle.trial_by_key))
    run = {"run_id": "r", "experiment_digest": bundle.digest, "attempt_id": "a"}
    assert ask(worker, type="execute", trial_keys=[key], **run) == "not_prepared"
    assert ask(worker, type="dance") == "invalid_request"
    assert ask(worker, type="stage", sha256="0" * 64, data_base64="aGk=") == "digest_mismatch"
    assert ask(worker, type="fetch", sha256="0" * 64) == "not_held"

    session = bench.open_session(bundle, "first")
    held = next(case.id for case in bundle.cases if case.split == "held_out")
    search = next(case.id for case in bundle.cases if case.split == "search")
    good = {name: item.model_dump() for name, item in settings_of(bundle, 0.5).items()}
    step = {"type": "step", "session_id": session, "settings": good}
    assert ask(worker, type="execute", trial_keys=["0" * 64], **run) == "unknown_trial"
    assert ask(worker, **{**step, "update": 1, "case": held}) == "sealed_case"
    too_far = {name: {**item, "value": 3} for name, item in good.items()}
    assert (
        ask(worker, **{**step, "update": 2, "case": search, "settings": too_far})
        == "action_out_of_bounds"
    )
    worker.request({**step, "update": 5, "case": search})
    assert ask(worker, **{**step, "update": 4, "case": search}) == "stale_update"


def test_a_worker_verifies_the_bundle_itself(bass, compile_bundle, worker) -> None:
    bundle = compile_bundle(bass)
    manifest = json.loads(bundle.files["manifest.json"])
    manifest["question_digest"] = "0" * 64
    for entry in manifest["files"]:
        payload = bundle.files[entry["path"]]
        worker.request(
            {
                "type": "stage",
                "sha256": sha256_hex(payload),
                "data_base64": base64.b64encode(payload).decode(),
            }
        )
    assert ask(worker, type="prepare", manifest=manifest) == "invalid_bundle"


def test_a_separate_process_gives_the_same_bits(bass, compile_bundle, tmp_path) -> None:
    bass.config("experiment")["retention"] = "vectors"
    bundle = compile_bundle(bass)
    process = ProcessTransport("remote", [sys.executable, "-m", "glitchlab.experiments.worker"])
    local = LocalTransport("local", WorkerService(ToyEngine()))
    bench = Bench(ExperimentLibrary(tmp_path), WorkerInventory([process, local]))
    try:
        runs = [finish(bench, bench.start(bundle, name)) for name in ("remote", "local")]
        assert [run.status for run in runs] == ["completed", "completed"]
        loaded = [load_record(bench.library, run.id) for run in runs]
        comparison = compare_runs(*loaded)
        assert comparison.same_experiment
        assert len(comparison.matched) == 5
        assert all(item.identical for item in comparison.matched)
        for receipt in loaded[0].receipts:
            assert all(bench.library.has_evidence(item.sha256) for item in receipt.evidence)
    finally:
        process.close()


def test_a_killed_process_interrupts_and_can_be_resumed(bass, compile_bundle, tmp_path) -> None:
    bass.config("site")["visits"] = "all"
    bundle = compile_bundle(bass)
    process = ProcessTransport("remote", [sys.executable, "-m", "glitchlab.experiments.worker"])
    bench = Bench(ExperimentLibrary(tmp_path), WorkerInventory([process]))
    try:
        run_id = bench.start(bundle, "remote")
        while bench.library.run(run_id).committed < 3:
            time.sleep(0.002)
        process._process.kill()
        run = finish(bench, run_id)
        assert run.status == "interrupted", run
        bench.resume(run_id)
        run = finish(bench, run_id)
        assert (run.status, run.committed, run.conflicts) == ("completed", 49, 0)
    finally:
        process.close()


def test_a_worker_replaced_between_requests_interrupts_and_can_be_resumed(
    bass, compile_bundle, tmp_path
) -> None:
    """A process can die while nothing is waiting on it, and its successor knows nothing."""

    bundle = compile_bundle(bass)

    class Replaced(LocalTransport):
        replace = True

        def stream(self, message):
            if message["type"] == "execute" and self.replace:
                self.replace = False
                self.service = WorkerService(ToyEngine())
            return super().stream(message)

    worker = Replaced("first", WorkerService(ToyEngine()))
    bench = Bench(ExperimentLibrary(tmp_path), WorkerInventory([worker]))
    run_id = bench.start(bundle, "first")
    run = finish(bench, run_id)
    assert (run.status, run.committed) == ("interrupted", 0), run
    bench.resume(run_id)
    run = finish(bench, run_id)
    assert (run.status, run.committed) == ("completed", len(bundle.trials))


def test_arrays_lost_with_their_worker_are_reported(bass, compile_bundle, tmp_path) -> None:
    """The receipt is safe, but nobody may think that its arrays are too."""

    bass.config("experiment")["retention"] = "vectors"
    bundle = compile_bundle(bass)

    class Dying(LocalTransport):
        alive = True

        def stream(self, message):
            if message["type"] == "fetch" and self.alive:
                self.alive = False
                raise WorkerUnreachableError("The worker stopped.")
            return super().stream(message)

    worker = Dying("first", WorkerService(ToyEngine()))
    bench = Bench(ExperimentLibrary(tmp_path), WorkerInventory([worker]))
    run_id = bench.start(bundle, "first")
    run = finish(bench, run_id)
    # The untouched trial keeps no arrays, so the next one is the first to lose any.
    first = bench.library.receipt(run_id, 1)
    lost = [item for item in first.evidence if not bench.library.has_evidence(item.sha256)]
    assert (run.status, run.committed) == ("interrupted", 2), run
    assert lost and run.evidence_missing == len(lost)
    bench.resume(run_id)
    run = finish(bench, run_id)
    assert (run.status, run.committed) == ("completed", len(bundle.trials))
    assert run.evidence_missing == len(lost)


# --- live play -------------------------------------------------------------------------


def test_people_searches_and_replays_share_one_action_path(bass, compile_bundle, bench) -> None:
    bass.config("site")["visits"] = "L2-4P1-3"
    bundle = compile_bundle(bass)
    session = bench.open_session(bundle, "first")
    case = bundle.cases[0].id
    first = bench.step(session, case, settings_of(bundle, 0.5))
    refused = bench.step(session, case, settings_of(bundle, 4))
    assert first.observation is not None
    assert refused.observation is None and "outside" in refused.error

    steps = list(
        bench.search(
            session, SearchRequest(case=case, settings=settings_of(bundle, 0.25), steps=30)
        )
    )
    rewards = [step.observation.score.reward for step in steps]
    assert max(rewards) > rewards[0]
    assert {step.actor for step in steps} == {"search:climb"}
    assert len(bench.steps(session)) == 2 + len(steps)
    assert all(check.identical for check in bench.replay(session))


def test_a_search_repeats_with_its_seed(bass, compile_bundle, bench) -> None:
    bundle = compile_bundle(bass)
    request = SearchRequest(
        method="random", case=bundle.cases[0].id, settings=settings_of(bundle, 0), steps=6
    )
    runs = [
        [step.action for step in bench.search(bench.open_session(bundle, "first"), request)]
        for _ in range(2)
    ]
    assert runs[0] == runs[1]


def test_play_survives_a_worker_restart(bass, compile_bundle, bench, worker) -> None:
    bundle = compile_bundle(bass)
    session = bench.open_session(bundle, "first")
    case = bundle.cases[0].id
    before = bench.step(session, case, settings_of(bundle, 0.5))
    worker.service = WorkerService(ToyEngine())
    after = bench.step(session, case, settings_of(bundle, 0.5))
    assert before.observation.result_sha256 == after.observation.result_sha256


def test_steps_from_two_hands_are_put_in_order(bass, compile_bundle, bench) -> None:
    bundle = compile_bundle(bass)
    session = bench.open_session(bundle, "first")
    case = bundle.cases[0].id

    def play() -> None:
        for _ in range(10):
            bench.step(session, case, settings_of(bundle, 0.5))

    hands = [threading.Thread(target=play) for _ in range(3)]
    for hand in hands:
        hand.start()
    for hand in hands:
        hand.join()
    steps = bench.steps(session)
    assert [step.step for step in steps] == list(range(1, 31))
    assert all(step.error is None for step in steps)


def test_held_out_evaluation_is_frozen_controlled_and_counted(bass, compile_bundle, bench) -> None:
    add_held_out(bass, "Lena played the bass.", "Lena caught the bass.")
    bundle = compile_bundle(bass)
    first = bench.evaluate(bundle, "first", settings_of(bundle, 1))
    assert len(first.cases) == 1
    assert first.cases[0].observation.score.reward > first.cases[0].random_reward
    assert first.times_opened == 1

    # A different way of searching the same question still counts as another look.
    bass.config("experiment")["strategy"] = "random"
    again = bench.evaluate(compile_bundle(bass), "first", settings_of(bundle, 1))
    assert again.times_opened == 2


# --- archives and comparison -----------------------------------------------------------


def test_an_exported_run_reads_back_elsewhere(bass, compile_bundle, bench, tmp_path) -> None:
    bass.config("experiment")["retention"] = "vectors"
    bundle = compile_bundle(bass)
    graph = bass.spec().model_dump(mode="json")
    run = finish(bench, bench.start(bundle, "first", graph=graph, graph_digest="g"))
    payload = export_run(bench.library, run.id)
    archive = read_run_archive(payload)
    elsewhere = ExperimentLibrary(tmp_path / "elsewhere")
    assert import_run(elsewhere, archive) == run.id
    assert import_run(elsewhere, archive) == run.id
    assert elsewhere.receipts(run.id) == bench.library.receipts(run.id)
    assert elsewhere.run_source(run.id)["graph"] == graph
    copied = elsewhere.run(run.id)
    assert (copied.status, copied.committed, copied.simulated) == ("completed", 5, True)

    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(payload)) as stored:
        report = stored.read("report.html").decode()
        names = stored.namelist()
    assert "Simulated." in report and "<script" not in report
    assert any(name.startswith("evidence/") for name in names)


def test_a_tampered_run_is_refused(bass, compile_bundle, bench) -> None:
    import io
    import zipfile

    bundle = compile_bundle(bass)
    run = finish(bench, bench.start(bundle, "first"))
    source = zipfile.ZipFile(io.BytesIO(export_run(bench.library, run.id)))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name == "receipts.jsonl":
                data = data.replace(b'"reward":0', b'"reward":9')
            target.writestr(name, data)
    with pytest.raises(ValueError, match=r"receipts.jsonl is missing or changed"):
        read_run_archive(buffer.getvalue())


def test_comparison_names_what_changed(bass, compile_bundle, bench) -> None:
    first = compile_bundle(bass)
    bass.config("price")["weight"] = 2
    bass.config("edit")["values"] = "0, 1"
    second = compile_bundle(bass)
    loaded = []
    for bundle in (first, second):
        run = finish(bench, bench.start(bundle, "first"))
        loaded.append(load_record(bench.library, run.id))
    comparison = compare_runs(*loaded)
    assert {item.aspect for item in comparison.differences} == {"Objective", "Strengths"}
    assert not comparison.same_question
    assert (len(comparison.matched), comparison.unmatched_left) == (4, 1)
    assert comparison.largest_difference == 0
    assert any("different objectives" in remark for remark in comparison.remarks)


# --- over HTTP -------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("GLITCHLAB_WORKSPACE", str(tmp_path))
    from glitchlab.server import app

    return TestClient(app)


def wait_for(client: TestClient, run_id: str) -> dict:
    for _ in range(500):
        run = client.get(f"/api/experiments/runs/{run_id}").json()["run"]
        if run["status"] not in {"queued", "running"}:
            return run
        time.sleep(0.01)
    raise AssertionError("The run never finished.")


def test_the_whole_lifecycle_over_http(client) -> None:
    builder = bass_graph()
    add_held_out(builder, "Lena played the bass.", "Lena caught the bass.")
    graph = builder.spec().model_dump(mode="json")
    workers = client.get("/api/experiments/workers").json()["workers"]
    assert {worker["name"] for worker in workers} == {"toy-float64", "toy-float32"}

    checked = client.post("/api/experiments/inspect", json={"graph": graph}).json()
    assert checked["experiments"]["experiment"]["ok"]
    compiled = client.post("/api/experiments/compile", json={"graph": graph}).json()
    digest = compiled["report"]["experiment_digest"]
    payload = client.get(f"/api/experiments/bundles/{digest}/archive").content
    assert client.post("/api/experiments/import", content=payload).json() == {
        "kind": "experiment",
        "experiment_digest": digest,
        "run_id": None,
    }

    runs = []
    for worker in ("toy-float64", "toy-float32"):
        started = client.post("/api/experiments/runs", json={"graph": graph, "worker": worker})
        assert started.status_code == 201, started.text
        runs.append(wait_for(client, started.json()["run"]["id"]))
    results = client.get(f"/api/experiments/runs/{runs[0]['id']}/results").json()
    assert results["experiment"]["cases"][0]["target_tokens"] == [
        "Mira",
        " played",
        " the",
        " bass",
        ".",
    ]
    comparison = client.get(
        "/api/experiments/compare", params={"left": runs[0]["id"], "right": runs[1]["id"]}
    ).json()
    assert comparison["same_experiment"]
    assert 0 < comparison["largest_difference"] < 1e-5

    receipt = client.get(f"/api/experiments/runs/{runs[0]['id']}/trials/4").json()["receipt"]
    assert receipt["edits"][0]["layer_index"] == 2
    history = client.get(f"/api/experiments/runs/{runs[0]['id']}/history").json()
    assert history["graph"]["nodes"] == graph["nodes"]

    archive = client.get(f"/api/experiments/runs/{runs[0]['id']}/archive").content
    assert client.post("/api/experiments/import", content=archive).json()["kind"] == "run"

    opened = client.post(
        "/api/experiments/sessions", json={"experiment_digest": digest, "worker": "toy-float64"}
    ).json()
    session = opened["session"]["id"]
    parameter = opened["experiment"]["parameters"][0]
    settings = {parameter["id"]: {"value": 0.5, "sites": parameter["sites"]}}
    case = opened["experiment"]["cases"][0]["id"]
    step = client.post(
        f"/api/experiments/sessions/{session}/steps", json={"case": case, "settings": settings}
    ).json()
    assert step["observation"]["simulated"] is True
    lines = client.post(
        f"/api/experiments/sessions/{session}/search",
        json={"case": case, "settings": settings, "steps": 5},
    ).text.splitlines()
    assert 1 <= len(lines) <= 5
    assert client.post(f"/api/experiments/sessions/{session}/replay").json()["identical"]
    evaluated = client.post(
        "/api/experiments/evaluate",
        json={"worker": "toy-float64", "experiment_digest": digest, "settings": settings},
    ).json()
    assert evaluated["times_opened"] == 1
    listed = client.get("/api/experiments/runs").json()
    assert len(listed["runs"]) == 2
    assert {item["mode"] for item in listed["sessions"]} == {"play", "evaluate"}


def test_http_problems_are_readable(client) -> None:
    graph = bass_graph()
    graph.config("site")["match"] = "trombone"
    body = {"graph": graph.spec().model_dump(mode="json"), "worker": "toy-float64"}
    refused = client.post("/api/experiments/runs", json=body)
    assert refused.status_code == 422
    assert "trombone" in refused.json()["detail"]["message"]
    assert client.get("/api/experiments/runs/nope").status_code == 404
    assert client.get("/api/experiments/evidence/..%2Fledger").status_code == 404
    assert client.post("/api/experiments/import", content=b"junk").status_code == 422


def test_an_experiment_is_an_ordinary_graph_too(client) -> None:
    response = client.post("/api/runs", json={"graph": bass_graph().spec().model_dump(mode="json")})
    assert response.status_code == 200, response.text
    value = response.json()["terminal_outputs"]["experiment"]["experiment"]
    assert value["ok"] and value["trial_count"] == 5


def test_experiment_parts_work_inside_saved_workflows(client) -> None:
    """Fold the objective into a reusable workflow and use it from another graph."""

    builder = bass_graph()
    inside = {"instruments", "fish", "gap", "price", "objective"}
    draft = {
        "name": "Meaning swap",
        "graph": {
            "nodes": [node for node in builder.nodes if node["id"] in inside],
            "edges": [
                edge
                for edge in builder.edges
                if edge["source"] in inside and edge["target"] in inside
            ],
        },
        "inputs": [
            {
                "name": "model",
                "label": "Model",
                "type": "checkpoint",
                "node_id": "instruments",
                "node_port": "checkpoint",
                "required": True,
                "multiple": False,
            },
            {
                "name": "model2",
                "label": "Model for fish",
                "type": "checkpoint",
                "node_id": "fish",
                "node_port": "checkpoint",
                "required": True,
                "multiple": False,
            },
        ],
        "outputs": [
            {
                "name": "objective",
                "label": "Objective",
                "type": "objective",
                "node_id": "objective",
                "node_port": "objective",
            }
        ],
    }
    saved = client.post("/api/workflows", json=draft)
    assert saved.status_code == 201, saved.text
    definition = saved.json()["definitions"][0]
    flat = client.post(
        "/api/experiments/compile", json={"graph": builder.spec().model_dump(mode="json")}
    ).json()

    builder.nodes = [node for node in builder.nodes if node["id"] not in inside]
    builder.edges = [
        edge
        for edge in builder.edges
        if edge["source"] not in inside and edge["target"] not in inside
    ]
    builder.node("swap", definition["kind"])
    builder.wire("model.checkpoint", "swap.model")
    builder.wire("model.checkpoint", "swap.model2")
    builder.wire("swap.objective", "experiment.objective")
    nested = client.post(
        "/api/experiments/compile", json={"graph": builder.spec().model_dump(mode="json")}
    )
    assert nested.status_code == 200, nested.text
    assert nested.json()["report"]["experiment_digest"] == flat["report"]["experiment_digest"]


def test_opening_play_again_and_again_never_fills_the_worker(bass, compile_bundle, bench) -> None:
    bundle = compile_bundle(bass)
    full = settings_of(bundle, 1)
    sessions = [bench.open_session(bundle, "first") for _ in range(12)]
    first = bench.step(sessions[-1], bundle.cases[0].id, full)
    assert first.error is None and first.verdict.status == "verified"
    # The very first session gave up its place. Using it again takes the place back.
    again = bench.step(sessions[0], bundle.cases[0].id, full)
    assert again.error is None
    assert again.observation.result_sha256 == first.observation.result_sha256
    replayed = bench.replay(sessions[-1])
    assert [item.identical for item in replayed] == [True]
