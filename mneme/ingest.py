"""Materialize durable inbox events into the single-device writer's work DB."""
import argparse
import hashlib
import json
import os
import platform
import re
import sqlite3
import sys
import time
import unicodedata
import uuid
import warnings
from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path

from . import home, lock, outputs, provenance, rollover, store
from .inbox import quarantine as _quarantine
from .injected import PREFIXES
from .signals import signals

# shortcut: standalone writer before T015 lands; use the capture helpers once available.
if find_spec("mneme.device") and find_spec("mneme.envelope"):
    from . import device, envelope
else:
    device = envelope = None

UUID7 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
DEVICE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
DAY_FILE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}.*\.jsonl(?:[ ._-].*)?")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
COUNTERS = ("read", "ingested", "duplicate", "skipped", "held", "quarantined", "published")
CAPTURE_DUPLICATE_SECONDS = 10
ENRICH_FIELDS = (*store.SIGNALS, "is_sidechain", "model", "turn_id", "permission_mode", "agent_type", "prompt_id")
ENRICH_INPUT = ("actor", "agent", *ENRICH_FIELDS)
CAPTURE_DUPLICATE = """
    SELECT id FROM records
    WHERE kind='record' AND (:target_id IS NULL OR id=:target_id) AND session_id=:session_id AND content=:content
      AND (via IS 'transcript') != :transcript
      AND ((:cursor_composer AND via IS NULL AND agent='cursor')
           OR created_at BETWEEN strftime('%Y-%m-%dT%H:%M:%fZ', :created_at, :before)
                             AND coalesce(strftime('%Y-%m-%dT%H:%M:%fZ', :created_at, :after), '~'))
    ORDER BY abs(julianday(created_at) - julianday(:created_at)), id LIMIT 1
"""


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _device_id(root: Path, local: Path) -> str:
    if device is not None:
        return device.device_id()
    identity = local / "device_id"
    fingerprint = digest(f"{platform.node()}:{uuid.getnode():012x}".encode())
    with lock.local_lock(local / "device.lock"):
        current = identity.read_text(encoding="utf-8").strip() if identity.exists() else ""
        if not re.fullmatch(r"[0-9a-f]{32}", current):
            current = uuid.uuid4().hex
        owner = root / "inbox" / current / ".owner"
        if owner.exists() and owner.read_text(encoding="utf-8").strip() != fingerprint:
            current = uuid.uuid4().hex
            owner = root / "inbox" / current / ".owner"
        if not owner.exists():
            owner.parent.mkdir(parents=True, exist_ok=True)
            with owner.open("x", encoding="utf-8") as file:
                file.write(fingerprint + "\n")
                file.flush()
                os.fsync(file.fileno())
            store.sync_dir(owner.parent)
            store.sync_dir(owner.parent.parent)
        if not identity.exists() or identity.read_text(encoding="utf-8") != current:
            identity.write_text(current, encoding="ascii")
        return current


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return result


def _timestamp(value) -> bool:
    return isinstance(value, str) and bool(TIMESTAMP.fullmatch(value)) and bool(datetime.fromisoformat(value))


def _text(value, limit: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value.encode()) <= limit


def _depth(value, depth=1):
    if isinstance(value, (dict, list)):
        if depth > 8:
            raise ValueError("Too many nested containers")
        for child in value.values() if isinstance(value, dict) else value:
            _depth(child, depth + 1)


def _validate_record(record: dict) -> None:
    if envelope is not None:
        envelope.validate(record)
        return
    # shortcut: validation for the standalone writer until T015's envelope module lands.
    fields = {"version", "id", "created_at", "source", "actor", "session_id", "content"}
    if not fields <= record.keys() <= fields | {"meta_json"}:
        raise ValueError("Invalid envelope keys")
    content, session, meta = record["content"], record["session_id"], record.get("meta_json", {"version": 1})
    if (record["source"] not in ("cli", "app", "web", "mobile")
            or record["actor"] not in ("user", "orchestrator", "unknown")
            or not _text(content, 65536) or "\0" in content
            or not _text(session, 128) or any(unicodedata.category(c) == "Cc" for c in session)
            or not isinstance(meta, dict) or type(meta.get("version")) is not int
            or meta["version"] != 1
            or len(json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode()) > 16384):
        raise ValueError("Invalid envelope values")
    reserved = fields | {
        "meta_json", "event", "kind", "epoch", "device_id", "ingested_at",
        "token_count", "compacted", "summary_id", "compact_no", "model",
        "prompt_version", "style", "supersedes", "creator_version", "db_n",
        "compact_count", "max_compact", "max_size_bytes", "archived", "archived_at",
    }
    if (reserved - {"version"}) & meta.keys():
        raise ValueError("Reserved metadata key")
    if "tags" in meta:
        tags = meta["tags"]
        if (not isinstance(tags, list) or len(tags) > 32
                or not all(_text(tag, 64) for tag in tags) or len(tags) != len(set(tags))):
            raise ValueError("Invalid metadata tags")
    if "intent" in meta and not _text(meta["intent"], 1024):
        raise ValueError("Invalid metadata intent")
    if "agent" in meta and not isinstance(meta["agent"], dict):
        raise ValueError("Invalid metadata agent")
    if "redacted" in meta:
        counts = meta["redacted"]
        kinds = {"api_key", "token", "password", "private_key", "home_path"}
        if (not isinstance(counts, dict) or not counts or counts.keys() - kinds
                or not all(_integer(count, 1) for count in counts.values())):
            raise ValueError("Invalid redaction counts")
    via = meta.get("via")
    if via == "transcript" and record["source"] != "cli":
        raise ValueError("Invalid transcript channel")
    if "via" in meta and via not in (
        "shortcut", "http_shortcuts", "mcp", "pwa", "transcript", "export"
    ):
        raise ValueError("Invalid mobile channel")


@dataclass
class Line:
    path: str
    number: int
    raw: bytes
    device_id: str
    value: dict | None = None
    status: str = ""
    reason: str | None = None


def _integer(value, minimum=0):
    return type(value) is int and minimum <= value < 2**63


def _matches(pattern, value):
    return isinstance(value, str) and bool(pattern.fullmatch(value))


def _decode(line: Line) -> None:
    try:
        if len(line.raw) > 98304:
            raise ValueError("Oversized JSON line")
        raw = line.raw.decode()
        item = envelope.json_object(raw) if envelope else json.loads(raw, object_pairs_hook=_unique_object)
        if not isinstance(item, dict) or not _integer(item.get("version"), 1):
            raise ValueError("Invalid version")
        if item["version"] > 1:
            line.status = "held"
            return
        _depth(item)
        json.dumps(item, allow_nan=False, ensure_ascii=False).encode()
        if not _matches(UUID7, item.get("id")) or not _timestamp(item.get("created_at")):
            raise ValueError("Invalid ID or timestamp")
        if "event" not in item:
            meta = item.get("meta_json")
            if isinstance(meta, dict) and _integer(meta.get("version"), 2):
                line.status = "held"
                return
            _validate_record(item)
            store.record_metadata(item)
            namespace = item["session_id"].partition(":")[0] + ":"
            if item["content"].lstrip().startswith(PREFIXES.get(namespace, ())):
                line.status = "skipped"
        else:
            if (item.get("device_id") != line.device_id or not _integer(item.get("db_n"))
                    or not _integer(item.get("epoch"))):
                raise ValueError("Invalid event origin")
            match item["event"]:
                case "init":
                    if (item["db_n"] != 0 or not _integer(item.get("max_compact"), 1)
                            or not _integer(item.get("max_size_bytes"), 1)
                            or not isinstance(item.get("meta_json"), dict)):
                        raise ValueError("Invalid init event")
                    store.creator_version(item["meta_json"])
                case "ingest" | "enrich":
                    if (not _matches(UUID7, item.get("record_id"))
                            or not _matches(DEVICE, item.get("source_device_id"))
                            or not _matches(re.compile(r"[0-9a-f]{64}"), item.get("content_sha256"))
                            or (item["event"] == "ingest" and not _integer(item.get("token_count")))
                            or (item["event"] == "enrich" and not _matches(UUID7, item.get("target_id")))):
                        raise ValueError("Invalid capture event")
                case "project_alias":
                    if "new" not in item:
                        raise ValueError("Missing project alias target")
                    store.change_alias({}, item.get("old"), item["new"])
                case "reclassify":
                    if (not _matches(UUID7, item.get("target_id")) or item.get("action") not in ("exclude", "include")
                            or ("resummarize" in item and not _matches(UUID7, item["resummarize"]))
                            or item.get("reason") not in store.EXCLUSION_REASONS):
                        raise ValueError("Invalid correction event")
                case "compact":
                    # Decode so an applied compact line is skipped, not held forever.
                    # shortcut: mneme compact replays its own unapplied events; ingest only skips.
                    summary, targets = item.get("summary"), item.get("compacted")
                    if (not _integer(item.get("compact_no"), 1) or not isinstance(summary, dict)
                            or set(summary) != {"id", "created_at", "content", "token_count", "meta_json"}
                            or not _matches(UUID7, summary["id"]) or not _timestamp(summary["created_at"])
                            or not _text(summary["content"], 65536) or not _integer(summary["token_count"])
                            or not isinstance(summary["meta_json"], dict)
                            or not isinstance(targets, list)
                            or len(set(map(str, targets))) != len(targets)
                            or not all(_matches(UUID7, ident) for ident in targets)
                            or item.get("multi_session", True) is not True):
                        raise ValueError("Invalid compact event")
                    store.summary_metadata(summary["meta_json"])
                    if not store.is_resummary(item) and not targets:
                        raise ValueError("Missing compact targets")
                case "rollover":
                    if (item.get("next_db_n") != item["db_n"] + 1 or not _integer(item.get("max_compact"), 1)
                            or not _integer(item.get("max_size_bytes"), 1)
                            or not isinstance(item.get("meta_json"), dict)):
                        raise ValueError("Invalid rollover event")
                    store.creator_version(item["meta_json"])
                case _:
                    line.status = "held"
                    return
        line.value = item
    except (ValueError, RecursionError):
        line.status = "quarantined"


def _snapshot_inbox(root: Path, local: Path, state: dict, stats: Counter, check_writer):
    files = []
    invalid_folders = set()
    checkpoint = lock.periodic_check(check_writer)
    for path in sorted((root / "inbox").glob("*/*")):
        if (not DAY_FILE.fullmatch(path.name) or path.is_symlink()
                or path.parent.is_symlink() or not path.is_file()):
            continue
        check_writer()
        if not DEVICE.fullmatch(path.parent.name):
            if path.parent not in invalid_folders:
                invalid_folders.add(path.parent)
                warnings.warn(f"Holding inbox folder with invalid device ID: {path.parent.name!r}", stacklevel=2)
                stats["held"] += 1
            continue
        relative = path.relative_to(root).as_posix()
        previous = state["files"].get(relative, {})
        # shortcut: read each daily file once per pass; stream very large files in phase 2.
        with path.open("rb") as file:
            before = os.fstat(file.fileno())
            data = file.read()
            after = path.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_ino, after.st_size, after.st_mtime_ns
        ):
            stats["held"] += 1
            continue
        *complete, tail = data.split(b"\n")
        if tail:
            stats["held"] += 1
        count = previous.get("processed_lines", 0)
        if count > len(complete) or digest(b"\n".join(complete[:count]) + (b"\n" if count else b"")) != previous.get("prefix_hash"):
            count = 0
        lines = []
        for index, raw in enumerate(complete[count:], count + 1):
            stats["read"] += 1
            line = Line(relative, index, raw, path.parent.name)
            key = digest(f"{relative}:{index}:{digest(raw)}".encode())
            if (local / "quarantine" / f"{key}.json").exists():
                line.status = "skipped"
            else:
                _decode(line)
            lines.append(line)
            checkpoint()
        check_writer()
        files.append((relative, after, data, complete, count, lines))
    return files


def _new_event(kind: str, lease: lock.Lease, number: int, **fields) -> dict:
    if envelope is None:
        ident = (uuid.uuid4().int & ((1 << 80) - 1)) | ((time.time_ns() // 1_000_000) << 80)
        ident = (ident & ~(15 << 76)) | (7 << 76)
        event_id = str(uuid.UUID(int=ident))
    else:
        event_id = envelope.uuid7()
    return dict(version=1, event=kind, id=event_id, device_id=lease.device_id, epoch=lease.epoch,
                db_n=number, created_at=datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                **fields)


def _append_event(root: Path, local: Path, event: dict, check_writer) -> None:
    path = root / "inbox" / event["device_id"] / f'{event["created_at"][:10]}.jsonl'
    raw = json.dumps(event, separators=(",", ":")).encode()
    # Serialize writer events with capture appends from this installation.
    with lock.wait_local_lock(local / "inbox.lock", 2):
        check_writer()
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError("Writer inbox may not be a symlink")
        with path.open("ab+") as file:
            end = file.seek(0, os.SEEK_END)
            file.seek(max(0, end - 1))
            if end and file.read(1) != b"\n":
                file.seek(0)
                content = file.read()
                _quarantine(local, path.relative_to(root).as_posix(),
                            content.count(b"\n") + 1, content.rsplit(b"\n", 1)[-1])
                file.write(b"\n")
            file.write(raw + b"\n")
            file.flush()
            os.fsync(file.fileno())
        store.sync_dir(path.parent)


def _pending_events(db, lines, number: int) -> dict:
    pending = {}
    skipped = {}
    for line in lines:
        if line.value is not None and line.status == "skipped":
            skipped.setdefault(line.value["id"], []).append(line)
    for line in lines:
        item = line.value
        if item is None or "event" not in item:
            continue
        found = db.execute("SELECT event_json FROM applied_events WHERE id=?", (item["id"],)).fetchone()
        if found is not None:
            applied = json.loads(found[0])
            if applied == item or (applied.get("event") == store.SUPERSEDED
                                   and applied.get("sha256") == store.event_digest(item)):
                line.status = "skipped"  # 반영했거나 경합에서 진 compact 이벤트의 같은 재전송
            else:
                line.status = "quarantined"
                line.reason = "id_conflict"
        elif item["event"] in ("ingest", "enrich") and any(
            _capture_source(original, item) for original in skipped.get(item["record_id"], ())
        ):
            line.status = "skipped"
        elif ((item["event"] == "ingest" and item["db_n"] == number)
              or (item["event"] == "enrich" and item["db_n"] <= number)):
            pending.setdefault(item["record_id"], []).append(line)
            # shortcut: 보강 원본은 같은 기기에서 함께 도착한다고 본다. 다기기 지원 때 원본을 기다린다(D21).
            line.status = "held" if item["event"] == "ingest" else "skipped"
        elif item["event"] == "enrich" or item["db_n"] < number:
            # 보관 DB 및 보강 이벤트는 rebuild에서 재생한다.
            line.status = "skipped"
        else:
            line.status = "held"
    return pending


def _capture_duplicate(db, record, target_id=None):
    meta = record.get("meta_json", {})
    params = {
        "target_id": target_id, "session_id": record["session_id"], "content": record["content"],
        "created_at": record["created_at"],
        "transcript": meta.get("via") == "transcript",
        "cursor_composer": meta.get("timestamp_source") == "cursor_composer",
        "before": f"-{CAPTURE_DUPLICATE_SECONDS} seconds", "after": f"+{CAPTURE_DUPLICATE_SECONDS} seconds",
    }
    match = db.execute(CAPTURE_DUPLICATE, params).fetchone()
    return match[0] if match else None


def _merge_enrichment(values, record):
    merged = values.copy()
    actor, channel = merged["actor"], merged["agent"]
    meta = record.get("meta_json", {})
    agent = meta.get("agent", {})
    channel = channel or agent.get("name") or ("codex" if record["session_id"].startswith("codex:") else "claude-code")
    if merged["is_sidechain"] is not None:
        merged["is_sidechain"] = bool(merged["is_sidechain"])
    for key in ENRICH_FIELDS:
        if key not in agent:
            continue
        if key == "is_sidechain":
            merged[key] = merged[key] or agent[key]
        elif key == "turn_origin":
            origins = (merged[key], agent[key])
            merged[key] = next((v for v in ("peer", "human") if v in origins), agent[key])
        elif key == "thread_source":
            if signals("codex", merged)[0] != "orchestrator":
                merged[key] = agent[key]
        elif merged[key] is None or meta.get("via") == "transcript":
            merged[key] = agent[key]
    evidence, _ = signals(channel, merged)
    if "orchestrator" in (actor, record["actor"], evidence):
        actor = "orchestrator"
    elif evidence == "user" or record["actor"] == "user":
        actor = "user"
    merged["actor"] = actor
    return merged


def _enrich(db, ident, record, *, before_update=None):
    selected = ", ".join("base_actor" if key == "actor" else key for key in ENRICH_INPUT)
    row = db.execute(f"SELECT {selected} FROM records WHERE id=?", (ident,)).fetchone()
    current = dict(zip(ENRICH_INPUT, row))
    merged = _merge_enrichment(current, record)
    if merged == current:
        return
    update = ", ".join(f"{key}=?" for key in ENRICH_FIELDS)
    with db:
        if before_update is not None:
            before_update()
        # A provenance link (D29) keeps the shown actor at orchestrator; base_actor holds the evidence.
        db.execute(f"""UPDATE records SET base_actor=?, {update},
                         actor=CASE WHEN dispatched_by IS NULL THEN ? ELSE 'orchestrator' END WHERE id=?""",
                   (merged["actor"], *(merged[key] for key in ENRICH_FIELDS), merged["actor"], ident))


def _capture_source(line, event):
    return (line.device_id == event["source_device_id"]
            and store.content_hash(line.value["content"]) == event["content_sha256"])


def _enrichment_choice(event):
    return tuple(event[key] for key in ("db_n", "record_id", "target_id", "source_device_id", "content_sha256"))


def _ingest_records(db, lines, pending, state, state_path, root, lease, number, check_writer,
                    archived, archives):
    records = {}
    enrichments = {}
    replay_enrichments = []
    for line in lines:
        item = line.value
        if item is None:
            continue
        if "event" not in item:
            if line.status != "skipped":
                records.setdefault(item["id"], []).append(line)
        elif item["event"] == "enrich" and item["db_n"] == number and line.reason is None:
            by_choice = enrichments.setdefault(item["target_id"], {})
            choice = _enrichment_choice(item)
            earliest = by_choice.setdefault(choice, item)
            if (item["created_at"], item["id"]) < (earliest["created_at"], earliest["id"]):
                by_choice[choice] = item

    for record_id, group in records.items():
        if record_id in archived:
            # 전환 전에 보관된 DB에 이미 넣은 원본(상태 기록 전 중단 등으로 다시 읽힘). N+1에 다시 넣지 않는다.
            for line in group:
                line.status = "duplicate"
            continue
        fields = ("content", "created_at", "source", "actor", "session_id")
        columns = (*fields, *store.RECORD_METADATA)
        # base_actor: the actor before D29 provenance, which compares with the original line.
        selected = ", ".join("base_actor" if key == "actor" else key for key in columns)
        existing = db.execute(f"SELECT device_id, {selected} FROM records WHERE id=?", (record_id,)).fetchone()
        if existing is not None:
            source_device, *saved = existing
            evidence = []
            for event in sorted(enrichments.get(record_id, {}).values(), key=lambda e: (e["created_at"], e["id"])):
                found = [line.value for line in records.get(event["record_id"], ()) if _capture_source(line, event)]
                if found and all(item == found[0] for item in found) and _capture_duplicate(db, found[0], record_id):
                    evidence.append(found[0])
            for line in group:
                record = line.value
                values = [*(record[k] for k in fields), *store.record_metadata(record)]
                matches = values == saved
                if not matches and evidence and line.device_id == source_device:
                    # On a full rescan the row may already include the logged enrichments.
                    merged = dict(zip(columns, values))
                    for capture in evidence:
                        merged.update(_merge_enrichment({key: merged[key] for key in ENRICH_INPUT}, capture))
                    matches = list(merged.values()) == saved
                line.status = "duplicate" if matches else "quarantined"
                if not matches:
                    line.reason = "id_conflict"
            continue

        candidates = pending.get(record_id, [])
        for line in candidates:
            line.status = "held"
        distinct = {_enrichment_choice(line.value) if line.value["event"] == "enrich"
                    else json.dumps(line.value, sort_keys=True) for line in candidates}
        if len(distinct) > 1:
            for line in group:
                line.status = "held"
            continue
        event = min((line.value for line in candidates), key=lambda e: (e["created_at"], e["id"]), default=None)
        eligible = [line for line in group if event is None or _capture_source(line, event)]
        # Replay must still identify the original selected by a durable event.
        if event is not None and len({json.dumps(line.value, sort_keys=True) for line in eligible}) != 1:
            for line in group:
                line.status = "held"
            continue
        first = eligible[0]
        record = first.value
        check_writer()
        # A durable event fixes the original choice even when the candidate set changes.
        duplicate = None
        if event is None:
            for target in (db, *archives):
                duplicate = _capture_duplicate(target, record)
                if duplicate:
                    break
        if duplicate:
            target_number, = target.execute("SELECT db_n FROM db_meta").fetchone()
            event = _new_event("enrich", lease, target_number, record_id=record_id, target_id=duplicate,
                               source_device_id=first.device_id, content_sha256=store.content_hash(record["content"]))
            _append_event(root, state_path.parent, event, check_writer)
        if event is not None and event["event"] == "enrich":
            if event["db_n"] == number:
                target_id = event["target_id"]
                if not _capture_duplicate(db, record, target_id):
                    for line in group:
                        line.status = "held"
                    continue
                replay_enrichments.append((event, record))
            first.status = "duplicate"
        else:
            if event is None:
                # shortcut: estimate tokens from UTF-8 bytes until a tokenizer is available.
                event = _new_event(
                    "ingest", lease, number, record_id=record_id, source_device_id=first.device_id,
                    content_sha256=store.content_hash(record["content"]),
                    token_count=(len(record["content"].encode()) + 3) // 4,
                )
                _append_event(root, state_path.parent, event, check_writer)
            if not state["dirty"]:
                state["dirty"] = True
                lock.write_json(state_path, state)
            check_writer()
            store.apply(db, event, record, check_writer=check_writer)
            first.status = "ingested"
        for line in group:
            if line is not first:
                line.status = "duplicate" if line.value == record else "quarantined"
                if line.status == "quarantined":
                    line.reason = "id_conflict"
        for line in candidates:
            line.status = "skipped"

    def before_enrich():
        check_writer()
        if not state["dirty"]:
            state["dirty"] = True
            lock.write_json(state_path, state)

    for event, record in sorted(replay_enrichments, key=lambda pair: (pair[0]["created_at"], pair[0]["id"])):
        _enrich(db, event["target_id"], record, before_update=before_enrich)


def ingest_once(*, wait=False) -> dict:
    root = home.home().resolve()
    local = store.local_path(root, home.local_dir())
    root.mkdir(parents=True, exist_ok=True)
    local.mkdir(parents=True, exist_ok=True)
    if (root / "inbox").is_symlink():
        raise ValueError("Inbox root may not be a symlink")
    device_id = _device_id(root, local)
    stats = Counter(dict.fromkeys(COUNTERS, 0))
    state_path = local / "ingest-state.json"
    with lock.acquire(root, local, None, device_id, wait=wait) as (lease, check_lease):
        active = store.active_number(root)
        number = 0 if active is None else active

        def check_writer():
            check_lease()
            if store.active_number(root) != active:
                raise ValueError("Active DB changed while holding the lease")

        check_writer()
        if active is not None:
            store.check_snapshot_schema(root / f"agent{number}.db")
        # 02 복구: 멈춘 전환이 있으면 N에 더 적재하지 않고 먼저 마친다. 대기 원본은 다음 회차에 N+1로.
        if active is not None and (moved := rollover.resume(root, local, number, lease, check_lease)) is not None:
            return {**stats, "rollover": moved}
        path = local / f"agent{number}.db"
        if active is not None and not path.is_file():
            raise ValueError("Published DB exists but local work DB is missing; rebuild required")
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {
            "root": str(root), "files": {}, "dirty": False,
        }
        if state["root"] != str(root):
            raise ValueError("MNEME_LOCAL is already bound to another storage root")
        if not state_path.exists():
            lock.write_json(state_path, state)
        files = _snapshot_inbox(root, local, state, stats, check_writer)
        lines = [line for *_, file_lines in files for line in file_lines]
        init_lines = [line for line in lines if line.value is not None and line.value.get("event") == "init"]
        init = None
        if active is None:
            if number != 0 or len({json.dumps(line.value, sort_keys=True) for line in init_lines}) > 1:
                raise ValueError("Conflicting initialization events")
            if init_lines:
                init = init_lines[0].value
            elif not path.exists():
                size, count = store.limits()
                init = _new_event("init", lease, number, max_size_bytes=size, max_compact=count,
                                  meta_json={"version": 1})
                check_writer()
                _append_event(root, local, init, check_writer)
        check_writer()
        with store.open_work_db(number, root=root, local=local, init=init) as db, ExitStack() as stack:
            batches, _ = outputs.read_batches(root, local, stats, check_writer=check_writer)
            if outputs.restore(db, number, batches[number], state):
                state["dirty"] = True
            pending = _pending_events(db, lines, number)
            ids = {line.value["id"] for line in lines if line.value is not None
                   and "event" not in line.value and line.status != "skipped"}
            archives = []
            for n in range(number) if ids else ():
                path = local / f"agent{n}.db"
                if not path.is_file():
                    path = root / path.name
                if path.is_file():
                    uri = path.resolve().as_uri() + "?mode=ro"
                    archive = stack.enter_context(closing(sqlite3.connect(uri, uri=True)))
                    store.check_schema(archive)
                    archives.append(archive)
            archived = rollover.archived_ids(archives, ids)
            _ingest_records(db, lines, pending, state, state_path, root, lease, number, check_writer, archived, archives)
            check_writer()
            if provenance.restore(db, number, root, local, state, stats=stats, check_writer=check_writer):
                state["dirty"] = True
            for name, stat, data, complete, count, file_lines in files:
                check_writer()
                for line in file_lines:
                    if line.status == "quarantined":
                        _quarantine(local, name, line.number, line.raw, reason=line.reason)
                    if line.status in ("ingested", "duplicate", "held", "quarantined") or (
                        line.status == "skipped" and line.value is not None and "event" not in line.value
                    ):
                        stats[line.status] += 1
                    if line.status != "held" and line.number == count + 1:
                        count += 1
                state["files"][name] = {
                    "path": name, "size": stat.st_size, "mtime": stat.st_mtime_ns,
                    "content_hash": digest(data), "processed_lines": count,
                    "prefix_hash": digest(b"\n".join(complete[:count]) + (b"\n" if count else b"")),
                }
            check_writer()
            if active is None or state["dirty"]:
                store.publish(db, number, root, local, check_writer=check_writer)
                state["dirty"] = False
                stats["published"] = 1
            lock.write_json(state_path, state)
            # 02: 발행 직후 판정. 전환했으면 이후 적재는 N+1로 간다.
            try:
                if (moved := rollover.maybe_rollover(db, root, local, number, lease, check_lease)) is not None:
                    stats["rollover"] = moved
            except rollover.Blocked:
                stats["blocked"] = "compact_replay_failed"  # 전환하지 않는다. compact-status에도 남았다.
    return dict(stats)


def ingest_pending() -> dict:
    result = ingest_once(wait=True)
    if "rollover" in result and not result["read"]:
        # A resumed rollover can finish before this run reads the inbox.
        result = {"rollover": result["rollover"], **ingest_once(wait=True)}
    return result


def ingest_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="mneme ingest")
    parser.add_argument("--once", action="store_true", required=True)
    parser.parse_args(argv)
    try:
        result = ingest_pending()
    except store.LegacySchemaError as error:
        print(f"mneme ingest: {error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"mneme ingest: {type(error).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0
