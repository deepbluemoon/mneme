"""Project metadata shared by hooks and transcript imports."""
from pathlib import Path


def project_name(cwd: str) -> str | None:
    try:
        path = Path(cwd).expanduser()
        home = Path.home()
        if path == home:
            return None
    except (OSError, RuntimeError):
        return None

    parts = path.parts
    if ".worktrees" in parts:
        path = Path(*parts[:parts.index(".worktrees")])
    if path.is_absolute():
        for directory in (path, *path.parents):
            if directory == home:
                break
            try:
                if (directory / ".git").exists():
                    return directory.name or None
            except (OSError, ValueError):
                continue
    # shortcut: deleted checkout paths fall back to the folder name until repo metadata is stored in transcripts.
    return path.name or None


def project_metadata(cwd: object) -> dict[str, str]:
    if not isinstance(cwd, str) or not cwd:
        return {}
    fields = {"cwd": cwd}
    if name := project_name(cwd):
        fields["project"] = name
    return fields
