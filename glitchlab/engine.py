"""Typed DAG validation and execution."""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import platform
import re
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from . import __version__
from .catalog import (
    control_port_name,
    definitions_by_kind,
    with_control_ports,
)
from .config import setting, state_directory
from .credentials import OPENROUTER_BASE_URL, credential_for
from .experiments.authoring import EXPERIMENT_KINDS, NodeContext, build_fragment
from .experiments.compiler import CompileResult, compile_experiment
from .experiments.inventory import WorkerInventory, get_inventory
from .glitchlings_adapter import corrupt_text, plugin_status
from .huggingface_adapter import load_huggingface_dataset
from .models import (
    EdgesTransferredEvent,
    GraphEdge,
    GraphNode,
    GraphRunFailure,
    GraphSpec,
    NodeCompletedEvent,
    NodeFailedEvent,
    NodeRunResult,
    NodeStartedEvent,
    RunCompletedEvent,
    RunErrorDetail,
    RunEvent,
    RunFailedEvent,
    RunManifest,
    RunManifestScope,
    RunPlan,
    RunPlannedEvent,
    RunResponse,
    RunScope,
    RunStartedEvent,
)
from .output_paths import check_output_path
from .workflows import (
    FOLD_ACCUMULATOR_PORT,
    FOLD_COUNT_PORT,
    FOLD_INITIAL_PORT,
    FOLD_ITEMS_PORT,
    FOLD_ITERATIONS_PORT,
    FOLD_KIND_PREFIX,
    WORKFLOW_KIND_PREFIX,
    WorkflowStore,
    workflow_kind,
)

HOLE_PATTERN = re.compile(r"(?<!\?)\?([A-Za-z_][A-Za-z0-9_]*)")
ENV_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ATTRIBUTION_HEADERS = {"http-referer", "x-openrouter-title"}
SENTENCE_BOUNDARY_PATTERN = re.compile(r"[.!?](?=\s|$)")
LINE_BOUNDARY_PATTERN = re.compile(r"\r\n|\r|\n")
THINK_END_PATTERN = re.compile(r"</\s*think\s*>(?:\r\n|\r|\n)*", re.IGNORECASE)
MAX_RANGE_ITEMS = 10_000
MAX_FOLD_ITERATIONS = 10_000
RunEventSink = Callable[[RunEvent], Awaitable[None]]
type RunEventType = (
    type[RunStartedEvent]
    | type[RunPlannedEvent]
    | type[NodeStartedEvent]
    | type[EdgesTransferredEvent]
    | type[NodeCompletedEvent]
    | type[NodeFailedEvent]
    | type[RunCompletedEvent]
    | type[RunFailedEvent]
)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _canonical_digest(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def _decode_escapes(value: str) -> str:
    return value.replace("\\n", "\n").replace("\\t", "\t").replace("\\r", "\r")


def _integer(value: Any, *, field: str) -> int:
    """Parse an exact integer without silently truncating numeric controls."""

    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer.")
    try:
        parsed = int(value)
        numeric = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be an integer.") from exc
    if numeric != parsed:
        raise ValueError(f"{field} must be an integer.")
    return parsed


def _trim_at_boundary(text: str, mode: str) -> str:
    """Apply the selected completion boundary transform."""

    if mode == "off":
        return text
    pattern = {
        "sentence": SENTENCE_BOUNDARY_PATTERN,
        "line": LINE_BOUNDARY_PATTERN,
        "after_think": THINK_END_PATTERN,
    }.get(mode)
    if pattern is None:
        raise ValueError(f"Unknown completion boundary trim mode {mode!r}.")
    matches = list(pattern.finditer(text))
    if not matches:
        return ""
    boundary = matches[-1]
    if mode == "sentence":
        return text[: boundary.end()]
    if mode == "line":
        return text[: boundary.start()]
    return text[boundary.end() :]


def _json_config(value: Any, *, field: str) -> Any:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        return {}
    try:
        return json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{field} must be valid JSON: {exc.msg}") from exc


def _template(source: str, bindings: dict[str, Any] | None = None) -> dict[str, Any]:
    holes = list(dict.fromkeys(HOLE_PATTERN.findall(source)))
    return {
        "kind": "text_template",
        "source": source,
        "holes": holes,
        "bindings": bindings or {},
    }


def _render_template(value: dict[str, Any]) -> str:
    if value.get("kind") != "text_template":
        raise ValueError("Expected a TextTemplate value.")
    bindings = value.get("bindings") or {}
    missing = [hole for hole in value.get("holes", []) if hole not in bindings]
    if missing:
        raise ValueError(f"Template has unbound holes: {', '.join(missing)}")

    return _stringify_template(value)


def _stringify_template(value: dict[str, Any]) -> str:
    """Render bound holes while preserving unbound holes for inspection."""

    if value.get("kind") != "text_template":
        raise ValueError("Expected a TextTemplate value.")
    bindings = value.get("bindings") or {}
    rendered = HOLE_PATTERN.sub(
        lambda match: (
            str(bindings[match.group(1)]) if match.group(1) in bindings else match.group(0)
        ),
        value["source"],
    )
    return rendered.replace("??", "?")


def _coerce_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        kind = value.get("kind")
        if kind == "text_template":
            return _render_template(value)
        if kind == "corruption_result":
            return str(value["output"])
        if kind == "completion_result":
            return str(value["text"])
    raise ValueError(f"Expected text-compatible input, received {type(value).__name__}.")


def _select_path(value: Any, path: str) -> Any:
    parts = [part for part in path.split(".") if part]

    def select_one(item: Any) -> Any:
        current = item
        for part in parts:
            if isinstance(current, list):
                try:
                    current = current[int(part)]
                except (ValueError, IndexError) as exc:
                    raise ValueError(f"Cannot select list index {part!r}.") from exc
            elif isinstance(current, dict) and part in current:
                current = current[part]
            else:
                raise ValueError(f"Field path {path!r} is missing at {part!r}.")
        return current

    if isinstance(value, list):
        return [select_one(item) for item in value]
    return select_one(value)


@dataclass(frozen=True)
class ExecutionScope:
    """One normalized graph slice ready for validation and execution."""

    mode: str
    graph: GraphSpec
    target_node_ids: tuple[str, ...]


class RunEventSinkError(RuntimeError):
    """An event observer failed while the DAG itself remained authoritative."""

    def __init__(self, event: RunEvent, cause: Exception) -> None:
        super().__init__(f"Run event sink failed while delivering {event.event!r}: {cause}")
        self.event = event
        self.cause = cause


def compute_execution_scope(
    graph: GraphSpec,
    scope: RunScope | None = None,
) -> ExecutionScope:
    """Return the full graph or the induced upstream closure for target IDs."""

    requested = scope or RunScope()
    if requested.mode == "full":
        return ExecutionScope(
            mode="full",
            graph=graph,
            target_node_ids=(),
        )

    normalized_targets = tuple(dict.fromkeys(requested.target_node_ids))
    if not normalized_targets:
        raise GraphRunFailure("A target run requires at least one target node.")

    nodes = {node.id: node for node in graph.nodes}
    if len(nodes) != len(graph.nodes):
        raise GraphRunFailure("Node IDs must be unique.")
    missing_targets = [node_id for node_id in normalized_targets if node_id not in nodes]
    if missing_targets:
        raise GraphRunFailure(f"Target node(s) not found: {', '.join(missing_targets)}.")

    incoming: dict[str, list[GraphEdge]] = defaultdict(list)
    for edge in graph.edges:
        incoming[edge.target].append(edge)

    node_ids = set(normalized_targets)
    queue = deque(normalized_targets)
    while queue:
        node_id = queue.popleft()
        for edge in incoming[node_id]:
            if edge.source in node_ids:
                continue
            node_ids.add(edge.source)
            queue.append(edge.source)

    scoped_graph = GraphSpec(
        name=graph.name,
        nodes=[node for node in graph.nodes if node.id in node_ids],
        edges=[edge for edge in graph.edges if edge.source in node_ids and edge.target in node_ids],
    )
    return ExecutionScope(
        mode="targets",
        graph=scoped_graph,
        target_node_ids=normalized_targets,
    )


class GraphEngine:
    """Validate and execute a graph in topological order."""

    def __init__(
        self,
        *,
        workspace: Path | None = None,
        http_client: httpx.AsyncClient | None = None,
        workflow_store: WorkflowStore | None = None,
        workflow_stack: tuple[str, ...] = (),
        node_path: tuple[str, ...] = (),
        worker_inventory: WorkerInventory | None = None,
    ) -> None:
        configured_workspace = setting("WORKSPACE").strip()
        self.workspace = (
            Path(configured_workspace).expanduser()
            if configured_workspace
            else workspace or Path.cwd()
        ).resolve()
        configured_cache = setting("CACHE_DIR").strip()
        self.cache_dir = (
            Path(configured_cache).expanduser()
            if configured_cache
            else state_directory(self.workspace) / "cache"
        ).resolve()
        self.http_client = http_client
        self.definitions = definitions_by_kind()
        self.workflow_store = workflow_store or WorkflowStore(self.workspace)
        self.workflow_stack = workflow_stack
        self.node_path = node_path
        self._worker_inventory = worker_inventory
        #: Full compiler results by node path, for callers that need more than the graph value.
        self.compiled: dict[tuple[str, ...], CompileResult] = {}

    @property
    def worker_inventory(self) -> WorkerInventory:
        """Return the experiment workers, connecting only when a graph needs one."""

        if self._worker_inventory is None:
            self._worker_inventory = get_inventory()
        return self._worker_inventory

    def _definition(
        self,
        kind: str,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        definition = self.definitions.get(kind)
        if definition is not None:
            return definition
        if kind.startswith((WORKFLOW_KIND_PREFIX, FOLD_KIND_PREFIX)):
            return self.workflow_store.definition_for_kind(kind, config)
        raise ValueError(f"Unknown node kind {kind!r}.")

    def _node_definition(self, node: GraphNode) -> dict[str, Any]:
        """Return the exact port contract for one configured graph node."""

        return with_control_ports(
            self._definition(node.kind, node.config),
            node.control_ports,
        )

    def _cached_result(
        self,
        namespace: str,
        payload: dict[str, Any],
        *,
        mode: str,
    ) -> tuple[str, dict[str, Any] | None]:
        if mode not in {"use", "refresh", "off"}:
            raise ValueError(f"Unknown cache mode {mode!r}.")
        key = _canonical_digest(
            {
                "namespace": namespace,
                "engine_version": __version__,
                "payload": payload,
            }
        )
        if mode != "use":
            return key, None
        path = self.cache_dir / namespace / f"{key}.json"
        if not path.is_file():
            return key, None
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return key, None
        if not isinstance(cached, dict):
            return key, None
        cached["cache"] = {"hit": True, "key": key}
        return key, cached

    def _store_cached_result(
        self,
        namespace: str,
        key: str,
        value: dict[str, Any],
        *,
        mode: str,
    ) -> None:
        if mode == "off":
            return
        directory = self.cache_dir / namespace
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{key}.json"
        temporary = directory / f".{key}.{uuid.uuid4().hex}.tmp"
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, sort_keys=True, default=str),
            encoding="utf-8",
        )
        temporary.replace(path)

    def _resolve_workspace_path(self, raw_path: str) -> Path:
        candidate = Path(raw_path).expanduser()
        if candidate.is_absolute():
            resolved = candidate.resolve()
        else:
            resolved = (self.workspace / candidate).resolve()
        # Windows ignores trailing dots and spaces, and a colon there opens a file stream.
        name = resolved.name.split(":", 1)[0].rstrip(". ").lower()
        if name != ".env.example" and (name == ".env" or name.startswith(".env.")):
            raise ValueError(
                "File nodes cannot open .env files, because they can hold API keys. "
                "Use a file with another name."
            )
        if setting("ALLOW_ABSOLUTE_PATHS") != "1":
            try:
                resolved.relative_to(self.workspace)
            except ValueError as exc:
                raise ValueError(
                    f"Path {resolved} is outside the Glitchlab workspace {self.workspace}."
                ) from exc
        return resolved

    def _validate_and_order(
        self,
        graph: GraphSpec,
        injected_inputs: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[list[GraphNode], dict[str, list[GraphEdge]], set[str]]:
        if not graph.nodes:
            raise GraphRunFailure("The graph has no nodes.")

        edge_ids: set[str] = set()
        for edge in graph.edges:
            if edge.id in edge_ids:
                raise GraphRunFailure(f"Edge IDs must be unique; duplicate {edge.id!r}.")
            edge_ids.add(edge.id)

        nodes = {node.id: node for node in graph.nodes}
        if len(nodes) != len(graph.nodes):
            raise GraphRunFailure("Node IDs must be unique.")
        for node in graph.nodes:
            try:
                self._node_definition(node)
            except ValueError as exc:
                raise GraphRunFailure(str(exc), node_id=node.id) from exc
            if node.kind == "loom" and node.state is None:
                raise GraphRunFailure(
                    "Loom nodes require an embedded Loom state.",
                    node_id=node.id,
                )
            if node.kind != "loom" and node.state is not None:
                raise GraphRunFailure(
                    f"Node kind {node.kind!r} cannot own Loom state.",
                    node_id=node.id,
                )

        incoming: dict[str, list[GraphEdge]] = defaultdict(list)
        outgoing: dict[str, list[GraphEdge]] = defaultdict(list)
        indegree = {node.id: 0 for node in graph.nodes}
        connected_targets: set[tuple[str, str]] = set()
        for node_id, supplied in (injected_inputs or {}).items():
            node = nodes.get(node_id)
            if node is None:
                raise GraphRunFailure(f"Workflow input references missing node {node_id!r}.")
            target_ports = {port["name"]: port for port in self._node_definition(node)["inputs"]}
            for port_name in supplied:
                if port_name not in target_ports:
                    raise GraphRunFailure(f"Node {node_id!r} has no input port {port_name!r}.")
                connected_targets.add((node_id, port_name))
        for edge in graph.edges:
            if edge.source not in nodes or edge.target not in nodes:
                raise GraphRunFailure(f"Edge {edge.id!r} references a missing node.")
            source_definition = self._node_definition(nodes[edge.source])
            target_definition = self._node_definition(nodes[edge.target])
            source_ports = {port["name"]: port for port in source_definition["outputs"]}
            target_ports = {port["name"]: port for port in target_definition["inputs"]}
            if edge.source_port not in source_ports:
                raise GraphRunFailure(
                    f"Node {edge.source!r} has no output port {edge.source_port!r}."
                )
            if edge.target_port not in target_ports:
                raise GraphRunFailure(
                    f"Node {edge.target!r} has no input port {edge.target_port!r}."
                )
            target_port = target_ports[edge.target_port]
            key = (edge.target, edge.target_port)
            if key in connected_targets and not target_port["multiple"]:
                raise GraphRunFailure(
                    f"Input {edge.target}.{edge.target_port} accepts only one connection."
                )
            connected_targets.add(key)

            source_type = source_ports[edge.source_port]["type"]
            target_type = target_port["type"]
            if "any" not in {source_type, target_type} and source_type != target_type:
                raise GraphRunFailure(
                    f"Cannot connect {source_type} to {target_type} "
                    f"({edge.source}.{edge.source_port} → {edge.target}.{edge.target_port})."
                )
            incoming[edge.target].append(edge)
            outgoing[edge.source].append(edge)
            indegree[edge.target] += 1

        for node in graph.nodes:
            definition = self._node_definition(node)
            connected = {edge.target_port for edge in incoming[node.id]}
            connected.update((injected_inputs or {}).get(node.id, {}))
            missing = [
                port["name"]
                for port in definition["inputs"]
                if port["required"] and port["name"] not in connected
            ]
            if missing:
                raise GraphRunFailure(
                    f"{definition['label']} is missing required input(s): {', '.join(missing)}.",
                    node_id=node.id,
                )

        queue = deque(node.id for node in graph.nodes if indegree[node.id] == 0)
        ordered: list[GraphNode] = []
        while queue:
            node_id = queue.popleft()
            ordered.append(nodes[node_id])
            for edge in outgoing[node_id]:
                indegree[edge.target] -= 1
                if indegree[edge.target] == 0:
                    queue.append(edge.target)
        if len(ordered) != len(graph.nodes):
            raise GraphRunFailure("Graph cycles are not allowed; use a bounded iteration node.")
        terminal_nodes = {node.id for node in graph.nodes if not outgoing[node.id]}
        return ordered, incoming, terminal_nodes

    def _gather_inputs(
        self,
        node: GraphNode,
        incoming: dict[str, list[GraphEdge]],
        outputs: dict[str, dict[str, Any]],
        injected_inputs: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        definition = self._node_definition(node)
        port_definitions = {port["name"]: port for port in definition["inputs"]}
        gathered = dict((injected_inputs or {}).get(node.id, {}))
        grouped: dict[str, list[Any]] = defaultdict(list)
        for edge in incoming[node.id]:
            grouped[edge.target_port].append(outputs[edge.source][edge.source_port])
        for port_name, values in grouped.items():
            if port_definitions[port_name]["multiple"]:
                injected = gathered.get(port_name, [])
                injected_values = injected if isinstance(injected, list) else [injected]
                gathered[port_name] = [*injected_values, *values]
            else:
                if port_name in gathered:
                    raise ValueError(
                        f"Input {node.id}.{port_name} received both a workflow value "
                        "and an internal connection."
                    )
                gathered[port_name] = values[0]
        return gathered

    def _apply_control_inputs(
        self,
        node: GraphNode,
        inputs: dict[str, Any],
    ) -> tuple[GraphNode, dict[str, Any]]:
        """Move promoted input values into an isolated effective config."""

        config = dict(node.config)
        native_inputs = dict(inputs)
        for field_name, mode in node.control_ports.items():
            if mode not in {"input", "passthrough"}:
                continue
            port_name = control_port_name(field_name)
            if port_name in native_inputs:
                config[field_name] = native_inputs.pop(port_name)
        return node.model_copy(update={"config": config}), native_inputs

    def _append_control_outputs(
        self,
        node: GraphNode,
        outputs: dict[str, Any],
    ) -> dict[str, Any]:
        """Add promoted local-control values to a node's runtime outputs."""

        if not {"output", "passthrough"}.intersection(node.control_ports.values()):
            return outputs
        definition = self._node_definition(node)
        fields = {field["name"]: field for field in definition["fields"]}
        expanded = dict(outputs)
        for field_name, mode in node.control_ports.items():
            if mode not in {"output", "passthrough"}:
                continue
            field = fields[field_name]
            value = node.config.get(
                field_name,
                field["default"],
            )
            if field["control"] == "json":
                value = _json_config(value, field=field_name)
            expanded[control_port_name(field_name)] = value
        return expanded

    @staticmethod
    def _postprocess_completion(
        result: dict[str, Any] | list[dict[str, Any]],
        config: dict[str, Any],
    ) -> dict[str, Any] | list[dict[str, Any]]:
        """Apply output-only transforms while keeping cached provider data raw."""

        if isinstance(result, list):
            return [GraphEngine._postprocess_completion(item, config) for item in result]
        mode = str(config.get("boundary_trim", "off"))
        original = str(result.get("text", ""))
        trimmed = _trim_at_boundary(original, mode)
        processed = dict(result)
        processed["text"] = trimmed
        processed["postprocessing"] = {
            "boundary_trim": {
                "mode": mode,
                "applied": trimmed != original,
                "original_length": len(original),
                "output_length": len(trimmed),
            }
        }
        return processed

    async def _generate_completion(
        self,
        endpoint: dict[str, Any],
        model: dict[str, Any],
        prompt_value: Any,
        config: dict[str, Any],
    ) -> dict[str, Any] | list[dict[str, Any]]:
        if isinstance(prompt_value, list):
            results = []
            for prompt in prompt_value:
                result = await self._generate_completion(endpoint, model, prompt, config)
                if isinstance(result, list):
                    results.extend(result)
                else:
                    results.append(result)
            return results

        prompt = _coerce_text(prompt_value)
        base_url = str(endpoint["base_url"]).rstrip("/")
        url = f"{base_url}/completions"
        request_body: dict[str, Any] = {
            "model": model["model_id"],
            "prompt": prompt,
            "temperature": float(config.get("temperature", 0.8)),
            "top_p": float(config.get("top_p", 0.95)),
            "max_tokens": int(config.get("max_tokens", 96)),
        }
        seed = config.get("seed")
        if seed not in {None, ""}:
            request_body["seed"] = int(seed)
        logprobs = config.get("logprobs")
        if logprobs not in {None, ""}:
            request_body["logprobs"] = int(logprobs)
        stop = [line for line in str(config.get("stop", "")).splitlines() if line]
        if stop:
            request_body["stop"] = stop
        extra_body = _json_config(config.get("extra_body", {}), field="extra_body")
        if not isinstance(extra_body, dict):
            raise ValueError("extra_body must be a JSON object.")
        request_body.update(extra_body)
        cache_mode = str(config.get("cache_mode", "use"))

        headers = {str(name): str(value) for name, value in (endpoint.get("headers") or {}).items()}
        api_key_env = str(endpoint.get("api_key_env", "")).strip()
        credential_fingerprint: str | None = None
        if api_key_env:
            if not ENV_NAME_PATTERN.fullmatch(api_key_env):
                raise ValueError(
                    "api_key_env must name an environment variable, not contain a key."
                )
            # An endpoint value can reach this node over an untyped wire, so the checks
            # belong here, where the request is made, and not on the endpoint nodes.
            if any(name.lower() not in ATTRIBUTION_HEADERS for name in headers):
                raise ValueError("An endpoint that uses an API key cannot set custom headers.")
            api_key = credential_for(api_key_env, base_url)
            if not api_key:
                raise ValueError(f"Endpoint expects API key environment variable {api_key_env!r}.")
            headers["Authorization"] = f"Bearer {api_key}"
            credential_fingerprint = hashlib.sha256(api_key.encode()).hexdigest()

        timeout = float(endpoint.get("timeout_seconds", 120))
        cache_payload = {
            "endpoint": {
                "base_url": base_url,
                "provider": str(endpoint.get("provider", "openai-compatible")),
                "api_key_env": api_key_env,
                "credential_fingerprint": credential_fingerprint,
                "headers": {
                    name: value
                    for name, value in headers.items()
                    if name.lower() != "authorization"
                },
                "timeout_seconds": timeout,
            },
            "request": request_body,
        }
        cache_key, cached = self._cached_result(
            "completions",
            cache_payload,
            mode=cache_mode,
        )
        if cached is not None:
            return self._postprocess_completion(cached, config)

        started = time.perf_counter()
        if self.http_client is None:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    url, json=request_body, headers=headers, follow_redirects=False
                )
        else:
            response = await self.http_client.post(
                url, json=request_body, headers=headers, follow_redirects=False
            )
        latency_ms = (time.perf_counter() - started) * 1000
        response.raise_for_status()
        payload = response.json()
        choices = payload.get("choices") or []
        if not choices:
            raise ValueError("Completion response contains no choices.")
        first = choices[0]
        result = {
            "kind": "completion_result",
            "text": first.get("text", ""),
            "prompt": prompt,
            "model": model["model_id"],
            "model_revision": payload.get("model_revision"),
            "endpoint": base_url,
            "provider": str(endpoint.get("provider", "openai-compatible")),
            "parameters": request_body,
            "finish_reason": first.get("finish_reason"),
            "logprobs": first.get("logprobs"),
            "usage": payload.get("usage"),
            "request_id": payload.get("id"),
            "latency_ms": round(latency_ms, 3),
            "raw": payload,
            "cache": {"hit": False, "key": cache_key},
        }
        self._store_cached_result(
            "completions",
            cache_key,
            result,
            mode=cache_mode,
        )
        return self._postprocess_completion(result, config)

    def _write_value(self, value: Any, config: dict[str, Any]) -> dict[str, Any]:
        path = self._resolve_workspace_path(str(config.get("path", "")))
        check_output_path(path, workspace=self.workspace, cache_dir=self.cache_dir)
        if path.exists() and not bool(config.get("overwrite", False)):
            raise FileExistsError(f"{path} already exists; enable overwrite to replace it.")
        path.parent.mkdir(parents=True, exist_ok=True)
        output_format = str(config.get("format", "jsonl"))
        if output_format == "text":
            payload = _coerce_text(value)
        elif output_format == "json":
            payload = json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n"
        elif output_format == "jsonl":
            rows = value if isinstance(value, list) else [value]
            payload = "".join(
                json.dumps(row, ensure_ascii=False, default=str) + "\n" for row in rows
            )
        else:
            raise ValueError(f"Unsupported output format {output_format!r}.")
        path.write_text(payload, encoding="utf-8")
        return {
            "kind": "file_ref",
            "path": str(path),
            "format": output_format,
            "bytes": len(payload.encode()),
            "sha256": hashlib.sha256(payload.encode()).hexdigest(),
        }

    async def _run_workflow(
        self,
        kind: str,
        inputs: dict[str, Any],
        config: dict[str, Any],
        node_id: str = "",
    ) -> tuple[dict[str, Any], RunResponse]:
        """Execute one immutable workflow call and return its public outputs."""

        workflow = self.workflow_store.get_by_kind(kind, config)
        identity = workflow_kind(workflow.id, workflow.version)
        if identity in self.workflow_stack:
            chain = " → ".join((*self.workflow_stack, identity))
            raise ValueError(f"Recursive workflow expansion is not allowed: {chain}.")
        if len(self.workflow_stack) >= 32:
            raise ValueError("Workflow nesting exceeds the maximum depth of 32.")
        expected_digest = str(config.get("workflow_digest", "")).strip()
        if expected_digest and expected_digest != workflow.digest:
            raise ValueError(
                f"Workflow digest mismatch: expected {expected_digest}, loaded {workflow.digest}."
            )
        injected: dict[str, dict[str, Any]] = defaultdict(dict)
        for binding in workflow.inputs:
            if binding.name in inputs:
                injected[binding.node_id][binding.node_port] = inputs[binding.name]
        child = GraphEngine(
            workspace=self.workspace,
            http_client=self.http_client,
            workflow_store=self.workflow_store,
            workflow_stack=(*self.workflow_stack, identity),
            node_path=(*self.node_path, node_id),
            worker_inventory=self._worker_inventory,
        )
        child.compiled = self.compiled
        response = await child.run(
            workflow.graph,
            injected_inputs=dict(injected),
        )
        child_outputs = {
            result.node_id: result.outputs
            for result in response.nodes
            if result.status == "completed"
        }
        public_outputs = {
            binding.name: child_outputs[binding.node_id][binding.node_port]
            for binding in workflow.outputs
        }
        return public_outputs, response

    async def _execute_fold(
        self,
        node: GraphNode,
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        """Run a foldable workflow once per item with an explicit bounded reducer."""

        workflow = self.workflow_store.get_by_kind(node.kind, node.config)
        step_bindings = [binding for binding in workflow.outputs if binding.fold_role == "step"]
        if len(step_bindings) != 1:
            raise ValueError("Fold workflow must expose exactly one step output.")
        accumulator_bindings = [
            binding for binding in workflow.inputs if binding.fold_role == "accumulator"
        ]
        item_bindings = [binding for binding in workflow.inputs if binding.fold_role == "item"]
        if len(accumulator_bindings) > 1 or len(item_bindings) > 1:
            raise ValueError("Fold workflow input roles are ambiguous.")

        items = inputs[FOLD_ITEMS_PORT]
        if not isinstance(items, list):
            raise ValueError("Fold items must be a collection.")
        max_iterations = _integer(
            node.config.get("max_iterations", 100),
            field="max_iterations",
        )
        if not 1 <= max_iterations <= MAX_FOLD_ITERATIONS:
            raise ValueError(f"max_iterations must be between 1 and {MAX_FOLD_ITERATIONS:,}.")
        if len(items) > max_iterations:
            raise ValueError(
                f"Fold received {len(items):,} items, exceeding max_iterations={max_iterations:,}."
            )

        reducer = str(node.config.get("reducer", "replace"))
        if reducer not in {"replace", "append_text", "collect"}:
            raise ValueError(f"Unknown fold accumulator update {reducer!r}.")
        separator = _decode_escapes(str(node.config.get("separator", " ")))
        current = inputs[FOLD_INITIAL_PORT]
        iterations: list[dict[str, Any]] = []
        invariant_inputs = {
            binding.name: inputs[binding.name]
            for binding in workflow.inputs
            if binding.fold_role is None and binding.name in inputs
        }
        step_binding = step_bindings[0]

        for index, item in enumerate(items):
            workflow_inputs = dict(invariant_inputs)
            if accumulator_bindings:
                workflow_inputs[accumulator_bindings[0].name] = current
            if item_bindings:
                workflow_inputs[item_bindings[0].name] = item
            try:
                workflow_outputs, response = await self._run_workflow(
                    node.kind,
                    workflow_inputs,
                    node.config,
                    node.id,
                )
            except GraphRunFailure as exc:
                raise ValueError(f"Fold iteration {index} failed: {exc}") from exc
            step = workflow_outputs[step_binding.name]
            if reducer == "replace":
                current = step
            elif reducer == "append_text":
                accumulator_text = _coerce_text(current)
                step_text = _coerce_text(step)
                joiner = separator if accumulator_text and step_text else ""
                current = f"{accumulator_text}{joiner}{step_text}"
            else:
                if not isinstance(current, list):
                    raise ValueError("Collect requires the initial accumulator to be a collection.")
                current = [*current, step]

            manifest = response.manifest
            iterations.append(
                {
                    "index": index,
                    "item": item,
                    "step": step,
                    "run": {
                        "run_id": manifest.run_id,
                        "graph_digest": manifest.graph_digest,
                        "started_at": manifest.started_at,
                        "finished_at": manifest.finished_at,
                    },
                }
            )

        return {
            FOLD_ACCUMULATOR_PORT: current,
            FOLD_ITERATIONS_PORT: iterations,
            FOLD_COUNT_PORT: len(iterations),
        }

    def _execute_experiment_node(
        self, node: GraphNode, inputs: dict[str, Any]
    ) -> dict[str, Any]:
        """Describe one part of an experiment, or compile a finished one."""

        context = NodeContext(
            path=(*self.node_path, node.id),
            title=node.title or self._definition(node.kind)["label"],
            named=node.title not in (None, "", self._definition(node.kind)["label"]),
            inventory=self.worker_inventory,
        )
        fields = self._definition(node.kind)["fields"]
        config = {**{field["name"]: field["default"] for field in fields}, **node.config}
        if node.kind != "experiment":
            return build_fragment(node.kind, config, inputs, context)
        result = compile_experiment(config, inputs, context)
        self.compiled[context.path] = result
        errors = [issue for issue in result.report.issues if issue.severity == "error"]
        if errors:
            raise ValueError(errors[0].message)
        return {"experiment": {"kind": "experiment", **result.report.model_dump(mode="json")}}

    async def _execute_node(
        self,
        node: GraphNode,
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        config = node.config
        kind = node.kind
        if kind.startswith(FOLD_KIND_PREFIX):
            return await self._execute_fold(node, inputs)
        if kind.startswith(WORKFLOW_KIND_PREFIX):
            outputs, _response = await self._run_workflow(kind, inputs, config, node.id)
            return outputs
        if kind in EXPERIMENT_KINDS:
            return await asyncio.to_thread(self._execute_experiment_node, node, inputs)
        if kind == "loom":
            if node.state is None:
                raise ValueError("Loom node state is missing.")
            return {"text": node.state.selected_text()}
        if kind == "text_input":
            return {"text": str(config.get("text", ""))}
        if kind == "number_input":
            value = config.get("value", 0)
            if isinstance(value, bool):
                raise ValueError("Number requires a numeric value.")
            if not isinstance(value, int | float):
                value = float(value)
            return {"number": value}
        if kind == "template_input":
            return {"template": _template(str(config.get("template", "")))}
        if kind == "fill_hole":
            template_value = dict(inputs["template"])
            if template_value.get("kind") != "text_template":
                raise ValueError("Fill hole requires a TextTemplate input.")
            name = str(config.get("name", "")).lstrip("?")
            if name not in template_value.get("holes", []):
                raise ValueError(f"Template has no ?{name} hole.")
            bindings = dict(template_value.get("bindings") or {})
            bindings[name] = inputs.get("value", config.get("value", ""))
            bound_template = _template(template_value["source"], bindings)
            return {
                "template": bound_template,
                "text": _stringify_template(bound_template),
            }
        if kind == "render_template":
            return {"text": _render_template(inputs["template"])}
        if kind == "split":
            text = _coerce_text(inputs["text"])
            pattern = _decode_escapes(str(config.get("pattern", "\\n")))
            items = re.split(pattern, text) if config.get("regex") else text.split(pattern)
            return {"items": items}
        if kind == "replace":
            text = _coerce_text(inputs["text"])
            find = str(config.get("find", ""))
            replacement = str(config.get("replacement", ""))
            output = (
                re.sub(find, replacement, text)
                if config.get("regex")
                else text.replace(find, replacement)
            )
            return {"text": output}
        if kind == "trim":
            return {"text": _coerce_text(inputs["text"]).strip()}
        if kind == "extract_text":
            text = _coerce_text(inputs["value"])
            start_marker = str(config.get("start_marker", "<FILL>"))
            end_marker = str(config.get("end_marker", "</FILL>"))
            if not start_marker and not end_marker:
                raise ValueError("Extract delimited text requires at least one marker.")

            content_start = 0
            missing_marker: tuple[str, str] | None = None
            if start_marker:
                marker_start = text.find(start_marker)
                if marker_start < 0:
                    missing_marker = ("start", start_marker)
                else:
                    content_start = marker_start + len(start_marker)

            content_end = len(text)
            if missing_marker is None and end_marker:
                marker_end = text.find(end_marker, content_start)
                if marker_end < 0:
                    missing_marker = ("end", end_marker)
                else:
                    content_end = marker_end

            if missing_marker is not None:
                marker_kind, marker = missing_marker
                if config.get("require_match", True):
                    raise ValueError(
                        f"Extract delimited text could not find {marker_kind} marker {marker!r}."
                    )
                return {"text": "", "matched": False}
            return {"text": text[content_start:content_end], "matched": True}
        if kind == "join":
            separator = _decode_escapes(str(config.get("separator", "\\n")))
            return {"text": separator.join(_coerce_text(item) for item in inputs["items"])}
        if kind == "list_input":
            raw_items = config.get("items", "")
            if isinstance(raw_items, list):
                items = raw_items
            else:
                raw = str(raw_items).strip()
                if raw.startswith("["):
                    items = _json_config(raw, field="items")
                    if not isinstance(items, list):
                        raise ValueError("List JSON must decode to an array.")
                else:
                    items = str(raw_items).splitlines()
            return {"items": items}
        if kind == "range":
            start = _integer(config.get("start", 0), field="start")
            stop = _integer(config.get("stop", 5), field="stop")
            step = _integer(config.get("step", 1), field="step")
            if step == 0:
                raise ValueError("Range step cannot be zero.")
            sequence = range(start, stop, step)
            try:
                item_count = len(sequence)
            except OverflowError as exc:
                raise ValueError(f"Range exceeds the {MAX_RANGE_ITEMS:,}-item limit.") from exc
            if item_count > MAX_RANGE_ITEMS:
                raise ValueError(
                    f"Range produces {item_count:,} items; the limit is {MAX_RANGE_ITEMS:,}."
                )
            return {"items": list(sequence)}
        if kind == "collect":
            values = list(inputs["item"])
            # Preserve the execution contract of saved spike-era graphs while the
            # catalog routes all new flattening through the explicit node below.
            if config.get("flatten") is True:
                values = list(
                    itertools.chain.from_iterable(
                        value if isinstance(value, list) else [value] for value in values
                    )
                )
            return {"items": values}
        if kind == "flatten":
            return {
                "items": list(
                    itertools.chain.from_iterable(
                        value if isinstance(value, list) else [value] for value in inputs["items"]
                    )
                )
            }
        if kind == "cartesian":
            return {
                "items": [
                    {"left": left, "right": right}
                    for left, right in itertools.product(inputs["left"], inputs["right"])
                ]
            }
        if kind == "select_field":
            return {"value": _select_path(inputs["value"], str(config.get("path", "")))}
        if kind == "passthrough":
            return {"value": inputs["value"]}
        if kind == "endpoint":
            return {
                "endpoint": {
                    "kind": "endpoint_ref",
                    "provider": "openai-compatible",
                    "base_url": str(config.get("base_url", "")).rstrip("/"),
                    "api_key_env": str(config.get("api_key_env", "")),
                    "timeout_seconds": float(config.get("timeout_seconds", 120)),
                    "headers": {},
                }
            }
        if kind == "openrouter_endpoint":
            headers: dict[str, str] = {}
            site_url = str(config.get("site_url", "")).strip()
            app_name = str(config.get("app_name", "Glitchlab")).strip()
            if site_url:
                headers["HTTP-Referer"] = site_url
            if app_name:
                headers["X-OpenRouter-Title"] = app_name
            return {
                "endpoint": {
                    "kind": "endpoint_ref",
                    "provider": "openrouter",
                    "base_url": OPENROUTER_BASE_URL,
                    "api_key_env": str(config.get("api_key_env", "OPENROUTER_API_KEY")),
                    "timeout_seconds": float(config.get("timeout_seconds", 120)),
                    "headers": headers,
                }
            }
        if kind == "model":
            return {
                "model": {
                    "kind": "model_ref",
                    "model_id": str(config.get("model_id", "")),
                }
            }
        if kind == "completion":
            result = await self._generate_completion(
                inputs["endpoint"],
                inputs["model"],
                inputs["prompt"],
                config,
            )
            return {"result": result}
        if kind == "glitchling":
            params = _json_config(config.get("params", {}), field="params")
            if not isinstance(params, dict):
                raise ValueError("Glitchling params must be a JSON object.")
            return {
                "glitchling": {
                    "kind": "glitchling",
                    "name": str(config.get("name", "typogre")),
                    "seed": int(config.get("seed", 151)),
                    "params": params,
                }
            }
        if kind == "gaggle":
            return {
                "gaggle": {
                    "kind": "gaggle",
                    "members": inputs["members"],
                    "seed": int(config.get("seed", 151)),
                    "transcript_target": config.get("transcript_target", "last"),
                    "exclude_patterns": _json_config(
                        config.get("exclude_patterns", []), field="exclude_patterns"
                    ),
                    "include_only_patterns": _json_config(
                        config.get("include_only_patterns", []), field="include_only_patterns"
                    ),
                }
            }
        if kind == "corrupt":
            value = inputs["text"]
            if isinstance(value, list):
                texts = [_coerce_text(item) for item in value]
            else:
                texts = _coerce_text(value)
            return {"result": corrupt_text(texts, inputs["corruptor"])}
        if kind == "huggingface_dataset":
            dataset = await asyncio.to_thread(load_huggingface_dataset, config)
            return {"dataset": dataset, "rows": dataset["rows"]}
        if kind == "read_file":
            path = self._resolve_workspace_path(str(config.get("path", "")))
            return {"text": path.read_text(encoding="utf-8")}
        if kind == "write_file":
            return {"file": self._write_value(inputs["value"], config)}
        if kind == "preview":
            return {"value": inputs["value"]}
        if kind == "compare_preview":
            values = list(inputs["series"])
            if len(values) < 2:
                raise ValueError("Compare Preview requires at least two inputs.")
            return {"values": values}
        raise ValueError(f"No executor is registered for node kind {kind!r}.")

    async def run(
        self,
        graph: GraphSpec,
        *,
        injected_inputs: dict[str, dict[str, Any]] | None = None,
        scope: RunScope | None = None,
        event_sink: RunEventSink | None = None,
    ) -> RunResponse:
        """Execute a validated graph and return results plus a frozen manifest."""

        started_at = _utc_now()
        run_id = str(uuid.uuid4())
        requested_scope = scope or RunScope()
        sequence = 0
        results: list[NodeRunResult] = []

        async def emit(
            event_type: RunEventType,
            *,
            event: str,
            **payload: Any,
        ) -> None:
            nonlocal sequence
            if event_sink is None:
                return
            sequence += 1
            emitted = event_type(
                protocol_version=1,
                event=event,
                sequence=sequence,
                at=_utc_now(),
                run_id=run_id,
                **payload,
            )
            try:
                await event_sink(emitted)
            except Exception as exc:  # noqa: BLE001 - isolate observer delivery failure
                raise RunEventSinkError(emitted, exc) from exc

        try:
            await emit(
                RunStartedEvent,
                event="run_started",
                requested_scope=requested_scope,
            )
            execution_scope = compute_execution_scope(graph, requested_scope)
            scoped_node_ids = {node.id for node in execution_scope.graph.nodes}
            scoped_inputs = {
                node_id: values
                for node_id, values in (injected_inputs or {}).items()
                if node_id in scoped_node_ids
            }
            ordered, incoming, terminal_nodes = self._validate_and_order(
                execution_scope.graph,
                scoped_inputs,
            )
            await emit(
                RunPlannedEvent,
                event="run_planned",
                plan=RunPlan(
                    mode=execution_scope.mode,
                    target_node_ids=list(execution_scope.target_node_ids),
                    node_ids=[node.id for node in ordered],
                    edge_ids=[edge.id for edge in execution_scope.graph.edges],
                ),
            )
            if execution_scope.mode == "targets":
                terminal_nodes = set(execution_scope.target_node_ids)
            outputs: dict[str, dict[str, Any]] = {}
            for node in ordered:
                await emit(
                    NodeStartedEvent,
                    event="node_started",
                    node_id=node.id,
                    kind=node.kind,
                )
                started = time.perf_counter()
                event_wait_seconds = 0.0
                try:
                    inputs = self._gather_inputs(
                        node,
                        incoming,
                        outputs,
                        scoped_inputs,
                    )
                    transferred_edge_ids = [edge.id for edge in incoming[node.id]]
                    if transferred_edge_ids:
                        event_wait_started = time.perf_counter()
                        await emit(
                            EdgesTransferredEvent,
                            event="edges_transferred",
                            node_id=node.id,
                            edge_ids=transferred_edge_ids,
                        )
                        event_wait_seconds += time.perf_counter() - event_wait_started
                    effective_node, native_inputs = self._apply_control_inputs(
                        node,
                        inputs,
                    )
                    node_outputs = await self._execute_node(
                        effective_node,
                        native_inputs,
                    )
                    node_outputs = self._append_control_outputs(
                        effective_node,
                        node_outputs,
                    )
                except RunEventSinkError:
                    raise
                except Exception as exc:  # noqa: BLE001 - report node boundary failures
                    duration_ms = round(
                        (time.perf_counter() - started - event_wait_seconds) * 1000,
                        3,
                    )
                    failed_result = NodeRunResult(
                        node_id=node.id,
                        kind=node.kind,
                        status="failed",
                        duration_ms=duration_ms,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    results.append(failed_result)
                    await emit(
                        NodeFailedEvent,
                        event="node_failed",
                        node_id=node.id,
                        kind=node.kind,
                        duration_ms=duration_ms,
                        error=failed_result.error or str(exc),
                    )
                    raise GraphRunFailure(
                        f"{self._node_definition(node)['label']} failed: {exc}",
                        node_id=node.id,
                        results=results,
                    ) from exc
                duration_ms = round(
                    (time.perf_counter() - started - event_wait_seconds) * 1000,
                    3,
                )
                outputs[node.id] = node_outputs
                results.append(
                    NodeRunResult(
                        node_id=node.id,
                        kind=node.kind,
                        status="completed",
                        duration_ms=duration_ms,
                        outputs=node_outputs,
                    )
                )
                await emit(
                    NodeCompletedEvent,
                    event="node_completed",
                    node_id=node.id,
                    kind=node.kind,
                    duration_ms=duration_ms,
                )

            status = plugin_status()
            finished_at = _utc_now()
            manifest = RunManifest(
                run_id=run_id,
                graph_name=graph.name,
                graph_digest=_canonical_digest(graph.model_dump(mode="json")),
                engine_version=__version__,
                started_at=started_at,
                finished_at=finished_at,
                python_version=platform.python_version(),
                workspace=str(self.workspace),
                glitchlings_version=(status.get("version") if status.get("available") else None),
                scope=RunManifestScope(
                    mode=execution_scope.mode,
                    target_node_ids=list(execution_scope.target_node_ids),
                    executed_node_ids=[node.id for node in ordered],
                ),
                graph=graph,
            )
            response = RunResponse(
                status="completed",
                manifest=manifest,
                nodes=results,
                terminal_outputs={node_id: outputs[node_id] for node_id in terminal_nodes},
            )
            await emit(
                RunCompletedEvent,
                event="run_completed",
                response=response,
            )
            return response
        except RunEventSinkError:
            raise
        except GraphRunFailure as exc:
            await emit(
                RunFailedEvent,
                event="run_failed",
                detail=RunErrorDetail(
                    message=str(exc),
                    node_id=exc.node_id,
                    nodes=exc.results,
                ),
            )
            raise
        except Exception as exc:
            await emit(
                RunFailedEvent,
                event="run_failed",
                detail=RunErrorDetail(
                    message=f"Unexpected run failure: {type(exc).__name__}: {exc}",
                    nodes=results,
                ),
            )
            raise


__all__ = [
    "ExecutionScope",
    "GraphEngine",
    "HOLE_PATTERN",
    "RunEventSinkError",
    "RunEventSink",
    "compute_execution_scope",
    "_render_template",
    "_stringify_template",
    "_template",
]
