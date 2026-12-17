"""Local tool discovery uses filesystem metadata only."""
import os
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from stat import S_ISREG
from typing import Literal

from .importer import _files, import_transcripts, transcript_root


@dataclass(frozen=True)
class Detection:
    found: bool = False
    sources: int = 0
    note: str | None = None


@dataclass(frozen=True)
class Adapter:
    name: str
    detect: Callable[[], Detection]
    live: Literal["hook", "incremental", "record"] | None
    import_history: Callable[..., dict] | None = None


def _transcripts(channel: str) -> Detection:
    root = transcript_root(channel)
    paths = [path for path, _ in _files(root, channel)]
    if channel == "codex":
        history = root.parent / "thread_history_1.sqlite"
        if not history.is_symlink():
            paths.append(history)
    count = 0
    for path in paths:
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        count += S_ISREG(info.st_mode) and info.st_size > 0
    return Detection(root.is_dir() or count > 0, count)


def _paths(*patterns: str) -> Detection:
    count = sum(1 for pattern in patterns for path in Path.home().glob(pattern) if path.is_dir())
    return Detection(count > 0, count)


def _antigravity_ide() -> Detection:
    home = Path.home()
    user = home / "Library/Application Support/Antigravity/User"
    gemini = Path(os.getenv("GEMINI_HOME") or home / ".gemini").expanduser()
    ide = gemini / "antigravity"
    count = ((user / "globalStorage/state.vscdb").is_file()
             + sum(1 for path in ide.glob("conversations/*.pb") if path.is_file()))
    found = count > 0 or user.is_dir() or ide.is_dir() or (home / ".antigravity").is_dir()
    note = "기록 형식 미지원, 지금부터 record/MCP" if count else None
    return Detection(found, count, note)


ADAPTERS = (
    Adapter("claude-code", partial(_transcripts, "claude-code"), "hook",
            partial(import_transcripts, "claude-code")),
    Adapter("codex", partial(_transcripts, "codex"), "hook", partial(import_transcripts, "codex")),
    Adapter("agy", partial(_transcripts, "agy"), "incremental", partial(import_transcripts, "agy")),
    Adapter("copilot-cli", partial(_transcripts, "copilot-cli"), "incremental",
            partial(import_transcripts, "copilot-cli")),
    Adapter("cursor", partial(_transcripts, "cursor"), "hook", partial(import_transcripts, "cursor")),
    Adapter("vscode-chat", partial(_transcripts, "vscode-chat"), "incremental",
            partial(import_transcripts, "vscode-chat")),
    Adapter("antigravity-ide", _antigravity_ide, "record"),
    Adapter("ollama", lambda: Detection(_paths(".ollama").found), "record"),
    Adapter("chatgpt-desktop", Detection, None),
    Adapter("claude-desktop", Detection, None),
)
