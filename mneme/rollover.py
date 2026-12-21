"""DB 전환 agentN → agentN+1 (00 D2·D9·D11·D12, 02 §Rollover). 로컬 기기 1대 기준(D21).

순서: N의 미반영 compact 재생 → rollover event line(writer inbox) → 로컬 작업 DB N+1 생성 → N+1 락(N epoch 상속)
→ agent{N+1}.db 발행 → 로컬 N에 archived 표시 → N 재발행. 어느 단계에서 멈춰도 다시 돌리면 같은 이벤트를 재생한다.
"""
import json
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

from . import compact, ingest, lock, store


class Blocked(ValueError):
    """N에 반영 못 한 자기 compact 이벤트가 있어 전환할 수 없다. 전환하면 그 summary가 어디에도 남지 않는다."""


def empty_size(local: Path) -> int:
    """스키마만 있는 새 DB 본체 크기."""
    with tempfile.TemporaryDirectory(dir=local) as directory:
        path = Path(directory) / "empty.db"
        with closing(sqlite3.connect(path)) as db:
            db.executescript(store.SCHEMA.read_text(encoding="utf-8"))
            with db:
                db.execute("INSERT INTO db_meta (db_n, created_at, epoch, max_compact, max_size_bytes) "
                           "VALUES (1, '2026-01-01T00:00:00.000Z', 0, 1, 1)")
        return path.stat().st_size


def due(db, path: Path) -> str | None:
    """02 판정 우선순위 2: 로컬 작업 DB 본체 크기 초과 또는 유효 compact 건수 ≥ max_compact."""
    size_limit, count, limit = db.execute(
        "SELECT max_size_bytes, compact_count, max_compact FROM db_meta").fetchone()
    if db.execute("SELECT count(*) FROM records WHERE kind='record'").fetchone() == (0,):
        return None  # 빈 DB에서 전환하지 않는다: 빈 파일 연쇄 생성 금지
    if path.stat().st_size > size_limit:  # 정확히 한도면 전환하지 않는다
        return "size"
    if count >= limit:
        return "max_compact"
    return None


def own_event(root: Path, device_id: str, number: int) -> dict | None:
    """자기 inbox에 남은 N의 rollover 이벤트. 있으면 판정을 다시 하지 않고 그 결정을 재생한다."""
    for path in sorted((root / "inbox" / device_id).glob("*.jsonl")):
        if path.is_symlink():
            continue
        for raw in path.read_bytes().split(b"\n"):
            if b'"rollover"' not in raw:
                continue
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            if (isinstance(event, dict) and event.get("event") == "rollover" and event.get("db_n") == number
                    and event.get("device_id") == device_id and event.get("next_db_n") == number + 1):
                return event
    return None


def _archive(db, event: dict) -> bool:
    with db:
        if db.execute("SELECT archived FROM db_meta").fetchone() == (1,):
            return False
        db.execute("UPDATE db_meta SET archived=1, archived_at=?", (event["created_at"],))
        db.execute("INSERT OR IGNORE INTO applied_events VALUES (?, ?)", (event["id"], json.dumps(event)))
    return True


@contextmanager
def _next_lock(root: Path, number: int, lease: lock.Lease):
    """N+1 락. N 락의 device·epoch를 물려받고(D12 v3) 발행이 끝나면 내려놓는다.

    shortcut: 기기 1대(D21)에서는 다음 writer가 새로 잡는다. 기기 간 epoch 승계는 2단계.
    """
    path = root / f"agent{number}.db.lock"
    current = lock.Lease(lease.device_id, lease.epoch, time.time(), lease.ttl)
    try:
        previous = lock.Lease(**json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        previous = None
    except (ValueError, TypeError):
        raise ValueError("Writer lease conflict") from None
    if previous is not None and previous.device_id != lease.device_id:
        raise ValueError("Writer lease is already held")
    lock.write_json(path, vars(current))

    def check():
        if lock.Lease(**json.loads(path.read_text(encoding="utf-8"))) != current:
            raise ValueError("Writer lease lost")
    try:
        yield check
    finally:
        try:
            if lock.Lease(**json.loads(path.read_text(encoding="utf-8"))) == current:
                path.unlink()
                store.sync_dir(root)
        except (OSError, ValueError, TypeError):
            pass


def _replay_compacts(db, root: Path, local: Path, number: int, lease: lock.Lease, check) -> None:
    """02 복구 표: 기록된 compact를 N에 먼저 반영한다. 실패하면 전환하지 않는다(compact와 같은 차단)."""
    try:
        compact._replay_own(db, root, lease.device_id, number, check)
    except compact.Blocked as blocked:
        compact._record_status(local, {"blocked": "compact_replay_failed", "event_id": str(blocked), "db_n": number})
        raise Blocked(str(blocked)) from None


def _event(root, local, db, number, lease, check) -> dict | None:
    # 멈춘 전환은 resume()이 먼저 이어 가므로, 판정에 걸릴 때만 남은 이벤트를 찾는다.
    if due(db, local / f"agent{number}.db") is None:
        return None
    event = own_event(root, lease.device_id, number)
    if event is not None:
        return event
    size, count = store.limits()  # 설정 변경은 다음 DB부터 적용한다(02).
    if empty_size(local) >= size:
        # 02: 빈 DB 자체가 한도를 넘으면 한 건짜리 DB가 줄줄이 생긴다. 이벤트를 쓰기 전에 멈춘다.
        raise ValueError("max_size_bytes is smaller than an empty DB")
    event = ingest._new_event("rollover", lease, number, next_db_n=number + 1, max_size_bytes=size,
                              max_compact=count, meta_json={"version": 1})
    ingest._append_event(root, local, event, check)  # D11: 결정을 먼저 영속화
    return event


def maybe_rollover(db, root: Path, local: Path, number: int, lease: lock.Lease, check_lease,
                   *, resuming: bool = False) -> int | None:
    """N lease 아래에서 판정하고 필요하면 전환한다. 전환했으면 새 번호. 이 뒤로 N에 쓰지 않는다.

    전환할 차례인데 N의 자기 compact 이벤트를 재생하지 못하면 Blocked를 올린다.
    """
    def check():
        check_lease()
        if store.active_number(root) != number:
            raise ValueError("Active DB changed while holding the lease")

    check()
    if not resuming and due(db, local / f"agent{number}.db") is None:
        return None
    _replay_compacts(db, root, local, number, lease, check)
    event = own_event(root, lease.device_id, number) if resuming else _event(root, local, db, number, lease, check)
    if event is None:
        return None
    from .aliases import _replay

    # An alias append can outlive a failed commit or publication.
    with db:
        _replay(db, root, number, check)
        check()
    nxt = number + 1
    with store.open_work_db(nxt, root=root, local=local, init=event) as new:
        with new:
            store.set_aliases(new, store.project_aliases(db))
        with _next_lock(root, nxt, lease) as check_next:
            def check_both():
                check()
                check_next()
            store.publish(new, nxt, root, local, check_writer=check_both)
    # D2: 이 순간부터 N은 보관, N+1이 활성. 02 4단계: 로컬 N에 보관 표시를 하고 N을 다시 발행한다.
    _archive(db, event)
    store.publish(db, number, root, local, check_writer=check_lease)
    return nxt


def _published_archived(root: Path, number: int) -> bool:
    try:
        path = root / f"agent{number}.db"
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            return db.execute("SELECT archived FROM db_meta").fetchone() == (1,)
    except (OSError, sqlite3.Error):
        return False


def finish_previous(root: Path, local: Path, number: int, device_id: str, check_writer) -> bool:
    """N+1 발행 뒤 N의 보관 표시·재발행 전에 멈췄으면 마친다(02 복구 표: N+1은 그대로, N의 메타만)."""
    path = local / f"agent{number - 1}.db"
    if number < 1 or not path.is_file():
        return False
    with store.open_work_db(number - 1, root=root, local=local) as db:
        if db.execute("SELECT archived FROM db_meta").fetchone() != (1,):
            event = own_event(root, device_id, number - 1)
            if event is None or not _archive(db, event):
                return False
        elif _published_archived(root, number - 1):
            return False
        store.publish(db, number - 1, root, local, check_writer=check_writer)
        return True


def archived_ids(databases, ids) -> set[str]:
    """보관된 로컬 작업 DB(0..N-1)에 이미 들어 있는 원본 id. 전환 뒤 다시 읽힌 줄이 N+1에 중복되지 않게 한다."""
    ids, found = sorted(set(ids)), set()
    for db in databases:
        for start in range(0, len(ids), 500):
            part = ids[start:start + 500]
            found.update(row[0] for row in db.execute(
                f"SELECT id FROM records WHERE kind='record' AND id IN ({','.join('?' * len(part))})", part))
    return found


def resume(root: Path, local: Path, number: int, lease: lock.Lease, check_lease) -> int | None:
    """N lease를 잡은 직후, 다음 쓰기 전에 부른다. 남은 전환을 마치고, 전환했으면 새 번호를 돌려준다.

    02 복구 표: rollover 이벤트가 있고 N+1이 없으면 N에 더 적재하지 않고 같은 이벤트로 N+1을 발행한다.
    """
    finish_previous(root, local, number, lease.device_id, check_lease)
    if own_event(root, lease.device_id, number) is None:
        return None
    with store.open_work_db(number, root=root, local=local) as db:
        return maybe_rollover(db, root, local, number, lease, check_lease, resuming=True)

