"""Run the dataset node's loader against the installed datasets library.

Stream local Parquet, CSV and text files without contacting the Hub.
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


@pytest.mark.parametrize(
    ("builder", "filename", "contents", "expected"),
    [
        ("csv", "data.csv", "text,score\nzero,0\none,1\ntwo,2\n", {"text": "one", "score": 1}),
        ("text", "data.txt", "zero\none\ntwo\n", {"text": "one"}),
    ],
)
def test_stream_without_declared_features(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    builder: str,
    filename: str,
    contents: str,
    expected: dict[str, Any],
) -> None:
    source = tmp_path / filename
    source.write_text(contents, encoding="utf-8")
    load_dataset = datasets.load_dataset
    sha = "a" * 40

    def load_local_copy(**kwargs: Any) -> Any:
        assert kwargs == {
            "path": "owner/corpus",
            "split": "train",
            "revision": sha,
            "streaming": True,
        }
        return load_dataset(
            builder,
            data_files=str(source),
            split=kwargs["split"],
            streaming=kwargs["streaming"],
            cache_dir=str(tmp_path / "cache"),
        )

    monkeypatch.setattr(datasets, "load_dataset", load_local_copy)
    monkeypatch.setattr(
        "glitchlab.huggingface_adapter._resolve_hub_revision",
        lambda *args, **kwargs: sha,
    )
    result = load_huggingface_dataset(
        {
            "dataset_id": "owner/corpus",
            "revision": "main",
            "split": "train",
            "offset": 1,
            "limit": 1,
        }
    )
    assert result["rows"] == [expected]
    assert result["row_count"] == 1
    assert result["features"] is None
    assert result["source"] == {
        "dataset_id": "owner/corpus",
        "config_name": None,
        "requested_revision": "main",
        "resolved_revision": sha,
        "split": "train",
        "slice": {"offset": 1, "limit": 1},
        "streaming": True,
    }
    assert result["datasets_library_version"] == datasets.__version__


@pytest.mark.parametrize("schema", ["absent", "none", "empty", "known"])
def test_decode_requires_features(
    monkeypatch: pytest.MonkeyPatch,
    schema: str,
) -> None:
    class Stream:
        features: dict[str, str] | None

        def decode(self, enabled: bool) -> Any:
            assert enabled is False
            raise ValueError("unrelated decoder failure")

        def skip(self, offset: int) -> Any:
            return self

        def take(self, limit: int) -> list[dict[str, str]]:
            return [{"text": "ok"}]

    stream = Stream()
    if schema != "absent":
        stream.features = {
            "none": None,
            "empty": {},
            "known": {"text": "string"},
        }[schema]
    monkeypatch.setattr(datasets, "load_dataset", lambda **kwargs: stream)
    monkeypatch.setattr(
        "glitchlab.huggingface_adapter._resolve_hub_revision",
        lambda *args, **kwargs: "b" * 40,
    )
    config = {"dataset_id": "owner/corpus", "split": "train"}
    if schema == "known":
        with pytest.raises(ValueError, match="unrelated decoder failure"):
            load_huggingface_dataset(config)
    else:
        assert load_huggingface_dataset(config)["rows"] == [{"text": "ok"}]
