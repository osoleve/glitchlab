from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from glitchlab.engine import GraphEngine
from glitchlab.models import GraphEdge, GraphNode, GraphRunFailure, GraphSpec

REPOSITORY = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def default_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "WORKSPACE",
        "STATE_DIR",
        "CACHE_DIR",
        "ALLOW_ABSOLUTE_PATHS",
        "GLITCHLINGS_PATH",
    ):
        monkeypatch.delenv(f"GLITCHLAB_{name}", raising=False)


async def write(path: str, workspace: Path) -> str | None:
    """Run one Write file node and return its error, if any."""

    graph = GraphSpec(
        nodes=[
            GraphNode(id="text", kind="text_input", config={"text": "written by a graph"}),
            GraphNode(
                id="write",
                kind="write_file",
                config={"path": path, "format": "text", "overwrite": True},
            ),
        ],
        edges=[
            GraphEdge(
                id="edge",
                source="text",
                source_port="text",
                target="write",
                target_port="value",
            )
        ],
    )
    try:
        await GraphEngine(workspace=workspace).run(graph)
    except GraphRunFailure as exc:
        return str(exc)
    return None


@pytest.mark.parametrize(
    "template",
    [
        "{name}.py",
        "{name}.toml",
        "glitchlab/{name}.py",
        "web/{name}.ts",
        "examples/{name}.json",
        "scripts/{name}.py",
        "runs/../glitchlab/{name}.py",
        "{name}/__init__.py",
    ],
)
async def test_graph_cannot_write_into_the_app(template: str) -> None:
    # A new name each time, so a failure here cannot damage the checkout.
    path = template.format(name=f"output_path_test_{uuid.uuid4().hex}")
    target = (REPOSITORY / path).resolve()
    try:
        error = await write(path, REPOSITORY)
        assert not target.exists()
    finally:
        target.unlink(missing_ok=True)
        if target.name == "__init__.py" and target.parent.is_dir():
            target.parent.rmdir()

    assert error is not None
    assert "cannot change Glitchlab's own folder" in error


async def test_app_stays_protected_from_a_wider_workspace() -> None:
    name = f"output_path_test_{uuid.uuid4().hex}.py"
    target = REPOSITORY / "glitchlab" / name
    try:
        error = await write(f"{REPOSITORY.name}/glitchlab/{name}", REPOSITORY.parent)
        assert not target.exists()
    finally:
        target.unlink(missing_ok=True)

    assert error is not None


async def test_runs_folder_in_the_app_still_works() -> None:
    folder = REPOSITORY / "runs" / f"output_path_test_{uuid.uuid4().hex}"
    target = folder / "result.txt"
    try:
        assert await write(str(target.relative_to(REPOSITORY)), REPOSITORY) is None
        assert target.read_text(encoding="utf-8") == "written by a graph"
    finally:
        target.unlink(missing_ok=True)
        if folder.is_dir():
            folder.rmdir()


@pytest.mark.parametrize("path", ["result.txt", "runs/result.txt", "notes/a.b/result.py"])
async def test_ordinary_workspace_files_can_be_replaced(path: str, tmp_path: Path) -> None:
    workspace = tmp_path / ".hidden-parent" / "workspace"

    assert await write(path, workspace) is None
    assert await write(path, workspace) is None
    assert (workspace / path).read_text(encoding="utf-8") == "written by a graph"


@pytest.mark.parametrize(
    "path", [".git/hooks/pre-commit", ".profile", "notes/.config/a.json", ".glitchlab/a.json"]
)
async def test_graph_cannot_write_hidden_files(path: str, tmp_path: Path) -> None:
    error = await write(path, tmp_path)

    assert error is not None
    assert "hidden files or folders" in error
    assert not (tmp_path / path).exists()


async def test_moved_state_cache_and_packages_are_protected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "checkout" / "src" / "glitchlings").mkdir(parents=True)
    monkeypatch.setenv("GLITCHLAB_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("GLITCHLAB_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("GLITCHLAB_GLITCHLINGS_PATH", str(tmp_path / "checkout"))
    monkeypatch.setattr("sys.prefix", str(tmp_path / "environment"))

    for path in (
        "state/graphs/a.json",
        "state/workflows/a/v1.json",
        "cache/completions/a.json",
        "checkout/src/glitchlings/a.py",
        "environment/lib/a.py",
    ):
        error = await write(path, tmp_path)
        assert error is not None
        assert "cannot change installed packages, saved graphs" in error
        assert not (tmp_path / path).exists()


async def test_links_cannot_lead_out_of_the_workspace_or_into_the_app(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    name = f"output_path_test_{uuid.uuid4().hex}.py"
    try:
        (workspace / "elsewhere").symlink_to(outside, target_is_directory=True)
        (workspace / "app").symlink_to(REPOSITORY / "glitchlab", target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")

    try:
        assert await write(f"elsewhere/{name}", workspace) is not None
        assert await write(f"app/{name}", workspace) is not None
        assert not (outside / name).exists()
        assert not (REPOSITORY / "glitchlab" / name).exists()
    finally:
        (REPOSITORY / "glitchlab" / name).unlink(missing_ok=True)


async def test_absolute_path_override_does_not_open_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GLITCHLAB_ALLOW_ABSOLUTE_PATHS", "1")
    target = REPOSITORY / "glitchlab" / f"output_path_test_{uuid.uuid4().hex}.py"
    try:
        assert await write(str(target), tmp_path / "workspace") is not None
        assert not target.exists()
    finally:
        target.unlink(missing_ok=True)
    assert await write(str(tmp_path / "other" / "result.txt"), tmp_path / "workspace") is None
