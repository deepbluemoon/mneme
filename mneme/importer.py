"""Import local Claude Code transcripts and Codex rollouts and history."""
import argparse
import hashlib
import json
import re
import sqlite3
import sys
import uuid
import warnings
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from . import outputs, provenance
from .signals import claude_home, codex_db, codex_home, signals, threads
from .capture import capture_disabled, capture_skipped, record
from .envelope import json_object, session_id, validate
from .home import home, local_dir
from .ingest import DAY_FILE
from .injected import CODEX_INPUT_PREFIXES, INJECTED, MACHINE
from .project import project_metadata
from .redact import redact_envelope
from .store import DB_NAME, check_schema, input_digest

CODEX_FILE = re.compile(r"rollout-.+-([0-9a-fA-F-]{36})\.jsonl")
EXTERNAL_IMPORT_TURN = re.compile(r"external-import-turn-[0-9]+")
LOCAL_PATTERNS = {
    "agy": ("history.jsonl", "brain/*/.system_generated/logs/transcript_full.jsonl"),
    "vscode-chat": ("*/chatSessions/*.jsonl", "*/chatSessions/*.json"),
    "copilot-cli": ("*/events.jsonl",),
    "cursor": ("globalStorage/state.vscdb", "workspaceStorage/*/chatSessions/*.jsonl",
               "workspaceStorage/*/chatSessions/*.json"),
}
UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _text(content, kinds) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block["text"] for block in content
            if isinstance(block, dict) and block.get("type") in kinds
            and isinstance(block.get("text"), str)
        )
    return ""


def _claude_prompt(event: dict):
    if event.get("type") != "user" or event.get("isMeta") or event.get("isCompactSummary"):
        return None
    message = event.get("message")
    if not isinstance(message, dict):
        return None
    text = _text(message.get("content"), ("text",))
    prefixes = MACHINE if "turnOrigin" in event else INJECTED
    stripped = text.lstrip()
    if not stripped or stripped.startswith(prefixes):
        return None
    return text, event.get("sessionId"), event.get("uuid"), event.get("cwd")


CODEX_USER_TYPES = ("UserMessage", "userMessage")
CODEX_TEXT_TYPES = ("text", "input_text", "Text")
CODEX_IMAGE_TYPES = ("image", "input_image", "Image", "local_image", "LocalImage")


def _codex_content(item):
    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        text = _text(content, CODEX_TEXT_TYPES)
        if text or all(
            isinstance(block, dict) and (
                block.get("type") in CODEX_IMAGE_TYPES
                or (block.get("type") in CODEX_TEXT_TYPES and isinstance(block.get("text"), str))
            ) for block in content
        ):
            return text
    return None


def _codex_prompt(item, session, cwd):
    if item.get("type") not in CODEX_USER_TYPES:
        return None
    text = _codex_content(item)
    if not text or not text.strip() or text.lstrip().startswith(CODEX_INPUT_PREFIXES):
        return None
    return text, session, item.get("id") or item.get("uuid"), cwd


def _codex_cwd(event: dict) -> str | None:
    payload = event.get("payload")
    if isinstance(payload, dict):
        cwd = payload.get("cwd")
        if isinstance(cwd, str) and cwd:
            return cwd
    return None


def _first_codex_cwd(stream) -> str | None:
    # Some transcripts write the first turn context after the first message.
    session_cwd = None
    for raw in stream:
        if not raw.endswith(b"\n"):
            break
        if b'"turn_context"' not in raw and b'"session_meta"' not in raw:
            continue
        try:
            event = json_object(raw)
        except (ValueError, RecursionError):
            continue
        if event.get("type") == "turn_context" and (cwd := _codex_cwd(event)):
            return cwd
        if event.get("type") == "session_meta" and session_cwd is None:
            session_cwd = _codex_cwd(event)
    return session_cwd


def _original_time(value) -> datetime:
    if not isinstance(value, str):
        raise ValueError("missing timestamp")
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        return result.replace(tzinfo=UTC)
    return result.astimezone(UTC)


def _record_id(channel: str, session: str, original, line: int, created: datetime) -> str:
    try:
        if channel in ("codex", "vscode-chat", "copilot-cli", "cursor") and isinstance(original, str) and original:
            origin = (channel, session, original)
        else:
            origin = (channel, str(uuid.UUID(original)))
    except (ValueError, TypeError, AttributeError):
        origin = (channel, session, line)
    key = json.dumps(origin, separators=(",", ":")).encode()
    bits = int.from_bytes(hashlib.sha256(key).digest(), "big")
    ms = (created - UNIX_EPOCH) // timedelta(milliseconds=1)
    if not 0 <= ms < 1 << 48:
        raise ValueError("timestamp outside UUIDv7 range")
    return str(uuid.UUID(int=(ms << 80) | (7 << 76) | (((bits >> 62) & 0xfff) << 64)
                         | (2 << 62) | (bits & ((1 << 62) - 1))))


def _envelope(channel, prompt, line, created, actor, agent):
    text, session, original, cwd = prompt
    if not isinstance(session, str) or not session.strip():
        raise ValueError("missing session id")
    prefix = "cc:" if channel == "claude-code" else f"{channel}:"
    meta = {"version": 1, "agent": agent, "via": "transcript", **project_metadata(cwd)}
    return {
        "version": 1,
        "id": _record_id(channel, session, original, line, created),
        "source": "cli",
        "actor": actor,
        "session_id": session_id(prefix, session),
        "created_at": created.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "content": text,
        "meta_json": meta,
    }


def _files(root: Path, channel: str):
    if channel in LOCAL_PATTERNS:
        locations = [(root, pattern) for pattern in LOCAL_PATTERNS[channel]]
        if channel == "vscode-chat" and root.name == "workspaceStorage":
            locations.append((root.parent, "globalStorage/emptyWindowChatSessions/*.json"))
        for base, pattern in locations:
            for path in sorted(base.glob(pattern)):
                parent_count = len(path.relative_to(base).parts) - 1
                if not any(p.is_symlink() for p in (path, *path.parents[:parent_count])) and path.is_file():
                    yield path, None
    elif channel == "claude-code":
        for path in sorted(root.glob("*/*/subagents/*.jsonl")):
            if not any(p.is_symlink() for p in (path, *path.parents[:3])):
                yield path, None
        for path in sorted(root.glob("*/*.jsonl")):
            if path.parent.name != "subagents" and not path.parent.is_symlink() and not path.is_symlink():
                yield path, None
    else:
        for path in sorted(root.rglob("rollout-*.jsonl")):
            match = CODEX_FILE.fullmatch(path.name)
            if match and not path.is_symlink():
                try:
                    session = str(uuid.UUID(match[1]))
                except ValueError:
                    continue
                yield path, session


def _since(value: str) -> date:
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return date.fromisoformat(value)
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("expected YYYY-MM-DD")


def _external_import_turn(turn) -> bool:
    return isinstance(turn, str) and EXTERNAL_IMPORT_TURN.fullmatch(turn) is not None


def _existing_ids(original_hashes: set[str] | None = None) -> set[str]:
    root, local = home(), local_dir()
    seen = set()
    for path in local.glob("agent*.db"):
        if DB_NAME.fullmatch(path.name) and not path.is_symlink() and path.is_file():
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
                check_schema(db)
                seen.update(ident for ident, in db.execute("SELECT id FROM records"))
                if original_hashes is not None:
                    for turn, digest, content in db.execute(
                            "SELECT turn_id, norm_sha256, CASE WHEN norm_sha256 IS NULL THEN content END "
                            "FROM records WHERE kind = 'record'"):
                        if not _external_import_turn(turn) and (digest := digest or input_digest(content, min_chars=1)):
                            original_hashes.add(digest)

    # The writer may have yet to consume lines from an earlier import.
    quarantine = local / "quarantine"
    for path in (root / "inbox").glob("*/*"):
        if (not DAY_FILE.fullmatch(path.name) or path.is_symlink()
                or path.parent.is_symlink() or not path.is_file()):
            continue
        relative = path.relative_to(root).as_posix()
        with path.open("rb") as stream:
            for number, raw in enumerate(stream, 1):
                if not raw.endswith(b"\n"):
                    break
                if original_hashes is None and b"transcript" not in raw and b"export" not in raw:
                    continue
                try:
                    entry = validate(json_object(raw))
                except (ValueError, RecursionError):
                    continue
                meta = entry.get("meta_json", {})
                imported = meta.get("via") in ("transcript", "export")
                if not imported and original_hashes is None:
                    continue
                digest = hashlib.sha256(raw[:-1]).hexdigest()
                key = hashlib.sha256(f"{relative}:{number}:{digest}".encode()).hexdigest()
                if not (quarantine / f"{key}.json").exists():
                    if imported:
                        seen.add(entry["id"])
                    if original_hashes is not None and not _external_import_turn(meta.get("agent", {}).get("turn_id")):
                        if prompt_hash := input_digest(entry["content"], min_chars=1):
                            original_hashes.add(prompt_hash)
    return seen


def _rollout(path, session, state, stats, contexts):
    with path.open("rb") as stream:
        data = {}
        if session:
            data.update(state.get(session, {}))
            data["cwd"] = _first_codex_cwd(stream) or data.get("cwd")
            stream.seek(0)
        for line, raw in enumerate(stream, 1):
            if not raw.endswith(b"\n"):
                stats["skipped"] += 1
                break
            try:
                event = json_object(raw)
            except (ValueError, RecursionError):
                stats["errors"] += 1
                stats["unrecognized"] += 1
                continue
            kind = event.get("type")
            if session is None:
                recognized = (
                    kind in ("assistant", "summary", "system", "progress", "file-history-snapshot",
                             "queue-operation", "attachment", "custom-title", "last-prompt",
                             "agent-name", "agent-color", "permission-mode", "pr-link")
                    or (kind == "user" and (event.get("isCompactSummary") or event.get("isMeta")
                                            or isinstance(event.get("message"), dict)))
                )
                stats["recognized" if recognized else "unrecognized"] += 1
                if path.parent.name == "subagents" and not event.get("isSidechain"):
                    continue
                yield event, event, event.get("sessionId"), line, event.get("timestamp")
                continue
            payload = event.get("payload")
            recognized = isinstance(payload, dict) and kind in (
                "session_meta", "turn_context", "event_msg", "response_item", "compacted")
            if recognized and kind == "event_msg" and payload.get("type") == "item_completed":
                item = payload.get("item")
                recognized = isinstance(item, dict) and (
                    item.get("type") not in CODEX_USER_TYPES or _codex_content(item) is not None
                )
            stats["recognized" if recognized else "unrecognized"] += 1
            if not isinstance(payload, dict):
                continue
            if event.get("type") == "session_meta":
                for key in ("originator", "source", "model"):
                    if key in payload:
                        data.setdefault(key, payload[key])
            if event.get("type") == "turn_context":
                data.update({k: payload[k] for k in ("cwd", "model", "turn_id") if payload.get(k)})
                if isinstance(data.get("turn_id"), str):
                    contexts[session, data["turn_id"]] = data.copy()
            if event.get("type") == "event_msg" and payload.get("type") == "item_completed":
                item = payload.get("item")
                if isinstance(item, dict):
                    info = {**data, **{k: payload[k] for k in ("model", "turn_id") if k in payload}}
                    if item.get("type") == "FileChange" and isinstance(item.get("changes"), dict):
                        item = {"type": "FileChange", "id": item.get("id"), "status": item.get("status"),
                                "changes": {k: {f: v.get(f) for f in ("type", "move_path")}
                                            for k, v in item["changes"].items() if isinstance(v, dict)}}
                    yield item, info, session, line, event.get("timestamp")
            if event.get("type") == "response_item" and payload.get("type") in provenance.CODEX_TYPES:
                yield payload, data, session, line, event.get("timestamp")


def _history(path, state, stats, contexts):
    with codex_db(path) as db:
        db.row_factory = sqlite3.Row
        fields = {row["name"] for row in db.execute("PRAGMA table_info(thread_items)")}
        order = "rollout_ordinal" if "rollout_ordinal" in fields else "created_at_ms"
        for line, row in enumerate(db.execute(
                "SELECT * FROM thread_items WHERE item_type IN ('userMessage','fileChange','commandExecution') ORDER BY " + order), 1):
            try:
                item = json_object(row["item_json"])
                session = row["thread_id"]
                item.setdefault("type", row["item_type"])
                if "item_id" in fields:
                    item.setdefault("id", row["item_id"])
                turn = row["turn_id"] if "turn_id" in fields else None
                if not isinstance(item.get("id"), str) or not item["id"]:
                    raise ValueError("Missing history item id")
                data = contexts.get((session, turn), state.get(session, {}))
                stamp = UNIX_EPOCH + timedelta(milliseconds=row["created_at_ms"])
                recognized = row["item_type"] != "userMessage" or _codex_content(item) is not None
                stats["recognized" if recognized else "unrecognized"] += 1
                yield item, {**data, "turn_id": turn}, session, line, stamp.isoformat()
            except (ValueError, OverflowError, TypeError, RecursionError):
                stats["errors"] += 1
                stats["unrecognized"] += 1


def _sources(root, args, stats):
    files = list(_files(root, args.channel))
    base = root.parent if root.name == "sessions" else root
    try:
        state = threads(base) if args.channel == "codex" else {}
    except sqlite3.Error:
        warnings.warn("Cannot read state_5.sqlite", stacklevel=2)
        state = {}
    history = base / "thread_history_1.sqlite"
    contexts, pending = {}, {}
    for path, session in files:
        stats["files"] += 1
        try:
            for row in _rollout(path, session, state, stats, contexts):
                item = row[0]
                if session and item.get("type") not in (*CODEX_USER_TYPES, "FileChange", *provenance.CODEX_TYPES):
                    continue
                if session and isinstance(item.get("id"), str):
                    pending[session, item["id"]] = row
                else:
                    yield row
        except OSError:
            stats["errors"] += 1
    if args.channel == "codex" and history.is_file() and not history.is_symlink():
        stats["files"] += 1
        try:
            for row in _history(history, state, stats, contexts):
                item, data, session, line, stamp = row
                other = pending.pop((session, item.get("id")), None)
                if other:
                    data = {**other[1], **{k: v for k, v in data.items() if v is not None}}
                yield item, data, session, line, stamp
        except sqlite3.Error:
            warnings.warn("Cannot read thread_history_1.sqlite", stacklevel=2)
    yield from pending.values()


def _import_sources(root, args, stats, seen, latest, original_hashes):
    rows, tool_rows, sent = {}, {}, {}
    # UUIDv7 timestamps can differ between sources. The suffix hashes thread and item.
    if args.channel == "codex":
        seen = {ident[14:] for ident in seen}
    for item, data, session, line, timestamp in _sources(root, args, stats):
        try:
            actor, agent = signals(args.channel, data)
            cwd = data.get("cwd")
            if args.channel == "claude-code":
                prompt = _claude_prompt(item) if actor else None
                message = item.get("message")
                blocks = message.get("content") if isinstance(message, dict) else None
                for block in blocks if isinstance(blocks, list) else ():
                    if (isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error")
                            and isinstance(block.get("tool_use_id"), str) and isinstance(session, str)):
                        for ident in tool_rows.pop((session, block["tool_use_id"]), ()):
                            rows[ident] = outputs.FAILED
            else:
                prompt = _codex_prompt(item, session, cwd)
            if prompt is None:
                stats["skipped"] += 1
                if item.get("type") not in ("assistant", "fileChange", "FileChange", *provenance.CODEX_TYPES):
                    continue
            else:
                stats["prompts"] += 1
            created = _original_time(timestamp)
            if created > latest or (args.since and created.astimezone().date() < args.since):
                if prompt:
                    stats["skipped"] += 1
                continue
            if prompt is None:
                stamp = created.isoformat(timespec="milliseconds").replace("+00:00", "Z")
                outputs.collect(rows, args.channel, session, cwd, item, item.get("id") or item.get("uuid") or line,
                                stamp, tool_rows)
                provenance.collect(sent, args.channel, session, item, stamp)
                continue
            envelope = _envelope(args.channel, prompt, line, created, actor, agent)
        except (ValueError, OverflowError, RecursionError):
            stats["errors"] += 1
            continue
        ident = envelope["id"]
        if args.channel == "codex":
            ident = ident[14:]
        if ident in seen:
            stats["duplicate"] += 1
            continue
        try:
            validate(envelope)
            if capture_skipped(envelope):
                stats["skipped"] += 1
                continue
            prompt_hash = None
            if original_hashes is not None:
                prompt_hash = input_digest(redact_envelope(envelope)["content"], min_chars=1)
                if _external_import_turn(agent.get("turn_id")) and prompt_hash in original_hashes:
                    stats["skipped"] += 1
                    continue
            status = "accepted"
            if not args.dry_run:
                status = record(envelope)
                if status == "skipped":
                    stats["skipped"] += 1
                    continue
                if status == "accepted":
                    stats["accepted"] += 1
            if status == "accepted" and prompt_hash and not _external_import_turn(agent.get("turn_id")):
                original_hashes.add(prompt_hash)
            seen.add(ident)
        except (ValueError, RecursionError):
            stats["skipped"] += 1
        except OSError:
            stats["errors"] += 1
    if not args.dry_run:
        outputs.save(rows)
        provenance.save(sent)


def warn_unrecognized(channel, stats):
    recognized, unrecognized = stats["recognized"], stats["unrecognized"]
    if unrecognized > recognized:
        print(f"mneme import: {channel}: 인식한 기록 {recognized}건, "
              f"인식하지 못한 기록 {unrecognized}건. 기록 형식을 확인하세요.", file=sys.stderr)


def import_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="mneme import")
    parser.add_argument("channel", nargs="?", choices=("claude-code", "codex", *LOCAL_PATTERNS, "claude-ai", "chatgpt"))
    parser.add_argument("zip", nargs="?", type=Path, help="claude-ai·chatgpt 내보내기 ZIP")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--incremental", action="store_true")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--since", type=_since, help="include prompts from this local date (YYYY-MM-DD)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.all or args.incremental:
        if not (args.all and args.incremental) or args.channel or args.root or args.since:
            parser.error("--all --incremental은 도구·--root·--since 없이 함께 쓴다")
        from .setup import incremental_main

        return incremental_main(dry_run=args.dry_run)
    if args.channel is None:
        parser.error("도구 또는 --all --incremental을 지정한다")
    if args.channel in ("claude-ai", "chatgpt"):
        if args.zip is None or args.root is not None or args.since is not None:
            parser.error("claude-ai·chatgpt는 ZIP 경로만 받는다(--root·--since 없음)")
        from .exports import import_export
        stats = import_export(args.zip.expanduser(), args.channel, args.dry_run)
        print(json.dumps(stats))
        return int(bool(stats["errors"]))
    if args.zip is not None:
        parser.error("ZIP은 claude-ai·chatgpt에만 쓴다")
    stats = import_transcripts(args.channel, root=args.root, since=args.since, dry_run=args.dry_run)
    if args.channel == "cursor":
        warn_unrecognized(args.channel, stats)
    stats.pop("recognized")
    stats.pop("unrecognized")
    print(json.dumps(stats))
    return int(bool(stats["errors"]))


def transcript_root(channel):
    if channel == "agy":
        from .agy import agy_root
        return agy_root()
    if channel == "codex":
        return codex_home() / "sessions"
    if channel == "claude-code":
        return claude_home() / "projects"
    return Path.home() / {
        "vscode-chat": "Library/Application Support/Code/User/workspaceStorage",
        "copilot-cli": ".copilot/session-state",
        "cursor": "Library/Application Support/Cursor/User",
    }[channel]


def import_transcripts(channel, *, root=None, since=None, dry_run=False):
    stats = dict.fromkeys(("files", "prompts", "accepted", "duplicate", "skipped", "errors",
                           "recognized", "unrecognized"), 0)
    if not capture_disabled():
        args = argparse.Namespace(channel=channel, since=since, dry_run=dry_run)
        root = root.expanduser() if root is not None else transcript_root(channel)
        latest = datetime.now(UTC) + timedelta(days=1)
        try:
            original_hashes = set() if channel == "codex" else None
            seen = _existing_ids(original_hashes)
            if channel in LOCAL_PATTERNS:
                from .local_transcripts import import_local
                import_local(root, args, stats, seen, latest)
            else:
                _import_sources(root, args, stats, seen, latest, original_hashes)
        except (OSError, sqlite3.Error, ValueError):
            stats["errors"] += 1
    return stats
