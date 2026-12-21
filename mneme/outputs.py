"""Keep only normalized file operations, never tool inputs or diffs."""
import hashlib
import json
import os
import re
import warnings
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from .device import atomic_write, device_id
from .envelope import UUID7, encode, json_object, session_id, uuid7
from .home import home, local_dir
from .inbox import quarantine
from .redact import redact_text
from .store import active_number


FAILED = "tool_result_error"
BATCH = re.compile(rf"[0-9]+-{UUID7.pattern}-[0-9a-f]{{64}}\.json")


def changes(event, channel):
    if channel == "claude-code":
        message = event.get("message")
        if event.get("type") != "assistant" or not isinstance(message, dict):
            return
        blocks = message.get("content")
        for block in blocks if isinstance(blocks, list) else ():
            if (isinstance(block, dict) and block.get("type") == "tool_use"
                    and block.get("name") in ("Write", "Edit", "MultiEdit", "NotebookEdit")
                    and isinstance(data := block.get("input"), dict)):
                yield data.get("file_path") or data.get("notebook_path"), False, block.get("id")
        return
    if event.get("type") not in ("FileChange", "fileChange") or event.get("status") in ("failed", "declined"):
        return
    items = event.get("changes")
    if isinstance(items, dict):
        items = (dict(kind=v, path=k) for k, v in items.items())
    elif not isinstance(items, list):
        return
    for change in items:
        if not isinstance(change, dict):
            continue
        kind = change.get("kind", change)
        if not isinstance(kind, dict):
            continue
        move = kind.get("move_path") or kind.get("movePath")
        yield change.get("path"), bool(move) or kind.get("type") == "delete", None
        if move:
            yield move, False, None


def relative(cwd, value):
    if not isinstance(value, str) or not value or "\0" in value:
        return
    base = Path(os.path.realpath(cwd)) if isinstance(cwd, str) and os.path.isabs(cwd) and "\0" not in cwd else Path()
    path = base / value
    if not path.is_absolute():
        return
    path = Path(os.path.realpath(path))
    user = Path.home().resolve()
    roots = {user: "home", Path("/tmp").resolve(): "tmp", Path("/private/tmp").resolve(): "tmp"}
    if (tmp := os.getenv("TMPDIR")) and os.path.isabs(tmp):
        roots[Path(tmp).resolve()] = "tmp"
    project = None
    if base.is_absolute() and base not in roots and base.name:
        root = base
        if ".worktrees" in base.parts:
            root = Path(*base.parts[:base.parts.index(".worktrees") + 2])
            project = root.parent.parent.name
        else:
            for parent in (base, *base.parents):
                if parent == user:
                    break
                if (parent / ".git").exists():
                    root = parent
                    break
            project = root.name
            if path.is_relative_to(root / ".worktrees"):
                root = Path(*path.parts[:len(root.parts) + 2])
        roots[root] = "project"
    # A checkout can be under HOME, and TMPDIR can itself be under either root.
    for root in sorted(roots, key=lambda p: len(p.parts), reverse=True):
        if path.is_relative_to(root):
            if path != root:
                return project, roots[root], path.relative_to(root).as_posix()
            return


def collect(rows, channel, session, cwd, item, key, timestamp, tool_rows):
    if not isinstance(session, str) or not session.strip():
        return
    sid = session_id("cc:" if channel == "claude-code" else "codex:", session)
    for index, (value, delete, tool_id) in enumerate(changes(item, channel)):
        if pair := relative(cwd, value):
            project, root, path = pair
            ident = hashlib.sha256(encode([sid, key, index, root, path])).hexdigest()
            safe = [redact_text(v, Counter()) if v else None for v in (sid, project, root, path)]
            rows[ident] = [*safe, channel, timestamp, delete]
            if isinstance(tool_id, str):
                tool_rows.setdefault((session, tool_id), []).append(ident)


def save(rows):
    if not rows:
        return
    # Keep only new operations when reimporting an expanding history.
    batches, failed = read_batches(home(), local_dir())
    existing = set().union(*batches.values())
    for ident, row in list(rows.items()):
        # A result can arrive after an earlier import already counted the tool use.
        if ident in failed:
            rows.pop(ident)
        elif row == FAILED:
            if ident not in existing:
                rows.pop(ident)
        elif ident in existing:
            rows.pop(ident)
    if not rows:
        return
    data = encode(rows)
    folder = home() / "inbox" / device_id() / "outputs"
    if folder.is_symlink():
        raise ValueError("Invalid outputs directory")
    number = active_number(home()) or 0
    atomic_write(folder / f"{number}-{uuid7()}-{hashlib.sha256(data).hexdigest()}.json", data)


def _valid(ident, row):
    if not re.fullmatch("[0-9a-f]{64}", ident):
        return False
    if row == FAILED:
        return True
    if not isinstance(row, list) or len(row) != 7:
        return False
    sid, project, root, path, agent, at, delete = row
    if (not all(isinstance(v, str) and v.strip() and "\0" not in v for v in (sid, path, at))
            or agent not in ("claude-code", "codex") or root not in ("project", "home", "tmp")
            or (project is not None and not isinstance(project, str))
            or not Path(path).parts or Path(path).is_absolute() or ".." in Path(path).parts
            or type(delete) is not bool):
        return False
    try:
        datetime.strptime(at, "%Y-%m-%dT%H:%M:%S.%fZ")
        encode(row)
    except ValueError:
        return False
    return True


def read_batches(root, quarantine_dir, stats=None, *, check_writer=None):
    batches = defaultdict(dict)
    failed = set()
    for path in sorted((root / "inbox").glob("*/outputs/*.json")):
        if (not BATCH.fullmatch(path.name) or path.is_symlink() or path.parent.is_symlink()
                or path.parent.parent.is_symlink() or not path.is_file()):
            continue
        if check_writer is not None:
            check_writer()
        relative = path.relative_to(root).as_posix()

        def reject(index, raw):
            if quarantine(quarantine_dir, relative, index, raw, reason="invalid_output") and stats is not None:
                stats["quarantined"] += 1

        try:
            data = path.read_bytes()
        except OSError:
            warnings.warn(f"Cannot read output batch {path.name}", stacklevel=2)
            continue
        try:
            if not path.stem.endswith("-" + hashlib.sha256(data).hexdigest()):
                raise ValueError("Damaged batch")
            batch = json_object(data)
        except (ValueError, RecursionError):
            reject(1, data)
            continue
        number = int(path.name.split("-", 1)[0])
        for index, (ident, row) in enumerate(batch.items(), 1):
            if _valid(ident, row):
                if row == FAILED:
                    failed.add(ident)
                else:
                    batches[number][ident] = row
            else:
                try:
                    raw = json.dumps({ident: row}, separators=(",", ":")).encode()
                except RecursionError:
                    raw = data
                reject(index, raw)
    # A tool result may be captured after its tool use's DB rolls over.
    for operations in batches.values():
        for ident in operations.keys() & failed:
            del operations[ident]
    return batches, failed


def restore(db, number, operations, state=None):
    signature = hashlib.sha256(encode([number, operations])).hexdigest()
    if state is not None:
        if state.get("outputs") == signature:
            return False
        if not operations and "outputs" not in state and db.execute("SELECT 1 FROM outputs LIMIT 1").fetchone() is None:
            return False
    rows = {}
    for sid, project, scope, path, agent, at, delete in sorted(operations.values(), key=lambda row: row[5]):
        key = sid, scope, path
        old = rows.get(key)
        first = old[5] if old else at
        edits = (old[7] if old else 0) + int(not delete)
        rows[key] = (sid, project, scope, path, agent, first, at, edits, at if delete else None)
    with db:
        db.execute("DELETE FROM outputs")
        db.executemany("INSERT INTO outputs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows.values())
    if state is not None:
        state["outputs"] = signature
    return True
