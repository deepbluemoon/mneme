import hashlib
import io
import json
import subprocess
import sys
import uuid

import pytest

from mneme import inbox
from mneme.capture import record_main
from mneme.device import device_id
from mneme.envelope import encode, make_envelope, validate


@pytest.fixture
def paths(tmp_path, monkeypatch):
    home, local = tmp_path / "home", tmp_path / "local"
    monkeypatch.setenv("MNEME_HOME", str(home))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    return home, local


def test_record_stdin_redacts_before_queue(paths, monkeypatch, capsys):
    home, local = paths
    sample = "sk-proj-" + "Ab19_Cz45" * 5
    envelope = make_envelope(sample, session="cli:test")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(envelope)))

    def unavailable(*_):
        raise OSError("inbox unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "_append", unavailable)
        assert record_main([]) == 3
    assert json.loads(capsys.readouterr().out) == {"id": envelope["id"], "status": "queued"}
    pending = list((local / "queue").glob("*.json"))
    assert len(pending) == 1
    assert sample not in pending[0].read_text(encoding="utf-8")
    assert "[REDACTED:openai_key]" in pending[0].read_text(encoding="utf-8")
    assert not list(home.rglob("*.jsonl"))
    assert record_main(["--content", "next", "--session", "cli:test"]) == 0
    assert not list((local / "queue").glob("*.json"))
    saved = [json.loads(line) for line in next(home.rglob("*.jsonl")).read_text(encoding="utf-8").splitlines()]
    assert {r["content"] for r in saved} == {"next", "[REDACTED:openai_key]"}
    assert envelope["id"] in {r["id"] for r in saved}


def test_opt_out_leaves_no_files(paths, monkeypatch, capsys):
    monkeypatch.setenv("MNEME_CAPTURE", "off")
    assert record_main(["--content", "private"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "skipped"
    assert all(not path.exists() for path in paths)


def test_owner_mismatch_rotates_identity(paths):
    home, local = paths
    first = device_id()
    owner = home / "inbox" / first / ".owner"
    owner.write_text("foreign-host", encoding="utf-8")
    second = device_id()
    assert uuid.UUID(second).version == 4
    assert first != second
    assert device_id() == second == (local / "device_id").read_text(encoding="utf-8").strip()
    assert owner.read_text(encoding="utf-8") == "foreign-host"


def test_partial_line_is_closed_and_quarantined(paths):
    home, local = paths
    envelope = make_envelope("new", session="test")
    assert inbox.append(envelope) == "accepted"
    file = next(home.rglob("*.jsonl"))
    with file.open("ab") as stream:
        stream.write(b'{"partial":')
    next_envelope = make_envelope("next", session="test")
    assert inbox.append(next_envelope) == "accepted"
    assert inbox.append(next_envelope) == "accepted"
    assert file.read_bytes().splitlines() == [encode(envelope), b'{"partial":', encode(next_envelope)]
    marker = json.loads(next((local / "quarantine").glob("*.json")).read_text(encoding="utf-8"))
    assert marker == {"path": file.relative_to(home).as_posix(), "line": 2,
                      "sha256": hashlib.sha256(b'{"partial":').hexdigest()}


def test_two_processes_append_whole_lines(paths):
    home, _ = paths
    processes = [
        subprocess.Popen([sys.executable, "-m", "mneme.cli", "record",
                          "--content", f"capture-{i}\n" + "a" * 20000, "--session", "cli:test"],
                         stdout=subprocess.PIPE)
        for i in range(2)
    ]
    for process in processes:
        stdout, _ = process.communicate(timeout=10)
        assert process.returncode == 0 and json.loads(stdout)["status"] == "accepted"
    lines = next(home.rglob("*.jsonl")).read_bytes().splitlines()
    assert len(lines) == 2
    assert {json.loads(line)["content"] for line in lines} == {
        f"capture-{i}\n" + "a" * 20000 for i in range(2)
    }


@pytest.mark.parametrize(("key", "value"), [
    ("id", str(uuid.uuid4())), ("version", True), ("created_at", "2026-02-30T00:00:00.000Z"),
    ("source", "terminal"), ("actor", "assistant"), ("session_id", "x\n"),
    ("content", "가" * 21846), ("content", "\ud800"), ("device_id", "external"),
    ("meta_json", {"version": 1, "extra": [[[[[[[[]]]]]]]]}),
    ("meta_json", {"version": 1, "extra": "x" * 16384}),
])
def test_invalid_envelope(key, value):
    envelope = make_envelope("hello", session="test")
    assert uuid.UUID(envelope["id"]).version == 7
    with pytest.raises(ValueError):
        validate({**envelope, key: value})


def test_duplicate_nested_keys_rejected(paths, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"meta_json":{"version":1,"version":1}}'))
    assert record_main([]) == 1
    assert "version" not in capsys.readouterr().out
    assert all(not path.exists() for path in paths)


def test_persisted_fingerprint_ignores_hostname_and_random_node(paths, monkeypatch):
    monkeypatch.setattr("mneme.device.uuid.getnode", lambda: 0x010000000001)
    monkeypatch.setattr("mneme.device.platform.node", lambda: "original")
    first = device_id()
    home, local = paths
    fingerprint = (local / "device_fingerprint").read_bytes()
    assert (home / "inbox" / first / ".owner").read_bytes() == fingerprint
    monkeypatch.setattr("mneme.device.uuid.getnode", lambda: 0x010000000002)
    monkeypatch.setattr("mneme.device.platform.node", lambda: "renamed")
    assert device_id() == first
    assert (local / "device_fingerprint").read_bytes() == fingerprint


def test_queue_drains_in_uuid_order_to_append_date(paths, monkeypatch):
    home, local = paths
    envelopes = [make_envelope(f"queued {i}", session="test") for i in range(3)]
    assert [e["id"] for e in envelopes] == sorted(e["id"] for e in envelopes)

    def unavailable(*_):
        raise OSError("sync unavailable")

    class QueueDay:
        @staticmethod
        def now(_):
            from datetime import datetime
            return datetime(2026, 1, 1)

    class AppendDay:
        @staticmethod
        def now(_):
            from datetime import datetime
            return datetime(2026, 1, 2)

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "_append", unavailable)
        patch.setattr(inbox, "datetime", QueueDay)
        for envelope in envelopes:
            assert inbox.append(envelope) == "queued"
    assert sorted(item.stem for item in (local / "queue").glob("*.json")) == [
        envelope["id"] for envelope in envelopes
    ]
    monkeypatch.setattr(inbox, "datetime", AppendDay)
    assert inbox.append(envelopes[-1]) == "accepted"
    output, = home.rglob("*.jsonl")
    assert output.name == "2026-01-02.jsonl"
    assert [json.loads(line) for line in output.read_bytes().splitlines()] == envelopes


def test_record_rejects_unknown_meta_key_but_hook_boundary_does_not(paths, capsys):
    from mneme.capture import record
    home, local = paths
    for meta in ('{"version":1,"color":"red"}', '{"version":1,"agent":{"bogus":"x"}}'):
        assert record_main(["--content", "fake", "--meta", meta]) == 1
        assert "unknown_meta_key" in capsys.readouterr().out
    assert not list(home.rglob("*.jsonl")) and not list(local.rglob("*.json"))
    assert record_main(["--content", "fake", "--meta", '{"version":1,"tags":["a"]}']) == 0
    # Hooks call record() directly: an odd key is left for ingest to quarantine, input is never blocked.
    assert record(make_envelope("fake hook", session="cli:test", meta={"version": 1, "color": "red"})) == "accepted"


@pytest.mark.parametrize("claude,codex,explicit,expected", [
    ("sender", "", None, "cc:sender"),
    ("", "thread", None, "codex:thread"),
    ("sender", "thread", None, None),
    ("", "", None, None),
    ("sender", "", "manual", "manual"),
])
def test_orchestrator_sender_session(paths, monkeypatch, claude, codex, explicit, expected):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", claude)
    monkeypatch.setenv("CODEX_THREAD_ID", codex)
    args = ["--actor", "orchestrator", "--content", "review"]
    if explicit:
        args.extend(["--session", explicit])
    assert record_main(args) == 0
    session = json.loads(next(paths[0].rglob("*.jsonl")).read_text(encoding="utf-8"))["session_id"]
    if expected:
        assert session == expected
    else:
        assert uuid.UUID(session).version == 7
