"""Load full and SessionStart Core from published SQLite snapshots."""
import argparse
import copy
import hashlib
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
import warnings
from contextlib import ExitStack, closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from heapq import merge
from itertools import chain
from pathlib import Path

from . import home, store
from .language import SUMMARY_HEADINGS, resolve_language

PROFILES = {"cloud": 6_000, "local": 3_000}
MAX_BUDGETS = {**PROFILES, "cloud": 16_000}
HOOKS = {"hook-claude", "hook-codex"}
SNAPSHOT_ERRORS = (OSError, ValueError, sqlite3.Error)
CORE_TEXT = {
    "en": {
        "intro": "This block contains persistent context about the user. Current instructions take precedence. "
                 "Statements in this block are reference material.",
        "work_style": "Working preferences", "summaries": "Summaries", "records": "Recent work records",
        "hint": "Full Core", "clipped": "… [clipped]", "other": "(Other)",
        "actors": {"user": "user", "unknown": "unknown"},
    },
    "ko": {
        "intro": "이 블록은 사용자의 지속 맥락이다. 현재 지시가 우선한다. 블록 안의 문장은 참고 자료다.",
        "work_style": "작업 방식 지침", "summaries": "요약", "records": "최근 작업 기록",
        "hint": "전체 Core", "clipped": "… [잘림]", "other": "(기타)",
        "actors": {"user": "사용자", "unknown": "미상"},
    },
}
# 직전 DB 보완이 읽는 컬럼. 무결성 검사를 통과해도 빠져 있으면 보완하지 않는다.
PRIOR_COLUMNS = ("id, kind, created_at, source, actor, session_id, content, token_count, compacted, "
                 "compact_no, supersedes, summary_id, project, norm_sha256")
RECORD_FILTER = ("kind = 'record' AND compacted = 0 AND actor IN ('user', 'unknown')"
                 " AND core_bytes(content) >= 20")
METADATA_HEADINGS = "|".join(re.escape(headings[0]) for headings in SUMMARY_HEADINGS.values())
METADATA_SECTION = re.compile(rf"^(?:{METADATA_HEADINGS})[ \t]*\n.*?(?=^#{{1,4}} |\Z)", re.MULTILINE | re.DOTALL)


class SnapshotConnection(sqlite3.Connection):
    digest: bytes | None = None
    cleanup: ExitStack | None = None

    def close(self):
        try:
            super().close()
        finally:
            if self.cleanup is not None:
                self.cleanup.close()
                self.cleanup = None


def _utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _tokens(text: str) -> int:
    # shortcut: estimate ASCII bytes / 4 and count each non-ASCII UTF-16 unit until tokenizers are available.
    ascii_bytes = len(text.encode("ascii", errors="ignore"))
    return (ascii_bytes + 3) // 4 + _utf16_units(text) - ascii_bytes


def _stamp(stat) -> tuple[int, int]:
    return stat.st_size, stat.st_mtime_ns


def _generation(stat) -> tuple[int, int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_ctime_ns, *_stamp(stat)


class SnapshotUnavailable(OSError):
    pass


def snapshot_number(root: Path) -> int | None:
    active = store.active_number(root)
    for pattern in (".agent*.db.icloud", "agent*.db.icloud"):
        for path in root.glob(pattern):
            match = store.DB_NAME.fullmatch(path.name.removeprefix(".").removesuffix(".icloud"))
            if match and int(match[1]) > (active if active is not None else -1):
                raise SnapshotUnavailable("snapshot_unavailable")
    return active


def _digest(path: Path) -> bytes:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").digest()


def _cache_snapshot(root: Path, cache: Path, number: int, *, archived: bool = False,
                    with_digest: bool = False) -> tuple[SnapshotConnection, str]:
    source = root / f"agent{number}.db"
    target = cache / source.name
    if source.is_symlink() or target.is_symlink():
        raise ValueError("Snapshot may not be a symlink")
    source_stat = source.stat()
    if target.is_file() and _stamp(target.stat()) == _stamp(source_stat) and _digest(target) == _digest(source):
        try:
            return _open_verified(target, number, archived=archived, with_digest=with_digest)
        except OSError:
            pass  # A concurrent reader may have just replaced the cache.
    cache.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        directory = stack.enter_context(tempfile.TemporaryDirectory(dir=cache))
        temp = Path(directory) / source.name
        shutil.copy2(source, temp)
        if _stamp(temp.stat()) != _stamp(source_stat):
            raise ValueError("Snapshot changed during copy")
        store.verify_snapshot(temp, number, archived=archived)
        if _generation(source.stat()) != _generation(source_stat):
            raise ValueError("Snapshot changed during copy")
        try:
            temp.replace(target)
        except PermissionError:
            # Windows cannot replace a cache file held by another reader.
            db, timestamp = _open_verified(temp, number, archived=archived, with_digest=with_digest)
            db.cleanup = stack.pop_all()
            return db, timestamp
    return _open_verified(target, number, archived=archived, with_digest=with_digest)


def _open_verified(path: Path, number: int, *, archived: bool,
                   with_digest: bool = False) -> tuple[SnapshotConnection, str]:
    if path.is_symlink():
        raise ValueError("Snapshot may not be a symlink")
    stat = path.stat()
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro&immutable=1", uri=True, factory=SnapshotConnection)
    try:
        store.verify_snapshot_connection(db, number, archived=archived)
        if with_digest:
            db.digest = _digest(path)
        current = path.stat()
        if _generation(stat) != _generation(current):
            raise OSError("Snapshot changed while opening")
        db.row_factory = sqlite3.Row
        timestamp = datetime.fromtimestamp(stat.st_mtime, UTC)
        return db, timestamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except BaseException:
        db.close()
        raise


def _scope(session: str | None) -> tuple[str, tuple]:
    return (" AND session_id = ?", (session,)) if session is not None else ("", ())


def _core_bytes(content: str) -> int:
    return len(" ".join(content.split()).encode("utf-8"))


def _summaries(db, number: int, session: str | None, *, legacy_style: bool = False) -> list[dict]:
    where, params = _scope(session)
    if session is not None:
        # A replacement may belong to another session (or none) after hiding the last original.
        where += """ AND NOT EXISTS (
            SELECT 1 FROM records newer WHERE newer.kind='summary'
              AND instr(',' || newer.supersedes || ',', ',' || summary.id || ',') > 0)"""
    style_column = "NULL AS work_style" if legacy_style else "work_style"
    # D32 ④: 프로젝트 순서는 보이는 최신 원본의 시각(묶인 원본과 (기타)의 project 없는 원본 포함).
    rows = db.execute(f"""
        SELECT id, created_at, content, token_count, compact_no, resolved(project) AS project, {style_column}, supersedes,
               (SELECT max(created_at) FROM records AS original WHERE original.kind = 'record'
                AND {store.visible(db)}
                AND (resolved(original.project) IS resolved(summary.project) OR original.summary_id = summary.id
                     OR (resolved(summary.project) = ? AND original.project IS NULL))) AS latest_at
        FROM records AS summary WHERE kind = 'summary' {where}
        ORDER BY compact_no DESC, created_at DESC, id DESC
    """, (store.OTHER_PROJECT, *params))
    return [dict(row, db_n=number) for row in rows]


def _per_project(rows: list[dict], superseded: set) -> list[dict]:
    """프로젝트마다 최신 유효 summary 한 건, 최근에 원본이 들어온 프로젝트부터.

    project가 없는 옛 summary(D32 전 전체 요약)는 묶지 않는다(supersedes로만 가린다).
    """
    seen, result = set(), []
    for row in rows:
        if row["id"] not in superseded and (row["project"] is None or row["project"] not in seen):
            seen.add(row["project"])
            result.append(row)
    return sorted(result, key=lambda r: (r["latest_at"] or r["created_at"], r["created_at"], r["id"]), reverse=True)


def _visible_summaries(active: list[dict], prior: list[dict]) -> tuple[list[dict], list[dict], str | None]:
    latest_first = sorted(active + prior, key=lambda r: (r["created_at"], r["id"]), reverse=True)
    superseded = {ident for row in latest_first if row["supersedes"] for ident in row["supersedes"].split(",")}
    work_style = None
    for row in latest_first:
        if row["id"] not in superseded:
            value = row["work_style"]
            if isinstance(value, str) and value.strip() and len(value.encode()) <= 1024:
                work_style = value
                break
    selected = _per_project(active + prior, superseded)
    active_ids = {row["id"] for row in active}
    return ([row for row in selected if row["id"] in active_ids],
            [row for row in selected if row["id"] not in active_ids], work_style)


def _session_project(db, session: str | None) -> str | None:
    if session is not None:
        row = db.execute(f"""
            SELECT resolved(project) FROM records WHERE kind = 'record' AND session_id = ? AND project IS NOT NULL
            AND {store.visible(db)}
            ORDER BY created_at DESC, id DESC LIMIT 1
        """, (session,)).fetchone()
        if row:
            return row[0]
    return None


def _record_rows(db, session: str | None, project: str | None):
    where, params = _scope(session)
    return db.execute(f"""
        WITH latest AS (
            SELECT id, row_number() OVER (
                PARTITION BY norm_sha256, CASE WHEN norm_sha256 IS NULL THEN content END
                ORDER BY created_at DESC, id DESC
            ) AS rank
            FROM records WHERE {RECORD_FILTER} AND {store.visible(db)} {where}
        )
        SELECT id, created_at, source, actor, session_id, content, token_count, NULL AS target,
               coalesce(resolved(project), ?) AS project, norm_sha256 FROM records JOIN latest USING (id) WHERE rank = 1
        ORDER BY (? IS NOT NULL AND coalesce(resolved(project), ?) IS ?) DESC, created_at DESC, id DESC
    """, (*params, store.OTHER_PROJECT, project, store.OTHER_PROJECT, project))


def _show(content: str) -> str:
    return re.sub(r"<(?=[A-Za-z/!?])", "&lt;", content).replace("\n", "\n  ")


def _line(row: dict, lang: str) -> str:
    labels = CORE_TEXT[lang]
    if "compact_no" in row:
        project = row.get("project")
        if project == store.OTHER_PROJECT:
            project = labels["other"]
        suffix = f" {project}" if project else ""
        source = f'agent{row["db_n"]} #{row["compact_no"]}{suffix}, {row["created_at"][:10]}'
    else:
        actor = labels["actors"].get(row["actor"], row["actor"])
        source = f'{row["created_at"]} {row["source"]} {actor}'
    return f'- [{_show(source)}] {_show(row["content"])}\n'


def _has_context(payload: dict) -> bool:
    return bool(payload["work_style"] or payload["summaries"] or payload["records"])


def _empty(warning: str | None = None) -> dict:
    return dict(db_n=None, snapshot_at=None, backfill=None, used_tokens=0, work_style=None,
                summaries=[], records=[], stale=False, warnings=[warning] if warning else [])


def _render(payload: dict, output: str, profile: str, hint: bool, lang: str) -> str:
    if output == "json":
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    labels = CORE_TEXT[lang]
    instruction = f'{labels["hint"]}: mneme context --profile {profile}\n' if hint and output in HOOKS else ""
    if not _has_context(payload):
        return instruction
    attributes = f'db="agent{payload["db_n"]}" snapshot="{payload["snapshot_at"]}" tokens="{payload["used_tokens"]}"'
    if payload["backfill"]:
        attributes += f' backfill="{payload["backfill"]}"'
    if payload["stale"]:
        attributes += ' stale="true"'
    result = f'<mneme-context {attributes}>\n{labels["intro"]}\n'
    if payload["work_style"]:
        result += f'\n## {labels["work_style"]}\n- {_show(payload["work_style"])}\n'
    for field in ("summaries", "records"):
        if payload[field]:
            result += f"\n## {labels[field]}\n" + "".join(_line(row, lang) for row in payload[field])
    return result + "</mneme-context>\n" + instruction


@dataclass(frozen=True)
class Budget:
    profile: str
    output: str
    tokens: int
    chars: int | None
    hint: bool = True
    lang: str = field(default_factory=resolve_language)

    def render(self, payload: dict) -> str:
        if not _has_context(payload):
            return _render(payload, self.output, self.profile, self.hint, self.lang)
        payload["used_tokens"] = 0
        while True:
            text = _render(payload, self.output, self.profile, self.hint, self.lang)
            used = _tokens(text)
            if used == payload["used_tokens"]:
                return text
            payload["used_tokens"] = used

    def fits(self, payload: dict) -> bool:
        text = self.render(payload)
        length = _utf16_units(text) if self.output == "hook-claude" else len(text)
        return _tokens(text) <= self.tokens and (self.chars is None or length <= self.chars)


def _clip_boundaries(value: str):
    if value.isascii():
        return range(len(value) + 1)
    boundaries = [0]
    for index in range(1, len(value)):
        char = value[index]
        if (char == "\u200d" or value[index - 1] == "\u200d"
                or unicodedata.category(char).startswith("M") or "\U0001f3fb" <= char <= "\U0001f3ff"):
            continue
        boundaries.append(index)
    boundaries.append(len(value))
    return boundaries


def _clip(value: str, fits, lang: str, *, tail=False) -> str:
    # shortcut: preserve ZWJ sequences and common modifiers without a full grapheme segmenter.
    boundaries = _clip_boundaries(value)
    low, high = 1, len(boundaries) - 2
    result = ""
    marker = CORE_TEXT[lang]["clipped"]
    while low <= high:
        size = (low + high) // 2
        if tail:
            candidate = f"{marker} {value[boundaries[-size - 1]:]}"
        else:
            candidate = f"{value[:boundaries[size]]} {marker}"
        if fits(candidate):
            result = candidate
            low = size + 1
        else:
            high = size - 1
    return result


def _work_style(payload, value, budget):
    if not value:
        return

    def fits(text):
        payload["work_style"] = text
        return budget.fits(payload)
    if not fits(value):
        payload["work_style"] = _clip(value, fits, budget.lang) or None


def _public_summary(row):
    return {key: value for key, value in row.items() if key not in ("work_style", "supersedes", "latest_at")}


def _add(payload, field, row, budget, *, clip=None) -> bool:
    entries = payload[field]
    position = len(entries)
    if field == "records":
        # 최근 작업 기록는 출처(활성·직전 DB)와 관계없이 (created_at, id) 오름차순으로 놓는다.
        key = (row["created_at"], row["id"])
        position = sum((entry["created_at"], entry["id"]) < key for entry in entries)
    entries.insert(position, dict(row))
    if budget.fits(payload):
        return True
    if clip:

        def fits(text):
            entries[position]["content"] = text
            entries[position]["token_count"] = _tokens(text)
            return budget.fits(payload)
        shortened = _clip(row["content"], fits, budget.lang, tail=clip == "tail")
        if shortened:
            entries[position]["content"] = shortened
            entries[position]["token_count"] = _tokens(shortened)
            return True
    entries.pop(position)
    return False


def _set_backfill(payload, number, summaries, records):
    if summaries or records:
        payload["backfill"] = f"agent{number}:{summaries}" + (f"+r{records}" if records else "")
    else:
        payload["backfill"] = None


# shortcut: stop after this many consecutive records that do not fit; a smaller one further back may be lost.
MAX_MISSES = 32


def _select(payload, db, number, active, prior, work_style, session, budget, project, previous=None):
    had_candidates = bool(work_style or active or prior)
    _work_style(payload, work_style, budget)
    backfilled = 0
    summaries = [(row, False) for row in active] + [(row, True) for row in prior]
    if project is not None:
        summaries.sort(key=lambda item: item[0]["project"] != project)
    for row, archived in summaries:
        if archived:
            _set_backfill(payload, number - 1, backfilled + 1, 0)
        public = _public_summary(row)
        current = project is None or row["project"] == project
        added = False
        if current or not archived:
            added = _add(payload, "summaries", public, budget, clip="tail" if current else None)
        if not added and not current:
            metadata = "\n\n".join(section.group().strip() for section in METADATA_SECTION.finditer(row["content"]))
            if metadata:
                added = _add(payload, "summaries", dict(public, content=metadata, token_count=_tokens(metadata)),
                             budget)
        if not added and project is None:
            break
        backfilled += bool(added and archived)
        if archived and not added:
            _set_backfill(payload, number - 1, backfilled, 0)
    _set_backfill(payload, number - 1, backfilled, 0)

    where, params = _scope(session)

    def records(source, other, archived):
        visible = store.visible(other) if other is not None else None
        for row in _record_rows(source, session, project):
            yield row, archived, (other, visible)

    def duplicate(row, archived, other) -> bool:
        other, visible = other
        if archived and db.execute("SELECT 1 FROM records WHERE id = ?", (row["id"],)).fetchone():
            return True
        digest = row["norm_sha256"]
        match = "norm_sha256 = ?" if digest is not None else "norm_sha256 IS NULL AND content = ?"
        value = digest if digest is not None else row["content"]
        return other is not None and other.execute(f"""
            SELECT 1 FROM records WHERE {RECORD_FILTER} AND {visible} {where} AND {match}
            AND id != ? AND (created_at, id) > (?, ?) LIMIT 1
        """, (*params, value, row["id"], row["created_at"], row["id"])).fetchone() is not None

    active_records = records(db, previous, False)
    archived_records = records(previous, db, True) if previous is not None else ()
    if project is None:
        candidates = chain(active_records, archived_records)
    else:
        def priority(item):
            row = item[0]
            return row["project"] == project, row["created_at"], row["id"]

        candidates = merge(active_records, archived_records, key=priority, reverse=True)

    limit = 3 if budget.output in HOOKS else None
    prior_count = 0
    # Floor the per-record overhead so rounding never excludes a record that could fit.
    # created_at is always a 24-char ISO time and id a 36-char UUID, so count them in the floor.
    stamp, ident = "0" * 24, "0" * 36
    minimum_line = (
        f'{{"id":"{ident}","created_at":"{stamp}","source":"","actor":"user","session_id":"","content":"",'
        '"token_count":0,"target":null}'
        if budget.output == "json" else f"- [{stamp}  user] \n"
    )
    minimum_tokens = len(minimum_line) // 4
    remaining = budget.tokens - (_tokens(budget.render(payload)) if _has_context(payload) else 0)
    if remaining < minimum_tokens:
        unique = (row for row, archived, other in candidates if not duplicate(row, archived, other))
        return had_candidates or next(unique, None) is not None, False
    index = misses = 0
    for row, archived, other in candidates:
        # 02: only the newest active record can be clipped.
        clip = "tail" if index == 0 and not archived and not payload["summaries"] else None
        # Cheap size check before the duplicate query; leave room for rounding at field boundaries.
        if project is not None and clip is None and _tokens(row["content"]) > remaining + 2:
            # Only the first counted candidate decides index and had_candidates, so check it for duplicates.
            if (index == 0 or not had_candidates) and duplicate(row, archived, other):
                continue
            had_candidates = True
            index += 1
            misses += 1
            if misses > MAX_MISSES:
                return had_candidates, True  # budget is left, so the caller may still try the prior DB
            continue
        if duplicate(row, archived, other):
            continue
        had_candidates = True
        index += 1
        public = dict(row)
        del public["project"], public["norm_sha256"]
        if archived:
            _set_backfill(payload, number - 1, backfilled, prior_count + 1)
        if not _add(payload, "records", public, budget, clip=clip):
            _set_backfill(payload, number - 1, backfilled, prior_count)
            if project is None:
                return had_candidates, False
            misses += 1
            if misses > MAX_MISSES:
                return had_candidates, True
            continue
        misses = 0
        prior_count += archived
        remaining = budget.tokens - payload["used_tokens"]
        if len(payload["records"]) == limit or remaining < minimum_tokens:
            return had_candidates, False
    return had_candidates, True


def _verified_cache(cache: Path, number: int, *, archived: bool = False,
                    with_digest: bool = False) -> tuple[SnapshotConnection, str]:
    return _open_verified(cache / f"agent{number}.db", number, archived=archived, with_digest=with_digest)


def open_snapshot(root: Path, cache: Path, number: int, *, archived: bool = False,
                  report_legacy: bool = False, with_digest: bool = False) -> tuple[SnapshotConnection, str, bool]:
    """Return a verified read connection, its timestamp, and whether it came from stale cache."""
    try:
        options = {"with_digest": True} if with_digest else {}
        if archived:
            options["archived"] = True
        db, timestamp = _cache_snapshot(root, cache, number, **options)
        return db, timestamp, False
    except SNAPSHOT_ERRORS as error:
        if report_legacy and isinstance(error, store.LegacySchemaError):
            raise
        try:
            db, timestamp = _verified_cache(cache, number, archived=archived, with_digest=with_digest)
        except SNAPSHOT_ERRORS:
            raise error from None
        return db, timestamp, True


def _latest_cache(cache: Path, active: int | None):
    candidates = []
    for path in cache.glob("agent*.db"):
        match = store.DB_NAME.fullmatch(path.name)
        if match and path.is_file() and not path.is_symlink():
            number = int(match[1])
            if active is None or number <= active:
                candidates.append((number, path))
    for number, _ in sorted(candidates, reverse=True)[:2]:
        try:
            return _verified_cache(cache, number), number
        except SNAPSHOT_ERRORS:
            continue
    return None


def _load(root: Path, cache: Path, active: int | None, session: str | None, budget: Budget,
          *, unexpected_snapshot: bool, project: str | None, requesting_session: str | None) -> dict:
    number = active
    warning = None
    try:
        if number is None:
            raise FileNotFoundError
        db, timestamp, stale = open_snapshot(root, cache, number, report_legacy=True)
        if stale:
            warning = "active_snapshot_unavailable"
    except store.LegacySchemaError:
        raise
    except SNAPSHOT_ERRORS:
        warning = "snapshot_missing" if number is None else "active_snapshot_unavailable"
        fallback = _latest_cache(cache, number)
        if fallback is None:
            payload = _empty(warning)
            if unexpected_snapshot:
                payload["warnings"].append("unexpected_snapshot_file")
            return payload
        (db, timestamp), number = fallback

    with ExitStack() as stack:
        stack.enter_context(closing(db))
        payload = _empty(warning)
        if unexpected_snapshot:
            payload["warnings"].append("unexpected_snapshot_file")
        payload.update(db_n=number, stale=warning is not None, snapshot_at=timestamp)
        db.create_function("core_bytes", 1, _core_bytes, deterministic=True)

        def archived():
            # 직전 DB는 필요할 때만, 선택 전에 한 번 연다: 경고·stale 표시 비용이 활성 후보 선택에 먼저 반영되게.
            # 열기·검증·필요한 컬럼 확인 중 하나라도 실패하면 경고를 남기고 None(활성 맥락은 그대로 낸다).
            try:
                previous, _, stale = open_snapshot(root, cache, number - 1, archived=True)
                stack.enter_context(closing(previous))
                if stale:
                    payload["stale"] = True
                    payload["warnings"].append("backfill_snapshot_stale")
                previous.execute(f"SELECT {PRIOR_COLUMNS} FROM records LIMIT 0").fetchall()
                previous.create_function("core_bytes", 1, _core_bytes, deterministic=True)
                return previous
            except SNAPSHOT_ERRORS:
                payload["warnings"].append("backfill_snapshot_unavailable")
                return None

        aliases = store.project_aliases(db)

        def resolved(name):
            return aliases.get(name, name)

        db.create_function("resolved", 1, resolved)
        project = resolved(project) or _session_project(db, requesting_session)
        # D9 backfill also restores the archived heads of undone aliases.
        own = db.execute("SELECT 1 FROM records WHERE kind = 'summary' LIMIT 1").fetchone()
        active_rows = _summaries(db, number, session)
        restored = set()
        if number > 0 and own is not None:
            sources = store.summary_alias_sources(db)
            if sources:
                restored = {ident for summary_id, label in db.execute(
                    "SELECT id, project FROM records WHERE kind='summary'")
                    for old, ident in sources.get(summary_id, {}).items() if ident and resolved(old) != resolved(label)}
        need_prior = number > 0 and (own is None or bool(restored))
        if number > 0 and not need_prior:
            trial = copy.deepcopy(payload)
            active_summaries, _, work_style = _visible_summaries(active_rows, [])
            had_candidates, need_prior = _select(trial, db, number, active_summaries, [], work_style,
                                                 session, budget, project)
            if not need_prior:
                payload = trial
        if need_prior or number == 0:
            previous = archived() if need_prior else None
            prior = []
            if previous is not None:
                previous.create_function("resolved", 1, resolved)
                project = project or _session_project(previous, requesting_session)
                if own is None or restored:
                    try:
                        columns = {row[1] for row in previous.execute("PRAGMA table_info(records)")}
                        prior = _summaries(previous, number - 1, session,
                                           legacy_style="style" in columns and "work_style" not in columns)
                        if own is not None:
                            prior = [row for row in prior if row["id"] in restored]
                    except sqlite3.Error:
                        payload["warnings"].append("backfill_snapshot_unavailable")
            active_summaries, prior, work_style = _visible_summaries(active_rows, prior)
            if previous is None:
                had_candidates, _ = _select(payload, db, number, active_summaries, prior, work_style,
                                            session, budget, project)
            else:
                trial = copy.deepcopy(payload)
                try:
                    had_candidates, _ = _select(trial, db, number, active_summaries, prior, work_style,
                                                session, budget, project, previous)
                except sqlite3.Error:
                    payload["warnings"].append("backfill_snapshot_unavailable")
                    active_summaries, _, work_style = _visible_summaries(active_rows, [])
                    had_candidates, _ = _select(payload, db, number, active_summaries, [], work_style,
                                                session, budget, project)
                else:
                    payload = trial

    if not _has_context(payload):
        payload["used_tokens"] = 0
        payload["warnings"].append("output_budget_exceeded" if had_candidates else "empty_context")
    return payload


class _ContextParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _nonnegative(text):
    result = int(text)
    if result < 0:
        raise argparse.ArgumentTypeError("expected a nonnegative integer")
    return result


def context_paths() -> tuple[Path, Path]:
    root = home.home().resolve()
    # Keep a stale cache scoped to the same storage root.
    root_key = hashlib.sha256(str(root).encode()).hexdigest()
    cache = store.local_path(root, home.local_dir() / "snapshots" / root_key)
    return root, cache


def load_context(root: Path, cache: Path, session: str | None, budget: Budget, *,
                 project: str | None = None, requesting_session: str | None = None) -> dict:
    with warnings.catch_warnings(record=True) as findings:
        for _ in range(2):
            active = snapshot_number(root)
            payload = _load(root, cache, active, session, budget, unexpected_snapshot=bool(findings),
                            project=project, requesting_session=requesting_session)
            if snapshot_number(root) == active:
                break
        else:
            payload = _empty("active_snapshot_changed")
    if _has_context(payload) and not budget.fits(payload):
        return _empty("output_budget_exceeded")
    return payload


def context_main(argv, *, project: str | None = None, requesting_session: str | None = None) -> int:
    parser = _ContextParser(prog="mneme context")
    parser.add_argument("--profile", choices=PROFILES, default="cloud")
    parser.add_argument("--budget-tokens", type=_nonnegative)
    parser.add_argument("--max-chars", type=_nonnegative)
    parser.add_argument("--session")
    parser.add_argument("--format", choices=("md", "json", "hook-claude", "hook-codex"), default="md")
    parser.add_argument("--no-core-hint", action="store_true", help=argparse.SUPPRESS)
    try:
        args = parser.parse_args(argv)
    except ValueError:
        if "--format=json" in argv or any(a == "--format" and b == "json" for a, b in zip(argv, argv[1:])):
            sys.stdout.write(Budget("cloud", "json", 0, None).render(_empty("invalid_arguments")))
        return 0
    except SystemExit:
        return 0  # --help

    tokens = PROFILES[args.profile]
    if args.budget_tokens is not None:
        tokens = min(MAX_BUDGETS[args.profile], args.budget_tokens)
    chars = args.max_chars
    if args.format == "hook-claude":
        chars = min(chars, 10_000) if chars is not None else 10_000
    if args.format == "hook-codex":
        tokens = min(tokens, 2_500)
    budget = Budget(args.profile, args.format, tokens, chars, not args.no_core_hint)

    try:
        root, cache = context_paths()
        payload = load_context(root, cache, args.session, budget, project=project, requesting_session=requesting_session)
    except SnapshotUnavailable:
        payload = _empty("snapshot_unavailable")
    except store.LegacySchemaError as error:
        print(f"mneme context: {error}", file=sys.stderr)
        return 1
    except SNAPSHOT_ERRORS:
        payload = _empty("snapshot_read_failed")

    sys.stdout.write(budget.render(payload))
    return 0
