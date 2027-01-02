"""Read results back: tables, control checks, comparisons and a portable archive.

Nothing here talks to a worker. Everything is derived from the bundle and its receipts, so
the same code reads a run on the machine that made it or from an archive years later.
"""

from __future__ import annotations

import io
import json
import statistics
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Literal

from pydantic import BaseModel, Field

from .bundle import BundleError, ExperimentBundle, decode_array, read_archive, verify_files
from .canonical import canonical_bytes, digest_of, sha256_hex
from .evidence import megabytes
from .library import LIVE_STATUSES, ExperimentLibrary, RunEventRecord, RunSummary
from .schema import (
    ActionParameter,
    Case,
    ContrastDirection,
    ExperimentPlan,
    ParameterSetting,
    Receipt,
    ScoreSet,
    Site,
    SiteMovement,
    Trial,
    plain,
)
from .scoring import log_probabilities, score_outcomes
from .verification import ScoreVerdict, conflict_problems, judge

ARCHIVE_LIMIT = 1024 * 1024 * 1024
GOALS = {
    "match_source": "match the source",
    "reach": "reach {amount:g}",
    "shift": "shift by {amount:g}",
    "hold": "stay put",
}
QUANTITY_LABELS = {
    "edit_cost": "Squared size of the edit",
    "edit_norm": "Size of the edit",
    "total_drift": "Change in the whole prediction",
    "unrelated_drift": "Change in unrelated words",
    "outside_probability": "Probability outside every word group",
}


class SiteView(BaseModel):
    """One place in the model."""

    id: str
    label: str
    layer_index: int
    pass_number: int
    point: str
    point_label: str


class ParameterView(BaseModel):
    """One control, with the sites and range it allows."""

    id: str
    label: str
    operation: str
    anchor: str
    anchor_label: str
    sites: list[str]
    site_mode: str
    minimum: float
    maximum: float
    values: list[float]
    source_place: str | None = None


class ObservationView(BaseModel):
    """One place whose activation every trial measures without changing it."""

    id: str
    label: str
    site: str
    anchor: str
    anchor_label: str
    projected: bool


class CaseView(BaseModel):
    """One case in words."""

    id: str
    split: str
    family: str
    target: str
    source: str | None
    target_tokens: list[str] = Field(default_factory=list)
    source_tokens: list[str] = Field(default_factory=list)
    anchors: dict[str, dict[str, int | None]]


class RelationView(BaseModel):
    """One comparison the objective makes."""

    term: str
    a: str
    b: str
    goal: str
    amount: float
    weight: float
    sentence: str


class ExperimentView(BaseModel):
    """An experiment described for people, from its bundle alone."""

    digest: str
    question_digest: str
    title: str
    question: str
    model: str
    simulated: bool
    score_space: str
    readout_anchor: str
    sites: list[SiteView]
    parameters: list[ParameterView]
    outcomes: dict[str, str]
    cases: list[CaseView]
    relations: list[RelationView]
    components: dict[str, str]
    constraints: dict[str, str]
    observations: dict[str, str]
    watched: list[ObservationView]
    has_objective: bool
    retention: str
    strategy: str
    trials: int
    aspects: dict[str, str]


class TrialRow(BaseModel):
    """One trial, compact enough to list thousands."""

    index: int
    key: str
    case: str
    condition: str
    pair: str
    draw: int
    seed: int = 0
    settings: dict[str, ParameterSetting]
    status: Literal["completed", "failed", "unscorable", "waiting"]
    error: str | None = None
    verdict: ScoreVerdict | None = None
    reward: float | None = Field(default=None, description="Present only when it was verified.")
    admissible: bool = True
    contributions: dict[str, float] = Field(default_factory=dict)
    outcomes: dict[str, float] = Field(default_factory=dict)
    probabilities: dict[str, float] = Field(default_factory=dict)
    quantities: dict[str, float] = Field(default_factory=dict)
    observations: dict[str, SiteMovement] = Field(default_factory=dict)


class Baseline(BaseModel):
    """The untouched scores one case is compared with."""

    before: ScoreSet
    source: ScoreSet | None = None


class ControlCheck(BaseModel):
    """Whether one kind of control behaved."""

    kind: Literal["self_patch", "zero_strength", "random_direction"]
    passed: int
    total: int
    worst: float
    ok: bool
    message: str


class SettingSummary(BaseModel):
    """One setting averaged over every case it was tried on."""

    settings: dict[str, ParameterSetting]
    cases: int
    left_out: int = Field(default=0, description="Cases with no verified reward here.")
    mean_reward: float
    lowest_reward: float
    highest_reward: float
    admissible: bool
    trials: list[int]


class WordScore(BaseModel):
    """One word in a group, with the raw score of its first token."""

    token_ids: list[int]
    text: str | None = None
    before: float
    after: float


class GroupScore(BaseModel):
    """One word group worked out again from the raw scores of its tokens."""

    id: str
    label: str
    words: list[WordScore]
    before: float = Field(description="Pooled again here from the words above.")
    after: float
    recorded_before: float
    recorded_after: float


class TrialScores(BaseModel):
    """Where one trial's group scores came from."""

    score_space: str
    groups: list[GroupScore]
    unavailable: str | None = Field(
        default=None, description="Why the raw scores cannot be shown, when they cannot."
    )


class RunResults(BaseModel):
    """Everything the results view needs."""

    run: RunSummary
    experiment: ExperimentView
    rows: list[TrialRow]
    baselines: dict[str, Baseline]
    controls: list[ControlCheck]
    settings: list[SettingSummary]
    remarks: list[str]


class AspectDifference(BaseModel):
    """One part of two experiments that is not the same."""

    aspect: str
    left: str
    right: str


class MatchedTrial(BaseModel):
    """The same trial in two runs."""

    label: str
    left: int
    right: int
    left_reward: float | None
    right_reward: float | None
    left_verdict: ScoreVerdict
    right_verdict: ScoreVerdict
    basis: Literal["requested", "performed"] = Field(
        description="Requested trials ask for the same edits. Performed trials ask for different "
        "ones, and come to the same computation once edits of strength zero are skipped."
    )
    trusted: bool = Field(description="False when either measurement is in doubt.")
    largest_difference: float
    identical: bool


class RunComparison(BaseModel):
    """Two runs side by side."""

    left: RunSummary
    right: RunSummary
    same_experiment: bool
    same_question: bool
    differences: list[AspectDifference]
    matched: list[MatchedTrial]
    unmatched_left: int
    unmatched_right: int
    ambiguous: int = 0
    largest_difference: float
    remarks: list[str]


# --- describing ------------------------------------------------------------------------


def _labels(bundle: ExperimentBundle) -> dict[str, str]:
    labels = bundle.manifest.annotations.get("labels", {})
    return {str(key): str(value) for key, value in labels.items()} if labels else {}


def _point_text(site: Site, labels: dict[str, str]) -> str:
    """Name the point in a layer, from the model's own words when the bundle kept them."""

    known = labels.get(site.id, "").split(" · ")
    return known[2] if len(known) == 3 else site.point


def site_text(site: Site, labels: dict[str, str]) -> str:
    """Name one place in full. Two points in the same layer must never read the same."""

    return f"Layer {site.layer_index} · pass {site.pass_number} · {_point_text(site, labels)}"


def _relation_sentence(a: str, b: str, goal: str, amount: float) -> str:
    return f"{a} − {b} should {GOALS[goal].format(amount=amount)}"


def _anchor_words(plan: ExperimentPlan) -> dict[str, str]:
    """Name every token rule the way a person would."""
    return {
        anchor.id: (
            "the last token"
            if anchor.rule.kind == "last_token"
            else f"“{anchor.rule.text}”"
            if anchor.rule.kind == "text_match"
            else f"token {anchor.rule.index}"
        )
        for anchor in plan.anchors
    }


def aspects(bundle: ExperimentBundle) -> dict[str, str]:
    """Summarize each part of an experiment in a line, so two can be compared by eye."""

    plan, labels = bundle.plan, _labels(bundle)
    sites = {site.id: site_text(site, labels) for site in plan.sites}
    anchors = _anchor_words(plan)
    words = {
        "interpolate": "move toward the source",
        "add_direction": "add a direction",
        "attenuate": "turn down",
    }

    def positions(anchor: str, side: str = "target") -> str:
        """Say which token indexes an anchor landed on, over every case."""

        found = set()
        for case in bundle.cases:
            resolved = case.anchors.get(anchor)
            place = getattr(resolved, side) if resolved else None
            if place is not None:
                found.add(place.index)
        ordered = sorted(found)
        if not ordered:
            return ""
        named = ", ".join(str(index) for index in ordered[:6])
        more = f" and {len(ordered) - 6} more" if len(ordered) > 6 else ""
        return f" (token {named}{more})"

    def toward(item: ActionParameter) -> str:
        if item.operation != "interpolate":
            return ""
        anchor = item.source_anchor or item.anchor
        where = sites[item.source_site] if item.source_site else "the same place"
        return f", source read at {anchors[anchor]}{positions(anchor, 'source')}, {where}"

    splits: dict[str, int] = defaultdict(int)
    for case in bundle.cases:
        splits[case.split] += 1
    edits = [
        f"{words[item.operation]} at {anchors[item.anchor]}{positions(item.anchor)}, "
        f"{', '.join(sites[site] for site in item.sites)}"
        f"{' together' if item.site_mode == 'together' else ''}, "
        f"from {item.minimum:g} to {item.maximum:g}{toward(item)}"
        for item in plan.parameters
    ]
    strengths = [
        ", ".join(f"{value:g}" for value in plan.strategy.values.get(item.id, []))
        for item in plan.parameters
    ]
    goals = []
    for term in plan.objective.distances if plan.objective else []:
        for relation in term.relations:
            sentence = _relation_sentence(
                labels.get(relation.a, relation.a),
                labels.get(relation.b, relation.b),
                relation.goal,
                relation.amount,
            )
            goals.append(f"{sentence} (×{relation.weight * term.weight:g})")
    for penalty in plan.objective.penalties if plan.objective else []:
        goals.append(f"{QUANTITY_LABELS[penalty.quantity]} costs {penalty.weight:g} per unit")
    strategy = {
        "grid": "every combination",
        "one_at_a_time": "one edit at a time",
        "random": f"{plan.strategy.samples} random settings",
    }[plan.strategy.kind]
    controls = []
    if plan.controls.self_patch:
        controls.append("self-patch")
    if plan.controls.random_direction_draws:
        draws = plan.controls.random_direction_draws
        controls.append(f"{draws} random push{'es' if draws != 1 else ''} at each setting")
    return {
        "Model": f"{plan.model.ref} ({plan.model.checkpoint_digest[:12]})",
        "Cases": ", ".join(
            f"{count} {split.replace('_', '-')}" for split, count in sorted(splits.items())
        ),
        "Case contents": digest_of([plain(case) for case in bundle.cases])[:12],
        "Edits": "; ".join(edits) or "none",
        "Strengths": "; ".join(item or "chosen at random" for item in strengths) or "none",
        "Word groups": "; ".join(
            f"{labels.get(item.id, item.id)} ({len(item.members)} words, {item.id[-6:]})"
            for item in plan.readout.outcomes
        )
        or "none",
        "Scores read at": f"{anchors[plan.readout.anchor]}{positions(plan.readout.anchor)}",
        "Watched": "; ".join(
            f"{anchors[item.anchor]}{positions(item.anchor)}, {sites[item.site]}"
            for item in plan.observations
        )
        or "nothing",
        "Objective": "; ".join(goals) or "none",
        "Limits": "; ".join(
            f"{QUANTITY_LABELS[item.quantity]} at most {item.maximum:g}"
            for item in plan.constraints
        )
        or "none",
        "Settings tried": strategy,
        "Controls": ", ".join(controls) or "untouched only",
        "Seed": str(plan.strategy.seed),
        "Evidence kept": plan.retention,
    }


def _in_model_order(plan: ExperimentPlan) -> list[ActionParameter]:
    """List edits by when they first act, so the cause is read before what follows it."""

    sites = {site.id: site for site in plan.sites}
    # Layers past the repeated ones run once, after every pass, though their pass number is 1.
    repeated = max((site.layer_index for site in plan.sites if site.pass_number > 1), default=None)

    def when(item: ActionParameter) -> tuple[bool, int, int]:
        site = sites[item.sites[0]]
        late = repeated is not None and site.layer_index > repeated
        return late, site.pass_number, site.layer_index

    return sorted(plan.parameters, key=when)


def describe_experiment(
    bundle: ExperimentBundle, tokens: dict[str, list[str]] | None = None
) -> ExperimentView:
    """Describe a bundle in words, optionally with token text for each input."""

    plan, labels, notes = bundle.plan, _labels(bundle), bundle.manifest.annotations
    components: dict[str, str] = {}
    relations = []
    if plan.objective:
        for term in plan.objective.distances:
            components[term.id] = labels.get(term.id, term.id)
            for relation in term.relations:
                a, b = labels.get(relation.a, relation.a), labels.get(relation.b, relation.b)
                relations.append(
                    RelationView(
                        term=term.id,
                        a=relation.a,
                        b=relation.b,
                        goal=relation.goal,
                        amount=relation.amount,
                        weight=relation.weight,
                        sentence=_relation_sentence(a, b, relation.goal, relation.amount),
                    )
                )
        for penalty in plan.objective.penalties:
            components[penalty.id] = QUANTITY_LABELS[penalty.quantity]
    order = {name: index for index, name in enumerate(notes.get("case_order") or [])}

    def view(case: Case) -> CaseView:
        return CaseView(
            id=case.id,
            split=case.split,
            family=case.family,
            target=case.target.text,
            source=case.source.text if case.source else None,
            target_tokens=(tokens or {}).get(case.target.text, []),
            source_tokens=(tokens or {}).get(case.source.text, []) if case.source else [],
            anchors={
                name: {
                    "target": resolved.target.index,
                    "source": resolved.source.index if resolved.source else None,
                }
                for name, resolved in case.anchors.items()
            },
        )

    words = _anchor_words(plan)
    sites = {site.id: site_text(site, labels) for site in plan.sites}
    # Word groups follow the goals, and the goals follow their weight.
    relations.sort(key=lambda item: -item.weight)
    outcomes = list(
        dict.fromkeys(
            [name for item in relations for name in (item.a, item.b)]
            + [item.id for item in plan.readout.outcomes]
        )
    )
    return ExperimentView(
        digest=bundle.digest,
        question_digest=bundle.manifest.question_digest,
        title=str(notes.get("title") or "Experiment"),
        question=str(notes.get("question") or ""),
        model=plan.model.ref,
        simulated=bool(notes.get("simulated", False)),
        score_space=plan.readout.score_space,
        readout_anchor=plan.readout.anchor,
        sites=[
            SiteView(
                id=site.id,
                label=sites[site.id],
                layer_index=site.layer_index,
                pass_number=site.pass_number,
                point=site.point,
                point_label=_point_text(site, labels),
            )
            for site in plan.sites
        ],
        parameters=[
            ParameterView(
                id=item.id,
                label=labels.get(item.id, item.id),
                operation=item.operation,
                anchor=item.anchor,
                anchor_label=words[item.anchor],
                sites=item.sites,
                site_mode=item.site_mode,
                minimum=item.minimum,
                maximum=item.maximum,
                values=plan.strategy.values.get(item.id, []),
                source_place=(
                    f"{words[item.source_anchor or item.anchor]}"
                    f"{f', {sites[item.source_site]}' if item.source_site else ''}"
                    if item.operation == "interpolate"
                    else None
                ),
            )
            for item in _in_model_order(plan)
        ],
        outcomes={name: labels.get(name, name) for name in outcomes},
        cases=[
            view(case)
            for case in sorted(
                bundle.cases, key=lambda item: (order.get(item.id, len(order)), item.id)
            )
        ],
        relations=relations,
        components=components,
        constraints={
            item.id: f"{QUANTITY_LABELS[item.quantity]} at most {item.maximum:g}"
            for item in plan.constraints
        },
        observations={item.id: labels.get(item.id, item.id) for item in plan.observations},
        watched=[
            ObservationView(
                id=item.id,
                label=labels.get(item.id, item.id),
                site=item.site,
                anchor=item.anchor,
                anchor_label=words[item.anchor],
                projected=item.direction is not None,
            )
            for item in plan.observations
        ],
        has_objective=plan.objective is not None,
        retention=plan.retention,
        strategy=plan.strategy.kind,
        trials=len(bundle.trials),
        aspects=aspects(bundle),
    )


# --- reading a run ---------------------------------------------------------------------


@dataclass
class RunRecord:
    """One run with everything that bears on whether its results can be believed."""

    run: RunSummary
    bundle: ExperimentBundle
    receipts: list[Receipt]
    conflicts: list[Receipt] = field(default_factory=list)
    doubts: dict[str, list[str]] = field(default_factory=dict)

    @cached_property
    def verdicts(self) -> dict[str, ScoreVerdict]:
        """Judge every receipt once. All readers of a run share these."""

        others: dict[str, list[Receipt]] = defaultdict(list)
        for item in self.conflicts:
            others[item.trial_key].append(item)
        return {
            receipt.trial_key: judge(
                self.bundle,
                receipt,
                known_problems=list(
                    dict.fromkeys(
                        [
                            *conflict_problems(self.bundle, receipt, others[receipt.trial_key]),
                            *self.doubts.get(receipt.trial_key, []),
                        ]
                    )
                ),
            )
            for receipt in self.receipts
        }


def load_record(library: ExperimentLibrary, run_id: str) -> RunRecord:
    """Read one run from the library."""

    run = library.run(run_id)
    return RunRecord(
        run,
        library.bundle(run.experiment_digest),
        library.receipts(run_id),
        library.conflicts(run_id),
        library.disputes(run_id),
    )


def trial_row(
    key: str, trial: Trial, receipt: Receipt | None, verdict: ScoreVerdict | None
) -> TrialRow:
    """Flatten one receipt, or show that it has not arrived."""

    row = TrialRow(
        index=trial.index,
        key=key,
        case=trial.case,
        condition=trial.condition,
        pair=trial.pair,
        draw=trial.draw,
        seed=trial.seed,
        settings=trial.settings,
        status=receipt.status if receipt else "waiting",
        error=receipt.error if receipt else None,
    )
    if receipt and receipt.measurements and receipt.score and verdict:
        measured = receipt.measurements
        row.verdict = verdict
        row.reward = verdict.reward
        row.admissible = verdict.admissible
        if verdict.status == "verified":
            row.contributions = {item.id: item.contribution for item in receipt.score.components}
        row.outcomes = measured.after.outcomes
        row.probabilities = measured.after.probabilities
        row.quantities = dict(measured.quantities)
        row.observations = measured.observations
    return row


def check_controls(plan: ExperimentPlan, receipts: Iterable[Receipt]) -> list[ControlCheck]:
    """Ask whether conditions that should change nothing did. Pass only undisputed receipts."""

    checks = []
    tolerance = plan.numerics.control_tolerance
    groups: dict[str, list[Receipt]] = {"self_patch": [], "zero_strength": []}
    for receipt in receipts:
        if receipt.measurements is None:
            continue
        if receipt.trial.condition == "self_patch":
            groups["self_patch"].append(receipt)
        elif receipt.trial.condition == "edit" and not any(
            setting.value for setting in receipt.trial.settings.values()
        ):
            groups["zero_strength"].append(receipt)
    names = {"self_patch": "Self-patches", "zero_strength": "Zero-strength edits"}
    for kind, found in groups.items():
        if not found:
            continue
        moved = []
        for receipt in found:
            measured = receipt.measurements
            assert measured is not None
            gaps = [
                abs(measured.after.outcomes[name] - value)
                for name, value in measured.before.outcomes.items()
            ]
            moved.append(max([*gaps, measured.quantities["total_drift"]]))
        passed = sum(value <= tolerance for value in moved)
        checks.append(
            ControlCheck(
                kind=kind,
                passed=passed,
                total=len(found),
                worst=max(moved),
                ok=passed == len(found),
                message=(
                    f"{names[kind]} changed nothing, as they should."
                    if passed == len(found)
                    else f"{names[kind]} changed the scores by up to {max(moved):.3g}. "
                    "Something other than the edit is affecting these results."
                ),
            )
        )
    return checks


def compare_with_random(best: SettingSummary, rows: list[TrialRow]) -> ControlCheck | None:
    """Ask whether the best setting does better than equally large pushes in random directions."""

    drawn: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        if (
            row.condition == "random_direction"
            and row.reward is not None
            and row.settings == best.settings
        ):
            drawn[row.case].append(row.reward)
    real = {row.case: row.reward for row in rows if row.index in set(best.trials)}
    margins = [
        reward - max(drawn[case])
        for case, reward in real.items()
        if reward is not None and drawn.get(case)
    ]
    if not margins:
        return None
    beaten = sum(margin > 0 for margin in margins)
    where = (
        ("It did" if beaten else "It did not")
        if len(margins) == 1
        else f"It did on {beaten} of {len(margins)} cases"
    )
    return ControlCheck(
        kind="random_direction",
        passed=beaten,
        total=len(margins),
        worst=min(margins),
        ok=beaten == len(margins),
        message=f"The best edit should beat random pushes of the same size. {where}.",
    )


def read_results(record: RunRecord, tokens: dict[str, list[str]] | None = None) -> RunResults:
    """Derive the whole results view from a bundle and its receipts."""

    run, bundle, verdicts = record.run, record.bundle, record.verdicts
    by_key = {receipt.trial_key: receipt for receipt in record.receipts}
    rows = [
        trial_row(key, trial, by_key.get(key), verdicts.get(key))
        for key, trial in bundle.trial_by_key.items()
    ]
    rows.sort(key=lambda row: row.index)
    receipts = [
        receipt for receipt in record.receipts if verdicts[receipt.trial_key].measurements_sound
    ]
    baselines: dict[str, Baseline] = {}
    for receipt in receipts:
        if receipt.measurements and receipt.trial.case not in baselines:
            baselines[receipt.trial.case] = Baseline(
                before=receipt.measurements.before, source=receipt.measurements.source
            )
    grouped: dict[str, list[TrialRow]] = defaultdict(list)
    unusable: dict[str, int] = defaultdict(int)
    for row in rows:
        if row.condition == "edit":
            key = digest_of({name: plain(item) for name, item in row.settings.items()})
            if row.reward is None:
                unusable[key] += 1
            else:
                grouped[key].append(row)
    settings = [
        SettingSummary(
            settings=group[0].settings,
            cases=len(group),
            left_out=unusable[key],
            mean_reward=statistics.fmean(row.reward or 0.0 for row in group),
            lowest_reward=min(row.reward or 0.0 for row in group),
            highest_reward=max(row.reward or 0.0 for row in group),
            admissible=all(row.admissible for row in group),
            trials=[row.index for row in group],
        )
        for key, group in grouped.items()
    ]
    # An average that is missing cases cannot be ranked against one that has them all.
    settings.sort(
        key=lambda item: (
            bool(item.left_out),
            not item.admissible,
            -item.mean_reward,
            item.trials[0],
        )
    )

    controls = check_controls(bundle.plan, receipts)
    if settings and not settings[0].left_out:
        against_random = compare_with_random(settings[0], rows)
        if against_random:
            controls.append(against_random)

    remarks = []
    searched = {row.case for row in rows}
    if run.simulated:
        remarks.append("These numbers come from a small simulated network, not a language model.")
    if len(searched) == 1:
        remarks.append("This is one case. It shows what can happen, not what usually happens.")
    if len(settings) > 1:
        remarks.append(
            f"The best of {len(settings)} settings was picked after seeing all of them, so its "
            "reward is optimistic. Held-out cases give a fairer number."
        )
    disputed = [row for row in rows if row.verdict and row.verdict.status == "disputed"]
    if disputed:
        which = ", ".join(str(row.index) for row in disputed[:8])
        remarks.insert(
            0,
            f"{len(disputed)} trial{'s are' if len(disputed) != 1 else ' is'} disputed "
            f"({which}{' and more' if len(disputed) > 8 else ''}). "
            f"{'Their rewards are' if len(disputed) != 1 else 'Its reward is'} left out of every "
            "ranking, average and plot. Open one to see what does not add up.",
        )
    unverified = sum(bool(row.verdict and row.verdict.status == "unverified") for row in rows)
    if unverified:
        remarks.insert(
            0,
            f"{unverified} reward{'s' if unverified != 1 else ''} could not be checked, and "
            f"{'are' if unverified != 1 else 'is'} left out.",
        )
    missing = sum(row.status == "waiting" for row in rows)
    if missing and run.status not in LIVE_STATUSES:
        remarks.append(f"{missing} of {len(rows)} trials have no result.")
    failed = sum(row.status == "failed" for row in rows)
    if failed:
        remarks.append(
            f"{failed} trial{'s' if failed != 1 else ''} failed and "
            f"{'are' if failed != 1 else 'is'} left out."
        )
    unscorable = sum(row.status == "unscorable" for row in rows)
    if unscorable:
        remarks.append(
            f"{unscorable} trial{'s' if unscorable != 1 else ''} ran but could not be scored, and "
            f"{'are' if unscorable != 1 else 'is'} left out."
        )
    if run.conflicts:
        remarks.append(
            f"The worker sent {run.conflicts} different result"
            f"{'s' if run.conflicts != 1 else ''} for trials that already had one. The first "
            "was kept, and both are in the export."
        )
    if run.evidence_missing:
        remarks.append(
            f"{run.evidence_missing} promised array{'s' if run.evidence_missing != 1 else ''} "
            f"never arrived. {megabytes(run.evidence_bytes)} were expected in all. The scores do "
            "not depend on them."
        )
    return RunResults(
        run=run,
        experiment=describe_experiment(bundle, tokens),
        rows=rows,
        baselines=baselines,
        controls=controls,
        settings=settings,
        remarks=remarks,
    )


def trial_scores(
    bundle: ExperimentBundle, receipt: Receipt, read: Callable[[str], bytes]
) -> TrialScores:
    """Trace every group score back to the raw scores of its words.

    ``read`` raises ``KeyError`` for an array that was never collected.
    """

    readout, measured = bundle.plan.readout, receipt.measurements
    empty = TrialScores(score_space=readout.score_space, groups=[])
    if measured is None:
        return empty.model_copy(update={"unavailable": "This trial measured nothing."})
    if any(len(member) > 1 for item in readout.outcomes for member in item.members):
        why = "Words longer than one token need scores that are not kept."
        return empty.model_copy(update={"unavailable": why})
    held = {item.name: item for item in receipt.evidence}
    if not {"scores/before", "scores/after"} <= set(held):
        why = (
            "This experiment did not keep its next-token scores. Set Evidence to keep to "
            "distributions to see them."
        )
        return empty.model_copy(update={"unavailable": why})
    try:
        before, after = (
            decode_array(read(held[name].sha256), held[name].dtype)
            for name in ("scores/before", "scores/after")
        )
    except KeyError:
        why = "The next-token scores for this trial never arrived."
        return empty.model_copy(update={"unavailable": why})
    labels = _labels(bundle)
    texts = bundle.manifest.annotations.get("words", {})
    pooled = [
        score_outcomes(readout, scores, distribution_sha256=claim.distribution_sha256).outcomes
        for scores, claim in ((before, measured.before), (after, measured.after))
    ]
    if readout.score_space == "log_probability":
        before, after = log_probabilities(before), log_probabilities(after)
    return TrialScores(
        score_space=readout.score_space,
        groups=[
            GroupScore(
                id=item.id,
                label=labels.get(item.id, item.id),
                words=[
                    WordScore(
                        token_ids=member,
                        text=texts.get(",".join(map(str, member))),
                        before=before[member[0]],
                        after=after[member[0]],
                    )
                    for member in item.members
                ],
                before=pooled[0][item.id],
                after=pooled[1][item.id],
                recorded_before=measured.before.outcomes[item.id],
                recorded_after=measured.after.outcomes[item.id],
            )
            for item in readout.outcomes
        ],
    )


# --- comparing runs --------------------------------------------------------------------


def _trial_identity(bundle: ExperimentBundle, trial: Trial, *, performed: bool = False) -> str:
    """Name a trial by what it asks for, so experiments with different digests can be matched.

    With ``performed``, edits of strength zero are left out, because they compute nothing. Two
    trials can ask for different things and still perform the same computation.
    """

    plan, case = bundle.plan, bundle.case_by_id[trial.case]
    sites = {site.id: [site.layer_index, site.pass_number, site.point] for site in plan.sites}
    parameters = {item.id: item for item in plan.parameters}
    directions = {item.id: item for item in plan.directions}
    control = trial.condition == "self_patch"

    def position(anchor: str, side: str = "target") -> int | None:
        resolved = getattr(case.anchors[anchor], side)
        return resolved.index if resolved else None

    def direction(name: str | None) -> Any:
        if name is None:
            return None
        found = directions[name]
        if isinstance(found, ContrastDirection):
            return {
                "references": [
                    [
                        plain(bundle.case_by_id[item].target),
                        plain(bundle.case_by_id[item].source),
                        plain(bundle.case_by_id[item].anchors[found.anchor]),
                    ]
                    for item in found.case_ids
                ],
                "normalize": found.normalize,
                "site": sites.get(found.site or ""),
            }
        return {"normalize": found.normalize, "array": found.asset}

    def edit(name: str, setting: ParameterSetting) -> dict[str, Any]:
        item = parameters[name]
        where = {
            "position": position(item.anchor),
            "sites": sorted(sites[site] for site in setting.sites),
        }
        if control:
            # A self-patch copies each place onto itself, whatever the edit would have done.
            return where
        source = None
        if item.operation == "interpolate":
            source = [
                position(item.source_anchor or item.anchor, "source"),
                sites.get(item.source_site or ""),
            ]
        return {
            **where,
            "operation": item.operation,
            "value": setting.value,
            "direction": direction(item.direction),
            "source": source,
        }

    return digest_of(
        {
            "target": case.target.token_ids,
            "source": case.source.token_ids if case.source else None,
            "readout": position(plan.readout.anchor),
            "condition": trial.condition,
            "draw": trial.draw,
            "seed": trial.seed if trial.condition == "random_direction" else None,
            "edits": sorted(
                (
                    edit(name, setting)
                    for name, setting in trial.settings.items()
                    if not performed or control or setting.value != 0
                ),
                key=digest_of,
            ),
        }
    )


def pair_trials(
    left: RunRecord, right: RunRecord
) -> tuple[list[tuple[Receipt, Receipt, Literal["requested", "performed"]]], int]:
    """Match trials one to one. Returns the pairs and how many were too ambiguous to pair.

    What was asked for decides first. Trials left over may still have performed the same
    computation, and are paired only when exactly one on each side did.
    """

    mine, theirs = list(left.receipts), list(right.receipts)
    pairs: list[tuple[Receipt, Receipt, Literal["requested", "performed"]]] = []
    ambiguous = 0
    for basis in ("requested", "performed"):
        groups: dict[str, tuple[list[Receipt], list[Receipt]]] = defaultdict(lambda: ([], []))
        for side, (record, receipts) in enumerate(((left, mine), (right, theirs))):
            for receipt in receipts:
                name = _trial_identity(record.bundle, receipt.trial, performed=basis == "performed")
                groups[name][side].append(receipt)
        for first, second in groups.values():
            if len(first) == len(second) == 1:
                pairs.append((first[0], second[0], basis))
                mine.remove(first[0])
                theirs.remove(second[0])
            elif first and second and basis == "performed":
                ambiguous += max(len(first), len(second))
    pairs.sort(key=lambda pair: pair[0].trial.index)
    return pairs, ambiguous


def trial_label(bundle: ExperimentBundle, trial: Trial) -> str:
    """Name a trial in a few words."""

    labels = _labels(bundle)
    sites = {site.id: site_text(site, labels) for site in bundle.plan.sites}
    where = " + ".join(
        f"{'/'.join(sites[site] for site in setting.sites)} at {setting.value:g}"
        for setting in trial.settings.values()
    )
    name = {
        "untouched": "Untouched",
        "self_patch": "Self-patch",
        "edit": "Edit",
        "random_direction": "Random edit",
    }[trial.condition]
    return f"{bundle.case_by_id[trial.case].target.text} · {name}{f' {where}' if where else ''}"


def compare_runs(left: RunRecord, right: RunRecord) -> RunComparison:
    """Say what differs between two runs, in what was asked and in what came back."""

    left_run, left_bundle, left_receipts = left.run, left.bundle, left.receipts
    right_run, right_bundle, right_receipts = right.run, right.bundle, right.receipts
    first, second = aspects(left_bundle), aspects(right_bundle)
    differences = [
        AspectDifference(aspect=name, left=first[name], right=second[name])
        for name in first
        if first[name] != second[name]
    ]
    if left_run.worker_label != right_run.worker_label:
        differences.append(
            AspectDifference(
                aspect="Worker", left=left_run.worker_label, right=right_run.worker_label
            )
        )
    matched = []
    pairs, ambiguous = pair_trials(left, right)
    for receipt, other, basis in pairs:
        if receipt.measurements is None or other.measurements is None:
            continue
        mine, theirs = receipt.measurements.after.outcomes, other.measurements.after.outcomes
        shared = set(mine) & set(theirs)
        ours, yours = left.verdicts[receipt.trial_key], right.verdicts[other.trial_key]
        matched.append(
            MatchedTrial(
                label=trial_label(left_bundle, receipt.trial),
                left=receipt.trial.index,
                right=other.trial.index,
                left_reward=ours.reward,
                right_reward=yours.reward,
                left_verdict=ours,
                right_verdict=yours,
                basis=basis,
                trusted=ours.measurements_sound and yours.measurements_sound,
                largest_difference=max(
                    (abs(mine[name] - theirs[name]) for name in shared), default=0
                ),
                identical=receipt.measurements == other.measurements,
            )
        )
    sound = [item for item in matched if item.trusted]
    worst = max((item.largest_difference for item in sound), default=0.0)
    same_question = left_bundle.manifest.question_digest == right_bundle.manifest.question_digest
    remarks = []
    if not matched:
        remarks.append("These runs have no trials in common.")
    elif not sound:
        remarks.append("Every trial they share is disputed, so they cannot be compared.")
    elif all(item.identical for item in sound):
        remarks.append("Every trial they share gave identical measurements.")
    elif worst <= max(
        left_bundle.plan.numerics.control_tolerance, right_bundle.plan.numerics.control_tolerance
    ):
        remarks.append(f"Shared trials agree to within {worst:.2g}, which is rounding.")
    else:
        remarks.append(f"Shared trials differ by up to {worst:.3g}.")
    if len(sound) < len(matched):
        count = len(matched) - len(sound)
        remarks.append(
            f"{count} shared trial{'s are' if count != 1 else ' is'} disputed, and left out of "
            "these differences."
        )
    same_work = sum(item.basis == "performed" for item in matched)
    if same_work:
        remarks.append(
            f"{same_work} pair{'s' if same_work != 1 else ''} asked for different edits at "
            "strength 0, which are skipped. They should agree exactly."
        )
    if ambiguous:
        remarks.append(
            f"{ambiguous} trials come to the same computation as more than one trial on the "
            "other side, so they were not paired."
        )
    if first["Objective"] != second["Objective"]:
        remarks.append("Their rewards use different objectives, so compare scores and not rewards.")
    return RunComparison(
        left=left_run,
        right=right_run,
        same_experiment=left_bundle.digest == right_bundle.digest,
        same_question=same_question,
        differences=differences,
        matched=matched,
        unmatched_left=len(left_receipts) - len(matched),
        unmatched_right=len(right_receipts) - len(matched),
        ambiguous=ambiguous,
        largest_difference=worst,
        remarks=remarks,
    )


# --- portable archives -----------------------------------------------------------------


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[path])
    return buffer.getvalue()


def export_run(library: ExperimentLibrary, run_id: str) -> bytes:
    """Pack a run with everything needed to read it without Glitchlab running."""

    from .report import render_report

    record = load_record(library, run_id)
    run, bundle, receipts, conflicts = (
        record.run,
        record.bundle,
        record.receipts,
        record.conflicts,
    )
    source = library.run_source(run_id)
    files = {"experiment.zip": bundle.archive()}
    files["receipts.jsonl"] = b"".join(canonical_bytes(plain(item)) + b"\n" for item in receipts)
    if conflicts:
        files["conflicts.jsonl"] = b"".join(
            canonical_bytes(plain(item)) + b"\n" for item in conflicts
        )
    doubtful = [
        {"trial_key": receipt.trial_key, "trial": receipt.trial.index, **plain(verdict)}
        for receipt in receipts
        if (verdict := record.verdicts[receipt.trial_key]).status != "verified"
        and receipt.status == "completed"
    ]
    if doubtful:
        files["verdicts.jsonl"] = b"".join(canonical_bytes(item) + b"\n" for item in doubtful)
    if record.doubts:
        files["doubts.jsonl"] = b"".join(
            canonical_bytes({"trial_key": key, "reason": reason}) + b"\n"
            for key, reasons in record.doubts.items()
            for reason in reasons
        )
    files["events.jsonl"] = b"".join(
        canonical_bytes(event.model_dump(mode="json")) + b"\n" for event in library.events(run_id)
    )
    if source["graph"] is not None:
        files["graph.json"] = json.dumps(source["graph"], ensure_ascii=False, indent=2).encode()
    for receipt in receipts:
        for item in receipt.evidence:
            path = f"evidence/{item.sha256}"
            if path not in files and library.has_evidence(item.sha256):
                files[path] = library.read_evidence(item.sha256)
    files["report.html"] = render_report(read_results(record)).encode()
    files["run.json"] = canonical_bytes(
        {
            "format": "activation-experiment-run",
            "format_version": 1,
            "run": run.model_dump(mode="json"),
            "worker": source["worker"],
            "graph_digest": source["graph_digest"],
            "node_id": source["node_id"],
            "files": {path: sha256_hex(payload) for path, payload in sorted(files.items())},
        }
    )
    return _zip(files)


class RunArchive(BaseModel):
    """An exported run read back from disk."""

    model_config = {"arbitrary_types_allowed": True}

    run: RunSummary
    worker: dict[str, Any]
    graph: dict[str, Any] | None
    graph_digest: str | None
    node_id: str | None
    bundle: Any
    receipts: list[Receipt]
    conflicts: list[Receipt] = Field(default_factory=list)
    doubts: dict[str, list[str]] = Field(default_factory=dict)
    events: list[RunEventRecord]
    evidence: dict[str, bytes]

    @property
    def record(self) -> RunRecord:
        """Return the run in the form every reader uses."""

        return RunRecord(self.run, self.bundle, self.receipts, self.conflicts, self.doubts)


def read_run_archive(payload: bytes) -> RunArchive:
    """Read and verify an exported run."""

    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise BundleError(["This file is not a zip archive."]) from exc
    with archive:
        entries = archive.infolist()
        if sum(entry.file_size for entry in entries) > ARCHIVE_LIMIT:
            raise BundleError(["The archive is too large to open."])
        files = {}
        for entry in entries:
            with archive.open(entry) as stream:
                files[entry.filename] = stream.read(entry.file_size + 1)
    if "run.json" not in files:
        raise BundleError(["This archive has no run.json, so it is not an exported run."])
    try:
        header = json.loads(files["run.json"])
        if header.get("format") != "activation-experiment-run" or header["format_version"] != 1:
            raise BundleError(["This archive is not a version 1 run."])
        damaged = [
            path
            for path, digest in header["files"].items()
            if path not in files or sha256_hex(files[path]) != digest
        ]
        if damaged:
            raise BundleError([f"{path} is missing or changed." for path in damaged])
        bundle = verify_files(read_archive(files["experiment.zip"]))
        receipts, conflicts = (
            [Receipt.model_validate_json(line) for line in files.get(name, b"").splitlines()]
            for name in ("receipts.jsonl", "conflicts.jsonl")
        )
        doubts: dict[str, list[str]] = defaultdict(list)
        for line in files.get("doubts.jsonl", b"").splitlines():
            doubt = json.loads(line)
            doubts[str(doubt["trial_key"])].append(str(doubt["reason"]))
        run = RunSummary.model_validate(header["run"])
        if run.conflicts and not conflicts:
            raise BundleError(
                ["This run had conflicting results, and the archive no longer holds them."]
            )
        for receipt in [*receipts, *conflicts]:
            if (
                receipt.experiment_digest != bundle.digest
                or bundle.trial_by_key.get(receipt.trial_key) != receipt.trial
            ):
                raise BundleError([f"The result for trial {receipt.trial.index} does not fit."])
        return RunArchive(
            run=run,
            worker=header["worker"],
            graph=json.loads(files["graph.json"]) if "graph.json" in files else None,
            graph_digest=header["graph_digest"],
            node_id=header["node_id"],
            bundle=bundle,
            receipts=receipts,
            conflicts=conflicts,
            doubts=dict(doubts),
            events=[
                RunEventRecord.model_validate_json(line)
                for line in files["events.jsonl"].splitlines()
            ],
            evidence={
                path.removeprefix("evidence/"): data
                for path, data in files.items()
                if path.startswith("evidence/")
            },
        )
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, BundleError):
            raise
        raise BundleError([f"The archive cannot be read: {exc}"]) from exc


def import_run(library: ExperimentLibrary, archive: RunArchive) -> str:
    """Add an exported run to this library under its original ID.

    Nothing about an archive is taken on trust. Every result is checked again on arrival, and
    conflicting results come back in as conflicts.
    """

    from .bench import record_doubts

    run_id, bundle = archive.run.id, archive.bundle
    try:
        existing = library.run(run_id)
    except KeyError:
        known = None
    else:
        if existing.experiment_digest != bundle.digest:
            raise ValueError("A different run already has this ID.")
        if existing.status in LIVE_STATUSES:
            raise ValueError("This run is still going here. Stop it before opening a copy.")
        # Another copy of a run already here adds no trials, and any disagreement is kept.
        known = library.committed_keys(run_id)
    if known is None:
        library.add_bundle(bundle, origin="import")
        library.create_run(
            bundle,
            run_id=run_id,
            worker=archive.run.worker,
            worker_description=archive.worker,
            graph=archive.graph,
            graph_digest=archive.graph_digest,
            node_id=archive.node_id,
            status="queued",
            created_at=archive.run.created_at,
        )
        library.restore_events(run_id, archive.events)
    for receipt in [*archive.receipts, *archive.conflicts]:
        if known is None or receipt.trial_key in known:
            library.commit(receipt)
    for digest, payload in archive.evidence.items():
        library.add_evidence(digest, payload)
    for key, reasons in archive.doubts.items():
        library.add_dispute(run_id, key, "measurements", reasons)
    for receipt in library.receipts(run_id):
        record_doubts(library, bundle, receipt)
    if known is None:
        status = archive.run.status
        library.add_event(run_id, "imported", {})
        library.set_status(
            run_id,
            status if status not in LIVE_STATUSES else "interrupted",
            archive.run.message,
            finished_at=archive.run.finished_at,
        )
    return run_id
