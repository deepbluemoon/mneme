import json
import zipfile

import pytest

from mneme import exports
from mneme.ingest import ingest_once

FAKE_KEY = "sk-ant-api03-" + "A" * 30


@pytest.fixture
def storage(tmp_path, monkeypatch):
    root, local = tmp_path / "sync", tmp_path / "local"
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    return root, local


def _zip(path, conversations, *, name="conversations.json", extra=()):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, conversations if isinstance(conversations, str) else json.dumps(conversations))
        for member, data in extra:
            archive.writestr(member, data)
    return path


def _node(ident, parent, role, text, *, ctype="text", t=1767225600.0, **meta):
    message = None if role is None else {
        "id": ident, "author": {"role": role}, "create_time": t,
        "content": {"content_type": ctype, "parts": [text]}, "metadata": meta,
    }
    return ident, {"id": ident, "message": message, "parent": parent, "children": []}


def _chatgpt():
    u = "019b76da-a800-7001-8000-0000000000{:02x}".format
    nodes = dict([
        _node("root", None, None, ""),
        _node(u(1), "root", "system", "시스템 지시"),
        _node(u(2), u(1), "user", "맞춤 지침", ctype="user_editable_context"),
        _node(u(3), u(2), "user", "첫 질문 " + FAKE_KEY),
        _node(u(4), u(3), "assistant", "답"),
        _node(u(5), u(4), "user", "버린 갈래 질문"),       # 편집 전 갈래
        _node(u(6), u(4), "user", "고친 갈래 질문", t=1767225700.0),
        _node(u(7), u(6), "assistant", "답2"),
        _node(u(8), u(7), "user", "숨김", is_visually_hidden_from_conversation=True),
    ])
    return [{"id": "conv-1", "conversation_id": "conv-1", "create_time": 1767225600.0,
             "title": "Synthetic ChatGPT conversation title",
             "mapping": nodes, "current_node": u(8)}]


def _claude_ai():
    return [{
        "uuid": "019b76da-a800-7001-8000-0000000000aa", "name": "가짜", "created_at": "2026-01-01T00:00:00Z",
        "chat_messages": [
            {"uuid": "019b76da-a800-7001-8000-0000000000b1", "sender": "human", "text": "결론부터 알려 줘",
             "created_at": "2026-01-01T00:00:01.000000Z", "content": []},
            {"uuid": "019b76da-a800-7001-8000-0000000000b2", "sender": "assistant", "text": "네",
             "created_at": "2026-01-01T00:00:02Z"},
            {"uuid": "019b76da-a800-7001-8000-0000000000b3", "sender": "human", "text": "",
             "content": [{"type": "text", "text": "내용 블록 질문"}, {"type": "tool_use", "input": {}}],
             "created_at": "2026-01-01T00:00:03Z"},
        ],
    }]


def _inbox(root):
    return [json.loads(line) for path in (root / "inbox").glob("*/*.jsonl")
            for line in path.read_text(encoding="utf-8").splitlines() if '"event"' not in line]


def test_chatgpt_user_prompts_on_current_branch_only(tmp_path):
    prompts = list(exports.iter_prompts(_zip(tmp_path / "c.zip", _chatgpt()), "chatgpt"))
    assert [p[3] for p in prompts] == ["첫 질문 " + FAKE_KEY, "고친 갈래 질문"]
    assert {p[1] for p in prompts} == {"chatgpt:conv-1"}
    assert prompts[1][0] == "2026-01-01T00:01:40.000Z"


def test_claude_ai_human_messages_only(tmp_path):
    prompts = list(exports.iter_prompts(_zip(tmp_path / "a.zip", _claude_ai()), "claude-ai"))
    assert [p[3] for p in prompts] == ["결론부터 알려 줘", "내용 블록 질문"]
    assert prompts[0][1] == "claude-ai:019b76da-a800-7001-8000-0000000000aa"
    assert prompts[0][2] == "019b76da-a800-7001-8000-0000000000b1"


def test_import_records_redacts_and_reimport_keeps_ids(storage, tmp_path):
    root, _ = storage
    path = _zip(tmp_path / "c.zip", _chatgpt())
    assert exports.import_export(path, "chatgpt", dry_run=True)["accepted"] == 0
    assert not (root / "inbox").exists()
    first = exports.import_export(path, "chatgpt")
    assert first == {"conversations": 1, "prompts": 2, "accepted": 2, "duplicate": 0, "skipped": 0, "errors": 0}
    records = _inbox(root)
    assert FAKE_KEY not in json.dumps(records) and records[0]["meta_json"]["redacted"] == {"api_key": 1}
    assert {r["source"] for r in records} == {"web"} and {r["actor"] for r in records} == {"user"}
    assert records[0]["meta_json"]["via"] == "export"
    assert records[0]["meta_json"]["agent"] == {"name": "chatgpt"}
    assert all("project" not in row["meta_json"] for row in records)
    again = exports.import_export(path, "chatgpt")
    assert (again["accepted"], again["duplicate"]) == (0, 2)
    assert len(_inbox(root)) == 2
    stats = ingest_once()
    assert stats["ingested"] == 2 and stats["quarantined"] == 0


def test_broken_conversation_counts_error_and_continues(storage, tmp_path):
    data = _claude_ai() + [{"uuid": 3}, "nonsense"]
    stats = exports.import_export(_zip(tmp_path / "a.zip", data), "claude-ai")
    assert stats["accepted"] == 2 and stats["errors"] == 2 and stats["conversations"] == 3
    assert exports.import_export(_zip(tmp_path / "b.zip", "{not json"), "claude-ai")["errors"] == 1


@pytest.mark.parametrize("parent", ["missing", "leaf", 3])
def test_broken_chatgpt_branch_does_not_import_partial_prompts(storage, tmp_path, parent):
    broken = {"id": "broken", "current_node": "leaf",
              "mapping": dict([_node("leaf", parent, "user", "partial")])}
    path = _zip(tmp_path / "c.zip", [broken] + _chatgpt())
    stats = exports.import_export(path, "chatgpt")
    assert (stats["conversations"], stats["errors"], stats["accepted"]) == (2, 1, 2)
    assert {row["session_id"] for row in _inbox(storage[0])} == {"chatgpt:conv-1"}


@pytest.mark.parametrize("node", [None, "missing"])
def test_missing_chatgpt_current_node_reports_import_error(storage, tmp_path, capsys, node):
    from mneme.importer import import_main
    data = _chatgpt()
    data[0]["current_node"] = node
    path = _zip(tmp_path / "c.zip", data)
    assert import_main(["chatgpt", str(path), "--dry-run"]) == 1
    assert json.loads(capsys.readouterr().out)["errors"] == 1


@pytest.mark.parametrize("member", ["../evil.txt", "/etc/evil", "a/../../evil", "C:/evil"])
def test_zip_slip_archive_is_refused(storage, tmp_path, member):
    root, _ = storage
    path = _zip(tmp_path / "s.zip", _claude_ai(), extra=[(member, "x")])
    with pytest.raises(exports.UnsafeArchive):
        list(exports.iter_prompts(path, "claude-ai"))
    assert exports.import_export(path, "claude-ai")["errors"] == 1
    assert not (root / "inbox").exists() and not (tmp_path / "evil.txt").exists()


def test_oversized_archive_is_refused(storage, tmp_path, monkeypatch):
    root, _ = storage
    monkeypatch.setenv("MNEME_EXPORT_MAX_BYTES", "1000")
    path = _zip(tmp_path / "big.zip", _claude_ai() * 20)
    with pytest.raises(exports.UnsafeArchive):
        list(exports.iter_prompts(path, "claude-ai"))
    assert exports.import_export(path, "claude-ai")["errors"] == 1
    assert not (root / "inbox").exists()


def test_cli_routes_export_channels(storage, tmp_path, capsys):
    from mneme.importer import import_main
    path = _zip(tmp_path / "c.zip", _chatgpt())
    assert import_main(["chatgpt", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["accepted"] == 2
    for argv in (["claude-ai"], ["chatgpt", str(path), "--since", "2026-01-01"], ["codex", str(path)]):
        with pytest.raises(SystemExit):
            import_main(argv)
