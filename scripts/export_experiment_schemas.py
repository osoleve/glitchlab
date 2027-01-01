"""Export the experiment payload and worker protocol as JSON Schema."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = REPOSITORY_ROOT / "docs" / "experiments"

if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from glitchlab.experiments.schema import (  # noqa: E402
    Case,
    ExperimentPlan,
    Manifest,
    Trial,
    WorkerReply,
    WorkerRequest,
)


def _bundle(title: str, parts: dict[str, Any]) -> dict[str, Any]:
    """Put several models into one document with shared definitions."""

    definitions: dict[str, Any] = {}
    properties = {}
    for name, model in parts.items():
        schema = TypeAdapter(model).json_schema(ref_template="#/$defs/{model}")
        definitions.update(schema.pop("$defs", {}))
        definitions[name] = schema
        properties[name] = {"$ref": f"#/$defs/{name}"}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": title,
        "type": "object",
        "properties": properties,
        "$defs": definitions,
    }


def render() -> dict[str, str]:
    """Return each schema file's exact text."""

    documents = {
        "payload.schema.json": _bundle(
            "Activation experiment payload, version 1",
            {
                "manifest.json": Manifest,
                "plan.json": ExperimentPlan,
                "cases.jsonl line": Case,
                "trials.jsonl line": Trial,
            },
        ),
        "worker.schema.json": _bundle(
            "Activation experiment worker protocol, version 1",
            {"request": WorkerRequest, "reply": WorkerReply},
        ),
    }
    return {
        name: json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        for name, document in documents.items()
    }


def main() -> None:
    """Write the schemas, or fail when the checked-in copies have drifted."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if a schema would change")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    arguments = parser.parse_args()
    for name, text in render().items():
        path = arguments.output / name
        if arguments.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                raise SystemExit(f"{name} drifted: run {Path(__file__).name} to refresh it.")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        print(path)


if __name__ == "__main__":
    main()
