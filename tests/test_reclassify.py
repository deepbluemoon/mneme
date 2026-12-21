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
    return root, local


def add(text, actor="unknown", turn=None, *, session=None, at=None):
    meta = {"version": 1, "via": "transcript", "agent": {"turn_id": turn}} if turn else None
    record = make_envelope(text, actor=actor, session=session or uuid7(), meta=meta)
    if at:
        record["created_at"] = f"2026-01-01T{at}.000Z"
    assert inbox.append(record) == "accepted"
    return record["id"]


def test_copies(trees, capsys, tmp_path):
    root, local = trees
    original = add("fake original for the reclassification test", "user")
    external = add("fake  original for the reclassification test", turn="external-import-turn-7", at="02:00:00")
    text = "fake task for another session"
    sender = add(text, "orchestrator", at="01:00:00")
    marked = add(f"[mneme:orchestrator {sender}] fake task")
    copy = add(text, at="01:10:00")
    user = add(text, "user")
    unique = add("fake unique prompt from an external import", turn="external-import-turn-3")
    assert ingest.ingest_once()["ingested"] == 7
    snapshot = root / "agent0.db"
    before = snapshot.read_bytes()
    for flags in ([], ["--dry-run"], ["--apply"]):
        assert main(["reclassify", *flags]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["reasons"] == {
            reason: {"count": 1, "examples": [ident]} for reason, ident in
            zip(store.EXCLUSION_REASONS, [external, marked, copy])
        } | {"user_forget": {"count": 0, "examples": []}}
        if report["dry_run"]:
            assert snapshot.read_bytes() == before
            assert not ops._inbox_lines(root, contains=b'"reclassify"')
    assert main(["reclassify", "--apply"]) == 0
    assert not any(group["count"] for group in json.loads(capsys.readouterr().out)["reasons"].values())
    assert len(ops._inbox_lines(root, contains=b'"reclassify"')) == 3
    assert not ingest.ingest_once()["held"]
    rebuilt = tmp_path / "rebuilt"
    result = ops.rebuild(rebuilt, False)
    assert not result["conflicts"] and not result["differs"]
    for folder in (root, local, rebuilt):
        with closing(sqlite3.connect(folder / "agent0.db")) as db:
            assert db.execute("SELECT count(*) FROM records").fetchone() == (7,)
            _, rows, _ = compact._plan(db, compact.Config.from_env(), folder, local, 0, auto=False, force=True)
            assert {r["id"] for r in rows} == {original, sender, user, unique}
        cache = tmp_path / "cache"
        core = loader.load_context(folder, cache, None, loader.Budget("cloud", "json", 16000, None))
        assert {r["id"] for r in core["records"]} == {original, user, unique}
        assert {r["id"] for r in query.search("fake", paths=(folder, cache))["items"]} == {
            original, sender, user, unique}


@pytest.mark.parametrize("failure", ["apply_correction", "publish"])
def test_recover_append(trees, monkeypatch, failure):
    root, local = trees
    sender = add("original", "orchestrator")
    add(f"[mneme:orchestrator {sender}]\nfake")
    ingest.ingest_once()
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise OSError("interrupted")
        patch.setattr(store, failure, fail)
        assert main(["reclassify", "--apply"]) == 1
    assert main(["reclassify", "--apply"]) == 0
    assert len(ops._inbox_lines(root, contains=b'"reclassify"')) == 1
    assert not query.search("fake", paths=(root, local))["items"]


def test_archived_copy_matches_later_original(trees, monkeypatch, tmp_path):
    root, local = trees
    monkeypatch.setattr(ingest.rollover, "due", lambda db, path: "size" if path.name == "agent0.db" else None)
    text = "fake copy from another archive generation"
    add(text, turn="external-import-turn-1", at="02:00:00")
    assert ingest.ingest_once()["rollover"] == 1
    original = add(text, at="01:00:00")
    ingest.ingest_once()
    assert main(["reclassify", "--apply"]) == 0
    core = loader.load_context(root, tmp_path / "cache", None, loader.Budget("cloud", "json", 16000, None))
    assert [r["id"] for r in core["records"] if r["content"] == text] == [original]
    assert not ops.rebuild(None, False)["differs"]


def test_unconfirmed_copies_stay_visible(trees, capsys):
    root, _ = trees
    session = uuid7()
    text = "fake task for another session"
    add("short", "orchestrator", at="01:00:00")
    add("short", at="01:00:01")
    add(text, "orchestrator", session=session, at="01:00:00")
    add(text, at="00:59:59")
    add(text, at="01:10:01")
    add(text, session=session, at="01:00:01")
    add(f"[mneme:orchestrator {uuid7()}] fake task")
    received = add("fake forwarded instruction", at="01:00:00")
    add("fake forwarded instruction", at="01:00:02")
    ingest.ingest_once()
    with closing(sqlite3.connect(root / "agent0.db")) as db, db:
        db.execute("UPDATE records SET actor='orchestrator', dispatched_by=? WHERE id=?", (session, received))
    assert main(["reclassify", "--dry-run"]) == 0
    assert not any(group["count"] for group in json.loads(capsys.readouterr().out)["reasons"].values())


def test_undo_and_replay(trees, tmp_path, monkeypatch, capsys):
    root, local = trees
    text = "fake task for another session"
    sender = add(text, "orchestrator", at="01:00:00")
    copy = add(text, turn="external-import-turn-1", at="01:00:01")
    marked = add(f"[mneme:orchestrator {sender}] fake task")
    ingest.ingest_once()
    assert main(["reclassify", "--apply"]) == 0
    assert main(["reclassify", "--undo", copy, marked]) == 0
    capsys.readouterr()
    assert main(["reclassify", "--dry-run"]) == 0
    assert not any(group["count"] for group in json.loads(capsys.readouterr().out)["reasons"].values())
    assert main(["reclassify", "--apply"]) == 0
    events = [line.value for line in ops._inbox_lines(root, contains=b'"reclassify"')]
    assert [(e["action"], e["reason"]) for e in events if e["target_id"] == copy] == [
        ("exclude", "external_import"), ("include", "external_import")]
    assert len(events) == 4
    # Device file order need not match correction order.
    lines = ops._inbox_lines(root)
    monkeypatch.setattr(ops, "_inbox_lines", lambda root, *, check: reversed(lines))
    rebuilt = tmp_path / "rebuilt"
    result = ops.rebuild(rebuilt, False)
    assert not result["conflicts"] and not result["differs"]
    for folder in (root, local, rebuilt):
        cache = tmp_path / "cache"
        core = loader.load_context(folder, cache, None, loader.Budget("cloud", "json", 16000, None))
        assert {r["id"] for r in core["records"]} == {copy, marked}
        assert {r["id"] for r in query.search("fake", paths=(folder, cache))["items"]} == {
            sender, copy, marked}


def test_skip_legacy_archive(trees, monkeypatch, capsys):
    root, _ = trees
    monkeypatch.setattr(ingest.rollover, "due", lambda db, path: "size" if path.name == "agent0.db" else None)
    archived = add("fake archived record")
    assert ingest.ingest_once()["rollover"] == 1
    original = add("fake original")
    copy = add("fake original", turn="external-import-turn-1")
    ingest.ingest_once()
    with closing(sqlite3.connect(root / "agent0.db")) as db, db:
        db.execute("DROP TABLE dispatches")
    assert main(["reclassify", "--dry-run"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["skipped"] == ["agent0.db"]
    assert report["reasons"]["external_import"]["examples"] == [copy]

    assert main(["reclassify", "--apply"]) == 0
    capsys.readouterr()
    missing = uuid7()
    assert main(["reclassify", "--undo", missing, archived, original, copy]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["reasons"]["external_import"]["examples"] == [copy]
    unhandled = ", ".join(sorted([missing, archived, original]))
    assert output.err == f"mneme reclassify: could not undo {unhandled}\n"


@pytest.mark.parametrize("legacy", [False, True])
def test_reclassify_marks_compacted_copy_and_undo(trees, monkeypatch, capsys, legacy):
    text = "fake shared content for reclassification " * 8
    add(text, "user")
    copy = add(text, turn="external-import-turn-1")
    assert ingest.ingest_once()["ingested"] == 2
    monkeypatch.setattr(compact, "_call", lambda config, prompt: '{"summary":"fake","work_style":""}')
    assert main(["compact", "--force"]) == 0
    with monkeypatch.context() as patch:
        if legacy:
            append = ingest._append_event

            def old_append(root, local, event, check):
                event.pop("resummarize")
                append(root, local, event, check)

            patch.setattr(ingest, "_append_event", old_append)
        assert main(["reclassify", "--apply"]) == 0
    capsys.readouterr()
    assert main(["compact", "--resummarize"]) == 0
    assert json.loads(capsys.readouterr().out)["targets"] == 1
    if legacy:
        assert main(["compact", "--auto"]) == 0
        assert "skipped" in json.loads(capsys.readouterr().out)
    assert main(["compact", "--resummarize", "--apply"]) == 0
    assert main(["reclassify", "--undo", copy]) == 0
    capsys.readouterr()
    assert main(["compact", "--resummarize"]) == 0
    assert json.loads(capsys.readouterr().out)["targets"] == 2
    assert not ops.rebuild(None, False)["differs"]
