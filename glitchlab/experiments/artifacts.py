"""Name a model's files by their contents, however many pieces they come in."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from pathlib import Path

from .canonical import canonical_bytes, digest_of

BLOCK = 8 * 1024 * 1024


def artifact_listing(root: Path, files: Iterable[Path]) -> list[dict[str, str | int]]:
    """List files by path relative to ``root``, with their sizes and SHA-256 digests.

    Paths use forward slashes and are sorted by their UTF-8 bytes. Links are followed, so a cache
    folder full of links and a plain copy of the same files give the same list.
    """

    found = []
    for path in files:
        digest, size = hashlib.sha256(), 0
        with path.open("rb") as stream:
            while block := stream.read(BLOCK):
                digest.update(block)
                size += len(block)
        name = path.relative_to(root).as_posix()
        found.append({"path": name, "bytes": size, "sha256": digest.hexdigest()})
    if not found:
        raise ValueError("There are no files to name.")
    return sorted(found, key=lambda item: str(item["path"]).encode())


def artifact_digest(listing: list[dict[str, str | int]]) -> str:
    """Hash a listing. The same recipe covers one file, many shards, and a tokenizer."""

    return digest_of(listing)


def listing_text(listing: list[dict[str, str | int]]) -> str:
    """Return the exact text that is hashed."""

    return canonical_bytes(listing).decode()
