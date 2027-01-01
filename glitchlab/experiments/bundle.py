"""Read, verify and write the portable experiment bundle.

Verification trusts nothing. A worker calls ``read_archive`` and ``verify_files`` before it
allocates memory, and gets either a fully checked bundle or every problem found.
"""

from __future__ import annotations

import io
import json
import math
import re
import struct
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from .canonical import canonical_bytes, digest_of, sha256_hex, token_digest
from .schema import (
    FORMAT_NAME,
    FORMAT_VERSION,
    AssetEntry,
    Case,
    ContrastDirection,
    ExperimentPlan,
    FileEntry,
    Manifest,
    ModelDescriptor,
    Trial,
    VectorDirection,
    plain,
)
from .scoring import overlapping_members

MAX_BUNDLE_BYTES = 256 * 1024 * 1024
MAX_FILES = 4096
MANIFEST_PATH = "manifest.json"
REQUIRED_FILES = ("plan.json", "cases.jsonl", "trials.jsonl")
ASSET_PATH = re.compile(r"^assets/[0-9a-f]{64}$")
DTYPE_BYTES = {"float32": 4, "float64": 8}


class BundleError(ValueError):
    """A bundle is damaged, unsafe or inconsistent."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
        super().__init__(f"{problems[0]}{more}")


def encode_array(values: list[float], dtype: str) -> bytes:
    """Pack numbers as little-endian floats."""

    return struct.pack(f"<{len(values)}{'f' if dtype == 'float32' else 'd'}", *values)


def decode_array(payload: bytes, dtype: str) -> list[float]:
    """Unpack little-endian floats."""

    size = DTYPE_BYTES[dtype]
    return list(
        struct.unpack(f"<{len(payload) // size}{'f' if dtype == 'float32' else 'd'}", payload)
    )


def question_digest(plan: ExperimentPlan, cases: list[Case]) -> str:
    """Identify what is being asked, apart from how settings get chosen.

    A sweep, a person and an optimizer working on the same question share this digest.
    """

    question = plain(plan)
    for field in ("strategy", "controls", "budget", "retention"):
        question.pop(field, None)
    return digest_of({"plan": question, "cases": [plain(case) for case in cases]})


def experiment_digest(
    required_operations: list[str], files: list[FileEntry], assets: list[AssetEntry]
) -> str:
    """Identify one exact experiment from its contents, ignoring names for people."""

    return digest_of(
        {
            "format": FORMAT_NAME,
            "format_version": FORMAT_VERSION,
            "required_operations": required_operations,
            "files": [plain(entry) for entry in files],
            "assets": [plain(entry) for entry in assets],
        }
    )


def trial_key(experiment: str, trial: Trial) -> str:
    """Derive a trial's stable key."""

    return digest_of({"experiment": experiment, "trial": plain(trial)})


def required_operations(plan: ExperimentPlan) -> list[str]:
    """List every versioned operation a worker must implement for this plan."""

    needed = {"episode.fixed_prefix/1", f"readout.{plan.readout.score_space}/1", "measure.drift/1"}
    needed.update(f"edit.{parameter.operation}/1" for parameter in plan.parameters)
    needed.update(f"direction.{direction.kind}/1" for direction in plan.directions)
    if any(len(member) > 1 for outcome in plan.readout.outcomes for member in outcome.members):
        needed.add("readout.continuation/1")
    if plan.observations:
        needed.add("observe.site/1")
    if plan.objective:
        needed.add("objective.graph_distance/1")
    if plan.controls.self_patch:
        needed.add("control.self_patch/1")
    if plan.controls.random_direction_draws:
        needed.add("control.random_direction/1")
    return sorted(needed)


@dataclass(frozen=True)
class ExperimentBundle:
    """A verified experiment and the exact bytes it came from."""

    manifest: Manifest
    plan: ExperimentPlan
    cases: list[Case]
    trials: list[Trial]
    files: dict[str, bytes]

    @property
    def digest(self) -> str:
        """Return the experiment digest."""

        return self.manifest.experiment_digest

    @cached_property
    def case_by_id(self) -> dict[str, Case]:
        """Index cases."""

        return {case.id: case for case in self.cases}

    @cached_property
    def trial_by_key(self) -> dict[str, Trial]:
        """Index trials by their stable key, in declared order."""

        return {trial_key(self.digest, trial): trial for trial in self.trials}

    def asset(self, digest: str) -> list[float]:
        """Decode one numerical asset."""

        entry = next(item for item in self.manifest.assets if item.sha256 == digest)
        return decode_array(self.files[entry.path], entry.dtype)

    def archive(self) -> bytes:
        """Return a byte-for-byte reproducible zip."""

        return write_archive(self.files)


def write_archive(files: Mapping[str, bytes]) -> bytes:
    """Zip files in name order with fixed timestamps, so equal content gives equal bytes."""

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[path])
    return buffer.getvalue()


def _safe_path(path: str) -> bool:
    return path == MANIFEST_PATH or path in REQUIRED_FILES or bool(ASSET_PATH.fullmatch(path))


def read_archive(payload: bytes, *, max_bytes: int = MAX_BUNDLE_BYTES) -> dict[str, bytes]:
    """Unpack a zip in memory, refusing unexpected names, duplicates and zip bombs."""

    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise BundleError(["This file is not a zip archive."]) from exc
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_FILES:
            raise BundleError([f"The archive holds more than {MAX_FILES:,} files."])
        names = [entry.filename for entry in entries]
        unsafe = [name for name in names if not _safe_path(name)]
        if unsafe:
            raise BundleError([f"Unexpected file {name!r} in the archive." for name in unsafe])
        if len(set(names)) != len(names):
            raise BundleError(["The archive lists the same file twice."])
        if sum(entry.file_size for entry in entries) > max_bytes:
            raise BundleError([f"The archive unpacks to more than {max_bytes:,} bytes."])
        files: dict[str, bytes] = {}
        for entry in entries:
            # The declared size is only a claim, so never read past it.
            with archive.open(entry) as stream:
                data = stream.read(entry.file_size + 1)
            if len(data) != entry.file_size:
                raise BundleError([f"{entry.filename} is not the size it declares."])
            files[entry.filename] = data
        return files


def read_directory(root: Path, *, max_bytes: int = MAX_BUNDLE_BYTES) -> dict[str, bytes]:
    """Read an unpacked bundle, following only the names the format allows."""

    files: dict[str, bytes] = {}
    remaining = max_bytes
    for path in [root / MANIFEST_PATH, *(root / name for name in REQUIRED_FILES)] + sorted(
        (root / "assets").glob("*")
    ):
        name = path.relative_to(root).as_posix()
        if path.is_symlink() or not path.is_file() or not _safe_path(name):
            raise BundleError([f"{name} is missing or is not an ordinary bundle file."])
        remaining -= path.stat().st_size
        if remaining < 0:
            raise BundleError([f"The bundle is larger than {max_bytes:,} bytes."])
        files[name] = path.read_bytes()
    return files


def _reject_constant(name: str) -> float:
    raise ValueError(f"{name} is not allowed")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("an object repeats a key")
    return result


def parse_json(payload: bytes) -> Any:
    """Parse strict JSON: UTF-8, no NaN or Infinity, no repeated keys."""

    return json.loads(
        payload.decode("utf-8"),
        parse_constant=_reject_constant,
        object_pairs_hook=_unique_object,
    )


def _parse[T: BaseModel](model: type[T], payload: bytes, label: str, problems: list[str]):
    try:
        value = parse_json(payload)
        parsed = model.model_validate(value)
    except ValidationError as exc:
        for error in exc.errors()[:8]:
            where = ".".join(str(part) for part in error["loc"])
            problems.append(f"{label}: {where}: {error['msg']}")
        return None
    except (ValueError, RecursionError) as exc:
        problems.append(f"{label}: {exc}")
        return None
    if canonical_bytes(plain(parsed)) != payload:
        problems.append(f"{label} is not in canonical form.")
    return parsed


def _parse_lines[T: BaseModel](
    model: type[T], payload: bytes, label: str, problems: list[str]
) -> list[T]:
    if payload and not payload.endswith(b"\n"):
        problems.append(f"{label} must end with a newline.")
    rows = []
    for number, line in enumerate(payload.split(b"\n")[:-1], 1):
        row = _parse(model, line, f"{label} line {number}", problems)
        if row is not None:
            rows.append(row)
        if len(problems) > 20:
            break
    return rows


def verify_files(files: dict[str, bytes]) -> ExperimentBundle:
    """Check a bundle completely, or raise with every problem found."""

    problems: list[str] = []
    for name in (MANIFEST_PATH, *REQUIRED_FILES):
        if name not in files:
            problems.append(f"{name} is missing.")
    if problems:
        raise BundleError(problems)
    try:
        header = parse_json(files[MANIFEST_PATH])
    except ValueError as exc:
        raise BundleError([f"{MANIFEST_PATH}: {exc}"]) from exc
    if not isinstance(header, dict) or header.get("format") != FORMAT_NAME:
        raise BundleError([f"{MANIFEST_PATH} does not describe an {FORMAT_NAME} bundle."])
    if header.get("format_version") != FORMAT_VERSION:
        raise BundleError(
            [
                f"This bundle uses format version {header.get('format_version')!r}; "
                f"this reader understands version {FORMAT_VERSION}."
            ]
        )
    manifest = _parse(Manifest, files[MANIFEST_PATH], MANIFEST_PATH, problems)
    if manifest is None:
        raise BundleError(problems)

    listed = [entry.path for entry in manifest.files]
    if listed != sorted(REQUIRED_FILES):
        problems.append(f"{MANIFEST_PATH} must list exactly {', '.join(sorted(REQUIRED_FILES))}.")
    entries = [*manifest.files, *manifest.assets]
    for entry in entries:
        payload = files.get(entry.path)
        if payload is None:
            problems.append(f"{entry.path} is listed but missing.")
        elif len(payload) != entry.bytes or sha256_hex(payload) != entry.sha256:
            problems.append(f"{entry.path} does not match its recorded size and digest.")
    extra = set(files) - {entry.path for entry in entries} - {MANIFEST_PATH}
    problems.extend(f"{path} is not listed in the manifest." for path in sorted(extra))
    for asset in manifest.assets:
        if asset.path != f"assets/{asset.sha256}":
            problems.append(f"Asset {asset.path} is not stored under its own digest.")
        if math.prod(asset.shape) * DTYPE_BYTES[asset.dtype] != asset.bytes:
            problems.append(f"Asset {asset.path} does not have the shape it declares.")
        elif asset.path in files and not all(
            math.isfinite(value) for value in decode_array(files[asset.path], asset.dtype)
        ):
            problems.append(f"Asset {asset.path} holds a number that is not finite.")
    if problems:
        raise BundleError(problems)

    plan = _parse(ExperimentPlan, files["plan.json"], "plan.json", problems)
    cases = _parse_lines(Case, files["cases.jsonl"], "cases.jsonl", problems)
    trials = _parse_lines(Trial, files["trials.jsonl"], "trials.jsonl", problems)
    if problems or plan is None:
        raise BundleError(problems)

    problems.extend(_cross_check(plan, cases, trials, manifest))
    if manifest.required_operations != required_operations(plan):
        problems.append("The manifest's required operations do not match the plan.")
    if manifest.experiment_digest != experiment_digest(
        manifest.required_operations, manifest.files, manifest.assets
    ):
        problems.append("The experiment digest does not match the contents.")
    if manifest.question_digest != question_digest(plan, cases):
        problems.append("The question digest does not match the contents.")
    if problems:
        raise BundleError(problems)
    return ExperimentBundle(
        manifest=manifest, plan=plan, cases=cases, trials=trials, files=dict(files)
    )


def _cross_check(
    plan: ExperimentPlan, cases: list[Case], trials: list[Trial], manifest: Manifest
) -> list[str]:
    """Check every reference between the plan, its cases and its trials."""

    problems: list[str] = []

    def index(label: str, items: list[Any]) -> dict[str, Any]:
        by_id = {item.id: item for item in items}
        if len(by_id) != len(items):
            problems.append(f"{label} IDs must be unique.")
        return by_id

    anchors = index("Anchor", plan.anchors)
    sites = index("Site", plan.sites)
    directions = index("Direction", plan.directions)
    index("Parameter", plan.parameters)
    outcomes = index("Outcome", plan.readout.outcomes)
    index("Observation", plan.observations)
    case_by_id = index("Case", cases)
    assets = {asset.sha256: asset for asset in manifest.assets}
    index("Constraint", plan.constraints)
    if plan.objective:
        index("Objective term", [*plan.objective.distances, *plan.objective.penalties])

    def need(known: dict[str, Any], key: str | None, label: str) -> None:
        if key is not None and key not in known:
            problems.append(f"{label} refers to {key!r}, which is not declared.")

    need(anchors, plan.readout.anchor, "The readout")
    needs_source: set[str] = set()
    if plan.objective:
        for term in plan.objective.distances:
            for relation in term.relations:
                need(outcomes, relation.a, "A comparison")
                need(outcomes, relation.b, "A comparison")
                if relation.a == relation.b:
                    problems.append("A comparison needs two different outcomes.")
                if relation.goal == "match_source":
                    needs_source.add(plan.readout.anchor)
    for parameter in plan.parameters:
        label = f"Parameter {parameter.id}"
        need(anchors, parameter.anchor, label)
        need(anchors, parameter.source_anchor, label)
        need(directions, parameter.direction, label)
        need(sites, parameter.source_site, label)
        for site in parameter.sites:
            need(sites, site, label)
        if parameter.minimum > parameter.maximum:
            problems.append(f"{label} has its limits the wrong way round.")
        if (parameter.operation == "add_direction") != (parameter.direction is not None):
            problems.append(f"{label} needs a direction exactly when it adds one.")
        if parameter.operation == "interpolate":
            needs_source.add(parameter.source_anchor or parameter.anchor)
    for direction in plan.directions:
        label = f"Direction {direction.id}"
        if isinstance(direction, ContrastDirection):
            need(anchors, direction.anchor, label)
            need(sites, direction.site, label)
            for case_id in direction.case_ids:
                need(case_by_id, case_id, label)
                case = case_by_id.get(case_id)
                if case and (
                    direction.anchor not in case.anchors
                    or case.anchors[direction.anchor].source is None
                ):
                    problems.append(f"{label} needs both inputs of {case_id}.")
        elif isinstance(direction, VectorDirection):
            need(assets, direction.asset, label)
            asset = assets.get(direction.asset)
            if asset and asset.shape != [plan.model.width]:
                problems.append(f"{label} must have exactly {plan.model.width} numbers.")
    for observation in plan.observations:
        need(anchors, observation.anchor, f"Observation {observation.id}")
        need(sites, observation.site, f"Observation {observation.id}")
        need(directions, observation.direction, f"Observation {observation.id}")
    overlap = overlapping_members(plan.readout.outcomes)
    if overlap:
        problems.append(
            f"Outcomes {overlap[0]} and {overlap[1]} overlap, so their probabilities "
            "cannot be added."
        )
    for outcome in plan.readout.outcomes:
        for member in outcome.members:
            if max(member) >= plan.model.vocabulary_size:
                problems.append(f"Outcome {outcome.id} uses a token outside the vocabulary.")
            if len(member) > 1 and plan.readout.score_space == "logit":
                problems.append(
                    f"Outcome {outcome.id} spans several tokens, so raw logits cannot score it."
                )

    needed_anchors = {plan.readout.anchor, *(item.anchor for item in plan.observations)}
    for parameter in plan.parameters:
        needed_anchors.add(parameter.anchor)
    for case in cases:
        for label, value in (("target", case.target), ("source", case.source)):
            if value is None:
                continue
            if value.token_sha256 != token_digest(value.token_ids):
                problems.append(f"Case {case.id} has a {label} that does not match its digest.")
            if max(value.token_ids) >= plan.model.vocabulary_size:
                problems.append(f"Case {case.id} uses a token outside the vocabulary.")
        for anchor_id, resolved in case.anchors.items():
            need(anchors, anchor_id, f"Case {case.id}")
            for value, position in (
                (case.target, resolved.target),
                (case.source, resolved.source),
            ):
                if position is None:
                    continue
                if (
                    value is None
                    or position.index >= len(value.token_ids)
                    or value.token_ids[position.index] != position.token_id
                ):
                    problems.append(
                        f"Case {case.id} does not have token {position.token_id} "
                        f"at position {position.index}."
                    )
        if case.split == "reference":
            continue
        for anchor_id in sorted(needed_anchors - set(case.anchors)):
            problems.append(f"Case {case.id} does not say where {anchor_id} is.")
        for anchor_id in sorted(needs_source):
            resolved = case.anchors.get(anchor_id)
            if resolved is None or resolved.source is None:
                problems.append(f"Case {case.id} needs a source input for this experiment.")
                break

    if len(trials) > plan.budget.max_trials:
        problems.append(
            f"The trial list has {len(trials):,} entries, over its budget of "
            f"{plan.budget.max_trials:,}."
        )
    seen: set[str] = set()
    for position, trial in enumerate(trials):
        label = f"Trial {trial.index}"
        if trial.index != position:
            problems.append("Trials must be numbered in order from zero.")
            break
        logical = digest_of({**plain(trial), "index": 0})
        if logical in seen:
            problems.append(f"{label} repeats an earlier trial.")
        seen.add(logical)
        case = case_by_id.get(trial.case)
        if case is None:
            problems.append(f"{label} refers to an undeclared case.")
        elif case.split != "search":
            problems.append(f"{label} uses a {case.split.replace('_', '-')} case.")
        problems.extend(f"{label} {text}" for text in setting_problems(plan, trial))
        if len(problems) > 50:
            break
    return problems


def setting_problems(plan: ExperimentPlan, trial: Trial) -> list[str]:
    """Check one trial's settings against the declared controls and limits."""

    parameters = {parameter.id: parameter for parameter in plan.parameters}
    if trial.condition == "untouched":
        return ["is untouched but carries settings."] if trial.settings else []
    if set(trial.settings) != set(parameters):
        return ["must set every control exactly once."]
    problems = []
    for parameter_id, setting in trial.settings.items():
        parameter = parameters[parameter_id]
        if not parameter.minimum <= setting.value <= parameter.maximum:
            problems.append(
                f"sets {parameter_id} to {setting.value:g}, outside "
                f"{parameter.minimum:g} to {parameter.maximum:g}."
            )
        if parameter.site_mode == "together":
            valid = setting.sites == parameter.sites
        else:
            valid = len(setting.sites) == 1 and setting.sites[0] in parameter.sites
        if not valid:
            problems.append(f"uses {parameter_id} at a site it does not allow.")
    return problems


def compatibility_problems(
    plan: ExperimentPlan,
    cases: list[Case],
    operations: list[str],
    models: list[ModelDescriptor],
) -> list[str]:
    """Explain why a worker cannot run a plan. An empty list means it can."""

    wanted = plan.model
    model = next((item for item in models if item.ref == wanted.ref), None)
    if model is None:
        return [f"It does not have the model {wanted.ref!r}."]
    problems = []
    if model.checkpoint_digest != wanted.checkpoint_digest:
        problems.append(f"Its checkpoint for {wanted.ref!r} is a different one.")
    if model.tokenizer_digest != wanted.tokenizer_digest:
        problems.append(f"Its tokenizer for {wanted.ref!r} is a different one.")
    if model.width != wanted.width or model.vocabulary_size != wanted.vocabulary_size:
        problems.append("Its model has a different width or vocabulary size.")
    if model.vocabulary != "full":
        problems.append("It can only return part of the vocabulary's scores.")
    missing = sorted(set(required_operations(plan)) - set(operations))
    if missing:
        problems.append(f"It does not implement {', '.join(missing)}.")
    support = {site.layer_index: site for site in model.sites}
    for site in plan.sites:
        layer = support.get(site.layer_index)
        if layer is None:
            problems.append(f"It cannot reach layer {site.layer_index}.")
        elif site.pass_number not in layer.passes:
            problems.append(f"Layer {site.layer_index} has no pass {site.pass_number}.")
        elif site.point not in layer.points:
            problems.append(f"Layer {site.layer_index} has no point named {site.point!r}.")
    longest = max(
        (
            len(value.token_ids)
            for case in cases
            for value in (case.target, case.source)
            if value is not None
        ),
        default=0,
    )
    if longest > model.max_tokens:
        problems.append(f"An input has {longest:,} tokens; its limit is {model.max_tokens:,}.")
    by_site = {site.id: site for site in plan.sites}
    edited = [(item.anchor, site) for item in plan.parameters for site in item.sites]
    edited += [(item.anchor, item.site) for item in plan.observations]
    for anchor, site_id in edited:
        layer = support.get(by_site[site_id].layer_index)
        if layer is None or layer.positions == "any":
            continue
        if any(
            case.split != "reference"
            and case.anchors[anchor].target.index != len(case.target.token_ids) - 1
            for case in cases
        ):
            problems.append("It can only reach the last input token.")
            break
    return problems


def assemble(
    plan: ExperimentPlan,
    cases: list[Case],
    trials: list[Trial],
    assets: dict[str, tuple[str, list[int], bytes]],
    annotations: dict[str, Any],
) -> ExperimentBundle:
    """Write canonical files and a manifest, then verify them as a stranger would."""

    files = {
        "plan.json": canonical_bytes(plain(plan)),
        "cases.jsonl": b"".join(canonical_bytes(plain(case)) + b"\n" for case in cases),
        "trials.jsonl": b"".join(canonical_bytes(plain(trial)) + b"\n" for trial in trials),
    }
    entries = [
        FileEntry(path=path, bytes=len(files[path]), sha256=sha256_hex(files[path]))
        for path in sorted(files)
    ]
    asset_entries = []
    for digest, (dtype, shape, payload) in sorted(assets.items()):
        files[f"assets/{digest}"] = payload
        asset_entries.append(
            AssetEntry(
                path=f"assets/{digest}",
                bytes=len(payload),
                sha256=digest,
                dtype=dtype,
                shape=shape,
            )
        )
    operations = required_operations(plan)
    manifest = Manifest(
        experiment_digest=experiment_digest(operations, entries, asset_entries),
        question_digest=question_digest(plan, cases),
        required_operations=operations,
        files=entries,
        assets=asset_entries,
        annotations=annotations,
    )
    files[MANIFEST_PATH] = canonical_bytes(plain(manifest))
    return verify_files(files)
