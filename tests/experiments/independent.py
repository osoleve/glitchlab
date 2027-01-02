"""A second reader and runner for experiment payloads, written from the documentation alone.

Nothing here comes from ``glitchlab``. The sources were ``docs/experiments/payload.md``,
``docs/experiments/toy-model.md`` and the constants in ``toy_model.json``. Plain lists and loops
are used throughout, so each step can be compared with the sentence that asks for it.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
import stat
import struct
import unicodedata
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

CONSTANTS = Path(__file__).parents[2] / "glitchlab" / "experiments" / "toy_model.json"
LARGEST_INTEGER = 2**53 - 1
UNPACKED_LIMIT = 64 * 1024 * 1024
JSON_FILES = ("manifest.json", "plan.json", "cases.jsonl", "trials.jsonl")

Vector = list[float]
Place = tuple[int, int, str, int]
"""Layer, pass, point and token position."""


class PayloadError(ValueError):
    """The payload breaks a documented rule."""


def require(condition: object, message: str) -> None:
    """Raise a payload error unless the condition holds."""

    if not condition:
        raise PayloadError(message)


def sha256(data: bytes) -> str:
    """Return a lowercase hexadecimal digest."""

    return hashlib.sha256(data).hexdigest()


# Canonical JSON


def number_text(value: int | float) -> str:
    """Write a number the way ECMAScript does."""

    if isinstance(value, int):
        require(abs(value) <= LARGEST_INTEGER, f"integer out of range: {value}")
        return str(value)
    require(math.isfinite(value), "NaN and infinity are not allowed")
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    _, digit_tuple, exponent = Decimal(repr(abs(value))).as_tuple()
    written = "".join(map(str, digit_tuple))
    digits = written.rstrip("0")
    point = len(written) + int(exponent)
    if len(digits) <= point <= 21:
        return sign + digits + "0" * (point - len(digits))
    if 0 < point <= 21:
        return sign + digits[:point] + "." + digits[point:]
    if -6 < point <= 0:
        return sign + "0." + "0" * -point + digits
    power = point - 1
    mantissa = digits[0] + ("." + digits[1:] if len(digits) > 1 else "")
    return f"{sign}{mantissa}e{'+' if power > 0 else '-'}{abs(power)}"


def string_text(value: str) -> str:
    """Quote a string, escaping only what RFC 8785 says to escape."""

    short = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t"}
    short |= {"\n": "\\n", "\f": "\\f", "\r": "\\r"}
    parts = []
    for character in value:
        code = ord(character)
        require(not 0xD800 <= code <= 0xDFFF, "lone surrogate in a string")
        if character in short:
            parts.append(short[character])
        elif code < 0x20:
            parts.append(f"\\u{code:04x}")
        else:
            parts.append(character)
    return '"' + "".join(parts) + '"'


def json_text(value: Any) -> str:
    """Write one value in RFC 8785 form, refusing null as the payload format does."""

    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return string_text(value)
    if isinstance(value, int | float):
        return number_text(value)
    if isinstance(value, list):
        return "[" + ",".join(json_text(item) for item in value) + "]"
    if isinstance(value, dict):
        names = sorted(value, key=lambda name: name.encode("utf-16-be", "surrogatepass"))
        return "{" + ",".join(f"{string_text(n)}:{json_text(value[n])}" for n in names) + "}"
    raise PayloadError(f"not allowed in a payload: {value!r}")


def json_digest(value: Any) -> str:
    """Hash a value's canonical JSON."""

    return sha256(json_text(value).encode())


def parse_canonical(data: bytes) -> Any:
    """Parse JSON and refuse it unless the bytes are already canonical."""

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        found = dict(pairs)
        require(len(found) == len(pairs), "repeated key")
        return found

    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PayloadError(f"not JSON: {error}") from error
    require(json_text(value).encode() == data, "JSON is not in canonical form")
    return value


def parse_lines(data: bytes) -> list[Any]:
    """Parse a file with one canonical value per line."""

    if not data:
        return []
    require(data.endswith(b"\n"), "the last line has no newline")
    return [parse_canonical(line) for line in data[:-1].split(b"\n")]


# Fields: those always written, then those that may be left out.

FIELDS: dict[str, tuple[str, str]] = {
    "manifest": (
        "annotations assets experiment_digest files format format_version question_digest "
        "required_operations",
        "",
    ),
    "file": ("bytes path sha256", ""),
    "asset": ("byte_order bytes dtype path sha256 shape", ""),
    "plan": (
        "anchors budget constraints controls directions episode model numerics observations "
        "parameters readout retention sites strategy",
        "objective",
    ),
    "anchor": ("id rule", ""),
    "rule": ("kind", "index occurrence text"),
    "budget": ("max_evidence_bytes max_trials", ""),
    "constraint": ("id maximum quantity", ""),
    "controls": ("random_direction_draws self_patch untouched", ""),
    "contrast": ("anchor case_ids id kind normalize", "site"),
    "vector": ("asset id kind normalize", ""),
    "model": (
        "checkpoint_digest prompt_template ref tokenizer_digest vocabulary vocabulary_size width",
        "",
    ),
    "numerics": ("control_tolerance", ""),
    "objective": ("distances penalties", ""),
    "distance": ("id relations weight", ""),
    "relation": ("a amount b goal weight", ""),
    "penalty": ("id quantity weight", ""),
    "observation": ("anchor id site", "direction"),
    "parameter": (
        "anchor id maximum minimum operation site_mode sites",
        "direction source_anchor source_site",
    ),
    "readout": ("anchor outcomes score_space top_tokens", ""),
    "outcome": ("id members", ""),
    "site": ("id layer_index pass_number point", ""),
    "strategy": ("kind samples seed values", ""),
    "case": ("anchors family id metadata split target", "source"),
    "input": ("text token_ids token_sha256", ""),
    "resolution": ("target", "source"),
    "position": ("index token_id", ""),
    "trial": ("case condition draw index pair seed settings", ""),
    "setting": ("sites value", ""),
}


def check_fields(kind: str, *records: dict[str, Any]) -> None:
    """Refuse a record with an unknown field or without one that is always written."""

    always, sometimes = (set(names.split()) for names in FIELDS[kind])
    for record in records:
        require(not set(record) - always - sometimes, f"unknown field in {kind}")
        require(not always - set(record), f"missing field in {kind}")


def check_plan_fields(plan: dict[str, Any]) -> None:
    """Check every record in the plan."""

    check_fields("plan", plan)
    for kind in ("budget", "controls", "model", "numerics", "readout", "strategy"):
        check_fields(kind, plan[kind])
    for kind in ("anchor", "constraint", "observation", "parameter", "site"):
        check_fields(kind, *plan[kind + "s"])
    check_fields("rule", *(anchor["rule"] for anchor in plan["anchors"]))
    for direction in plan["directions"]:
        require(direction["kind"] in ("contrast", "vector"), "unknown kind of direction")
        check_fields(direction["kind"], direction)
    check_fields("outcome", *plan["readout"]["outcomes"])
    if "objective" in plan:
        check_fields("objective", plan["objective"])
        check_fields("distance", *plan["objective"]["distances"])
        check_fields("penalty", *plan["objective"]["penalties"])
        for term in plan["objective"]["distances"]:
            check_fields("relation", *term["relations"])


# Tokens


def load_constants() -> dict[str, Any]:
    """Read the toy network's constants."""

    return json.loads(CONSTANTS.read_text("utf-8"))


TOY = load_constants()
WIDTH = len(TOY["axes"])
CONCEPTS = TOY["concept_axes"]
WORDS = {word["text"]: 256 + place for place, word in enumerate(TOY["words"])}


def is_letter_or_number(character: str) -> bool:
    """Say whether a character continues a word, in any script."""

    return unicodedata.category(character) in {"Lu", "Ll", "Lt", "Lm", "Lo", "Nd", "Nl", "No"}


def tokenize(text: str) -> list[int]:
    """Turn text into token IDs, longest known word first."""

    tokens: list[int] = []
    start = 0
    while start < len(text):
        fits = []
        for word in WORDS:
            end = start + len(word)
            if text.startswith(word, start) and not (
                end < len(text) and is_letter_or_number(text[end])
            ):
                fits.append(word)
        if fits:
            word = max(fits, key=len)
            tokens.append(WORDS[word])
            start += len(word)
        else:
            tokens.extend(text[start].encode("utf-8"))
            start += 1
    return tokens


def token_digest(tokens: list[int]) -> str:
    """Hash token IDs as little-endian uint32."""

    return sha256(b"".join(struct.pack("<I", token) for token in tokens))


# The payload


@dataclass
class Payload:
    """Everything in a payload that has passed its checks."""

    manifest: dict[str, Any]
    plan: dict[str, Any]
    cases: dict[str, dict[str, Any]]
    trials: list[dict[str, Any]]
    arrays: dict[str, Vector]

    @property
    def digest(self) -> str:
        """Return the verified experiment digest."""

        return self.manifest["experiment_digest"]

    def trial_key(self, trial: dict[str, Any]) -> str:
        """Identify one trial of this experiment."""

        return json_digest({"experiment": self.digest, "trial": trial})


def unzip(data: bytes) -> dict[str, bytes]:
    """Unpack a payload, refusing unsafe or unexpected entries first."""

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        require(len(set(names)) == len(names), "repeated file name")
        for entry in entries:
            known = entry.filename in JSON_FILES
            known = known or re.fullmatch(r"assets/[0-9a-f]{64}", entry.filename)
            require(known, f"unexpected file: {entry.filename}")
            require(not stat.S_ISLNK(entry.external_attr >> 16), "symlink in payload")
        require(sum(entry.file_size for entry in entries) <= UNPACKED_LIMIT, "payload too large")
        require(set(JSON_FILES) <= set(names), "a required file is missing")
        return {name: archive.read(name) for name in names}


def read_array(entry: dict[str, Any], data: bytes) -> Vector:
    """Decode a little-endian floating point asset."""

    code, size = {"float32": ("f", 4), "float64": ("d", 8)}[entry["dtype"]]
    count = math.prod(entry["shape"])
    require(entry["byte_order"] == "little", "unknown byte order")
    require(len(data) == count * size, "an asset's shape and size disagree")
    return list(struct.unpack(f"<{count}{code}", data))


def read_payload(data: bytes) -> Payload:
    """Read a zipped payload and check every digest and cross-reference in it."""

    files = unzip(data)
    manifest = parse_canonical(files["manifest.json"])
    check_fields("manifest", manifest)
    require(manifest["format"] == "activation-experiment", "not an activation experiment")
    require(manifest["format_version"] == 1, "unknown format version")
    check_fields("file", *manifest["files"])
    check_fields("asset", *manifest["assets"])

    listed = manifest["files"] + manifest["assets"]
    paths = [entry["path"] for entry in listed]
    require(len(set(paths)) == len(paths), "a file is listed twice")
    require(set(paths) | {"manifest.json"} == set(files), "the file list does not match")
    for entry in listed:
        content = files[entry["path"]]
        require(len(content) == entry["bytes"], f"wrong size: {entry['path']}")
        require(sha256(content) == entry["sha256"], f"wrong digest: {entry['path']}")
    for entry in manifest["assets"]:
        require(entry["path"] == "assets/" + entry["sha256"], "an asset is misnamed")

    covered = ("format", "format_version", "required_operations", "files", "assets")
    experiment = json_digest({name: manifest[name] for name in covered})
    require(experiment == manifest["experiment_digest"], "wrong experiment digest")

    plan = parse_canonical(files["plan.json"])
    cases = parse_lines(files["cases.jsonl"])
    trials = parse_lines(files["trials.jsonl"])
    unasked = ("strategy", "controls", "budget", "retention")
    question = {name: value for name, value in plan.items() if name not in unasked}
    require(
        json_digest({"cases": cases, "plan": question}) == manifest["question_digest"],
        "wrong question digest",
    )

    arrays = {
        entry["sha256"]: read_array(entry, files[entry["path"]]) for entry in manifest["assets"]
    }
    payload = Payload(manifest, plan, {case["id"]: case for case in cases}, trials, arrays)
    require(len(payload.cases) == len(cases), "repeated case")
    check_plan(payload)
    for case in cases:
        check_case(case)
    for trial in trials:
        check_trial(payload, trial)
    return payload


def check_plan(payload: Payload) -> None:
    """Check that the plan suits the toy network and contradicts nothing."""

    plan = payload.plan
    check_plan_fields(plan)
    require(plan["model"]["width"] == WIDTH, "wrong width")
    require(plan["model"]["vocabulary_size"] == 256 + len(WORDS), "wrong vocabulary size")
    require(len(payload.trials) <= plan["budget"]["max_trials"], "too many trials")

    members = [tuple(m) for outcome in plan["readout"]["outcomes"] for m in outcome["members"]]
    for place, first in enumerate(members):
        require(first, "empty continuation")
        for other, second in enumerate(members):
            require(place == other or second[: len(first)] != first, "overlapping outcomes")
    if plan["readout"]["score_space"] == "logit":
        require(all(len(member) == 1 for member in members), "logits need single tokens")
    for direction in plan["directions"]:
        if direction["kind"] == "vector":
            require(len(payload.arrays[direction["asset"]]) == WIDTH, "wrong direction length")
        else:
            splits = {payload.cases[name]["split"] for name in direction["case_ids"]}
            require(splits == {"reference"}, "contrast cases must be reference cases")


def check_case(case: dict[str, Any]) -> None:
    """Check a case's tokens and where its anchors land."""

    check_fields("case", case)
    sides = [side for side in ("target", "source") if side in case]
    for side in sides:
        check_fields("input", case[side])
        tokens = case[side]["token_ids"]
        require(token_digest(tokens) == case[side]["token_sha256"], "wrong token digest")
        require(tokenize(case[side]["text"]) == tokens, "the text and its tokens disagree")
        require(len(tokens) <= TOY["max_tokens"], "input too long")
    for resolution in case["anchors"].values():
        check_fields("resolution", resolution)
        for side, position in resolution.items():
            check_fields("position", position)
            tokens = case[side]["token_ids"]
            require(position["index"] < len(tokens), "anchor outside the input")
            require(tokens[position["index"]] == position["token_id"], "unexpected anchor token")


def check_trial(payload: Payload, trial: dict[str, Any]) -> None:
    """Check a trial's case, limits and sites."""

    check_fields("trial", trial)
    conditions = ("untouched", "self_patch", "edit", "random_direction")
    require(trial["condition"] in conditions, "unknown condition")
    require(payload.cases[trial["case"]]["split"] == "search", "trials use search cases only")
    if trial["condition"] == "untouched":
        require(not trial["settings"], "an untouched trial has settings")
        return
    controls = {parameter["id"]: parameter for parameter in payload.plan["parameters"]}
    require(set(trial["settings"]) == set(controls), "settings must cover every control")
    for name, setting in trial["settings"].items():
        check_fields("setting", setting)
        control = controls[name]
        require(control["minimum"] <= setting["value"] <= control["maximum"], "out of bounds")
        if control["site_mode"] == "each":
            require(len(setting["sites"]) == 1, "exactly one site at a time")
            require(setting["sites"][0] in control["sites"], "unknown site")
        else:
            require(sorted(setting["sites"]) == sorted(control["sites"]), "all sites together")


# The toy network


def words_to_vectors(name: str) -> list[Vector]:
    """Expand the file's named axes into one row per token."""

    rows = []
    for byte in range(256):
        row = [0.0] * WIDTH
        carry = byte % 4 if name == "embed" else byte // 4 % 4
        row[CONCEPTS + carry] = TOY["byte_load"]
        rows.append(row)
    for word in TOY["words"]:
        rows.append([float(word[name].get(axis, 0)) for axis in TOY["axes"]])
    return rows


EMBED = words_to_vectors("embed")
UNEMBED = words_to_vectors("unembed")
BIAS = [TOY["byte_bias"]] * 256 + [float(word["bias"]) for word in TOY["words"]]
CROSSTALK = [
    [((7 * i + 11 * j + 3) % 13 - 6) / TOY["crosstalk_divisor"] for j in range(WIDTH)]
    for i in range(WIDTH)
]


def visits() -> list[tuple[int, int]]:
    """List each layer and pass in the order they run."""

    block = TOY["repeated_layers"]
    order = [(layer, 1) for layer in range(block[0])]
    order += [(layer, number) for number in range(1, TOY["repeats"] + 1) for layer in block]
    return order + [(layer, 1) for layer in range(block[-1] + 1, len(TOY["layers"]))]


def dot(left: Vector, right: Vector) -> float:
    """Multiply two vectors and sum."""

    return sum(a * b for a, b in zip(left, right, strict=True))


def length(vector: Vector) -> float:
    """Return the Euclidean length."""

    return math.sqrt(dot(vector, vector))


def minus(left: Vector, right: Vector) -> Vector:
    """Subtract the second vector from the first."""

    return [a - b for a, b in zip(left, right, strict=True)]


def mixture(states: list[Vector], position: int, decay: float) -> Vector:
    """Average the states up to a position, with nearer ones counting more."""

    weights = [1 / (1 + decay * (position - q)) for q in range(position + 1)]
    return [
        sum(weight * states[q][axis] for q, weight in enumerate(weights)) / sum(weights)
        for axis in range(WIDTH)
    ]


def updated(state: Vector, mixed: Vector, layer: dict[str, float]) -> Vector:
    """Move one state according to what it read."""

    agreement = [state[i] * mixed[i] for i in range(CONCEPTS)]
    result = []
    for i in range(WIDTH):
        push = layer["copy"] * mixed[i] + dot(CROSSTALK[i], mixed)
        if i < CONCEPTS:
            others = sum(agreement[j] for j in range(CONCEPTS) if j != i)
            push += layer["gain"] * (agreement[i] - TOY["competition"] * state[i] * others)
        result.append(state[i] + layer["step"] * push / (1 + abs(push)))
    return result


@dataclass
class Move:
    """A change to one state: add vectors, and optionally replace the state outright."""

    donors: list[tuple[str, float, Vector]] = field(default_factory=list)

    def apply(self, arriving: Vector) -> Vector:
        """Work every change out from the arriving state and add them up."""

        active = [donor for donor in self.donors if donor[1] != 0]
        if len(active) == 1 and active[0][0] == "interpolate" and active[0][1] == 1:
            return list(active[0][2])
        result = list(arriving)
        for operation, strength, vector in active:
            for i in range(len(arriving)):
                if operation == "interpolate":
                    result[i] += strength * (vector[i] - arriving[i])
                elif operation == "add_direction":
                    result[i] += strength * vector[i]
                elif operation == "attenuate":
                    result[i] -= strength * arriving[i]
                else:
                    raise PayloadError(f"unknown edit: {operation}")
        return result


Moves = dict[Place, Move]


@dataclass
class Pass:
    """One forward computation: every state, every edit's effect, and the final states."""

    states: dict[Place, Vector] = field(default_factory=dict)
    arrived: dict[Place, Vector] = field(default_factory=dict)
    final: list[Vector] = field(default_factory=list)

    def scores(self, position: int) -> Vector:
        """Score every token as the one after a position."""

        state = self.final[position]
        size = math.sqrt(dot(state, state) / WIDTH + TOY["norm_epsilon"])
        return [
            TOY["score_scale"] * dot(row, state) / size + bias
            for row, bias in zip(UNEMBED, BIAS, strict=True)
        ]


def forward(tokens: list[int], moves: Moves) -> Pass:
    """Run the network, making each move when its place is reached."""

    record = Pass()

    def visit(place: Place, state: Vector) -> Vector:
        if place in moves:
            record.arrived[place] = state
            state = moves[place].apply(state)
        record.states[place] = state
        return state

    states = [list(EMBED[token]) for token in tokens]
    for number, repeat in visits():
        layer = TOY["layers"][number]
        following = []
        for position, state in enumerate(states):
            mixed = mixture(states, position, layer["decay"])
            mixed = visit((number, repeat, "mix_output", position), mixed)
            after = updated(state, mixed, layer)
            following.append(visit((number, repeat, "residual_after_layer", position), after))
        states = following
    record.final = states
    return record


# Probabilities


def log_sum_exp(values: list[float]) -> float:
    """Add numbers given as logarithms."""

    top = max(values)
    return top + math.log(math.fsum(math.exp(value - top) for value in values))


def log_softmax(scores: Vector) -> Vector:
    """Turn scores into log probabilities."""

    total = log_sum_exp(scores)
    return [score - total for score in scores]


def divergence(before: Vector, after: Vector, kept: list[int]) -> float:
    """Return KL(before ‖ after) in nats over some tokens, renormalized."""

    first = log_softmax([before[token] for token in kept])
    second = log_softmax([after[token] for token in kept])
    return math.fsum(math.exp(p) * (p - q) for p, q in zip(first, second, strict=True))


# Trials


@dataclass
class Reading:
    """Scores at the readout position of one input."""

    scores: Vector
    outcomes: dict[str, float]
    probabilities: dict[str, float]
    outside: float


@dataclass
class Movement:
    """How one watched place moved."""

    norm_before: float
    norm_after: float
    displacement: float
    projection_before: float | None
    projection_after: float | None


@dataclass
class Result:
    """Every number a trial produces."""

    before: Reading
    after: Reading
    source: Reading | None
    quantities: dict[str, float]
    observations: dict[str, Movement]
    displacements: dict[Place, float]
    components: dict[str, dict[str, Any]]
    constraints: dict[str, bool]
    reward: float | None

    @property
    def admissible(self) -> bool:
        """Say whether every limit was kept."""

        return all(self.constraints.values())


class Laboratory:
    """Runs the trials of one payload."""

    def __init__(self, payload: Payload) -> None:
        self.payload = payload
        self.plan = payload.plan
        self.sites = {site["id"]: site for site in self.plan["sites"]}
        self.directions = {item["id"]: item for item in self.plan["directions"]}
        self.quiet: dict[tuple[int, ...], Pass] = {}

    def untouched(self, tokens: list[int]) -> Pass:
        """Run an input with no edit, once."""

        key = tuple(tokens)
        if key not in self.quiet:
            self.quiet[key] = forward(tokens, {})
        return self.quiet[key]

    def place(self, case: dict[str, Any], side: str, site: str, anchor: str) -> Place:
        """Locate a site and anchor in one side of a case."""

        spot = self.sites[site]
        position = case["anchors"][anchor][side]["index"]
        return spot["layer_index"], spot["pass_number"], spot["point"], position

    def untouched_state(self, case: dict[str, Any], side: str, site: str, anchor: str) -> Vector:
        """Return one state from an unedited run."""

        states = self.untouched(case[side]["token_ids"]).states
        return states[self.place(case, side, site, anchor)]

    def direction(self, name: str, edited_site: str) -> Vector:
        """Return a direction, measuring it at the edited site unless it names its own."""

        item = self.directions[name]
        if item["kind"] == "vector":
            vector = self.payload.arrays[item["asset"]]
        else:
            site = item.get("site", edited_site)
            cases = [self.payload.cases[case] for case in item["case_ids"]]
            total = [0.0] * WIDTH
            for case in cases:
                source = self.untouched_state(case, "source", site, item["anchor"])
                target = self.untouched_state(case, "target", site, item["anchor"])
                total = [t + s for t, s in zip(total, minus(source, target), strict=True)]
            vector = [value / len(cases) for value in total]
        if item["normalize"] == "unit":
            size = length(vector)
            require(size > 0, "a zero direction cannot be normalized")
            vector = [value / size for value in vector]
        return vector

    def moves(self, trial: dict[str, Any], case: dict[str, Any]) -> Moves:
        """Turn a trial's settings into changes at places in its target input."""

        found: Moves = {}
        for control in self.plan["parameters"]:
            setting = trial["settings"].get(control["id"])
            if setting is None:
                continue
            for site in setting["sites"]:
                place = self.place(case, "target", site, control["anchor"])
                if trial["condition"] == "self_patch":
                    own = self.untouched_state(case, "target", site, control["anchor"])
                    found[place] = Move([("interpolate", 1, own)])
                    continue
                if control["operation"] == "interpolate":
                    vector = self.untouched_state(
                        case,
                        "source",
                        control.get("source_site", site),
                        control.get("source_anchor", control["anchor"]),
                    )
                elif control["operation"] == "add_direction":
                    vector = self.direction(control["direction"], site)
                else:
                    vector = [0.0] * WIDTH
                found.setdefault(place, Move()).donors.append(
                    (control["operation"], setting["value"], vector)
                )
        if trial["condition"] == "random_direction":
            real = forward(case["target"]["token_ids"], found)
            return {
                place: Move([("add_direction", 1, self.random_vector(trial["seed"], place, norm))])
                for place, norm in displacements(real).items()
            }
        return found

    @staticmethod
    def random_vector(seed: int, place: Place, norm: float) -> Vector:
        """Draw a vector of a given length whose numbers differ only in sign."""

        label = "/".join(map(str, place))
        result = []
        for index in range(WIDTH):
            digest = hashlib.sha256(f"{seed}:{label}:{index}".encode()).digest()
            sign = 1 if int.from_bytes(digest[:8], "big") >= 2**63 else -1
            result.append(sign * norm / math.sqrt(WIDTH))
        return result

    def read(self, case: dict[str, Any], side: str, moves: Moves, run: Pass) -> Reading:
        """Score the outcomes after the readout position of one input."""

        readout = self.plan["readout"]
        position = case["anchors"][readout["anchor"]][side]["index"]
        prefix = case[side]["token_ids"][: position + 1]
        kept = {place: move for place, move in moves.items() if place[3] <= position}
        scores = run.scores(position)
        first = log_softmax(scores)
        outcomes, probabilities = {}, {}
        for outcome in readout["outcomes"]:
            logs = []
            for member in outcome["members"]:
                total = first[member[0]]
                if len(member) > 1:
                    tokens = prefix + member[:-1]
                    longer = forward(tokens, kept) if kept else self.untouched(tokens)
                    for step, token in enumerate(member[1:], start=1):
                        total += log_softmax(longer.scores(position + step))[token]
                logs.append(total)
            pooled = log_sum_exp(logs)
            probabilities[outcome["id"]] = math.exp(pooled)
            if readout["score_space"] == "logit":
                pooled = log_sum_exp([scores[member[0]] for member in outcome["members"]])
            outcomes[outcome["id"]] = pooled
        return Reading(scores, outcomes, probabilities, 1 - math.fsum(probabilities.values()))

    def quantities(self, before: Reading, after: Reading, run: Pass) -> dict[str, float]:
        """Measure the five side effects of an edit."""

        outcomes = self.plan["readout"]["outcomes"]
        starts = {member[0] for outcome in outcomes for member in outcome["members"]}
        everything = list(range(len(before.scores)))
        cost = math.fsum(size**2 for size in displacements(run).values())
        return {
            "edit_cost": cost,
            "edit_norm": math.sqrt(cost),
            "total_drift": divergence(before.scores, after.scores, everything),
            "unrelated_drift": divergence(
                before.scores, after.scores, [t for t in everything if t not in starts]
            ),
            "outside_probability": after.outside,
        }

    def watch(self, case: dict[str, Any], quiet: Pass, run: Pass) -> dict[str, Movement]:
        """Compare each observed place with its untouched state."""

        found = {}
        for item in self.plan["observations"]:
            place = self.place(case, "target", item["site"], item["anchor"])
            old, new = quiet.states[place], run.states[place]
            shadows: list[float | None] = [None, None]
            if "direction" in item:
                direction = self.direction(item["direction"], item["site"])
                shadows = [dot(state, direction) / length(direction) for state in (old, new)]
            moved = length(minus(new, old))
            found[item["id"]] = Movement(length(old), length(new), moved, *shadows)
        return found

    def components(
        self,
        before: Reading,
        after: Reading,
        source: Reading | None,
        quantities: dict[str, float],
    ) -> dict[str, dict[str, Any]]:
        """Score each term of the objective."""

        found = {}
        objective = self.plan["objective"]
        for term in objective["distances"]:
            gaps = []
            for relation in term["relations"]:
                old = before.outcomes[relation["a"]] - before.outcomes[relation["b"]]
                new = after.outcomes[relation["a"]] - after.outcomes[relation["b"]]
                if relation["goal"] == "match_source":
                    require(source is not None, "match_source needs a source")
                    goal = source.outcomes[relation["a"]] - source.outcomes[relation["b"]]
                else:
                    goal = {
                        "reach": relation["amount"],
                        "shift": old + relation["amount"],
                        "hold": old,
                    }[relation["goal"]]
                gaps.append((relation["weight"], old, new, goal))
            start = math.sqrt(math.fsum(w * (old - goal) ** 2 for w, old, _, goal in gaps))
            end = math.sqrt(math.fsum(w * (new - goal) ** 2 for w, _, new, goal in gaps))
            found[term["id"]] = {
                "value": start - end,
                "contribution": term["weight"] * (start - end),
                "before": start,
                "after": end,
                "gaps": [gap[1:] for gap in gaps],
            }
        for term in objective["penalties"]:
            value = quantities[term["quantity"]]
            found[term["id"]] = {"value": value, "contribution": -term["weight"] * value}
        return found

    def run(self, trial: dict[str, Any]) -> Result:
        """Run one trial from the untouched input and score it."""

        case = self.payload.cases[trial["case"]]
        tokens = case["target"]["token_ids"]
        moves = self.moves(trial, case)
        quiet = self.untouched(tokens)
        run = forward(tokens, moves)
        before = self.read(case, "target", {}, quiet)
        after = self.read(case, "target", moves, run)
        source = None
        if "source" in case:
            other = self.untouched(case["source"]["token_ids"])
            source = self.read(case, "source", {}, other)
        quantities = self.quantities(before, after, run)
        components = {}
        if "objective" in self.plan:
            components = self.components(before, after, source, quantities)
        return Result(
            before=before,
            after=after,
            source=source,
            quantities=quantities,
            observations=self.watch(case, quiet, run),
            displacements=displacements(run),
            components=components,
            constraints={
                limit["id"]: quantities[limit["quantity"]] <= limit["maximum"]
                for limit in self.plan["constraints"]
            },
            reward=(
                math.fsum(component["contribution"] for component in components.values())
                if "objective" in self.plan
                else None
            ),
        )


def displacements(run: Pass) -> dict[Place, float]:
    """Return how far each edited place moved from the state that arrived there."""

    return {
        place: length(minus(run.states[place], arrived)) for place, arrived in run.arrived.items()
    }
