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
from typing import Any, Literal

from pydantic import BaseModel, Field

from .bundle import BundleError, ExperimentBundle, read_archive, verify_files
from .canonical import canonical_bytes, digest_of, sha256_hex
from .library import ExperimentLibrary, RunSummary
from .schema import (
    Case,
    ContrastDirection,
    ExperimentPlan,
    ParameterSetting,
    Receipt,
    ScoreSet,
    SiteMovement,
    Trial,
    plain,
)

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
    has_objective: bool
    retention: str
    strategy: str
    trials: int
    aspects: dict[str, str]


class TrialRow(BaseModel):
    """One trial, compact enough to list thousands."""

    index: int
    case: str
    condition: str
    pair: str
    draw: int
    settings: dict[str, ParameterSetting]
    status: Literal["completed", "failed", "unscorable", "waiting"]
    error: str | None = None
    reward: float | None = None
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
    mean_reward: float
    lowest_reward: float
    highest_reward: float
    admissible: bool
    trials: list[int]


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
    largest_difference: float
    remarks: list[str]


# --- describing ------------------------------------------------------------------------


def _labels(bundle: ExperimentBundle) -> dict[str, str]:
    labels = bundle.manifest.annotations.get("labels", {})
    return {str(key): str(value) for key, value in labels.items()} if labels else {}


def _site_text(layer: int, number: int) -> str:
    return f"L{layer}P{number}"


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
    sites = {site.id: _site_text(site.layer_index, site.pass_number) for site in plan.sites}
    anchors = _anchor_words(plan)
    words = {
        "interpolate": "move toward the source",
        "add_direction": "add a direction",
        "attenuate": "turn down",
    }
    splits: dict[str, int] = defaultdict(int)
    for case in bundle.cases:
        splits[case.split] += 1
    edits = [
        f"{words[item.operation]} at {anchors[item.anchor]}, "
        f"{', '.join(sites[site] for site in item.sites)}"
        f"{' together' if item.site_mode == 'together' else ''}, "
        f"from {item.minimum:g} to {item.maximum:g}"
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
        "Scores read at": anchors[plan.readout.anchor],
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
    one_point = len({site.point for site in plan.sites}) == 1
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
                label=f"Layer {site.layer_index} · pass {site.pass_number}"
                if one_point
                else labels.get(site.id, _site_text(site.layer_index, site.pass_number)),
                layer_index=site.layer_index,
                pass_number=site.pass_number,
                point=site.point,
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
            )
            for item in plan.parameters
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
        has_objective=plan.objective is not None,
        retention=plan.retention,
        strategy=plan.strategy.kind,
        trials=len(bundle.trials),
        aspects=aspects(bundle),
    )


# --- reading a run ---------------------------------------------------------------------


def trial_row(trial: Trial, receipt: Receipt | None) -> TrialRow:
    """Flatten one receipt, or show that it has not arrived."""

    row = TrialRow(
        index=trial.index,
        case=trial.case,
        condition=trial.condition,
        pair=trial.pair,
        draw=trial.draw,
        settings=trial.settings,
        status=receipt.status if receipt else "waiting",
        error=receipt.error if receipt else None,
    )
    if receipt and receipt.measurements and receipt.score:
        measured = receipt.measurements
        row.reward = receipt.score.reward
        row.admissible = receipt.score.admissible
        row.contributions = {item.id: item.contribution for item in receipt.score.components}
        row.outcomes = measured.after.outcomes
        row.probabilities = measured.after.probabilities
        row.quantities = dict(measured.quantities)
        row.observations = measured.observations
    return row


def check_controls(plan: ExperimentPlan, receipts: list[Receipt]) -> list[ControlCheck]:
    """Ask whether conditions that should change nothing did."""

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


def read_results(
    bundle: ExperimentBundle,
    run: RunSummary,
    receipts: list[Receipt],
    tokens: dict[str, list[str]] | None = None,
) -> RunResults:
    """Derive the whole results view from a bundle and its receipts."""

    by_index = {receipt.trial.index: receipt for receipt in receipts}
    rows = [trial_row(trial, by_index.get(trial.index)) for trial in bundle.trials]
    baselines: dict[str, Baseline] = {}
    for receipt in receipts:
        if receipt.measurements and receipt.trial.case not in baselines:
            baselines[receipt.trial.case] = Baseline(
                before=receipt.measurements.before, source=receipt.measurements.source
            )
    grouped: dict[str, list[TrialRow]] = defaultdict(list)
    for row in rows:
        if row.condition == "edit" and row.reward is not None:
            key = digest_of({name: plain(item) for name, item in row.settings.items()})
            grouped[key].append(row)
    settings = [
        SettingSummary(
            settings=group[0].settings,
            cases=len(group),
            mean_reward=statistics.fmean(row.reward or 0.0 for row in group),
            lowest_reward=min(row.reward or 0.0 for row in group),
            highest_reward=max(row.reward or 0.0 for row in group),
            admissible=all(row.admissible for row in group),
            trials=[row.index for row in group],
        )
        for group in grouped.values()
    ]
    settings.sort(key=lambda item: (not item.admissible, -item.mean_reward, item.trials[0]))

    controls = check_controls(bundle.plan, receipts)
    if settings:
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
    missing = sum(row.status == "waiting" for row in rows)
    if missing and run.status not in {"queued", "running"}:
        remarks.append(f"{missing} of {len(rows)} trials have no result.")
    failed = sum(row.status in {"failed", "unscorable"} for row in rows)
    if failed:
        remarks.append(f"{failed} trial{'s' if failed != 1 else ''} failed and are left out.")
    if run.conflicts:
        remarks.append(
            f"The worker sent {run.conflicts} different result"
            f"{'s' if run.conflicts != 1 else ''} for trials that already had one. The first "
            "was kept."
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


# --- comparing runs --------------------------------------------------------------------


def _trial_identity(bundle: ExperimentBundle, trial: Trial) -> str:
    """Name a trial by what it does, so experiments with different digests can be matched."""

    plan, case = bundle.plan, bundle.case_by_id[trial.case]
    sites = {site.id: [site.layer_index, site.pass_number, site.point] for site in plan.sites}
    parameters = {item.id: item for item in plan.parameters}
    directions = {item.id: item for item in plan.directions}

    def direction(name: str | None) -> Any:
        if name is None:
            return None
        found = directions[name]
        if isinstance(found, ContrastDirection):
            return {"cases": found.case_ids, "normalize": found.normalize, "site": found.site}
        return plain(found)

    return digest_of(
        {
            "target": case.target.token_ids,
            "source": case.source.token_ids if case.source else None,
            "condition": trial.condition,
            "draw": trial.draw,
            "edits": sorted(
                (
                    {
                        "operation": parameters[name].operation,
                        "position": case.anchors[parameters[name].anchor].target.index,
                        "sites": [sites[site] for site in setting.sites],
                        "value": setting.value if trial.condition != "self_patch" else 0,
                        "direction": direction(parameters[name].direction),
                        "source_site": sites.get(parameters[name].source_site or ""),
                    }
                    for name, setting in trial.settings.items()
                ),
                key=digest_of,
            ),
        }
    )


def trial_label(bundle: ExperimentBundle, trial: Trial) -> str:
    """Name a trial in a few words."""

    sites = {site.id: _site_text(site.layer_index, site.pass_number) for site in bundle.plan.sites}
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


def compare_runs(
    left: tuple[RunSummary, ExperimentBundle, list[Receipt]],
    right: tuple[RunSummary, ExperimentBundle, list[Receipt]],
) -> RunComparison:
    """Say what differs between two runs, in what was asked and in what came back."""

    left_run, left_bundle, left_receipts = left
    right_run, right_bundle, right_receipts = right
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
    others = {_trial_identity(right_bundle, item.trial): item for item in right_receipts}
    matched = []
    for receipt in left_receipts:
        other = others.pop(_trial_identity(left_bundle, receipt.trial), None)
        if other is None or receipt.measurements is None or other.measurements is None:
            continue
        mine, theirs = receipt.measurements.after.outcomes, other.measurements.after.outcomes
        shared = set(mine) & set(theirs)
        matched.append(
            MatchedTrial(
                label=trial_label(left_bundle, receipt.trial),
                left=receipt.trial.index,
                right=other.trial.index,
                left_reward=receipt.score.reward if receipt.score else None,
                right_reward=other.score.reward if other.score else None,
                largest_difference=max(
                    (abs(mine[name] - theirs[name]) for name in shared), default=0
                ),
                identical=receipt.measurements == other.measurements,
            )
        )
    worst = max((item.largest_difference for item in matched), default=0.0)
    same_question = left_bundle.manifest.question_digest == right_bundle.manifest.question_digest
    remarks = []
    if not matched:
        remarks.append("These runs have no trials in common.")
    elif all(item.identical for item in matched):
        remarks.append("Every trial they share gave identical measurements.")
    elif worst <= max(
        left_bundle.plan.numerics.control_tolerance, right_bundle.plan.numerics.control_tolerance
    ):
        remarks.append(f"Shared trials agree to within {worst:.2g}, which is rounding.")
    else:
        remarks.append(f"Shared trials differ by up to {worst:.3g}.")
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

    run = library.run(run_id)
    bundle = library.bundle(run.experiment_digest)
    receipts = library.receipts(run_id)
    source = library.run_source(run_id)
    files = {"experiment.zip": bundle.archive()}
    files["receipts.jsonl"] = b"".join(canonical_bytes(plain(item)) + b"\n" for item in receipts)
    conflicts = library.conflicts(run_id)
    if conflicts:
        files["conflicts.jsonl"] = b"".join(
            canonical_bytes(plain(item)) + b"\n" for item in conflicts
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
    files["report.html"] = render_report(read_results(bundle, run, receipts)).encode()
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
    events: list[dict[str, Any]]
    evidence: dict[str, bytes]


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
        receipts = [
            Receipt.model_validate_json(line) for line in files["receipts.jsonl"].splitlines()
        ]
        for receipt in receipts:
            if (
                receipt.experiment_digest != bundle.digest
                or bundle.trial_by_key.get(receipt.trial_key) != receipt.trial
            ):
                raise BundleError([f"The result for trial {receipt.trial.index} does not fit."])
        return RunArchive(
            run=RunSummary.model_validate(header["run"]),
            worker=header["worker"],
            graph=json.loads(files["graph.json"]) if "graph.json" in files else None,
            graph_digest=header["graph_digest"],
            node_id=header["node_id"],
            bundle=bundle,
            receipts=receipts,
            events=[json.loads(line) for line in files["events.jsonl"].splitlines()],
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
    """Add an exported run to this library under its original ID."""

    try:
        existing = library.run(archive.run.id)
    except KeyError:
        pass
    else:
        if existing.experiment_digest != archive.bundle.digest:
            raise ValueError("A different run already has this ID.")
        return existing.id
    library.add_bundle(archive.bundle, origin="import")
    library.create_run(
        archive.bundle,
        run_id=archive.run.id,
        worker=archive.run.worker,
        worker_description=archive.worker,
        graph=archive.graph,
        graph_digest=archive.graph_digest,
        node_id=archive.node_id,
        status="queued",
        created_at=archive.run.created_at,
    )
    for receipt in archive.receipts:
        library.commit(receipt)
    for digest, payload in archive.evidence.items():
        library.add_evidence(digest, payload)
    library.add_event(archive.run.id, "imported", {})
    status = archive.run.status
    library.set_status(
        archive.run.id,
        status if status not in {"queued", "running"} else "interrupted",
        archive.run.message,
    )
    return archive.run.id
