"""The meaning of a trial, written once against any activation engine."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .activation_engine import ActivationEngine, Location, RunResult, StateEdit, Vector
from .bundle import ExperimentBundle
from .canonical import sha256_hex
from .evidence import array_digest, evidence_payload
from .sampling import random_vector
from .schema import (
    AppliedEdit,
    Case,
    CaseInput,
    ContrastDirection,
    EvidenceReference,
    Measurements,
    ParameterSetting,
    ScoreCard,
    ScoreSet,
    SiteMovement,
    TokenMovement,
    Trial,
)
from .scoring import (
    distribution_drift,
    log_probabilities,
    outcome_openers,
    require_complete,
    rescore,
    score_outcomes,
)
from .verification import result_digest


def _norm(vector: Vector) -> float:
    return math.sqrt(math.fsum(value * value for value in vector))


def _dot(left: Vector, right: Vector) -> float:
    return math.fsum(a * b for a, b in zip(left, right, strict=True))


@dataclass(frozen=True)
class TrialOutcome:
    """Measured results plus any arrays the plan asked to keep."""

    edits: list[AppliedEdit]
    measurements: Measurements
    score: ScoreCard
    evidence: list[EvidenceReference]
    arrays: dict[str, tuple[str, list[int], bytes]]

    def fingerprint(self) -> str:
        """Digest everything measured, leaving out timing and machine identity."""

        return result_digest(self.edits, self.measurements, self.score, self.evidence)


@dataclass
class _Baseline:
    scores: Vector
    measured: ScoreSet
    source: ScoreSet | None = None
    captures: dict[Location, Vector] = field(default_factory=dict)


class TrialRunner:
    """Hold one prepared experiment and run its trials or a controller's actions."""

    def __init__(self, bundle: ExperimentBundle, engine: ActivationEngine) -> None:
        self.bundle = bundle
        self.plan = bundle.plan
        self.engine = engine
        self.model = bundle.plan.model.ref
        self.sites = {site.id: site for site in self.plan.sites}
        self.parameters = {item.id: item for item in self.plan.parameters}
        self.directions = {item.id: item for item in self.plan.directions}
        self.openers = outcome_openers(self.plan.readout.outcomes)
        self._baselines: dict[str, _Baseline] = {}
        self._vectors: dict[tuple[str, str], Vector] = {}
        self._captures: dict[tuple[str, Location], Vector] = {}

    # --- lookups ---------------------------------------------------------------------

    def _location(self, site_id: str, position: int) -> Location:
        site = self.sites[site_id]
        return Location(site.layer_index, site.pass_number, site.point, position)

    def _capture(self, value: CaseInput, location: Location) -> Vector:
        """Read one untouched activation."""

        key = (value.token_sha256, location)
        if key not in self._captures:
            result = self.engine.run(self.model, value.token_ids, readouts=(), captures=[location])
            self._captures[key] = result.captures[location]
        return self._captures[key]

    def _direction(self, direction_id: str, site_id: str) -> Vector:
        """Resolve a direction, measuring it from reference cases when necessary."""

        direction = self.directions[direction_id]
        if not isinstance(direction, ContrastDirection):
            vector = self.bundle.asset(direction.asset)
        else:
            site_id = direction.site or site_id
            if (direction_id, site_id) in self._vectors:
                return self._vectors[(direction_id, site_id)]
            sums = [0.0] * self.plan.model.width
            for case_id in direction.case_ids:
                case = self.bundle.case_by_id[case_id]
                anchor = case.anchors[direction.anchor]
                assert case.source is not None and anchor.source is not None
                toward = self._capture(case.source, self._location(site_id, anchor.source.index))
                away = self._capture(case.target, self._location(site_id, anchor.target.index))
                sums = [total + (y - x) for total, x, y in zip(sums, away, toward, strict=True)]
            vector = [total / len(direction.case_ids) for total in sums]
        if direction.normalize == "unit":
            length = _norm(vector)
            if length == 0:
                raise ValueError(f"Direction {direction_id} has no length, so it has no unit form.")
            vector = [value / length for value in vector]
        self._vectors[(direction_id, site_id)] = vector
        return vector

    # --- scoring ---------------------------------------------------------------------

    def _measure(
        self, tokens: list[int], result: RunResult, readout: int, edits: dict | None
    ) -> tuple[Vector, ScoreSet]:
        scores = result.scores[readout]
        require_complete(scores, self.plan.model.vocabulary_size)

        def continuation(member: list[int]) -> float:
            # The model reads the member's own earlier tokens, with the same edit in place.
            extended = [*tokens[: readout + 1], *member[:-1]]
            positions = [readout + step for step in range(1, len(member))]
            # An edit beyond the readout would land on the continuation, which is not its token.
            kept = {
                location: changes
                for location, changes in (edits or {}).items()
                if location.position <= readout
            }
            extra = self.engine.run(self.model, extended, readouts=positions, edits=kept)
            total = 0.0
            for position, token in zip(positions, member[1:], strict=True):
                require_complete(extra.scores[position], self.plan.model.vocabulary_size)
                total += log_probabilities(extra.scores[position])[token]
            return total

        measured = score_outcomes(
            self.plan.readout, scores, continuation, distribution_sha256=array_digest(scores)
        )
        return scores, measured

    def _watched(self, case: Case) -> dict[str, Location]:
        return {
            item.id: self._location(item.site, case.anchors[item.anchor].target.index)
            for item in self.plan.observations
        }

    def baseline(self, case: Case) -> _Baseline:
        """Score the untouched target, and the untouched source when there is one."""

        known = self._baselines.get(case.id)
        if known is not None:
            return known
        anchor = case.anchors[self.plan.readout.anchor]
        result = self.engine.run(
            self.model,
            case.target.token_ids,
            readouts=[anchor.target.index],
            captures=list(self._watched(case).values()),
        )
        scores, measured = self._measure(case.target.token_ids, result, anchor.target.index, None)
        source = None
        if case.source is not None and anchor.source is not None:
            other = self.engine.run(
                self.model, case.source.token_ids, readouts=[anchor.source.index]
            )
            source = self._measure(case.source.token_ids, other, anchor.source.index, None)[1]
        known = _Baseline(scores, measured, source, result.captures)
        self._baselines[case.id] = known
        return known

    # --- edits -----------------------------------------------------------------------

    def _edits(
        self, case: Case, settings: dict[str, ParameterSetting], *, self_patch: bool
    ) -> tuple[dict[Location, list[StateEdit]], list[tuple[Location, str, str, float]]]:
        """Return the changes to schedule, and every place a setting names.

        An edit of strength zero is named but never scheduled, so it cannot touch the state or
        stop another edit at its place from being an exact copy.
        """

        edits: dict[Location, list[StateEdit]] = {}
        owners: list[tuple[Location, str, str, float]] = []
        for parameter in self.plan.parameters:
            setting = settings[parameter.id]
            anchor = case.anchors[parameter.anchor]
            for site_id in setting.sites:
                location = self._location(site_id, anchor.target.index)
                owners.append((location, parameter.id, site_id, setting.value))
                if self_patch:
                    own = self._capture(case.target, location)
                    edits[location] = [StateEdit("interpolate", 1.0, own)]
                    continue
                if setting.value == 0:
                    continue
                if parameter.operation == "interpolate":
                    source = case.anchors[parameter.source_anchor or parameter.anchor].source
                    if case.source is None or source is None:
                        raise ValueError(f"Case {case.id} has no source input to patch from.")
                    vector = self._capture(
                        case.source,
                        self._location(parameter.source_site or site_id, source.index),
                    )
                    edit = StateEdit("interpolate", setting.value, vector)
                elif parameter.operation == "add_direction":
                    assert parameter.direction is not None
                    edit = StateEdit(
                        "add", setting.value, self._direction(parameter.direction, site_id)
                    )
                else:
                    edit = StateEdit("attenuate", setting.value)
                edits.setdefault(location, []).append(edit)
        return edits, owners

    def run(self, trial: Trial) -> TrialOutcome:
        """Run one trial from the original state and score it."""

        case = self.bundle.case_by_id[trial.case]
        baseline = self.baseline(case)
        readout = case.anchors[self.plan.readout.anchor].target.index
        watched = self._watched(case)
        edits: dict[Location, list[StateEdit]] = {}
        owners: list[tuple[Location, str, str, float]] = []
        if trial.condition != "untouched":
            edits, owners = self._edits(
                case, trial.settings, self_patch=trial.condition == "self_patch"
            )
        # A place without a scheduled change still has to report the state that arrived there.
        idle = [location for location, *_ in owners if location not in edits]
        request = {"readouts": [readout], "captures": [*watched.values(), *idle]}
        tokens = case.target.token_ids
        result = self.engine.run(self.model, tokens, edits=edits, **request)
        if trial.condition == "random_direction":
            # Same places and same distances as the real edit, in a direction that means nothing.
            edits = {
                location: [
                    StateEdit(
                        "add",
                        1.0,
                        random_vector(
                            trial.seed,
                            f"{location.layer_index}/{location.pass_number}/"
                            f"{location.point}/{location.position}",
                            len(before),
                            _norm([y - x for x, y in zip(before, after, strict=True)]),
                        ),
                    )
                ]
                for location, (before, after) in result.applied.items()
            }
            result = self.engine.run(self.model, tokens, edits=edits, **request)
        scores, after_scores = self._measure(tokens, result, readout, edits or None)

        applied = []
        arrays: dict[str, tuple[str, list[int], bytes]] = {}
        evidence: list[EvidenceReference] = []

        def keep(name: str, values: Vector) -> None:
            payload = evidence_payload(values)
            digest = sha256_hex(payload)
            arrays[digest] = ("float64", [len(values)], payload)
            evidence.append(
                EvidenceReference(
                    name=name,
                    sha256=digest,
                    dtype="float64",
                    shape=[len(values)],
                    bytes=len(payload),
                )
            )

        cost_parts = []
        for before, after in result.applied.values():
            cost_parts.append(math.fsum((y - x) ** 2 for x, y in zip(before, after, strict=True)))
        for location, parameter_id, site_id, value in owners:
            if value == 0 and trial.condition != "self_patch":
                arrived = result.applied.get(location, (result.captures.get(location),))[0]
                before = after = arrived
            else:
                before, after = result.applied[location]
            applied.append(
                AppliedEdit(
                    parameter=parameter_id,
                    site=site_id,
                    layer_index=location.layer_index,
                    pass_number=location.pass_number,
                    point=location.point,
                    position=location.position,
                    token_id=tokens[location.position],
                    value=value,
                    displacement_norm=_norm([y - x for x, y in zip(before, after, strict=True)]),
                    before_sha256=array_digest(before),
                    after_sha256=array_digest(after),
                )
            )
            if self.plan.retention != "scores":
                keep(f"edit/{parameter_id}/{site_id}/before", before)
                keep(f"edit/{parameter_id}/{site_id}/after", after)

        observations = {}
        for observation in self.plan.observations:
            location = watched[observation.id]
            before, after = baseline.captures[location], result.captures[location]
            movement: dict[str, float] = {}
            if observation.direction:
                axis = self._direction(observation.direction, observation.site)
                length = _norm(axis)
                if length == 0:
                    raise ValueError("A direction of zero length cannot be projected onto.")
                movement = {
                    "projection_before": _dot(before, axis) / length,
                    "projection_after": _dot(after, axis) / length,
                }
            observations[observation.id] = SiteMovement(
                norm_before=_norm(before),
                norm_after=_norm(after),
                displacement_norm=_norm([y - x for x, y in zip(before, after, strict=True)]),
                **movement,
            )
            if self.plan.retention != "scores":
                keep(f"observe/{observation.id}/before", before)
                keep(f"observe/{observation.id}/after", after)
        if self.plan.retention == "distributions":
            keep("scores/before", baseline.scores)
            keep("scores/after", scores)

        cost = math.fsum(cost_parts)
        measured = Measurements(
            score_space=self.plan.readout.score_space,
            before=baseline.measured,
            after=after_scores,
            source=baseline.source,
            quantities={
                "edit_cost": cost,
                "edit_norm": math.sqrt(cost),
                "total_drift": distribution_drift(baseline.scores, scores),
                "unrelated_drift": distribution_drift(baseline.scores, scores, self.openers),
                "outside_probability": after_scores.outside_probability,
            },
            observations=observations,
            top_tokens=self._movements(baseline.scores, scores),
        )
        return TrialOutcome(
            edits=applied,
            measurements=measured,
            score=rescore(self.plan, measured),
            evidence=evidence,
            arrays=arrays,
        )

    def _movements(self, before: Vector, after: Vector) -> list[TokenMovement]:
        first = [math.exp(value) for value in log_probabilities(before)]
        second = [math.exp(value) for value in log_probabilities(after)]
        ranked = sorted(
            range(len(before)), key=lambda token: (-max(first[token], second[token]), token)
        )
        return [
            TokenMovement(
                token_id=token,
                text=self.engine.token_text(self.model, token),
                score_before=before[token],
                score_after=after[token],
                probability_before=first[token],
                probability_after=second[token],
            )
            for token in ranked[: self.plan.readout.top_tokens]
        ]
