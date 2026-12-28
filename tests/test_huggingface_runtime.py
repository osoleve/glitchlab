"""Run the dataset node's loader against the installed datasets library.

The other dataset tests use stand-ins, so they pass whatever library version is
installed. This one streams a local Parquet file and needs no network.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import datasets
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from glitchlab.huggingface_adapter import load_huggingface_dataset


def test_dataset_loader_streams_a_bounded_slice_with_the_installed_library(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "corpus.parquet"
    pq.write_table(
        pa.table(
            {
                "text": [" zero ", "one", " two\n", "three"],
                "payload": [b"0", b"1", b"2", b"3"],
                "score": [0.0, 1.5, float("nan"), 3.0],
            }
        ),
        source,
    )
    load_dataset = datasets.load_dataset
    requested: dict[str, Any] = {}

    def load_local_copy(**kwargs: Any) -> Any:
        requested.update(kwargs)
        return load_dataset(
            "parquet",
            data_files=str(source),
            split=kwargs["split"],
            streaming=kwargs["streaming"],
            cache_dir=str(tmp_path / "cache"),
        )

    monkeypatch.setattr(datasets, "load_dataset", load_local_copy)
    monkeypatch.setattr(
        "glitchlab.huggingface_adapter._resolve_hub_revision",
        lambda dataset_id, requested_revision, *, token: "fedcba9876543210",
    )

    result = load_huggingface_dataset(
        {"dataset_id": "owner/corpus", "split": "train", "offset": 1, "limit": 2}
    )

    assert requested == {
        "path": "owner/corpus",
        "split": "train",
        "revision": "fedcba9876543210",
        "streaming": True,
    }
    assert result["rows"] == [
        {"text": "one", "payload": {"encoding": "base64", "data": "MQ=="}, "score": 1.5},
        {
            "text": " two\n",
            "payload": {"encoding": "base64", "data": "Mg=="},
            "score": {"encoding": "nonfinite-float", "value": "nan"},
        },
    ]
    assert result["row_count"] == 2
    assert result["features"]["text"]["dtype"] == "string"
    assert result["features"]["payload"]["dtype"] == "binary"
    assert result["datasets_library_version"] == datasets.__version__
    json.dumps(result, allow_nan=False)
