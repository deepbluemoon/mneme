"""Provenance links (D29): text one agent sent to another marks the receiving input as orchestrator.

Only normalized SHA-256 digests of sent text are kept, never the text itself.
"""
import hashlib
import json
import re
import shlex
import uuid
import warnings
from collections import Counter
from datetime import datetime

from .device import atomic_write, device_id
from .envelope import encode, json_object, session_id, uuid7
from .home import home, local_dir
from .inbox import quarantine
from .outputs import BATCH
from .redact import redact_text
from .store import active_number, input_digest

KIND = "dispatches"
WINDOW = 600
# Codex rollout and history items that carry a shell command.
CODEX_TYPES = ("function_call", "custom_tool_call", "local_shell_call", "CommandExecution", "commandExecution")
SUBAGENT_TOOLS = ("Agent", "Task")
SHELLS = ("bash", "sh", "zsh")
# Commands that only print: their arguments are local output, not text sent to an agent.
OUTPUT_COMMANDS = ("echo", "printf", "cat", "print")
OPERATORS = set(";|&()\n")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.S)
SHELL_SCRIPT_FLAG = re.compile(r"-[a-z]*c[a-z]*")
# "$(cat <<'EOF' ... EOF)" passes a heredoc body as one argument.
HEREDOC = re.compile(r"\$\(\s*cat\s+<<-?\s*(['\"]?)(?P<tag>\w+)\1[ \t]*\n(?P<body>.*?)\n[ \t]*(?P=tag)\s*\)", re.S)


def _redact(text):
    return redact_text(text, Counter()) if isinstance(text, str) else None


def _words(script):
    lexer = shlex.shlex(script, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        return []


def _command_args(words, depth):
    words = list(words)
    while words and ASSIGNMENT.fullmatch(words[0]):
        words.pop(0)
    if not words or not all(isinstance(word, str) for word in words):
        return
    name = words[0].rsplit("/", 1)[-1]
    if name in OUTPUT_COMMANDS:
        return
    args, rest = [], iter(words[1:])
    for word in rest:
        if set(word) <= set("<>&") and set(word) & set("<>"):
            next(rest, None)  # a redirection target is a local file, not sent text
        else:
            heredoc = HEREDOC.fullmatch(word)
            args.append(heredoc["body"] if heredoc else word)
    if name in SHELLS:
        for index, arg in enumerate(args[:-1]):
            if SHELL_SCRIPT_FLAG.fullmatch(arg):
                if depth:
                    yield from _script(args[index + 1], depth - 1)
                return
    yield from args


def _script(script, depth=1):
    command = []
    for word in [*_words(script), ";"]:
        if word and set(word) <= OPERATORS:
            yield from _command_args(command, depth)
            command = []
        else:
            command.append(word)


def _shell(command):
    """Redact in the original command context first, then split (D16)."""
    if isinstance(command, str):
        yield from _script(_redact(command))
    elif isinstance(command, list) and all(isinstance(part, str) for part in command):
        yield from _command_args([_redact(part) for part in command], 1)


def _codex_command(item):
    kind = item.get("type")
    if kind in ("CommandExecution", "commandExecution"):
        # shortcut: history item key assumed to be `command` like the rollout item; confirm on real data.
        return item.get("command")
    if kind == "custom_tool_call":
        return item.get("input") if item.get("name") == "exec" else None
    if kind == "local_shell_call":
        action = item.get("action")
        return action.get("command") if isinstance(action, dict) else None
    try:
        arguments = json.loads(item.get("arguments") or "{}")
    except (TypeError, ValueError, RecursionError):
        return None
    if isinstance(arguments, dict):
        return arguments.get("command", arguments.get("cmd"))
    return None


def sent(channel, item):
    """Yield candidate texts this agent action sent elsewhere."""
    if channel == "claude-code":
        message = item.get("message")
        if item.get("type") != "assistant" or not isinstance(message, dict):
            return
        blocks = message.get("content")
        for block in blocks if isinstance(blocks, list) else ():
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            data = block.get("input")
            if not isinstance(data, dict):
                continue
            if block.get("name") == "Bash":
                yield from _shell(data.get("command"))
            elif block.get("name") in SUBAGENT_TOOLS and isinstance(data.get("prompt"), str):
                yield _redact(data["prompt"])
    elif channel == "codex" and item.get("type") in CODEX_TYPES:
        yield from _shell(_codex_command(item))


def collect(rows, channel, session, item, timestamp):
    if not isinstance(session, str) or not session.strip():
        return
    sid = session_id("cc:" if channel == "claude-code" else f"{channel}:", session)
    for text in sent(channel, item):
        if sha := input_digest(text):
            ident = hashlib.sha256(encode([sid, sha, timestamp])).hexdigest()
            rows[ident] = [sid, channel, timestamp, sha]


def _valid(ident, row):
    if not re.fullmatch("[0-9a-f]{64}", ident) or not isinstance(row, list) or len(row) != 4:
        return False
    sid, agent, at, sha = row
    if (not isinstance(sid, str) or not sid.strip() or "\0" in sid
            or not isinstance(agent, str) or not re.fullmatch("[a-z0-9-]{1,64}", agent)
            or not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha)
            or not isinstance(at, str)):
        return False
    try:
        datetime.strptime(at, "%Y-%m-%dT%H:%M:%S.%fZ")
        encode(row)  # a lone surrogate passes JSON parsing but cannot be stored as UTF-8
    except ValueError:
        return False
    return True


def _made_ms(path):
    return uuid.UUID(path.name.split("-", 1)[1][:36]).int >> 80


def _files(root, number=None):
    found = []
    for path in sorted((root / "inbox").glob(f"*/{KIND}/*.json")):
        if (not BATCH.fullmatch(path.name) or path.is_symlink() or path.parent.is_symlink()
                or path.parent.parent.is_symlink() or not path.is_file()):
            continue
        if number is None or int(path.name.split("-", 1)[0]) == number:
            found.append(path)
    return found


def _rows(root, quarantine_dir, files, stats=None, check_writer=None):
    rows = set()
    for path in files:
        if check_writer is not None:
            check_writer()
        relative = path.relative_to(root).as_posix()

        def reject(index, raw):
            if quarantine(quarantine_dir, relative, index, raw, reason="invalid_dispatch") and stats is not None:
                stats["quarantined"] += 1

        try:
            data = path.read_bytes()
        except OSError:
            warnings.warn(f"Cannot read dispatch batch {path.name}", stacklevel=2)
            continue
        try:
            if not path.stem.endswith("-" + hashlib.sha256(data).hexdigest()):
                raise ValueError("Damaged batch")
            batch = json_object(data)
        except (ValueError, RecursionError):
            reject(1, data)
            continue
        for index, (ident, row) in enumerate(batch.items(), 1):
            if _valid(ident, row):
                rows.add(tuple(row))
            else:
                try:
                    raw = json.dumps({ident: row}, separators=(",", ":")).encode()
                except (RecursionError, ValueError):
                    raw = data
                reject(index, raw)
    return rows


def save(rows):
    """Write new dispatch digests as one sealed inbox batch so rebuild sees them (D11)."""
    if not rows:
        return
    root = home()
    existing = _rows(root, local_dir(), _files(root))
    rows = {ident: row for ident, row in rows.items() if tuple(row) not in existing}
    if not rows:
        return
    data = encode(rows)
    folder = root / "inbox" / device_id() / KIND
    if folder.is_symlink():
        raise ValueError("Invalid dispatches directory")
    number = active_number(root) or 0
    atomic_write(folder / f"{number}-{uuid7()}-{hashlib.sha256(data).hexdigest()}.json", data)


# Only inputs that can link or score are looked at; rows that lost evidence are reset.
LINKS = f"""
CREATE TEMP TABLE links AS SELECT r.id,
    (SELECT d.session_id FROM dispatches d
     WHERE d.content_sha256 = r.norm_sha256 AND d.session_id != r.session_id
       AND d.created_at BETWEEN strftime('%Y-%m-%dT%H:%M:%fZ', r.created_at, '-{WINDOW} seconds') AND r.created_at
     ORDER BY d.created_at DESC, d.session_id LIMIT 1) AS dispatched_by,
    (SELECT count(DISTINCT o.session_id) FROM records o
     WHERE o.norm_sha256 = r.norm_sha256 AND o.session_id != r.session_id AND o.kind = 'record'
       AND o.created_at BETWEEN strftime('%Y-%m-%dT%H:%M:%fZ', r.created_at, '-{WINDOW} seconds')
                            AND strftime('%Y-%m-%dT%H:%M:%fZ', r.created_at, '+{WINDOW} seconds')) AS fanout
FROM records r
WHERE r.kind = 'record' AND (r.dispatched_by IS NOT NULL OR r.fanout != 0
    OR r.norm_sha256 IN (SELECT content_sha256 FROM dispatches)
    OR r.norm_sha256 IN (SELECT norm_sha256 FROM records WHERE norm_sha256 IS NOT NULL
                         GROUP BY norm_sha256 HAVING count(DISTINCT session_id) > 1))
"""
APPLY = """
UPDATE records SET dispatched_by = l.dispatched_by, fanout = coalesce(l.fanout, 0),
    actor = CASE WHEN l.dispatched_by IS NULL THEN records.base_actor ELSE 'orchestrator' END
FROM temp.links l
WHERE l.id = records.id AND (records.dispatched_by IS NOT l.dispatched_by OR records.fanout IS NOT coalesce(l.fanout, 0))
"""


def restore(db, number, root, quarantine_dir, state=None, *, stats=None, check_writer=None, before=None):
    """Recompute links in DB `number` from batches sealed for it, so load order never matters.

    `before` (rebuild of an archived DB) keeps only batches made before its rollover event.
    shortcut: a batch for DB N that another device syncs after N archived reaches rebuild only; fix with multi-device (phase 2).
    Returns True when rows changed.
    """
    files = _files(root, number)
    if before is not None:
        cutoff = (datetime.fromisoformat(before) - datetime.fromisoformat("1970-01-01T00:00:00+00:00"))
        files = [path for path in files if _made_ms(path) < cutoff.total_seconds() * 1000]
    count, = db.execute("SELECT count(*) FROM records WHERE kind='record'").fetchone()
    listing = [(path.relative_to(root).as_posix(), path.stat().st_size, path.stat().st_mtime_ns) for path in files]
    signature = hashlib.sha256(encode([number, before, count, listing])).hexdigest()
    if state is not None and state.get(KIND) == signature:
        return False
    unique = {}
    for row in sorted(_rows(root, quarantine_dir, files, stats, check_writer)):
        unique.setdefault((row[0], row[3], row[2]), row)
    rows = sorted(unique.values())
    with db:
        existing = db.execute("SELECT session_id, agent, created_at, content_sha256 FROM dispatches").fetchall()
        changed = sorted(existing) != rows
        if changed:
            db.execute("DELETE FROM dispatches")
            db.executemany("INSERT INTO dispatches (session_id, agent, created_at, content_sha256) "
                           "VALUES (?, ?, ?, ?)", rows)
        db.execute("DROP TABLE IF EXISTS temp.links")
        db.execute(LINKS)
        changed = db.execute(APPLY).rowcount > 0 or changed
        db.execute("DROP TABLE temp.links")
    if state is not None:
        state[KIND] = signature
    return changed
