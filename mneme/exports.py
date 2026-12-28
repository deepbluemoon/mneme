"""claude.ai·ChatGPT 데이터 내보내기 ZIP에서 사용자 프롬프트만 가져온다 (00 v4 D22 ②).

ZIP은 풀지 않고 `conversations.json` 한 항목만 메모리에서 크기 상한까지 읽는다.
기록은 importer와 같은 결정적 id와 capture.record 경로(가림 → inbox)를 쓴다.
"""
import json
import os
import posixpath
import sqlite3
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from .capture import capture_disabled, capture_skipped, record
from .envelope import session_id, validate
from .importer import _existing_ids, _record_id

SERVICES = {"claude-ai": "claude-ai:", "chatgpt": "chatgpt:"}
MAX_BYTES = 512 * 1024 * 1024  # conversations.json 압축 해제 상한(MNEME_EXPORT_MAX_BYTES로 조정)
MAX_ENTRIES = 100_000
STATS = ("conversations", "prompts", "accepted", "duplicate", "skipped", "errors")


class UnsafeArchive(ValueError):
    pass


def _limit() -> int:
    value = os.environ.get("MNEME_EXPORT_MAX_BYTES")
    return int(value) if value else MAX_BYTES


def _unsafe(name: str) -> bool:
    normal = posixpath.normpath(name.replace("\\", "/"))
    return (name.startswith(("/", "\\")) or (len(name) > 1 and name[1] == ":")
            or normal == ".." or normal.startswith("../") or "\0" in name)


def read_conversations(zip_path: Path) -> bytes:
    """경로 조작 항목이 있거나 크기 상한을 넘는 ZIP은 통째로 거부한다."""
    limit = _limit()
    with zipfile.ZipFile(zip_path) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_ENTRIES or any(_unsafe(info.filename) for info in infos):
            raise UnsafeArchive("unsafe archive entry")
        matches = [i for i in infos if not i.is_dir() and posixpath.basename(i.filename) == "conversations.json"]
        if not matches:
            raise UnsafeArchive("conversations.json missing")
        target = min(matches, key=lambda i: (i.filename.count("/"), i.filename))
        if target.file_size > limit:
            raise UnsafeArchive("archive too large")
        with archive.open(target) as stream:
            data = stream.read(limit + 1)  # 머리글의 크기를 믿지 않는다
        if len(data) > limit:
            raise UnsafeArchive("archive too large")
        return data


def _time(value) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, UTC)
    if isinstance(value, str) and value:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(UTC) if result.tzinfo else result.replace(tzinfo=UTC)
    return None


def _stamp(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _chatgpt(conversation: dict):
    ident = conversation.get("conversation_id") or conversation.get("id")
    mapping, node = conversation.get("mapping"), conversation.get("current_node")
    if not isinstance(ident, str) or not isinstance(mapping, dict):
        raise ValueError("invalid ChatGPT conversation")
    if mapping and node is None:
        raise ValueError("missing ChatGPT current node")
    path, seen = [], set()
    while node is not None:  # current_node 경로만
        if not isinstance(node, str) or node in seen or not isinstance(mapping.get(node), dict):
            raise ValueError("invalid ChatGPT conversation path")
        seen.add(node)
        path.append(mapping[node])
        node = mapping[node].get("parent")
    fallback = _time(conversation.get("create_time"))
    for index, item in enumerate(reversed(path)):
        message = item.get("message")
        if not isinstance(message, dict) or (message.get("author") or {}).get("role") != "user":
            continue
        content, meta = message.get("content") or {}, message.get("metadata") or {}
        # user_editable_context(맞춤 지침)처럼 사용자가 친 말이 아닌 것과 숨김 메시지는 뺀다.
        if content.get("content_type") not in ("text", "multimodal_text") or meta.get(
                "is_visually_hidden_from_conversation"):
            continue
        text = "\n".join(p for p in content.get("parts") or [] if isinstance(p, str))
        yield (_time(message.get("create_time")) or fallback, ident,
               message.get("id") or item.get("id"), index, text)


def _claude_ai(conversation: dict):
    ident, messages = conversation.get("uuid"), conversation.get("chat_messages")
    if not isinstance(ident, str) or not isinstance(messages, list):
        raise ValueError("invalid claude.ai conversation")
    fallback = _time(conversation.get("created_at"))
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("sender") != "human":
            continue
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            text = "".join(b["text"] for b in message.get("content") or []
                           if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
        yield _time(message.get("created_at")) or fallback, ident, message.get("uuid"), index, text


def _prompts(data: bytes, service: str, stats: dict):
    try:
        conversations = json.loads(data)
    except (ValueError, RecursionError):
        stats["errors"] += 1
        return
    if not isinstance(conversations, list):
        stats["errors"] += 1
        return
    parse = _chatgpt if service == "chatgpt" else _claude_ai
    for conversation in conversations:
        stats["conversations"] += 1
        try:
            if not isinstance(conversation, dict):
                raise ValueError("invalid conversation")
            yield from list(parse(conversation))  # 대화 하나가 깨지면 그 대화만 errors
        except (ValueError, TypeError, AttributeError, OverflowError, OSError, RecursionError):
            stats["errors"] += 1


def iter_prompts(zip_path, service: str):
    """(created_at, session_id, source_uuid, text) 생성기. 깨진 대화는 건너뛴다."""
    if service not in SERVICES:
        raise ValueError("unknown service")
    stats = dict.fromkeys(STATS, 0)
    for created, ident, origin, _, text in _prompts(read_conversations(Path(zip_path)), service, stats):
        if created is not None and text.strip():
            yield _stamp(created), session_id(SERVICES[service], ident), origin, text


def _envelope(service, created, ident, origin, index, text) -> dict:
    try:
        origin = str(uuid.UUID(origin))
    except (ValueError, TypeError, AttributeError):
        origin = None
    return {
        "version": 1,
        # 같은 ZIP을 다시 넣어도 같은 id: (서비스, 대화, 메시지 uuid 또는 대화 안 위치).
        "id": _record_id(service, ident, origin, index, created),
        "source": "web",  # 모바일·웹을 구분할 수 없다(00 v4)
        "actor": "user",
        "session_id": session_id(SERVICES[service], ident),
        "created_at": _stamp(created),
        "content": text,
        "meta_json": {"version": 1, "agent": {"name": service}, "via": "export"},
    }


def import_export(zip_path, service: str, dry_run: bool = False) -> dict:
    if service not in SERVICES:
        raise ValueError("unknown service")
    stats = dict.fromkeys(STATS, 0)
    if capture_disabled():
        return stats
    try:
        data = read_conversations(Path(zip_path))
    except (OSError, zipfile.BadZipFile, ValueError):
        stats["errors"] += 1
        return stats
    try:
        seen = _existing_ids()  # 다시 가져와도 inbox에 같은 기록을 또 붙이지 않는다
    except (OSError, sqlite3.Error, ValueError):
        stats["errors"] += 1
        return stats
    for created, ident, origin, index, text in _prompts(data, service, stats):
        if not text.strip():
            stats["skipped"] += 1
            continue
        stats["prompts"] += 1
        try:
            if created is None:
                raise ValueError("missing timestamp")
            envelope = validate(_envelope(service, created, ident, origin, index, text))
        except (ValueError, OverflowError, RecursionError):
            stats["errors"] += 1
            continue
        if envelope["id"] in seen:
            stats["duplicate"] += 1
            continue
        seen.add(envelope["id"])
        if capture_skipped(envelope):
            stats["skipped"] += 1
            continue
        if dry_run:
            continue
        try:
            status = record(envelope)  # 가림 → inbox(실패 시 로컬 대기열)
        except (ValueError, RecursionError):
            stats["skipped"] += 1
            continue
        except OSError:
            stats["errors"] += 1
            continue
        stats["skipped" if status == "skipped" else "accepted"] += 1
    return stats
