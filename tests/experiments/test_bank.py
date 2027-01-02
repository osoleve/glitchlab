"""The bank experiment: checked-in payloads, a second implementation, and its interaction."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from glitchlab.experiments.bench import Bench
from glitchlab.experiments.bundle import read_archive, verify_files
from glitchlab.experiments.library import ExperimentLibrary
from glitchlab.experiments.results import trial_scores
from glitchlab.experiments.toy_engine import ToyEngine

from . import independent
from .conftest import bank_graph

FOLDER = Path(__file__).resolve().parents[2] / "docs" / "experiments" / "bank"
NUMBERS = json.loads((FOLDER / "numbers.json").read_text(encoding="utf-8"))
POINTS = {"what-it-read": "mix_output", "after-the-layer": "residual_after_layer"}


@pytest.mark.parametrize("name", POINTS)
def test_the_payload_still_comes_from_the_example(name, compile_bundle) -> None:
    saved = verify_files(read_archive((FOLDER / f"{name}.payload.zip").read_bytes()))
    assert compile_bundle(bank_graph(POINTS[name])).digest == saved.digest
    assert NUMBERS[name]["experiment_digest"] == saved.digest
    conditions = [trial.condition for trial in saved.trials]
    assert (conditions.count("edit"), conditions.count("untouched")) == (15, 1)
    assert conditions.count("self_patch") == 1


def test_the_edited_words_are_where_the_description_says(compile_bundle) -> None:
    bundle = compile_bundle(bank_graph())
    case, engine = bundle.cases[0], ToyEngine()
    for value in (case.target, case.source):
        pieces = engine.tokenize("toy-recurrent-1", value.text)
        assert [piece.id for piece in pieces] == value.token_ids
        assert len(pieces) == 7
        assert pieces[3].text.strip() == "bank" and pieces[6].text.strip() == "the"
    sites = {site.id: site for site in bundle.plan.sites}
    found = {
        item.operation: (
            case.anchors[item.anchor].target.index,
            sites[item.sites[0]].layer_index,
            sites[item.sites[0]].pass_number,
            sites[item.sites[0]].point,
        )
        for item in bundle.plan.parameters
    }
    assert found == {
        "interpolate": (3, 2, 1, "residual_after_layer"),
        "attenuate": (6, 4, 3, "mix_output"),
    }


@pytest.mark.parametrize("name", POINTS)
def test_a_second_implementation_finds_the_same_interaction(name) -> None:
    """Nothing here uses Glitchlab's runner, scorer or interaction code."""

    payload = independent.read_payload((FOLDER / f"{name}.payload.zip").read_bytes())
    laboratory = independent.Laboratory(payload)
    labels = payload.manifest["annotations"]["labels"]
    controls = {item["operation"]: item["id"] for item in payload.plan["parameters"]}
    groups = {labels[item["id"]]: item["id"] for item in payload.plan["readout"]["outcomes"]}
    cells = {}
    for trial in payload.trials:
        if trial["condition"] != "edit":
            continue
        result = laboratory.run(trial)
        place = tuple(
            trial["settings"][controls[kind]]["value"] for kind in ("interpolate", "attenuate")
        )
        after = result.after.outcomes
        cells[place] = (after[groups["River"]] - after[groups["Money"]], result.reward)
    assert len(cells) == 15
    for saved in NUMBERS[name]["cells"]:
        a, b = saved["alpha"], saved["beta"]
        value, reward = cells[(a, b)]
        contrast = value - cells[(a, 0)][0] - cells[(0, b)][0] + cells[(0, 0)][0]
        assert math.isclose(value, saved["river_minus_money"], abs_tol=1e-9)
        assert math.isclose(contrast, saved["interaction"], abs_tol=1e-9)
        assert math.isclose(reward, saved["reward"], abs_tol=1e-9)


def test_the_sign_changes_with_the_downstream_point() -> None:
    corner = {
        name: next(
            cell for cell in NUMBERS[name]["cells"] if cell["alpha"] == 1 and cell["beta"] == 1
        )
        for name in POINTS
    }
    before, after = corner["what-it-read"], corner["after-the-layer"]
    assert before["interaction"] == pytest.approx(-0.1145528, abs=1e-6)
    assert after["interaction"] == pytest.approx(0.0841328, abs=1e-6)
    # Gemini reported this reward from its own run, before this graph existed.
    assert before["reward"] == pytest.approx(2.106329372007, abs=1e-11)
    for first, second in zip(
        NUMBERS["what-it-read"]["cells"], NUMBERS["after-the-layer"]["cells"], strict=True
    ):
        if first["beta"] == 0:
            assert first["river_minus_money"] == second["river_minus_money"]


def test_group_scores_trace_back_to_raw_token_scores(compile_bundle, inventory, tmp_path) -> None:
    bench = Bench(ExperimentLibrary(tmp_path), inventory)
    bundle = compile_bundle(bank_graph())
    run_id = bench.start(bundle, "first")
    bench.wait(run_id, timeout=60)
    receipt = bench.library.receipt(run_id, 16)
    found = trial_scores(bundle, receipt, bench.library.read_evidence)
    river = next(group for group in found.groups if group.label == "River")
    words = {(word.text or "").strip() for word in river.words}
    assert words == {"shore", "stream", "mud", "reeds", "current"}
    by_hand = math.log(sum(math.exp(word.after) for word in river.words))
    assert by_hand == pytest.approx(river.recorded_after, abs=1e-12)
    assert river.after == pytest.approx(river.recorded_after, abs=1e-12)

    def nothing(_digest: str) -> bytes:
        raise KeyError("That array was not collected.")

    assert "never arrived" in (trial_scores(bundle, receipt, nothing).unavailable or "")
