import json
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest

from mneme import ingest, ops
from mneme.cli import main
from mneme.ingest import ingest_once
from mneme.query import search

FAKE = r'''
import json, sys
prompt = sys.stdin.read()
print(json.dumps({"summary": "결론 먼저.", "work_style": "짧게."}, ensure_ascii=False)
      if prompt.startswith(("[mneme-compact:final]", "[mneme-compact:style]")) else "부분")
'''


@pytest.fixture
def storage(tmp_path, monkeypatch):
    root, local, user = tmp_path / "sync", tmp_path / "local", tmp_path / "user"
    user.mkdir()
    script = tmp_path / "fake_summarizer.py"
    script.write_text(FAKE, encoding="utf-8")
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.setenv("MNEME_SUMMARIZER", f'"{sys.executable}" -X utf8 "{script}"')
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    return root, local


def _write(root, start, count, day):
    path = root / "inbox" / "test-device" / f"{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        for index in range(start, start + count):
            file.write(json.dumps({
                "version": 1, "id": f"019b76da-a800-7001-8000-{index:012x}",
                "created_at": f"{day}T00:00:{index % 60:02d}.000Z", "source": "cli", "actor": "user",
                "session_id": "test", "content": f"가짜 기록 {index} " + "x" * 50,
            }) + "\n")


def _history(root, capsys):
    """원본 → compact 2회 → agent1로 전환 → agent1 원본, 그리고 깨진 줄 하나."""
    _write(root, 1, 6, "2026-01-01")
    ingest_once()
    assert main(["compact", "--force"]) == 0
    _write(root, 100, 4, "2026-01-02")
    ingest_once()
    assert main(["compact", "--force"]) == 0
    _write(root, 200, 3, "2026-01-03")
    with (root / "inbox" / "test-device" / "2026-01-03.jsonl").open("a", encoding="utf-8") as file:
        file.write("{broken\n")
    ingest_once()
    capsys.readouterr()


def _run(capsys, *args):
    code = main(list(args))
    return code, json.loads(capsys.readouterr().out)


def _rows(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT id, kind, compacted, summary_id, content FROM records ORDER BY id").fetchall()


def test_rebuild_skips_previously_compacted_injected_records(storage, capsys, tmp_path, monkeypatch):
    root, _ = storage
    day = "2026-01-01"
    _write(root, 1, 6, day)
    path = root / "inbox" / "test-device" / f"{day}.jsonl"
    records = [dict(json.loads(line), session_id="cc:test", content="<task-notification>" + "x" * 50)
               for line in path.read_text(encoding="utf-8").splitlines()]
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    with monkeypatch.context() as legacy:
        legacy.setattr(ingest, "PREFIXES", {})
        assert ingest_once()["ingested"] == len(records)
        assert main(["compact", "--force"]) == 0
    capsys.readouterr()

    rebuilt = tmp_path / "rebuilt"
    code, result = _run(capsys, "rebuild", "--out", str(rebuilt))
    assert code == 1 and result["differs"] == [0]
    assert (result["records"], result["summaries"], result["conflicts"]) == (0, 1, [])
    with closing(sqlite3.connect(rebuilt / "agent0.db")) as db:
        assert db.execute("SELECT session_id FROM records WHERE kind='summary'").fetchall() == [("cc:test",)]


@pytest.mark.parametrize("change", ["ADD COLUMN meta_json TEXT", "RENAME COLUMN work_style TO style"])
def test_legacy_schemas_stop_at_command_boundary_and_rebuild_from_inbox(storage, capsys, change):
    root, local = storage
    _write(root, 1, 1, "2026-01-01")
    assert ingest_once()["ingested"] == 1
    published, working = (directory / "agent0.db" for directory in (root, local))
    for path, table, commands in (
        (working, "db_meta", (["ingest", "--once"], ["status", "--json"])),
        (published, "records", (["context", "--format", "json"], ["ingest", "--once"], ["status", "--json"])),
    ):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(f"ALTER TABLE {table} {change if table == 'records' else 'ADD COLUMN meta_json TEXT'}")
        before = {saved: saved.read_bytes() for saved in (published, working)}
        for argv in commands:
            assert main(argv) == 1
            result = capsys.readouterr()
            assert result.out == ""
            assert result.err == f"mneme {argv[0]}: 옛 스키마: mneme rebuild 또는 다시 가져오기\n"
        assert {saved: saved.read_bytes() for saved in before} == before

    code, rebuilt = _run(capsys, "rebuild", "--apply")
    assert code == 0 and rebuilt["applied"] and rebuilt["differs"] == [0]
    assert _rows(published) == _rows(working)
    assert len(_rows(working)) == 1
    assert main(["status", "--json"]) == 0


def test_rebuild_reproduces_work_dbs_from_inbox(storage, capsys, tmp_path):
    root, local = storage
    _history(root, capsys)
    code, out = _run(capsys, "rebuild", "--out", str(tmp_path / "rebuilt"))
    assert code == 0, out
    assert out["db_n"] == 1 and out["conflicts"] == [] and out["differs"] == []
    assert (out["records"], out["summaries"]) == (13, 2)
    for number in (0, 1):
        assert _rows(tmp_path / "rebuilt" / f"agent{number}.db") == _rows(local / f"agent{number}.db")


def test_diagnostic_rebuild_quarantines_damaged_batch_in_output(storage, capsys, tmp_path):
    root, local = storage
    _write(root, 1, 1, "2026-01-01")
    ingest_once()
    batch = root / "inbox" / "test-device" / "outputs" / f"0-019b76da-a800-7001-8000-000000000001-{'0' * 64}.json"
    batch.parent.mkdir()
    batch.write_bytes(b"damaged")
    target = tmp_path / "rebuilt"

    code, out = _run(capsys, "rebuild", "--out", str(target))

    assert code == 0 and out["quarantined"] == 1
    assert not (local / "quarantine").exists()
    marker, = (target / "quarantine").glob("*.json")
    assert json.loads(marker.read_text(encoding="utf-8"))["path"] == batch.relative_to(root).as_posix()


def test_rebuild_apply_restores_lost_work_db(storage, capsys):
    root, local = storage
    _history(root, capsys)
    expected = _rows(local / "agent1.db")
    with closing(sqlite3.connect(local / "agent1.db")) as db, db:
        db.execute("DELETE FROM records")  # 작업 DB 손상
    code, out = _run(capsys, "rebuild")
    assert code == 1 and out["differs"] == [1]
    code, out = _run(capsys, "rebuild", "--apply")
    assert code == 0 and out["applied"]
    assert _rows(local / "agent1.db") == expected
    assert not list(local.glob("*.bak"))  # 검증 뒤 백업 제거
    assert _run(capsys, "verify", "--json")[0] == 0


def test_search_refreshes_same_snapshot_number_after_rebuild(storage, capsys):
    root, _ = storage
    _write(root, 1, 1, "2026-01-01")
    ingest_once()
    with closing(sqlite3.connect(root / "agent0.db")) as db, db:
        db.execute("UPDATE records SET content = 'fixture before rebuild'")
    before = search("before rebuild")
    assert before["db_n"] == 0 and len(before["items"]) == 1
    code, result = _run(capsys, "rebuild", "--apply")
    assert code == 0 and result["applied"]
    assert search("before rebuild")["items"] == []
    assert search("가짜 기록")["items"] == before["items"]


def test_verify_detects_corrupt_snapshot(storage, capsys):
    root, local = storage
    _history(root, capsys)
    code, out = _run(capsys, "verify", "--json")
    assert code == 0 and [s["status"] for s in out["snapshots"]] == ["ok", "ok"]
    snapshot = root / "agent1.db"
    data = bytearray(snapshot.read_bytes())
    data[100:4000] = b"\xff" * 3900
    snapshot.write_bytes(bytes(data))
    code, out = _run(capsys, "verify", "--json")
    assert code == 1 and out["snapshots"][1]["problems"] == ["snapshot_invalid"]


def test_verify_detects_work_db_mismatch(storage, capsys):
    root, local = storage
    _history(root, capsys)
    with closing(sqlite3.connect(local / "agent0.db")) as db, db:
        db.execute("UPDATE db_meta SET compact_count = 0")
    code, out = _run(capsys, "verify", "--json")
    assert code == 1 and out["snapshots"][0]["problems"] == ["work_db_differs"]


def test_doctor_on_empty_environment_warns(storage, capsys, monkeypatch):
    monkeypatch.setenv("PATH", "")
    code, checks = _run(capsys, "doctor", "--json")
    assert code == 0
    states = {c["check"]: c["status"] for c in checks}
    assert states["home_writable"] == "warn" and states["hook_claude-code"] == "warn"
    assert states["claude_code_retention"] == "warn" and states["summarizer"] in ("ok", "warn")
    assert states["queue"] == states["quarantine"] == states["sync_leftovers"] == "ok"
    retention = next(c for c in checks if c["check"] == "claude_code_retention")
    assert "세션마다 import" in retention["hint"]


@pytest.mark.parametrize(("channel", "variable", "filename"), [
    ("claude-code", "CLAUDE_CONFIG_DIR", "settings.json"),
    ("codex", "CODEX_HOME", "hooks.json"),
])
@pytest.mark.parametrize(("lang", "instruction", "state"), [
    ("en", "merge the output", "hook none"),
    ("ko", "출력을", "훅 없음"),
])
def test_hook_install_and_doctor_name_config_destination(storage, tmp_path, capsys, monkeypatch,
                                                          channel, variable, filename, lang, instruction, state):
    custom = tmp_path / "custom settings"
    monkeypatch.setenv(variable, str(custom))
    monkeypatch.setenv("MNEME_LANG", lang)
    command = f"mneme install {channel} --dry-run"
    assert main(["install", channel]) == 1
    output = capsys.readouterr().out
    assert command in output and str(custom / filename) in output and instruction in output
    _, checks = _run(capsys, "doctor", "--json")
    hint = next(check["hint"] for check in checks if check["check"] == f"hook_{channel}")
    assert hint.startswith(state)
    assert command in hint and str(custom / filename) in hint and instruction in hint


def test_doctor_fails_when_local_inside_home(storage, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("MNEME_LOCAL", str(tmp_path / "sync" / "local"))
    code, checks = _run(capsys, "doctor", "--json")
    assert code == 1 and {c["check"]: c["status"] for c in checks}["local_dir"] == "fail"


def test_doctor_reads_retention_and_leftovers(storage, capsys, monkeypatch):
    root, _ = storage
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "~/custom-claude")
    settings = ops.Path.home() / "custom-claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"cleanupPeriodDays": 365}), encoding="utf-8")
    root.mkdir()
    (root / ".tmp-agent0.db").touch()
    (root / "agent0.db-journal").touch()
    _, checks = _run(capsys, "doctor", "--json")
    states = {c["check"]: c for c in checks}
    assert states["claude_code_retention"]["status"] == "ok"
    assert states["sync_leftovers"]["status"] == "warn"
    assert settings.read_text(encoding="utf-8") == json.dumps({"cleanupPeriodDays": 365})  # 읽기만


def _bak(local):
    return sorted(p.name for p in local.glob("agent*.db.*.bak"))


def _fail(capsys, *args):
    code = main(list(args))
    captured = capsys.readouterr()
    return code, captured.err


def test_apply_refuses_to_drop_rows_without_force(storage, capsys):
    root, local = storage
    _history(root, capsys)
    before = _rows(local / "agent1.db")
    for path in (root / "inbox").glob("*/*.jsonl"):  # agent1의 ingest 이벤트 줄을 잃었다
        kept = [line for line in path.read_text(encoding="utf-8").splitlines()
                if not ('"event":"ingest"' in line and '"db_n":1' in line)]
        path.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "would drop" in err
    assert _rows(local / "agent1.db") == before and _bak(local) == []
    code, out = _run(capsys, "rebuild", "--apply", "--force")
    assert code == 0 and out["dropped"] == {"1": 3}
    assert _rows(local / "agent1.db") == []
    # 손실을 감수한 교체는 .bak을 남겨 버린 행을 되찾을 수 있게 한다.
    backups = sorted(ops.Path(p).name for p in out["backups"])
    assert backups == _bak(local) and len(backups) == 2
    assert _rows(local / next(b for b in backups if b.startswith("agent1."))) == before
    assert out["dropped_published"] == {"1": 3}
    [snapshot] = [ops.Path(p) for p in out["published_backups"] if p.endswith("agent1.db")]
    assert _rows(snapshot) == before  # 발행 DB의 버린 행도 되찾을 수 있다


def _drop_ingest_events(root, number):
    for path in (root / "inbox").glob("*/*.jsonl"):
        kept = [line for line in path.read_text(encoding="utf-8").splitlines()
                if not ('"event":"ingest"' in line and f'"db_n":{number}' in line)]
        path.write_text("".join(line + "\n" for line in kept), encoding="utf-8")


def test_apply_counts_rows_only_in_published_db_as_loss(storage, capsys):
    root, local = storage
    _history(root, capsys)
    published = _rows(root / "agent1.db")
    _drop_ingest_events(root, 1)
    with closing(sqlite3.connect(local / "agent1.db")) as db, db:
        db.execute("DELETE FROM records")  # 행은 발행 DB에만 남았다
    snapshot = (root / "agent1.db").read_bytes()
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "would drop" in err and "published {1: 3}" in err
    assert (root / "agent1.db").read_bytes() == snapshot
    code, out = _run(capsys, "rebuild", "--apply", "--force")
    assert code == 0 and out["dropped"] == {} and out["dropped_published"] == {"1": 3}
    [copy] = [ops.Path(p) for p in out["published_backups"] if p.endswith("agent1.db")]
    assert _rows(copy) == published and _rows(root / "agent1.db") == []


def test_apply_backup_names_are_unique_per_run(storage, capsys, monkeypatch):
    root, local = storage
    _history(root, capsys)
    _drop_ingest_events(root, 1)
    monkeypatch.setattr(ops, "_now", lambda: "20260101T000000")  # 같은 초
    tokens = iter(["aaaa", "bbbb"])
    monkeypatch.setattr(ops.secrets, "token_hex", lambda n: next(tokens))
    old = local / "agent1.db.20260101T000000-aaaa.bak"  # 이전 실행이 남긴 백업
    old.write_bytes(b"earlier backup")
    code, out = _run(capsys, "rebuild", "--apply", "--force")
    assert code == 0 and old.read_bytes() == b"earlier backup"
    assert sorted(ops.Path(p).name for p in out["backups"]) == [
        "agent0.db.20260101T000000-bbbb.bak", "agent1.db.20260101T000000-bbbb.bak"]


def test_apply_holds_writer_lease_through_replay(storage, capsys, monkeypatch):
    root, local = storage
    _history(root, capsys)
    _write(root, 300, 2, "2026-01-04")
    real = ops.replay
    blocked = []

    def racing(*args):
        with pytest.raises((OSError, ValueError)):
            ingest_once()  # writer lease를 잡고 있어 적재가 끼어들 수 없다
        blocked.append(True)
        return real(*args)
    monkeypatch.setattr(ops, "replay", racing)
    assert _run(capsys, "rebuild", "--apply")[0] == 0 and blocked
    monkeypatch.setattr(ops, "replay", real)
    stats = ingest_once()
    assert stats["ingested"] == 2 and stats["held"] == 0
    assert len(_rows(local / "agent1.db")) == 5


@pytest.mark.parametrize("failure", ["publish", "copy"])
def test_apply_failure_restores_work_dbs(storage, capsys, monkeypatch, failure):
    root, local = storage
    _history(root, capsys)
    before = {n: _rows(local / f"agent{n}.db") for n in (0, 1)}

    def boom(*args, **kwargs):
        raise OSError(f"{failure} failed")
    monkeypatch.setattr(*{"publish": (ops.store, "publish", boom),
                          "copy": (ops.shutil, "copyfileobj", boom)}[failure])
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "failed" in err
    assert {n: _rows(local / f"agent{n}.db") for n in (0, 1)} == before
    assert _bak(local) == [] and not list(local.glob(".rebuild-*"))


def test_apply_refuses_hot_journal(storage, capsys):
    root, local = storage
    _history(root, capsys)
    (local / "agent0.db-journal").write_bytes(b"x")
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "journal" in err
    assert _bak(local) == []


def test_doctor_isolates_a_crashing_check(storage, capsys, monkeypatch):
    def crash():
        raise RuntimeError("check crashed")

    monkeypatch.setattr(ops, "CHECKS", [
        (name, crash if name == "claude_code_retention" else run) for name, run in ops.CHECKS
    ])
    code, checks = _run(capsys, "doctor", "--json")
    states = {c["check"]: c["status"] for c in checks}
    assert code == 1 and states["claude_code_retention"] == "fail"
    assert len(checks) == len(ops.CHECKS) and states["sync_leftovers"] == "ok"


def test_apply_republishes_changed_archived_db(storage, capsys):
    root, local = storage
    _history(root, capsys)
    full = _rows(root / "agent0.db")
    for path in (local / "agent0.db", root / "agent0.db"):  # 보관 DB의 원본 한 건이 사라짐
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM records WHERE id = (SELECT min(id) FROM records WHERE kind='record')")
    code, out = _run(capsys, "rebuild", "--apply")
    assert code == 0 and 0 in out["differs"]
    assert _rows(root / "agent0.db") == full == _rows(local / "agent0.db")
    assert _run(capsys, "verify", "--json")[0] == 0


def test_apply_publish_failure_midway_restores_published_snapshots(storage, capsys, monkeypatch):
    root, local = storage
    _history(root, capsys)
    for path in (local / "agent0.db", root / "agent0.db"):  # 보관 DB가 바뀌어 0과 1을 모두 다시 발행
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM records WHERE id = (SELECT min(id) FROM records WHERE kind='record')")
    before = {n: (root / f"agent{n}.db").read_bytes() for n in (0, 1)}
    real = ops.store.publish

    def second_fails(db, number, *args, **kwargs):
        if number == 1:
            raise OSError("publish failed")
        return real(db, number, *args, **kwargs)
    monkeypatch.setattr(ops.store, "publish", second_fails)
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "publish failed" in err
    assert {n: (root / f"agent{n}.db").read_bytes() for n in (0, 1)} == before  # 0번 발행을 되돌림
    assert _bak(local) == [] and not list(local.glob(".rebuild-*"))
    assert not list(root.glob(".tmp-*"))
    code, out = _run(capsys, "verify", "--json")
    assert code == 0, out


def test_apply_keeps_lease_alive_across_long_replay(storage, capsys, monkeypatch):
    root, local = storage
    _history(root, capsys)
    with closing(sqlite3.connect(local / "agent1.db")) as db, db:
        db.execute("DELETE FROM records")
    now = 1000.0
    real_open = ops.store.open_work_db

    def slow_open(*args, **kwargs):
        nonlocal now
        if "init" in kwargs:
            now += 36
        return real_open(*args, **kwargs)
    monkeypatch.setattr(ops.lock, "time", SimpleNamespace(time=lambda: now, monotonic=lambda: now))
    monkeypatch.setattr(ops.store, "open_work_db", slow_open)
    code, out = _run(capsys, "rebuild", "--apply")
    assert code == 0 and out["applied"]
    assert now == 1072  # Two DBs take longer than the 60-second TTL.


def _shrink_archive(root, local):
    """보관 DB의 원본 한 건을 지워 0과 1을 모두 다시 발행하게 한다."""
    for path in (local / "agent0.db", root / "agent0.db"):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM records WHERE id = (SELECT min(id) FROM records WHERE kind='record')")


def _publish_then_fail(monkeypatch, after=None):
    """1번은 root를 실제로 바꾼 뒤 실패한다. after는 실패 직전에 부른다."""
    real = ops.store.publish

    def fails(db, number, *args, **kwargs):
        result = real(db, number, *args, **kwargs)
        if number == 1:
            if after:
                after()
            raise OSError("publish failed")
        return result
    monkeypatch.setattr(ops.store, "publish", fails)


def test_apply_restore_failure_keeps_snapshots_and_continues(storage, capsys, monkeypatch):
    root, local = storage
    _history(root, capsys)
    _shrink_archive(root, local)
    before = {n: (root / f"agent{n}.db").read_bytes() for n in (0, 1)}
    restoring = []
    _publish_then_fail(monkeypatch, after=lambda: restoring.append(True))
    real_copy = ops.shutil.copyfileobj

    def copy(reader, writer, *args):
        if restoring and reader.name.endswith("agent0.db"):
            raise OSError("restore 0 failed")
        return real_copy(reader, writer, *args)
    monkeypatch.setattr(ops.shutil, "copyfileobj", copy)
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "publish failed" in err and "agent0.db not restored" in err
    assert (root / "agent1.db").read_bytes() == before[1]  # 0번이 실패해도 1번은 되돌림
    [keep] = local.glob(".rebuild-snapshots-*")
    assert str(keep) in err and (keep / "agent0.db").read_bytes() == before[0]
    assert _bak(local) == [] and not list(local.glob(".rebuild-agent*.db"))


def test_apply_restore_cleanup_failure_continues(storage, capsys, monkeypatch):
    root, local = storage
    _history(root, capsys)
    _shrink_archive(root, local)
    before = {n: (root / f"agent{n}.db").read_bytes() for n in (0, 1)}
    restoring = []
    _publish_then_fail(monkeypatch, after=lambda: restoring.append(True))
    real_unlink = ops.Path.unlink
    calls = []

    def unlink(self, *args, **kwargs):
        if restoring and self.name == ".tmp-agent0.db":
            calls.append(self)
            if len(calls) == 2:  # 복원 뒤 임시 파일 정리만 실패
                raise OSError("cleanup failed")
        return real_unlink(self, *args, **kwargs)
    monkeypatch.setattr(ops.Path, "unlink", unlink)
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "tmp-agent0.db not removed" in err
    assert {n: (root / f"agent{n}.db").read_bytes() for n in (0, 1)} == before  # 정리 실패 뒤에도 1번 복원
    [keep] = local.glob(".rebuild-snapshots-*")
    assert str(keep) in err


def test_apply_rechecks_lease_before_each_root_restore(storage, capsys, monkeypatch):
    root, local = storage
    _history(root, capsys)
    _shrink_archive(root, local)
    before = {n: (root / f"agent{n}.db").read_bytes() for n in (0, 1)}
    failed = []
    _publish_then_fail(monkeypatch, after=lambda: failed.append(True))
    real_apply = ops._apply
    checks = []

    def apply(root_, local_, out, top, publish, check_lease, **kwargs):
        def check():
            if failed:
                checks.append(True)
                if len(checks) >= 3:  # 첫 확인·0번 교체 직전은 통과, 1번 교체 직전에 lease를 잃음
                    raise ValueError("writer lease was taken")
            check_lease()
        return real_apply(root_, local_, out, top, publish, check, **kwargs)
    monkeypatch.setattr(ops, "_apply", apply)
    real_replace, restored = ops.os.replace, []

    def replace(src, dst):
        if failed and ops.Path(dst).parent == root:
            restored.append(ops.Path(dst).name)
        return real_replace(src, dst)
    monkeypatch.setattr(ops.os, "replace", replace)
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "lease lost, root agent1.db not restored" in err
    assert (root / "agent0.db").read_bytes() == before[0]
    assert restored == ["agent0.db"]  # lease를 잃은 뒤에는 root를 건드리지 않는다
    assert not list(root.glob(".tmp-*"))
    [keep] = local.glob(".rebuild-snapshots-*")
    assert str(keep) in err


def test_apply_undo_failure_keeps_backup_and_snapshots(storage, capsys, monkeypatch):
    root, local = storage
    _history(root, capsys)
    before = {n: _rows(local / f"agent{n}.db") for n in (0, 1)}
    failing = []
    _publish_then_fail(monkeypatch, after=lambda: failing.append(True))
    real_replace = ops.os.replace

    def replace(src, dst):
        if failing and str(src).endswith(".bak") and "agent1." in str(src):
            raise OSError("undo 1 failed")
        return real_replace(src, dst)
    monkeypatch.setattr(ops.os, "replace", replace)
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "agent1.db not restored" in err
    [backup] = _bak(local)
    assert backup.startswith("agent1.") and backup in err
    assert _rows(local / "agent0.db") == before[0]  # 1번이 실패해도 0번은 되돌림
    assert list(local.glob(".rebuild-snapshots-*"))


def test_apply_restores_only_replaced_snapshots(storage, capsys, monkeypatch):
    root, local = storage
    _history(root, capsys)
    _shrink_archive(root, local)
    before0 = (root / "agent0.db").read_bytes()
    real = ops.store.publish
    other = b"published by another device"

    def second_fails_before_replace(db, number, *args, **kwargs):
        if number == 1:
            (root / "agent1.db").write_bytes(other)  # lease를 잃은 사이 다른 기기가 발행
            raise OSError("lease lost")
        return real(db, number, *args, **kwargs)
    monkeypatch.setattr(ops.store, "publish", second_fails_before_replace)
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "lease lost" in err
    assert (root / "agent0.db").read_bytes() == before0
    assert (root / "agent1.db").read_bytes() == other  # 건드리지 않은 번호는 복원하지 않는다
    assert not list(local.glob(".rebuild-*"))


def test_apply_lost_lease_leaves_root_and_snapshots(storage, capsys, monkeypatch):
    root, local = storage
    _history(root, capsys)
    _shrink_archive(root, local)
    before = {n: (root / f"agent{n}.db").read_bytes() for n in (0, 1)}
    lost = []
    _publish_then_fail(monkeypatch, after=lambda: lost.append(True))
    real_apply = ops._apply

    def apply(root_, local_, out, top, publish, check_lease, **kwargs):
        def check():
            if lost:
                raise ValueError("writer lease was taken")
            check_lease()
        return real_apply(root_, local_, out, top, publish, check, **kwargs)
    monkeypatch.setattr(ops, "_apply", apply)
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "lease lost, root not restored" in err
    assert (root / "agent0.db").read_bytes() != before[0]  # 새로 발행한 root를 되돌리지 않는다
    [keep] = local.glob(".rebuild-snapshots-*")
    assert str(keep) in err and {p.name: p.read_bytes() for p in keep.iterdir()} == {
        f"agent{n}.db": before[n] for n in (0, 1)}


def test_apply_snapshot_dir_failure_removes_staged(storage, capsys, monkeypatch):
    root, local = storage
    _history(root, capsys)
    real = ops.tempfile.mkdtemp

    def mkdtemp(*args, **kwargs):
        if kwargs.get("prefix") == ".rebuild-snapshots-":
            raise OSError("mkdtemp failed")
        return real(*args, **kwargs)
    monkeypatch.setattr(ops.tempfile, "mkdtemp", mkdtemp)
    code, err = _fail(capsys, "rebuild", "--apply")
    assert code == 1 and "mkdtemp failed" in err
    assert not list(local.glob(".rebuild-*")) and _bak(local) == []
