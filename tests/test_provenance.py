import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from contextlib import closing

import pytest

from mneme import provenance, rollover
from mneme.envelope import encode, uuid7
from mneme.store import input_digest
from mneme.cli import main
from mneme.ingest import ingest_once

LEAD = "019b76da-a800-7001-8000-0000000000a1"
WORKER = "019b76da-a800-7001-8000-0000000000b2"
OTHER = "019b76da-a800-7001-8000-0000000000c3"
TEXT = "fake instruction: implement T999 and push branch codex/t999"


@pytest.fixture
def trees(tmp_path, monkeypatch):
    claude, codex, home, local = (tmp_path / name for name in ("claude", "codex", "home", "local"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(codex))
    monkeypatch.setenv("MNEME_HOME", str(home))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    return claude, codex, home, local


def _write(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")


def _at(minute, second=0):
    return f"2026-01-02T03:{minute:02d}:{second:02d}.000Z"


def _bash(session, command, minute):
    return {"type": "assistant", "timestamp": _at(minute), "sessionId": session, "cwd": "/Users/fake/p",
            "message": {"content": [{"type": "tool_use", "name": "Bash", "id": "t", "input": {"command": command}}]}}


def _prompt(session, text, minute, second=0):
    return {"type": "user", "timestamp": _at(minute, second), "sessionId": session, "cwd": "/Users/fake/p",
            "message": {"content": text}}


def _codex_input(text, minute):
    return {"type": "event_msg", "timestamp": _at(minute), "payload": {"type": "item_completed", "item": {
        "type": "UserMessage", "id": f"u{minute}", "content": [{"type": "input_text", "text": text}]}}}


def _codex(codex, session, events):
    _write(codex / "sessions/2026/01/02" / f"rollout-2026-01-02T03-00-00-{session}.jsonl", events)


def _import(channel, root, capsys):
    assert main(["import", channel, "--root", str(root)]) == 0
    capsys.readouterr()


def _rows(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT session_id, content, actor, dispatched_by, fanout FROM records "
                          "ORDER BY created_at, session_id").fetchall()


def test_herdr_argument_marks_other_session_input_orchestrator(trees, capsys):
    claude, codex, home, local = trees
    command = f"herdr pane run codex '{TEXT}'"
    _write(claude / "p" / f"{LEAD}.jsonl", [
        _bash(LEAD, command, 0),
        _prompt(LEAD, TEXT, 1),  # same session: excluded
        _bash(LEAD, f"herdr pane run other '{TEXT} late'", 0),
    ])
    _codex(codex, WORKER, [_codex_input(f"  {TEXT.replace(' ', chr(10), 2)}\n", 2)])
    _codex(codex, OTHER, [_codex_input(f"{TEXT} late", 11)])  # 11 minutes later: outside the window
    _import("claude-code", claude, capsys)
    _import("codex", codex / "sessions", capsys)
    ingest_once()
    assert _rows(home / "agent0.db") == [
        (f"cc:{LEAD}", TEXT, "unknown", None, 1),
        (f"codex:{WORKER}", f"  {TEXT.replace(' ', chr(10), 2)}\n", "orchestrator", f"cc:{LEAD}", 1),
        (f"codex:{OTHER}", f"{TEXT} late", "unknown", None, 0),
    ]
    with closing(sqlite3.connect(home / "agent0.db")) as db:
        assert db.execute("SELECT count(*), count(DISTINCT session_id) FROM dispatches").fetchone() == (2, 1)
        assert TEXT not in json.dumps(db.execute("SELECT * FROM dispatches").fetchall())


def test_codex_command_dispatch_and_load_order_and_rebuild(trees, capsys, tmp_path):
    claude, codex, home, local = trees
    call = {"type": "response_item", "timestamp": _at(0), "payload": {
        "type": "function_call", "name": "shell",
        "arguments": json.dumps({"command": ["bash", "-lc", f"herdr send claude \"{TEXT}\""]})}}
    _write(claude / "p" / f"{LEAD}.jsonl", [_prompt(LEAD, TEXT, 9, 59)])
    # Input first, dispatch later.
    _import("claude-code", claude, capsys)
    ingest_once()
    assert _rows(home / "agent0.db")[0][2:4] == ("unknown", None)
    _codex(codex, WORKER, [call])
    _import("codex", codex / "sessions", capsys)
    stats = ingest_once()
    assert stats["published"] == 1
    late = _rows(home / "agent0.db")
    assert late == [(f"cc:{LEAD}", TEXT, "orchestrator", f"codex:{WORKER}", 0)]
    # A rescan of the same inbox line must not see the provenance actor as an id conflict.
    (local / "ingest-state.json").unlink()
    assert ingest_once()["quarantined"] == 0
    rebuilt = tmp_path / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 0
    capsys.readouterr()
    assert _rows(rebuilt / "agent0.db") == late
    assert main(["verify"]) == 0


def test_fanout_scores_without_changing_actor(trees, capsys):
    claude, _, home, _ = trees
    _write(claude / "p" / "a.jsonl", [_prompt(LEAD, TEXT, 0), _prompt(WORKER, TEXT, 5), _prompt(OTHER, TEXT, 20)])
    _import("claude-code", claude, capsys)
    ingest_once()
    assert [(r[2], r[3], r[4]) for r in _rows(home / "agent0.db")] == [
        ("unknown", None, 1), ("unknown", None, 1), ("unknown", None, 0)]


def test_damaged_dispatch_batch_is_quarantined(trees, capsys):
    claude, _, home, local = trees
    _write(claude / "p" / f"{LEAD}.jsonl", [_bash(LEAD, f"herdr run '{TEXT}'", 0), _prompt(WORKER, TEXT, 1)])
    _import("claude-code", claude, capsys)
    batch, = home.glob("inbox/*/dispatches/*.json")
    batch.with_name(f"0-{LEAD.replace('a1', '01')}-{'0' * 64}.json").write_bytes(b"damaged")
    stats = ingest_once()
    assert stats["quarantined"] == 1
    assert _rows(home / "agent0.db")[0][2:4] == ("orchestrator", f"cc:{LEAD}")


def _batch(home, number, rows, device="fake-device"):
    data = encode({hashlib.sha256(encode(row)).hexdigest(): row for row in rows})
    path = home / "inbox" / device / "dispatches" / f"{number}-{uuid7()}-{hashlib.sha256(data).hexdigest()}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _rebuilt(tmp_path, capsys):
    out = tmp_path / "rebuilt"
    assert main(["rebuild", "--out", str(out)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["differs"] == []
    return out


def test_codex_exec_custom_tool_call_links(trees, capsys):
    claude, codex, home, _ = trees
    _codex(codex, WORKER, [{"type": "response_item", "timestamp": _at(0), "payload": {
        "type": "custom_tool_call", "name": "exec", "input": f"herdr pane run claude \"{TEXT}\""}}])
    _write(claude / "p" / f"{LEAD}.jsonl", [_prompt(LEAD, TEXT, 3)])
    _import("codex", codex / "sessions", capsys)
    _import("claude-code", claude, capsys)
    ingest_once()
    assert _rows(home / "agent0.db")[0][2:4] == ("orchestrator", f"codex:{WORKER}")


def test_codex_history_command_execution_links(trees, capsys):
    claude, codex, home, _ = trees
    (codex / "sessions").mkdir(parents=True)
    stamp = int(datetime(2026, 1, 2, 3, 0, tzinfo=UTC).timestamp() * 1000)
    item = {"type": "commandExecution", "command": f"/bin/zsh -lc \"herdr pane run claude '{TEXT}'\""}
    with closing(sqlite3.connect(codex / "thread_history_1.sqlite")) as db, db:
        db.execute("CREATE TABLE thread_items(thread_id, turn_id, item_id, created_at_ms, item_type, item_json)")
        db.execute("INSERT INTO thread_items VALUES (?, 't', 'c1', ?, 'commandExecution', ?)",
                   (WORKER, stamp, json.dumps(item)))
    _write(claude / "p" / f"{LEAD}.jsonl", [_prompt(LEAD, TEXT, 3)])
    _import("codex", codex / "sessions", capsys)
    _import("claude-code", claude, capsys)
    ingest_once()
    assert _rows(home / "agent0.db")[0][2:4] == ("orchestrator", f"codex:{WORKER}")


def test_local_output_commands_are_not_dispatches(trees, capsys):
    claude, _, home, _ = trees
    _write(claude / "p" / f"{LEAD}.jsonl", [
        _bash(LEAD, f"printf '%s\\n' '{TEXT}' > scratch.txt", 0),
        _bash(LEAD, f"echo \"{TEXT}\"", 0),
        _bash(LEAD, f"git status > '{TEXT}'", 0),
        _prompt(WORKER, TEXT, 1),
    ])
    _import("claude-code", claude, capsys)
    ingest_once()
    assert _rows(home / "agent0.db")[0][2:4] == ("unknown", None)
    assert not list(home.glob("inbox/*/dispatches/*.json"))


def test_redaction_keeps_command_context(trees, capsys):
    claude, _, home, _ = trees
    token = "Zx9Qw3Er7Ty1Ui5Op2AsDf"
    command = f"curl -H 'Authorization: Bearer {token}' https://example.invalid/fake-endpoint-path"
    item = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": command}}]}}
    candidates = list(provenance.sent("claude-code", item))
    assert candidates and not any(token in text for text in candidates)
    assert any("REDACTED" in text for text in candidates)
    _write(claude / "p" / f"{LEAD}.jsonl", [{**item, "timestamp": _at(0), "sessionId": LEAD}])
    _import("claude-code", claude, capsys)
    batch, = home.glob("inbox/*/dispatches/*.json")
    hashes = {row[3] for row in json.loads(batch.read_bytes()).values()}
    assert input_digest(token) not in hashes
    assert input_digest(f"Authorization: Bearer {token}") not in hashes


def test_shell_wrapper_is_parsed_once():
    assert list(provenance._shell(["bash", "-lc", f"herdr send x '{TEXT}' > out.log"])) == ["send", "x", TEXT]
    assert list(provenance._shell(f"FOO=1 herdr send x '{TEXT}'; echo '{TEXT} 2'")) == ["send", "x", TEXT]
    agent = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Agent", "input": {"prompt": TEXT}},
        {"type": "tool_use", "name": "Bash", "input": {"command": "herdr 'unbalanced"}},
    ]}}
    assert list(provenance.sent("claude-code", agent)) == [TEXT]


def test_non_utf8_dispatch_row_is_quarantined(trees):
    _, _, home, _ = trees
    good = [f"cc:{LEAD}", "claude-code", _at(0), input_digest(TEXT)]
    data = json.dumps({"a" * 64: ["cc:\ud800", "claude-code", _at(0), "b" * 64], "c" * 64: good}).encode()
    path = home / "inbox/fake-device/dispatches" / f"0-{uuid7()}-{hashlib.sha256(data).hexdigest()}.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    assert ingest_once()["quarantined"] == 1
    with closing(sqlite3.connect(home / "agent0.db")) as db:
        assert db.execute("SELECT session_id FROM dispatches").fetchall() == [(f"cc:{LEAD}",)]


def test_lost_evidence_restores_original_actor(trees, capsys, tmp_path):
    claude, _, home, _ = trees
    _write(claude / "p" / f"{LEAD}.jsonl", [_bash(LEAD, f"herdr run '{TEXT}'", 0), _prompt(WORKER, TEXT, 1)])
    _import("claude-code", claude, capsys)
    ingest_once()
    assert _rows(home / "agent0.db")[0][2:4] == ("orchestrator", f"cc:{LEAD}")
    batch, = home.glob("inbox/*/dispatches/*.json")
    batch.unlink()
    assert ingest_once()["published"] == 1
    assert _rows(home / "agent0.db")[0][2:4] == ("unknown", None)
    assert _rows(_rebuilt(tmp_path, capsys) / "agent0.db") == _rows(home / "agent0.db")


def test_batch_sealed_for_archived_db_after_rollover_is_ignored(trees, capsys, tmp_path, monkeypatch):
    claude, _, home, local = trees
    local.mkdir()
    monkeypatch.setenv("MNEME_MAX_SIZE_BYTES", str(rollover.empty_size(local) + 1))
    _write(claude / "p" / f"{LEAD}.jsonl", [_prompt(WORKER, TEXT, 1), _prompt(OTHER, "fake " * 5000, 2)])
    _import("claude-code", claude, capsys)
    assert ingest_once()["rollover"] == 1
    # A batch sealed for DB 0 shows up after the rollover (late sync): neither ingest nor rebuild applies it.
    _batch(home, 0, [[f"cc:{LEAD}", "claude-code", _at(0), input_digest(TEXT)]])
    ingest_once()
    out = _rebuilt(tmp_path, capsys)
    for folder in (home, out):
        assert _rows(folder / "agent0.db")[0][2:4] == ("unknown", None)


def test_enrichment_and_provenance_share_one_comparison(trees):
    _, _, home, local = trees
    content = f"{TEXT} enrichment"
    base = {"version": 1, "source": "cli", "session_id": f"cc:{WORKER}", "content": content}
    hook = {**base, "id": "019b76da-a800-7001-8000-000000000011", "created_at": _at(1), "actor": "user",
            "meta_json": {"version": 1, "agent": {"name": "claude-code", "turn_origin": "human"}}}
    transcript = {**base, "id": "019b76da-a800-7001-8000-000000000012", "created_at": _at(1, 5),
                  "actor": "unknown", "meta_json": {"version": 1, "via": "transcript", "agent": {"model": "fake"}}}
    inbox = home / "inbox/receiver/2026-01-02.jsonl"
    inbox.parent.mkdir(parents=True)
    inbox.write_bytes(b"".join(encode(item) + b"\n" for item in (hook, transcript)))
    _batch(home, 0, [[f"cc:{LEAD}", "claude-code", _at(0), input_digest(content)]])
    ingest_once()
    with closing(sqlite3.connect(home / "agent0.db")) as db:
        assert db.execute("SELECT actor, base_actor, model, dispatched_by FROM records WHERE id=?",
                          (hook["id"],)).fetchone() == ("orchestrator", "user", "fake", f"cc:{LEAD}")
    (local / "ingest-state.json").unlink()
    assert ingest_once()["quarantined"] == 0
    # A line whose original actor really differs is still a conflict.
    with inbox.open("ab") as stream:
        stream.write(encode({**hook, "actor": "unknown"}) + b"\n")
    assert ingest_once()["quarantined"] == 1



def test_heredoc_substitution_and_leading_redirect_keep_body():
    body = f"{TEXT}\nsecond line of the fake instruction"
    command = f"herdr pane run codex \"$(cat <<'EOF'\n{body}\nEOF\n)\""
    assert list(provenance._shell(command)) == ["pane", "run", "codex", body]
    assert list(provenance._shell(f"herdr send >/dev/null x '{TEXT}'")) == ["send", "x", TEXT]
