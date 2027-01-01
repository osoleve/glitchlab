"""Where file nodes may write, so a graph cannot change what Glitchlab runs or trusts."""

from __future__ import annotations

import sys
from pathlib import Path

from .config import state_directory
from .glitchlings_adapter import glitchlings_source_path

APP_ROOT = Path(__file__).resolve().parents[1]
APP_OUTPUTS = APP_ROOT / "runs"


def _is_within(path: Path, root: Path) -> bool:
    """Compare real folders, because names can differ only by case on some systems."""

    if path.is_relative_to(root):
        return True
    return root.exists() and any(
        folder.exists() and folder.samefile(root) for folder in (path, *path.parents)
    )


def check_output_path(path: Path, *, workspace: Path, cache_dir: Path) -> None:
    """Refuse a resolved path that belongs to Glitchlab, its data, or hidden settings."""

    if _is_within(path, APP_ROOT) and not _is_within(path, APP_OUTPUTS):
        raise ValueError(
            "Write file nodes cannot change Glitchlab's own folder, except for "
            f"{APP_OUTPUTS}. Use a path in there, such as runs/output.jsonl, or set "
            "GLITCHLAB_WORKSPACE to another folder."
        )

    state = state_directory(workspace)
    protected = [
        Path(sys.prefix),
        state / "graphs",
        state / "workflows",
        state / "experiments",
        cache_dir,
    ]
    glitchlings_source = glitchlings_source_path()
    if glitchlings_source is not None:
        protected.append(glitchlings_source)
    if any(_is_within(path, folder) for folder in protected):
        raise ValueError(
            "Write file nodes cannot change installed packages, saved graphs, saved "
            "workflows, experiment records or cached completions. Use a path in another folder."
        )

    # Only the part a graph chooses counts: the workspace may itself sit in a hidden folder.
    chosen = path.relative_to(workspace) if path.is_relative_to(workspace) else path
    if any(part.startswith(".") for part in chosen.parts):
        raise ValueError(
            "Write file nodes cannot write to hidden files or folders, because other "
            "programs keep their settings there. Use a name without a leading dot."
        )
