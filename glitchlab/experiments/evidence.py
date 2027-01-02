"""What the arrays behind a result are called, how they are written, and what they weigh."""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from .bundle import encode_array
from .canonical import sha256_hex
from .schema import ExperimentPlan, Receipt, Trial

#: Every array is kept as float64, whatever the model computes in.
BYTES_PER_NUMBER = 8
#: The editor's "Most evidence (MB)" counts in these.
MEGABYTE = 1_048_576
#: Rules that array digests follow. See ``Receipt.identity_version``.
IDENTITY_VERSION = 2


def evidence_payload(values: Sequence[float]) -> bytes:
    """Write one array as little-endian float64, with negative zero written as zero."""

    return encode_array([value + 0.0 for value in values], "float64")


def array_digest(values: Sequence[float]) -> str:
    """Hash an array exactly as it would be kept."""

    return sha256_hex(evidence_payload(values))


def evidence_sizes(plan: ExperimentPlan, trial: Trial) -> dict[str, int]:
    """Name every array one trial must return, with its size in bytes."""

    if plan.retention == "scores":
        return {}
    vector = plan.model.width * BYTES_PER_NUMBER
    sizes = {}
    for parameter in plan.parameters:
        setting = trial.settings.get(parameter.id)
        for site in setting.sites if setting else []:
            sizes[f"edit/{parameter.id}/{site}/before"] = vector
            sizes[f"edit/{parameter.id}/{site}/after"] = vector
    for observation in plan.observations:
        sizes[f"observe/{observation.id}/before"] = vector
        sizes[f"observe/{observation.id}/after"] = vector
    if plan.retention == "distributions":
        scores = plan.model.vocabulary_size * BYTES_PER_NUMBER
        sizes["scores/before"] = scores
        sizes["scores/after"] = scores
    return sizes


def planned_bytes(plan: ExperimentPlan, trials: Iterable[Trial]) -> int:
    """Add up what trials must return.

    Every reference counts, so an array that many trials share is counted once for each. That
    makes the total depend on the plan alone and not on what the numbers turn out to be.
    """

    return sum(sum(evidence_sizes(plan, trial).values()) for trial in trials)


def returned_bytes(receipt: Receipt) -> int:
    """Add up what one receipt says it returned, by the same rule."""

    return sum(item.bytes for item in receipt.evidence)


def megabytes(size: int) -> str:
    """Write a size for people."""

    return f"{size / MEGABYTE:,.2f} MB" if size < 100 * MEGABYTE else f"{size / MEGABYTE:,.0f} MB"
