"""The published JSON Schemas stay in step with the models."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_checked_in_schemas_are_current() -> None:
    path = ROOT / "scripts" / "export_experiment_schemas.py"
    spec = importlib.util.spec_from_file_location("export_experiment_schemas", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name, text in module.render().items():
        assert (ROOT / "docs" / "experiments" / name).read_text(encoding="utf-8") == text
