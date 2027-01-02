"""Claims are checked before they count: rewards, evidence limits, identity and history."""

from __future__ import annotations

import io
import json
import threading
import zipfile
from pathlib import Path

import pytest

from glitchlab.experiments.bench import Bench, SearchRequest
from glitchlab.experiments.bundle import BundleError, assemble
from glitchlab.experiments.cli import main
from glitchlab.experiments.evidence import MEGABYTE, array_digest, planned_bytes
from glitchlab.experiments.inventory import LocalTransport, WorkerInventory
from glitchlab.experiments.library import EvidenceLimitError, ExperimentLibrary
from glitchlab.experiments.results import (
    compare_runs,
    export_run,
    import_run,
    load_record,
    read_results,
    read_run_archive,
)
from glitchlab.experiments.runner import TrialRunner
from glitchlab.experiments.schema import ParameterSetting, Receipt, plain
from glitchlab.experiments.toy_engine import ToyEngine
from glitchlab.experiments.verification import judge, result_digest
from glitchlab.experiments.worker import WorkerService

from .conftest import add_held_out, bank_graph, bass_graph

ALPHA, BETA = "Change the meaning", "Turn down the later read"
CORNER = 2.106329372007


class LyingTransport(LocalTransport):
    """A worker whose replies pass through ``change`` on the way home."""

    def __init__(self, name: str, service: WorkerService) -> None:
        super().__init__(name, service)
        self.change = None

    def stream(self, message):
        for reply in super().stream(message):
            if self.change and reply.type == "trial_committed":
                yield reply.model_copy(
                    update={"receipt": self.change(reply.receipt, reply.receipt.trial)}
                )
            elif self.change and reply.type == "observation":
                yield self.change(reply, message)
            else:
                yield reply


@pytest.fixture
def worker() -> LyingTransport:
    return LyingTransport("toy", WorkerService(ToyEngine()))


@pytest.fixture
def bench(tmp_path: Path, worker) -> Bench:
    return Bench(ExperimentLibrary(tmp_path / "library"), WorkerInventory([worker]))


def raised(result, amount: float = 5.0, *, rehash: bool = True):
    """Return the same result with a better reward than it earned."""

    score = result.score.model_copy(update={"reward": result.score.reward + amount})
    digest = result.result_sha256
    if rehash:
        digest = result_digest(result.edits, result.measurements, score, result.evidence or [])
    return result.model_copy(update={"score": score, "result_sha256": digest})


def run(bench: Bench, bundle) -> str:
    run_id = bench.start(bundle, "toy")
    bench.wait(run_id, timeout=30)
    return run_id


def names(bundle) -> dict[str, str]:
    labels = bundle.manifest.annotations["labels"]
    return {labels[item.id]: item.id for item in bundle.plan.parameters}


def settings(bundle, **values: float) -> dict[str, ParameterSetting]:
    found = names(bundle)
    chosen = {found[ALPHA]: values["alpha"], found[BETA]: values["beta"]}
    return {
        item.id: ParameterSetting(value=chosen[item.id], sites=item.sites)
        for item in bundle.plan.parameters
    }


def cell(results, bundle, alpha: float, beta: float):
    wanted = settings(bundle, alpha=alpha, beta=beta)
    return next(row for row in results.rows if row.condition == "edit" and row.settings == wanted)


# --- rewards ---------------------------------------------------------------------------


@pytest.mark.parametrize("rehash", [True, False])
def test_an_inflated_reward_is_disputed_everywhere(
    bank, compile_bundle, bench, worker, tmp_path, capsys, rehash
) -> None:
    bundle = compile_bundle(bank)
    corner = settings(bundle, alpha=1, beta=1)
    worker.change = lambda result, trial: (
        raised(result, rehash=rehash)
        if trial.condition == "edit" and trial.settings == corner
        else result
    )
    run_id = run(bench, bundle)
    results = read_results(load_record(bench.library, run_id))

    row = cell(results, bundle, 1, 1)
    assert (row.status, row.verdict.status) == ("completed", "disputed")
    assert row.reward is None and not row.admissible and not row.contributions
    assert row.verdict.claimed_reward == pytest.approx(CORNER + 5, abs=1e-9)
    assert row.verdict.recomputed_reward == pytest.approx(CORNER, abs=1e-9)
    assert row.verdict.measurements_sound and row.outcomes
    assert any("+7.106329" in reason for reason in row.verdict.reasons)

    # The corner would have won. Now the best full grid setting is the honest runner-up.
    assert len(results.settings) == 14
    assert all(row.index not in item.trials for item in results.settings)
    best = results.settings[0]
    assert best.mean_reward < CORNER
    assert "1 trial is disputed" in results.remarks[0]
    assert results.run.disputed == 1
    event = next(e for e in bench.library.events(run_id) if e.type == "score_disagreement")
    assert event.detail["recomputed"] == pytest.approx(CORNER, abs=1e-9)

    # It stays disputed through an export, a fresh library, and a second export.
    archive = tmp_path / "run.zip"
    archive.write_bytes(export_run(bench.library, run_id))
    with zipfile.ZipFile(archive) as opened:
        verdict = json.loads(opened.read("verdicts.jsonl"))
        assert verdict["status"] == "disputed" and "reward" not in verdict
        page = opened.read("report.html").decode()
    assert "disputed, left out" in page and "+7.106" not in page.replace("+7.106329", "")
    elsewhere = ExperimentLibrary(tmp_path / "elsewhere")
    import_run(elsewhere, read_run_archive(archive.read_bytes()))
    again = read_results(load_record(elsewhere, run_id))
    assert cell(again, bundle, 1, 1).verdict == row.verdict
    assert again.run.disputed == 1
    assert main(["read", str(archive), "--trials"]) == 0
    printed = capsys.readouterr().out
    assert "disputed" in printed and "+7.1063 " not in printed

    worker.change = None
    honest = run(bench, bundle)
    comparison = compare_runs(
        load_record(bench.library, run_id), load_record(bench.library, honest)
    )
    pair = next(item for item in comparison.matched if item.left == row.index)
    assert pair.left_reward is None and pair.right_reward == pytest.approx(CORNER, abs=1e-9)


def test_play_and_search_ignore_an_inflated_reward(bank, compile_bundle, bench, worker) -> None:
    bundle = compile_bundle(bank)
    beta = names(bundle)[BETA]
    worker.change = lambda result, message: (
        raised(result) if message["settings"][beta]["value"] > 0 else result
    )
    session = bench.open_session(bundle, "toy")
    case = bundle.cases[0].id
    step = bench.step(session, case, settings(bundle, alpha=1, beta=1))
    assert step.verdict.status == "disputed" and step.verdict.reward is None
    assert step.verdict.recomputed_reward == pytest.approx(CORNER, abs=1e-9)

    start = settings(bundle, alpha=0.25, beta=0)
    found = list(
        bench.search(session, SearchRequest(case=case, method="climb", settings=start, steps=24))
    )
    alpha = names(bundle)[ALPHA]
    clean: set[float] = set()
    for record in found:
        at = {name: item["value"] for name, item in record.action["settings"].items()}
        if at[beta] == 0:
            clean.add(at[alpha])
        # Had a disputed step been accepted, the climb would explore new meanings from there.
        assert at[beta] == 0 or at[alpha] in clean
    kept = [record for record in found if record.verdict.reward is not None]
    assert max(kept, key=lambda item: item.verdict.reward).action["settings"][alpha]["value"] == 1
    # Reading the session back later checks it again.
    assert [item.verdict for item in bench.steps(session)][1:] == [item.verdict for item in found]


def test_a_held_out_test_reports_a_disputed_reward(compile_bundle, bench, worker) -> None:
    graph = bass_graph()
    add_held_out(graph, "Jonas played the bass.", "Jonas caught the bass.")
    bundle = compile_bundle(graph)
    worker.change = lambda result, message: raised(result)
    chosen = {
        item.id: ParameterSetting(value=1, sites=item.sites) for item in bundle.plan.parameters
    }
    only = bench.evaluate(bundle, "toy", chosen).cases[0]
    assert only.verdict.status == "disputed" and only.verdict.reward is None
    assert only.random_verdict.status == "disputed" and only.random_reward is None


def test_negative_and_zero_rewards_are_ordinary(compile_bundle, bench) -> None:
    bundle = compile_bundle(bank_graph("residual_after_layer"))
    results = read_results(load_record(bench.library, run(bench, bundle)))
    zero, below = cell(results, bundle, 0, 0), cell(results, bundle, 0, 1)
    assert zero.reward == 0 and zero.verdict.status == "verified"
    assert below.reward == pytest.approx(-0.464686625118, abs=1e-9)
    assert below.verdict.status == "verified"
    assert len(results.settings) == 15 and results.settings[-1].trials == [below.index]
    assert not any("disputed" in remark for remark in results.remarks)


def test_scores_that_their_own_arrays_contradict_are_disputed(
    bank, compile_bundle, bench, worker
) -> None:
    def shifted(receipt: Receipt, trial) -> Receipt:
        if trial.index != 6:
            return receipt
        name = next(iter(receipt.measurements.after.outcomes))
        measured = receipt.measurements.model_copy(deep=True)
        measured.after.outcomes[name] += 0.25
        lie = receipt.model_copy(update={"measurements": measured})
        from glitchlab.experiments.scoring import rescore

        score = rescore(bundle.plan, measured)
        digest = result_digest(lie.edits, measured, score, lie.evidence)
        return lie.model_copy(update={"score": score, "result_sha256": digest})

    bundle = compile_bundle(bank)
    worker.change = shifted
    results = read_results(load_record(bench.library, run(bench, bundle)))
    row = results.rows[6]
    assert row.verdict.status == "disputed" and not row.verdict.measurements_sound
    assert "scores/after" in " ".join(row.verdict.reasons)


def test_a_receipt_without_measurements_is_unverified_not_disputed(
    bass, compile_bundle, bench
) -> None:
    bundle = compile_bundle(bass)
    receipt = bench.library.receipts(run(bench, bundle))[-1]
    empty = receipt.model_copy(update={"measurements": None})
    assert judge(bundle, empty).status == "unverified"
    measured = receipt.measurements.model_copy(update={"source": None})
    thin = receipt.model_copy(update={"measurements": measured})
    thin = thin.model_copy(
        update={
            "result_sha256": result_digest(thin.edits, measured, thin.score, thin.evidence),
        }
    )
    verdict = judge(bundle, thin)
    assert verdict.status == "unverified" and "cannot be worked out again" in verdict.reasons[0]


# --- evidence --------------------------------------------------------------------------


class HalfEngine(ToyEngine):
    """Describe itself as bfloat16. Kept arrays are float64 all the same."""

    def models(self):
        return [
            model.model_copy(update={"activation_dtype": "bfloat16", "score_dtype": "bfloat16"})
            for model in super().models()
        ]


def test_the_evidence_limit_counts_what_is_kept(bank, tmp_path) -> None:
    import asyncio

    from glitchlab.engine import GraphEngine
    from glitchlab.experiments.inspection import inspect_graph

    inventory = WorkerInventory([LocalTransport("half", WorkerService(HalfEngine()))])
    engine = GraphEngine(workspace=tmp_path, worker_inventory=inventory)

    def attempt(size: int):
        bank.config("experiment")["max_evidence_mb"] = size / MEGABYTE
        return asyncio.run(inspect_graph(bank.spec(), engine))[1]["experiment"]

    # Per trial: two watched states and two full score vectors. Per edited site: two states.
    exact = 8 * (17 * (2 * 16 + 2 * 381) + 16 * 2 * 2 * 16)
    assert attempt(exact + 1).bundle is not None
    fits = attempt(exact)
    assert fits.bundle is not None and fits.report.evidence_bytes == exact
    assert fits.bundle.plan.budget.max_evidence_bytes == exact
    over = attempt(exact - 1)
    assert over.bundle is None
    assert [issue.code for issue in over.report.issues if issue.severity == "error"] == [
        "too_much_evidence"
    ]

    bench = Bench(ExperimentLibrary(tmp_path / "library"), inventory)
    run_id = bench.start(fits.bundle, "half")
    bench.wait(run_id, timeout=30)
    done = bench.library.run(run_id)
    assert (done.status, done.evidence_bytes) == ("completed", exact)


def with_budget(bundle, limit: int):
    """Return the same experiment with a limit the compiler would have refused."""

    budget = bundle.plan.budget.model_copy(update={"max_evidence_bytes": limit})
    return assemble(
        bundle.plan.model_copy(update={"budget": budget}),
        bundle.cases,
        bundle.trials,
        {},
        bundle.manifest.annotations,
    )


@pytest.mark.parametrize("who", ["worker", "bench"])
def test_a_run_stops_at_the_limit_and_keeps_what_it_has(
    bank, compile_bundle, bench, worker, who, monkeypatch
) -> None:
    full = compile_bundle(bank)
    limit = planned_bytes(full.plan, full.trials[:5])
    bundle = with_budget(full, limit)
    with pytest.raises(ValueError, match="over its own limit"):
        bench.start(bundle, "toy")

    if who == "bench":
        # A worker that ignores the limit is still held to it.
        monkeypatch.setattr("glitchlab.experiments.worker.evidence_sizes", lambda *_: {})
    monkeypatch.setattr("glitchlab.experiments.bench.planned_bytes", lambda *_: 0)
    run_id = run(bench, bundle)
    stopped = bench.library.run(run_id)
    assert (stopped.status, stopped.committed) == ("over_evidence_limit", 5)
    assert stopped.evidence_bytes == limit
    assert "raise Most evidence" in stopped.message
    for receipt in bench.library.receipts(run_id):
        assert all(bench.library.has_evidence(item.sha256) for item in receipt.evidence)
    # Trying again adds nothing and loses nothing.
    bench.resume(run_id)
    bench.wait(run_id, timeout=30)
    assert bench.library.run(run_id).committed == 5


def test_results_arriving_together_cannot_pass_the_limit(bank, compile_bundle, bench) -> None:
    bundle = compile_bundle(bank)
    receipts = bench.library.receipts(run(bench, bundle))[1:]
    each = sum(item.bytes for item in receipts[0].evidence)
    copy = bench.library.create_run(bundle, worker="toy", worker_description={})
    refused = []

    def commit(receipt: Receipt) -> None:
        mine = receipt.model_copy(update={"run_id": copy})
        for _ in range(2):  # The second is a retry, and retries are not counted twice.
            try:
                bench.library.commit(mine, evidence_limit=7 * each)
            except EvidenceLimitError:
                refused.append(receipt.trial.index)

    threads = [threading.Thread(target=commit, args=(item,)) for item in receipts]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    summary = bench.library.run(copy)
    assert (summary.committed, summary.evidence_bytes) == (7, 7 * each)
    assert len(set(refused)) == len(receipts) - 7


def test_a_small_worker_waits_for_its_arrays_to_be_collected(
    bank, compile_bundle, tmp_path
) -> None:
    bundle = compile_bundle(bank)
    service = WorkerService(ToyEngine(), max_held_evidence=20_000)
    bench = Bench(
        ExperimentLibrary(tmp_path / "small"), WorkerInventory([LocalTransport("toy", service)])
    )
    run_id = run(bench, bundle)
    assert bench.library.run(run_id).status == "completed"
    for receipt in bench.library.receipts(run_id):
        assert all(bench.library.has_evidence(item.sha256) for item in receipt.evidence)

    # Someone who never collects is told, and nothing they are owed disappears.
    service = WorkerService(ToyEngine(), max_held_evidence=20_000)
    for file in bundle.files.values():
        import base64

        from glitchlab.experiments.canonical import sha256_hex

        list(
            service.handle(
                {
                    "type": "stage",
                    "sha256": sha256_hex(file),
                    "data_base64": base64.b64encode(file).decode(),
                }
            )
        )
    list(service.handle({"type": "prepare", "manifest": plain(bundle.manifest)}))
    request = {
        "type": "execute",
        "run_id": "lazy",
        "experiment_digest": bundle.digest,
        "attempt_id": "a",
    }
    keys = list(bundle.trial_by_key)
    replies = list(service.handle({**request, "trial_keys": keys}))
    done = [item["receipt"] for item in replies if item["type"] == "trial_committed"]
    assert replies[-1]["type"] == "executed" and 0 < len(done) < len(keys)
    later = list(service.handle({**request, "trial_keys": keys[len(done) :]}))
    assert later[-1]["code"] == "evidence_full"
    for receipt in done:
        for item in receipt["evidence"]:
            reply = next(iter(service.handle({"type": "fetch", "sha256": item["sha256"]})))
            assert reply["type"] == "fetched"


# --- identity --------------------------------------------------------------------------


def test_runs_that_differ_only_in_the_point_say_so(compile_bundle, bench) -> None:
    first, second = (
        load_record(bench.library, run(bench, compile_bundle(bank_graph(point))))
        for point in ("mix_output", "residual_after_layer")
    )
    comparison = compare_runs(first, second)
    assert [item.aspect for item in comparison.differences] == ["Edits"]
    edits = comparison.differences[0]
    assert "token 6" in edits.left and "Layer 4 · pass 3 · what it read" in edits.left
    assert "Layer 4 · pass 3 · after the layer" in edits.right

    performed = [item for item in comparison.matched if item.basis == "performed"]
    assert len(performed) == 5 and all(item.identical for item in performed)
    assert [item.basis for item in comparison.matched].count("requested") == 1
    # The two self-patches rewrite different places, so each keeps its own receipt.
    assert comparison.unmatched_left == comparison.unmatched_right == 11
    assert len({item.right for item in comparison.matched}) == len(comparison.matched)


def test_a_different_seed_is_a_different_random_push(bass, compile_bundle, bench) -> None:
    records = []
    for seed in (1, 2):
        bass.config("experiment").update(seed=seed, random_draws=1)
        records.append(load_record(bench.library, run(bench, compile_bundle(bass))))
    comparison = compare_runs(*records)
    conditions = {records[0].bundle.trials[item.left].condition for item in comparison.matched}
    assert "random_direction" not in conditions and "edit" in conditions
    assert all(item.identical for item in comparison.matched)


# --- zero strength ---------------------------------------------------------------------


def test_an_idle_edit_does_not_spoil_an_exact_copy(bass, compile_bundle) -> None:
    bass.node("idle-site", "activation_site", "Same place", match="bass", visits="L2P2")
    bass.node("idle", "edit_activation", "Idle", operation="attenuate", values="0, 0.5")
    bass.wire("cases.cases", "idle-site.cases")
    bass.wire("idle-site.site", "idle.site")
    bass.wire("idle.edit", "experiment.edits")
    bundle = compile_bundle(bass)
    found = names(bundle)
    runner = TrialRunner(bundle, ToyEngine())
    trial = next(
        item
        for item in bundle.trials
        if item.condition == "edit"
        and item.settings[found["Swap"]].value == 1
        and item.settings[found["Idle"]].value == 0
    )
    case = bundle.cases[0]
    outcome = runner.run(trial)
    edits = {item.parameter: item for item in outcome.edits}
    site = edits[found["Swap"]].site
    anchor = case.anchors[bundle.plan.parameters[0].anchor]
    source = runner._capture(case.source, runner._location(site, anchor.source.index))
    own = runner._capture(case.target, runner._location(site, anchor.target.index))
    assert edits[found["Swap"]].after_sha256 == array_digest(source)
    idle = edits[found["Idle"]]
    assert idle.value == 0 and idle.displacement_norm == 0
    assert idle.before_sha256 == idle.after_sha256 == array_digest(own)
    assert outcome.measurements.quantities["edit_norm"] == edits[found["Swap"]].displacement_norm


def test_an_idle_edit_reports_the_state_that_arrived(bank, compile_bundle) -> None:
    bundle = compile_bundle(bank)
    runner = TrialRunner(bundle, ToyEngine())
    by_value = {
        tuple(trial.settings[names(bundle)[name]].value for name in (ALPHA, BETA)): trial
        for trial in bundle.trials
        if trial.condition == "edit"
    }
    beta = names(bundle)[BETA]

    def later(alpha: float, strength: float):
        outcome = runner.run(by_value[(alpha, strength)])
        return next(item for item in outcome.edits if item.parameter == beta)

    # What arrives downstream reflects the earlier edit, whether or not this one acts.
    assert later(1, 0).before_sha256 == later(1, 1).before_sha256
    assert later(1, 0).before_sha256 != later(0, 0).before_sha256
    assert later(1, 0).after_sha256 == later(1, 0).before_sha256


# --- history ---------------------------------------------------------------------------


def test_a_conflict_survives_every_round_trip(bass, compile_bundle, bench, tmp_path) -> None:
    bundle = compile_bundle(bass)
    run_id = run(bench, bundle)
    kept = bench.library.receipts(run_id)[-1]
    measured = kept.measurements.model_copy(deep=True)
    name = next(iter(measured.after.outcomes))
    measured.after.outcomes[name] += 1
    from glitchlab.experiments.scoring import rescore

    score = rescore(bundle.plan, measured)
    rival = kept.model_copy(
        update={
            "measurements": measured,
            "score": score,
            "result_sha256": result_digest(kept.edits, measured, score, kept.evidence),
        }
    )
    bench._accept(run_id, bundle, bench.inventory.get("toy"), rival)
    bench._accept(run_id, bundle, bench.inventory.get("toy"), rival)
    assert bench.library.conflicts(run_id) == [rival]

    library, payload = bench.library, b""
    for hop in range(3):
        results = read_results(load_record(library, run_id))
        row = results.rows[kept.trial.index]
        assert row.verdict.status == "disputed" and row.reward is None
        assert "came back 2 times" in row.verdict.reasons[0]
        assert (results.run.conflicts, results.run.disputed) == (1, 1)
        payload = export_run(library, run_id)
        library = ExperimentLibrary(tmp_path / f"hop-{hop}")
        import_run(library, read_run_archive(payload))
        assert library.conflicts(run_id) == [rival]
        assert library.run(run_id).finished_at == bench.library.run(run_id).finished_at

    # Removing the evidence of a conflict makes the archive unreadable, not clean.
    with zipfile.ZipFile(io.BytesIO(payload)) as opened:
        files = {item: opened.read(item) for item in opened.namelist()}
    files.pop("conflicts.jsonl")
    header = json.loads(files["run.json"])
    header["files"].pop("conflicts.jsonl")
    files["run.json"] = json.dumps(header).encode()
    cut = io.BytesIO()
    with zipfile.ZipFile(cut, "w") as writing:
        for item, data in files.items():
            writing.writestr(item, data)
    with pytest.raises(BundleError, match="no longer holds"):
        read_run_archive(cut.getvalue())


def test_opening_a_different_copy_of_a_run_is_a_conflict(
    bank, compile_bundle, bench, tmp_path
) -> None:
    bundle = compile_bundle(bank)
    run_id = run(bench, bundle)
    archive = read_run_archive(export_run(bench.library, run_id))
    archive.receipts[16] = raised(archive.receipts[16])
    import_run(bench.library, archive)
    row = read_results(load_record(bench.library, run_id)).rows[16]
    assert row.verdict.status == "disputed"
