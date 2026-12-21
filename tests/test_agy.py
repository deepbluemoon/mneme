import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mneme.cli import main
from mneme.ingest import ingest_once

MS = 1767323045123  # 2026-01-02T03:04:05.123Z
CID = "conv-1"


@pytest.fixture
def agy(tmp_path, monkeypatch):
    root, home, local = (tmp_path / name for name in ("gemini", "home", "local"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GEMINI_HOME", str(root))
    monkeypatch.setenv("MNEME_HOME", str(home))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    (root / "antigravity-cli").mkdir(parents=True)
    return root / "antigravity-cli", home


def _history(root, rows):
    (root / "history.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def _summaries(root, chunks):
    with closing(sqlite3.connect(root / "conversation_summaries.db")) as db:
        _fill(db, chunks)


def _fill(db, chunks):
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS conversations_fts USING fts5(conversation_id, chunk_index, "
               "user_step_byte_offsets, user_body)")
    for cid, index, steps in chunks:
        body, offsets = "", []
        for number, text in enumerate(steps):
            offsets.append([number * 7, len(body.encode())])
            body += text + "\n"
        db.execute("INSERT INTO conversations_fts VALUES (?, ?, ?, ?)", (cid, index, json.dumps(offsets), body))
    db.commit()


def _row(display, offset=0, **fields):
    return {"display": display, "timestamp": MS + offset, "workspace": "/Users/fake/project",
            "conversationId": CID, **fields}


def _run(capsys, *flags):
    assert main(["import", "agy", *flags]) == 0
    return json.loads(capsys.readouterr().out)


def _records(home):
    return [json.loads(line) for path in sorted((home / "inbox").glob("*/*.jsonl"))
            for line in path.read_text(encoding="utf-8").splitlines()]


def test_agy_import_restores_filters_and_is_idempotent(agy, capsys):
    root, home = agy
    _history(root, [
        _row("/model", type="slash_command"),
        _row("짧게 잘린 첫..."),
        _row("<system-reminder>notice", 1),
        _row("대조 실패하는 글", 2),
        _row("두 번째 단계…", 3),
        _row("대화 없는 입력", 4, conversationId=None),
        {k: v for k, v in _row("키 없는 입력", 5).items() if k != "conversationId"},
    ])
    _summaries(root, [(CID, 0, ["짧게 잘린 첫 프롬프트 전체"]), (CID, 1, ["다른 글", "두 번째 단계 전문"])])
    stats = _run(capsys)
    assert stats == {"files": 1, "prompts": 5, "accepted": 5, "duplicate": 0, "skipped": 2, "errors": 0}
    records = _records(home)
    assert [r["content"] for r in records] == [
        "짧게 잘린 첫 프롬프트 전체", "대조 실패하는 글", "두 번째 단계 전문", "대화 없는 입력", "키 없는 입력"]
    assert {r["actor"] for r in records} == {"unknown"}
    assert records[0]["session_id"] == f"agy:{CID}"
    assert records[0]["created_at"] == "2026-01-02T03:04:05.123Z"
    assert records[0]["meta_json"] == {"version": 1, "agent": {"name": "agy"}, "via": "transcript",
                                       "cwd": "/Users/fake/project", "project": "project"}
    # conversationId가 없는 줄은 로컬 날짜·작업 폴더로 묶인다.
    assert records[3]["session_id"] == records[4]["session_id"] != records[0]["session_id"]
    assert records[3]["session_id"].startswith("agy:2026-01-0")

    rerun = _run(capsys)
    assert (rerun["accepted"], rerun["duplicate"]) == (0, 5)
    assert _records(home) == records
    assert ingest_once()["ingested"] == 5
    with closing(sqlite3.connect(home / "agent0.db")) as db:
        assert db.execute("SELECT DISTINCT agent, via FROM records").fetchall() == [("agy", "transcript")]
    assert _run(capsys)["duplicate"] == 5


def test_agy_without_summaries_keeps_history_text(agy, capsys):
    root, home = agy
    _history(root, [_row("잘렸을지도 모르는 글")])
    assert _run(capsys, "--root", str(root))["accepted"] == 1
    assert [r["content"] for r in _records(home)] == ["잘렸을지도 모르는 글"]


def test_agy_restores_only_marked_truncation_and_keeps_whitespace(agy, capsys):
    root, home = agy
    _history(root, [_row("계속"), _row("  공백 보존  ", 1), _row("  앞 공백…", 2)])
    _summaries(root, [(CID, 0, ["계속 진행해", "계속", "  공백 보존  끝", "  앞 공백 그대로  "])])
    assert _run(capsys)["accepted"] == 3
    assert [r["content"] for r in _records(home)] == ["계속", "  공백 보존  ", "  앞 공백 그대로  "]


def test_agy_same_millisecond_in_two_conversations_keeps_both(agy, capsys):
    root, home = agy
    _history(root, [_row("같은 글"), _row("같은 글", conversationId="conv-2")])
    stats = _run(capsys)
    assert (stats["accepted"], stats["duplicate"]) == (2, 0)
    assert {r["session_id"] for r in _records(home)} == {f"agy:{CID}", "agy:conv-2"}


def test_agy_oversized_restore_falls_back_and_oversized_history_is_rejected(agy, capsys):
    root, home = agy
    _history(root, [_row("xxxxx…"), _row("가" * 21846, 1, conversationId="conv-2")])  # 65,538바이트
    _summaries(root, [(CID, 0, ["x" * 65537])])
    assert main(["import", "agy"]) == 1
    stats = json.loads(capsys.readouterr().out)
    assert (stats["accepted"], stats["errors"]) == (1, 1)
    assert [r["content"] for r in _records(home)] == ["xxxxx…"]


def test_agy_never_writes_to_source_folder(agy, capsys):
    root, home = agy
    _history(root, [_row("커밋된 글..."), _row("WAL 글...", 1, conversationId="conv-2")])
    path = root / "conversation_summaries.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        _fill(db, [(CID, 0, ["커밋된 글 전체"])])
    before = sorted(p.name for p in root.iterdir())
    assert before == ["conversation_summaries.db", "history.jsonl"]
    assert _run(capsys)["accepted"] == 2
    assert sorted(p.name for p in root.iterdir()) == before
    # 체크포인트 전 WAL에만 있는 내용도 사본으로 읽고, 열려 있는 -wal·-shm도 건드리지 않는다.
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        _fill(writer, [("conv-2", 0, ["WAL 글 전체"])])
        data = {p.name: p.read_bytes() for p in root.iterdir()}
        assert "conversation_summaries.db-wal" in data
        shutil.rmtree(home / "inbox")
        assert _run(capsys)["accepted"] == 2
        assert {p.name: p.read_bytes() for p in root.iterdir()} == data
    assert [r["content"] for r in _records(home)] == ["커밋된 글 전체", "WAL 글 전체"]


def test_agy_unreadable_summaries_fall_back_to_history(agy, capsys):
    root, home = agy
    _history(root, [_row("깨진 DB...")])
    (root / "conversation_summaries.db").write_bytes(b"not a database" * 100)
    with pytest.warns(UserWarning):
        assert _run(capsys)["accepted"] == 1
    assert [r["content"] for r in _records(home)] == ["깨진 DB..."]
    assert sorted(p.name for p in root.iterdir()) == ["conversation_summaries.db", "history.jsonl"]


@pytest.mark.parametrize("offsets", [
    [[0, "0"]], [[0, 0.0]], [[0, -1]], [[0, 0], [1, 999]], [[0, 4], [1, 0]], [[0, 0, 1]], [[True, 0]], [[0, 1]],
])
def test_agy_invalid_offsets_are_not_restore_candidates(agy, capsys, offsets):
    root, home = agy
    _history(root, [_row("가나...")])
    with closing(sqlite3.connect(root / "conversation_summaries.db")) as db:
        db.execute("CREATE VIRTUAL TABLE conversations_fts USING fts5(conversation_id, chunk_index, "
                   "user_step_byte_offsets, user_body)")
        db.execute("INSERT INTO conversations_fts VALUES (?, 0, ?, ?)", (CID, json.dumps(offsets), "가나다라\n"))
        db.commit()
    assert _run(capsys)["accepted"] == 1
    assert [r["content"] for r in _records(home)] == ["가나..."]


def test_agy_keeps_exact_step_and_ambiguous_prefix(agy, capsys):
    root, home = agy
    _history(root, [_row("보류..."), _row("검토…", 1), _row("하나만…", 2)])
    _summaries(root, [(CID, 0, ["보류... 다음에 할 일", "보류...", "검토 A", "검토 B", "하나만 맞는 글"])])
    assert _run(capsys)["accepted"] == 3
    assert [r["content"] for r in _records(home)] == ["보류...", "검토…", "하나만 맞는 글"]


def test_agy_one_bad_utf8_boundary_drops_whole_chunk(agy, capsys):
    root, home = agy
    _history(root, [_row("가나...")])
    with closing(sqlite3.connect(root / "conversation_summaries.db")) as db:
        _fill(db, [])
        db.execute("INSERT INTO conversations_fts VALUES (?, 0, ?, ?)",
                   (CID, json.dumps([[0, 0], [1, 13], [2, 17]]), "가나다라\n다음\n다른\n"))
        db.commit()
    assert _run(capsys)["accepted"] == 1
    assert [r["content"] for r in _records(home)] == ["가나..."]


@pytest.mark.parametrize("changes, restored", [(1, True), (99, False)])
def test_agy_restores_only_from_consistent_snapshot(agy, capsys, monkeypatch, changes, restored):
    from mneme import sqlite_snapshot as module
    root, home = agy
    _history(root, [_row("이전...")])
    path = root / "conversation_summaries.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        _fill(db, [(CID, 0, ["이전 글 전체"])])
    writer = sqlite3.connect(path)
    copy, calls = shutil.copyfile, []

    def racing_copy(src, dst):
        result = copy(src, dst)
        if Path(src) == path and len(calls) < changes:  # 본체 복사 직후 원본을 갱신·커밋한다
            calls.append(src)
            writer.execute("UPDATE conversations_fts SET user_body = ?", (f"이전 갱신 {len(calls)}\n",))
            writer.commit()
        return result

    monkeypatch.setattr(module.shutil, "copyfile", racing_copy)
    before = sorted(p.name for p in root.iterdir())
    if restored:
        assert _run(capsys)["accepted"] == 1
    else:
        with pytest.warns(UserWarning, match="kept changing"):
            assert _run(capsys)["accepted"] == 1
        assert len(calls) == module.SNAPSHOT_TRIES
    writer.close()
    assert sorted(p.name for p in root.iterdir()) == before
    # 다시 시도해 얻은 일관된 사본에서만 복원하고, 끝내 못 얻으면 history 글을 둔다.
    assert [r["content"] for r in _records(home)] == ["이전 갱신 1" if restored else "이전..."]


def _transcript(root, cid, rows):
    path = root / "brain" / cid / ".system_generated/logs/transcript_full.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _user(text, step=1, **fields):
    return {"type": "USER_INPUT", "step_index": step, "created_at": "2026-01-02T03:04:06.456Z",
            "content": text, **fields}


def test_agy_transcript_precedence_and_history_only_fallback(agy, capsys):
    root, home = agy
    _history(root, [
        {"conversationId": CID, "workspace": "/Users/fake/project", "display": "long input…"},
        _row("old history only", 1, conversationId="old-session"),
    ])
    path = _transcript(root, CID, [
        _user("long input in full"),
        _user("repeat", 3),
        _user("repeat", 5, created_at="2026-01-02T03:04:06.457Z"),
        _user("long input in full", 7),
        {"type": "CHECKPOINT", "content": "summary"},
        _user(" <local-command>injected", 8),
        None,
    ])
    with path.open("a", encoding="utf-8") as stream:
        stream.write('{"type":"USER_INPUT"')
    stats = _run(capsys)
    assert (stats["accepted"], stats["duplicate"], stats["skipped"], stats["errors"]) == (4, 1, 2, 0)
    records = _records(home)
    assert [row["content"] for row in records] == ["long input in full", "repeat", "repeat", "old history only"]
    assert len({row["id"] for row in records}) == 4
    first = records[0]
    assert first["created_at"] == "2026-01-02T03:04:06.456Z"
    assert first["meta_json"]["cwd"] == "/Users/fake/project"
    assert _run(capsys)["duplicate"] == 5

    path.unlink()
    _history(root, [_row("long input…"), _row("old history only", 1, conversationId="old-session")])
    assert _run(capsys)["accepted"] == 1
    assert [row["content"] for row in _records(home)][-1] == "long input…"


def test_agy_unknown_transcript_version_skips_session(agy, capsys):
    root, home = agy
    _history(root, [_row("first input")])
    _transcript(root, CID, [_user("first input"), _user("unsupported", 2, version=99)])
    with pytest.warns(UserWarning, match="agy: unsupported transcript version"):
        assert _run(capsys)["accepted"] == 0
    assert _records(home) == []


@pytest.mark.parametrize(("content", "expected"), [
    ("<USER_REQUEST>\nhello\n</USER_REQUEST>\n<ADDITIONAL_METADATA>fake</ADDITIONAL_METADATA>"
     "\n<USER_SETTINGS_CHANGE>fake</USER_SETTINGS_CHANGE>", "hello"),
    ("\nplain text \n", "\nplain text \n"),
    ("<USER_REQUEST>\nunfinished \n", "unfinished \n"),
    ("<USER_REQUEST>\n\n  indented\t \n\n</USER_REQUEST>", "\n  indented\t \n"),
])
def test_agy_transcript_unwraps_user_request(agy, capsys, content, expected):
    root, home = agy
    _transcript(root, CID, [_user(content), _user(expected, step=2)])
    stats = _run(capsys)
    assert (stats["accepted"], stats["duplicate"]) == (1, 1)
    assert [row["content"] for row in _records(home)] == [expected]


def test_agy_transcript_without_history_is_stable_when_history_arrives(agy, capsys):
    root, home = agy
    _transcript(root, CID, [_user("first input")])
    assert _run(capsys)["accepted"] == 1
    _history(root, [_row("first input")])
    assert _run(capsys)["duplicate"] == 1
    assert len(_records(home)) == 1


@pytest.mark.parametrize("reversed_log", [False, True])
def test_agy_keeps_both_inputs_when_truncated_prefix_repeats(agy, capsys, reversed_log):
    root, home = agy
    earlier, later = _row("fix the bug…", 777), _row("fix the bug…", 1777)
    foo = _user("fix the bug in foo", created_at="2026-01-02T03:04:05.000Z")
    bar = _user("fix the bug in bar", step=2, created_at="2026-01-02T03:04:06.000Z")
    _history(root, [earlier])
    path = _transcript(root, CID, [foo])
    assert _run(capsys)["accepted"] == 1
    assert ingest_once()["ingested"] == 1

    _history(root, [earlier, later])
    if reversed_log:
        path.write_text(json.dumps(bar) + "\n" + json.dumps(foo) + "\n", encoding="utf-8")
    else:
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(bar) + "\n")
    stats = _run(capsys)
    assert (stats["accepted"], stats["duplicate"]) == (1, 1)
    assert ingest_once()["ingested"] == 1
    with closing(sqlite3.connect(home / "agent0.db")) as db:
        assert db.execute("SELECT content FROM records ORDER BY created_at").fetchall() == [
            ("fix the bug in foo",), ("fix the bug in bar",),
        ]
    assert _run(capsys)["duplicate"] == 2
