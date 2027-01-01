"""Turn next-token scores into measurements, and measurements into reward.

The two halves are separate on purpose. ``score_outcomes`` and ``distribution_drift``
need a model's full output. ``score_card`` needs only the raw measurements kept in a
receipt, so anyone can check a reward offline or try another objective.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from itertools import combinations

from .schema import (
    Constraint,
    ConstraintResult,
    ExperimentPlan,
    Measurements,
    Objective,
    Outcome,
    Readout,
    Relation,
    RelationScore,
    ScoreCard,
    ScoreComponent,
    ScoreSet,
)


class UnscorableError(ValueError):
    """The available evidence cannot support the requested score."""


def log_sum_exp(values: Iterable[float]) -> float:
    """Return log Σ exp(v) without overflow."""

    items = list(values)
    if not items:
        raise UnscorableError("An outcome needs at least one score.")
    peak = max(items)
    return peak + math.log(math.fsum(math.exp(value - peak) for value in items))


def log_probabilities(scores: Sequence[float]) -> list[float]:
    """Normalize a complete score vector."""

    total = log_sum_exp(scores)
    return [score - total for score in scores]


def require_complete(scores: Sequence[float], vocabulary_size: int) -> None:
    """Refuse a shortened distribution, which cannot establish any probability."""

    if len(scores) != vocabulary_size:
        raise UnscorableError(
            f"Expected scores for all {vocabulary_size:,} tokens and received {len(scores):,}. "
            "A partial list cannot establish what was left out."
        )
    if not all(math.isfinite(score) for score in scores):
        raise UnscorableError("The model returned a score that is not a finite number.")


def score_outcomes(
    readout: Readout,
    scores: Sequence[float],
    continuation: Callable[[list[int]], float] | None = None,
    *,
    distribution_sha256: str,
) -> ScoreSet:
    """Pool each outcome's members.

    ``continuation(tokens)`` returns log P(tokens[1:] | prefix, tokens[0]) and is needed
    only when an outcome contains a member longer than one token.
    """

    logs = log_probabilities(scores)
    pooled: dict[str, float] = {}
    probabilities: dict[str, float] = {}
    for outcome in readout.outcomes:
        member_logs = []
        for member in outcome.members:
            value = logs[member[0]]
            if len(member) > 1:
                if continuation is None:
                    raise UnscorableError("This worker cannot score multi-token outcomes.")
                value += continuation(member)
            member_logs.append(value)
        probabilities[outcome.id] = math.fsum(math.exp(value) for value in member_logs)
        pooled[outcome.id] = log_sum_exp(
            (scores[member[0]] for member in outcome.members)
            if readout.score_space == "logit"
            else member_logs
        )
    return ScoreSet(
        outcomes=pooled,
        probabilities=probabilities,
        outside_probability=max(0.0, 1.0 - math.fsum(probabilities.values())),
        distribution_sha256=distribution_sha256,
    )


def distribution_drift(
    before: Sequence[float],
    after: Sequence[float],
    excluded: frozenset[int] = frozenset(),
) -> float:
    """Return KL(before ‖ after) in nats over the tokens that are not excluded."""

    kept = [index for index in range(len(before)) if index not in excluded]
    if not kept:
        return 0.0
    first = log_probabilities([before[index] for index in kept])
    second = log_probabilities([after[index] for index in kept])
    total = math.fsum(math.exp(p) * (p - q) for p, q in zip(first, second, strict=True))
    return max(0.0, total)


def outcome_openers(outcomes: Iterable[Outcome]) -> frozenset[int]:
    """Return every token that can start a declared outcome."""

    return frozenset(member[0] for outcome in outcomes for member in outcome.members)


def overlapping_members(
    outcomes: Sequence[Outcome],
) -> tuple[str, str, list[int], list[int]] | None:
    """Find two members where one begins with the other, so their events are not disjoint."""

    flat = [(outcome.id, member) for outcome in outcomes for member in outcome.members]
    for (left_id, left), (right_id, right) in combinations(flat, 2):
        shared = min(len(left), len(right))
        if left[:shared] == right[:shared]:
            return left_id, right_id, left, right
    return None


def comparison_groups(outcome_ids: Iterable[str], relations: Iterable[Relation]) -> list[list[str]]:
    """Return connected components of the comparison graph, in stable order."""

    parent = {outcome_id: outcome_id for outcome_id in outcome_ids}

    def find(item: str) -> str:
        while parent[item] != item:
            item = parent[item]
        return item

    for relation in relations:
        if relation.weight > 0:
            parent[find(relation.a)] = find(relation.b)
    groups: dict[str, list[str]] = {}
    for outcome_id in parent:
        groups.setdefault(find(outcome_id), []).append(outcome_id)
    return sorted(sorted(group) for group in groups.values())


def _relation_score(relation: Relation, measured: Measurements) -> RelationScore:
    def gap(scores: ScoreSet) -> float:
        return scores.outcomes[relation.a] - scores.outcomes[relation.b]

    before = gap(measured.before)
    if relation.goal == "match_source":
        if measured.source is None:
            raise UnscorableError("Matching the source needs a case with a source input.")
        wanted = gap(measured.source)
    elif relation.goal == "reach":
        wanted = relation.amount
    elif relation.goal == "shift":
        wanted = before + relation.amount
    else:
        wanted = before
    return RelationScore(
        a=relation.a,
        b=relation.b,
        goal=relation.goal,
        weight=relation.weight,
        gap_before=before,
        gap_after=gap(measured.after),
        gap_target=wanted,
    )


def score_card(
    objective: Objective | None,
    constraints: Sequence[Constraint],
    measured: Measurements,
) -> ScoreCard:
    """Recompute reward, its components and the limits from raw measurements alone."""

    components: list[ScoreComponent] = []
    for term in objective.distances if objective else []:
        relations = [_relation_score(relation, measured) for relation in term.relations]
        before = math.sqrt(
            math.fsum(r.weight * (r.gap_before - r.gap_target) ** 2 for r in relations)
        )
        after = math.sqrt(
            math.fsum(r.weight * (r.gap_after - r.gap_target) ** 2 for r in relations)
        )
        components.append(
            ScoreComponent(
                id=term.id,
                kind="distance",
                weight=term.weight,
                value=before - after,
                contribution=term.weight * (before - after),
                distance_before=before,
                distance_after=after,
                relations=relations,
            )
        )
    for penalty in objective.penalties if objective else []:
        value = measured.quantities[penalty.quantity]
        components.append(
            ScoreComponent(
                id=penalty.id,
                kind="penalty",
                weight=penalty.weight,
                value=value,
                contribution=-penalty.weight * value,
                quantity=penalty.quantity,
            )
        )
    checks = [
        ConstraintResult(
            id=constraint.id,
            quantity=constraint.quantity,
            value=measured.quantities[constraint.quantity],
            maximum=constraint.maximum,
            satisfied=measured.quantities[constraint.quantity] <= constraint.maximum,
        )
        for constraint in constraints
    ]
    return ScoreCard(
        reward=math.fsum(item.contribution for item in components) if objective else None,
        components=components,
        constraints=checks,
        admissible=all(check.satisfied for check in checks),
    )


def rescore(plan: ExperimentPlan, measured: Measurements) -> ScoreCard:
    """Score stored measurements under a plan's objective and limits."""

    return score_card(plan.objective, plan.constraints, measured)
