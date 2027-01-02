"""Write docs/experiments/golden.json: exact inputs, bytes and digests for a worker to match.

tests/experiments/test_golden.py checks the same file with separate code.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from glitchlab.experiments.activation_engine import StateEdit, apply_edits
from glitchlab.experiments.artifacts import artifact_digest, artifact_listing, listing_text
from glitchlab.experiments.bundle import encode_array, read_archive, verify_files
from glitchlab.experiments.canonical import canonical_json, number_text, sha256_hex
from glitchlab.experiments.evidence import array_digest, evidence_payload
from glitchlab.experiments.runner import TrialRunner
from glitchlab.experiments.schema import plain
from glitchlab.experiments.toy_engine import ToyEngine
from glitchlab.experiments.worker import measurement_key, measurement_record

FOLDER = Path(__file__).resolve().parents[1] / "docs" / "experiments"
TRIAL = 16


def text(value: float) -> str:
    """Write a number so that negative zero shows."""

    return "-0" if value == 0 and str(value).startswith("-") else number_text(value)


def array(name: str, note: str, values: list[float]) -> dict[str, Any]:
    """Describe one array under both sets of identity rules."""

    old = encode_array(values, "float64")
    new = evidence_payload(values)
    return {
        "name": name,
        "note": note,
        "values": [text(value) for value in values],
        "identity_1": {"hex": old.hex(), "sha256": sha256_hex(old)},
        "identity_2": {"hex": new.hex(), "sha256": sha256_hex(new)},
    }


def edits() -> list[dict[str, Any]]:
    """Work three edits by hand-sized numbers."""

    state, source = [1.0, -2.0, 0.0, 0.5], [3.0, 2.0, -1.0, 0.5]
    cases = [
        (
            "zero strength",
            "Skipped. The state is untouched, and both digests are of the state that arrived.",
            [StateEdit("attenuate", 0.0)],
        ),
        (
            "full attenuation",
            "h + (-1 * h) gives +0 everywhere. (1 - 1) * h would give -0 wherever h is negative.",
            [StateEdit("attenuate", 1.0)],
        ),
        (
            "mixed",
            "Two edits at one place, both measured from the state that arrived.",
            [StateEdit("interpolate", 0.25, source), StateEdit("attenuate", 0.5)],
        ),
        (
            "full interpolation beside a zero",
            "The zero is skipped first, so the source is copied bit for bit.",
            [StateEdit("attenuate", 0.0), StateEdit("interpolate", 1.0, source)],
        ),
    ]
    found = []
    for name, note, changes in cases:
        after = apply_edits(state, changes)
        found.append(
            {
                "name": name,
                "note": note,
                "state": [text(value) for value in state],
                "source": [text(value) for value in source],
                "edits": [
                    {"operation": change.operation, "strength": text(change.strength)}
                    for change in changes
                ],
                "after": [text(value + 0.0) for value in after],
                "before_sha256": array_digest(state),
                "after_sha256": array_digest(after),
            }
        )
    return found


def shards() -> dict[str, Any]:
    """Name a pretend checkpoint in two pieces."""

    contents = {
        "model-00002-of-00002.safetensors": "second shard",
        "model-00001-of-00002.safetensors": "first shard",
        "model.safetensors.index.json": "{}",
    }
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for name, body in contents.items():
            (root / name).write_text(body, encoding="utf-8")
        listing = artifact_listing(root, root.iterdir())
    return {"files": contents, "text": listing_text(listing), "sha256": artifact_digest(listing)}


def render() -> str:
    """Return the file's exact text."""

    payload = (FOLDER / "bank" / "what-it-read.payload.zip").read_bytes()
    bundle = verify_files(read_archive(payload))
    trial = bundle.trials[TRIAL]
    outcome = TrialRunner(bundle, ToyEngine()).run(trial)
    content = {
        "edits": [plain(item) for item in outcome.edits],
        "measurements": plain(outcome.measurements),
        "score": plain(outcome.score),
        "evidence": [plain(item) for item in outcome.evidence],
    }
    half = [1.0, -2.0, 0.0]
    golden = {
        "identity_version": 2,
        "arrays": [
            array("signed zeros", "Only the sign of zero differs.", [0.0, -0.0, 1.5, -2.0]),
            array("h + (-1 * h)", "h is 1, -2, 0.", [value + -1.0 * value for value in half]),
            array("(1 - 1) * h", "The same edit, written differently.", [0.0 * v for v in half]),
        ],
        "edits": edits(),
        "checkpoint_digest": shards(),
        "measurement_key": {
            "payload": "bank/what-it-read.payload.zip",
            "trial": TRIAL,
            "text": canonical_json(measurement_record(bundle, trial)),
            "sha256": measurement_key(bundle, trial),
        },
        "result_sha256": {
            "payload": "bank/what-it-read.payload.zip",
            "trial": TRIAL,
            "worker": "toy-float64",
            "text": canonical_json(content),
            "sha256": outcome.fingerprint(),
        },
    }
    return json.dumps(golden, ensure_ascii=False, indent=2) + "\n"


if __name__ == "__main__":
    path = FOLDER / "golden.json"
    path.write_text(render(), encoding="utf-8")
    print(path)
