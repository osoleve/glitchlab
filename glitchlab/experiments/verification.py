"""Decide whether a worker's numbers can be believed, in one place for every consumer.

A worker sends raw measurements and the reward it says they earn. Nothing here trusts the
reward. It is worked out again from the measurements, and every ranking, search, plot and
export reads the verdict instead of the claim.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from typing import Literal

from pydantic import BaseModel, Field

from .bundle import ExperimentBundle, decode_array
from .canonical import digest_of, sha256_hex
from .schema import (
    AppliedEdit,
    EvidenceReference,
    Measurements,
    ObservationReply,
    Receipt,
    ScoreCard,
    plain,
)
from .scoring import UnscorableError, distribution_drift, outcome_openers, rescore, score_outcomes

#: Reward arithmetic is a handful of float64 operations on numbers both sides hold exactly.
SCORE_TOLERANCE = 1e-9
#: Norms and drifts may have been computed in lower precision before they were written down.
MEASUREMENT_TOLERANCE = 1e-6


class ScoreVerdict(BaseModel):
    """What a worker claimed, what its measurements support, and whether they agree."""

    status: Literal["verified", "disputed", "unverified"] = Field(
        description="Unverified means there was not enough evidence to check, in either direction."
    )
    reward: float | None = Field(
        default=None, description="The reward decisions may use. Absent unless verified."
    )
    admissible: bool = False
    claimed_reward: float | None = None
    recomputed_reward: float | None = None
    measurements_sound: bool = Field(
        default=True,
        description="False when the measurements themselves are in doubt, not only the reward.",
    )
    reasons: list[str] = Field(default_factory=list)


def result_digest(
    edits: Iterable[AppliedEdit],
    measurements: Measurements,
    score: ScoreCard,
    evidence: Iterable[EvidenceReference],
) -> str:
    """Hash what was measured, leaving out timing, run and machine identity."""

    return digest_of(
        {
            "edits": [plain(item) for item in edits],
            "measurements": plain(measurements),
            "score": plain(score),
            "evidence": [plain(item) for item in evidence],
        }
    )


def close(left: float, right: float, tolerance: float = SCORE_TOLERANCE) -> bool:
    """Compare two numbers within a tolerance that is both relative and absolute."""

    return math.isclose(left, right, rel_tol=tolerance, abs_tol=tolerance)


def _score_problems(claimed: ScoreCard, ours: ScoreCard) -> list[str]:
    """Say where a claimed score card departs from the one its measurements give."""

    problems = []
    if claimed.reward is None or ours.reward is None:
        if claimed.reward != ours.reward:
            problems.append(
                "The worker sent a reward, and this experiment has no objective."
                if ours.reward is None
                else f"The worker sent no reward, and the measurements give {ours.reward:+.6f}."
            )
    elif not close(claimed.reward, ours.reward):
        problems.append(
            f"The worker claimed a reward of {claimed.reward:+.6f}. Its own measurements give "
            f"{ours.reward:+.6f}."
        )
    theirs = {item.id: item for item in claimed.components}
    if set(theirs) != {item.id for item in ours.components}:
        problems.append("The reward is made of different parts than the objective asks for.")
    else:
        wrong = [
            item.id
            for item in ours.components
            if not close(theirs[item.id].contribution, item.contribution)
            or not close(theirs[item.id].value, item.value)
        ]
        if wrong:
            problems.append(
                f"{len(wrong)} part{'s' if len(wrong) != 1 else ''} of the reward "
                f"do{'es' if len(wrong) == 1 else ''} not follow from the measurements."
            )
    if claimed.admissible != ours.admissible or {
        item.id: item.satisfied for item in claimed.constraints
    } != {item.id: item.satisfied for item in ours.constraints}:
        problems.append("The worker disagrees about whether this stayed inside the limits.")
    return problems


def _measurement_problems(
    edits: Sequence[AppliedEdit],
    measured: Measurements,
    evidence: Sequence[EvidenceReference] | None,
) -> list[str]:
    """Cross-check numbers that must follow from each other inside one result."""

    problems = []
    places: dict[tuple[int, int, str, int], float] = {}
    for edit in edits:
        place = (edit.layer_index, edit.pass_number, edit.point, edit.position)
        # A skipped edit reports no movement, even where another edit moved the same place.
        places[place] = max(places.get(place, 0.0), edit.displacement_norm)
    quantities = measured.quantities
    cost = math.fsum(size**2 for size in places.values())
    if "edit_cost" in quantities and not close(
        quantities["edit_cost"], cost, MEASUREMENT_TOLERANCE
    ):
        problems.append("The size of the edit does not match how far each place moved.")
    if "edit_norm" in quantities and not close(
        quantities["edit_norm"], math.sqrt(cost), MEASUREMENT_TOLERANCE
    ):
        problems.append("The length of the edit does not match how far each place moved.")
    if "outside_probability" in quantities and not close(
        quantities["outside_probability"],
        measured.after.outside_probability,
        MEASUREMENT_TOLERANCE,
    ):
        problems.append("Two reports of the probability outside every group disagree.")
    held = {item.name: item.sha256 for item in evidence or []}
    expected = {
        "scores/before": measured.before.distribution_sha256,
        "scores/after": measured.after.distribution_sha256,
    }
    for edit in edits:
        name = f"edit/{edit.parameter}/{edit.site}"
        expected[f"{name}/before"] = edit.before_sha256
        expected[f"{name}/after"] = edit.after_sha256
    mislabeled = [name for name, digest in expected.items() if held.get(name, digest) != digest]
    if mislabeled:
        problems.append(f"The array {mislabeled[0]} is not the one the measurements describe.")
    return problems


def judge(
    bundle: ExperimentBundle,
    result: Receipt | ObservationReply,
    *,
    known_problems: Sequence[str] = (),
) -> ScoreVerdict:
    """Check one result against everything it carries.

    ``known_problems`` are doubts about the measurements that were found elsewhere, such as a
    second result for the same trial or an array that does not reproduce a score.
    """

    measured, claimed = result.measurements, result.score
    if measured is None or claimed is None:
        return ScoreVerdict(
            status="unverified",
            claimed_reward=claimed.reward if claimed else None,
            measurements_sound=measured is not None,
            reasons=["The result holds no measurements to check the reward against."],
        )
    evidence = result.evidence
    doubts = [*known_problems, *_measurement_problems(result.edits, measured, evidence)]
    # Steps recorded before their arrays were listed cannot be hashed again.
    checkable = evidence is not None or bundle.plan.retention == "scores"

    def reproduces(score: ScoreCard) -> bool:
        return not checkable or (
            result_digest(result.edits, measured, score, evidence or []) == result.result_sha256
        )

    changed = "The result does not match its own digest, so it changed after it was made."
    try:
        ours = rescore(bundle.plan, measured)
    except (UnscorableError, KeyError) as exc:
        missing = str(exc) if isinstance(exc, UnscorableError) else f"{exc.args[0]} is missing."
        if not reproduces(claimed):
            doubts.append(changed)
        return ScoreVerdict(
            status="disputed" if doubts else "unverified",
            claimed_reward=claimed.reward,
            measurements_sound=not doubts,
            reasons=[*doubts, f"The reward cannot be worked out again. {missing}"],
        )
    score_problems = _score_problems(claimed, ours)
    if not reproduces(claimed):
        if reproduces(ours):
            score_problems.append(
                "With the recalculated score the result matches its digest, so the score was "
                "changed after the worker finished."
            )
        else:
            doubts.append(changed)
    reasons = [*score_problems, *doubts]
    return ScoreVerdict(
        status="disputed" if reasons else "verified",
        reward=None if reasons else ours.reward,
        admissible=ours.admissible and not reasons,
        claimed_reward=claimed.reward,
        recomputed_reward=ours.reward,
        measurements_sound=not doubts,
        reasons=reasons,
    )


def largest_gap(left: Measurements, right: Measurements) -> float:
    """Return the largest difference between two results' group scores and quantities."""

    pairs = [
        (left.before.outcomes, right.before.outcomes),
        (left.after.outcomes, right.after.outcomes),
        (left.quantities, right.quantities),
    ]
    return max(
        (
            abs(first[name] - second[name])
            for first, second in pairs
            for name in set(first) & set(second)
        ),
        default=0.0,
    )


def conflict_problems(
    bundle: ExperimentBundle, kept: Receipt, others: Iterable[Receipt]
) -> list[str]:
    """Say whether second results for one trial cast doubt on the first.

    Different bits are not a dispute. Different numbers are, once they differ by more than the
    tolerance the experiment set for conditions that should be identical.
    """

    tolerance = bundle.plan.numerics.control_tolerance
    worst, disagreeing = 0.0, 0
    for other in others:
        if kept.measurements is None or other.measurements is None:
            disagreeing += 1
            continue
        gap = largest_gap(kept.measurements, other.measurements)
        claims = [item.score.reward if item.score else None for item in (kept, other)]
        same_claim = claims[0] == claims[1] or (
            None not in claims and close(claims[0], claims[1], max(tolerance, SCORE_TOLERANCE))
        )
        if gap > tolerance or not same_claim:
            disagreeing += 1
            worst = max(worst, gap)
    if not disagreeing:
        return []
    size = f" The scores differ by up to {worst:.3g}." if worst else ""
    return [
        f"This trial came back {disagreeing + 1} times with different results, and nothing says "
        f"which is right.{size}"
    ]


def array_problems(
    bundle: ExperimentBundle, receipt: Receipt, read: Callable[[str], bytes]
) -> tuple[list[str], list[str]]:
    """Work group scores and drift out again from the full score arrays, when they were kept.

    Returns what is wrong, then what could not be checked. ``read`` raises ``KeyError`` for an
    array that was not collected.
    """

    wrong: list[str] = []
    unchecked: list[str] = []
    arrays: dict[str, list[float]] = {}
    for item in receipt.evidence:
        try:
            payload = read(item.sha256)
        except KeyError:
            unchecked.append(f"{item.name} was not collected.")
            continue
        if sha256_hex(payload) != item.sha256 or len(payload) != item.bytes:
            wrong.append(f"The array {item.name} does not match its description.")
            continue
        if item.name.startswith("scores/"):
            arrays[item.name] = decode_array(payload, item.dtype)
    measured = receipt.measurements
    if measured is None:
        return wrong, unchecked
    readout = bundle.plan.readout
    plain_tokens = all(len(member) == 1 for item in readout.outcomes for member in item.members)
    for name, claimed in (("scores/before", measured.before), ("scores/after", measured.after)):
        scores = arrays.get(name)
        if scores is None:
            continue
        if len(scores) != bundle.plan.model.vocabulary_size:
            wrong.append(f"{name} does not cover the whole vocabulary.")
        elif plain_tokens:
            ours = score_outcomes(readout, scores, distribution_sha256=claimed.distribution_sha256)
            gap = max(
                (abs(ours.outcomes[key] - value) for key, value in claimed.outcomes.items()),
                default=0.0,
            )
            if gap > MEASUREMENT_TOLERANCE:
                wrong.append(f"The group scores differ from the {name} array by {gap:.3g}.")
        else:
            unchecked.append(f"{name} cannot confirm words longer than one token.")
    if not wrong and {"scores/before", "scores/after"} <= set(arrays):
        before, after = arrays["scores/before"], arrays["scores/after"]
        for quantity, excluded in (
            ("total_drift", frozenset()),
            ("unrelated_drift", outcome_openers(readout.outcomes)),
        ):
            drift = distribution_drift(before, after, excluded)
            if not close(drift, measured.quantities.get(quantity, drift), MEASUREMENT_TOLERANCE):
                wrong.append(f"{quantity} does not follow from the score arrays.")
    return wrong, unchecked
