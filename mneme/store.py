"""로컬 작업 DB와 닫힌 스냅샷."""
import csv
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import warnings
from contextlib import closing, contextmanager
from datetime import datetime
from itertools import chain
from pathlib import Path

from . import home
from .envelope import UUID7

DB_NAME = re.compile(r"agent(0|[1-9][0-9]*)\.db")
SCHEMA = Path(__file__).with_name("schema.sql")
MAX_SIZE_BYTES = 50_000_000
MAX_COMPACT = 2

SIGNALS = ("turn_origin", "prompt_source", "originator", "thread_source")
AGENT_FIELDS = ("name", "prompt_id", "permission_mode", "agent_type", "model", "turn_id", "target", "mode", *SIGNALS)
RECORD_METADATA = ("project", "via", "cwd", "agent", *AGENT_FIELDS[1:], "is_sidechain", "redacted", "tags", "intent",
                   "timestamp_source")
SUMMARY_METADATA = ("work_style", "supersedes", "model", "prompt_version", "tags", "intent", "project")
OTHER_PROJECT = "(기타)"  # D32: project가 없는 원본의 압축 단위
SUPERSEDED = "compact_superseded"  # applied_events 표시: 경합에서 진 compact 이벤트(회차 수·자기 복구에서 뺀다)


def limits() -> tuple[int, int]:
    """새 DB의 (max_size_bytes, max_compact). 환경변수로 바꾸고 생성 이벤트에 고정한다(02: 다음 DB부터 적용)."""
    size = os.environ.get("MNEME_MAX_SIZE_BYTES")
    count = os.environ.get("MNEME_MAX_COMPACT")
    size, count = int(size) if size else MAX_SIZE_BYTES, int(count) if count else MAX_COMPACT
    if size < 1 or count < 1:
        raise ValueError("max_size_bytes and max_compact must be at least 1")
    return size, count


def local_path(root: Path, local: Path) -> Path:
    local = local.resolve()
    if local.is_relative_to(root.resolve()):
        raise ValueError("MNEME_LOCAL must be outside MNEME_HOME")
    return local


def active_number(root: Path) -> int | None:
    numbers = []
    for path in chain(root.glob("agent*"), root.glob(".agent*.db.icloud")):
        match = DB_NAME.fullmatch(path.name)
        if match and path.is_file() and not path.is_symlink():
            numbers.append(int(match[1]))
        elif not path.name.endswith(".db.lock"):
            warnings.warn("Ignoring an unexpected agent file", stacklevel=2)
    return max(numbers, default=None)


def _check_number(db: sqlite3.Connection, number: int) -> None:
    if db.execute("SELECT db_n FROM db_meta").fetchall() != [(number,)]:
        raise ValueError("DB metadata does not match its file number")


class LegacySchemaError(ValueError):
    def __init__(self):
        super().__init__("옛 스키마: mneme rebuild 또는 다시 가져오기")


def check_schema(db: sqlite3.Connection) -> set[str]:
    columns = {row[1] for row in db.execute("PRAGMA table_info(records)")}
    outputs = {row[1] for row in db.execute("PRAGMA table_info(outputs)")}
    dispatches = {row[1] for row in db.execute("PRAGMA table_info(dispatches)")}
    if columns and (not {*SIGNALS, "is_sidechain", "base_actor", "norm_sha256", "dispatched_by", "fanout"} <= columns
                    or not {"root", "deleted_at"} <= outputs or "content_sha256" not in dispatches):
        raise LegacySchemaError()
    if {"meta_json", "style"} & columns or any(
            row[1] == "meta_json" for row in db.execute("PRAGMA table_info(db_meta)")):
        raise LegacySchemaError()
    return columns


def check_snapshot_schema(path: Path) -> None:
    """Probe for a legacy schema without changing other snapshot error handling."""
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            check_schema(db)
    except sqlite3.Error:
        pass


@contextmanager
def open_work_db(number: int, *, root=None, local=None, init=None):
    root = root if root is not None else home.home()
    local = local_path(root, local if local is not None else home.local_dir())
    local.mkdir(parents=True, exist_ok=True)
    path = local / f"agent{number}.db"
    if path.is_symlink():
        raise ValueError("Work DB may not be a symlink")
    if init is None and not path.is_file():
        raise ValueError("Work DB missing; rebuild required")
    with closing(sqlite3.connect(path)) as db:
        columns = check_schema(db)
        if db.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise ValueError("Work DB requires DELETE journaling")
        db.execute("PRAGMA foreign_keys=ON")
        if init is not None:
            # 0번은 init, N+1은 N의 rollover 이벤트로 만든다(03 §5).
            if not ((init["event"] == "init" and init["db_n"] == number)
                    or (init["event"] == "rollover" and init["next_db_n"] == number == init["db_n"] + 1)):
                raise ValueError("Unexpected DB initialization event")
            db.executescript(SCHEMA.read_text(encoding="utf-8"))
            with db:
                if db.execute("SELECT count(*) FROM db_meta").fetchone() == (0,):
                    db.execute(
                        """INSERT INTO db_meta
                           (db_n, created_at, epoch, max_compact, max_size_bytes, creator_version)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (number, init["created_at"], init["epoch"], init["max_compact"],
                         init["max_size_bytes"], creator_version(init["meta_json"])),
                    )
                    _remember(db, init)
        _check_number(db, number)
        if columns and "timestamp_source" not in columns:
            with db:
                db.execute("ALTER TABLE records ADD COLUMN timestamp_source TEXT")
        # D32: 한 회차가 프로젝트별 summary 여러 건을 만든다. 새 인덱스를 먼저 만들어 중간에 멈춰도
        # 유일 제약이 비지 않게 하고, 둘 다 없는 상태도 여기서 복구한다.
        with db:
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS records_compact_project ON records(compact_no, project)")
            db.execute("DROP INDEX IF EXISTS records_compact_no")
        yield db


def event_digest(event: dict) -> str:
    """정규화한 이벤트 JSON의 SHA-256. 경합 패자 표시는 이 값이 같은 재전송만 건너뛴다."""
    return content_hash(json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def input_digest(text, *, min_chars=20) -> str | None:
    """Whitespace-collapsed SHA-256 with D29's instruction length cutoff by default."""
    if not isinstance(text, str):
        return None
    normal = " ".join(text.split())
    return hashlib.sha256(normal.encode("utf-8")).hexdigest() if len(normal) >= min_chars else None


def _remember(db: sqlite3.Connection, event: dict) -> None:
    db.execute("INSERT INTO applied_events VALUES (?, ?)", (event["id"], json.dumps(event)))


USER_FORGET = "user_forget"
EXCLUSION_REASONS = ("external_import", "orchestrator_marker", "orchestrator_copy", USER_FORGET)


def has_exclusions(db) -> bool:
    return db.execute("PRAGMA table_info(exclusions)").fetchone() is not None


def visible(db) -> str:
    # Older snapshots have no exclusions. Migrate lazily on the first correction.
    if has_exclusions(db):
        return "id NOT IN (SELECT target_id FROM exclusions)"
    return "1"


def correction_order(event):
    return event["created_at"], event["id"]


def project_aliases(db):
    if not db.execute("PRAGMA table_info(project_aliases)").fetchone():
        return {}
    return dict(db.execute("SELECT old, new FROM project_aliases"))


def set_aliases(db, aliases):
    if not aliases and not project_aliases(db):
        return
    db.execute("CREATE TABLE IF NOT EXISTS project_aliases (old TEXT PRIMARY KEY, new TEXT NOT NULL) WITHOUT ROWID")
    db.execute("DELETE FROM project_aliases")
    db.executemany("INSERT INTO project_aliases VALUES (?, ?)", sorted(aliases.items()))


def change_alias(aliases, old, new):
    names = (old,) if new is None else (old, new)
    if old == OTHER_PROJECT or any(not isinstance(name, str) or not name.strip()
                                   or not name.isprintable() or len(name.encode()) > 1024 for name in names):
        raise ValueError("Invalid project name")
    if new is None:
        aliases.pop(old, None)
    elif new in aliases or old == new or old in aliases.values():
        raise ValueError("Project alias chains and cycles are not allowed")
    else:
        aliases[old] = new


def apply_alias(db, event):
    prior = db.execute("SELECT event_json FROM applied_events WHERE id=?", (event["id"],)).fetchone()
    if prior:
        if json.loads(prior[0]) != event:
            raise ValueError("Conflicting alias event ID")
        return
    aliases = project_aliases(db)
    change_alias(aliases, event["old"], event["new"])
    set_aliases(db, aliases)
    _remember(db, event)


def summary_alias_sources(db):
    return {ident: json.loads(sources) for ident, sources in db.execute("""
        SELECT json_extract(event_json, '$.summary.id'),
               json_extract(event_json, '$.summary.meta_json.alias_sources')
        FROM applied_events WHERE json_type(event_json, '$.summary.meta_json.alias_sources') = 'object'
    """)}


def apply_correction(db, event):
    db.execute("""CREATE TABLE IF NOT EXISTS exclusions (
        target_id TEXT PRIMARY KEY REFERENCES records(id),
        reason TEXT NOT NULL
    ) WITHOUT ROWID""")
    if not db.execute("SELECT 1 FROM records WHERE id=? AND kind='record'", (event["target_id"],)).fetchone():
        raise ValueError("Missing correction target")
    if event["action"] == "include":
        db.execute("DELETE FROM exclusions WHERE target_id=?", (event["target_id"],))
    else:
        db.execute("""INSERT INTO exclusions VALUES (?, ?)
                      ON CONFLICT(target_id) DO UPDATE SET reason=excluded.reason
                      WHERE excluded.reason = ?""", (event["target_id"], event["reason"], USER_FORGET))
    _remember(db, event)


def _text_fields(meta: dict, fields: tuple[str, ...]) -> tuple:
    if any(not isinstance(meta[key], str) for key in fields if key in meta):
        raise ValueError("Metadata field must be text")
    return tuple(meta.get(key) for key in fields)


def creator_version(meta: dict) -> str | None:
    if (meta.keys() - {"version", "creator_version"}
            or type(meta.get("version")) is not int or meta["version"] != 1):
        raise ValueError("Unknown or unsupported DB metadata")
    version, = _text_fields(meta, ("creator_version",))
    return version


def _tags(meta: dict) -> str | None:
    if "tags" not in meta:
        return None
    tags = meta["tags"]
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise ValueError("Invalid metadata tags")
    output = io.StringIO()
    csv.writer(output).writerow(tags)
    return output.getvalue().removesuffix("\r\n")


def record_metadata(record: dict) -> tuple:
    """Return values in RECORD_METADATA order from a validated envelope."""
    meta = record.get("meta_json", {})
    agent = meta.get("agent", {})
    if meta.keys() - {"version", "project", "via", "cwd", "agent", "redacted", "tags", "intent", "timestamp_source"}:
        raise ValueError("Unknown record metadata key")
    if not isinstance(agent, dict) or agent.keys() - set(AGENT_FIELDS) - {"is_sidechain"}:
        raise ValueError("Unknown or invalid agent metadata key")
    if "is_sidechain" in agent and not isinstance(agent["is_sidechain"], bool):
        raise ValueError("Invalid sidechain flag")
    if "timestamp_source" in meta and (
        meta["timestamp_source"] != "cursor_composer" or meta.get("via") != "transcript"
        or agent.get("name") != "cursor" or not record["session_id"].startswith("cursor:")
    ):
        raise ValueError("Invalid timestamp source")
    counts = meta.get("redacted", {})
    redacted = ",".join(f"{key}:{counts[key]}" for key in sorted(counts)) or None
    return (*_text_fields(meta, ("project", "via", "cwd")), *_text_fields(agent, AGENT_FIELDS),
            agent.get("is_sidechain"), redacted, _tags(meta), *_text_fields(meta, ("intent", "timestamp_source")))


def summary_metadata(meta: dict) -> tuple:
    """Return values in SUMMARY_METADATA order from a Compact event."""
    if (meta.keys() - (set(SUMMARY_METADATA) | {"version", "style", "alias_sources"})
            or type(meta.get("version")) is not int or meta["version"] != 1):
        raise ValueError("Unknown or unsupported summary metadata")
    # 이전 이벤트를 재생할 때 말투 지침은 검증만 하고 작업 방식으로 옮기지 않는다.
    _text_fields(meta, ("style",))
    replaced = meta.get("supersedes", [])
    if (not isinstance(replaced, list)
            or not all(isinstance(ident, str) and UUID7.fullmatch(ident) for ident in replaced)
            or len(replaced) != len(set(replaced))):
        raise ValueError("Invalid supersedes metadata")
    sources = meta.get("alias_sources", {})
    if not isinstance(sources, dict):
        raise ValueError("Invalid alias sources")
    for name, ident in sources.items():
        change_alias({}, name, None)
        if ident is not None and (not isinstance(ident, str) or not UUID7.fullmatch(ident) or ident in replaced):
            raise ValueError("Invalid alias source ID")
    work_style, model, prompt_version, intent, project = _text_fields(
        meta, ("work_style", "model", "prompt_version", "intent", "project"))
    # project가 없는 옛 이벤트(D32 전, 전체 한 건)는 NULL로 재생한다.
    return work_style, ",".join(replaced) or None, model, prompt_version, _tags(meta), intent, project


def apply(db: sqlite3.Connection, event: dict, record: dict, *, check_writer=None) -> bool:
    """한 ingest 이벤트를 반영하고 새 원본이 추가되었는지 반환한다."""
    if (event["event"] != "ingest" or event["record_id"] != record["id"]
            or event["content_sha256"] != content_hash(record["content"])):
        raise ValueError("Ingest event does not match its record")
    _check_number(db, event["db_n"])
    with db:
        prior = db.execute("SELECT event_json FROM applied_events WHERE id=?", (event["id"],)).fetchone()
        if prior is not None:
            if json.loads(prior[0]) != event:
                raise ValueError("Conflicting event ID")
            return False
        meta = record_metadata(record)
        work_date = datetime.fromisoformat(record["created_at"]).astimezone().date().isoformat()
        cursor = db.execute(
            f"""INSERT INTO records
               (id, kind, created_at, ingested_at, source, actor, base_actor, norm_sha256, fanout,
                session_id, work_date, device_id, epoch, content, token_count, {", ".join(RECORD_METADATA)})
               VALUES (?, 'record', ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, {", ".join("?" for _ in meta)})
               ON CONFLICT(id) DO NOTHING""",
            (record["id"], record["created_at"], event["created_at"], record["source"],
             record["actor"], record["actor"], input_digest(record["content"]), record["session_id"], work_date,
             event["source_device_id"], event["epoch"], record["content"], event["token_count"], *meta),
        )
        _remember(db, event)
        db.execute("UPDATE db_meta SET epoch=max(epoch, ?)", (event["epoch"],))
        if check_writer is not None:
            check_writer()
        return cursor.rowcount == 1


def is_resummary(event):
    """재요약은 정정 ID를 확인 처리하고 기존 원본의 summary_id는 그대로 둔다."""
    if "summary_session" in event:
        session = event["summary_session"]
        if ("resummarized" not in event or event.get("multi_session") or not isinstance(session, str)
                or not session.isprintable() or not 0 < len(session.encode()) <= 128):
            raise ValueError("Invalid summary session")
    if "resummarized" not in event:
        return False
    periods = event.get("period_ids", [])
    if not isinstance(periods, list) or not all(isinstance(i, str) and UUID7.fullmatch(i) for i in periods):
        raise ValueError("Invalid summary periods")
    ids = event["resummarized"]
    meta = event["summary"]["meta_json"]
    if (event["compacted"] != [] or not isinstance(ids, list) or not ids
            or not all(isinstance(i, str) and UUID7.fullmatch(i) for i in ids)
            or len(ids) != len(set(ids)) or not meta.get("project")
            or not (meta.get("supersedes") or (isinstance(meta.get("alias_sources"), dict)
                                              and any(meta["alias_sources"].values())))):
        raise ValueError("Invalid resummarization")
    return True


def resummary_events(db):
    # Older exclusions predate the marker. Resolve their original summary without rewriting the inbox.
    events = []
    for raw, in db.execute("""SELECT event_json FROM applied_events
                              WHERE event_json LIKE '%"reclassify"%' OR event_json LIKE '%"resummarized"%'
                              ORDER BY id"""):
        event = json.loads(raw)
        if event["event"] == "reclassify" and "resummarize" not in event:
            row = db.execute("""SELECT summary_id FROM records
                                WHERE id=? AND compacted=1""", (event["target_id"],)).fetchone()
            if row:
                event["resummarize"] = row[0]
                event["legacy"] = True
        if "resummarize" in event or "resummarized" in event:
            events.append(event)
    return events


def apply_compact(db: sqlite3.Connection, event: dict, *, check_writer=None, omitted=None) -> bool:
    """한 compact 이벤트를 트랜잭션 하나로 반영한다(03 §5). 이미 반영했으면 False."""
    if event["event"] != "compact":
        raise ValueError("Not a compact event")
    _check_number(db, event["db_n"])
    summary, targets = event["summary"], event["compacted"]
    if not is_resummary(event) and (not targets or len(set(targets)) != len(targets)):
        raise ValueError("Invalid compact targets")
    sessions = {event["summary_session"]} if "summary_session" in event else set()
    if omitted:
        # Keep the original summary's session even when rebuild drops some inputs.
        sessions.update(omitted[ident] for ident in targets if ident in omitted)
        targets = [ident for ident in targets if ident not in omitted]
    with db:
        prior = db.execute("SELECT event_json FROM applied_events WHERE id=?", (event["id"],)).fetchone()
        if prior is not None:
            if json.loads(prior[0]) != event:
                raise ValueError("Conflicting event ID")
            return False
        marks = ",".join("?" * len(targets))
        sessions.update(row[0] for row in db.execute(
            f"SELECT DISTINCT session_id FROM records WHERE kind='record' AND compacted=0 AND id IN ({marks})",
            targets,
        ))
        found, = db.execute(
            f"SELECT count(*) FROM records WHERE kind='record' AND compacted=0 AND id IN ({marks})", targets,
        ).fetchone()
        if found != len(targets):
            raise ValueError("Compact targets are missing or already compacted")
        if "multi_session" in event and event["multi_session"] is not True:
            raise ValueError("Invalid multi_session flag")
        if event.get("multi_session"):
            sessions.add(None)  # D32: 다른 세션의 내용(이전 summary·지침)을 담았다. 세션 전용 조회에서 뺀다.
        meta = summary_metadata(summary["meta_json"])
        project = meta[SUMMARY_METADATA.index("project")]
        # 같은 compact_no는 한 실행(같은 기기·epoch)의 서로 다른 프로젝트만 함께 둔다. 옛 단일 요약은 혼자다.
        for device, epoch, other in db.execute(
                "SELECT device_id, epoch, project FROM records WHERE kind='summary' AND compact_no=?",
                (event["compact_no"],)):
            if (device, epoch) != (event["device_id"], event["epoch"]) or other is None or project is None:
                raise ValueError("Compact number already used by another run")
        db.execute(
            f"""INSERT INTO records
               (id, kind, created_at, ingested_at, source, actor, session_id, device_id,
                epoch, content, token_count, compact_no, {", ".join(SUMMARY_METADATA)})
               VALUES (?, 'summary', ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, {", ".join("?" for _ in meta)})""",
            (summary["id"], summary["created_at"], event["created_at"],
             next(iter(sessions)) if len(sessions) == 1 else None, event["device_id"], event["epoch"],
             summary["content"], summary["token_count"], event["compact_no"], *meta),
        )
        db.execute(f"UPDATE records SET compacted=1, summary_id=? WHERE id IN ({marks})",
                   (summary["id"], *targets))
        _remember(db, event)
        db.execute(
            """UPDATE db_meta SET epoch=max(epoch, ?), compact_count=(
                   SELECT count(DISTINCT json_extract(event_json, '$.compact_no')) FROM applied_events
                   WHERE json_extract(event_json, '$.event')='compact'
                     AND json_type(event_json, '$.resummarized') IS NULL
                     AND json_extract(event_json, '$.db_n')=?)""",
            (event["epoch"], event["db_n"]),
        )
        if check_writer is not None:
            check_writer()
        return True


def verify_snapshot(path: Path, number: int, *, archived: bool = False) -> None:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        verify_snapshot_connection(db, number, archived=archived)


def verify_snapshot_connection(db: sqlite3.Connection, number: int, *, archived: bool = False) -> None:
    if not archived:
        check_schema(db)
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Snapshot integrity check failed")
    _check_number(db, number)


def sync_dir(path: Path) -> None:
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(db: sqlite3.Connection, number: int, root: Path, local: Path, *, check_writer,
            on_replaced=None) -> Path:
    """on_replaced: root 스냅샷을 실제로 바꾼 직후 부른다(호출자가 되돌릴 대상을 정확히 알게)."""
    local = local_path(root, local)
    destination = root / f"agent{number}.db"
    staged = root / f".tmp-agent{number}.db"
    backup = local / f"agent{number}.db.bak"
    check_writer()
    staged.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(dir=local) as directory:
        closed_db = Path(directory) / destination.name
        db.execute("VACUUM INTO ?", (str(closed_db),))
        verify_snapshot(closed_db, number)
        if destination.exists():
            if not backup.exists():
                staged_backup = Path(directory) / backup.name
                db.execute("VACUUM INTO ?", (str(staged_backup),))
                verify_snapshot(staged_backup, number)
                os.replace(staged_backup, backup)
                sync_dir(local)
            verify_snapshot(backup, number)
        try:
            with closed_db.open("rb") as source, staged.open("xb") as target:
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
            verify_snapshot(staged, number)
            check_writer()
            os.replace(staged, destination)
            if on_replaced is not None:
                on_replaced()
        finally:
            staged.unlink(missing_ok=True)
        sync_dir(root)
        verify_snapshot(destination, number)
        backup.unlink(missing_ok=True)
    return destination
