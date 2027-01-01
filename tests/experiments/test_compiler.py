"""Compilation: identity, trials, refusals and live feedback."""

from __future__ import annotations

import random

import pytest

from glitchlab.experiments.authoring import FragmentError, parse_values
from glitchlab.experiments.bundle import read_archive, verify_files
from glitchlab.experiments.canonical import canonical_bytes

from .conftest import GraphBuilder, add_held_out


def errors(check, graph: GraphBuilder) -> dict[str, str]:
    response, compiled = check(graph)
    found = {
        issue.code: issue.message
        for result in compiled.values()
        for issue in result.report.issues
        if issue.severity == "error"
    }
    return found | {
        name: node.message for name, node in response.nodes.items() if node.status == "error"
    }


def test_the_bass_experiment_has_five_trials(bass, compile_bundle) -> None:
    bundle = compile_bundle(bass)

    assert [trial.condition for trial in bundle.trials] == [
        "untouched",
        "self_patch",
        "edit",
        "edit",
        "edit",
    ]
    assert bundle.plan.readout.score_space == "logit"
    assert [case.target.text for case in bundle.cases] == ["Mira played the bass."]


def test_identity_ignores_layout_names_node_ids_and_wiring_order(bass, compile_bundle) -> None:
    before = compile_bundle(bass)

    shuffled = GraphBuilder()
    names = {node["id"]: f"renamed-{index}" for index, node in enumerate(bass.nodes)}
    names["experiment"] = "experiment"
    for node in bass.nodes:
        shuffled.nodes.append({**node, "id": names[node["id"]], "title": "Something else"})
        shuffled.nodes[-1]["position"] = {"x": random.random(), "y": 99}
    for edge in bass.edges:
        shuffled.edges.append(
            {**edge, "source": names[edge["source"]], "target": names[edge["target"]]}
        )
    shuffled.nodes.reverse()
    shuffled.edges.reverse()
    after = compile_bundle(shuffled)

    assert after.digest == before.digest
    assert after.manifest.question_digest == before.manifest.question_digest
    for name in ("plan.json", "cases.jsonl", "trials.jsonl"):
        assert after.files[name] == before.files[name]
    assert b"renamed" not in after.archive()
    assert after.files["manifest.json"] != before.files["manifest.json"]


@pytest.mark.parametrize(
    ("node", "change"),
    [
        ("experiment", {"strategy": "random", "samples": 4}),
        ("experiment", {"random_draws": 3}),
        ("edit", {"values": "0:1:0.1"}),
        ("experiment", {"retention": "vectors"}),
    ],
)
def test_changing_how_settings_are_chosen_keeps_the_question(
    bass, compile_bundle, node, change
) -> None:
    before = compile_bundle(bass)
    bass.config(node).update(change)
    after = compile_bundle(bass)

    assert after.digest != before.digest
    assert after.manifest.question_digest == before.manifest.question_digest


@pytest.mark.parametrize(
    ("node", "change"),
    [
        ("price", {"weight": 0.6}),
        ("gap", {"goal": "shift", "amount": 1}),
        ("site", {"visits": "L3P2"}),
        ("edit", {"maximum": 2}),
        ("fish", {"words": "salmon"}),
        ("target", {"text": "Mira played the bass. "}),
    ],
)
def test_changing_what_is_asked_changes_the_question(bass, compile_bundle, node, change) -> None:
    before = compile_bundle(bass)
    bass.config(node).update(change)

    assert compile_bundle(bass).manifest.question_digest != before.manifest.question_digest


def test_an_exported_payload_verifies_on_its_own_and_is_reproducible(bass, compile_bundle) -> None:
    bundle = compile_bundle(bass)
    again = verify_files(read_archive(bundle.archive()))

    assert again == bundle
    assert again.archive() == bundle.archive()
    assert (
        canonical_bytes(again.plan.model_dump(mode="json", exclude_none=True))
        == (bundle.files["plan.json"])
    )


def test_sites_are_tested_alone_or_together(bass, compile_bundle) -> None:
    bass.config("site")["visits"] = "L2-4P1-3"
    alone = compile_bundle(bass)
    assert len(alone.plan.sites) == 9
    assert len(alone.trials) == 1 + 9 * 4

    bass.config("edit")["site_mode"] = "together"
    together = compile_bundle(bass)
    assert len(together.trials) == 1 + 4
    edit = next(trial for trial in together.trials if trial.condition == "edit")
    assert len(next(iter(edit.settings.values())).sites) == 9


def test_one_edit_at_a_time_rests_the_others(bass, compile_bundle) -> None:
    bass.node("quiet", "edit_activation", operation="attenuate", values="0.5, 1")
    bass.wire("site.site", "quiet.site")
    bass.wire("quiet.edit", "experiment.edits")
    grid = compile_bundle(bass)
    assert sum(trial.condition == "edit" for trial in grid.trials) == 6

    bass.config("experiment")["strategy"] = "one_at_a_time"
    single = compile_bundle(bass)
    edits = [trial for trial in single.trials if trial.condition == "edit"]
    assert all(
        sum(setting.value != 0 for setting in trial.settings.values()) <= 1 for trial in edits
    )
    assert len(edits) == 5


def test_random_settings_are_seeded_and_bounded(bass, compile_bundle) -> None:
    bass.config("experiment").update(strategy="random", samples=25)
    first = compile_bundle(bass)
    values = [
        next(iter(trial.settings.values())).value
        for trial in first.trials
        if trial.condition == "edit"
    ]
    assert len(set(values)) == 25
    assert all(0 <= value <= 1 for value in values)
    assert compile_bundle(bass).digest == first.digest
    bass.config("experiment")["seed"] = 152
    assert compile_bundle(bass).digest != first.digest


def test_held_out_cases_get_no_trials(bass, compile_bundle) -> None:
    add_held_out(bass, "Lena played the bass.", "Lena caught the bass.")
    bundle = compile_bundle(bass)

    held = {case.id for case in bundle.cases if case.split == "held_out"}
    assert len(held) == 1
    assert not held & {trial.case for trial in bundle.trials}


def test_a_case_cannot_be_searched_and_held_out(bass, check) -> None:
    add_held_out(bass, "Mira played the bass.", "Mira caught the bass.")
    assert "case_in_two_splits" in errors(check, bass)


@pytest.mark.parametrize(
    ("node", "change", "expected"),
    [
        ("site", {"match": "trombone"}, "does not contain"),
        ("site", {"visits": "L9P1"}, "has no layer 9"),
        ("site", {"visits": "L0P2"}, "runs once"),
        ("site", {"visits": "second"}, "not a layer and pass"),
        ("edit", {"values": "0, 2"}, "outside the allowed range"),
        ("edit", {"values": ""}, "at least one value"),
        ("edit", {"operation": "add_direction"}, "needs one wired"),
        ("fish", {"words": "guitar\ntrout"}, "must not share words"),
        ("fish", {"words": "  \n"}, "at least one word"),
        ("target", {"text": ""}, "empty text"),
        ("experiment", {"max_trials": 3}, "limit is 3"),
        ("model", {"model": "missing"}, "No worker offers"),
        ("price", {"weight": -1}, "reward the side effect"),
        ("site", {"occurrence": "second"}, "appears only 1 time"),
    ],
)
def test_mistakes_are_explained(bass, check, node, change, expected) -> None:
    bass.config(node).update(change)
    found = errors(check, bass)
    assert any(expected in message for message in found.values()), found


def test_problems_point_at_the_node_that_can_fix_them(bass, check) -> None:
    bass.config("fish")["words"] = "guitar\ntrout"
    response, _ = check(bass)
    owners = {
        name
        for name, node in response.nodes.items()
        if any(issue.code == "overlapping_outcomes" for issue in node.issues)
    }
    assert owners & {"fish", "instruments"}


def test_a_missing_source_is_an_error_only_when_it_is_needed(bass, check, compile_bundle) -> None:
    bass.edges = [edge for edge in bass.edges if edge["target_port"] != "source"]
    assert "source_needed" in errors(check, bass)

    bass.config("edit")["operation"] = "attenuate"
    bass.config("gap").update(goal="shift", amount=-2)
    assert compile_bundle(bass).cases[0].source is None


def test_unfinished_graphs_still_get_feedback(bass, check) -> None:
    bass.edges = [edge for edge in bass.edges if edge["target"] != "objective"]
    response, compiled = check(bass)

    assert response.nodes["objective"].status == "incomplete"
    assert response.nodes["experiment"].status == "waiting"
    assert response.nodes["site"].view["cases"][0]["target"]["tokens"]
    assert not compiled


def test_inspection_never_runs_a_completion(check) -> None:
    graph = GraphBuilder()
    graph.node("endpoint", "endpoint")
    graph.node("lm", "model", model_id="x")
    graph.node("prompt", "text_input", text="hi")
    graph.node("completion", "completion")
    graph.node("model", "checkpoint")
    graph.node("cases", "freeze_cases")
    for source, target in [
        ("endpoint.endpoint", "completion.endpoint"),
        ("lm.model", "completion.model"),
        ("prompt.text", "completion.prompt"),
        ("completion.result", "cases.target"),
        ("model.checkpoint", "cases.checkpoint"),
    ]:
        graph.wire(source, target)
    response, _ = check(graph)
    assert response.nodes["completion"].status == "needs_run"
    assert "only exists after a run" in response.nodes["cases"].message


def test_objectives_compose_by_importance(bass, compile_bundle) -> None:
    bass.node("people", "outcome_group", words="teacher\ndoctor")
    bass.node("hold", "compare_outcomes", goal="hold")
    bass.node("inner", "objective", "Keep people put", weight=0.25)
    for source, target in [
        ("model.checkpoint", "people.checkpoint"),
        ("people.outcome", "hold.a"),
        ("instruments.outcome", "hold.b"),
        ("hold.criterion", "inner.criteria"),
        ("price.criterion", "inner.criteria"),
        ("inner.objective", "objective.parts"),
    ]:
        bass.wire(source, target)
    objective = compile_bundle(bass).plan.objective

    assert sorted(term.weight for term in objective.distances) == [0.25, 1]
    assert objective.penalties[0].weight == pytest.approx(0.5 + 0.5 * 0.25)


def test_collections_become_many_cases(bass, compile_bundle) -> None:
    names = ["Mira", "Lena", "Omar", "Ivan"]
    bass.node("targets", "list_input", items=[f"{name} played the bass." for name in names])
    bass.node("sources", "list_input", items=[f"{name} caught the bass." for name in names])
    bass.edges = [edge for edge in bass.edges if edge["target"] != "cases"]
    bass.wire("targets.items", "cases.target")
    bass.wire("sources.items", "cases.source")
    bass.wire("model.checkpoint", "cases.checkpoint")
    bundle = compile_bundle(bass)
    assert len(bundle.cases) == 4
    assert len(bundle.trials) == 20


def test_strength_ranges() -> None:
    assert parse_values("0:1:0.25") == [0, 0.25, 0.5, 0.75, 1]
    assert parse_values("0:0.3:0.1") == [0, 0.1, 0.2, 0.3]
    assert parse_values([1, 0.5, "0"]) == [0, 0.5, 1]
    assert parse_values("1, 1, -0") == [0, 1]
    for bad in ("0:1", "0:1:-0.1", "a", "0:1:0", "nan", "inf", "0:1:0.00001"):
        with pytest.raises(FragmentError):
            parse_values(bad)


def test_unnamed_word_groups_are_called_by_their_words(bass, compile_bundle) -> None:
    for node in bass.nodes:
        if node["id"] == "instruments":
            node["title"] = "Word group"
    labels = compile_bundle(bass).manifest.annotations["labels"].values()
    assert "guitar, drums …" in labels
    assert "Word group" not in labels
