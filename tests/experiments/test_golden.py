"""Check the published golden vectors with code that shares nothing with the worker."""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

import pytest

from glitchlab.experiments.cli import main

from . import independent

FOLDER = Path(__file__).resolve().parents[2] / "docs" / "experiments"
GOLDEN = json.loads((FOLDER / "golden.json").read_text(encoding="utf-8"))
LEFT_OUT = ["objective", "constraints", "strategy", "controls", "budget", "retention", "numerics"]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def packed(values: list[float], *, version: int) -> bytes:
    if version == 2:
        values = [0.0 if value == 0 else value for value in values]
    return b"".join(struct.pack("<d", value) for value in values)


@pytest.mark.parametrize("item", GOLDEN["arrays"], ids=lambda item: item["name"])
@pytest.mark.parametrize("version", [1, 2])
def test_arrays(item, version) -> None:
    data = packed([float(value) for value in item["values"]], version=version)
    assert data.hex() == item[f"identity_{version}"]["hex"]
    assert sha(data) == item[f"identity_{version}"]["sha256"]


def test_two_ways_to_attenuate_agree_only_under_the_new_rules() -> None:
    _, one, other = GOLDEN["arrays"]
    assert one["identity_1"] != other["identity_1"]
    assert one["identity_2"] == other["identity_2"]


@pytest.mark.parametrize("item", GOLDEN["edits"], ids=lambda item: item["name"])
def test_edits(item) -> None:
    state, source = ([float(value) for value in item[name]] for name in ("state", "source"))
    move = independent.Move(
        [(edit["operation"], float(edit["strength"]), source) for edit in item["edits"]]
    )
    after = move.apply(state)
    assert after == [float(value) for value in item["after"]]
    assert sha(packed(state, version=2)) == item["before_sha256"]
    assert sha(packed(after, version=2)) == item["after_sha256"]


def test_sharded_files(tmp_path, capsys) -> None:
    item = GOLDEN["checkpoint_digest"]
    listing = [
        {"path": name, "bytes": len(body.encode()), "sha256": sha(body.encode())}
        for name, body in sorted(item["files"].items())
    ]
    assert independent.json_text(listing) == item["text"]
    assert independent.json_digest(listing) == item["sha256"]
    for name, body in item["files"].items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    assert main(["digest", str(tmp_path), "*.safetensors", "*.json"]) == 0
    assert item["sha256"] in capsys.readouterr().out


def test_measurement_key() -> None:
    item = GOLDEN["measurement_key"]
    payload = independent.read_payload((FOLDER / item["payload"]).read_bytes())
    trial = dict(payload.trials[item["trial"]])
    case = payload.cases[trial["case"]]
    for name in ("index", "pair"):
        trial.pop(name, None)
    record = {
        "plan": {name: value for name, value in payload.plan.items() if name not in LEFT_OUT},
        "case": case,
        "references": [found for found in payload.cases.values() if found["split"] == "reference"],
        "trial": trial,
    }
    assert independent.json_text(record) == item["text"]
    assert independent.json_digest(record) == item["sha256"]


def test_result_digest_and_its_arrays() -> None:
    item = GOLDEN["result_sha256"]
    content = json.loads(item["text"])
    assert independent.json_text(content) == item["text"]
    assert sha(item["text"].encode()) == item["sha256"]
    assert sorted(content) == ["edits", "evidence", "measurements", "score"]
    named = {array["name"]: array for array in content["evidence"]}
    edits = {f"edit/{edit['parameter']}/{edit['site']}": edit for edit in content["edits"]}
    for name, edit in edits.items():
        assert named[f"{name}/before"]["sha256"] == edit["before_sha256"]
        assert named[f"{name}/after"]["sha256"] == edit["after_sha256"]
    for side in ("before", "after"):
        scores = content["measurements"][side]["distribution_sha256"]
        assert named[f"scores/{side}"]["sha256"] == scores
    # Edits in plan order, then watched places in plan order, then the full scores.
    payload = independent.read_payload((FOLDER / item["payload"]).read_bytes())
    expected = [
        f"edit/{control['id']}/{site}/{side}"
        for control in payload.plan["parameters"]
        for site in control["sites"]
        for side in ("before", "after")
    ]
    expected += [
        f"observe/{watch['id']}/{side}"
        for watch in payload.plan["observations"]
        for side in ("before", "after")
    ]
    expected += ["scores/before", "scores/after"]
    assert [array["name"] for array in content["evidence"]] == expected
