import json
import sqlite3
import sys
from contextlib import closing

import pytest

from mneme import compact, ingest, rollover, store
from mneme.cli import main
from mneme.ingest import ingest_once
from mneme.query import search

FAKE = r'''
import json, sys
prompt = sys.stdin.read()
if prompt.startswith(("[mneme-compact:final]", "[mneme-compact:style]")):
    n = prompt.count("가짜 기록")
    print(json.dumps({"summary": f"요약 {n}건: 결론 먼저.", "work_style": "짧게."}, ensure_ascii=False))
else:
    print("부분 요약")
'''


@pytest.fixture
def storage(tmp_path, monkeypatch):
    root, local = tmp_path / "sync", tmp_path / "local"
    script = tmp_path / "fake_summarizer.py"
    script.write_text(FAKE, encoding="utf-8")
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.setenv("MNEME_SUMMARIZER", f'"{sys.executable}" -X utf8 "{script}"')
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    return root, local


def _write(root, start, count, *, size=50, day="2026-01-01"):
    path = root / "inbox" / "test-device" / f"{day}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        for index in range(start, start + count):
            file.write(json.dumps({
                "version": 1, "id": f"019b76da-a800-7001-8000-{index:012x}",
                "created_at": f"{day}T00:{index // 60 % 60:02d}:{index % 60:02d}.000Z", "source": "cli",
                "actor": "user", "session_id": "test", "content": f"가짜 기록 {index} " + "x" * size,
            }) + "\n")


def _db(path, sql, *args):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(sql, args).fetchall()


def _compact(capsys):
    assert main(["compact", "--force"]) == 0
    return json.loads(capsys.readouterr().out)


def _rollover_events(root):
    return [json.loads(line) for path in (root / "inbox").glob("*/*.jsonl")
            for line in path.read_text(encoding="utf-8").splitlines() if '"rollover"' in line]


def _assert_rolled(root, local):
    assert store.active_number(root) == 1 and not (root / "agent2.db").exists()
    events = _rollover_events(root)
    assert len(events) == 1 and events[0]["db_n"] == 0 and events[0]["next_db_n"] == 1
    assert _db(local / "agent0.db", "SELECT archived, archived_at FROM db_meta") == [(1, events[0]["created_at"])]
    assert _db(root / "agent1.db", "SELECT db_n, created_at, compact_count, archived FROM db_meta") == [
        (1, events[0]["created_at"], 0, 0)]
    assert not list(root.glob("agent*.lock")) and not list(root.rglob("*-journal"))
    # 02 4단계: 보관 표시를 담은 N도 다시 발행한다.
    assert _db(root / "agent0.db", "SELECT archived, archived_at FROM db_meta") == [(1, events[0]["created_at"])]


def test_two_compacts_then_rollover_and_new_records_go_to_agent1(storage, capsys):
    root, local = storage
    _write(root, 1, 6)
    ingest_once()
    first = _compact(capsys)
    _write(root, 100, 4, day="2026-01-02")
    ingest_once()
    assert search("가짜 기록")["items"]
    second = _compact(capsys)
    assert (first["compact_no"], second["compact_no"], second["rollover"]) == (1, 2, 1)
    _assert_rolled(root, local)
    active = search("가짜 기록")
    assert active["db_n"] == 1 and active["items"] == []
    assert search("가짜 기록", scope="previous_summary")["items"] == []
    archived = _db(root / "agent0.db", "SELECT count(*) FROM records")  # 발행된 N은 그대로
    _write(root, 200, 3, day="2026-01-03")
    stats = ingest_once()
    assert stats["ingested"] == 3 and stats["held"] == 0 and stats["quarantined"] == 0
    assert _db(local / "agent1.db", "SELECT count(*) FROM records") == [(3,)]
    assert _db(root / "agent0.db", "SELECT count(*) FROM records") == archived

    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["active_db"] == 1
    # 02 backfill: 새 DB에 자체 summary가 없으면 직전 DB의 최신 summary를 붙인다.
    assert main(["context", "--format", "json"]) == 0
    core = json.loads(capsys.readouterr().out)
    assert core["db_n"] == 1 and core["backfill"] == "agent0:1"
    assert [s["id"] for s in core["summaries"]] == [second["summary_id"]]
    assert core["work_style"] == "짧게." and len(core["records"]) == 3


@pytest.mark.parametrize("archive", ["intact", "damaged", "legacy_style", "recoverable", "unarchived"])
def test_first_compact_after_rollover_uses_only_latest_archive_summary(storage, capsys, monkeypatch, archive):
    root, local = storage
    _write(root, 1, 6)
    ingest_once()
    _compact(capsys)
    _write(root, 100, 4, day="2026-01-02")
    ingest_once()
    assert _compact(capsys)["rollover"] == 1
    _write(root, 200, 6, size=350, day="2026-01-03")
    ingest_once()
    previous = root / "agent0.db"
    snapshot = previous.read_bytes()
    local_archive = local / previous.name
    recoverable_summary = "이전 작업 요약 " * 23
    if archive == "damaged":
        # 다른 기기와 같이 직전 로컬 작업 DB가 없으면 보관본을 복구할 수 없다.
        local_archive.unlink()
        previous.write_bytes(b"damaged snapshot")
    elif archive == "legacy_style":
        with closing(sqlite3.connect(previous)) as db, db:
            db.execute("ALTER TABLE records RENAME COLUMN work_style TO style")
    elif archive in ("recoverable", "unarchived"):
        with closing(sqlite3.connect(local_archive)) as db, db:
            db.execute("UPDATE records SET content=? WHERE compact_no=2", (recoverable_summary,))
            if archive == "unarchived":  # R066b: N+1 발행 뒤 N 보관 표시 전에 멈춤(자기 rollover 이벤트는 남음)
                db.execute("UPDATE db_meta SET archived=0, archived_at=NULL")
        previous.write_bytes(b"damaged snapshot")
        local_snapshot = local_archive.read_bytes()

    prompts = []

    def fake_call(config, prompt):
        prompts.append(prompt)
        return ('{"summary": "새 요약", "work_style": ""}'
                if prompt.startswith(("[mneme-compact:final]", "[mneme-compact:style]")) else "부분 요약")

    monkeypatch.setattr(compact, "_call", fake_call)
    monkeypatch.setenv("MNEME_COMPACT_CHUNK_TOKENS", "1200")  # 지시문(약 760토큰) + 조각
    assert main(["compact", "--dry-run", "--force"]) == 0
    preview = capsys.readouterr()
    plan = json.loads(preview.out)
    if archive == "damaged":
        # 이어 붙일 이전 summary를 읽을 수 없으면 사슬을 끊지 않게 보류한다(이벤트·횟수 그대로).
        assert plan["skipped"] == "previous_snapshot_unavailable" and not prompts
        assert main(["compact", "--force"]) == 1
        result = capsys.readouterr()
        assert json.loads(result.out)["held"] == "previous_snapshot_unavailable" and not prompts
        assert "backfill_snapshot_unavailable (agent0.db)" in result.err
        assert _db(local / "agent1.db", "SELECT count(*), (SELECT compact_count FROM db_meta) FROM records "
                   "WHERE kind='summary'") == [(0, 0)]
        assert not any('"compact"' in line and '"db_n":1' in line for path in (root / "inbox").glob("*/*.jsonl")
                       for line in path.read_text(encoding="utf-8").splitlines())
        return
    assert not prompts and plan["chunks"] > 1
    if archive in ("recoverable", "unarchived"):
        assert previous.read_bytes() == b"damaged snapshot"
        assert local_archive.read_bytes() == local_snapshot
    assert main(["compact", "--force"]) == 0
    result = capsys.readouterr()
    assert json.loads(result.out)["db_n"] == 1
    assert sum("<records>\n" in prompt for prompt in prompts) == plan["chunks"]

    def prior(tag):
        prompt = [p for p in prompts if p.startswith(f"[mneme-compact:{tag}]")][-1]
        return prompt.split("<previous>\n", 1)[1].split("</previous>", 1)[0]
    # D32: 이 DB에 없는 프로젝트는 직전 DB의 같은 프로젝트 summary에 이어 붙인다.
    if archive in ("intact", "legacy_style"):
        assert prior("final").startswith("### ") and prior("final").endswith("요약 4건: 결론 먼저.\n")
    else:
        assert prior("final") == {"damaged": ""}.get(archive, f"{recoverable_summary}\n")
    assert prior("style") == ("work_style: 짧게.\n" if archive in ("intact", "recoverable", "unarchived") else "")
    for err in (preview.err, result.err):
        assert ("backfill_snapshot_unavailable (agent0.db)" in err) == (archive == "damaged")
    style = "짧게." if archive in ("intact", "recoverable", "unarchived") else None
    replaced = None if archive == "damaged" else _db(
        local / "agent0.db", "SELECT id FROM records WHERE kind='summary' AND compact_no=2")[0][0]
    assert _db(local / "agent1.db", "SELECT work_style, supersedes FROM records WHERE kind='summary'") == [
        (style, replaced)]

    previous.write_bytes(snapshot)
    _write(root, 300, 3, day="2026-01-04")
    ingest_once()
    previous.write_bytes(b"damaged snapshot")
    assert main(["compact", "--dry-run", "--force"]) == 0
    assert "backfill_snapshot_unavailable" not in capsys.readouterr().err


def test_size_limit_rolls_over_without_empty_chain(storage, monkeypatch):
    root, local = storage
    monkeypatch.setattr(store, "MAX_SIZE_BYTES", 80_000)  # 빈 DB(약 70KB)보다 크게, init과 다음 DB 설정 모두
    _write(root, 1, 3)
    assert "rollover" not in ingest_once()
    _write(root, 10, 40, size=2_000, day="2026-01-02")
    stats = ingest_once()
    assert stats["rollover"] == 1 and (local / "agent0.db").stat().st_size > 80_000
    _assert_rolled(root, local)
    assert _db(root / "agent1.db", "SELECT max_size_bytes FROM db_meta") == [(80_000,)]
    for _ in range(2):  # 빈 N+1은 한도와 무관하게 다시 전환하지 않는다
        assert "rollover" not in ingest_once()
    assert not (root / "agent2.db").exists()


def _set_max(local):
    with closing(sqlite3.connect(local / "agent0.db")) as db, db:
        db.execute("UPDATE db_meta SET compact_count = max_compact")


@pytest.mark.parametrize("stage", ["after_event", "after_new_db", "before_archive", "before_republish"])
def test_crash_at_each_stage_then_rerun_converges(storage, monkeypatch, stage):
    root, local = storage
    _write(root, 1, 3)
    ingest_once()
    _set_max(local)
    real_append, real_publish, real_archive = ingest._append_event, store.publish, rollover._archive

    def append(*args, **kwargs):
        real_append(*args, **kwargs)
        if args[2].get("event") == "rollover":
            raise OSError("crash after event")

    def publish(db, number, *args, **kwargs):
        if number == 1:
            raise OSError("crash before N+1 publish")
        return real_publish(db, number, *args, **kwargs)

    def archive(*args):
        raise OSError("crash before archive")

    published = []

    def republish(db, number, *args, **kwargs):
        if number == 0 and published:
            raise OSError("crash before N republish")
        published.append(number)
        return real_publish(db, number, *args, **kwargs)
    patch = {"after_event": (ingest, "_append_event", append),
             "after_new_db": (store, "publish", publish),
             "before_archive": (rollover, "_archive", archive),
             "before_republish": (store, "publish", republish)}[stage]
    monkeypatch.setattr(*patch)
    with pytest.raises(OSError):
        ingest_once()
    monkeypatch.undo()
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    assert store.active_number(root) == (1 if stage in ("before_archive", "before_republish") else 0)
    assert not list(root.glob("agent*.lock"))
    _write(root, 50, 2, day="2026-01-02")
    first = ingest_once()
    if stage not in ("before_archive", "before_republish"):
        assert first["rollover"] == 1 and first["ingested"] == 0  # N에 더 적재하지 않는다
        ingest_once()
    _assert_rolled(root, local)
    assert _db(local / "agent1.db", "SELECT count(*) FROM records") == [(2,)]
    assert _db(local / "agent0.db", "SELECT count(*) FROM records") == [(3,)]
    assert "rollover" not in ingest_once()


def _set(local, sql):
    with closing(sqlite3.connect(local / "agent0.db")) as db, db:
        db.execute(sql)


def _compact_events(root):
    return [json.loads(line) for path in (root / "inbox").glob("*/*.jsonl")
            for line in path.read_text(encoding="utf-8").splitlines() if '"compact"' in line]


def test_unapplied_compact_is_replayed_before_ingest_rollover(storage, capsys, monkeypatch):
    root, local = storage
    _write(root, 1, 6)
    ingest_once()
    _compact(capsys)
    _write(root, 100, 4, day="2026-01-02")
    ingest_once()

    def crash(*args, **kwargs):
        raise OSError("crash after compact event")
    monkeypatch.setattr(compact.store, "apply_compact", crash)
    assert main(["compact", "--force"]) == 1
    capsys.readouterr()
    monkeypatch.undo()
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    lost = _compact_events(root)[-1]["summary"]["id"]
    _set(local, "UPDATE db_meta SET max_size_bytes = 1")  # 크기 기준으로 전환할 차례
    assert ingest_once()["rollover"] == 1
    for path in (local / "agent0.db", root / "agent0.db"):
        assert _db(path, "SELECT count(*) FROM records WHERE id = ?", lost) == [(1,)]
        assert _db(path, "SELECT compact_count FROM db_meta") == [(2,)]


def test_unreplayable_compact_blocks_ingest_rollover(storage):
    root, local = storage
    _write(root, 1, 3)
    ingest_once()
    device = ingest._device_id(root.resolve(), local)
    bogus = ingest._new_event(
        "compact", rollover.lock.Lease(device, 0, 0.0, 60), 0, compact_no=1,
        compacted=["019b76da-a800-7001-8000-00000000ffff"],
        summary={"id": "019b76da-a800-7001-8000-00000000fffe", "created_at": "2026-01-02T00:00:00.000Z",
                 "content": "가짜", "token_count": 2, "meta_json": {"version": 1}})
    ingest._append_event(root.resolve(), local, bogus, lambda: None)
    _set(local, "UPDATE db_meta SET max_size_bytes = 1")
    stats = ingest_once()
    assert stats["blocked"] == "compact_replay_failed" and "rollover" not in stats
    assert store.active_number(root) == 0 and _rollover_events(root) == []
    assert json.loads((local / "compact-status.json").read_text(encoding="utf-8"))["event_id"] == bogus["id"]


def test_records_applied_before_crash_are_not_duplicated_into_next_db(storage, capsys, monkeypatch):
    root, local = storage
    _write(root, 1, 3)
    ingest_once()
    _write(root, 10, 2, day="2026-01-02")
    real = store.publish

    def crash(*args, **kwargs):
        raise OSError("crash after apply, before state")
    monkeypatch.setattr(store, "publish", crash)
    with pytest.raises(OSError):
        ingest_once()
    monkeypatch.setattr(store, "publish", real)
    _set(local, "UPDATE db_meta SET compact_count = max_compact")
    out = _compact(capsys)
    assert out["rollover"] == 1
    assert _db(root / "agent0.db", "SELECT count(*) FROM records") == [(5,)]  # 재발행에 포함
    stats = ingest_once()
    assert stats["duplicate"] == 2 and stats["ingested"] == 0
    assert _db(local / "agent1.db", "SELECT count(*) FROM records") == [(0,)]


def test_max_size_below_empty_db_stops_before_event(storage, monkeypatch):
    root, local = storage
    monkeypatch.setenv("MNEME_MAX_SIZE_BYTES", "1000")
    _write(root, 1, 3)
    with pytest.raises(ValueError, match="empty DB"):
        ingest_once()
    assert _rollover_events(root) == [] and store.active_number(root) == 0
    assert _db(local / "agent0.db", "SELECT max_size_bytes FROM db_meta") == [(1000,)]


def test_agent0_init_reads_limit_settings(storage, monkeypatch):
    root, local = storage
    monkeypatch.setenv("MNEME_MAX_COMPACT", "1")
    monkeypatch.setenv("MNEME_MAX_SIZE_BYTES", "2000000")
    _write(root, 1, 3)
    ingest_once()
    assert _db(root / "agent0.db", "SELECT max_compact, max_size_bytes FROM db_meta") == [(1, 2_000_000)]


@pytest.mark.parametrize("stage", ["after_event", "after_new_db"])
def test_crash_during_compact_triggered_rollover(storage, capsys, monkeypatch, stage):
    root, local = storage
    _write(root, 1, 6)
    ingest_once()
    _set(local, "UPDATE db_meta SET compact_count = max_compact")
    real_append, real_publish = ingest._append_event, store.publish

    def append(*args, **kwargs):
        real_append(*args, **kwargs)
        if args[2].get("event") == "rollover":
            raise OSError("crash after event")

    def publish(db, number, *args, **kwargs):
        if number == 1:
            raise OSError("crash before N+1 publish")
        return real_publish(db, number, *args, **kwargs)
    monkeypatch.setattr(*{"after_event": (ingest, "_append_event", append),
                          "after_new_db": (store, "publish", publish)}[stage])
    assert main(["compact", "--force"]) == 1
    capsys.readouterr()
    monkeypatch.undo()
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.setenv("MNEME_SUMMARIZER", f'"{sys.executable}" -c "raise SystemExit(1)"')
    assert main(["compact", "--force"]) == 0
    assert json.loads(capsys.readouterr().out) == {"rollover": 1, "db_n": 0}
    _assert_rolled(root, local)


def test_core_uses_previous_summary_until_new_db_has_its_own(storage, capsys):
    root, local = storage
    _write(root, 1, 6)
    ingest_once()
    _compact(capsys)
    _write(root, 100, 4, day="2026-01-02")
    ingest_once()
    second = _compact(capsys)
    _write(root, 200, 12, day="2026-01-03")  # 원본 10건 이상이어도
    ingest_once()
    assert main(["context", "--format", "json"]) == 0
    core = json.loads(capsys.readouterr().out)
    assert core["db_n"] == 1 and core["work_style"] == "짧게."
    assert [s["id"] for s in core["summaries"]] == [second["summary_id"]]
