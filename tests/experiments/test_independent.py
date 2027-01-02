"""The reference runner against a second implementation written from the documentation."""

from __future__ import annotations

import io
import math
import random
import struct
import zipfile
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

import pytest

from glitchlab.experiments.bundle import read_archive, verify_files
from glitchlab.experiments.canonical import canonical_bytes, sha256_hex
from glitchlab.experiments.runner import TrialRunner
from glitchlab.experiments.toy_engine import ToyEngine

from . import independent
from .conftest import GraphBuilder, add_held_out, bass_graph

QUANTITIES = ("edit_cost", "edit_norm", "total_drift", "unrelated_drift", "outside_probability")


def close(ours: float, theirs: float, what: str) -> None:
    assert math.isclose(ours, theirs, rel_tol=1e-9, abs_tol=1e-9), (what, ours, theirs)


def compare_readings(ours, theirs, what: str) -> None:
    assert (ours is None) == (theirs is None), what
    if ours is None:
        return
    assert ours.outcomes.keys() == theirs.outcomes.keys()
    assert ours.probabilities.keys() == theirs.probabilities.keys()
    for name in ours.outcomes:
        close(ours.outcomes[name], theirs.outcomes[name], f"{what} score {name}")
        close(ours.probabilities[name], theirs.probabilities[name], f"{what} probability {name}")
    close(ours.outside, theirs.outside_probability, f"{what} outside")


def compare_moves(ours, theirs) -> None:
    """Compare how far each edited place moved, where only one control edits it."""

    edits = defaultdict(list)
    for edit in theirs.edits:
        place = (edit.layer_index, edit.pass_number, edit.point, edit.position)
        edits[place].append(edit.displacement_norm)
    for place, norms in edits.items():
        if len(norms) == 1:
            close(ours.displacements.get(place, 0), norms[0], f"displacement {place}")
    assert all(norm == 0 or place in edits for place, norm in ours.displacements.items())


def compare_observations(ours, theirs) -> None:
    found = theirs.measurements.observations
    assert ours.observations.keys() == found.keys()
    for name, movement in ours.observations.items():
        other = found[name]
        close(movement.norm_before, other.norm_before, f"{name} norm before")
        close(movement.norm_after, other.norm_after, f"{name} norm after")
        close(movement.displacement, other.displacement_norm, f"{name} displacement")
        assert (movement.projection_before is None) == (other.projection_before is None)
        if movement.projection_before is not None:
            close(movement.projection_before, other.projection_before, f"{name} projection before")
            close(movement.projection_after, other.projection_after, f"{name} projection after")


def compare_scores(ours, theirs) -> None:
    assert (ours.reward is None) == (theirs.score.reward is None)
    if ours.reward is not None:
        close(ours.reward, theirs.score.reward, "reward")
    assert list(ours.components) == [component.id for component in theirs.score.components]
    for component in theirs.score.components:
        mine = ours.components[component.id]
        close(mine["value"], component.value, f"{component.id} value")
        close(mine["contribution"], component.contribution, f"{component.id} contribution")
        if component.kind == "distance":
            close(mine["before"], component.distance_before, f"{component.id} before")
            close(mine["after"], component.distance_after, f"{component.id} after")
            assert len(mine["gaps"]) == len(component.relations)
            for gaps, relation in zip(mine["gaps"], component.relations, strict=True):
                close(gaps[0], relation.gap_before, "gap before")
                close(gaps[1], relation.gap_after, "gap after")
                close(gaps[2], relation.gap_target, "gap target")
    satisfied = {limit.id: limit.satisfied for limit in theirs.score.constraints}
    assert ours.constraints == satisfied
    assert ours.admissible == theirs.score.admissible


def compare(bundle) -> list[independent.Result]:
    """Run every trial both ways and compare every number."""

    payload = independent.read_payload(bundle.archive())
    assert payload.digest == bundle.digest
    assert len(payload.trials) == len(bundle.trials)
    laboratory = independent.Laboratory(payload)
    runner = TrialRunner(bundle, ToyEngine())
    results = []
    for raw, trial in zip(payload.trials, bundle.trials, strict=True):
        assert bundle.trial_by_key[payload.trial_key(raw)] == trial
        ours, theirs = laboratory.run(raw), runner.run(trial)
        compare_readings(ours.before, theirs.measurements.before, "before")
        compare_readings(ours.after, theirs.measurements.after, "after")
        compare_readings(ours.source, theirs.measurements.source, "source")
        assert set(theirs.measurements.quantities) == set(QUANTITIES)
        for name in QUANTITIES:
            close(ours.quantities[name], theirs.measurements.quantities[name], name)
        compare_moves(ours, theirs)
        compare_observations(ours, theirs)
        compare_scores(ours, theirs)
        results.append(ours)
    moved = [
        result.quantities["edit_norm"]
        for raw, result in zip(payload.trials, results, strict=True)
        if raw["condition"] == "edit"
    ]
    assert not moved or max(moved) > 1e-3, "no edit did anything, so nothing was compared"
    return results


# Graphs


def group(graph: GraphBuilder, name: str, words: str) -> None:
    graph.node(name, "outcome_group", words=words)
    graph.wire("model.checkpoint", f"{name}.checkpoint")


def relation(
    graph: GraphBuilder, name: str, a: str, b: str, into: str = "objective", **config
) -> None:
    graph.node(name, "compare_outcomes", **config)
    graph.wire(f"{a}.outcome", f"{name}.a")
    graph.wire(f"{b}.outcome", f"{name}.b")
    graph.wire(f"{name}.criterion", f"{into}.criteria")


def second_edit(graph: GraphBuilder, site: str = "site", **config) -> None:
    graph.node("other_edit", "edit_activation", **config)
    graph.wire(f"{site}.site", "other_edit.site")
    graph.wire("other_edit.edit", "experiment.edits")


def second_site(graph: GraphBuilder, name: str = "other_site", **config) -> None:
    graph.node(name, "activation_site", **config)
    graph.wire("cases.cases", f"{name}.cases")


def contrast(graph: GraphBuilder, site: str = "site", **config) -> None:
    """Measure a direction on two pairs and add it in place of the swap."""

    graph.node("e1", "list_input", items=["Ada played the bass.", "Theo tuned the old bass."])
    graph.node("e2", "list_input", items=["Ada caught the bass.", "Theo hooked the bass."])
    graph.node("examples", "freeze_cases")
    graph.node("direction", "contrast_direction", **config)
    for source, target in [
        ("e1.items", "examples.target"),
        ("e2.items", "examples.source"),
        ("model.checkpoint", "examples.checkpoint"),
        ("examples.cases", "direction.examples"),
        ("direction.direction", "edit.direction"),
        (f"{site}.site", "direction.site"),
    ]:
        graph.wire(source, target)
    graph.config("edit").update(operation="add_direction", minimum=-3, maximum=3, values="-1, 0, 2")


def texts(graph: GraphBuilder, target: str, source: str) -> None:
    graph.config("target")["text"] = target
    graph.config("source")["text"] = source


def sweep(graph: GraphBuilder) -> None:
    graph.config("site")["visits"] = "all"
    graph.config("edit")["values"] = "0, 0.3, 1"


def sweep_mix(graph: GraphBuilder) -> None:
    graph.config("site").update(visits="all", point="mix_output")
    graph.config("edit").update(values="-0.5, 0.4, 1, 1.6", minimum=-1, maximum=2)


def objectives(graph: GraphBuilder) -> None:
    group(graph, "people", "friend\ndoctor")
    group(graph, "money", "cash\nloan\ncoins")
    relation(graph, "g1", "people", "money", goal="hold", weight=0.3)
    relation(graph, "g2", "instruments", "people", goal="shift", amount=-1.5, weight=2)
    graph.node("inner", "objective", weight=0.25)
    graph.wire("inner.objective", "objective.parts")
    relation(graph, "g3", "money", "fish", into="inner", goal="reach", amount=0.7)
    relation(graph, "g4", "people", "fish", into="inner", goal="hold", weight=1.7)
    graph.node("inner_price", "penalty", quantity="edit_cost", weight=0.9)
    graph.wire("inner_price.criterion", "inner.criteria")
    graph.config("site")["visits"] = "L2-3P1-2"


def penalties_and_limits(graph: GraphBuilder) -> None:
    for index, quantity in enumerate(QUANTITIES):
        graph.node(f"p{index}", "penalty", quantity=quantity, weight=0.1 + 0.2 * index)
        graph.wire(f"p{index}.criterion", "objective.criteria")
        graph.node(f"c{index}", "constraint", quantity=quantity, maximum=0.05 * (index + 1))
        graph.wire(f"c{index}.constraint", "experiment.limits")
    graph.config("site")["visits"] = "L2P1-3"


def random_controls(graph: GraphBuilder) -> None:
    graph.config("site")["visits"] = "L1P1, L3P2"
    graph.config("experiment")["random_draws"] = 3


def random_controls_everywhere(graph: GraphBuilder) -> None:
    graph.config("site").update(visits="L2-4P1-2", point="mix_output")
    graph.config("edit").update(site_mode="together")
    second_site(graph, match="the", visits="L3P2")
    second_edit(graph, "other_site", operation="attenuate", values="0, 0.8")
    graph.config("experiment")["random_draws"] = 2


def contrast_at_the_edit(graph: GraphBuilder) -> None:
    contrast(graph, measure_at="edit", normalize="none")
    graph.config("site")["visits"] = "L2P1-3"


def contrast_unit(graph: GraphBuilder) -> None:
    contrast(graph, measure_at="edit", normalize="unit")
    graph.config("site").update(visits="L2P1-2", point="mix_output")


def contrast_at_a_fixed_site(graph: GraphBuilder, normalize: str = "none") -> None:
    second_site(graph, token="last", visits="L4P2")
    contrast(graph, "other_site", measure_at="wired", normalize=normalize)
    graph.config("site")["visits"] = "L2P1-3"


def contrast_unit_at_a_fixed_site(graph: GraphBuilder) -> None:
    contrast_at_a_fixed_site(graph, "unit")


def vector(graph: GraphBuilder, normalize: str = "none") -> None:
    numbers = ", ".join(str(round(0.1 * (-1) ** i * (i % 5), 3)) for i in range(16))
    graph.node("direction", "direction_vector", vector=numbers, normalize=normalize)
    graph.wire("model.checkpoint", "direction.checkpoint")
    graph.wire("direction.direction", "edit.direction")
    graph.config("edit").update(operation="add_direction", minimum=-4, maximum=4, values="-2, 0.7")
    graph.config("experiment")["random_draws"] = 1


def unit_vector(graph: GraphBuilder) -> None:
    vector(graph, "unit")


def borrowed(graph: GraphBuilder) -> None:
    second_site(graph, match="caught", visits="L3P1")
    texts(graph, "Mira caught the bass.", "Mira heard, then caught the bass.")
    graph.wire("other_site.site", "edit.source_site")
    graph.config("site")["visits"] = "L2P1-3"


def multi_token(graph: GraphBuilder) -> None:
    graph.config("instruments")["words"] = "guitar\ndrums played\nzither"
    graph.config("fish")["words"] = "salmon\ntrout stream\neel"
    graph.config("site")["visits"] = "L2P1-2"
    graph.config("experiment")["random_draws"] = 1


def multi_token_mid_sentence(graph: GraphBuilder) -> None:
    multi_token(graph)
    texts(graph, "Mira played the bass by the shore.", "Mira caught the bass.")
    graph.config("experiment")["read_at"] = "edited_token"


def read_at_the_edit(graph: GraphBuilder) -> None:
    texts(graph, "Mira played the bass by the shore.", "Mira caught the bass.")
    graph.config("experiment")["read_at"] = "edited_token"
    graph.config("site")["visits"] = "L4P2-3, L5P1"


def attenuated(graph: GraphBuilder) -> None:
    graph.config("edit").update(operation="attenuate", values="0.25, 1")
    graph.config("site").update(match="played", visits="L0P1, L2P2")
    texts(graph, "Mira played the bass.", "Theo played the trout.")


def together(graph: GraphBuilder) -> None:
    graph.config("site")["visits"] = "L2-4P1-3"
    graph.config("edit")["site_mode"] = "together"


def stacked_edits(graph: GraphBuilder) -> None:
    """Edit one place with two controls, downstream of another edit."""

    graph.config("edit")["site_mode"] = "together"
    graph.config("site")["visits"] = "L2-3P2"
    second_site(graph, match="bass", visits="L3P2")
    second_edit(graph, "other_site", operation="attenuate", values="0, 0.5")


def both_points(graph: GraphBuilder) -> None:
    second_site(graph, match="bass", visits="L2P2", point="mix_output")
    second_edit(graph, "other_site", operation="attenuate", values="0.5, 1")


def unknown_words(graph: GraphBuilder) -> None:
    texts(graph, "Zoë played\tthe “bass”—🎸 bass", "Basses: 魚 caught the bassoon, bass")
    graph.config("site")["visits"] = "L2P1-2"


def observed(graph: GraphBuilder) -> None:
    contrast(graph, measure_at="edit")
    second_site(graph, token="last", visits="L3P3")
    graph.node("watch", "observe_activation")
    graph.wire("other_site.site", "watch.site")
    graph.wire("watch.measurement", "experiment.measurements")
    graph.node("aimed", "observe_activation")
    graph.wire("other_site.site", "aimed.site")
    graph.wire("direction.direction", "aimed.direction")
    graph.wire("aimed.measurement", "experiment.measurements")


def observed_where_edited(graph: GraphBuilder) -> None:
    """Watch places that are edited and also downstream of other edits."""

    together(graph)
    graph.config("site")["visits"] = "L2P1, L3P1, L4P2"
    graph.config("experiment")["random_draws"] = 1
    vector(graph, "unit")
    graph.node("watch", "observe_activation")
    graph.wire("site.site", "watch.site")
    graph.wire("direction.direction", "watch.direction")
    graph.wire("watch.measurement", "experiment.measurements")


def no_objective(graph: GraphBuilder) -> None:
    graph.edges = [edge for edge in graph.edges if edge["target_port"] != "objective"]
    graph.wire("instruments.outcome", "experiment.outcomes")
    graph.wire("fish.outcome", "experiment.outcomes")


def no_source(graph: GraphBuilder) -> None:
    graph.edges = [edge for edge in graph.edges if edge["target_port"] != "source"]
    graph.config("edit")["operation"] = "attenuate"
    graph.config("gap").update(goal="shift", amount=-2)


def sampled_cases(graph: GraphBuilder) -> None:
    add_held_out(graph, "Lena played the bass.", "Lena caught the bass.")
    graph.config("experiment").update(strategy="random", samples=6)


VARIATIONS: list[Callable[[GraphBuilder], None]] = [
    sweep,
    sweep_mix,
    objectives,
    penalties_and_limits,
    random_controls,
    random_controls_everywhere,
    contrast_at_the_edit,
    contrast_unit,
    contrast_at_a_fixed_site,
    contrast_unit_at_a_fixed_site,
    vector,
    unit_vector,
    borrowed,
    multi_token,
    multi_token_mid_sentence,
    read_at_the_edit,
    attenuated,
    together,
    stacked_edits,
    both_points,
    unknown_words,
    observed,
    observed_where_edited,
    no_objective,
    no_source,
    sampled_cases,
]


@pytest.mark.parametrize("vary", VARIATIONS, ids=lambda vary: vary.__name__)
def test_every_number_agrees(compile_bundle, vary) -> None:
    graph = bass_graph()
    vary(graph)
    compare(compile_bundle(graph))


@pytest.mark.parametrize("goal", ["match_source", "reach", "shift", "hold"])
def test_each_goal_agrees(compile_bundle, goal) -> None:
    graph = bass_graph()
    graph.config("gap").update(goal=goal, amount=-1.25, weight=0.6)
    compare(compile_bundle(graph))


def repack(bundle, change) -> bytes:
    """Change a payload's plan and trials by hand, then sign it again."""

    payload = independent.read_payload(bundle.archive())
    manifest, plan, trials = payload.manifest, payload.plan, payload.trials
    change(plan, trials)
    cases = list(payload.cases.values())
    files = {
        "plan.json": independent.json_text(plan).encode(),
        "cases.jsonl": bundle.files["cases.jsonl"],
        "trials.jsonl": "".join(independent.json_text(t) + "\n" for t in trials).encode(),
    }
    for entry in manifest["files"]:
        content = files[entry["path"]]
        entry.update(bytes=len(content), sha256=independent.sha256(content))
    covered = ("format", "format_version", "required_operations", "files", "assets")
    manifest["experiment_digest"] = independent.json_digest({n: manifest[n] for n in covered})
    unasked = ("strategy", "controls", "budget", "retention")
    question = {name: value for name, value in plan.items() if name not in unasked}
    manifest["question_digest"] = independent.json_digest({"cases": cases, "plan": question})
    files["manifest.json"] = independent.json_text(manifest).encode()
    files |= {name: data for name, data in bundle.files.items() if name.startswith("assets/")}
    return zipped(files)


def zipped(files: dict[str, bytes]) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return target.getvalue()


@pytest.mark.parametrize("words", ["guitar", "guitar played\nzither"])
def test_edits_after_the_readout_agree(compile_bundle, words) -> None:
    """The canvas never reads before an edit, but a payload may."""

    graph = bass_graph()
    graph.config("instruments")["words"] = words
    second_site(graph, token="last", visits="L2P1")
    second_edit(graph, "other_site", operation="attenuate", values="0.5")
    graph.config("experiment")["random_draws"] = 1

    def read_early(plan, trials) -> None:
        swap = next(p for p in plan["parameters"] if p["operation"] == "interpolate")
        plan["readout"]["anchor"] = swap["anchor"]

    bundle = verify_files(read_archive(repack(compile_bundle(graph), read_early)))
    compare(bundle)


@pytest.mark.parametrize(
    "text",
    [
        "Mira played the bass",
        "the bass",
        " the  bass basses bass's bass_ bass1 bass-bass",
        "Zoë’s bassé 魚bass bass魚 \N{GUITAR}\x00\x7f",
        "the bass\u0301 bass\u0662 bass\u02b0",
        "e\u0301 \u00e9 \ufb01 \ufeff\u200b\u2028\r\n",
    ],
)
def test_text_becomes_the_same_tokens(text) -> None:
    pieces = ToyEngine().tokenize("toy-recurrent-1", text)
    assert independent.tokenize(text) == [piece.id for piece in pieces]


@pytest.mark.parametrize("sign", ["\N{VULGAR FRACTION ONE HALF}", "\N{ROMAN NUMERAL FOUR}"])
def test_a_number_that_is_not_a_digit_also_continues_a_word(sign) -> None:
    """The documentation counts every Unicode number, and not only the digits."""

    pieces = ToyEngine().tokenize("toy-recurrent-1", f" bass{sign}")
    assert [piece.id for piece in pieces] == independent.tokenize(f" bass{sign}")


def test_canonical_json_agrees() -> None:
    draw = random.Random(7)
    numbers = [
        0.0,
        -0.0,
        1.0,
        1e-6,
        1e-7,
        1.5e-7,
        123456.789,
        5e-324,
        1e21,
        1e22,
        1.7976931348623157e308,
    ]
    while len(numbers) < 2000:
        number = struct.unpack("<d", draw.randbytes(8))[0]
        if math.isfinite(number):
            numbers += [number, draw.uniform(-10, 10)]
    strings = {
        "\ue000": 1,
        "\U00010000": 2,
        'é\u2028/\\"\x01\x7f\n': "\b\f\r\t",
        "a": [True, {}, []],
    }
    for value in (numbers, strings):
        assert independent.json_text(value).encode() == canonical_bytes(value)


def test_the_documented_digests_are_the_real_ones() -> None:
    model = ToyEngine().models()[0]
    page = (Path(__file__).parents[2] / "docs/experiments/toy-model.md").read_text(encoding="utf-8")
    assert model.checkpoint_digest == sha256_hex(independent.json_text(independent.TOY).encode())
    assert model.checkpoint_digest in page and model.tokenizer_digest in page


def test_the_independent_reader_refuses_damage(compile_bundle) -> None:
    files = dict(compile_bundle(bass_graph()).files)
    independent.read_payload(zipped(files))
    damaged = [
        files | {"extra.txt": b""},
        files | {"plan.json": files["plan.json"] + b"\n"},
        files | {"trials.jsonl": files["trials.jsonl"][:-1]},
        files
        | {
            "manifest.json": files["manifest.json"].replace(
                b'format_version":1', b'format_version":2'
            )
        },
        {name: data for name, data in files.items() if name != "cases.jsonl"},
    ]
    for broken in damaged:
        with pytest.raises(independent.PayloadError):
            independent.read_payload(zipped(broken))
