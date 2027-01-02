"""Trials: interventions do what they say, and controls behave."""

from __future__ import annotations

import math

import pytest

from glitchlab.experiments.runner import TrialRunner
from glitchlab.experiments.schema import ParameterSetting, Trial
from glitchlab.experiments.scoring import (
    UnscorableError,
    distribution_drift,
    log_sum_exp,
    require_complete,
)
from glitchlab.experiments.toy_engine import ToyEngine
from glitchlab.experiments.toy_model import ToyModel


@pytest.fixture
def run_all(compile_bundle):
    def run(graph, precision: str = "float64"):
        bundle = compile_bundle(graph)
        runner = TrialRunner(bundle, ToyEngine(precision=precision))
        return bundle, [(trial, runner.run(trial)) for trial in bundle.trials]

    return run


def test_controls_leave_the_model_exactly_alone(bass, run_all) -> None:
    _, results = run_all(bass)
    for trial, outcome in results:
        if trial.condition in {"untouched", "self_patch"} or not any(
            setting.value for setting in trial.settings.values()
        ):
            measured = outcome.measurements
            assert measured.after == measured.before
            assert measured.quantities["total_drift"] == 0
            assert outcome.score.reward == 0


def test_interpolation_moves_scores_toward_the_source(bass, run_all) -> None:
    bundle, results = run_all(bass)
    relation = bundle.plan.objective.distances[0].relations[0]

    def gap(scores):
        return scores.outcomes[relation.a] - scores.outcomes[relation.b]

    edits = [outcome for trial, outcome in results if trial.condition == "edit"]
    wanted = gap(edits[0].measurements.source)
    distances = [abs(gap(item.measurements.after) - wanted) for item in edits]
    assert distances[0] > distances[1] > distances[2]
    assert edits[2].score.reward > edits[1].score.reward > 0


def test_reward_is_its_components_and_matches_hand_arithmetic(bass, run_all) -> None:
    bundle, results = run_all(bass)
    relation = bundle.plan.objective.distances[0].relations[0]
    _, outcome = results[-1]
    measured = outcome.measurements

    def gap(scores):
        return scores.outcomes[relation.a] - scores.outcomes[relation.b]

    distance = abs(gap(measured.before) - gap(measured.source)) - abs(
        gap(measured.after) - gap(measured.source)
    )
    price = 0.5 * measured.quantities["unrelated_drift"]
    assert outcome.score.reward == pytest.approx(distance - price, abs=1e-12)
    assert outcome.score.reward == pytest.approx(
        sum(item.contribution for item in outcome.score.components), abs=1e-12
    )


def test_a_full_patch_of_the_last_state_reproduces_the_source(bass, run_all) -> None:
    """Nothing after the final layer mixes tokens, so this patch must be exact."""

    bass.config("site").update(token="last", visits="L5P1")
    bass.config("edit")["values"] = "1"
    _, results = run_all(bass)
    measured = results[-1][1].measurements
    for name, value in measured.source.outcomes.items():
        assert measured.after.outcomes[name] == pytest.approx(value, abs=1e-12)


def test_an_edit_after_the_last_mixing_step_cannot_reach_the_readout(bass, run_all) -> None:
    bass.config("site")["visits"] = "L5P1"
    _, results = run_all(bass)
    for _, outcome in results:
        assert outcome.measurements.after == outcome.measurements.before


def test_attenuation_and_together_edits(bass, run_all) -> None:
    bass.config("edit").update(operation="attenuate", values="1", site_mode="together")
    bass.config("site")["visits"] = "L2-3P2"
    _, results = run_all(bass)
    edits = results[-1][1].edits
    assert len(edits) == 2
    assert all(edit.displacement_norm > 0 for edit in edits)
    total = math.sqrt(sum(edit.displacement_norm**2 for edit in edits))
    assert results[-1][1].measurements.quantities["edit_norm"] == pytest.approx(total)


def test_random_controls_travel_the_same_distance(bass, run_all) -> None:
    bass.config("experiment")["random_draws"] = 3
    _, results = run_all(bass)
    norms = {
        next(iter(trial.settings.values())).value: item.measurements.quantities["edit_norm"]
        for trial, item in results
        if trial.condition == "edit"
    }
    drawn = [(trial, item) for trial, item in results if trial.condition == "random_direction"]
    # Three draws at each strength that moves anything, and none at zero.
    assert (
        sorted(next(iter(trial.settings.values())).value for trial, _ in drawn)
        == [0.5] * 3 + [1] * 3
    )
    for trial, outcome in drawn:
        expected = norms[next(iter(trial.settings.values())).value]
        assert outcome.measurements.quantities["edit_norm"] == pytest.approx(expected, rel=1e-9)
    assert len({outcome.fingerprint() for _, outcome in drawn}) == 6


def steering(bass) -> None:
    """Swap the paired patch for a direction measured on other sentences."""

    bass.node("played", "list_input", items=["Omar played the bass.", "Lena played the bass."])
    bass.node("caught", "list_input", items=["Omar caught the bass.", "Lena caught the bass."])
    bass.node("pairs", "freeze_cases")
    bass.node("token", "activation_site", match="bass", visits="L2P2")
    bass.node("direction", "contrast_direction")
    bass.config("edit").update(operation="add_direction", minimum=-2, maximum=2, values="-1, 0, 1")
    for source, target in [
        ("model.checkpoint", "pairs.checkpoint"),
        ("played.items", "pairs.target"),
        ("caught.items", "pairs.source"),
        ("pairs.cases", "token.cases"),
        ("pairs.cases", "direction.examples"),
        ("token.site", "direction.site"),
        ("direction.direction", "edit.direction"),
    ]:
        bass.wire(source, target)


def test_a_measured_direction_steers_both_ways(bass, run_all) -> None:
    steering(bass)
    bundle, results = run_all(bass)
    assert sum(case.split == "reference" for case in bundle.cases) == 2
    relation = bundle.plan.objective.distances[0].relations[0]
    gaps = [
        outcome.measurements.after.outcomes[relation.a]
        - outcome.measurements.after.outcomes[relation.b]
        for trial, outcome in results
        if trial.condition == "edit"
    ]
    assert gaps[0] > gaps[1] > gaps[2]


def test_watched_sites_report_movement_along_a_direction(bass, run_all) -> None:
    steering(bass)
    bass.node("later", "activation_site", token="last", visits="L5P1")
    bass.node("watch", "observe_activation", "Answer state")
    bass.wire("cases.cases", "later.cases")
    bass.wire("later.site", "watch.site")
    bass.wire("direction.direction", "watch.direction")
    bass.wire("watch.measurement", "experiment.measurements")
    bass.config("experiment")["retention"] = "distributions"
    bundle, results = run_all(bass)
    name = bundle.plan.observations[0].id
    last = results[-1][1]
    seen = last.measurements.observations[name]
    assert seen.displacement_norm > 0
    assert seen.projection_after > seen.projection_before
    names = {item.name for item in last.evidence}
    assert {"scores/before", "scores/after", f"observe/{name}/after"} <= names
    assert all(item.sha256 in last.arrays for item in last.evidence)


def test_multi_token_words_are_scored_as_whole_continuations(bass, run_all) -> None:
    bass.config("fish")["words"] = "salmon\nsalmon trout\nzander".replace("salmon\n", "", 1)
    bundle, results = run_all(bass)
    assert bundle.plan.readout.score_space == "log_probability"
    assert "readout.continuation/1" in bundle.manifest.required_operations
    outcome = next(
        item for item in bundle.plan.readout.outcomes if any(len(m) > 1 for m in item.members)
    )
    model = ToyModel()
    case = bundle.cases[0]
    total = 0.0
    for member in outcome.members:
        tokens, chance = list(case.target.token_ids), 1.0
        for token in member:
            scores = model.scores(model.forward(tuple(tokens)), len(tokens) - 1)
            chance *= math.exp(scores[token] - log_sum_exp(scores))
            tokens.append(token)
        total += chance
    measured = results[0][1].measurements.before.probabilities[outcome.id]
    assert measured == pytest.approx(total, rel=1e-12)


def test_edits_hold_while_a_continuation_is_read(bass, run_all) -> None:
    bass.config("fish")["words"] = "salmon trout"
    _, results = run_all(bass)
    strongest = results[-1][1].measurements
    assert strongest.after != strongest.before


def test_trials_do_not_leak_into_each_other(bass, compile_bundle) -> None:
    bundle = compile_bundle(bass)
    forward = TrialRunner(bundle, ToyEngine())
    backward = TrialRunner(bundle, ToyEngine())
    first = [forward.run(trial).fingerprint() for trial in bundle.trials]
    second = [backward.run(trial).fingerprint() for trial in reversed(bundle.trials)]
    assert first == second[::-1]


def test_precision_changes_results_only_by_rounding(bass, run_all) -> None:
    _, exact = run_all(bass)
    _, rough = run_all(bass, precision="float32")
    for (_, left), (_, right) in zip(exact, rough, strict=True):
        for name, value in left.measurements.after.outcomes.items():
            assert right.measurements.after.outcomes[name] == pytest.approx(value, abs=1e-5)
    assert exact[-1][1].fingerprint() != rough[-1][1].fingerprint()


def test_two_edits_at_one_site_both_apply(bass, run_all) -> None:
    bass.node("quiet", "edit_activation", operation="attenuate", values="0.5")
    bass.wire("site.site", "quiet.site")
    bass.wire("quiet.edit", "experiment.edits")
    _, results = run_all(bass)
    trial, outcome = results[-1]
    assert trial.condition == "edit"
    assert len(outcome.edits) == 2


def test_action_order_in_settings_does_not_matter(bass, compile_bundle) -> None:
    bass.node("quiet", "edit_activation", operation="attenuate", values="0.5")
    bass.wire("site.site", "quiet.site")
    bass.wire("quiet.edit", "experiment.edits")
    bundle = compile_bundle(bass)
    settings = {
        item.id: ParameterSetting(value=0.5, sites=item.sites) for item in bundle.plan.parameters
    }
    flipped = dict(reversed(settings.items()))
    runner = TrialRunner(bundle, ToyEngine())
    case = bundle.cases[0].id
    left = runner.run(Trial(index=0, case=case, condition="edit", settings=settings))
    right = runner.run(Trial(index=0, case=case, condition="edit", settings=flipped))
    assert left.fingerprint() == right.fingerprint()


def test_partial_distributions_cannot_be_scored() -> None:
    with pytest.raises(UnscorableError, match="partial list"):
        require_complete([0.0] * 10, 11)
    with pytest.raises(UnscorableError, match="finite"):
        require_complete([0.0, math.nan], 2)


def test_drift_is_a_divergence() -> None:
    assert distribution_drift([1, 2, 3], [1, 2, 3]) == 0
    assert distribution_drift([1, 2, 3], [4, 5, 6]) == pytest.approx(0, abs=1e-12)
    half = math.log(0.5)
    expected = 0.5 * math.log(0.5 / 0.9) + 0.5 * math.log(0.5 / 0.1)
    assert distribution_drift([half, half], [math.log(0.9), math.log(0.1)]) == pytest.approx(
        expected
    )
    assert distribution_drift([5, 1, 1], [0, 1, 1], frozenset({0})) == 0
    assert log_sum_exp([1000, 1000]) == pytest.approx(1000 + math.log(2))
