import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from threading import Event

import pytest

from mneme import ingest, lock, outputs, rollover, store
from mneme.cli import main
from mneme.ingest import ingest_once
from mneme.store import content_hash

FIRST = "019b76da-a800-7001-8000-000000000001"
SECOND = "019b76da-a800-7001-8000-000000000002"
EVENT_ID = "019b76da-a800-7001-8000-000000000003"


@pytest.fixture
def locations(tmp_path, monkeypatch):
    root, local = tmp_path / "sync", tmp_path / "local"
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    return root, local


def record(ident=FIRST, content="가짜 프롬프트"):
    return {"version": 1, "id": ident, "created_at": "2026-01-01T00:00:00.000Z",
            "source": "cli", "actor": "user", "session_id": "test", "content": content}


def inbox_file(root, name="2026-01-01.jsonl", owner="receiver"):
    path = root / "inbox" / owner / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode()


@pytest.mark.parametrize("prompt", ["  <task-notification>Done", '  <agent-message from="reviewer">Done'])
def test_injected_inbox_lines_are_skipped_in_ingest_and_rebuild(locations, capsys, prompt):
    root, local = locations
    claude = dict(record(content=prompt), session_id="cc:test")
    codex = dict(record(SECOND, "# AGENTS.md\nRules"), session_id="codex:test", actor="unknown")
    normal = dict(record(EVENT_ID, "# AGENTS.md\nA prompt about this file"), session_id="cc:test")
    # A legacy ingest event can be logged before its record reaches the DB.
    event = dict(record("019b76da-a800-7001-8000-000000000004"))
    event = {key: event[key] for key in ("version", "id", "created_at")}
    event.update(event="ingest", device_id="receiver", db_n=0, epoch=0,
                 record_id=FIRST, source_device_id="receiver", content_sha256=content_hash(claude["content"]),
                 token_count=1)
    inbox_file(root).write_bytes(b"".join(encoded(item) + b"\n" for item in (claude, codex, normal, event)))

    stats = ingest_once()
    assert (stats["ingested"], stats["skipped"], stats["held"], stats["quarantined"]) == (1, 2, 0, 0)
    assert ingest_once()["skipped"] == 0
    rebuilt = local.parent / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 0
    assert not json.loads(capsys.readouterr().out)["conflicts"]
    for folder in (root, rebuilt):
        with closing(sqlite3.connect(folder / "agent0.db")) as db:
            assert db.execute("SELECT content FROM records").fetchall() == [(normal["content"],)]


@pytest.mark.parametrize(("first_transcript", "seconds", "duplicate"), [
    (False, 10, True), (True, -10, True), (False, 11, False),
])
def test_cross_capture_duplicate_and_rebuild(locations, capsys, first_transcript, seconds, duplicate):
    root, local = locations
    transcript = {"actor": "orchestrator", "meta_json": {"version": 1, "via": "transcript",
                  "agent": {"turn_origin": "peer", "prompt_source": "agent", "is_sidechain": True}}}
    first = {**record(), **(transcript if first_transcript else {})}
    second_time = datetime.fromisoformat(first["created_at"]) + timedelta(seconds=seconds)
    second = {**record(SECOND), **({} if first_transcript else transcript),
              "created_at": second_time.isoformat(timespec="milliseconds").replace("+00:00", "Z")}
    path = inbox_file(root)
    path.write_bytes(encoded(first) + b"\n")
    assert ingest_once()["ingested"] == 1
    with path.open("ab") as stream:
        stream.write(encoded(second) + b"\n")
    stats = ingest_once()
    assert (stats["ingested"], stats["duplicate"]) == ((0, 1) if duplicate else (1, 0))
    assert path.read_bytes().splitlines() == [encoded(first), encoded(second)]

    rebuilt = local.parent / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 0
    assert json.loads(capsys.readouterr().out)["records"] == (1 if duplicate else 2)
    with closing(sqlite3.connect(local / "agent0.db")) as live, \
            closing(sqlite3.connect(rebuilt / "agent0.db")) as restored:
        if duplicate:
            assert live.execute("SELECT actor, turn_origin, prompt_source, is_sidechain FROM records").fetchall() == [
                ("orchestrator", "peer", "agent", 1)]
        query = "SELECT * FROM records ORDER BY id"
        assert live.execute(query).fetchall() == restored.execute(query).fetchall()


def test_cross_capture_duplicate_after_rollover(locations, monkeypatch, capsys):
    root, local = locations
    local.mkdir()
    monkeypatch.setenv("MNEME_MAX_SIZE_BYTES", str(rollover.empty_size(local) + 1))
    content = "synthetic prompt " * 2000
    path = inbox_file(root)
    path.write_bytes(encoded(record(content=content)) + b"\n")
    assert ingest_once()["rollover"] == 1

    before = (root / "agent0.db").read_bytes()
    (local / "agent0.db").unlink()
    transcript = {**record(SECOND, content), "meta_json": {"version": 1, "via": "transcript",
                  "agent": {"turn_origin": "human"}}}
    with path.open("ab") as stream:
        stream.write(encoded(transcript) + b"\n")
    stats = ingest_once()
    assert (stats["ingested"], stats["duplicate"]) == (0, 1)
    assert (root / "agent0.db").read_bytes() == before
    rebuilt = local.parent / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["differs"] == [0] and not result["conflicts"]
    with closing(sqlite3.connect(rebuilt / "agent0.db")) as db:
        assert db.execute("SELECT turn_origin FROM records").fetchone() == ("human",)


@pytest.mark.parametrize("reverse", [True, False])
def test_enrichment_uses_original_match_and_merged_evidence(locations, reverse):
    root, local = locations
    path = inbox_file(root)
    hook = {**record(), "meta_json": {"version": 1, "agent": {
        "name": "claude-code", "turn_origin": "human", "agent_type": "main", "permission_mode": "plan"}}}
    transcript = {**record(SECOND), "actor": "unknown", "created_at": "2026-01-01T00:00:08.000Z",
                  "meta_json": {"version": 1, "via": "transcript", "agent": {"model": "fake"}}}
    first, second = (transcript, hook) if reverse else (hook, transcript)
    closer = {**first, "id": EVENT_ID, "created_at": second["created_at"]}
    path.write_bytes(b"".join(encoded(item) + b"\n" for item in (first, second, closer)))
    assert ingest_once()["ingested"] == 2
    rebuilt = local.parent / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 0
    for folder in (root, rebuilt):
        with closing(sqlite3.connect(folder / "agent0.db")) as db:
            assert db.execute("SELECT actor,turn_origin,agent_type,permission_mode,model FROM records WHERE id=?",
                              (first["id"],)).fetchone() == ("user", "human", "main", "plan", "fake")


def test_rescan_recognizes_original_of_enriched_row(locations):
    root, local = locations
    path = inbox_file(root)
    original = dict(record(), actor="unknown")
    transcript = dict(record(SECOND), actor="orchestrator", meta_json={
        "version": 1, "via": "transcript", "agent": {"turn_origin": "peer", "model": "fake"},
    })
    path.write_bytes(encoded(original) + b"\n" + encoded(transcript) + b"\n")
    assert ingest_once()["duplicate"] == 1
    (local / "ingest-state.json").unlink()
    conflict = dict(original, meta_json={"version": 1, "project": "unrelated"})
    with path.open("ab") as stream:
        stream.write(encoded(conflict) + b"\n")

    stats = ingest_once()

    assert (stats["ingested"], stats["duplicate"], stats["quarantined"]) == (0, 2, 1)
    entry, = (local / "quarantine").glob("*.json")
    assert json.loads(entry.read_text(encoding="utf-8"))["line"] == 3
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        assert db.execute("SELECT actor, turn_origin, model FROM records").fetchall() == [("orchestrator", "peer", "fake")]


@pytest.mark.parametrize("extra_event", [None, "duplicate", "conflict"])
def test_rescan_preserves_enrichment_target_when_closer_capture_exists(locations, monkeypatch, capsys, extra_event):
    root, local = locations
    original = dict(record(), actor="unknown")
    transcript = dict(record(SECOND), actor="orchestrator", created_at="2026-01-01T00:00:08.000Z",
                      meta_json={"version": 1, "via": "transcript", "agent": {"turn_origin": "peer"}})
    closer = dict(original, id=EVENT_ID, created_at=transcript["created_at"])
    inbox_file(root).write_bytes(b"".join(encoded(item) + b"\n" for item in (original, transcript, closer)))
    assert ingest_once()["ingested"] == 2

    def enrichments():
        return [event for path in (root / "inbox").glob("*/*.jsonl")
                for line in path.read_bytes().splitlines() if (event := json.loads(line)).get("event") == "enrich"]

    before = enrichments()
    match, = before
    assert (match["record_id"], match["target_id"]) == (SECOND, FIRST)
    if extra_event:
        extra = dict(match, id="019b76da-a800-7001-8000-000000000004",
                     target_id=EVENT_ID if extra_event == "conflict" else FIRST)
        path = inbox_file(root, f"{match['created_at'][:10]}.jsonl", owner=match["device_id"])
        with path.open("ab") as stream:
            stream.write(encoded(extra) + b"\n")
        before.append(extra)
    (local / "ingest-state.json").unlink()

    calls = []
    enrich = ingest._enrich

    def track_enrich(db, ident, capture, **kwargs):
        calls.append(ident)
        return enrich(db, ident, capture, **kwargs)

    monkeypatch.setattr(ingest, "_enrich", track_enrich)
    stats = ingest_once()

    assert (stats["ingested"], stats["quarantined"], stats["published"]) == (0, 0, 0)
    assert enrichments() == before
    assert not list((local / "quarantine").glob("*.json"))
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        assert db.execute("SELECT id, actor FROM records ORDER BY id").fetchall() == [
            (FIRST, "orchestrator"), (EVENT_ID, "unknown")]
    if extra_event == "conflict":
        assert stats["held"] == ingest_once()["held"] == 3 and not calls
    else:
        assert stats["held"] == 0 and stats["duplicate"] == 3 and calls == [FIRST]
        assert ingest_once()["read"] == 0
        calls.clear()
        assert main(["rebuild", "--out", str(local.parent / "rebuilt")]) == 0
        assert json.loads(capsys.readouterr().out)["conflicts"] == [] and calls == [FIRST]


def event_line(root, record_id):
    events = [
        item for path in (root / "inbox").glob("*/*.jsonl")
        for raw in path.read_bytes().splitlines()
        if raw.startswith(b"{")
        for item in [json.loads(raw)]
        if item.get("event") == "ingest" and item["record_id"] == record_id
    ]
    assert len(events) == 1
    return events[0]


def test_cli_ingests_ids_and_inbox_conflict_copy(locations, capsys):
    root, local = locations
    row = encoded(record()) + b"\n"
    inbox_file(root).write_bytes(row + row)
    inbox_file(root, "2026-01-01 (conflict copy).jsonl").write_bytes(encoded(record(SECOND)) + b"\n")
    assert main(["ingest", "--once"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "read": 3, "ingested": 2, "duplicate": 1, "skipped": 0, "held": 0, "quarantined": 0, "published": 1,
    }
    snapshot = root / "agent0.db"
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        assert db.execute("SELECT id, device_id FROM records ORDER BY id").fetchall() == [
            (FIRST, "receiver"), (SECOND, "receiver"),
        ]
    assert event_line(root, FIRST)["content_sha256"] == content_hash(record()["content"])
    for pattern in ("*-journal", "*-wal", "*-shm"):
        assert not list(root.rglob(pattern))
    assert (local / "agent0.db").is_file()
    assert ingest_once()["published"] == 0
    assert ingest_once()["read"] == 0


def test_cli_waits_for_writer_and_reads_inbox_after_release(locations, monkeypatch, capsys):
    root, local = locations
    waiting = Event()
    sleep = time.sleep

    def retry(delay):
        waiting.set()
        sleep(delay)

    monkeypatch.setattr(lock.time, "sleep", retry)
    with ThreadPoolExecutor(max_workers=1) as worker:
        with lock.local_lock(local / "writer.lock"):
            result = worker.submit(main, ["ingest", "--once"])
            assert waiting.wait(timeout=5)
            inbox_file(root).write_bytes(encoded(record()) + b"\n")
        assert result.result(timeout=30) == 0
    assert json.loads(capsys.readouterr().out)["ingested"] == 1
    assert event_line(root, FIRST)["source_device_id"] == "receiver"


def test_ingest_flattens_metadata_and_replays_duplicates(locations):
    root, _ = locations
    item = dict(record(), meta_json={
        "version": 1, "project": "demo", "via": "transcript", "cwd": "/tmp/demo",
        "agent": {"name": "codex", "prompt_id": "prompt-1", "permission_mode": "default",
                  "model": "fake-model", "turn_id": "turn-1", "target": "reviewer", "mode": "review"},
        "redacted": {"token": 2, "api_key": 1}, "tags": ["one,two", 'say "hi"'],
        "intent": "검토",
    })
    raw = encoded(item) + b"\n"
    path = inbox_file(root)
    path.write_bytes(raw)
    assert ingest_once()["ingested"] == 1
    uri = (root / "agent0.db").as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        assert db.execute(
            "SELECT project, via, cwd, agent, prompt_id, permission_mode, model, turn_id, target, mode, "
            "redacted, tags, intent FROM records"
        ).fetchone() == (
            "demo", "transcript", "/tmp/demo", "codex", "prompt-1", "default", "fake-model",
            "turn-1", "reviewer", "review", "api_key:1,token:2", '"one,two","say ""hi"""', "검토",
        )
        assert not {"meta_json", "version"} & {row[1] for row in db.execute("PRAGMA table_info(records)")}
    changed = {**item, "meta_json": {**item["meta_json"], "intent": "다른 검토"}}
    with path.open("ab") as stream:
        stream.write(raw + encoded(changed) + b"\n")
    result = ingest_once()
    assert (result["ingested"], result["duplicate"], result["quarantined"]) == (0, 1, 1)


@pytest.mark.parametrize("meta", [{"extra": "unknown"}, {"agent": {"name": "codex", "extra": "unknown"}}])
def test_ingest_quarantines_unmapped_metadata(locations, meta):
    root, local = locations
    item = dict(record(), meta_json={"version": 1, **meta})
    path = inbox_file(root)
    raw = encoded(item) + b"\n" + encoded(record(SECOND)) + b"\n"
    path.write_bytes(raw)
    result = ingest_once()
    assert (result["ingested"], result["quarantined"]) == (1, 1)
    assert path.read_bytes() == raw
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        assert db.execute("SELECT id FROM records").fetchall() == [(SECOND,)]
    [quarantined] = (local / "quarantine").glob("*.json")
    assert json.loads(quarantined.read_text(encoding="utf-8"))["line"] == 1


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="requires process timezone control")
def test_prompts_snapshot_exposes_local_work_date_project_and_raw_content(locations, monkeypatch):
    root, local = locations
    raw = "  /Users/example/my-project\n작업 원문  "
    before = dict(record(content=raw), created_at="2026-01-01T14:59:59.999Z",
                  meta_json={"version": 1, "project": "my-project"})
    after = dict(record(SECOND, "자정 직후"), created_at="2026-01-01T15:00:00.000Z")
    inbox_file(root).write_bytes(encoded(after) + b"\n" + encoded(before) + b"\n")
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", "KST-9")
            time.tzset()
            assert ingest_once()["ingested"] == 2
            init = next(
                event for path in (root / "inbox").glob("*/*.jsonl")
                for event in map(json.loads, path.read_bytes().splitlines())
                if event.get("event") == "init"
            )
            with store.open_work_db(0, root=root, local=local / "replay", init=init) as replay:
                assert store.apply(replay, event_line(root, FIRST), before)
                assert replay.execute("SELECT work_date, project, content FROM prompts").fetchone() == (
                    "2026-01-01", "my-project", raw
                )
    finally:
        time.tzset()

    snapshot_uri = (root / "agent0.db").as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(snapshot_uri, uri=True)) as db:
        cursor = db.execute("SELECT * FROM prompts")
        assert [column[0] for column in cursor.description] == ["session_id", "work_date", "project", "content"]
        assert cursor.fetchall() == [
            ("test", "2026-01-01", "my-project", raw),
            ("test", "2026-01-02", None, "자정 직후"),
        ]
        assert db.execute("SELECT work_date, project FROM records WHERE id = ?", (FIRST,)).fetchone() == (
            "2026-01-01", "my-project"
        )
        assert [row[2] for row in db.execute("PRAGMA index_info(records_project)")] == ["project", "created_at"]


def test_incomplete_tail_is_retried_and_bad_line_quarantined(locations):
    root, local = locations
    path = inbox_file(root)
    path.write_bytes(b"broken JSON\n" + encoded(record()) + b"\n" + encoded(record(SECOND)))
    stats = ingest_once()
    assert (stats["ingested"], stats["held"], stats["quarantined"]) == (1, 1, 1)
    with path.open("ab") as handle:
        handle.write(b"\n")
    assert ingest_once()["ingested"] == 1
    fingerprint = json.loads((local / "ingest-state.json").read_text(encoding="utf-8"))["files"]["inbox/receiver/2026-01-01.jsonl"]
    assert fingerprint["processed_lines"] == 3
    assert fingerprint["content_hash"] == content_hash(path.read_text(encoding="utf-8"))
    quarantine, = (local / "quarantine").glob("*.json")
    assert json.loads(quarantine.read_text(encoding="utf-8")) == {
        "path": "inbox/receiver/2026-01-01.jsonl", "line": 1, "sha256": content_hash("broken JSON")
    }


def test_pending_event_waits_for_matching_source_and_content(locations):
    root, _ = locations
    assert ingest_once()["published"] == 1
    event = {"version": 1, "event": "ingest", "id": EVENT_ID, "device_id": "other-writer",
             "db_n": 0, "epoch": 0, "created_at": "2026-01-01T01:00:00.000Z", "record_id": FIRST,
             "source_device_id": "receiver", "content_sha256": content_hash(record()["content"]),
             "token_count": 7}
    inbox_file(root, owner="other-writer").write_bytes(encoded(event) + b"\n")
    inbox_file(root, owner="collision").write_bytes(encoded(record(content="다른 내용")) + b"\n")
    assert ingest_once()["ingested"] == 0
    inbox_file(root).write_bytes(encoded(record()) + b"\n")
    assert ingest_once()["ingested"] == 1
    assert event_line(root, FIRST) == event


def test_retries_existing_event_after_failure_before_commit(locations, monkeypatch):
    from mneme import store

    root, _ = locations
    inbox_file(root).write_bytes(encoded(record()) + b"\n")

    def fail(*args, **kwargs):
        raise OSError("simulated write failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "apply", fail)
        with pytest.raises(OSError, match="simulated"):
            ingest_once()
    event = event_line(root, FIRST)
    assert not (root / "agent0.db").exists()
    assert ingest_once()["ingested"] == 1
    assert event_line(root, FIRST) == event


def test_republishes_committed_changes_after_publish_failure(locations, monkeypatch):
    from mneme import store

    root, _ = locations
    ingest_once()
    inbox_file(root).write_bytes(encoded(record()) + b"\n")

    def fail(*args, **kwargs):
        raise OSError("simulated publish failure")

    with monkeypatch.context() as patch:
        patch.setattr(store, "publish", fail)
        with pytest.raises(OSError, match="simulated"):
            ingest_once()
    assert ingest_once()["published"] == 1
    with closing(sqlite3.connect((root / "agent0.db").as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        assert db.execute("SELECT count(*) FROM records").fetchone() == (1,)


def test_replaced_inbox_prefix_is_rescanned(locations):
    root, _ = locations
    path = inbox_file(root)
    path.write_bytes(encoded(record()) + b"\n")
    ingest_once()
    path.write_bytes(encoded(record(SECOND)) + b"\n")
    stats = ingest_once()
    assert stats["ingested"] == 1
    assert event_line(root, SECOND)["source_device_id"] == "receiver"


def test_future_version_holds_only_its_line(locations):
    root, local = locations
    path = inbox_file(root)
    path.write_bytes(encoded(dict(record(), version=2)) + b"\n" + encoded(record(SECOND)) + b"\n")
    stats = ingest_once()
    assert (stats["held"], stats["ingested"], stats["quarantined"]) == (1, 1, 0)
    state = json.loads((local / "ingest-state.json").read_text(encoding="utf-8"))
    assert state["files"]["inbox/receiver/2026-01-01.jsonl"]["processed_lines"] == 0


def test_writer_quarantines_own_partial_tail_before_appending(locations):
    root, local = locations
    ingest_once()
    writer_file, = (root / "inbox").glob("*/*.jsonl")
    with writer_file.open("ab") as file:
        file.write(encoded(record(SECOND)))
    inbox_file(root).write_bytes(encoded(record()) + b"\n")
    assert ingest_once()["ingested"] == 1
    assert writer_file.read_bytes().endswith(b"\n")
    assert ingest_once()["ingested"] == 0
    entry, = (local / "quarantine").glob("*.json")
    assert json.loads(entry.read_text(encoding="utf-8"))["sha256"] == content_hash(encoded(record(SECOND)).decode())


def test_conflicting_content_for_applied_id_is_quarantined_and_checkpointed(locations):
    root, local = locations
    path = inbox_file(root)
    path.write_bytes(encoded(record()) + b"\n")
    ingest_once()
    conflict = encoded(record(content="다른 내용"))
    with path.open("ab") as file:
        file.write(conflict + b"\n" + encoded(record(SECOND)) + b"\n")
    stats = ingest_once()
    assert (stats["held"], stats["quarantined"], stats["ingested"]) == (0, 1, 1)
    state = json.loads((local / "ingest-state.json").read_text(encoding="utf-8"))
    assert state["files"][path.relative_to(root).as_posix()]["processed_lines"] == 3
    entry, = (local / "quarantine").glob("*.json")
    assert json.loads(entry.read_text(encoding="utf-8")) == {
        "path": path.relative_to(root).as_posix(), "line": 2,
        "sha256": content_hash(conflict.decode()), "reason": "id_conflict",
    }
    with closing(sqlite3.connect((root / "agent0.db").as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        assert db.execute("SELECT content FROM records WHERE id=?", (FIRST,)).fetchone() == (record()["content"],)


def test_shorter_inbox_file_rescans_from_first_line(locations):
    root, local = locations
    path = inbox_file(root)
    path.write_bytes((encoded(record()) + b"\n") * 2)
    ingest_once()
    path.write_bytes(encoded(record(SECOND)) + b"\n")
    stats = ingest_once()
    assert (stats["ingested"], stats["duplicate"]) == (1, 0)
    state = json.loads((local / "ingest-state.json").read_text(encoding="utf-8"))
    assert state["files"][path.relative_to(root).as_posix()]["processed_lines"] == 1


def test_inbox_folder_with_conflicted_device_id_is_reported(locations):
    root, _ = locations
    for name in ("2026-01-01.jsonl", "2026-01-02.jsonl"):
        inbox_file(root, name, owner="receiver 2").write_bytes(encoded(record()) + b"\n")
    with pytest.warns(UserWarning, match="invalid device ID") as messages:
        stats = ingest_once()
    assert len(messages) == 1
    assert (stats["held"], stats["ingested"]) == (1, 0)


def test_heartbeat_renews_while_scanning_inbox_files(locations, monkeypatch):
    from mneme import ingest, lock

    root, _ = locations
    for day in range(1, 5):
        inbox_file(root, f"2026-01-0{day}.jsonl").write_bytes(encoded(record()) + b"\n")

    now = 1000.0
    heartbeats = []
    decode = ingest._decode
    write_json = lock.write_json

    def slow_decode(line):
        nonlocal now
        now += 21
        decode(line)

    def track_writes(path, value):
        if path.name == "agent0.db.lock":
            heartbeats.append(value["heartbeat"])
        write_json(path, value)

    monkeypatch.setattr(lock.time, "time", lambda: now)
    monkeypatch.setattr(ingest, "_decode", slow_decode)
    monkeypatch.setattr(lock, "write_json", track_writes)
    assert ingest_once()["ingested"] == 1
    assert heartbeats == [1021.0, 1042.0, 1063.0, 1084.0]


def test_heartbeat_renews_while_scanning_output_batches(locations, monkeypatch):
    for index in range(4):
        outputs.save({f"{index:064x}": ["cc:test", None, "tmp", f"file-{index}", "claude-code",
                                         "2026-01-01T00:00:00.000Z", False]})
    now = 1000.0
    validate = outputs._valid

    def slow_validate(ident, row):
        nonlocal now
        now += 21
        return validate(ident, row)

    monkeypatch.setattr(lock.time, "time", lambda: now)
    monkeypatch.setattr(outputs, "_valid", slow_validate)
    assert ingest_once()["published"] == 1
    assert now == 1084.0


def test_new_conflicting_id_keeps_first_record_in_file_order(locations):
    root, local = locations
    later = inbox_file(root, "2026-01-02.jsonl")
    earlier = inbox_file(root, "2026-01-01.jsonl")
    conflict = encoded(record(content="다른 내용"))
    later.write_bytes(conflict + b"\n" + encoded(record(SECOND)) + b"\n")
    earlier.write_bytes(encoded(record()) + b"\n")

    stats = ingest_once()

    assert (stats["ingested"], stats["quarantined"], stats["held"]) == (2, 1, 0)
    assert event_line(root, FIRST)["content_sha256"] == content_hash(record()["content"])
    relative = later.relative_to(root).as_posix()
    entry, = (local / "quarantine").glob("*.json")
    assert json.loads(entry.read_text(encoding="utf-8")) == {
        "path": relative, "line": 1, "sha256": content_hash(conflict.decode()), "reason": "id_conflict",
    }
    state = json.loads((local / "ingest-state.json").read_text(encoding="utf-8"))
    assert state["files"][relative]["processed_lines"] == 2


def test_conflicting_applied_event_id_is_quarantined(locations):
    root, local = locations
    inbox_file(root).write_bytes(encoded(record()) + b"\n")
    ingest_once()
    original = event_line(root, FIRST)
    writer_file, = (root / "inbox" / original["device_id"]).glob("*.jsonl")
    conflict = encoded(dict(original, token_count=original["token_count"] + 1))
    with writer_file.open("ab") as file:
        file.write(conflict + b"\n" + encoded(record(SECOND)) + b"\n")

    stats = ingest_once()

    assert (stats["ingested"], stats["quarantined"], stats["held"]) == (1, 1, 0)
    relative = writer_file.relative_to(root).as_posix()
    entry, = (local / "quarantine").glob("*.json")
    assert json.loads(entry.read_text(encoding="utf-8")) == {
        "path": relative, "line": 3, "sha256": content_hash(conflict.decode()), "reason": "id_conflict",
    }
    state = json.loads((local / "ingest-state.json").read_text(encoding="utf-8"))
    assert state["files"][relative]["processed_lines"] == 4
    with closing(sqlite3.connect((root / "agent0.db").as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        saved, = db.execute("SELECT event_json FROM applied_events WHERE id=?", (original["id"],)).fetchone()
    assert json.loads(saved) == original
