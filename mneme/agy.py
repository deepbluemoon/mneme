"""agy(Antigravity CLI) 기록 가져오기 (D29 에이전트별 어댑터).

전체 transcript를 우선한다. Transcript가 없는 대화는 기존 history 경로로 읽는다.
"""
import json
import os
import sqlite3
import uuid
import warnings
from datetime import timedelta
from pathlib import Path

from .importer import UNIX_EPOCH, _envelope, _files, _original_time
from .injected import CODEX_INJECTED
from .local_transcripts import _jsonl, _version
from .sqlite_snapshot import sqlite_snapshot

MAX_CONTENT = 65536  # envelope content 상한(바이트). 넘는 복원본은 버리고 history 글을 쓴다


def agy_root() -> Path:
    return Path(os.getenv("GEMINI_HOME") or Path.home() / ".gemini").expanduser() / "antigravity-cli"


def _offsets(raw, size: int) -> list[int]:
    """`[[단계, 바이트 위치], ...]`을 검증해 위치 목록을 낸다. 형식·범위·순서가 틀리면 ValueError."""
    pairs = json.loads(raw)
    if not isinstance(pairs, list) or not pairs:
        raise ValueError("invalid offsets")
    starts = []
    for pair in pairs:
        if (not isinstance(pair, list) or len(pair) != 2
                or not all(isinstance(v, int) and not isinstance(v, bool) for v in pair)):
            raise ValueError("invalid offset pair")
        if not 0 <= pair[1] < size or (starts and pair[1] <= starts[-1]):
            raise ValueError("offset out of range or order")
        starts.append(pair[1])
    return starts


def _chunk(offsets, body) -> list[str]:
    data = body.encode() if isinstance(body, str) else b""
    try:
        starts = _offsets(offsets, len(data)) + [len(data)]
    except (ValueError, TypeError, RecursionError):
        return []
    try:
        # shortcut: 단계 사이 구분자를 줄바꿈 하나로 가정한다. 실데이터 구분자가 다르면 여기서 바꾼다.
        return [data[a:b].decode().removesuffix("\n") for a, b in zip(starts, starts[1:])]
    except UnicodeDecodeError:
        return []  # UTF-8 경계가 하나라도 어긋나면 그 조각 전체를 후보에서 뺀다


def _steps(path: Path) -> dict[str, list[str]]:
    """conversation_id → 사용자 단계 글 목록(조각·단계 순서). 원본 폴더에 쓰지 않도록 사본을 연다."""
    if not path.is_file() or path.is_symlink():
        return {}
    steps: dict[str, list[str]] = {}
    with sqlite_snapshot(path) as db:
        rows = db.execute("SELECT conversation_id, user_step_byte_offsets, user_body FROM conversations_fts"
                          " ORDER BY conversation_id, CAST(chunk_index AS INTEGER)").fetchall()
    for cid, offsets, body in rows:
        steps.setdefault(cid, []).extend(_chunk(offsets, body))
    return steps


def _restore(text: str, steps: list[str], start: int) -> tuple[str, int]:
    """확실할 때만 복원한다: 같은 글인 단계가 없고, 잘림 표시 앞부분과 맞는 단계가 하나뿐일 때."""
    candidates = range(start, len(steps))
    if (exact := next((i for i in candidates if steps[i] == text), None)) is not None:
        return text, exact + 1  # 원문 그대로 있는 글은 바꾸지 않는다
    marker = next((m for m in ("...", "…") if text.endswith(m)), None)
    head = text.removesuffix(marker) if marker else ""
    matches = [i for i in candidates if steps[i].startswith(head)] if head.strip() else []
    if len(matches) != 1 or len(steps[matches[0]].encode()) > MAX_CONTENT:
        return text, start
    return steps[matches[0]], matches[0] + 1


def _history(path, transcript_sessions, stats):
    history = []
    workspaces = {}
    stats["files"] += 1
    for _, entry in _jsonl(path, stats):
        if "version" in entry and (type(entry["version"]) is not int or entry["version"] != 1):
            warnings.warn("agy: unsupported history version; skipped a row", stacklevel=2)
            stats["unrecognized"] += 1
            continue
        raw_cid, workspace = entry.get("conversationId"), entry.get("workspace")
        cid = raw_cid if isinstance(raw_cid, str) and raw_cid else None
        if cid in transcript_sessions:
            if isinstance(workspace, str) and workspace:
                workspaces.setdefault(cid, workspace)
            stats["recognized"] += 1
            continue
        text, stamp = entry.get("display"), entry.get("timestamp")
        recognized = entry.get("type") == "slash_command" or isinstance(text, str)
        stats["recognized" if recognized else "unrecognized"] += 1
        if (entry.get("type") == "slash_command" or not isinstance(text, str) or not text.strip()
                or text.lstrip().startswith(CODEX_INJECTED)):
            stats["skipped"] += 1
            continue
        if type(stamp) is not int:
            stats["errors"] += 1
            continue
        try:
            created = UNIX_EPOCH + timedelta(milliseconds=stamp)
            origin = _legacy_origin(raw_cid, stamp, workspace, text)
            history.append((cid, created, workspace, text, origin))
        except (ValueError, OverflowError, RecursionError):
            stats["errors"] += 1
    return history, workspaces


def _legacy_origin(cid, stamp, workspace, text):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(["agy", cid, stamp, workspace, text])))


def _read_transcript(path, stats):
    stats["files"] += 1
    turns = []
    for _, event in _jsonl(path, stats, allow_null=True):
        if "version" in event:
            _version(event["version"], 1)
        kind = event.get("type")
        stats["recognized" if isinstance(kind, str) else "unrecognized"] += 1
        if kind != "USER_INPUT":
            continue
        text = event.get("content")
        if not isinstance(text, str):
            stats["skipped"] += 1
            continue
        _, opened, body = text.partition("<USER_REQUEST>")
        if opened:
            body, closed, _ = body.partition("</USER_REQUEST>")
            text = body.removeprefix("\n")
            if closed:
                text = text.removesuffix("\n")
        if not text.strip() or text.lstrip().startswith(CODEX_INJECTED):
            stats["skipped"] += 1
            continue
        try:
            stamp = event.get("created_at")
            created = _original_time(stamp)
            turns.append((created, stamp, text))
        except (ValueError, OverflowError):
            stats["errors"] += 1
    return turns


def prompts(root: Path, stats: dict):
    paths = [path for path, _ in _files(root, "agy")]
    transcript_sessions = {path.parents[2].name for path in paths if path.name != "history.jsonl"}
    history, workspaces = [], {}
    for path in paths:
        if path.name == "history.jsonl":
            try:
                history, workspaces = _history(path, transcript_sessions, stats)
            except OSError:
                stats["errors"] += 1
            continue
        cid = path.parents[2].name
        try:
            turns = _read_transcript(path, stats)
        except ValueError:
            stats["unrecognized"] += 1
            warnings.warn("agy: unsupported transcript version; skipped a session", stacklevel=2)
            continue
        except OSError:
            stats["errors"] += 1
            continue
        for created, stamp, text in turns:
            stats["prompts"] += 1
            try:
                original = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(["agy-transcript", cid, stamp, text])))
                prompt = (text, cid, original, workspaces.get(cid))
                yield _envelope("agy", prompt, 0, created, "unknown", {"name": "agy"}), created
            except (ValueError, OverflowError, RecursionError):
                stats["errors"] += 1

    if not history:
        return
    try:
        steps = _steps(root / "conversation_summaries.db")
    except TimeoutError:
        warnings.warn("conversation_summaries.db kept changing; using history text", stacklevel=2)
        steps = {}
    except (OSError, sqlite3.Error):
        warnings.warn("Cannot read conversation_summaries.db; using history text", stacklevel=2)
        steps = {}
    positions = {}
    for cid, created, workspace, text, origin in history:
        stats["prompts"] += 1
        content = text
        if cid in steps:
            content, positions[cid] = _restore(text, steps[cid], positions.get(cid, 0))
        session = cid or f"{created.astimezone().date().isoformat()}:{workspace if isinstance(workspace, str) else ''}"
        try:
            yield _envelope("agy", (content, session, origin, workspace), 0, created,
                            "unknown", {"name": "agy"}), created
        except (ValueError, OverflowError, RecursionError):
            stats["errors"] += 1
