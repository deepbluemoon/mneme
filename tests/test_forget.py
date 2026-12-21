import json
import sqlite3
from contextlib import closing

import pytest

from mneme import compact, inbox, ingest, loader, ops, query, store
from mneme.cli import main
from mneme.envelope import make_envelope, uuid7


@pytest.fixture
def trees(tmp_path, monkeypatch):
    root, local = tmp_path / "home", tmp_path / "local"
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.setenv("MNEME_LANG", "en")
    return root, local


def add(content, project="alpha", *, turn=None):
    meta = {"version": 1, "project": project, "via": "transcript"}
    if turn:
        meta["agent"] = {"turn_id": turn}
    envelope = make_envelope(content, actor="user", session=uuid7(), meta=meta)
    assert inbox.append(envelope) == "accepted"
    return envelope


def test_forget_ids_and_undo(trees, capsys):
    root, local = trees
    record = add("fake original to hide with an explicit id")
    other = add("fake original to keep visible in Core")
    assert ingest.ingest_once()["ingested"] == 2
    ref = {"db_n": 0, "id": record["id"]}
    paths = (root, local / "cache")

    def core_ids():
        core = loader.load_context(*paths, None, loader.Budget("cloud", "json", 6000, None))
        return {row["id"] for row in core["records"]}

    assert core_ids() == {record["id"], other["id"]}
    assert query.search("explicit id", paths=paths)["items"]
    assert main(["forget", record["id"], record["id"]]) == 0
    assert json.loads(capsys.readouterr().out)["hidden"] == [record["id"]]
    assert core_ids() == {other["id"]}
    assert not query.search("explicit id", paths=paths)["items"]
    assert not query.timeline(session_id=record["session_id"], paths=paths)["items"]
    with pytest.raises(query.QueryError, match="record_unavailable"):
        query.get_records([ref], paths=paths)
    with closing(sqlite3.connect(root / "agent0.db")) as db:
        assert db.execute("SELECT content FROM records WHERE id=?", (record["id"],)).fetchone() == (record["content"],)
        _, planned, _ = compact._plan(db, compact.Config.from_env(), root, local, 0, auto=False, force=True)
        assert [row["id"] for row in planned] == [other["id"]]

    assert main(["reclassify", "--undo", record["id"]]) == 0
    assert core_ids() == {record["id"], other["id"]}
    assert query.get_records([ref], paths=paths)["items"][0]["content"] == record["content"]
    assert main(["forget", record["id"]]) == 0
    assert main(["forget", "--undo", record["id"]]) == 0
    assert query.search("explicit id", paths=paths)["items"]
    assert not ops.rebuild(None, False)["differs"]


def test_forget_localizes_argument_and_undo_errors(trees, capsys, monkeypatch):
    monkeypatch.delenv("MNEME_LANG")
    _, local = trees
    local.mkdir()
    (local / "setup.json").write_text('{"lang":"ko","skip":[]}', encoding="utf-8")
    assert main(["forget"]) == 2
    assert "기록 ID, --search QUERY, --undo ID 중 하나를 지정하세요." in capsys.readouterr().err
    assert main(["forget", "--undo"]) == 2
    assert "잘못된 인자입니다." in capsys.readouterr().err
    ident = uuid7()
    assert main(["forget", "--undo", ident]) == 1
    assert f"숨기기를 되돌릴 수 없는 ID는 {ident}입니다." in capsys.readouterr().err


@pytest.mark.parametrize("has_snapshot", [False, True])
def test_forget_reports_pending_without_ingesting(trees, capsys, has_snapshot, monkeypatch):
    monkeypatch.setenv("MNEME_LANG", "ko")
    root, _ = trees
    snapshot = root / "agent0.db"
    hidden = []
    if has_snapshot:
        hidden.append(add("fake record already in the snapshot")["id"])
        assert ingest.ingest_once()["ingested"] == 1
    pending = add("fake record still in the inbox")["id"]
    missing = [uuid7()] if has_snapshot else []
    assert main(["forget", *hidden, pending, *missing]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == {"hidden": hidden, "pending": [pending], "missing": missing, "skipped": []}
    assert "아직 적재 전입니다. 다음 적재 뒤 다시 실행하세요" in output.err
    if has_snapshot:
        with closing(sqlite3.connect(snapshot)) as db:
            assert db.execute("SELECT id FROM records").fetchall() == [(hidden[0],)]
            assert db.execute("SELECT target_id FROM exclusions").fetchall() == [(hidden[0],)]
    else:
        assert not snapshot.exists()
    assert ingest.ingest_once()["ingested"] == 1
    assert main(["forget", pending]) == 0
    assert json.loads(capsys.readouterr().out)["hidden"] == [pending]


def test_search_preview_project_apply_and_rebuild(trees, capsys, tmp_path, monkeypatch):
    root, local = trees
    content = "가짜 검색 후보입니다. " * 10
    record = add(content)
    other = add(content + "다른 프로젝트", "beta")
    assert ingest.ingest_once()["ingested"] == 2
    snapshot = root / "agent0.db"
    before = snapshot.read_bytes()
    command = ["forget", "--search", "검색 후보", "--project", "alpha"]
    assert main(command) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["items"] == [{
        "id": record["id"], "db_n": 0, "created_at": record["created_at"], "content": content[:80],
    }]
    assert "previous DB" in preview["hint"]
    monkeypatch.delenv("MNEME_LANG")
    (local / "setup.json").write_text('{"lang":"ko","skip":[]}', encoding="utf-8")
    assert main(command) == 0
    localized = json.loads(capsys.readouterr().out)
    assert localized.keys() == preview.keys()
    assert "직전 DB" in localized["hint"]
    assert snapshot.read_bytes() == before
    assert not ops._inbox_lines(root, contains=b'"reclassify"')

    assert main([*command, "--apply"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["hidden"] == [record["id"]]
    assert applied["items"] == preview["items"]
    assert applied["hint"] == localized["hint"]
    rebuilt = tmp_path / "rebuilt"
    result = ops.rebuild(rebuilt, False)
    assert not result["conflicts"] and not result["differs"]
    for folder in (root, rebuilt):
        hits = query.search("검색 후보", paths=(folder, local / "cache"))
        assert [row["id"] for row in hits["items"]] == [other["id"]]


def test_search_expect_blocks_new_matches(trees, capsys):
    root, _ = trees
    record = add("fake shared match for preview")
    assert ingest.ingest_once()["ingested"] == 1
    command = ["forget", "--search", "shared match"]
    assert main(command) == 0
    count = len(json.loads(capsys.readouterr().out)["items"])
    new = add("fake shared match added after preview")
    assert ingest.ingest_once()["ingested"] == 1

    assert main([*command, "--apply", "--expect", str(count)]) == 1
    output = capsys.readouterr()
    assert {item["id"] for item in json.loads(output.out)["items"]} == {record["id"], new["id"]}
    assert "Expected 1 search matches, found 2" in output.err
    assert not ops._inbox_lines(root, contains=b'"reclassify"')
    assert main([*command, "--apply", "--expect", "2"]) == 0
    assert set(json.loads(capsys.readouterr().out)["hidden"]) == {record["id"], new["id"]}


def test_forget_id_across_rollover(trees, monkeypatch, capsys):
    root, _ = trees
    monkeypatch.setattr(ingest.rollover, "due", lambda db, path: "size" if path.name == "agent0.db" else None)
    archived = add("fake shared match before rollover")
    assert ingest.ingest_once()["rollover"] == 1
    active = add("fake shared match after rollover")
    assert ingest.ingest_once()["ingested"] == 1
    assert main(["forget", "--search", "shared match"]) == 0
    assert [item["id"] for item in json.loads(capsys.readouterr().out)["items"]] == [active["id"]]

    assert main(["forget", archived["id"], active["id"]]) == 0
    assert set(json.loads(capsys.readouterr().out)["hidden"]) == {archived["id"], active["id"]}
    for number, record in enumerate((archived, active)):
        with closing(sqlite3.connect(root / f"agent{number}.db")) as db:
            assert db.execute("SELECT target_id, reason FROM exclusions").fetchall() == [(record["id"], "user_forget")]


def test_auto_reclassify_preserves_explicit_forget(trees, monkeypatch):
    root, _ = trees
    content = "fake deliberate copy for correction"
    original = add(content + " from external source")
    copy = add(content + " from external source", turn="external-import-turn-1")
    assert ingest.ingest_once()["ingested"] == 2
    # A retry must reuse the appended correction, even before the snapshot shows the exclusion.
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise OSError("interrupted")
        patch.setattr(store, "publish", fail)
        assert main(["forget", original["id"]]) == 1
    assert main(["reclassify", "--apply"]) == 0
    assert main(["forget", original["id"]]) == 0
    assert main(["reclassify", "--apply"]) == 0
    events = [line.value for line in ops._inbox_lines(root, contains=b'"reclassify"')]
    assert [(event["target_id"], event["reason"]) for event in events] == [(original["id"], "user_forget")]
    assert [item["id"] for item in query.search("from external source")["items"]] == [copy["id"]]


def test_forget_can_replace_an_automatic_exclusion(trees, capsys):
    root, _ = trees
    content = "fake copy with an existing classification"
    add(content)
    copy = add(content, turn="external-import-turn-1")
    assert ingest.ingest_once()["ingested"] == 2
    assert main(["reclassify", "--apply"]) == 0
    capsys.readouterr()
    assert main(["forget", "--undo", copy["id"]]) == 1
    assert capsys.readouterr().err == f"mneme forget: could not undo {copy['id']}\n"
    with closing(sqlite3.connect(root / "agent0.db")) as db:
        assert db.execute("SELECT target_id, reason FROM exclusions").fetchall() == [(copy["id"], "external_import")]
    assert main(["forget", copy["id"]]) == 0
    with closing(sqlite3.connect(root / "agent0.db")) as db:
        assert db.execute("SELECT reason FROM exclusions WHERE target_id=?", (copy["id"],)).fetchone() == ("user_forget",)
    assert main(["reclassify", "--apply"]) == 0
    assert main(["forget", "--undo", copy["id"]]) == 0
    assert copy["id"] in {item["id"] for item in query.search(content)["items"]}
    assert not ops.rebuild(None, False)["differs"]


def test_truncated_search_requires_a_narrower_selection(trees, capsys):
    root, _ = trees
    for index in range(31):
        add(f"fake shared search term {index}")
    assert ingest.ingest_once()["ingested"] == 31
    command = ["forget", "--search", "shared search"]
    assert main(command) == 0
    preview = json.loads(capsys.readouterr().out)
    assert len(preview["items"]) == 30 and preview["truncated"]
    assert main([*command, "--apply"]) == 1
    assert not ops._inbox_lines(root, contains=b'"reclassify"')
