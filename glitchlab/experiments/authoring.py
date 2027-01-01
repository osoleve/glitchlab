"""Turn experiment nodes into declarative fragments the compiler can assemble.

Each node emits plain JSON tagged with a ``kind`` and an ``origin``. Fragments travel over
ordinary typed wires, so saved workflows, folds and promoted controls all work with them.
Origins let an error point back at the responsible node. They never enter the payload.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .inventory import WorkerInventory
from .schema import AnchorRule, ModelDescriptor, TokenPiece

EXPERIMENT_KINDS = frozenset(
    {
        "checkpoint",
        "freeze_cases",
        "activation_site",
        "edit_activation",
        "contrast_direction",
        "direction_vector",
        "outcome_group",
        "observe_activation",
        "compare_outcomes",
        "penalty",
        "constraint",
        "objective",
        "experiment",
    }
)
VISIT_PATTERN = re.compile(r"^L(\d+)(?:-L?(\d+))?P(\d+)(?:-P?(\d+))?$", re.IGNORECASE)
MAX_CASES = 10_000
MAX_VALUES = 1_000
OCCURRENCES = {"last": -1, "first": 1, "second": 2, "third": 3, "fourth": 4}


class FragmentError(ValueError):
    """A node's configuration cannot be used, possibly because of another node."""

    def __init__(self, message: str, *, path: list[str] | None = None) -> None:
        super().__init__(message)
        self.path = path


@dataclass(frozen=True)
class NodeContext:
    """Who is asking, for error messages and provenance."""

    path: tuple[str, ...]
    title: str
    inventory: WorkerInventory
    named: bool = True

    def origin(self) -> dict[str, Any]:
        """Return the canvas location recorded on a fragment."""

        return {"path": list(self.path), "title": self.title}


# --- small parsers ---------------------------------------------------------------------


def _number(value: Any, label: str) -> float:
    if isinstance(value, bool) or value is None or value == "":
        raise FragmentError(f"{label} needs a number.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise FragmentError(f"{label} needs a number, not {value!r}.") from exc
    if not math.isfinite(number):
        raise FragmentError(f"{label} must be a finite number.")
    return number


def _whole(value: Any, label: str, *, minimum: int = 0, maximum: int = 2**53 - 1) -> int:
    number = _number(value, label)
    if number != int(number) or not minimum <= number <= maximum:
        raise FragmentError(f"{label} must be a whole number from {minimum:,} to {maximum:,}.")
    return int(number)


def _choice(value: Any, options: Iterable[str], label: str) -> str:
    text = str(value)
    if text not in options:
        raise FragmentError(f"{label} cannot be {text!r}. Choose {', '.join(options)}.")
    return text


def parse_values(raw: Any, label: str = "Strengths") -> list[float]:
    """Read ``0, 0.5, 1``, an inclusive ``start:stop:step`` range, or a collection."""

    parts = raw if isinstance(raw, list) else re.split(r"[,\n]", str(raw))
    values: list[float] = []
    for part in parts:
        text = str(part).strip()
        if not text:
            continue
        if ":" in text:
            pieces = text.split(":")
            if len(pieces) != 3:
                raise FragmentError(f"{label} ranges look like 0:1:0.25, not {text!r}.")
            start, stop, step = (_number(piece, label) for piece in pieces)
            if step == 0 or (stop - start) / step < 0:
                raise FragmentError(f"The range {text!r} never reaches its end.")
            count = math.floor((stop - start) / step + 1e-9) + 1
            if count > MAX_VALUES:
                raise FragmentError(f"The range {text!r} has more than {MAX_VALUES:,} values.")
            # Rounding keeps 0:1:0.1 at 0.3 rather than 0.30000000000000004.
            values.extend(round(start + step * index, 12) for index in range(count))
        else:
            values.append(_number(part if not isinstance(part, str) else text, label))
    unique = sorted({value + 0.0 for value in values})
    if not unique:
        raise FragmentError(f"{label} needs at least one value.")
    if len(unique) > MAX_VALUES:
        raise FragmentError(f"{label} accepts at most {MAX_VALUES:,} values.")
    return unique


def parse_visits(raw: Any, descriptor: ModelDescriptor, point: str) -> list[tuple[int, int]]:
    """Read layer and pass choices such as ``L3P2``, ``L2-4P1-3`` or ``all``."""

    support = {site.layer_index: site for site in descriptor.sites}
    available = [
        (site.layer_index, number)
        for site in descriptor.sites
        if point in site.points
        for number in site.passes
    ]
    text = " ".join(str(item) for item in raw) if isinstance(raw, list) else str(raw)
    parts = [part for part in re.split(r"[\s,;]+", text.strip()) if part]
    if not parts:
        raise FragmentError("Choose at least one layer and pass.")
    chosen: list[tuple[int, int]] = []
    for part in parts:
        if part.lower() == "all":
            chosen.extend(available)
            continue
        match = VISIT_PATTERN.fullmatch(part)
        if match is None:
            raise FragmentError(
                f"{part!r} is not a layer and pass. Write L3P2 for layer 3, pass 2, or all."
            )
        first, last, start, stop = (int(group) if group else None for group in match.groups())
        assert first is not None and start is not None
        layers = range(first, (first if last is None else last) + 1)
        passes = range(start, (start if stop is None else stop) + 1)
        if not layers or not passes or len(layers) > 10_000 or len(passes) > 10_000:
            raise FragmentError(f"{part!r} is not a usable range.")
        for layer in layers:
            site = support.get(layer)
            if site is None:
                raise FragmentError(
                    f"{descriptor.label} has no layer {layer}. Its layers are numbered "
                    f"0 to {descriptor.layers - 1}."
                )
            for number in passes:
                if number not in site.passes:
                    reason = (
                        "runs once, so only pass 1 exists"
                        if site.passes == [1]
                        else f"has passes {site.passes[0]} to {site.passes[-1]}"
                    )
                    raise FragmentError(f"Layer {layer} {reason}. Pass {number} is missing.")
                if point not in site.points:
                    raise FragmentError(f"Layer {layer} has no {point!r} activation.")
                chosen.append((layer, number))
    return sorted(set(chosen), key=lambda visit: (visit[1], visit[0]))


def resolve_rule(rule: AnchorRule, pieces: list[TokenPiece], text: str) -> int:
    """Find the token an anchor rule picks in one input."""

    if rule.kind == "last_token":
        return len(pieces) - 1
    if rule.kind == "index":
        assert rule.index is not None
        index = rule.index + len(pieces) if rule.index < 0 else rule.index
        if not 0 <= index < len(pieces):
            raise FragmentError(
                f"“{text}” has {len(pieces)} tokens, so there is no token {rule.index}."
            )
        return index
    assert rule.text is not None and rule.occurrence is not None
    starts = [match.start() for match in re.finditer(re.escape(rule.text), text)]
    if not starts:
        raise FragmentError(f"“{text}” does not contain “{rule.text}”.")
    position = rule.occurrence if rule.occurrence < 0 else rule.occurrence - 1
    try:
        start = starts[position]
    except IndexError as exc:
        raise FragmentError(
            f"“{rule.text}” appears only {len(starts)} time{'s' if len(starts) != 1 else ''} "
            f"in “{text}”."
        ) from exc
    end = start + len(rule.text)
    # A word split into pieces is represented by its last piece, which has read the whole word.
    return max(index for index, piece in enumerate(pieces) if piece.start < end)


def _fragment(value: Any, kind: str, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("kind") != kind:
        raise FragmentError(f"{label} needs a value from a matching experiment node.")
    return value


def _same_model(fragments: Iterable[dict[str, Any]]) -> str:
    models = {fragment["model"] for fragment in fragments if "model" in fragment}
    if len(models) > 1:
        raise FragmentError(
            f"These nodes use different checkpoints ({', '.join(sorted(models))}). "
            "One experiment uses one checkpoint."
        )
    return next(iter(models))


# --- nodes -----------------------------------------------------------------------------


def _checkpoint(config: dict[str, Any], _inputs: dict[str, Any], context: NodeContext):
    descriptor = context.inventory.model(str(config.get("model", "")).strip())
    return {
        "checkpoint": {
            "kind": "checkpoint",
            "model": descriptor.ref,
            "label": descriptor.label,
            "simulated": descriptor.simulated,
            "checkpoint_digest": descriptor.checkpoint_digest,
            "layers": descriptor.layers,
            "passes": descriptor.passes,
            "origin": context.origin(),
        }
    }


def _texts(value: Any, label: str) -> list[dict[str, Any]]:
    """Accept text, a collection of text, or records with target/source/metadata fields."""

    items = value if isinstance(value, list) else [value]
    rows = []
    for item in items:
        if isinstance(item, str):
            rows.append({"text": item})
        elif isinstance(item, dict):
            content = next(
                (
                    item[name]
                    for name in ("text", "output", "target")
                    if isinstance(item.get(name), str)
                ),
                None,
            )
            if content is None:
                raise FragmentError(f"{label} has a record without a text field.")
            row = {"text": content}
            if isinstance(item.get("source"), str):
                row["source"] = item["source"]
            if item.get("kind") is None:
                row["metadata"] = {
                    str(key): entry
                    for key, entry in item.items()
                    if key not in {"text", "target", "source"}
                    and isinstance(entry, str | int | float | bool)
                }
            rows.append(row)
        else:
            raise FragmentError(f"{label} needs text or a collection of text.")
    return rows


def _freeze_cases(config: dict[str, Any], inputs: dict[str, Any], context: NodeContext):
    checkpoint = _fragment(inputs["checkpoint"], "checkpoint", "Checkpoint")
    descriptor = context.inventory.model(checkpoint["model"])
    targets = _texts(inputs["target"], "Target")
    sources = _texts(inputs["source"], "Source") if inputs.get("source") is not None else None
    if not targets:
        raise FragmentError("The target collection is empty.")
    if len(targets) > MAX_CASES:
        raise FragmentError(f"One node can freeze at most {MAX_CASES:,} cases.")
    if sources is not None:
        if len(sources) == 1:
            sources = sources * len(targets)
        elif len(targets) == 1:
            targets = targets * len(sources)
        if len(sources) != len(targets):
            raise FragmentError(
                f"{len(targets)} targets cannot pair with {len(sources)} sources. Use equal "
                "counts, or one source for every target."
            )
    pairs = []
    for index, target in enumerate(targets):
        source = sources[index]["text"] if sources is not None else target.get("source")
        pairs.append((target["text"], source, target.get("metadata", {})))
    texts = [text for target, source, _ in pairs for text in (target, source) if text is not None]
    if any(not text for text in texts):
        raise FragmentError("A case has empty text. Every input needs at least one token.")
    tokens = dict(zip(texts, context.inventory.tokenize(descriptor, texts), strict=True))
    longest = max(len(pieces) for pieces in tokens.values())
    if longest > descriptor.max_tokens:
        raise FragmentError(
            f"An input has {longest:,} tokens; {descriptor.label} accepts "
            f"{descriptor.max_tokens:,}."
        )

    def frozen(text: str | None) -> dict[str, Any] | None:
        if text is None:
            return None
        return {"text": text, "tokens": [piece.model_dump() for piece in tokens[text]]}

    return {
        "cases": {
            "kind": "case_set",
            "model": descriptor.ref,
            "split": _choice(config.get("split", "search"), ("search", "held_out"), "Split"),
            "family": str(config.get("family", "")).strip(),
            "cases": [
                {"target": frozen(target), "source": frozen(source), "metadata": metadata}
                for target, source, metadata in pairs
            ],
            "origin": context.origin(),
        }
    }


def _pieces(frozen: dict[str, Any]) -> list[TokenPiece]:
    return [TokenPiece.model_validate(piece) for piece in frozen["tokens"]]


def locate(rule: AnchorRule, frozen: dict[str, Any] | None) -> dict[str, Any] | None:
    """Resolve a rule in one frozen input."""

    if frozen is None:
        return None
    pieces = _pieces(frozen)
    index = resolve_rule(rule, pieces, frozen["text"])
    return {"index": index, "token_id": pieces[index].id, "text": pieces[index].text}


def _rule(config: dict[str, Any]) -> AnchorRule:
    mode = _choice(config.get("token", "match"), ("match", "last", "index"), "Token")
    if mode == "last":
        return AnchorRule(kind="last_token")
    if mode == "index":
        return AnchorRule(
            kind="index",
            index=_whole(config.get("index", 0), "Token number", minimum=-10_000_000),
        )
    text = str(config.get("match", ""))
    if not text:
        raise FragmentError("Type a word to find, or click a token.")
    occurrence = _choice(config.get("occurrence", "last"), OCCURRENCES, "Occurrence")
    return AnchorRule(kind="text_match", text=text, occurrence=OCCURRENCES[occurrence])


def _activation_site(config: dict[str, Any], inputs: dict[str, Any], context: NodeContext):
    cases = _fragment(inputs["cases"], "case_set", "Cases")
    descriptor = context.inventory.model(cases["model"])
    point = _choice(
        config.get("point", ""), [point.id for point in descriptor.points], "Point in the layer"
    )
    visits = parse_visits(config.get("visits", ""), descriptor, point)
    rule = _rule(config)
    resolved = []
    for case in cases["cases"]:
        target = locate(rule, case["target"])
        try:
            source = locate(rule, case["source"])
        except FragmentError:
            # Only some edits read the source, so the compiler decides whether this matters.
            source = None
        resolved.append({"target": target, "source": source})
    return {
        "site": {
            "kind": "site_set",
            "model": descriptor.ref,
            "rule": rule.model_dump(exclude_none=True),
            "visits": [list(visit) for visit in visits],
            "point": point,
            "resolved": resolved,
            "origin": context.origin(),
        }
    }


def _edit_activation(config: dict[str, Any], inputs: dict[str, Any], context: NodeContext):
    site = _fragment(inputs["site"], "site_set", "Site")
    operation = _choice(
        config.get("operation", "interpolate"),
        ("interpolate", "add_direction", "attenuate"),
        "Edit",
    )
    direction = inputs.get("direction")
    source_site = inputs.get("source_site")
    if operation == "add_direction":
        if direction is None:
            raise FragmentError("Adding a direction needs one wired into the Direction port.")
        direction = _fragment(direction, "direction", "Direction")
    elif direction is not None:
        raise FragmentError("A direction is only used when the edit is set to add one.")
    if source_site is not None:
        if operation != "interpolate":
            raise FragmentError("A source site is only used when moving toward the source.")
        source_site = _fragment(source_site, "site_set", "Source site")
        if len(source_site["visits"]) != 1:
            raise FragmentError("The source site must be a single layer and pass.")
    _same_model(part for part in (site, direction, source_site) if part is not None)
    minimum = _number(config.get("minimum", 0), "Lowest allowed")
    maximum = _number(config.get("maximum", 1), "Highest allowed")
    if minimum > maximum:
        raise FragmentError("The lowest allowed strength is above the highest.")
    values = parse_values(config.get("values", "0, 0.5, 1"))
    outside = [value for value in values if not minimum <= value <= maximum]
    if outside:
        raise FragmentError(
            f"Strength {outside[0]:g} is outside the allowed range of {minimum:g} to {maximum:g}."
        )
    return {
        "edit": {
            "kind": "edit",
            "model": site["model"],
            "operation": operation,
            "site": site,
            "source_site": source_site,
            "direction": direction,
            "site_mode": _choice(
                config.get("site_mode", "each"), ("each", "together"), "Several sites"
            ),
            "minimum": minimum,
            "maximum": maximum,
            "values": values,
            "origin": context.origin(),
        }
    }


def _contrast_direction(config: dict[str, Any], inputs: dict[str, Any], context: NodeContext):
    cases = _fragment(inputs["examples"], "case_set", "Examples")
    site = _fragment(inputs["site"], "site_set", "Site")
    _same_model((cases, site))
    rule = AnchorRule.model_validate(site["rule"])
    for case in cases["cases"]:
        if case["source"] is None:
            raise FragmentError(
                "Every example needs a source and a target. The direction points from "
                "target to source."
            )
        locate(rule, case["target"])
        locate(rule, case["source"])
    measure_at = _choice(config.get("measure_at", "edit"), ("edit", "wired"), "Measured at")
    if measure_at == "wired" and len(site["visits"]) != 1:
        raise FragmentError("Measuring at the wired site needs a single layer and pass there.")
    return {
        "direction": {
            "kind": "direction",
            "form": "contrast",
            "model": cases["model"],
            "cases": cases["cases"],
            "site": site,
            "measure_at": measure_at,
            "normalize": _choice(config.get("normalize", "none"), ("none", "unit"), "Length"),
            "origin": context.origin(),
        }
    }


def _direction_vector(config: dict[str, Any], inputs: dict[str, Any], context: NodeContext):
    checkpoint = _fragment(inputs["checkpoint"], "checkpoint", "Checkpoint")
    descriptor = context.inventory.model(checkpoint["model"])
    raw = config.get("vector", "")
    if isinstance(raw, str):
        text = raw.strip()
        try:
            raw = json.loads(text) if text.startswith("[") else re.split(r"[\s,]+", text)
        except ValueError as exc:
            raise FragmentError("The vector must be a JSON array or numbers in order.") from exc
    if not isinstance(raw, list):
        raise FragmentError("The vector must be a list of numbers.")
    values = [_number(value, "The vector") for value in raw]
    if len(values) != descriptor.width:
        raise FragmentError(
            f"{descriptor.label} activations have {descriptor.width:,} numbers; this vector "
            f"has {len(values):,}."
        )
    if not any(values):
        raise FragmentError("A vector of zeros has no direction.")
    return {
        "direction": {
            "kind": "direction",
            "form": "vector",
            "model": descriptor.ref,
            "values": values,
            "normalize": _choice(config.get("normalize", "none"), ("none", "unit"), "Length"),
            "origin": context.origin(),
        }
    }


def _outcome_group(config: dict[str, Any], inputs: dict[str, Any], context: NodeContext):
    checkpoint = _fragment(inputs["checkpoint"], "checkpoint", "Checkpoint")
    descriptor = context.inventory.model(checkpoint["model"])
    raw = config.get("words", "")
    lines = [str(item) for item in raw] if isinstance(raw, list) else str(raw).splitlines()
    words = list(dict.fromkeys(line for line in lines if line.strip()))
    if not words:
        raise FragmentError("Add at least one word, one per line.")
    if config.get("leading_space", True):
        words = [word if word[:1].isspace() else f" {word}" for word in words]
    pieces = context.inventory.tokenize(descriptor, words)
    origin = context.origin()
    if not context.named:
        # Two cards both called “Word group” are impossible to tell apart in a result.
        shown = [word.strip() for word in words[:2]]
        origin["title"] = ", ".join(shown) + (" …" if len(words) > 2 else "")
    return {
        "outcome": {
            "kind": "outcome",
            "model": descriptor.ref,
            "members": [
                {"text": word, "tokens": [piece.model_dump() for piece in found]}
                for word, found in zip(words, pieces, strict=True)
            ],
            "origin": origin,
        }
    }


def _observe_activation(_config: dict[str, Any], inputs: dict[str, Any], context: NodeContext):
    site = _fragment(inputs["site"], "site_set", "Site")
    direction = inputs.get("direction")
    if direction is not None:
        direction = _fragment(direction, "direction", "Direction")
        _same_model((site, direction))
    return {
        "measurement": {
            "kind": "observation",
            "model": site["model"],
            "site": site,
            "direction": direction,
            "origin": context.origin(),
        }
    }


def _compare_outcomes(config: dict[str, Any], inputs: dict[str, Any], context: NodeContext):
    a = _fragment(inputs["a"], "outcome", "A")
    b = _fragment(inputs["b"], "outcome", "B")
    _same_model((a, b))
    goal = _choice(
        config.get("goal", "match_source"), ("match_source", "reach", "shift", "hold"), "Goal"
    )
    weight = _number(config.get("weight", 1), "Importance")
    if weight < 0:
        raise FragmentError("Importance cannot be negative. Swap A and B to reverse a goal.")
    return {
        "criterion": {
            "kind": "criterion",
            "form": "comparison",
            "model": a["model"],
            "a": a,
            "b": b,
            "goal": goal,
            "amount": (
                _number(config.get("amount", 0), "Amount") if goal in {"reach", "shift"} else 0.0
            ),
            "weight": weight,
            "origin": context.origin(),
        }
    }


QUANTITIES = ("edit_cost", "edit_norm", "total_drift", "unrelated_drift", "outside_probability")


def _penalty(config: dict[str, Any], _inputs: dict[str, Any], context: NodeContext):
    weight = _number(config.get("weight", 0.1), "Price")
    if weight < 0:
        raise FragmentError("A negative price would reward the side effect.")
    return {
        "criterion": {
            "kind": "criterion",
            "form": "penalty",
            "quantity": _choice(
                config.get("quantity", "unrelated_drift"), QUANTITIES, "Side effect"
            ),
            "weight": weight,
            "origin": context.origin(),
        }
    }


def _constraint(config: dict[str, Any], _inputs: dict[str, Any], context: NodeContext):
    return {
        "constraint": {
            "kind": "constraint",
            "quantity": _choice(config.get("quantity", "edit_norm"), QUANTITIES, "Limit on"),
            "maximum": _number(config.get("maximum", 1), "Maximum"),
            "origin": context.origin(),
        }
    }


def _objective(config: dict[str, Any], inputs: dict[str, Any], context: NodeContext):
    weight = _number(config.get("weight", 1), "Importance")
    if weight < 0:
        raise FragmentError("Importance cannot be negative.")
    relations, penalties, distances = [], [], []
    for value in inputs.get("criteria", []):
        criterion = _fragment(value, "criterion", "Criteria")
        (relations if criterion["form"] == "comparison" else penalties).append(criterion)
    if relations:
        distances.append({"weight": weight, "relations": relations, "origin": context.origin()})
    penalties = [{**item, "weight": item["weight"] * weight} for item in penalties]
    for value in inputs.get("parts", []):
        part = _fragment(value, "objective", "Parts")
        distances.extend({**item, "weight": item["weight"] * weight} for item in part["distances"])
        penalties.extend({**item, "weight": item["weight"] * weight} for item in part["penalties"])
    if not distances and not penalties:
        raise FragmentError("Wire in a comparison, a penalty or another objective.")
    return {
        "objective": {
            "kind": "objective",
            "distances": distances,
            "penalties": penalties,
            "origin": context.origin(),
        }
    }


BUILDERS: dict[str, Callable[[dict[str, Any], dict[str, Any], NodeContext], dict[str, Any]]] = {
    "checkpoint": _checkpoint,
    "freeze_cases": _freeze_cases,
    "activation_site": _activation_site,
    "edit_activation": _edit_activation,
    "contrast_direction": _contrast_direction,
    "direction_vector": _direction_vector,
    "outcome_group": _outcome_group,
    "observe_activation": _observe_activation,
    "compare_outcomes": _compare_outcomes,
    "penalty": _penalty,
    "constraint": _constraint,
    "objective": _objective,
}


def build_fragment(
    kind: str, config: dict[str, Any], inputs: dict[str, Any], context: NodeContext
) -> dict[str, Any]:
    """Execute one experiment node other than the final Experiment output."""

    return BUILDERS[kind](config, inputs, context)
