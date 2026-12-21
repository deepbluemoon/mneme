import pytest

from mneme import lock, store


def test_active_snapshot_filename(tmp_path):
    for name in ("agent0.db", "agent2.db", "agent10.db", "agent01.db",
                 "agent12 (conflict).db", "agent15.db.icloud", ".tmp-agent41.db",
                 "agent50.db.lock"):
        (tmp_path / name).touch()
    with pytest.warns(UserWarning):
        assert store.active_number(tmp_path) == 10


def test_local_work_db_cannot_live_under_sync_root(tmp_path):
    with pytest.raises(ValueError, match="outside"):
        with store.open_work_db(0, root=tmp_path, local=tmp_path / "local"):
            pass
    assert not (tmp_path / "local").exists()


def test_work_db_metadata_and_journal(tmp_path):
    root, local = tmp_path / "sync", tmp_path / "local"
    root.mkdir()
    init = {"id": "init-id", "event": "init", "db_n": 0, "epoch": 0,
            "created_at": "2026-01-01T00:00:00.000Z", "max_compact": 2,
            "max_size_bytes": 50_000_000, "meta_json": {"version": 1, "creator_version": "0.1.0"}}
    with store.open_work_db(0, root=root, local=local, init=init) as db:
        assert db.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert db.execute("SELECT db_n, compact_count, max_compact FROM db_meta").fetchone() == (0, 0, 2)
        assert db.execute("SELECT creator_version FROM db_meta").fetchone() == ("0.1.0",)
        assert "meta_json" not in {row[1] for row in db.execute("PRAGMA table_info(db_meta)")}
        store.publish(db, 0, root, local, check_writer=lambda: None)
        assert store.active_number(root) == 0
        with pytest.raises(ValueError, match="file number"):
            store.verify_snapshot(root / "agent0.db", 1)
        store.publish(db, 0, root, local, check_writer=lambda: None)
    assert not (local / "agent0.db.bak").exists()
    assert not list(root.glob("*.db-journal"))


def test_lease_ownership_and_release(tmp_path):
    root, local = tmp_path / "sync", tmp_path / "local"
    root.mkdir()
    local.mkdir()
    path = root / "agent0.db.lock"
    with lock.acquire(root, local, 0, "writer-1") as (lease, check):
        check()
        assert lease.epoch == 0
        with pytest.raises(OSError):
            with lock.acquire(root, local, 0, "writer-1"):
                pass
    assert not path.exists()


def test_lease_stops_on_conflict(tmp_path):
    root, local = tmp_path / "sync", tmp_path / "local"
    root.mkdir()
    local.mkdir()
    with lock.acquire(root, local, 0, "writer-1") as (_, check):
        (root / "agent0.db 2.lock").touch()
        with pytest.raises(ValueError, match="conflict"):
            check()
    assert lock.can_take_over(40, 0, 10)
    assert not lock.can_take_over(39, 0, 10)
    assert lock.lease_priority(2, "b") < lock.lease_priority(1, "a")
    assert lock.lease_priority(2, "a") < lock.lease_priority(2, "b")


@pytest.mark.parametrize("failure", ["validation", "lease"])
def test_publish_failure_preserves_previous_snapshot_and_removes_stage(tmp_path, monkeypatch, failure):
    root, local = tmp_path / "sync", tmp_path / "local"
    root.mkdir()
    init = {"id": "init-id", "event": "init", "db_n": 0, "epoch": 0,
            "created_at": "2026-01-01T00:00:00.000Z", "max_compact": 2,
            "max_size_bytes": 50_000_000, "meta_json": {"version": 1}}
    with store.open_work_db(0, root=root, local=local, init=init) as db:
        snapshot = store.publish(db, 0, root, local, check_writer=lambda: None)
        original = snapshot.read_bytes()
        with db:
            db.execute("UPDATE db_meta SET epoch = 1")

        verify = store.verify_snapshot

        def check_snapshot(path, number):
            if failure == "validation" and path.name == ".tmp-agent0.db":
                assert path.is_file()
                raise ValueError("staged verification failed")
            verify(path, number)

        def check_writer():
            if failure == "lease" and (root / ".tmp-agent0.db").is_file():
                raise ValueError("writer lease lost before rename")

        monkeypatch.setattr(store, "verify_snapshot", check_snapshot)
        with pytest.raises(ValueError, match="failed|lease lost"):
            store.publish(db, 0, root, local, check_writer=check_writer)

    assert snapshot.read_bytes() == original
    assert not list(root.glob(".tmp-*"))


def test_reclaims_expired_lease_only_for_same_persisted_installation(tmp_path, monkeypatch):
    root, local = tmp_path / "sync", tmp_path / "local"
    root.mkdir()
    local.mkdir()
    identity = local / "device_id"
    identity.write_text("other-installation\n", encoding="utf-8")
    path = root / "agent0.db.lock"
    lock.write_json(path, vars(lock.Lease("writer-1", 3, 100, 60)))
    monkeypatch.setattr(lock.time, "time", lambda: 160)
    with pytest.raises(ValueError, match="already held"):
        with lock.acquire(root, local, 0, "writer-1"):
            pass
    identity.write_text("writer-1\n", encoding="utf-8")
    monkeypatch.setattr(lock.time, "time", lambda: 159)
    with pytest.raises(ValueError, match="already held"):
        with lock.acquire(root, local, 0, "writer-1"):
            pass
    monkeypatch.setattr(lock.time, "time", lambda: 160)
    with lock.acquire(root, local, 0, "writer-1") as (lease, check):
        assert lease.epoch == 3
        check()
    assert not path.exists()


def test_wait_local_lock_retries_contention_but_not_append_failure(tmp_path, monkeypatch):
    import errno
    from contextlib import contextmanager

    attempts = []
    sleeps = []

    @contextmanager
    def busy_twice(path):
        attempts.append(path)
        if len(attempts) < 3:
            raise BlockingIOError(errno.EAGAIN, "busy")
        yield

    monkeypatch.setattr(lock, "local_lock", busy_twice)
    monkeypatch.setattr(lock.time, "sleep", sleeps.append)
    path = tmp_path / "inbox.lock"
    with pytest.raises(OSError, match="append failed"):
        with lock.wait_local_lock(path, 2):
            raise OSError("append failed")
    assert attempts == [path, path, path]
    assert len(sleeps) == 2
