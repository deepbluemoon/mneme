"""Project metadata shared by hooks and transcript imports."""
import re
from pathlib import Path


def project_name(cwd: str) -> str | None:
    try:
        path = Path(cwd).expanduser()
        home = Path.home()
    except (OSError, RuntimeError):
        return None

    parts = path.parts
    index = next((i for i, part in enumerate(parts)
                  if part == ".worktrees" or parts[i:i + 2] == (".claude", "worktrees")), len(parts))
    if index < len(parts):
        path = Path(*parts[:index])
    if path == home:
        return None
    if path.is_absolute():
        for directory in (path, *path.parents):
            if directory == home:
                break
            try:
                if (directory / ".git").exists():
                    return directory.name or None
            except (OSError, ValueError):
                continue
    desktop = home / "Documents" / "Codex"
    if path.is_relative_to(desktop):
        relative = path.relative_to(desktop).parts
        if len(relative) >= 2 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", relative[0]):
            return None  # Codex Desktop's default conversation directory is named after the conversation.
    # shortcut: deleted checkout paths fall back to the folder name until repo metadata is stored in transcripts.
    return path.name or None


def project_metadata(cwd: object) -> dict[str, str]:
    if not isinstance(cwd, str) or not cwd:
        return {}
    fields = {"cwd": cwd}
    if name := project_name(cwd):
        fields["project"] = name
    return fields
