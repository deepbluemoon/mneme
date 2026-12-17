"""Import prompt records from local chat session files."""
import sqlite3
import warnings
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .capture import capture_skipped, record
from .envelope import json_object, validate
from .importer import UNIX_EPOCH, _envelope, _files, _original_time
from .injected import CODEX_INJECTED
from .sqlite_snapshot import sqlite_snapshot


def _fields(value):
    return value if isinstance(value, dict) else {}


def _version(value, expected):
    if type(value) is not int or value != expected:
        raise ValueError("unsupported version")


def _jsonl(path, stats, *, allow_null=False):
    with path.open("rb") as stream:
        for line, raw in enumerate(stream, 1):
            if not raw.endswith(b"\n"):
                stats["skipped"] += 1
                break
            if not raw.strip() or (allow_null and raw.strip() == b"null"):
                continue
            try:
                yield line, json_object(raw)
            except (ValueError, RecursionError):
                stats["errors"] += 1
                stats["unrecognized"] += 1


def _copilot(path, stats):
    events = _jsonl(path, stats)
    first = next(events, None)
    if first is None:
        return
    start = first[1]
    if start.get("type") != "session.start":
        raise ValueError("missing session start")
    data = _fields(start.get("data"))
    _version(data.get("version"), 1)
    stats["recognized"] += 1
    cwd = _fields(data.get("context")).get("cwd")
    for line, event in events:
        kind = event.get("type")
        stats["recognized" if isinstance(kind, str) else "unrecognized"] += 1
        if kind == "user.message":
            yield (_fields(event.get("data")).get("content"), path.parent.name,
                   event.get("id"), cwd), line, event.get("timestamp"), None


def _file_uri(value):
    try:
        if isinstance(value, str):
            uri = urlsplit(value)
            if uri.scheme == "file" and uri.netloc in ("", "localhost") and uri.path.startswith("/"):
                return unquote(uri.path)
    except ValueError:
        pass
    return None


def _workspace(path):
    if path.is_symlink():
        return None
    try:
        return _file_uri(json_object(path.read_bytes()).get("folder"))
    except (OSError, ValueError, RecursionError):
        pass
    return None


def _child(parent, key):
    if isinstance(parent, list) and type(key) is int and 0 <= key < len(parent):
        return parent[key]
    if isinstance(parent, dict) and isinstance(key, str):
        return parent[key]
    raise ValueError("invalid operation path")


def _apply(document, operation):
    # VS Code ObjectMutationLog uses set (1), push/splice (2), and delete (3).
    kind, keys = operation.get("kind"), operation.get("k")
    if type(kind) is not int or kind not in (1, 2, 3) or not isinstance(keys, list) or not keys:
        raise ValueError("unsupported log operation")
    value = operation.get("v")
    target = document
    for key in keys[:-1]:
        target = _child(target, key)
    key = keys[-1]
    if kind == 2:
        if isinstance(target, dict) and isinstance(key, str):
            if target.get(key) is None:
                target[key] = []
        items = _child(target, key)
        added = operation.get("v", [])
        if not isinstance(items, list) or not isinstance(added, list):
            raise ValueError("invalid array operation")
        index = operation.get("i", len(items))
        if type(index) is not int or not 0 <= index <= len(items):
            raise ValueError("invalid array index")
        items[index:] = added
    elif isinstance(target, dict) and isinstance(key, str):
        if kind == 3:
            target.pop(key, None)
        else:
            target[key] = value
    else:
        _child(target, key)
        target[key] = None if kind == 3 else value


def _vscode_document(path, stats):
    if path.suffix == ".json":
        return json_object(path.read_bytes())
    errors = stats["errors"]
    entries = _jsonl(path, stats)
    first = next(entries, None)
    if first is None and errors == stats["errors"]:
        return None
    initial = first[1] if first else {}
    if type(initial.get("kind")) is not int or initial["kind"] != 0 or not isinstance(initial.get("v"), dict):
        raise ValueError("missing initial log entry")
    document = initial["v"]
    _version(document.get("version"), 3)
    for _, operation in entries:
        _apply(document, operation)
    if stats["errors"] != errors:
        raise ValueError("invalid log entry")
    return document


def _vscode(path, stats):
    document = _vscode_document(path, stats)
    if document is None:
        return
    _version(document.get("version"), 3)
    requests = document.get("requests")
    if not isinstance(requests, list):
        raise ValueError("missing requests")
    stats["recognized"] += 1
    session = document.get("sessionId") or path.stem
    cwd = _workspace(path.parents[1] / "workspace.json") if path.parent.name == "chatSessions" else None
    for index, request in enumerate(requests, 1):
        if isinstance(request, dict):
            yield (_fields(request.get("message")).get("text"), session,
                   request.get("requestId"), cwd), index, request.get("timestamp"), None


def _cursor(path, stats):
    with sqlite_snapshot(path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(cursorDiskKV)")}
        if not {"key", "value"} <= columns:
            raise ValueError("unsupported Cursor storage")
        header_columns = {row[1] for row in db.execute("PRAGMA table_info(composerHeaders)")}
        headers = dict(db.execute("SELECT composerId, workspaceId FROM composerHeaders")) if {
            "composerId", "workspaceId",
        } <= header_columns else {}
        composers = {}
        for key, raw in db.execute("SELECT key, value FROM cursorDiskKV WHERE key GLOB 'bubbleId:*'"):
            try:
                _, session, bubble = key.split(":", 2)
                entry = json_object(raw)
                if not session or not bubble:
                    raise ValueError("invalid Cursor bubble")
            except (ValueError, TypeError, AttributeError, RecursionError):
                stats["unrecognized"] += 1
                stats["errors"] += 1
                continue
            kind = entry.get("type")
            if type(kind) is not int or kind not in (1, 2):
                stats["unrecognized"] += 1
                stats["skipped"] += 1
                continue
            if kind == 2:
                stats["recognized"] += 1
                continue
            if session not in composers:
                row = db.execute("SELECT value FROM cursorDiskKV WHERE key = ?",
                                 ("composerData:" + session,)).fetchone()
                try:
                    meta = json_object(row[0]) if row else {}
                except (ValueError, TypeError, RecursionError):
                    meta = {}
                    stats["errors"] += 1
                workspace = _fields(meta.get("workspaceIdentifier"))
                workspace_id = headers.get(session) or workspace.get("id")
                cwd = _file_uri(workspace.get("uri"))
                if not cwd and isinstance(workspace_id, str) and workspace_id not in ("", ".", ".."):
                    if Path(workspace_id).name == workspace_id:
                        folder = path.parents[1] / "workspaceStorage"
                        if not folder.is_symlink() and not (folder / workspace_id).is_symlink():
                            cwd = _workspace(folder / workspace_id / "workspace.json")
                composers[session] = meta.get("createdAt"), cwd
            stamp, cwd = composers[session]
            uris = entry.get("workspaceUris")
            if isinstance(uris, list) and len(uris) == 1:
                cwd = _file_uri(uris[0]) or cwd
            directory = entry.get("workspaceProjectDir")
            if isinstance(directory, str) and Path(directory).is_absolute():
                cwd = directory
            timestamp = entry.get("createdAt")
            if timestamp is None and stamp is None:
                stats["unrecognized"] += 1
                stats["skipped"] += 1
                continue
            stats["recognized"] += 1
            timestamp_source = "cursor_composer" if timestamp is None else None
            yield (entry.get("text"), session, bubble, cwd), 0, stamp if timestamp is None else timestamp, timestamp_source


def _prompts(root, channel, stats):
    if channel == "agy":
        from .agy import prompts
        yield from prompts(root, stats)
        return
    for path, _ in _files(root, channel):
        stats["files"] += 1
        read = _copilot if channel == "copilot-cli" else _vscode
        if path.name == "state.vscdb":
            read = _cursor
        try:
            for prompt, line, timestamp, timestamp_source in read(path, stats):
                text = prompt[0]
                if not isinstance(text, str) or not text.strip() or text.lstrip().startswith(CODEX_INJECTED):
                    stats["skipped"] += 1
                    continue
                stats["prompts"] += 1
                try:
                    if type(timestamp) is int and read in (_vscode, _cursor):
                        created = UNIX_EPOCH + timedelta(milliseconds=timestamp)
                    elif read is _vscode:
                        raise ValueError("invalid timestamp")
                    else:
                        created = _original_time(timestamp)
                    envelope = _envelope(channel, prompt, line, created, "unknown", {"name": channel})
                    if timestamp_source:
                        envelope["meta_json"]["timestamp_source"] = timestamp_source
                    yield envelope, created
                except (ValueError, OverflowError, RecursionError):
                    stats["errors"] += 1
        except TimeoutError:
            stats["errors"] += 1
            if read is _cursor:
                warnings.warn("cursor: state.vscdb kept changing; skipped", stacklevel=2)
        except (ValueError, KeyError, RecursionError):
            stats["unrecognized"] += 1
            if channel != "cursor":
                warnings.warn(f"{channel}: unsupported transcript format or version; skipped a session", stacklevel=2)
        except (OSError, sqlite3.Error):
            stats["errors"] += 1


def import_local(root, args, stats, seen, latest):
    for envelope, created in _prompts(root, args.channel, stats):
        if created > latest or (args.since and created.astimezone().date() < args.since):
            stats["skipped"] += 1
            continue
        ident = envelope["id"]
        if ident in seen:
            stats["duplicate"] += 1
            continue
        try:
            validate(envelope)
            if capture_skipped(envelope):
                stats["skipped"] += 1
                continue
            if not args.dry_run:
                status = record(envelope)
                stats["skipped" if status == "skipped" else "accepted"] += 1
                if status == "skipped":
                    continue
            seen.add(ident)
        except (ValueError, RecursionError):
            stats["errors"] += 1
        except OSError:
            stats["errors"] += 1
