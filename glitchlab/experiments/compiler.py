"""Compile authoring fragments into a portable, content-addressed experiment.

IDs inside the payload come from content, never from canvas node IDs, wiring order or
titles. Moving, renaming or retying the canvas therefore cannot change what gets run.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from .authoring import FragmentError, NodeContext, _choice, _number, _whole, locate
from .bundle import (
    BundleError,
    ExperimentBundle,
    assemble,
    compatibility_problems,
    encode_array,
)
from .canonical import digest_of, sha256_hex, token_digest
from .inventory import WorkerInventory
from .sampling import derived_seed, uniform
from .schema import (
    ActionParameter,
    Anchor,
    AnchorResolution,
    AnchorRule,
    Budget,
    Case,
    CaseInput,
    Constraint,
    ContrastDirection,
    Controls,
    Direction,
    DistanceTerm,
    ExperimentPlan,
    ModelRequirement,
    Objective,
    Observation,
    Outcome,
    ParameterSetting,
    PenaltyTerm,
    Readout,
    Relation,
    Site,
    Strategy,
    Trial,
    VectorDirection,
    WorkerDescription,
    plain,
)
from .scoring import comparison_groups, overlapping_members

DTYPE_SIZES = {"bfloat16": 2, "float16": 2, "float32": 4, "float64": 8}


class CompileIssue(BaseModel):
    """One problem or remark, tied to the canvas node that can fix it."""

    severity: Literal["error", "warning", "info"]
    code: str
    message: str
    node_id: str | None = None
    node_path: list[str] = Field(default_factory=list)


class ParameterSummary(BaseModel):
    """One control as people see it."""

    id: str
    label: str
    operation: str
    minimum: float
    maximum: float
    values: list[float]
    sites: list[str]
    site_mode: str


class WorkerEligibility(BaseModel):
    """Whether one configured worker can run the experiment, and why not."""

    name: str
    label: str
    device: str
    simulated: bool
    eligible: bool
    reasons: list[str] = Field(default_factory=list)


class ExperimentReport(BaseModel):
    """The result of checking an experiment before anything runs."""

    ok: bool
    issues: list[CompileIssue]
    title: str = ""
    question: str = ""
    experiment_digest: str | None = None
    question_digest: str | None = None
    simulated: bool = False
    trial_count: int = 0
    conditions: dict[str, int] = Field(default_factory=dict)
    cases: dict[str, int] = Field(default_factory=dict)
    parameters: list[ParameterSummary] = Field(default_factory=list)
    outcomes: dict[str, str] = Field(default_factory=dict)
    has_objective: bool = False
    evidence_bytes: int = 0
    workers: list[WorkerEligibility] = Field(default_factory=list)


@dataclass
class CompileResult:
    """A report, plus the bundle when nothing blocks it."""

    report: ExperimentReport
    bundle: ExperimentBundle | None = None


class _BlockedError(Exception):
    """Compilation cannot continue. The reasons are already recorded as issues."""


def _short(prefix: str, content: Any) -> str:
    return f"{prefix}-{digest_of(content)[:12]}"


@dataclass
class _Compiler:
    inputs: dict[str, Any]
    config: dict[str, Any]
    context: NodeContext
    issues: list[CompileIssue] = field(default_factory=list)
    labels: dict[str, str] = field(default_factory=dict)
    sites: dict[str, Site] = field(default_factory=dict)
    anchors: dict[str, Anchor] = field(default_factory=dict)
    anchor_origins: dict[str, dict[str, Any]] = field(default_factory=dict)
    directions: dict[str, Direction] = field(default_factory=dict)
    assets: dict[str, tuple[str, list[int], bytes]] = field(default_factory=dict)
    outcomes: dict[str, Outcome] = field(default_factory=dict)
    outcome_origins: dict[str, dict[str, Any]] = field(default_factory=dict)
    cases: dict[str, Case] = field(default_factory=dict)
    frozen: dict[str, dict[str, Any]] = field(default_factory=dict)
    case_origins: dict[str, dict[str, Any]] = field(default_factory=dict)
    case_order: list[str] = field(default_factory=list)

    # --- issues ----------------------------------------------------------------------

    def note(
        self, severity: str, code: str, message: str, origin: dict[str, Any] | None = None
    ) -> None:
        path = list(origin["path"]) if origin else list(self.context.path)
        issue = CompileIssue(
            severity=severity,
            code=code,
            message=message,
            node_id=path[0] if path else None,
            node_path=path,
        )
        if issue not in self.issues:
            self.issues.append(issue)

    def stop_if_blocked(self) -> None:
        if any(issue.severity == "error" for issue in self.issues):
            raise _BlockedError

    def name(self, identifier: str, origin: dict[str, Any]) -> str:
        self.labels.setdefault(identifier, origin["title"])
        return identifier

    # --- registering parts -----------------------------------------------------------

    def anchor(self, rule_data: dict[str, Any], origin: dict[str, Any]) -> str:
        rule = AnchorRule.model_validate(rule_data)
        identifier = _short("anchor", plain(rule))
        self.anchors.setdefault(identifier, Anchor(id=identifier, rule=rule))
        self.anchor_origins.setdefault(identifier, origin)
        return identifier

    def site(self, visit: Iterable[int], point: str) -> str:
        layer, number = visit
        content = {"layer_index": layer, "pass_number": number, "point": point}
        identifier = f"l{layer}p{number}-{digest_of(content)[:6]}"
        self.sites.setdefault(identifier, Site(id=identifier, **content))
        place = next((item.label for item in self.descriptor.points if item.id == point), point)
        self.labels.setdefault(identifier, f"Layer {layer} · pass {number} · {place.lower()}")
        return identifier

    def site_ids(self, fragment: dict[str, Any]) -> list[str]:
        return [self.site(visit, fragment["point"]) for visit in fragment["visits"]]

    def case(
        self,
        row: dict[str, Any],
        split: str,
        family: str,
        origin: dict[str, Any],
    ) -> str:
        def frozen(value: dict[str, Any] | None) -> CaseInput | None:
            if value is None:
                return None
            ids = [piece["id"] for piece in value["tokens"]]
            return CaseInput(text=value["text"], token_ids=ids, token_sha256=token_digest(ids))

        target, source = frozen(row["target"]), frozen(row["source"])
        assert target is not None
        content = {
            "target": target.token_ids,
            "source": source.token_ids if source else None,
            "reference": split == "reference",
        }
        identifier = _short("case", content)
        known = self.cases.get(identifier)
        if known is not None:
            if known.split != split:
                self.note(
                    "error",
                    "case_in_two_splits",
                    f"“{target.text}” is both a search case and a held-out case. A held-out "
                    "case only means something if nothing was tuned on it.",
                    origin,
                )
            elif split != "reference":
                self.note(
                    "warning",
                    "duplicate_case",
                    f"“{target.text}” appears more than once and will be tested once.",
                    origin,
                )
            return identifier
        self.cases[identifier] = Case(
            id=identifier,
            split=split,
            family=family,
            target=target,
            source=source,
            metadata=row.get("metadata", {}),
        )
        self.frozen[identifier] = row
        self.case_origins[identifier] = origin
        self.case_order.append(identifier)
        self.labels.setdefault(identifier, target.text)
        return identifier

    def direction(self, fragment: dict[str, Any]) -> str:
        origin = fragment["origin"]
        if fragment["form"] == "vector":
            payload = encode_array(fragment["values"], "float64")
            digest = sha256_hex(payload)
            self.assets[digest] = ("float64", [len(fragment["values"])], payload)
            content: dict[str, Any] = {"asset": digest, "normalize": fragment["normalize"]}
            identifier = _short("direction", content)
            self.directions.setdefault(identifier, VectorDirection(id=identifier, **content))
            return self.name(identifier, origin)
        site = fragment["site"]
        anchor = self.anchor(site["rule"], site["origin"])
        rule = self.anchors[anchor].rule
        case_ids = []
        for row in fragment["cases"]:
            case_id = self.case(row, "reference", "", origin)
            self.cases[case_id].anchors[anchor] = self.resolution(rule, row)
            case_ids.append(case_id)
        content = {
            "anchor": anchor,
            "case_ids": sorted(set(case_ids)),
            "normalize": fragment["normalize"],
        }
        if fragment["measure_at"] == "wired":
            content["site"] = self.site(site["visits"][0], site["point"])
        identifier = _short("direction", content)
        self.directions.setdefault(identifier, ContrastDirection(id=identifier, **content))
        return self.name(identifier, origin)

    @staticmethod
    def resolution(rule: AnchorRule, row: dict[str, Any]) -> AnchorResolution:
        def position(value: dict[str, Any] | None) -> dict[str, Any] | None:
            found = locate(rule, value)
            return (
                None if found is None else {"index": found["index"], "token_id": found["token_id"]}
            )

        target = position(row["target"])
        try:
            source = position(row["source"])
        except FragmentError:
            source = None
        return AnchorResolution.model_validate({"target": target, "source": source})

    def outcome(self, fragment: dict[str, Any]) -> str:
        origin = fragment["origin"]
        members = []
        for member in fragment["members"]:
            ids = [piece["id"] for piece in member["tokens"]]
            members.append(ids)
            if len(ids) > 1:
                self.note(
                    "info",
                    "multi_token_word",
                    f"“{member['text']}” is {len(ids)} tokens for this model, so its whole "
                    "sequence is scored.",
                    origin,
                )
        members = [list(item) for item in sorted({tuple(ids) for ids in members})]
        identifier = _short("outcome", members)
        self.outcomes.setdefault(identifier, Outcome(id=identifier, members=members))
        self.outcome_origins.setdefault(identifier, origin)
        return self.name(identifier, origin)

    # --- the plan --------------------------------------------------------------------

    def compile(self) -> ExperimentBundle:
        inventory = self.context.inventory
        case_sets = self.inputs.get("cases", [])
        edits = self.inputs.get("edits", [])
        observations = self.inputs.get("measurements", [])
        objective_fragment = self.inputs.get("objective")
        direct_outcomes = self.inputs.get("outcomes", [])
        limits = self.inputs.get("limits", [])
        for values, kind, port in (
            (case_sets, "case_set", "Cases"),
            (edits, "edit", "Edits"),
            (observations, "observation", "Also watch"),
            (direct_outcomes, "outcome", "Word groups"),
            (limits, "constraint", "Limits"),
            (
                [objective_fragment] if objective_fragment is not None else [],
                "objective",
                "Objective",
            ),
        ):
            if any(not isinstance(item, dict) or item.get("kind") != kind for item in values):
                self.note(
                    "error", "wrong_value", f"{port} needs a value from a matching experiment node."
                )
        self.stop_if_blocked()

        models = {item["model"] for item in [*case_sets, *edits, *observations, *direct_outcomes]}
        if objective_fragment:
            models.update(
                relation["model"]
                for term in objective_fragment["distances"]
                for relation in term["relations"]
            )
        if len(models) != 1:
            self.note(
                "error",
                "several_checkpoints",
                f"One experiment uses one checkpoint. This one mixes {', '.join(sorted(models))}.",
            )
            self.stop_if_blocked()
        self.descriptor = inventory.model(next(iter(models)))

        for fragment in case_sets:
            for row in fragment["cases"]:
                self.case(row, fragment["split"], fragment["family"], fragment["origin"])
        played = list(self.case_order)
        search = [item for item in played if self.cases[item].split == "search"]
        held_out = [item for item in played if self.cases[item].split == "held_out"]
        if not search:
            self.note(
                "error",
                "no_search_cases",
                "Every case is held out. Mark at least one set of cases as search.",
                case_sets[0]["origin"] if case_sets else None,
            )
        shared = {self.cases[item].target.text for item in search} & {
            self.cases[item].target.text for item in held_out
        }
        for text in sorted(shared):
            self.note(
                "warning",
                "held_out_target_seen",
                f"The target “{text}” appears in both splits with different sources.",
            )

        parameters, values = self._parameters(edits)
        readout_anchor = self._readout_anchor(edits)
        watched = []
        for fragment in observations:
            site = fragment["site"]
            direction = self.direction(fragment["direction"]) if fragment["direction"] else None
            for site_id in self.site_ids(site):
                content = {
                    "anchor": self.anchor(site["rule"], site["origin"]),
                    "site": site_id,
                    "direction": direction,
                }
                identifier = _short("watch", content)
                if all(item.id != identifier for item in watched):
                    watched.append(Observation(id=identifier, **content))
                self.name(identifier, fragment["origin"])

        for fragment in direct_outcomes:
            self.outcome(fragment)
        objective, needs_source = self._objective(objective_fragment)
        constraints = self._constraints(limits)
        self._check_outcomes(objective)
        self._resolve_anchors(played, parameters, watched, readout_anchor, needs_source)
        self.stop_if_blocked()

        if objective is None:
            self.note(
                "info",
                "no_objective",
                "No objective is wired in, so results show raw scores without a reward.",
            )
        if held_out:
            self.note(
                "info",
                "held_out_sealed",
                f"{len(held_out)} held-out case{'s stay' if len(held_out) != 1 else ' stays'} "
                "sealed during runs and play. Play can test one frozen setting on them.",
            )
        if not self.outcomes:
            self.note(
                "warning",
                "no_outcomes",
                "No word groups are measured, so results only show individual next tokens.",
            )

        strategy, controls = self._strategy(parameters, values)
        max_trials = _whole(
            self.config.get("max_trials", 500), "Most trials", minimum=1, maximum=1_000_000
        )
        retention = _choice(
            self.config.get("retention", "scores"),
            ("scores", "vectors", "distributions"),
            "Keep",
        )
        max_evidence = int(
            _number(self.config.get("max_evidence_mb", 256), "Most evidence") * 1024 * 1024
        )
        trials = self._trials(sorted(search), parameters, strategy, controls, max_trials)
        multi = any(
            len(member) > 1 for outcome in self.outcomes.values() for member in outcome.members
        )
        plan = ExperimentPlan(
            model=ModelRequirement(
                ref=self.descriptor.ref,
                checkpoint_digest=self.descriptor.checkpoint_digest,
                tokenizer_digest=self.descriptor.tokenizer_digest,
                width=self.descriptor.width,
                vocabulary_size=self.descriptor.vocabulary_size,
            ),
            anchors=sorted(self.anchors.values(), key=lambda item: item.id),
            sites=sorted(
                self.sites.values(),
                key=lambda item: (item.pass_number, item.layer_index, item.point),
            ),
            directions=sorted(self.directions.values(), key=lambda item: item.id),
            parameters=parameters,
            readout=Readout(
                anchor=readout_anchor,
                score_space="log_probability" if multi else "logit",
                outcomes=sorted(self.outcomes.values(), key=lambda item: item.id),
            ),
            observations=sorted(watched, key=lambda item: item.id),
            objective=objective,
            constraints=constraints,
            controls=controls,
            strategy=strategy,
            budget=Budget(max_trials=max_trials, max_evidence_bytes=max_evidence),
            retention=retention,
        )
        evidence = evidence_bytes(plan, trials, self.descriptor.activation_dtype)
        if evidence > max_evidence:
            self.note(
                "error",
                "too_much_evidence",
                f"This would keep about {evidence / 1048576:,.1f} MB of arrays, over the limit "
                f"of {max_evidence / 1048576:,.0f} MB. Keep less, or raise the limit.",
            )
            self.stop_if_blocked()
        annotations = {
            "title": self.context.title,
            "question": str(self.config.get("question", "")).strip(),
            "labels": self.labels,
            "case_order": self.case_order,
            "simulated": self.descriptor.simulated,
        }
        cases = sorted(self.cases.values(), key=lambda item: item.id)
        return assemble(plan, cases, trials, self.assets, annotations)

    def _parameters(
        self, edits: list[dict[str, Any]]
    ) -> tuple[list[ActionParameter], dict[str, list[float]]]:
        parameters: dict[str, ActionParameter] = {}
        values: dict[str, list[float]] = {}
        for fragment in edits:
            origin = fragment["origin"]
            site, source_site = fragment["site"], fragment["source_site"]
            content = {
                "operation": fragment["operation"],
                "anchor": self.anchor(site["rule"], site["origin"]),
                "sites": self.site_ids(site),
                "site_mode": fragment["site_mode"] if len(site["visits"]) > 1 else "each",
                "source_site": (
                    self.site(source_site["visits"][0], source_site["point"])
                    if source_site
                    else None
                ),
                "source_anchor": (
                    self.anchor(source_site["rule"], source_site["origin"]) if source_site else None
                ),
                "direction": (
                    self.direction(fragment["direction"]) if fragment["direction"] else None
                ),
                "minimum": fragment["minimum"],
                "maximum": fragment["maximum"],
            }
            identifier = _short("edit", content)
            if identifier in parameters:
                self.note(
                    "error",
                    "duplicate_edit",
                    "This edit is the same as another one wired into the experiment.",
                    origin,
                )
                continue
            parameters[identifier] = ActionParameter(id=identifier, **content)
            values[identifier] = fragment["values"]
            self.name(identifier, origin)
        return sorted(parameters.values(), key=lambda item: item.id), values

    def _readout_anchor(self, edits: list[dict[str, Any]]) -> str:
        where = _choice(
            self.config.get("read_at", "last_token"), ("last_token", "edited_token"), "Read scores"
        )
        if where == "edited_token":
            rules = {self.anchor(edit["site"]["rule"], edit["site"]["origin"]) for edit in edits}
            if len(rules) != 1:
                self.note(
                    "error",
                    "no_edited_token",
                    "Reading at the edited token needs edits that share one token.",
                )
                self.stop_if_blocked()
            return next(iter(rules))
        return self.anchor({"kind": "last_token"}, self.context.origin())

    def _objective(self, fragment: dict[str, Any] | None) -> tuple[Objective | None, bool]:
        if fragment is None:
            return None, False
        distances, penalties, needs_source = [], [], False
        for term in fragment["distances"]:
            relations = []
            for item in term["relations"]:
                a, b = self.outcome(item["a"]), self.outcome(item["b"])
                if a == b:
                    self.note(
                        "error",
                        "same_group_twice",
                        "Both sides of this comparison are the same words.",
                        item["origin"],
                    )
                needs_source = needs_source or item["goal"] == "match_source"
                relations.append(
                    Relation(
                        a=a, b=b, goal=item["goal"], amount=item["amount"], weight=item["weight"]
                    )
                )
            relations.sort(key=lambda item: digest_of(plain(item)))
            content = {"weight": term["weight"], "relations": relations}
            identifier = _short(
                "distance",
                {"weight": term["weight"], "relations": [plain(item) for item in relations]},
            )
            if all(item.id != identifier for item in distances):
                distances.append(DistanceTerm(id=identifier, **content))
                self.name(identifier, term["origin"])
            else:
                self.note(
                    "error",
                    "duplicate_term",
                    "The same comparisons are counted twice. Raise their importance instead.",
                    term["origin"],
                )
            self._check_reachable(relations, term["origin"])
        totals: dict[str, float] = {}
        for item in fragment["penalties"]:
            totals[item["quantity"]] = totals.get(item["quantity"], 0.0) + item["weight"]
            self.name(f"penalty-{item['quantity'].replace('_', '-')}", item["origin"])
        for quantity, weight in sorted(totals.items()):
            penalties.append(
                PenaltyTerm(
                    id=f"penalty-{quantity.replace('_', '-')}", quantity=quantity, weight=weight
                )
            )
        return (
            Objective(distances=sorted(distances, key=lambda item: item.id), penalties=penalties),
            needs_source,
        )

    def _check_reachable(self, relations: list[Relation], origin: dict[str, Any]) -> None:
        """Warn when fixed gaps around a loop cannot all hold at once."""

        for goals in ({"reach"}, {"shift", "hold"}):
            levels: dict[str, float] = {}
            pending = [item for item in relations if item.goal in goals and item.weight > 0]
            while pending:
                edge = next(
                    (item for item in pending if item.a in levels or item.b in levels), None
                )
                if edge is None:
                    levels[pending[0].b] = 0.0
                    continue
                pending.remove(edge)
                if edge.a in levels and edge.b in levels:
                    if abs(levels[edge.a] - levels[edge.b] - edge.amount) > 1e-9:
                        self.note(
                            "warning",
                            "conflicting_goals",
                            "These comparisons contradict each other around a loop, so no edit "
                            "can satisfy all of them.",
                            origin,
                        )
                        return
                elif edge.b in levels:
                    levels[edge.a] = levels[edge.b] + edge.amount
                else:
                    levels[edge.b] = levels[edge.a] - edge.amount

    def _constraints(self, limits: list[dict[str, Any]]) -> list[Constraint]:
        tightest: dict[str, tuple[float, dict[str, Any]]] = {}
        for item in limits:
            known = tightest.get(item["quantity"])
            if known is None or item["maximum"] < known[0]:
                tightest[item["quantity"]] = (item["maximum"], item["origin"])
        result = []
        for quantity, (maximum, origin) in sorted(tightest.items()):
            identifier = f"limit-{quantity.replace('_', '-')}"
            result.append(Constraint(id=identifier, quantity=quantity, maximum=maximum))
            self.name(identifier, origin)
        return result

    def _check_outcomes(self, objective: Objective | None) -> None:
        outcomes = sorted(self.outcomes.values(), key=lambda item: item.id)
        overlap = overlapping_members(outcomes)
        if overlap:
            left, right, first, second = overlap
            word = self._member_text(left, first)
            other = self._member_text(right, second)
            message = (
                f"“{word}” is in both “{self.labels[left]}” and “{self.labels[right]}”. "
                "Groups must not share words, or their probabilities would be counted twice."
                if first == second
                else f"“{word}” and “{other}” start the same way, so one contains the other. "
                "Use words that cannot both happen."
            )
            self.note("error", "overlapping_outcomes", message, self.outcome_origins[right])
        if objective is None or not objective.distances:
            return
        relations = [item for term in objective.distances for item in term.relations]
        groups = comparison_groups(self.outcomes, relations)
        if len(groups) > 1:
            names = "; ".join(
                " + ".join(sorted(self.labels[item] for item in group)) for group in groups
            )
            self.note(
                "info",
                "unmeasured_relationship",
                f"Nothing in the objective connects these: {names}. They can drift apart "
                "without costing any reward.",
            )

    def _member_text(self, outcome_id: str, member: list[int]) -> str:
        fragments = [*self.inputs.get("outcomes", [])]
        if self.inputs.get("objective"):
            fragments += [
                side
                for term in self.inputs["objective"]["distances"]
                for relation in term["relations"]
                for side in (relation["a"], relation["b"])
            ]
        for fragment in fragments:
            for item in fragment["members"]:
                if [piece["id"] for piece in item["tokens"]] == member:
                    return item["text"]
        return str(member)

    def _resolve_anchors(
        self,
        played: list[str],
        parameters: list[ActionParameter],
        watched: list[Observation],
        readout_anchor: str,
        needs_source: bool,
    ) -> None:
        wanted = {readout_anchor, *(item.anchor for item in watched)}
        source_anchors = {readout_anchor} if needs_source else set()
        for parameter in parameters:
            wanted.add(parameter.anchor)
            if parameter.operation == "interpolate":
                wanted.add(parameter.source_anchor or parameter.anchor)
                source_anchors.add(parameter.source_anchor or parameter.anchor)
        edit_anchors = {parameter.anchor for parameter in parameters}
        for case_id in played:
            case, row = self.cases[case_id], self.frozen[case_id]
            if source_anchors and case.source is None:
                self.note(
                    "error",
                    "source_needed",
                    f"“{case.target.text}” has no source. Moving toward the source, or matching "
                    "it, needs a paired input.",
                    self.case_origins[case_id],
                )
                continue
            for anchor_id in sorted(wanted):
                rule = self.anchors[anchor_id].rule
                try:
                    resolved = self.resolution(rule, row)
                    if anchor_id in source_anchors:
                        locate(rule, row["source"])
                except FragmentError as exc:
                    self.note("error", "token_not_found", str(exc), self.anchor_origins[anchor_id])
                    continue
                case.anchors[anchor_id] = resolved
            readout = case.anchors.get(readout_anchor)
            for anchor_id in edit_anchors:
                edited = case.anchors.get(anchor_id)
                if readout and edited and edited.target.index > readout.target.index:
                    self.note(
                        "warning",
                        "edit_after_readout",
                        f"In “{case.target.text}” the edit comes after the scores are read, so "
                        "it cannot change them.",
                        self.anchor_origins[anchor_id],
                    )

    def _strategy(
        self, parameters: list[ActionParameter], values: dict[str, list[float]]
    ) -> tuple[Strategy, Controls]:
        kind = _choice(
            self.config.get("strategy", "grid"), ("grid", "one_at_a_time", "random"), "Settings"
        )
        seed = _whole(self.config.get("seed", 151), "Seed")
        samples = 0
        if kind == "random":
            samples = _whole(
                self.config.get("samples", 20), "Random settings", minimum=1, maximum=100_000
            )
        if kind == "one_at_a_time":
            for parameter in parameters:
                if not parameter.minimum <= 0 <= parameter.maximum:
                    self.note(
                        "error",
                        "no_neutral_value",
                        f"Varying one edit at a time rests the others at 0, which "
                        f"“{self.labels[parameter.id]}” does not allow.",
                    )
            self.stop_if_blocked()
        controls = Controls(
            self_patch=bool(self.config.get("self_patch", True)) and bool(parameters),
            random_direction_draws=(
                _whole(self.config.get("random_draws", 0), "Random-direction draws", maximum=100)
                if parameters
                else 0
            ),
        )
        return (
            Strategy(
                kind=kind if parameters else "grid",
                values={} if kind == "random" else values,
                samples=samples if parameters else 0,
                seed=seed,
            ),
            controls,
        )

    def _trials(
        self,
        search: list[str],
        parameters: list[ActionParameter],
        strategy: Strategy,
        controls: Controls,
        limit: int,
    ) -> list[Trial]:
        places: list[dict[str, list[str]]] = (
            [
                {
                    parameter.id: chosen
                    for parameter, chosen in zip(parameters, combination, strict=True)
                }
                for combination in itertools.product(
                    *(
                        [parameter.sites]
                        if parameter.site_mode == "together"
                        else [[site] for site in parameter.sites]
                        for parameter in parameters
                    )
                )
            ]
            if math.prod(len(item.sites) for item in parameters) <= limit
            else []
        )
        if strategy.kind == "random":
            settings_count = strategy.samples
        elif strategy.kind == "one_at_a_time":
            settings_count = sum(len(values) for values in strategy.values.values())
        else:
            settings_count = math.prod(len(values) for values in strategy.values.values())
        per_place = settings_count * (1 + controls.random_direction_draws) + controls.self_patch
        combinations = math.prod(
            1 if item.site_mode == "together" else len(item.sites) for item in parameters
        )
        total = len(search) * (1 + (combinations * per_place if parameters else 0))
        if total > limit:
            self.note(
                "error",
                "too_many_trials",
                f"This asks for {total:,} trials and the limit is {limit:,}. Use fewer "
                "strengths or sites, or raise the limit.",
            )
            self.stop_if_blocked()

        def settings() -> list[dict[str, float]]:
            names = [item.id for item in parameters]
            if strategy.kind == "random":
                return [
                    {
                        item.id: round(
                            item.minimum
                            + uniform(strategy.seed, f"sample/{item.id}", index)
                            * (item.maximum - item.minimum),
                            6,
                        )
                        for item in parameters
                    }
                    for index in range(strategy.samples)
                ]
            if strategy.kind == "one_at_a_time":
                rows = [
                    {**dict.fromkeys(names, 0.0), name: value}
                    for name in names
                    for value in strategy.values[name]
                ]
                return [row for index, row in enumerate(rows) if row not in rows[:index]]
            return [
                dict(zip(names, combination, strict=True))
                for combination in itertools.product(*(strategy.values[name] for name in names))
            ]

        chosen = settings() if parameters else []
        strongest = {item.id: max((row[item.id] for row in chosen), key=abs) for item in parameters}
        moving = [row for row in chosen if any(row.values())]
        trials: list[Trial] = []

        def add(case: str, condition: str, **extra: Any) -> None:
            trials.append(Trial(index=len(trials), case=case, condition=condition, **extra))

        def at(place: dict[str, list[str]], row: dict[str, float]) -> dict[str, ParameterSetting]:
            return {
                name: ParameterSetting(value=row[name], sites=place[name]) for name in sorted(place)
            }

        for case in search:
            add(case, "untouched", pair=case)
            if not parameters:
                continue
            for place in places:
                pair = f"{case}/{digest_of(place)[:12]}"
                if controls.self_patch:
                    # Self-patching ignores the value, so record the strongest declared one.
                    add(case, "self_patch", settings=at(place, strongest), pair=pair)
                for row in chosen:
                    add(case, "edit", settings=at(place, row), pair=pair)
                # One draw keeps its direction at every strength, so it traces a curve of its own.
                for row, draw in itertools.product(moving, range(controls.random_direction_draws)):
                    add(
                        case,
                        "random_direction",
                        settings=at(place, row),
                        pair=pair,
                        draw=draw,
                        seed=derived_seed(strategy.seed, f"random/{pair}/{draw}"),
                    )
        return trials


def evidence_bytes(plan: ExperimentPlan, trials: list[Trial], dtype: str) -> int:
    """Estimate how many bytes of arrays a run will keep."""

    if plan.retention == "scores":
        return 0
    size = DTYPE_SIZES.get(dtype, 8)
    vector = plan.model.width * size
    total = 0
    for trial in trials:
        total += sum(2 * vector * len(item.sites) for item in trial.settings.values())
        total += 2 * vector * len(plan.observations)
        if plan.retention == "distributions":
            total += 2 * plan.model.vocabulary_size * size
    return total


def eligibility(bundle: ExperimentBundle, inventory: WorkerInventory) -> list[WorkerEligibility]:
    """Ask which configured workers could run a bundle."""

    result = []
    for name, description in inventory.reachable().items():
        if not isinstance(description, WorkerDescription):
            result.append(
                WorkerEligibility(
                    name=name,
                    label=name,
                    device="",
                    simulated=False,
                    eligible=False,
                    reasons=[str(description)],
                )
            )
            continue
        reasons = compatibility_problems(
            bundle.plan, bundle.cases, description.operations, description.models
        )
        result.append(
            WorkerEligibility(
                name=name,
                label=description.label,
                device=description.device,
                simulated=description.simulated,
                eligible=not reasons,
                reasons=reasons,
            )
        )
    return result


def report_for(
    bundle: ExperimentBundle, inventory: WorkerInventory, issues: list[CompileIssue]
) -> ExperimentReport:
    """Describe a verified bundle for people."""

    notes = bundle.manifest.annotations
    labels = notes.get("labels", {})
    conditions: dict[str, int] = {}
    for trial in bundle.trials:
        conditions[trial.condition] = conditions.get(trial.condition, 0) + 1
    splits: dict[str, int] = {}
    for case in bundle.cases:
        splits[case.split] = splits.get(case.split, 0) + 1
    workers = eligibility(bundle, inventory)
    found = next(
        (model for model in inventory.models() if model.ref == bundle.plan.model.ref), None
    )
    return ExperimentReport(
        ok=True,
        issues=issues,
        title=str(notes.get("title", "")),
        question=str(notes.get("question", "")),
        experiment_digest=bundle.digest,
        question_digest=bundle.manifest.question_digest,
        simulated=bool(found.simulated if found else notes.get("simulated", False)),
        trial_count=len(bundle.trials),
        conditions=conditions,
        cases=splits,
        parameters=[
            ParameterSummary(
                id=item.id,
                label=labels.get(item.id, item.id),
                operation=item.operation,
                minimum=item.minimum,
                maximum=item.maximum,
                values=bundle.plan.strategy.values.get(item.id, []),
                sites=item.sites,
                site_mode=item.site_mode,
            )
            for item in bundle.plan.parameters
        ],
        outcomes={item.id: labels.get(item.id, item.id) for item in bundle.plan.readout.outcomes},
        has_objective=bundle.plan.objective is not None,
        evidence_bytes=evidence_bytes(
            bundle.plan, bundle.trials, found.activation_dtype if found else "float64"
        ),
        workers=workers,
    )


def compile_experiment(
    config: dict[str, Any], inputs: dict[str, Any], context: NodeContext
) -> CompileResult:
    """Compile everything wired into one Experiment node."""

    compiler = _Compiler(inputs, config, context)
    bundle = None
    try:
        bundle = compiler.compile()
    except _BlockedError:
        pass
    except FragmentError as exc:
        compiler.note("error", "invalid_setting", str(exc))
    except BundleError as exc:
        for problem in exc.problems[:10]:
            compiler.note("error", "invalid_bundle", problem)
    except ValidationError as exc:
        compiler.note("error", "invalid_bundle", exc.errors()[0]["msg"])
    if bundle is None:
        return CompileResult(
            ExperimentReport(
                ok=False,
                issues=compiler.issues,
                title=context.title,
                question=str(config.get("question", "")).strip(),
            )
        )
    report = report_for(bundle, context.inventory, compiler.issues)
    if not any(worker.eligible for worker in report.workers):
        reasons = [reason for worker in report.workers for reason in worker.reasons]
        report.issues.append(
            CompileIssue(
                severity="warning",
                code="no_eligible_worker",
                message="No configured worker can run this. " + (reasons[0] if reasons else ""),
                node_id=context.path[0] if context.path else None,
                node_path=list(context.path),
            )
        )
    return CompileResult(report, bundle)
