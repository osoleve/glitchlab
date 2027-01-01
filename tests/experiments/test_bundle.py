"""Payload safety: canonical form, digests, tampering and hostile archives."""

from __future__ import annotations

import io
import json
import math
import zipfile

import pytest

from glitchlab.experiments.bundle import (
    BundleError,
    ExperimentBundle,
    read_archive,
    verify_files,
    write_archive,
)
from glitchlab.experiments.canonical import canonical_json, sha256_hex


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (1.0, "1"),
        (-0.0, "0"),
        (0.1 + 0.2, "0.30000000000000004"),
        (1e21, "1e+21"),
        (1e-7, "1e-7"),
        (123456789012345680000.0, "123456789012345680000"),
        (5e-324, "5e-324"),
        ({"b": 1, "a": [True, None, "é\n"]}, '{"a":[true,null,"é\\n"],"b":1}'),
        ({"\ue000": 1, "\U0001f600": 2}, '{"\U0001f600":2,"\ue000":1}'),
    ],
)
def test_canonical_json_matches_rfc_8785(value, text) -> None:
    assert canonical_json(value) == text


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_canonical_json_refuses_numbers_json_cannot_hold(value) -> None:
    with pytest.raises(ValueError):
        canonical_json({"x": value})


@pytest.fixture
def bundle(bass, compile_bundle) -> ExperimentBundle:
    return compile_bundle(bass)


def rewritten(bundle: ExperimentBundle, path: str, change) -> dict[str, bytes]:
    files = dict(bundle.files)
    value = json.loads(files[path])
    change(value)
    files[path] = canonical_json(value).encode()
    return files


@pytest.mark.parametrize("path", ["plan.json", "cases.jsonl", "trials.jsonl"])
def test_any_changed_byte_is_noticed(bundle, path) -> None:
    files = dict(bundle.files)
    files[path] = files[path].replace(b"0", b"1", 1)
    with pytest.raises(BundleError, match="does not match"):
        verify_files(files)


def reseal(files: dict[str, bytes]) -> dict[str, bytes]:
    """Fix up file digests, as an attacker who can recompute hashes would."""

    from glitchlab.experiments.bundle import experiment_digest
    from glitchlab.experiments.schema import Manifest

    manifest = json.loads(files["manifest.json"])
    for entry in manifest["files"]:
        entry["bytes"] = len(files[entry["path"]])
        entry["sha256"] = sha256_hex(files[entry["path"]])
    parsed = Manifest.model_validate(manifest)
    manifest["experiment_digest"] = experiment_digest(
        parsed.required_operations, parsed.files, parsed.assets
    )
    return {**files, "manifest.json": canonical_json(manifest).encode()}


def set_first_edit(field: str, value):
    def change(files: dict[str, bytes]) -> None:
        rows = [json.loads(line) for line in files["trials.jsonl"].splitlines()]
        row = next(row for row in rows if row["condition"] == "edit")
        next(iter(row["settings"].values()))[field] = value
        files["trials.jsonl"] = b"".join(canonical_json(row).encode() + b"\n" for row in rows)

    return change


def change_plan(change):
    def apply(files: dict[str, bytes]) -> None:
        plan = json.loads(files["plan.json"])
        change(plan)
        files["plan.json"] = canonical_json(plan).encode()

    return apply


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (set_first_edit("value", 7), "outside 0 to 1"),
        (set_first_edit("sites", ["elsewhere"]), "site it does not allow"),
        (change_plan(lambda plan: plan["budget"].update(max_trials=2)), "over its budget"),
        (change_plan(lambda plan: plan.update(extra=1)), "Extra inputs"),
        (change_plan(lambda plan: plan["readout"].update(anchor="nowhere")), "not declared"),
        (
            change_plan(lambda plan: plan["parameters"][0].update(direction="x")),
            "exactly when it adds one",
        ),
        (change_plan(lambda plan: plan["numerics"].update(control_tolerance=1)), "question digest"),
    ],
)
def test_resealed_nonsense_is_still_refused(bundle, change, message) -> None:
    files = dict(bundle.files)
    change(files)
    with pytest.raises(BundleError) as caught:
        verify_files(reseal(files))
    assert any(message in problem for problem in caught.value.problems), caught.value.problems


def test_noncanonical_and_duplicate_json_is_refused(bundle) -> None:
    for payload in (
        json.dumps(json.loads(bundle.files["plan.json"]), indent=1).encode(),
        b'{"episode":"fixed_prefix",' + bundle.files["plan.json"][1:],
        bundle.files["plan.json"].replace(b'"weight":0.5', b'"weight":NaN'),
    ):
        with pytest.raises(BundleError):
            verify_files(reseal({**bundle.files, "plan.json": payload}))


def test_other_versions_are_named(bundle) -> None:
    files = rewritten(bundle, "manifest.json", lambda value: value.update(format_version=2))
    with pytest.raises(BundleError, match="format version 2"):
        verify_files(files)


@pytest.mark.parametrize("name", ["../evil", "/etc/passwd", "assets/../plan.json", "notes.txt"])
def test_archives_with_unexpected_names_are_refused(bundle, name) -> None:
    buffer = io.BytesIO(bundle.archive())
    with zipfile.ZipFile(buffer, "a") as archive:
        archive.writestr(name, b"x")
    with pytest.raises(BundleError, match="Unexpected file"):
        read_archive(buffer.getvalue())


def test_archives_that_unpack_too_large_are_refused(bundle) -> None:
    payload = write_archive({**bundle.files, "assets/" + "0" * 64: b"\0" * 5_000_000})
    assert len(payload) < 50_000
    with pytest.raises(BundleError, match="unpacks to more than"):
        read_archive(payload, max_bytes=1_000_000)


def test_unlisted_and_missing_files_are_refused(bundle) -> None:
    with pytest.raises(BundleError, match="not listed"):
        verify_files({**bundle.files, "assets/" + "0" * 64: b""})
    with pytest.raises(BundleError, match="is missing"):
        verify_files({key: value for key, value in bundle.files.items() if key != "cases.jsonl"})


def test_annotations_are_free_but_cannot_change_identity(bundle) -> None:
    files = rewritten(
        bundle, "manifest.json", lambda value: value["annotations"].update(title="Renamed")
    )
    assert verify_files(files).digest == bundle.digest
