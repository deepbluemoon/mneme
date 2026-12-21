import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mneme import loader, query, store
from mneme.cli import main
from mneme.query import QueryError, get_records, search, timeline


AT = "2026-01-01T00:00:01.000Z"
SESSION = {"session_id": "fixture"}


def _id(index):
    return f"019b76da-a800-7001-8000-{index:012x}"


def _ref(number, index):
    return {"db_n": number, "id": _id(index)}


@pytest.fixture
def storage(tmp_path, monkeypatch):
    root = tmp_path / "sync"
    root.mkdir()
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(tmp_path / "local"))
    return root


def _publish(root, number, *rows):
    path = root / f"agent{number}.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(store.SCHEMA.read_text(encoding="utf-8"))
        db.execute("INSERT INTO db_meta (db_n, created_at, epoch, max_compact, max_size_bytes) "
                   "VALUES (?, ?, 0, 2, 50000000)", (number, AT))
        for index, changes in rows:
            row = dict(id=_id(index), kind="record", created_at=AT, ingested_at=AT, source="cli",
                       actor="user", session_id="fixture", work_date="2025-12-31", device_id="test",
                       epoch=0, content="fixture record", token_count=654, agent="codex", via="mcp",
                       project="demo")
            if changes.get("kind") == "summary":
                row.update(source=None, actor=None, compact_no=1)
            row.update(changes)
            db.execute(f"INSERT INTO records ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                       tuple(row.values()))
    return path


def _hash(path):
    return hashlib.sha256(path.read_bytes()).digest()


def _error(code, run, **args):
    with pytest.raises(QueryError, match=f"^{code}$") as caught:
        run(**args)
    assert caught.value.retryable == (code == "snapshot_unavailable")


def test_published_only_and_previous_summary_scope(storage):
    old = _publish(storage, 0, (1, {}), (2, {"kind": "summary"}))
    active = _publish(storage, 1, (3, {"kind": "summary"}),
                      (4, {"compacted": 1, "summary_id": _id(3)}))
    (storage / "agent99 (conflicted copy).db").write_bytes(b"copy")
    inbox = storage / "inbox"
    inbox.mkdir()
    (inbox / "pending.jsonl").write_text("pending test entry", encoding="utf-8")
    hashes = [_hash(path) for path in (old, active)]

    listing = timeline(**SESSION)
    assert listing["db_n"] == 1 and listing["warnings"] == ["unexpected_snapshot_file"]
    assert [item["id"] for item in listing["items"]] == [_id(3), _id(4)]
    assert all("content" not in item for item in listing["items"])
    assert get_records([_ref(1, 4)])["items"][0]["content"] == "fixture record"
    assert [item["id"] for item in timeline(scope="previous_summary", **SESSION)["items"]] == [_id(2)]
    assert [item["id"] for item in search("fixture")["items"]] == [_id(4), _id(3)]
    assert [item["id"] for item in search("fixture", scope="previous_summary")["items"]] == [_id(2)]
    index = next(reversed(query._indexes.values()))
    if index is not None:
        assert index.execute("SELECT id FROM prompts").fetchall() == [(_id(2),)]
        assert index.execute("PRAGMA database_list").fetchone()[2] == ""
    assert get_records([_ref(0, 2)], scope="previous_summary")["items"][0]["actor"] is None
    for refs, scope in (([_ref(0, 2)], "active"), ([_ref(0, 2), _ref(0, 1)], "previous_summary"),
                        ([_ref(1, 4)], "previous_summary")):
        _error("record_unavailable", get_records, ids=refs, scope=scope)
        _error("record_unavailable", timeline, anchor=refs[-1], scope=scope)
    assert [_hash(path) for path in (old, active)] == hashes
    assert not any(path.name.endswith(("-journal", "-wal", "-shm")) for path in storage.parent.rglob("*"))


def test_stale_cache_is_root_and_number_scoped(storage, monkeypatch):
    (storage / "agent9 (conflicted copy).db").touch()
    assert timeline(**SESSION) == dict(db_n=None, snapshot_at=None, stale=False,
                                      warnings=["unexpected_snapshot_file"], items=[], truncated=False)
    old = _publish(storage, 0, (1, {}), (2, {"kind": "summary"}))
    active = _publish(storage, 1, (3, {}))
    fresh = timeline(**SESSION)
    prior = timeline(scope="previous_summary", **SESSION)
    active.write_bytes(b"incomplete")
    old.write_bytes(b"broken")
    for scope, original in (("active", fresh), ("previous_summary", prior)):
        stale = timeline(scope=scope, **SESSION)
        assert stale["stale"] and stale["warnings"]
        assert stale["items"] == original["items"] and stale["snapshot_at"] == original["snapshot_at"]

    # A valid SQLite file with the wrong internal number also fails, even with older caches.
    (storage / "agent2.db").write_bytes(next((storage.parent / "local").rglob("agent1.db")).read_bytes())
    _error("snapshot_unavailable", timeline, **SESSION)
    other = storage.parent / "other-sync"
    other.mkdir()
    monkeypatch.setenv("MNEME_HOME", str(other))
    (other / "agent1.db").write_bytes(b"incomplete")
    _error("snapshot_unavailable", timeline, **SESSION)


def test_republish_preserves_open_generation_and_refreshes_same_mtime(storage):
    path = _publish(storage, 0, (1, {}))
    assert [item["id"] for item in search("fixture")["items"]] == [_id(1)]
    original_index = next(reversed(query._indexes.values()))
    assert search("record")["items"][0]["id"] == _id(1)
    assert next(reversed(query._indexes.values())) is original_index
    root, cache = loader.context_paths()
    db, timestamp, _ = loader.open_snapshot(root, cache, 0)
    with closing(db):
        staging = storage.parent / "staging"
        staging.mkdir()
        new = _publish(staging, 0, (2, {}))
        original, replacement = path.stat(), new.stat()
        assert original.st_size == replacement.st_size
        os.utime(new, ns=(replacement.st_atime_ns, original.st_mtime_ns))
        new.replace(path)
        fresh = timeline(**SESSION)
        assert fresh["snapshot_at"] == timestamp and not fresh["stale"]
        assert [item["id"] for item in fresh["items"]] == [_id(2)]
        assert db.execute("SELECT id FROM records").fetchone()[0] == _id(1)
        assert [item["id"] for item in search("fixture")["items"]] == [_id(2)]
        if original_index is not None:
            with pytest.raises(sqlite3.ProgrammingError):
                original_index.execute("SELECT 1")


def test_locked_cache_uses_and_removes_temporary_snapshot(storage, monkeypatch):
    _publish(storage, 0, (1, {}))
    root, cache = loader.context_paths()
    with closing(loader.open_snapshot(root, cache, 0)[0]) as db:
        assert db.execute("SELECT id FROM records").fetchone()[0] == _id(1)
    (root / "agent0.db").unlink()
    _publish(storage, 0, (2, {}))
    replace = Path.replace
    temporary = []

    def blocked_replace(path, target):
        if target == cache / "agent0.db":
            temporary.append(path.parent)
            raise PermissionError("cache is held open")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", blocked_replace)

    assert [item["id"] for item in timeline(**SESSION)["items"]] == [_id(2)]
    assert len(temporary) == 1 and not temporary[0].exists()


@pytest.mark.parametrize("stub", [".agent2.db.icloud", "agent2.db.icloud"])
def test_query_rejects_higher_cloud_stub_even_with_cache(storage, stub):
    (storage / stub).touch()
    _error("snapshot_unavailable", timeline, **SESSION)
    (storage / stub).unlink()
    _publish(storage, 0, (1, {"kind": "summary"}))
    _publish(storage, 1, (2, {}))
    (storage / ".agent0.db.icloud").touch()
    assert timeline(**SESSION)["db_n"] == 1
    assert search("fixture")["db_n"] == 1
    assert timeline(scope="previous_summary", **SESSION)["db_n"] == 0
    (storage / stub).touch()
    _error("snapshot_unavailable", timeline, **SESSION)
    _error("snapshot_unavailable", search, query="fixture")
    _error("snapshot_unavailable", get_records, ids=[_ref(0, 1)], scope="previous_summary")


@pytest.mark.parametrize("scope", ["active", "previous_summary"])
def test_query_rechecks_active_number_after_open(storage, monkeypatch, scope):
    _publish(storage, 0, (1, {"kind": "summary"}))
    _publish(storage, 1, (2, {}))
    open_snapshot = loader.open_snapshot

    def roll_over(*args, **kwargs):
        snapshot = open_snapshot(*args, **kwargs)
        _publish(storage, 2, (3, {}))
        return snapshot

    monkeypatch.setattr(loader, "open_snapshot", roll_over)
    _error("snapshot_unavailable", timeline, scope=scope, **SESSION)


def test_query_reports_legacy_schema_even_with_cache(storage, capsys):
    path = _publish(storage, 0, (1, {}))
    assert timeline(**SESSION)["items"]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("ALTER TABLE records ADD COLUMN meta_json TEXT")
    assert main(["timeline", "--session-id", "fixture"]) == 1
    result = capsys.readouterr()
    assert not result.out
    assert json.loads(result.err) == {"error": {"code": "legacy_schema", "retryable": False}}


def test_filters_use_stored_values_and_recheck_references(storage):
    project = "' OR 1=1 --"
    _publish(storage, 0, (1, {"project": project, "actor": "orchestrator"}),
             (2, {"project": project, "actor": "user"}),
             (3, {"project": project, "actor": "orchestrator", "via": None}),
             (4, {"project": project, "actor": "orchestrator", "created_at": "2026-01-01T00:00:02.000Z"}))
    filters = dict(SESSION, agent="codex", project=project, actor="orchestrator", via="mcp",
                   work_date="2025-12-31", **{"from": AT, "to": "2026-01-01T00:00:02.000Z"})
    assert [item["id"] for item in timeline(**filters)["items"]] == [_id(1)]
    assert [item["id"] for item in search("fixture", **filters)["items"]] == [_id(1)]
    assert get_records([_ref(0, 1)], **filters)["items"][0]["project"] == project
    _error("record_unavailable", get_records, ids=[_ref(0, 1), _ref(0, 2)], **filters)
    _error("record_unavailable", timeline, anchor=_ref(0, 3), **filters)


def test_timeline_order_limit_and_budget(storage):
    _publish(storage, 0, *((n, {}) for n in range(1, 7)))
    recent = timeline(limit=2, **SESSION)
    assert [item["id"] for item in recent["items"]] == [_id(5), _id(6)] and recent["truncated"]
    anchor = _ref(0, 3)
    lone = timeline(anchor=anchor, before=0, after=0)
    two = timeline(anchor=anchor, before=1, after=0)
    budget = loader._tokens(json.dumps(two, ensure_ascii=False, separators=(",", ":")))
    limited = timeline(anchor=anchor, before=2, after=2, budget_tokens=budget)
    assert limited == two and [item["id"] for item in limited["items"]] == [_id(2), _id(3)]
    assert [item["id"] for item in lone["items"]] == [_id(3)]
    _error("output_budget_exceeded", timeline, anchor=anchor, budget_tokens=1)


def test_get_order_redaction_clipping_and_budget(storage):
    secret = "password=fixture-secret"
    _publish(storage, 0, (1, {"content": "한😀" * 2100 + secret, "project": secret}),
             (2, {"content": secret}))
    assert [item["id"] for item in get_records([_ref(0, 2), _ref(0, 1)], budget_tokens=8000)["items"]] == [_id(2), _id(1)]
    clipped = get_records([_ref(0, 1)], budget_tokens=8000)
    item = clipped["items"][0]
    assert clipped["truncated"] and item["truncated"] and len(item["content"]) == 4096
    assert item["token_count"] == 654 and "fixture-secret" not in item["project"]
    assert "fixture-secret" not in get_records([_ref(0, 2)])["items"][0]["content"]
    small = get_records([_ref(0, 1), _ref(0, 2)], budget_tokens=200)
    assert small["truncated"] and small["items"][0]["truncated"] and small["items"][0]["content"]
    assert loader._tokens(json.dumps(small, ensure_ascii=False, separators=(",", ":"))) <= 200
    _error("output_budget_exceeded", get_records, ids=[_ref(0, 1)], budget_tokens=1)


@pytest.mark.parametrize("args", [
    {}, dict(SESSION, limit=True), dict(SESSION, limit=32), dict(SESSION, before=0),
    dict(SESSION, budget_tokens=4001), dict(SESSION, scope="other"), dict(SESSION, actor=[]),
    dict(SESSION, via="other"), dict(SESSION, work_date="2025-02-29"),
    dict(SESSION, to=AT, **{"from": AT}), dict(SESSION, to="2026-01-01T00:00:01Z"),
    {"anchor": _ref(0, 1), "limit": 1}, {"anchor": {"db_n": True, "id": _id(1)}},
    dict(SESSION, path="/tmp/test"),
])
def test_timeline_rejects_invalid_inputs(args):
    _error("invalid_field", timeline, **args)


@pytest.mark.parametrize("ids", [[], {}, [_ref(0, 1)] * 2, [_ref(0, n) for n in range(11)],
                                 [{"db_n": 0, "id": "invalid"}]])
def test_get_rejects_invalid_references(ids):
    _error("invalid_field", get_records, ids=ids)


def test_query_cli(storage, capsys):
    _publish(storage, 0, (1, {}))
    assert main(["timeline", "--session-id", "fixture"]) == 0
    ref = json.dumps(_ref(0, 1))
    listing = json.loads(capsys.readouterr().out)
    assert listing["items"][0]["id"] == _id(1)
    assert main(["timeline", "--anchor", ref, "--before", "0", "--after", "0"]) == 0
    assert json.loads(capsys.readouterr().out) == listing
    assert main(["get", ref]) == 0
    assert json.loads(capsys.readouterr().out)["items"][0]["content"] == "fixture record"
    assert main(["get", _id(1)]) == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "invalid_field" and """mneme get '{"db_n":0,"id":"<id>"}'""" in error["hint"]
    assert main(["search", "fixture", "--limit", "1", "--session-id", "fixture"]) == 0
    assert json.loads(capsys.readouterr().out) == listing
    assert main(["timeline", "--anchor", "invalid private input"]) == 2
    result = capsys.readouterr()
    assert not result.out
    assert json.loads(result.err) == {"error": {"code": "invalid_field", "retryable": False}}


def test_search_literals_and_missing_trigram(storage, monkeypatch):
    literal = '한글 "OR" NOT NEAR(foo*)'
    _publish(storage, 0, (1, {"content": literal}), (2, {"content": literal.lower()}),
             (3, {"content": "한글 OR NEAR foo"}), (4, {"content": "prefix\x00suffix"}),
             (5, {"content": "password=fixture-secret"}))
    cases = {"한글": [3, 2, 1], literal: [1], ' "OR" ': [1], "OR": [3, 1],
             "NOT NEAR": [1], "fix\x00suf": [4], "suffix": [4], "fixture-secret": []}
    indexed = {term: search(term) for term in cases}
    for term, ids in cases.items():
        assert [item["id"] for item in indexed[term]["items"]] == [_id(n) for n in ids]

    query.close_search_index()
    connect = sqlite3.connect

    class MissingTrigram(sqlite3.Connection):
        def execute(self, sql, *args):
            return super().execute(sql.replace("tokenize='trigram'", "tokenize='fixture_missing'"), *args)

    def without_trigram(path, **kwargs):
        if path == ":memory:":
            kwargs["factory"] = MissingTrigram
        return connect(path, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", without_trigram)
    assert {term: search(term) for term in cases} == indexed
    assert list(query._indexes.values()) == [None]


def test_search_reuses_both_scopes_and_closes_indexes(storage, monkeypatch):
    _publish(storage, 0, (1, {"kind": "summary"}))
    _publish(storage, 1, (2, {}))
    query.close_search_index()
    built = []
    build = query._build_index

    def track(db, archived):
        index = build(db, archived)
        built.append(index)
        return index

    monkeypatch.setattr(query, "_build_index", track)
    for _ in range(3):
        assert search("fixture")["items"][0]["id"] == _id(2)
        assert search("fixture", scope="previous_summary")["items"][0]["id"] == _id(1)
    assert len(built) == 2
    query.close_search_index()
    assert not query._indexes
    for index in built:
        if index is not None:
            with pytest.raises(sqlite3.ProgrammingError):
                index.execute("SELECT 1")


@pytest.mark.parametrize(("lang", "missing", "dash"), [
    ("en", "A search query is required", "Use mneme search -- <query>"),
    ("ko", "검색어가 필요합니다", "검색어가 '-'로 시작하면 mneme search -- <query>"),
])
def test_search_cli_guides_dash_prefixed_query(storage, capsys, monkeypatch, lang, missing, dash):
    monkeypatch.setenv("MNEME_LANG", lang)
    _publish(storage, 0, (1, {"content": "Example: -foo"}))
    assert main(["search"]) == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "invalid_field" and missing in error["hint"]
    assert main(["search", "-foo"]) == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "invalid_field" and dash in error["hint"]
    assert main(["search", "--", "-foo"]) == 0
    assert json.loads(capsys.readouterr().out)["items"][0]["id"] == _id(1)


def test_search_order_limit_and_budget(storage):
    _publish(storage, 0, *((n, {}) for n in range(1, 32)))
    recent = search("fixture")
    assert [item["id"] for item in recent["items"]] == [_id(n) for n in range(31, 21, -1)]
    assert recent["truncated"]
    maximum = search("fixture", limit=30, budget_tokens=4000)
    assert len(maximum["items"]) == 30 and maximum["truncated"]
    one = search("fixture", limit=1)
    budget = loader._tokens(json.dumps(one, ensure_ascii=False, separators=(",", ":")))
    assert search("fixture", budget_tokens=budget) == one
    _error("output_budget_exceeded", search, query="fixture", budget_tokens=1)


@pytest.mark.parametrize("args", [
    {}, {"query": 1}, {"query": " \t"}, {"query": "가" * 257}, {"query": "\ud800"},
    {"query": "fixture", "limit": 31}, {"query": "fixture", "budget_tokens": 4001},
    {"query": "fixture", "path": "/tmp/test"},
])
def test_search_rejects_invalid_inputs(args):
    _error("invalid_field", search, **args)
