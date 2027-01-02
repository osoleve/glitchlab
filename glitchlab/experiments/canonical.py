"""Canonical JSON and content digests shared by every experiment artifact.

Identity has to survive a trip through another language, so the byte form is RFC 8785
(JSON Canonicalization Scheme): sorted keys, no whitespace, and ECMAScript number text.
``1`` and ``1.0`` are therefore the same value, exactly as they are in a browser.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

MAX_SAFE_INTEGER = 2**53 - 1


def number_text(value: int | float) -> str:
    """Return the shortest round-trip decimal text in ECMAScript's layout."""

    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            raise ValueError(f"Integer {value} is too large to be portable in JSON.")
        return str(value)
    if not math.isfinite(value):
        raise ValueError("Experiment files cannot contain NaN or infinite numbers.")
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    mantissa, _, exponent_text = f"{abs(value)!r}".partition("e")
    whole, _, fraction = mantissa.partition(".")
    fraction = "" if fraction == "0" else fraction
    exponent = int(exponent_text or 0) + len(whole)
    digits = (whole + fraction).lstrip("0")
    exponent -= len(whole + fraction) - len(digits)
    digits = digits.rstrip("0")
    # The value is 0.DIGITS × 10^exponent; the layout rules are ECMA-262 Number::toString.
    count = len(digits)
    if count <= exponent <= 21:
        return sign + digits + "0" * (exponent - count)
    if 0 < exponent <= 21:
        return f"{sign}{digits[:exponent]}.{digits[exponent:]}"
    if -6 < exponent <= 0:
        return f"{sign}0.{'0' * -exponent}{digits}"
    power = exponent - 1
    tail = f".{digits[1:]}" if count > 1 else ""
    return f"{sign}{digits[0]}{tail}e{'+' if power > 0 else '-'}{abs(power)}"


def canonical_json(value: Any) -> str:
    """Serialize plain JSON data to its one canonical text form."""

    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int | float):
        return number_text(value)
    if isinstance(value, list | tuple):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("Experiment JSON objects need text keys.")
        keys = sorted(value, key=lambda key: key.encode("utf-16-be", "surrogatepass"))
        return (
            "{"
            + ",".join(
                f"{json.dumps(key, ensure_ascii=False)}:{canonical_json(value[key])}"
                for key in keys
            )
            + "}"
        )
    raise ValueError(f"{type(value).__name__} values cannot be stored in an experiment.")


def canonical_bytes(value: Any) -> bytes:
    """Return canonical JSON as UTF-8."""

    return canonical_json(value).encode("utf-8")


def sha256_hex(payload: bytes) -> str:
    """Return a lowercase SHA-256 digest."""

    return hashlib.sha256(payload).hexdigest()


def digest_of(value: Any) -> str:
    """Return the digest of one value's canonical JSON."""

    return sha256_hex(canonical_bytes(value))


def token_digest(token_ids: list[int]) -> str:
    """Hash token IDs as little-endian uint32, the form native decoders already use."""

    return sha256_hex(b"".join(token_id.to_bytes(4, "little") for token_id in token_ids))
