"""Version 1 capture envelope (04 §1)."""
import hashlib
import json
import re
import secrets
import threading
import time
import unicodedata
import uuid
from datetime import UTC, datetime

MAX_LINE = 98304
MAX_META = 16384
REDACTION_KINDS = {"api_key", "token", "password", "private_key", "home_path"}
UUID7 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
ACTORS = ("user", "orchestrator", "unknown")
VIA = ("shortcut", "http_shortcuts", "mcp", "pwa", "transcript", "export")
_uuid_lock = threading.Lock()
_last_timestamp = -1
_uuid_counter = 0
FIELDS = {"version", "id", "created_at", "source", "actor", "session_id", "content"}
RESERVED = FIELDS | {
    "meta_json", "event", "kind", "epoch", "device_id", "ingested_at",
    "token_count", "compacted", "summary_id", "compact_no", "model",
    "prompt_version", "style", "work_style", "supersedes", "creator_version", "db_n",
    "compact_count", "max_compact", "max_size_bytes", "archived", "archived_at",
}


def uuid7() -> str:
    global _last_timestamp, _uuid_counter
    with _uuid_lock:
        timestamp = time.time_ns() // 1_000_000
        if timestamp > _last_timestamp:
            _last_timestamp = timestamp
            _uuid_counter = secrets.randbits(74)
        else:
            _uuid_counter += 1
            if _uuid_counter == 1 << 74:
                _last_timestamp += 1
                _uuid_counter = 0
        upper, lower = divmod(_uuid_counter, 1 << 62)
        return str(uuid.UUID(int=(_last_timestamp << 80) | (7 << 76) |
                             (upper << 64) | (2 << 62) | lower))


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def session_id(prefix: str, value: str) -> str:
    return prefix + (value if len((prefix + value).encode()) <= 128
                     else hashlib.sha256(value.encode()).hexdigest())


def _reject_constant(_):
    raise ValueError("invalid JSON number")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def json_object(raw: str | bytes) -> dict:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    value = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    if not isinstance(value, dict):
        raise ValueError("expected JSON object")
    return value


def encode(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _text(value, limit: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value.encode()) <= limit


def _depth(value, depth=1):
    if isinstance(value, (dict, list)):
        if depth > 8:
            raise ValueError("JSON nesting exceeds limit")
        for child in value.values() if isinstance(value, dict) else value:
            _depth(child, depth + 1)


def validate_timestamp(created):
    if not isinstance(created, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z", created
    ):
        raise ValueError("invalid timestamp")
    try:
        datetime.fromisoformat(created)
    except ValueError:
        raise ValueError("invalid timestamp") from None


def validate(envelope: dict) -> dict:
    if not isinstance(envelope, dict) or set(envelope) - FIELDS - {"meta_json"}:
        raise ValueError("invalid envelope fields")
    if not FIELDS <= envelope.keys() or type(envelope["version"]) is not int or envelope["version"] != 1:
        raise ValueError("invalid envelope version or missing field")
    ident = envelope["id"]
    if not isinstance(ident, str) or UUID7.fullmatch(ident) is None:
        raise ValueError("invalid id")
    validate_timestamp(envelope["created_at"])
    if envelope["source"] not in ("cli", "app", "mobile", "web"):
        raise ValueError("invalid source")
    if envelope["actor"] not in ACTORS:
        raise ValueError("invalid actor")
    session = envelope["session_id"]
    if not _text(session, 128) or any(unicodedata.category(c) == "Cc" for c in session):
        raise ValueError("invalid session_id")
    content = envelope["content"]
    if not _text(content, 65536) or "\0" in content:
        raise ValueError("invalid content")
    meta = envelope.get("meta_json", {"version": 1})
    if not isinstance(meta, dict) or type(meta.get("version")) is not int or meta["version"] != 1:
        raise ValueError("invalid metadata version")
    if RESERVED.intersection(meta) - {"version"}:
        raise ValueError("reserved metadata key")
    via = meta.get("via")
    if via == "transcript" and envelope["source"] != "cli":
        raise ValueError("invalid via")
    if "via" in meta and via not in VIA:
        raise ValueError("invalid via")
    if "tags" in meta:
        tags = meta["tags"]
        if not isinstance(tags, list) or len(tags) > 32 or not all(
            _text(t, 64) for t in tags
        ) or len(set(tags)) != len(tags):
            raise ValueError("invalid tags")
    if "intent" in meta and not _text(meta["intent"], 1024):
        raise ValueError("invalid intent")
    if "agent" in meta and not isinstance(meta["agent"], dict):
        raise ValueError("invalid agent")
    if "redacted" in meta:
        counts = meta["redacted"]
        if not isinstance(counts, dict) or not counts or counts.keys() - REDACTION_KINDS or any(
            type(n) is not int or n <= 0 for n in counts.values()
        ):
            raise ValueError("invalid redaction counts")
    _depth(envelope)
    if len(encode(meta)) > MAX_META or len(encode(envelope)) > MAX_LINE:
        raise ValueError("envelope exceeds size limit")
    return envelope


def make_envelope(content: str, *, source="cli", actor="user", session: str,
                  meta: dict | None = None) -> dict:
    result = {"version": 1, "id": uuid7(), "created_at": utc_now(), "source": source,
              "actor": actor, "session_id": session, "content": content}
    if meta is not None:
        result["meta_json"] = meta
    return validate(result)
