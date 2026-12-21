"""운영 명령 rebuild·verify·doctor (00 D11·D17·D18, 05 §7). 로컬 기기 1대 기준(D21)."""
import argparse
import json
import os
import secrets
import shutil
import sqlite3
import sys
import tempfile
import warnings
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path

from . import home, ingest, lock, outputs, provenance, rollover, status, store
from .language import resolve_language

ROW = ("id, kind, created_at, ingested_at, source, actor, session_id, device_id, epoch, content, "
       "token_count, compacted, summary_id, compact_no, work_style, supersedes, prompt_version, base_actor, norm_sha256, dispatched_by, fanout")
META = "db_n, created_at, epoch, compact_count, max_compact, max_size_bytes, archived, archived_at, creator_version"


def _paths():
    root = home.home().resolve()
    return root, store.local_path(root, home.local_dir())


def _read(path: Path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True))


# ---- rebuild ----

def _no_check() -> None:
    pass


def _inbox_lines(root: Path, *, contains: bytes = b"", check=_no_check):
    """inbox 전체의 해석된 줄. 깨진 줄은 ingest와 같은 규칙으로 걸러진다(D17)."""
    lines = []
    checkpoint = _no_check if check is _no_check else lock.periodic_check(check)
    for path in sorted((root / "inbox").glob("*/*")):
        if (not ingest.DAY_FILE.fullmatch(path.name) or path.is_symlink() or path.parent.is_symlink()
                or not path.is_file() or not ingest.DEVICE.fullmatch(path.parent.name)):
            continue
        relative = path.relative_to(root).as_posix()
        for number, raw in enumerate(path.read_bytes().split(b"\n")[:-1], 1):  # LF 없는 끝 조각은 제외
            checkpoint()
            if contains not in raw:
                continue
            line = ingest.Line(relative, number, raw, path.parent.name)
            ingest._decode(line)
            if line.value is not None:
                lines.append(line)
    return lines


def _resolve_compacts(events: list[dict]) -> tuple[list[dict], list[dict]]:
    """D12·D32: 재생 전에 compact 경합을 판정해 (승자, 패자)를 돌려준다. 높은 epoch, 같으면 작은 device_id가 이긴다.

    이미 채택한 승자와만 비교한다(진 이벤트는 번호도 대상도 차지하지 않는다). 같은 compact_no는 한 실행
    (같은 epoch·device)의 서로 다른 프로젝트만 함께 둔다. 대상이 겹치거나, 다른 실행이 같은 번호를 쓰거나,
    project 없는 옛 요약이 다른 요약과 같은 번호를 쓰면 진다. 진 이벤트의 원본은 미압축으로 남는다.
    """
    kept, lost, taken = [], [], set()
    for event in sorted(events, key=lambda e: (-e["epoch"], e["device_id"], e["compact_no"], e["created_at"], e["id"])):
        project = event["summary"]["meta_json"].get("project")
        same = [e for e in kept if e["compact_no"] == event["compact_no"]]
        projects = [e["summary"]["meta_json"].get("project") for e in same]
        if (any((e["epoch"], e["device_id"]) != (event["epoch"], event["device_id"]) for e in same)
                or taken & set(event["compacted"])
                or (same and (project is None or None in projects or project in projects))):
            lost.append(event)
            continue
        kept.append(event)
        taken.update(event["compacted"])
    return sorted(kept, key=lambda e: (e["compact_no"], e["created_at"], e["id"])), lost


def replay(root: Path, out: Path, check=_no_check) -> dict:
    """inbox만으로 작업 DB들을 다시 만든다. 요약은 다시 만들지 않고 compact 이벤트를 재생한다(03 §5 재구성).

    check는 inbox 해석 중과 출력 배치 파일·DB 사이마다 부른다(--apply의 lease 갱신·상실 감지).
    """
    conflicts, events, records = [], {}, defaultdict(list)
    for line in _inbox_lines(root, check=check):
        item = line.value
        if "event" not in item:
            records[item["id"]].append(line)
        elif item["id"] in events and events[item["id"]] != item:
            conflicts.append({"event": item["id"], "reason": "id_conflict"})
        else:
            events[item["id"]] = item
    by_kind = defaultdict(list)
    summaries = {}
    for event in events.values():
        by_kind[event["event"], event["db_n"]].append(event)
        if event["event"] == "compact":
            summary = event["summary"]
            if summaries.setdefault(summary["id"], summary) != summary:
                # 같은 summary.id에 다른 요약: 경합으로 한쪽을 버리면 기존 본문이 조용히 바뀐다. 적용을 막는다.
                conflicts.append({"event": event["id"], "reason": "summary_id_conflict"})
    inits = by_kind[("init", 0)]
    if len({json.dumps(e, sort_keys=True) for e in inits}) != 1:
        raise ValueError("Missing or conflicting init event")
    out.mkdir(parents=True, exist_ok=True)
    # superseded: 판정을 마친 경합(진단만, 적용을 막지 않는다). conflicts: 풀지 못한 충돌(적용을 막는다).
    result = {"records": 0, "summaries": 0, "db_n": None, "conflicts": conflicts, "superseded": [],
              "quarantined": 0}
    batches, _ = outputs.read_batches(root, out, result, check_writer=check)
    aliases = {}
    start, number = inits[0], 0
    while start is not None:
        check()
        with store.open_work_db(number, root=root, local=out, init=start) as db:
            captures = by_kind[("ingest", number)] + by_kind[("enrich", number)]
            enriched = set()
            omitted = {}
            for event in sorted(captures, key=lambda e: (e["event"] == "enrich", e["created_at"], e["id"])):
                if event["event"] == "enrich":
                    choice = ingest._enrichment_choice(event)
                    if choice in enriched:
                        continue
                    enriched.add(choice)
                found = [line for line in records.get(event["record_id"], []) if ingest._capture_source(line, event)]
                if len({json.dumps(line.value, sort_keys=True) for line in found}) != 1:
                    conflicts.append({"event": event["id"], "reason": "record_missing" if not found else "record_conflict"})
                    continue
                original = found[0]
                if original.status == "skipped":
                    if event["event"] == "ingest":
                        omitted[event["record_id"]] = original.value["session_id"]
                elif event["event"] == "ingest":
                    store.apply(db, event, original.value)
                elif ingest._capture_duplicate(db, original.value, event["target_id"]):
                    ingest._enrich(db, event["target_id"], original.value)
                else:
                    conflicts.append({"event": event["id"], "reason": "enrichment_target_missing"})
            with db:
                store.set_aliases(db, aliases)
                for event in sorted(by_kind[("project_alias", number)], key=store.correction_order):
                    try:
                        store.apply_alias(db, event)
                    except ValueError:
                        conflicts.append({"event": event["id"], "reason": "alias_conflict"})
                aliases = store.project_aliases(db)
                for event in sorted(by_kind[("reclassify", number)], key=store.correction_order):
                    if event["target_id"] in omitted:
                        continue
                    try:
                        store.apply_correction(db, event)
                    except ValueError:
                        conflicts.append({"event": event["id"], "reason": "correction_target_missing"})
            outputs.restore(db, number, batches[number])
            moved = min(by_kind[("rollover", number)], key=lambda e: (e["created_at"], e["id"]), default=None)
            provenance.restore(db, number, root, out, stats=result, check_writer=check,
                               before=moved["created_at"] if moved else None)
            winners, losers = _resolve_compacts(by_kind[("compact", number)])
            for event in winners:
                try:
                    store.apply_compact(db, event, omitted=omitted)
                except (ValueError, KeyError, TypeError, sqlite3.Error):
                    conflicts.append({"event": event["id"], "reason": "compact_unapplied"})
            with db:
                # 진 이벤트를 반영된 것으로 표시해 패자 기기의 자기 복구가 다시 시도하지 않게 한다(회차 수에는 빠진다).
                for event in losers:
                    db.execute("INSERT OR IGNORE INTO applied_events VALUES (?, ?)", (event["id"], json.dumps(
                        {"event": store.SUPERSEDED, "id": event["id"], "db_n": number, "compact_no": event["compact_no"],
                         "sha256": store.event_digest(event)})))
                    result["superseded"].append({"event": event["id"], "reason": "compact_contention"})
            moves = sorted(by_kind[("rollover", number)], key=lambda e: (e["created_at"], e["id"]))
            if len(moves) > 1:
                conflicts.append({"event": moves[1]["id"], "reason": "extra_rollover"})
            if moves:
                rollover._archive(db, moves[0])
            kinds = dict(db.execute("SELECT kind, count(*) FROM records GROUP BY kind").fetchall())
            result["records"] += kinds.get("record", 0)
            result["summaries"] += kinds.get("summary", 0)
            result["db_n"] = number
        start, number = (moves[0], number + 1) if moves else (None, number)
    return result


def _dump(path: Path) -> tuple:
    with _read(path) as db:
        columns = store.check_schema(db)
        metadata_columns = ", ".join(
            "NULL" if key == "timestamp_source" and key not in columns else key for key in store.RECORD_METADATA
        )
        return (db.execute(f"SELECT {META} FROM db_meta").fetchall(),
                db.execute(f"SELECT {ROW}, {metadata_columns} FROM records ORDER BY id").fetchall(),
                db.execute("SELECT target_id, reason FROM exclusions ORDER BY target_id").fetchall()
                if store.has_exclusions(db) else [],
                store.project_aliases(db),
                store.summary_alias_sources(db), store.resummary_events(db),
                db.execute("SELECT * FROM outputs ORDER BY session_id, root, path").fetchall(),
                db.execute("SELECT * FROM dispatches ORDER BY session_id, content_sha256, created_at").fetchall())


def _compare(rebuilt: Path, local: Path, top: int, check=_no_check) -> list[int]:
    differs = []
    numbers = set(range(top + 1)) | {
        int(m[1]) for p in local.glob("agent*.db") if (m := store.DB_NAME.fullmatch(p.name))}
    for number in sorted(numbers):
        check()
        a, b = rebuilt / f"agent{number}.db", local / f"agent{number}.db"
        try:
            if a.is_file() and b.is_file() and _dump(a) == _dump(b):
                continue
        except store.LegacySchemaError:
            pass
        differs.append(number)
    return differs


def _ids(path: Path) -> set[str]:
    if not path.is_file():
        return set()
    with _read(path) as db:
        return {row[0] for row in db.execute("SELECT id FROM records")}


def _losses(rebuilt: Path, local: Path, numbers=None) -> dict[int, int]:
    """local(작업 DB 폴더 또는 발행 root)에 있는데 재구성 DB에는 없는 레코드·summary 수(번호별).

    numbers를 주면 그 번호만 본다(발행 root에서 실제로 교체할 번호).
    """
    losses = {}
    for path in local.glob("agent*.db"):
        if (match := store.DB_NAME.fullmatch(path.name)) and path.is_file():
            if numbers is not None and int(match[1]) not in numbers:
                continue
            missing = _ids(path) - _ids(rebuilt / path.name)
            if missing:
                losses[int(match[1])] = len(missing)
    return losses


def _now() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S")


def _backup_stamp(local: Path, numbers) -> str:
    """실행마다 고유한 백업 꼬리표. 같은 초에 다시 실행해도 기존 .bak을 덮어쓰지 않는다."""
    while True:
        stamp = f"{_now()}-{secrets.token_hex(4)}"
        if not any((local / f"agent{n}.db.{stamp}.bak").exists() for n in numbers):
            return stamp


def _stage(out: Path, local: Path, number: int) -> Path:
    """재구성 DB를 교체 전에 검사하고, 로컬에 임시 파일로 복사해 fsync한다."""
    source = out / f"agent{number}.db"
    store.verify_snapshot(source, number)  # 무결성 + db_n, 교체 전에
    staged = local / f".rebuild-agent{number}.db"
    staged.unlink(missing_ok=True)
    try:
        with source.open("rb") as reader, staged.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return staged


def _save_snapshots(root: Path, keep: Path, numbers: list[int]) -> dict[int, Path | None]:
    """발행 전 root 스냅샷을 로컬에 복사해 둔다(동기화 폴더에는 아무것도 남기지 않는다). 없던 번호는 None."""
    saved = {}
    for number in numbers:
        source = root / f"agent{number}.db"
        if not source.is_file():
            saved[number] = None
            continue
        copy = keep / source.name
        with source.open("rb") as reader, copy.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
        saved[number] = copy
    return saved


class RollbackIncomplete(OSError):
    """발행 실패 뒤 되돌리기가 일부 실패했다. 메시지에 남은 사본·백업 경로가 있다."""


def _restore_snapshots(root: Path, saved: dict[int, Path | None], check_lease=_no_check) -> list[str]:
    """발행 도중 실패하면 실제로 바꾼 root 스냅샷을 발행 전 그대로 되돌린다(verify work_db_differs 방지).

    번호마다 따로 시도하고, 실패한 번호를 설명하는 문장 목록을 돌려준다.
    root를 바꾸기(교체·삭제) 직전마다 lease를 다시 확인하고, 잃었으면 남은 번호는 건드리지 않는다.
    """
    problems = []
    for number, copy in saved.items():
        destination = root / f"agent{number}.db"
        staged = root / f".tmp-agent{number}.db"
        try:
            if copy is not None:
                staged.unlink(missing_ok=True)
                with copy.open("rb") as reader, staged.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)
                    writer.flush()
                    os.fsync(writer.fileno())
            try:
                check_lease()
            except Exception as error:
                left = [n for n in saved if n >= number]
                problems.append(f"lease lost, root {', '.join(f'agent{n}.db' for n in left)} not restored "
                                f"({type(error).__name__}: {error})")
                break
            if copy is None:
                destination.unlink(missing_ok=True)
            else:
                os.replace(staged, destination)
        except Exception as error:
            problems.append(f"root agent{number}.db not restored ({type(error).__name__}: {error})")
        finally:
            try:
                staged.unlink(missing_ok=True)
            except Exception as error:  # 정리 실패가 남은 복원과 사본 경로 보고를 막지 않게
                problems.append(f"root temp {staged.name} not removed ({type(error).__name__}: {error})")
    try:
        store.sync_dir(root)
    except Exception as error:
        problems.append(f"root sync failed ({type(error).__name__}: {error})")
    return problems


def _apply(root: Path, local: Path, out: Path, top: int, publish: list[int], check_lease,
           keep_backups: bool = False) -> tuple[list[str], list[str]]:
    """D18: 기존 작업 DB를 .bak으로 옮기고 교체해 발행한다. 검증에 성공하면 백업을 지우고, 실패하면 되돌린다.

    keep_backups(--force로 행을 버릴 때)면 성공해도 .bak과 발행 전 root 스냅샷 사본을 남기고
    (.bak 경로, 사본 경로)를 돌려준다.
    되돌리기가 일부라도 실패하면 발행 전 사본 폴더를 지우지 않고 RollbackIncomplete로 경로를 알린다.
    """
    numbers = range(top + 1)
    if any((local / f"agent{n}.db-journal").exists() for n in numbers):
        raise ValueError("A work DB has a hot journal; refusing to apply")
    stamp = _backup_stamp(local, numbers)
    staged = {}
    swapped = []  # (target, backup 또는 None)
    published = {}  # root 스냅샷을 실제로 바꾼 번호 → 발행 전 root 스냅샷 사본
    keep = None
    try:
        for number in numbers:
            staged[number] = _stage(out, local, number)
        keep = Path(tempfile.mkdtemp(dir=local, prefix=".rebuild-snapshots-"))
        saved = _save_snapshots(root, keep, publish)
        for number in numbers:
            target = local / f"agent{number}.db"
            backup = None
            if target.exists():
                backup = local / f"agent{number}.db.{stamp}.bak"
                os.replace(target, backup)
            swapped.append((target, backup))
            os.replace(staged.pop(number), target)
        store.sync_dir(local)
        for number in publish:  # 보관 DB 먼저, 활성 DB 마지막
            with store.open_work_db(number, root=root, local=local) as db:
                store.publish(db, number, root, local, check_writer=check_lease,
                              on_replaced=lambda n=number: published.__setitem__(n, saved[n]))
    except BaseException as error:
        problems = []
        if published:
            try:
                check_lease()  # lease를 잃었으면 다른 기기가 발행했을 수 있다: root는 건드리지 않는다
            except Exception as lease_error:
                problems.append(f"lease lost, root not restored ({type(lease_error).__name__}: {lease_error})")
            else:
                problems += _restore_snapshots(root, published, check_lease)
        problems += _undo(local, swapped, staged)
        if not problems:
            if keep is not None:
                shutil.rmtree(keep, ignore_errors=True)
            raise
        where = f"; pre-publish snapshots kept in {keep}" if keep is not None else ""
        raise RollbackIncomplete(f"{type(error).__name__}: {error}; rollback incomplete: "
                                 + "; ".join(problems) + where) from error
    snapshots = []
    if keep_backups:
        snapshots = [str(copy) for copy in saved.values() if copy is not None]
        if not snapshots:
            shutil.rmtree(keep, ignore_errors=True)
    else:
        shutil.rmtree(keep, ignore_errors=True)
    kept = []
    for _, backup in swapped:
        if backup is None:
            continue
        if keep_backups:
            kept.append(str(backup))
        else:
            backup.unlink()
    return kept, snapshots


def _undo(local: Path, swapped: list, staged: dict) -> list[str]:
    """작업 DB를 번호마다 따로 되돌리고, 실패한 것을 설명하는 문장 목록을 돌려준다."""
    problems = []
    for target, backup in reversed(swapped):
        try:
            if backup is not None:
                os.replace(backup, target)
            else:
                target.unlink(missing_ok=True)
        except Exception as error:
            left = f", backup left at {backup}" if backup is not None else ""
            problems.append(f"{target.name} not restored ({type(error).__name__}: {error}{left})")
    for path in staged.values():
        try:
            path.unlink(missing_ok=True)
        except Exception as error:
            problems.append(f"staged {path} not removed ({type(error).__name__}: {error})")
    try:
        store.sync_dir(local)
    except Exception as error:
        problems.append(f"local sync failed ({type(error).__name__}: {error})")
    return problems


def _replay_and_compare(root: Path, local: Path, target: Path, check=_no_check) -> dict:
    result = replay(root, target, check)
    if result["db_n"] is not None:
        result["differs"] = _compare(target, local, result["db_n"], check)
    return result


def rebuild(out: Path | None, apply: bool, force: bool = False) -> dict:
    root, local = _paths()
    local.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=local) as scratch:
        target = Path(out).expanduser().resolve() if out else Path(scratch) / "rebuild"
        store.local_path(root, target)
        if target.exists() and any(target.iterdir()):
            raise ValueError("Rebuild output folder must be empty")
        if not apply:
            result = _replay_and_compare(root, local, target)
        else:
            active = store.active_number(root)
            device = ingest._device_id(root, local)
            # 재생·비교·교체를 모두 lease 안에서: 사이에 적재된 원본이 덮이지 않게.
            with lock.acquire(root, local, 0 if active is None else active, device) as (_, check_lease):
                if store.active_number(root) != active:
                    raise ValueError("Active DB changed while acquiring the lease")
                result = _replay_and_compare(root, local, target, check_lease)
                top = result["db_n"]
                if top is None:
                    raise ValueError("Nothing to rebuild")
                if result["conflicts"]:
                    raise ValueError("Refusing to apply a rebuild with conflicts")
                if active is not None and active > top:
                    raise ValueError("Published DB is ahead of the inbox; refusing to apply")
                # 바뀐 보관 DB와 스냅샷이 없는 번호도 다시 발행한다. 활성 DB는 언제나 마지막에.
                publish = sorted({n for n in result["differs"] if n < top}
                                 | {n for n in range(top) if not (root / f"agent{n}.db").exists()}) + [top]
                losses = _losses(target, local)
                published_losses = _losses(target, root, set(publish))  # 발행 DB에만 남은 행도 손실
                if (losses or published_losses) and not force:
                    result["would_drop"] = losses
                    result["would_drop_published"] = published_losses
                    raise ValueError(f"Rebuild would drop rows {losses} (published {published_losses}); "
                                     "use --force to replace anyway")
                kept, snapshots = _apply(root, local, target, top, publish, check_lease,
                                         keep_backups=bool(losses or published_losses))
                result["applied"] = True
                if losses or published_losses:
                    result["dropped"] = losses
                    result["dropped_published"] = published_losses
                    result["backups"] = kept  # 버린 행을 되찾을 수 있게 .bak을 남긴다
                    result["published_backups"] = snapshots  # 발행 전 root 스냅샷 사본도
        if out:
            result["out"] = str(target)
    return result


def rebuild_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="mneme rebuild")
    parser.add_argument("--out", type=Path, help="새 작업 DB를 만들 로컬 폴더(비어 있어야 함)")
    parser.add_argument("--apply", action="store_true", help="기존 작업 DB를 .bak으로 옮기고 교체한 뒤 발행")
    parser.add_argument("--force", action="store_true", help="기존 작업 DB의 행이 줄어도 교체")
    args = parser.parse_args(argv)
    try:
        result = rebuild(args.out, args.apply, args.force)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"mneme rebuild: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return int(bool(result["conflicts"] or (result.get("differs") and not result.get("applied"))))


# ---- verify ----

def _counts(db) -> tuple:
    return db.execute("""SELECT (SELECT count(*) FROM records WHERE kind='record'),
                                (SELECT count(*) FROM records WHERE kind='summary'),
                                (SELECT count(*) FROM records WHERE compacted=1),
                                (SELECT compact_count FROM db_meta)""").fetchone()


def verify() -> dict:
    root, local = _paths()
    result = {"snapshots": [], "warnings": [], "ok": True}
    with warnings.catch_warnings(record=True) as found:
        warnings.simplefilter("always")
        active = store.active_number(root)
    result["warnings"] += ["unexpected_agent_file" for _ in found]
    if active is None:
        result["warnings"].append("no_snapshot")
        return result
    for number in range(active + 1):
        path = root / f"agent{number}.db"
        entry = {"db_n": number, "problems": []}
        try:
            store.verify_snapshot(path, number)  # 무결성 + 파일명과 db_meta.db_n
            with _read(path) as db:
                published = _counts(db)
        except FileNotFoundError:
            entry["problems"].append("snapshot_missing")
        except (OSError, ValueError, sqlite3.Error):
            entry["problems"].append("snapshot_invalid")
        else:
            work = local / f"agent{number}.db"
            if not work.is_file():
                entry["problems"].append("work_db_missing")
            else:
                with _read(work) as db:
                    if _counts(db) != published:
                        entry["problems"].append("work_db_differs")
        entry["status"] = "fail" if entry["problems"] else "ok"
        result["ok"] &= not entry["problems"]
        result["snapshots"].append(entry)
    return result


def verify_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="mneme verify")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = verify()
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"mneme verify: {type(error).__name__}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result))
    else:
        for entry in result["snapshots"]:
            print(f'agent{entry["db_n"]}.db  {entry["status"]}  {" ".join(entry["problems"])}')
        for warning in result["warnings"]:
            print(f"warn  {warning}")
    return 0 if result["ok"] else 1


# ---- doctor ----

def _check(name: str, state: str, hint: str = "") -> dict:
    return {"check": name, "status": state, "hint": hint}


def _mneme_check():
    try:
        version = metadata.version("mneme")
    except metadata.PackageNotFoundError:
        version = "unknown"
    found = shutil.which("mneme")
    return _check("mneme", "ok" if found else "warn",
                  f"{found} {version}" if found else f"PATH에 mneme 명령이 없다(패키지 {version})")


def _local_check():
    try:
        store.local_path(home.home().resolve(), home.local_dir())
    except ValueError:
        return _check("local_dir", "fail", "MNEME_LOCAL은 MNEME_HOME 밖이어야 한다")
    return _check("local_dir", "ok", str(home.local_dir()))


def _home_check():
    root = home.home()
    if not root.exists():
        return _check("home_writable", "warn", f"{root} 없음: 첫 기록 때 만든다")
    if not os.access(root, os.W_OK):
        return _check("home_writable", "fail", f"{root}에 쓸 수 없다")
    return _check("home_writable", "ok", str(root))


def _hook_check(channel: str):
    state = status._capture_status(channel)
    name = f"hook_{channel}"
    if state == "active":
        return _check(name, "ok")
    lang = resolve_language(persist=False)
    localized = {"none": "훅 없음", "unknown": "훅 미상"}
    label = localized[state] if lang == "ko" else f"hook {state}"
    return _check(name, "warn", f"{label}: {status.hook_install_hint(channel, lang=lang)}")


def _count_check(name: str):
    count = status._count(home.local_dir() / name)
    return _check(name, "warn" if count else "ok", f"{count}건" + (" — mneme ingest --once 확인" if count else ""))


def _retention_check():
    try:
        settings = json.loads(status.claude_settings_path().read_text(encoding="utf-8"))
        days = settings.get("cleanupPeriodDays", 30) if isinstance(settings, dict) else None
    except FileNotFoundError:
        days = 30
    except ValueError:
        days = None  # 깨진 JSON은 경고. 그 밖의 예외(RecursionError 등)는 doctor()가 fail로 남긴다.
    if type(days) is not int or days <= 30:
        shown = days if type(days) is int else "알 수 없음"
        return _check("claude_code_retention", "warn", f"기록 보존 {shown}일: 세션마다 import 필요")
    return _check("claude_code_retention", "ok", f"{days}일")


def _summarizer_check():
    summarizer = (os.environ.get("MNEME_SUMMARIZER") or "claude").split()[0]
    if shutil.which(summarizer):
        return _check("summarizer", "ok", summarizer)
    return _check("summarizer", "warn", f"{summarizer} 명령이 없어 압축할 수 없다")


def _leftover_check():
    root = home.home()
    names = sorted(p.name for p in root.glob("*") if p.name.endswith("-journal") or p.name.startswith(".tmp-")) \
        if root.is_dir() else []
    return _check("sync_leftovers", "warn" if names else "ok", ", ".join(names))


CHECKS = [
    ("mneme", _mneme_check), ("local_dir", _local_check), ("home_writable", _home_check),
    ("hook_claude-code", lambda: _hook_check("claude-code")),
    ("hook_codex", lambda: _hook_check("codex")),
    ("queue", lambda: _count_check("queue")), ("quarantine", lambda: _count_check("quarantine")),
    ("claude_code_retention", _retention_check), ("summarizer", _summarizer_check),
    ("sync_leftovers", _leftover_check),
]


def doctor() -> list[dict]:
    """점검을 하나씩 돌린다. 한 점검이 터지면 그 항목만 fail로 남기고 나머지는 계속한다."""
    checks = []
    for name, run in CHECKS:
        try:
            checks.append(run())
        except Exception as error:  # noqa: BLE001 - 진단 명령은 멈추지 않는다
            checks.append(_check(name, "fail", f"점검 실패: {type(error).__name__}"))
    return checks


def doctor_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="mneme doctor")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    checks = doctor()
    if args.json:
        print(json.dumps(checks, ensure_ascii=False))
    else:
        for item in checks:
            print(f'{item["status"]:4}  {item["check"]}  {item["hint"]}')
    return int(any(item["status"] == "fail" for item in checks))
