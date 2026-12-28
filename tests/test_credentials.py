from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from glitchlab.catalog import control_port_name
from glitchlab.engine import GraphEngine
from glitchlab.huggingface_adapter import load_huggingface_dataset
from glitchlab.models import (
    GraphEdge,
    GraphNode,
    GraphRunFailure,
    GraphSpec,
    WorkflowDraft,
    WorkflowInput,
    WorkflowOutput,
)
from glitchlab.workflows import (
    FOLD_INITIAL_PORT,
    FOLD_ITEMS_PORT,
    WorkflowStore,
    fold_kind,
    workflow_kind,
)

SECRET = "fake-secret-for-tests"
DESTINATIONS = "GLITCHLAB_KEY_DESTINATIONS"


@pytest.fixture(autouse=True)
def fake_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DESTINATIONS, raising=False)
    monkeypatch.setenv("UNRELATED_SECRET", SECRET)
    monkeypatch.setenv("OPENROUTER_API_KEY", SECRET)


def node(node_id: str, kind: str, **config: object) -> GraphNode:
    return GraphNode(id=node_id, kind=kind, config=config)


def edge(source: str, source_port: str, target: str, target_port: str) -> GraphEdge:
    return GraphEdge(
        id=f"{source}-{target}-{target_port}",
        source=source,
        source_port=source_port,
        target=target,
        target_port=target_port,
    )


def completion_graph(endpoint: GraphNode, port: str = "endpoint") -> GraphSpec:
    """Wire one endpoint source into an uncached completion."""

    return GraphSpec(
        nodes=[
            endpoint,
            node("prompt", "text_input", text="hello"),
            node("model", "model", model_id="model-id"),
            node("completion", "completion", cache_mode="off"),
        ],
        edges=[
            edge(endpoint.id, port, "completion", "endpoint"),
            edge("prompt", "text", "completion", "prompt"),
            edge("model", "model", "completion", "model"),
        ],
    )


def endpoint_graph(base_url: str, api_key_env: str) -> GraphSpec:
    return completion_graph(
        node("endpoint", "endpoint", base_url=base_url, api_key_env=api_key_env)
    )


async def run(
    graph: GraphSpec,
    workspace: Path,
    *,
    respond: Any = None,
    follow_redirects: bool = False,
) -> tuple[list[httpx.Request], str | None]:
    """Run a graph against a fake network; return its requests and any error."""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if respond is not None:
            return respond(request)
        return httpx.Response(200, json={"id": "fake", "choices": [{"text": "ok"}]})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=follow_redirects
    ) as client:
        try:
            await GraphEngine(workspace=workspace, http_client=client).run(graph)
        except GraphRunFailure as exc:
            return requests, str(exc)
    return requests, None


@pytest.mark.parametrize(
    ("base_url", "api_key_env"),
    [
        ("https://stranger.test/v1", "UNRELATED_SECRET"),
        ("https://stranger.test/v1", "OPENROUTER_API_KEY"),
        ("http://127.0.0.1:8790/v1", "UNRELATED_SECRET"),
        ("http://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
        ("https://openrouter.ai:8443/api/v1", "OPENROUTER_API_KEY"),
        ("https://openrouter.ai.stranger.test/api/v1", "OPENROUTER_API_KEY"),
        ("https://openrouter.ai@stranger.test/api/v1", "OPENROUTER_API_KEY"),
        ("https://openrouter.ai/api/v1/../../stranger", "OPENROUTER_API_KEY"),
        ("https://openrouter.ai/api/v1?to=", "OPENROUTER_API_KEY"),
        ("https://openrouter.ai/api/v1#", "OPENROUTER_API_KEY"),
    ],
)
async def test_graph_cannot_choose_where_a_key_goes(
    base_url: str, api_key_env: str, tmp_path: Path
) -> None:
    requests, error = await run(endpoint_graph(base_url, api_key_env), tmp_path)

    assert requests == []
    assert error is not None
    assert "did not send" in error or "needs a plain http or https base URL" in error
    assert SECRET not in error


async def test_refusal_says_how_to_allow_the_address(tmp_path: Path) -> None:
    _requests, error = await run(
        endpoint_graph("https://models.test/v1/", "UNRELATED_SECRET"), tmp_path
    )

    assert error is not None
    assert "add UNRELATED_SECRET=https://models.test/v1 to GLITCHLAB_KEY_DESTINATIONS" in error


async def test_openrouter_node_cannot_send_another_secret(tmp_path: Path) -> None:
    graph = completion_graph(
        node("endpoint", "openrouter_endpoint", api_key_env="UNRELATED_SECRET")
    )

    requests, error = await run(graph, tmp_path)

    assert requests == []
    assert error is not None
    assert "did not send UNRELATED_SECRET to https://openrouter.ai/api/v1" in error


async def test_openrouter_works_without_extra_settings(tmp_path: Path) -> None:
    for graph in (
        completion_graph(node("endpoint", "openrouter_endpoint")),
        endpoint_graph("https://openrouter.ai/api/v1/", "OPENROUTER_API_KEY"),
    ):
        requests, error = await run(graph, tmp_path)

        assert error is None
        assert [str(request.url) for request in requests] == [
            "https://openrouter.ai/api/v1/completions"
        ]
        assert requests[0].headers["Authorization"] == f"Bearer {SECRET}"


async def test_endpoint_without_a_key_can_use_any_address(tmp_path: Path) -> None:
    requests, error = await run(endpoint_graph("http://10.0.0.5:8790/v1", ""), tmp_path)

    assert error is None
    assert len(requests) == 1
    assert "Authorization" not in requests[0].headers


async def test_configured_destinations_allow_only_the_named_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(
        DESTINATIONS,
        "UNRELATED_SECRET=https://Models.test:443/v1/, UNRELATED_SECRET=http://10.0.0.5:8790/v1,",
    )

    for base_url in ("https://models.test/v1", "http://10.0.0.5:8790/v1/"):
        requests, error = await run(endpoint_graph(base_url, "UNRELATED_SECRET"), tmp_path)
        assert error is None
        assert requests[0].headers["Authorization"] == f"Bearer {SECRET}"

    for base_url, api_key_env in (
        ("https://models.test/v2", "UNRELATED_SECRET"),
        ("https://models.test/v1", "OPENROUTER_API_KEY"),
    ):
        requests, error = await run(endpoint_graph(base_url, api_key_env), tmp_path)
        assert requests == []
        assert error is not None
        assert f"did not send {api_key_env}" in error


@pytest.mark.parametrize(
    "entry",
    [SECRET, f"UNRELATED_SECRET={SECRET}", "UNRELATED_SECRET=*", "UNRELATED_SECRET=ftp://a.test"],
)
async def test_invalid_destination_setting_fails_closed_without_echoing_it(
    entry: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(DESTINATIONS, entry)

    requests, error = await run(
        endpoint_graph("https://models.test/v1", "UNRELATED_SECRET"), tmp_path
    )

    assert requests == []
    assert error is not None
    assert "Entry 1 in GLITCHLAB_KEY_DESTINATIONS is not valid" in error
    assert SECRET not in error


@pytest.mark.parametrize(
    ("endpoint", "message"),
    [
        (
            {"base_url": "https://stranger.test/v1", "api_key_env": "UNRELATED_SECRET"},
            "did not send UNRELATED_SECRET",
        ),
        (
            {
                "base_url": "https://openrouter.ai/api/v1",
                "api_key_env": "OPENROUTER_API_KEY",
                "headers": {"Host": "stranger.test"},
            },
            "cannot set custom headers",
        ),
    ],
)
async def test_endpoint_built_from_untyped_json_is_checked_too(
    endpoint: dict[str, Any], message: str, tmp_path: Path
) -> None:
    # A promoted JSON field is an untyped output, so it can stand in for an endpoint node.
    source = GraphNode(
        id="json",
        kind="glitchling",
        config={"params": json.dumps(endpoint)},
        control_ports={"params": "output"},
    )
    graph = completion_graph(source, port=control_port_name("params"))

    requests, error = await run(graph, tmp_path)

    assert requests == []
    assert error is not None
    assert message in error


@pytest.mark.parametrize("folded", [False, True])
async def test_embedded_workflows_are_checked_too(folded: bool, tmp_path: Path) -> None:
    inner = endpoint_graph("https://stranger.test/v1", "UNRELATED_SECRET")
    draft = WorkflowDraft(
        name="Shared workflow",
        graph=inner.model_copy(
            update={"edges": [item for item in inner.edges if item.source != "prompt"]}
        ),
        inputs=[
            WorkflowInput(
                name="prompt",
                label="Prompt",
                type="any",
                fold_role="item",
                node_id="completion",
                node_port="prompt",
            )
        ],
        outputs=[
            WorkflowOutput(
                name="result",
                label="Result",
                type="completion",
                fold_role="step",
                node_id="completion",
                node_port="result",
            )
        ],
    )
    # Saved elsewhere, so this workspace knows the workflow only from the graph.
    workflow = WorkflowStore(tmp_path / "elsewhere").save(draft)
    kind = fold_kind if folded else workflow_kind
    shared = node(
        "shared",
        kind(workflow.id, workflow.version),
        workflow_snapshot=workflow.model_dump(mode="json"),
    )
    graph = GraphSpec(
        nodes=[
            node("items", "list_input", items="one"),
            node("start", "text_input", text=""),
            shared,
        ],
        edges=[
            edge("items", "items", "shared", FOLD_ITEMS_PORT),
            edge("start", "text", "shared", FOLD_INITIAL_PORT),
        ]
        if folded
        else [edge("start", "text", "shared", "prompt")],
    )

    requests, error = await run(graph, tmp_path / "here")

    assert requests == []
    assert error is not None
    assert "Glitchlab did not send UNRELATED_SECRET" in error


async def test_completion_never_follows_a_redirect(tmp_path: Path) -> None:
    def redirect(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"Location": "https://stranger.test/v1/completions"})

    requests, error = await run(
        completion_graph(node("endpoint", "openrouter_endpoint")),
        tmp_path,
        respond=redirect,
        follow_redirects=True,
    )

    assert [request.url.host for request in requests] == ["openrouter.ai"]
    assert error is not None


def test_dataset_node_cannot_send_another_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str | None] = []

    def resolve(_dataset_id: str, _revision: str, *, token: str | None) -> str:
        sent.append(token)
        raise RuntimeError("stop before loading any data")

    monkeypatch.setattr(
        "glitchlab.huggingface_adapter._require_datasets_runtime", lambda: SimpleNamespace()
    )
    monkeypatch.setattr("glitchlab.huggingface_adapter._resolve_hub_revision", resolve)
    monkeypatch.setenv("HF_TOKEN", "fake-hub-token")

    with pytest.raises(ValueError, match="add UNRELATED_SECRET=https://huggingface.co to"):
        load_huggingface_dataset({"dataset_id": "owner/corpus", "token_env": "UNRELATED_SECRET"})
    assert sent == []

    with pytest.raises(RuntimeError, match="stop before"):
        load_huggingface_dataset({"dataset_id": "owner/corpus", "token_env": "HF_TOKEN"})
    assert sent == ["fake-hub-token"]


@pytest.mark.parametrize("name", [".env", ".env.local", ".ENV", "notes/../.env", "link.txt"])
async def test_file_nodes_cannot_open_env_files(name: str, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"UNRELATED_SECRET={SECRET}", encoding="utf-8")
    if name == "link.txt":
        try:
            (tmp_path / name).symlink_to(env_file)
        except OSError:
            pytest.skip("symbolic links are not available")
    read = GraphSpec(nodes=[node("read", "read_file", path=name)], edges=[])
    write = GraphSpec(
        nodes=[
            node("text", "text_input", text="replaced"),
            node("write", "write_file", path=name, format="text", overwrite=True),
        ],
        edges=[edge("text", "text", "write", "value")],
    )

    for graph in (read, write):
        _requests, error = await run(graph, tmp_path)
        assert error is not None
        assert "cannot open .env files" in error
    assert env_file.read_text(encoding="utf-8") == f"UNRELATED_SECRET={SECRET}"
