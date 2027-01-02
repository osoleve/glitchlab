from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from glitchlab.server import app

EXAMPLES = Path(__file__).parents[1] / "examples"


@pytest.mark.asyncio
async def test_health_and_catalog_contract() -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        health = await client.get("/api/health")
        catalog = await client.get("/api/catalog")

    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["glitchlings"]["available"] is True
    assert health.json()["glitchlings"]["version"] is not None
    assert catalog.status_code == 200
    assert {"typogre", "scannequin"}.issubset(
        {item["name"] for item in catalog.json()["glitchlings"]}
    )
    kinds = {node["kind"] for node in catalog.json()["nodes"]}
    assert {
        "text_input",
        "number_input",
        "trim",
        "extract_text",
        "endpoint",
        "model",
        "completion",
        "range",
        "glitchling",
        "gaggle",
        "corrupt",
        "preview",
    }.issubset(kinds)
    completion = next(node for node in catalog.json()["nodes"] if node["kind"] == "completion")
    field_types = {field["name"]: field["type"] for field in completion["fields"]}
    assert field_types["temperature"] == "number"
    assert field_types["boundary_trim"] == "text"
    assert field_types["stop"] == "text"
    assert field_types["extra_body"] == "any"
    inline_fields = {field["name"] for field in completion["fields"] if field["inline"]}
    assert inline_fields == {"temperature", "max_tokens", "seed"}
    boundary_trim = next(
        field for field in completion["fields"] if field["name"] == "boundary_trim"
    )
    assert boundary_trim["default"] == "off"
    assert [option["value"] for option in boundary_trim["options"]] == [
        "off",
        "sentence",
        "line",
        "after_think",
    ]
    number_input = next(node for node in catalog.json()["nodes"] if node["kind"] == "number_input")
    assert number_input["outputs"] == [
        {
            "name": "number",
            "label": "Number",
            "type": "number",
            "required": True,
            "multiple": False,
        }
    ]
    assert number_input["fields"][0]["default"] == 0
    assert number_input["fields"][0]["inline"] is True
    fill_hole = next(node for node in catalog.json()["nodes"] if node["kind"] == "fill_hole")
    assert [
        (output["name"], output["label"], output["type"]) for output in fill_hole["outputs"]
    ] == [
        ("template", "Template", "template"),
        ("text", "Bound text", "text"),
    ]
    passthrough = next(node for node in catalog.json()["nodes"] if node["kind"] == "passthrough")
    assert passthrough["inputs"][0]["type"] == "any"
    assert passthrough["outputs"][0]["type"] == "any"
    trim = next(node for node in catalog.json()["nodes"] if node["kind"] == "trim")
    assert trim["inputs"][0]["type"] == "text"
    assert trim["outputs"][0]["type"] == "text"
    assert trim["fields"] == []
    extract = next(node for node in catalog.json()["nodes"] if node["kind"] == "extract_text")
    assert extract["inputs"][0]["type"] == "any"
    assert [(output["name"], output["type"]) for output in extract["outputs"]] == [
        ("text", "text"),
        ("matched", "boolean"),
    ]
    assert {field["name"] for field in extract["fields"]} == {
        "start_marker",
        "end_marker",
        "require_match",
    }


@pytest.mark.asyncio
async def test_run_request_envelope_supports_target_scope(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GLITCHLAB_WORKSPACE", str(tmp_path))
    request = {
        "graph": {
            "name": "API partial",
            "nodes": [
                {
                    "id": "source",
                    "kind": "text_input",
                    "config": {"text": "thread"},
                },
                {"id": "target", "kind": "passthrough"},
                {"id": "downstream", "kind": "preview"},
            ],
            "edges": [
                {
                    "id": "source-target",
                    "source": "source",
                    "source_port": "text",
                    "target": "target",
                    "target_port": "value",
                },
                {
                    "id": "target-downstream",
                    "source": "target",
                    "source_port": "value",
                    "target": "downstream",
                    "target_port": "value",
                },
            ],
        },
        "scope": {"mode": "targets", "target_node_ids": ["target"]},
    }

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post("/api/runs", json=request)

    assert response.status_code == 200
    payload = response.json()
    assert [result["node_id"] for result in payload["nodes"]] == ["source", "target"]
    assert payload["terminal_outputs"] == {"target": {"value": "thread"}}
    assert payload["manifest"]["scope"] == {
        "mode": "targets",
        "target_node_ids": ["target"],
        "executed_node_ids": ["source", "target"],
    }


@pytest.mark.asyncio
async def test_graph_documents_roundtrip_revision_guard_and_trash(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GLITCHLAB_WORKSPACE", str(tmp_path))
    graph = {
        "name": "Prompt sketch",
        "nodes": [
            {
                "id": "prompt",
                "kind": "text_input",
                "title": "Keep whitespace",
                "config": {"text": "  semantically spaced  "},
                "control_ports": {"text": "output"},
                "position": {"x": 12.5, "y": 30},
            },
            {
                "id": "pass",
                "kind": "passthrough",
                "config": {},
                "position": {"x": 280, "y": 30},
            },
        ],
        "edges": [
            {
                "id": "prompt-pass",
                "source": "prompt",
                "source_port": "text",
                "target": "pass",
                "target_port": "value",
            }
        ],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        created = await client.post("/api/graphs", json={"graph": graph})
        duplicate_name = await client.post("/api/graphs", json={"graph": graph})
        graph_id = created.json()["graph"]["id"]
        listed = await client.get("/api/graphs")
        loaded = await client.get(f"/api/graphs/{graph_id}")
        updated_graph = {
            **graph,
            "nodes": [
                {
                    **graph["nodes"][0],
                    "config": {"text": "\n next revision \n"},
                },
                graph["nodes"][1],
            ],
        }
        updated = await client.put(
            f"/api/graphs/{graph_id}",
            json={"graph": updated_graph, "expected_revision": 1},
        )
        idempotent = await client.put(
            f"/api/graphs/{graph_id}",
            json={"graph": updated_graph, "expected_revision": 2},
        )
        stale = await client.put(
            f"/api/graphs/{graph_id}",
            json={"graph": graph, "expected_revision": 1},
        )
        deleted = await client.delete(f"/api/graphs/{graph_id}")

    assert created.status_code == 201
    assert duplicate_name.status_code == 201
    assert duplicate_name.json()["graph"]["id"] != graph_id
    assert len(listed.json()["graphs"]) == 2
    assert loaded.status_code == 200
    assert loaded.json()["graph"]["graph"]["nodes"][0]["title"] == "Keep whitespace"
    assert loaded.json()["graph"]["graph"]["nodes"][0]["config"]["text"] == (
        "  semantically spaced  "
    )
    assert {definition["kind"] for definition in loaded.json()["definitions"]} == {
        "text_input",
        "passthrough",
    }
    assert updated.status_code == 200
    assert updated.json()["graph"]["revision"] == 2
    assert idempotent.status_code == 200
    assert idempotent.json()["graph"]["revision"] == 2
    assert stale.status_code == 409
    assert stale.json()["detail"]["current_revision"] == 2
    assert deleted.status_code == 200
    recoverable = deleted.json()["deleted"]["recoverable_path"]
    assert (tmp_path / recoverable).is_file()


@pytest.mark.asyncio
async def test_saved_graph_round_trips_canvas_presentation(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GLITCHLAB_WORKSPACE", str(tmp_path))
    graph = {
        "name": "Wire presentation",
        "nodes": [
            {"id": "a", "kind": "text_input", "config": {"text": "a"}},
            {"id": "b", "kind": "text_input", "config": {"text": "b"}},
            {"id": "collect", "kind": "collect", "config": {}},
        ],
        "edges": [
            {
                "id": "edge-a",
                "source": "a",
                "source_port": "text",
                "target": "collect",
                "target_port": "item",
            },
            {
                "id": "edge-b",
                "source": "b",
                "source_port": "text",
                "target": "collect",
                "target_port": "item",
            },
        ],
        "presentation": {
            "edge_routing": "bezier",
            "wires": [
                {"edge_id": "edge-a", "color": "rose"},
                {"edge_id": "edge-b", "color": "cyan"},
            ],
            "wire_bundles": [
                {
                    "id": "bundle-a",
                    "edge_ids": ["edge-a", "edge-b"],
                    "ties": [{"x": 120, "y": 80}, {"x": 260, "y": 140}],
                },
                {
                    "id": "bundle-b",
                    "edge_ids": ["edge-a", "edge-b"],
                    "ties": [{"x": 320, "y": 60}, {"x": 420, "y": 60}],
                },
            ],
            "notes": [
                {
                    "id": "note-a",
                    "text": "  Keep exact spacing.  ",
                    "color": "amber",
                    "position": {"x": 40, "y": 360},
                    "width": 280,
                    "height": 160,
                }
            ],
        },
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        created = await client.post("/api/graphs", json={"graph": graph})
        graph_id = created.json()["graph"]["id"]
        loaded = await client.get(f"/api/graphs/{graph_id}")

    presentation = loaded.json()["graph"]["graph"]["presentation"]
    assert presentation["edge_routing"] == "bezier"
    assert presentation["wires"] == [
        {"edge_id": "edge-a", "color": "rose"},
        {"edge_id": "edge-b", "color": "cyan"},
    ]
    assert presentation["wire_bundles"] == [
        {
            "id": "bundle-a",
            "edge_ids": ["edge-a", "edge-b"],
            "ties": [{"x": 120.0, "y": 80.0}, {"x": 260.0, "y": 140.0}],
        },
        {
            "id": "bundle-b",
            "edge_ids": ["edge-a", "edge-b"],
            "ties": [{"x": 320.0, "y": 60.0}, {"x": 420.0, "y": 60.0}],
        },
    ]
    assert presentation["notes"] == [
        {
            "id": "note-a",
            "text": "  Keep exact spacing.  ",
            "color": "amber",
            "position": {"x": 40.0, "y": 360.0},
            "width": 280.0,
            "height": 160.0,
        }
    ]


@pytest.mark.asyncio
async def test_checked_in_graph_templates_are_read_only(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GLITCHLAB_WORKSPACE", str(tmp_path))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        listed = await client.get("/api/graph-templates")
        loaded = await client.get("/api/graph-templates/openrouter-huggingface")
        worksheet = await client.get("/api/graph-templates/phased-math-worksheet")
        traversal = await client.get("/api/graph-templates/..%2Fpyproject")

    assert listed.status_code == 200
    assert {item["id"] for item in listed.json()["templates"]} == {
        "lexical-ambiguity-patching",
        "openrouter-huggingface",
        "phased-math-worksheet",
        "prompt-corruption-ab",
        "steering-a-word-meaning",
        "two-edits-one-word",
        "two-model-synthesis",
    }
    assert loaded.status_code == 200
    assert loaded.json()["template"]["graph"]["name"] == ("Hugging Face prompts through OpenRouter")
    assert loaded.json()["template"]["graph"]["nodes"]
    assert worksheet.status_code == 200
    worksheet_payload = worksheet.json()
    fold = next(
        definition
        for definition in worksheet_payload["definitions"]
        if definition["kind"].startswith("fold:")
    )
    assert fold["workflow_persisted"] is False
    assert fold["workflow_snapshot"]["name"] == "Generate one worksheet question"
    assert traversal.status_code == 404
    assert not (tmp_path / ".glitchlab" / "graphs").exists()


@pytest.mark.asyncio
async def test_saved_workflow_appears_in_catalog(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GLITCHLAB_WORKSPACE", str(tmp_path))
    payload = {
        "name": "Reusable preview",
        "description": "Expose a value through a saved graph.",
        "graph": {
            "name": "Reusable preview",
            "nodes": [
                {
                    "id": "preview",
                    "kind": "preview",
                    "config": {},
                    "position": {"x": 0, "y": 0},
                }
            ],
            "edges": [],
        },
        "inputs": [
            {
                "name": "value",
                "label": "Value",
                "type": "any",
                "required": True,
                "multiple": False,
                "fold_role": "item",
                "node_id": "preview",
                "node_port": "value",
            }
        ],
        "outputs": [
            {
                "name": "value",
                "label": "Value",
                "type": "any",
                "fold_role": "step",
                "node_id": "preview",
                "node_port": "value",
            }
        ],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        saved = await client.post("/api/workflows", json=payload)
        catalog = await client.get("/api/catalog")

    assert saved.status_code == 201
    definitions = saved.json()["definitions"]
    assert len(definitions) == 2
    definition = next(item for item in definitions if item["kind"].startswith("workflow:"))
    fold = next(item for item in definitions if item["kind"].startswith("fold:"))
    assert definition["kind"].endswith(":v1")
    assert definition["workflow_snapshot"]["digest"] == saved.json()["workflow"]["digest"]
    assert definition["workflow_persisted"] is True
    assert definition["inputs"][0]["type"] == "any"
    assert [port["name"] for port in fold["inputs"]] == [
        "fold:initial",
        "fold:items",
    ]
    assert {field["name"] for field in fold["fields"]} == {
        "reducer",
        "separator",
        "max_iterations",
    }
    assert any(item["kind"] == definition["kind"] for item in catalog.json()["nodes"])
    assert any(item["kind"] == fold["kind"] for item in catalog.json()["nodes"])


@pytest.mark.asyncio
async def test_two_source_nodes_save_as_a_zero_input_workflow(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GLITCHLAB_WORKSPACE", str(tmp_path))
    payload = {
        "name": "Local Vintage Talkie",
        "description": "Bundle an endpoint and model reference.",
        "graph": {
            "name": "Local Vintage Talkie",
            "nodes": [
                {
                    "id": "endpoint",
                    "kind": "endpoint",
                    "title": "Local completion API",
                    "config": {
                        "base_url": "http://127.0.0.1:8790/v1",
                        "api_key_env": "",
                        "timeout_seconds": 120,
                    },
                    "position": {"x": 0, "y": 0},
                },
                {
                    "id": "model",
                    "kind": "model",
                    "title": "Vintage Talkie",
                    "config": {"model_id": "talkie-1930-13b-base"},
                    "position": {"x": 280, "y": 0},
                },
            ],
            "edges": [],
        },
        "inputs": [],
        "outputs": [
            {
                "name": "endpoint",
                "label": "Local completion API · Endpoint",
                "type": "endpoint",
                "node_id": "endpoint",
                "node_port": "endpoint",
            },
            {
                "name": "model",
                "label": "Vintage Talkie · Model",
                "type": "model",
                "node_id": "model",
                "node_port": "model",
            },
        ],
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post("/api/workflows", json=payload)
        saved = response.json()
        workflow_id = saved["workflow"]["id"]
        loaded = await client.get(f"/api/workflows/{workflow_id}/versions/1")
        edited_payload = {
            **payload,
            "name": "Vintage Talkie renamed",
            "description": "Edited in its own graph tab.",
            "outputs": [
                {
                    **payload["outputs"][0],
                    "label": "Completion API",
                },
                {
                    **payload["outputs"][1],
                    "label": "Talkie model",
                },
            ],
        }
        updated = await client.post(
            f"/api/workflows/{workflow_id}/versions",
            json=edited_payload,
        )
        deleted = await client.delete(f"/api/workflows/{workflow_id}")
        remaining = await client.get("/api/workflows")

    assert response.status_code == 201
    definition = saved["definitions"][0]
    assert definition["inputs"] == []
    assert [output["type"] for output in definition["outputs"]] == [
        "endpoint",
        "model",
    ]
    assert [output["label"] for output in definition["outputs"]] == [
        "Endpoint",
        "Model",
    ]
    assert loaded.status_code == 200
    assert loaded.json()["workflow"]["graph"]["nodes"][0]["title"] == "Local completion API"
    assert updated.status_code == 201
    assert updated.json()["workflow"]["id"] == workflow_id
    assert updated.json()["workflow"]["version"] == 2
    assert updated.json()["workflow"]["name"] == "Vintage Talkie renamed"
    assert [output["label"] for output in updated.json()["definitions"][0]["outputs"]] == [
        "Completion API",
        "Talkie model",
    ]
    assert deleted.status_code == 200
    assert deleted.json()["deleted"]["versions"] == 2
    assert remaining.json()["workflows"] == []
    trashed = list((tmp_path / ".glitchlab" / "workflows" / ".trash").glob("*/v*.json"))
    assert len(trashed) == 2


async def test_a_graph_file_comes_back_checked_and_unsaved(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GLITCHLAB_WORKSPACE", str(tmp_path))
    graph = json.loads((EXAMPLES / "two-edits-one-word.json").read_text(encoding="utf-8"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
    ) as client:

        async def read(content):
            return await client.post("/api/graph-files", json={"content": content})

        bare, wrapped = await read(graph), await read({"graph": graph, "revision": 3})
        broken = await read({"name": "x", "nodes": [{"id": "a"}], "edges": []})
        unknown = await read(
            {"name": "x", "nodes": [{**graph["nodes"][0], "kind": "teleporter"}], "edges": []}
        )
        saved = await client.get("/api/graphs")

    assert bare.status_code == 200
    assert bare.json()["graph"]["nodes"] == wrapped.json()["graph"]["nodes"]
    assert [node["config"] for node in bare.json()["graph"]["nodes"]] == [
        node["config"] for node in graph["nodes"]
    ]
    assert {"activation_site", "experiment"} <= {
        item["kind"] for item in bare.json()["definitions"]
    }
    assert broken.status_code == unknown.status_code == 422
    assert "not a graph file" in broken.json()["detail"]["message"]
    assert "teleporter" in unknown.json()["detail"]["message"]
    assert saved.json()["graphs"] == []
