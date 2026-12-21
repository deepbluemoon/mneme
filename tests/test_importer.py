import errno
import hashlib
import io
import json
import os
import shlex
import subprocess
import sqlite3
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace

import pytest

from mneme import ingest, lock, mcp_install, outputs, rollover
from mneme.cli import main
from mneme.envelope import validate
from mneme.ingest import ingest_once
from mneme.language import resolve_language

TS = "2026-01-02T03:04:05.123Z"
SESSION = "019b76da-a800-7001-8000-000000000001"
INJECTED_CONTENT = (
    "  <local-command-stdout>output", "\t<command-name>/help", " <system-reminder>notice",
    "\n<task-notification>done", " <bash-stdout>output", " <bash-stderr>error",
    "This session is being continued from a previous conversation that ran out of context.",
)


@pytest.fixture
def trees(tmp_path, monkeypatch):
    source, home, local = (tmp_path / name for name in ("source", "home", "local"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData/Roaming"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("CODEX_HOME", str(source))
    monkeypatch.setenv("GEMINI_HOME", str(tmp_path / ".gemini"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("MNEME_HOME", str(home))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.setenv("MNEME_LANG", "en")
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    monkeypatch.delenv("MNEME_IMPORT_HISTORY", raising=False)
    find_executable = mcp_install.shutil.which
    monkeypatch.setattr(mcp_install.shutil, "which",
                        lambda name, **kwargs: None if name == "claude" else find_executable(name, **kwargs))
    return source, home, local


def _write(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(item) + "\n" for item in events), encoding="utf-8")


def _claude(content, **fields):
    return {
        "type": "user", "timestamp": TS, "sessionId": SESSION,
        "cwd": "/Users/fake/project", "message": {"content": content}, **fields,
    }


def _codex(text, *, kind="UserMessage", payload_type="item_completed"):
    return {
        "type": "event_msg", "timestamp": TS, "payload": {
            "type": payload_type, "item": {
                "type": kind, "content": [
                    {"type": "input_text", "text": text}, {"type": "image", "text": "excluded"},
                ],
            },
        },
    }


def _import(channel, root, capsys, *flags, code=0):
    assert main(["import", channel, "--root", str(root), *flags]) == code
    return json.loads(capsys.readouterr().out)


def _records(home):
    return [
        json.loads(line) for path in (home / "inbox").glob("*/*.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


def test_setup_scan_only_reads_metadata(trees, monkeypatch, capsys):
    source, home, local = trees
    transcript = source.parent / ".claude/projects/project/history.jsonl"
    _write(transcript, [_claude("old prompt")])
    cursor = source.parent / "Library/Application Support/Cursor/User/globalStorage/state.vscdb"
    cursor.parent.mkdir(parents=True)
    cursor.write_bytes(b"fake SQLite")
    ide = source.parent / ".gemini/antigravity/conversations/session.pb"
    ide.parent.mkdir(parents=True)
    ide.write_bytes(b"fake protobuf")
    (source.parent / ".ollama").mkdir()
    chat_dir = source.parent / "Library/Application Support/Code/User/workspaceStorage/work/chatSessions"
    _write(chat_dir / "session.jsonl", [{"kind": 0, "v": {"version": 3, "requests": []}}])
    _write(source.parent / ".copilot/session-state/session/events.jsonl", [
        {"type": "session.start", "data": {"version": 1}},
    ])
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))

    original_open = type(transcript).open

    def no_history_open(path, *args, **kwargs):
        if path.parent == local:
            return original_open(path, *args, **kwargs)
        pytest.fail("scan opened a history file")

    with monkeypatch.context() as patch:
        patch.setattr(type(transcript), "open", no_history_open)
        assert main(["setup", "--json", "--skip", "codex"]) == 0
    output = capsys.readouterr()
    scan = json.loads(output.out)
    assert {entry["name"]: entry["live"] for entry in scan["importable"]} == {
        "claude-code": "hook", "cursor": "hook", "vscode-chat": "incremental", "copilot-cli": "incremental",
    }
    assert [(entry["name"], entry["live"], entry["note"]) for entry in scan["unsupported"]] == [
        ("antigravity-ide", "record", "기록 형식 미지원, 지금부터 record/MCP"),
    ]
    unavailable = {entry["name"]: entry for entry in scan["unavailable"]}
    assert unavailable["ollama"]["found"] is True
    assert unavailable["claude-desktop"]["found"] is False
    assert scan["consented"] is False
    assert "mneme setup --yes" in output.err
    assert not home.exists()
    assert not (local / "setup.json").exists()


def test_setup_persists_first_language_and_accepts_an_explicit_change(trees, monkeypatch, capsys):
    _, _, local = trees
    monkeypatch.delenv("MNEME_LANG")
    monkeypatch.setenv("LC_ALL", "ko_KR.UTF-8")
    assert resolve_language() == "ko"
    path = local / "setup.json"
    assert json.loads(path.read_text(encoding="utf-8"))["lang"] == "ko"

    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    assert main(["setup", "--json"]) == 0
    assert resolve_language() == "ko"
    assert main(["setup", "--json", "--lang", "en"]) == 0
    assert json.loads(path.read_text(encoding="utf-8")) == {"skip": [], "lang": "en"}
    assert resolve_language() == "en"
    capsys.readouterr()


def test_system_language_resolution_order(trees, monkeypatch):
    from mneme import language

    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(key, raising=False)
    with monkeypatch.context() as patch:
        patch.setattr(language.sys, "platform", "linux")
        assert language._system_language() == "en"
    with monkeypatch.context() as patch:
        patch.setattr(language.sys, "platform", "win32")
        patch.setattr(language.locale, "getlocale", lambda: ("Korean_Korea", "949"))
        assert language._system_language() == "ko"

    monkeypatch.setenv("LANG", "en_US.UTF-8")
    assert language._system_language() == "en"
    monkeypatch.setenv("LC_MESSAGES", "ko-KR")
    assert language._system_language() == "ko"
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    assert language._system_language() == "en"


@pytest.mark.parametrize("apple_languages_available", [True, False])
def test_macos_language_without_locale_env(trees, monkeypatch, apple_languages_available):
    from mneme import language

    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(key, raising=False)

    def defaults(args, **options):
        assert args[:3] == ["defaults", "read", "-g"]
        if args[3] == "AppleLanguages":
            if not apple_languages_available:
                raise subprocess.CalledProcessError(1, args)
            return SimpleNamespace(stdout='(\n    "ko-KR",\n    "en-US"\n)\n')
        assert args[3] == "AppleLocale"
        return SimpleNamespace(stdout="ko_KR\n")

    monkeypatch.setattr(language.sys, "platform", "darwin")
    monkeypatch.setattr(language.subprocess, "run", defaults)
    assert language._system_language() == "ko"


def test_temporary_override_is_never_saved(trees, monkeypatch, capsys):
    from mneme.setup import _history_config

    _, _, local = trees
    monkeypatch.setenv("LC_ALL", "ko_KR.UTF-8")
    path = local / "setup.json"
    assert resolve_language() == "en"
    assert not path.exists()
    assert main(["setup", "--json"]) == 0
    assert _history_config()["lang"] == "ko"
    assert resolve_language() == "en"
    monkeypatch.setenv("MNEME_LANG", "invalid")
    assert resolve_language() == "ko"
    assert json.loads(path.read_text(encoding="utf-8"))["lang"] == "ko"
    capsys.readouterr()


@pytest.mark.parametrize("failure", ["lock", "write"])
def test_language_uses_detected_preference_without_saving_on_io_failure(trees, monkeypatch, failure):
    _, _, local = trees
    monkeypatch.delenv("MNEME_LANG")
    monkeypatch.setenv("LC_ALL", "ko_KR.UTF-8")

    def fail(*args, **kwargs):
        if failure == "lock":
            assert kwargs["timeout"] == 0.5
            raise BlockingIOError(errno.EAGAIN, "setup.lock busy")
        raise OSError(errno.ENOSPC, "write failed")

    monkeypatch.setattr(lock, "wait_local_lock" if failure == "lock" else "write_json", fail)
    assert resolve_language() == "ko"
    assert not (local / "setup.json").exists()


def test_language_uses_system_preference_without_saving_when_history_scan_fails(trees, monkeypatch):
    _, root, local = trees
    monkeypatch.delenv("MNEME_LANG")
    monkeypatch.setenv("LC_ALL", "ko_KR.UTF-8")
    glob = type(root).glob

    def fail_history_scan(path, pattern):
        if path == root and pattern == "agent*.db":
            raise PermissionError(errno.EACCES, "history directory unavailable")
        return glob(path, pattern)

    monkeypatch.setattr(type(root), "glob", fail_history_scan)
    assert resolve_language() == "ko"
    assert not (local / "setup.json").exists()


def test_cursor_imports_from_snapshot_with_wal(trees, monkeypatch, capsys):
    source, home, local = trees
    root = source.parent / "Library/Application Support/Cursor/User"
    path = root / "globalStorage/state.vscdb"
    path.parent.mkdir(parents=True)
    workspace = root / "workspaceStorage/workspace/workspace.json"
    workspace.parent.mkdir(parents=True)
    workspace.write_text('{"folder":"file:///tmp/example%20project"}', encoding="utf-8")
    stamp = 1767323045000
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
        writer.execute("CREATE TABLE composerHeaders (composerId TEXT, workspaceId TEXT)")
        writer.execute("INSERT INTO composerHeaders VALUES ('session', 'workspace')")
        writer.executemany("INSERT INTO cursorDiskKV VALUES (?, ?)", [
            ("composerData:session", json.dumps({"createdAt": stamp})),
            ("bubbleId:session:one", json.dumps({"type": 1, "text": "user input", "createdAt": TS})),
            ("bubbleId:session:two", json.dumps({"type": 1, "text": "second input"})),
            ("bubbleId:session:three", json.dumps({"type": 2, "text": "agent output"})),
            ("bubbleId:session:four", json.dumps({"type": 1, "text": "  # AGENTS.md\ninjected"})),
            ("bubbleId:session:five", json.dumps({"type": 3, "text": "unknown kind"})),
            ("bubbleId:other:one", json.dumps({"type": 1, "text": "missing time"})),
        ])
        writer.commit()
        connect = sqlite3.connect
        copies = []

        def inspect_connection(database, *args, **kwargs):
            if not isinstance(database, str) and database.name == path.name:
                assert database.parent.parent == local
                copies.append(database.parent)
            return connect(database, *args, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", inspect_connection)
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in path.parent.iterdir()}
        assert main(["import", "cursor", "--root", str(root)]) == 0
        output = capsys.readouterr()
        stats = json.loads(output.out)
        assert (stats["accepted"], stats["skipped"], stats["errors"]) == (2, 3, 0)
        assert not output.err
        assert _import("cursor", root, capsys)["duplicate"] == 2
        assert before == {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in path.parent.iterdir()}
        assert len(copies) == 2 and all(not p.exists() for p in copies)
        writer.execute("DELETE FROM cursorDiskKV WHERE key NOT IN ('bubbleId:session:five', 'bubbleId:other:one')")
        writer.commit()
        assert main(["import", "cursor", "--root", str(root)]) == 0
        assert "인식하지 못한 기록 2건" in capsys.readouterr().err
    records = {row["content"]: row for row in _records(home)}
    assert records.keys() == {"user input", "second input"}
    assert records["user input"]["created_at"] == TS
    assert records["second input"]["created_at"] == "2026-01-02T03:04:05.000Z"
    assert "timestamp_source" not in records["user input"]["meta_json"]
    assert records["second input"]["meta_json"]["timestamp_source"] == "cursor_composer"
    for row in records.values():
        assert row["actor"] == "unknown"
        assert row["session_id"] == "cursor:session"
        assert row["meta_json"]["via"] == "transcript"
        assert row["meta_json"]["cwd"] == "/tmp/example project"


def test_cursor_warns_when_snapshot_retries_run_out(trees, monkeypatch, capsys):
    from mneme import sqlite_snapshot

    source, home, local = trees
    path = source / "globalStorage/state.vscdb"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"fake SQLite")
    signatures = iter(range(2 * sqlite_snapshot.SNAPSHOT_TRIES))
    monkeypatch.setattr(sqlite_snapshot, "_signature", lambda *_: (next(signatures), None))

    with pytest.warns(UserWarning, match=r"cursor: state\.vscdb kept changing; skipped"):
        assert _import("cursor", source, capsys, code=1)["errors"] == 1
    assert not home.exists()
    assert not list(local.glob("tmp*"))


def test_cursor_composer_time_deduplicates_against_existing_hook(trees, monkeypatch, capsys):
    source, home, local = trees
    monkeypatch.setenv("MNEME_LIVE_INGEST", "off")
    subprocess.run([sys.executable, "-m", "mneme.cli", "hook", "cursor", "user-prompt-submit"],
                   input=b'{"conversation_id":"session","prompt":"live input"}', capture_output=True, check=True)
    assert ingest_once()["ingested"] == 1
    # Simulate a work DB and published snapshot written before timestamp_source existed.
    for directory in (local, home):
        with closing(sqlite3.connect(directory / "agent0.db")) as db, db:
            db.execute("ALTER TABLE records DROP COLUMN timestamp_source")

    path = source / "globalStorage/state.vscdb"
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as writer, writer:
        writer.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
        writer.executemany("INSERT INTO cursorDiskKV VALUES (?, ?)", [
            ("composerData:session", json.dumps({"createdAt": TS})),
            ("composerData:other", json.dumps({"createdAt": TS})),
            ("bubbleId:session:one", json.dumps({"type": 1, "text": "live input"})),
            ("bubbleId:session:two", json.dumps({"type": 1, "text": "live input", "createdAt": TS})),
            ("bubbleId:other:one", json.dumps({"type": 1, "text": "live input"})),
        ])
    assert _import("cursor", source, capsys)["accepted"] == 3
    stats = ingest_once()
    assert (stats["ingested"], stats["duplicate"], stats["held"], stats["quarantined"]) == (2, 1, 0, 0)

    rebuilt = local.parent / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 0
    assert not json.loads(capsys.readouterr().out)["conflicts"]
    for directory in (home, rebuilt):
        with closing(sqlite3.connect(directory / "agent0.db")) as db:
            assert db.execute("SELECT session_id, via, timestamp_source FROM records ORDER BY created_at, session_id").fetchall() == [
                ("cursor:other", "transcript", "cursor_composer"),
                ("cursor:session", "transcript", None),
                ("cursor:session", None, None),
            ]


def test_cursor_chat_sessions_reuse_vscode_reader(trees, capsys):
    source, home, _ = trees
    root = source.parent / "Library/Application Support/Cursor/User"
    path = root / "workspaceStorage/work/chatSessions/session.json"
    _write(path, [{"version": 3, "requests": [{"timestamp": 1767323045000,
                                              "message": {"text": "chat input"}}]}])
    assert main(["setup", "--yes", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["imports"]["cursor"]["accepted"] == 1
    assert _records(home)[0]["session_id"] == "cursor:session"


def test_cursor_hook_dry_run_and_capture(trees, monkeypatch, capsys):
    source, home, local = trees
    config = source.parent / ".cursor/hooks.json"
    assert main(["install", "cursor"]) == 1
    capsys.readouterr()
    assert main(["install", "cursor", "--dry-run"]) == 0
    settings = json.loads(capsys.readouterr().out)
    assert settings["version"] == 1
    assert list(settings["hooks"]) == ["beforeSubmitPrompt"]
    handler, = settings["hooks"]["beforeSubmitPrompt"]
    assert handler["failClosed"] is False
    assert not config.parent.exists() and not local.exists()
    config.parent.mkdir()
    config.write_text(json.dumps(settings), encoding="utf-8")
    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["capture"]["cursor"] == "active"
    monkeypatch.setenv("MNEME_LIVE_INGEST", "off")
    command = shlex.split(handler["command"])[1:]
    for prompt in ("<environment_context>test", "live input"):
        payload = {"conversation_id": "session", "workspace_roots": ["/tmp/example"], "prompt": prompt}
        result = subprocess.run([sys.executable, "-m", "mneme.cli", *command], input=json.dumps(payload).encode(),
                                capture_output=True, check=True)
        assert json.loads(result.stdout) == {"continue": True}
    row, = _records(home)
    assert (row["content"], row["actor"], row["source"], row["session_id"]) == (
        "live input", "unknown", "app", "cursor:session",
    )


@pytest.mark.parametrize(("lang", "start", "compaction", "header", "question", "mcp_question", "next_step"), [
    ("en", "mneme stores prompts, subagent instructions, and file paths", "summarizer's input tokens",
     "Available for import", "Import past history from supported tools?",
     "Register the mneme MCP server?", "Run mneme setup --yes"),
    ("ko", "mneme는 프롬프트, 하위 에이전트 지시,", "요약기의 입력 토큰",
     "가져올 수 있음", "지원 도구의 과거 기록을 가져올까요?",
     "mneme MCP를 등록할까요?", "mneme setup --yes를 실행하세요"),
])
def test_setup_declined(trees, monkeypatch, capsys, lang, start, compaction, header, question, mcp_question, next_step):
    source, home, local = trees
    _write(source.parent / ".claude/projects/project/history.jsonl", [_claude("old prompt")])
    monkeypatch.setattr(mcp_install, "_targets", lambda: [
        ("claude-code", source.parent / ".claude.json", True),
    ])
    monkeypatch.setattr(mcp_install, "_command", lambda: "mneme")
    monkeypatch.setenv("MNEME_LANG", lang)
    stdin = io.StringIO("N\nN\n")
    monkeypatch.setattr(stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", stdin)
    assert main(["setup"]) == 0
    output = capsys.readouterr().out
    notice = output.split(header, 1)[0].splitlines()
    assert len(notice) == 4 and notice[0].startswith(start) and "SQLite" in notice[0]
    assert "Core" in notice[1] and compaction in notice[2]
    assert "MNEME_CAPTURE=off" in notice[3] and "MNEME_IMPORT_HISTORY=off" in notice[3]
    assert output.index(header) < output.index(f"{question} [y/n]")
    assert f"{mcp_question} [y/N]" in output and next_step in output
    assert "Found with unsupported history" not in output and "찾았지만 미지원" not in output
    assert ("about 1 path)" if lang == "en" else "경로 약 1개") in output
    assert not home.exists()
    assert json.loads((local / "setup.json").read_text(encoding="utf-8"))["declined"]


def test_interactive_setup_without_answer_leaves_consent_undecided(trees, monkeypatch, capsys):
    _, _, local = trees
    path = local / "setup.json"
    local.mkdir()
    original = '{"skip":[],"lang":"en"}'
    path.write_text(original, encoding="utf-8")
    stdin = io.StringIO("\n")
    monkeypatch.setattr(stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", stdin)
    assert main(["setup"]) == 0
    assert "mneme setup --yes" in capsys.readouterr().out
    assert path.read_text(encoding="utf-8") == original


@pytest.mark.skipif(os.name == "nt", reason="SessionStart command uses POSIX shell")
def test_noninteractive_setup_leaves_session_start_import_enabled(trees, monkeypatch, capsys):
    source, home, local = trees
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "~/custom-claude")
    transcript = source.parent / "custom-claude/projects/project/history.jsonl"
    _write(transcript, [_claude("synthetic old prompt")])
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setenv("MNEME_COMPACT", "off")
    monkeypatch.delenv("MNEME_LANG")
    assert main(["setup"]) == 0
    assert "Run mneme setup --yes" in capsys.readouterr().out
    assert not (local / "setup.json").exists()
    assert main(["setup", "--json"]) == 0
    scan = json.loads(capsys.readouterr().out)
    assert not scan["consented"]
    assert [(entry["name"], entry["sources"]) for entry in scan["importable"]] == [("claude-code", 1)]
    assert not (local / "setup.json").exists()
    assert main(["install", "claude-code", "--dry-run"]) == 0
    hooks = json.loads(capsys.readouterr().out)["hooks"]

    def run(event, payload):
        command = hooks[event][0]["hooks"][0]["command"].replace(
            "mneme ", f"{shlex.quote(sys.executable)} -m mneme.cli ",
        )
        subprocess.run(["sh", "-c", command + "; wait"], input=json.dumps(payload),
                       text=True, check=True, capture_output=True, timeout=10)

    run("SessionStart", {"session_id": SESSION})
    assert [entry["content"] for entry in _records(home) if "content" in entry] == ["synthetic old prompt"]
    assert json.loads((local / "setup.json").read_text(encoding="utf-8"))["via"] == "install"


@pytest.mark.parametrize("decision", ["declined", "history_off", "capture_off"])
def test_incremental_skips_history_when_disabled(trees, monkeypatch, capsys, decision):
    from mneme import setup

    _, root, local = trees
    path = local / "setup.json"
    original = b'{"skip":["codex"],"declined":true,"consented_at":null}'
    if decision == "declined":
        local.mkdir()
        path.write_bytes(original)
    elif decision == "history_off":
        monkeypatch.setenv("MNEME_IMPORT_HISTORY", "off")
    else:
        monkeypatch.setenv("MNEME_CAPTURE", "off")

    class UnexpectedAdapter:
        @property
        def import_history(self):
            pytest.fail("discovery before consent")

    monkeypatch.setattr(setup, "ADAPTERS", [UnexpectedAdapter()])
    assert main(["import", "--all", "--incremental"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out) == {}
    assert not root.exists()
    if decision == "declined":
        assert json.loads(path.read_text(encoding="utf-8")) == {**json.loads(original), "lang": "en"}
    elif decision == "history_off":
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "skip": [], "via": "install", "declined": True, "consented_at": None, "lang": "en",
        }
        monkeypatch.delenv("MNEME_IMPORT_HISTORY")
        assert main(["import", "--all", "--incremental"]) == 0
        assert json.loads(capsys.readouterr().out) == {}
    else:
        assert not local.exists() and not output.err


@pytest.mark.parametrize("language_saved_first", [False, True])
def test_first_incremental_records_install_consent_and_imports(trees, capsys, monkeypatch, language_saved_first):
    source, root, local = trees
    if language_saved_first:
        monkeypatch.delenv("MNEME_LANG")
        assert resolve_language() == "en"
        assert json.loads((local / "setup.json").read_text(encoding="utf-8")) == {"skip": [], "lang": "en"}
    transcript = source.parent / ".claude/projects/project/history.jsonl"
    _write(transcript, [_claude("first history record")])
    assert main(["import", "--all", "--incremental"]) == 0
    assert json.loads(capsys.readouterr().out)["claude-code"]["accepted"] == 1
    config = json.loads((local / "setup.json").read_text(encoding="utf-8"))
    assert config["via"] == "install" and config["skip"] == [] and not config["declined"]
    assert config["lang"] == "en"
    assert datetime.fromisoformat(config["consented_at"]) <= datetime.now(UTC)
    assert [record["content"] for record in _records(root)] == ["first history record"]


def test_concurrent_first_incremental_runs_once(trees, monkeypatch, capsys):
    from mneme import setup

    _, _, local = trees
    started, finish = Event(), Event()
    calls = []

    def import_all(*args, **kwargs):
        calls.append(1)
        started.set()
        assert finish.wait(5)
        return {}

    monkeypatch.setattr(setup, "_import_all", import_all)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(setup.incremental_main)
        try:
            assert started.wait(5)
            path = local / "setup.json"
            original = path.read_bytes()
            assert pool.submit(setup.incremental_main).result(timeout=3) == 0
            assert path.read_bytes() == original
            assert calls == [1]
        finally:
            finish.set()
        assert first.result(timeout=5) == 0
    assert capsys.readouterr().out.splitlines() == ["{}", "{}"]


def test_setup_ingests_and_incremental_respects_skip(trees, capsys):
    source, home, local = trees
    transcript = source.parent / ".claude/projects/project/history.jsonl"
    old = _claude("old prompt")
    _write(transcript, [old])
    _write(source / "sessions" / f"rollout-2026-{SESSION}.jsonl", [_codex("skip this")])
    assert main(["setup", "--yes", "--json", "--skip", "codex"]) == 0
    setup = json.loads(capsys.readouterr().out)
    assert setup["consented"]
    assert set(setup["imports"]) == {"claude-code"}
    assert setup["imports"]["claude-code"]["accepted"] == 1
    assert setup["ingest"]["ingested"] == 1
    config = json.loads((local / "setup.json").read_text(encoding="utf-8"))
    assert config["skip"] == ["codex"]
    assert config["declined"] is False
    assert datetime.fromisoformat(config["consented_at"]) <= datetime.now(UTC)

    _write(transcript, [old, _claude("new prompt")])
    for accepted in (1, 0, 0):
        assert main(["import", "--all", "--incremental"]) == 0
        output = capsys.readouterr()
        stats = json.loads(output.out)
        assert set(stats) == {"claude-code"}
        assert stats["claude-code"]["accepted"] == accepted
        assert stats["claude-code"]["duplicate"] == 2 - accepted
        assert output.err == ""
    assert [entry["content"] for entry in _records(home) if "content" in entry] == ["old prompt", "new prompt"]


def test_setup_requests_background_compact_after_ingest(trees, monkeypatch):
    from mneme import setup

    source, root, _ = trees
    transcript = source.parent / ".claude/projects/project/history.jsonl"
    _write(transcript, [_claude("Synthetic setup history to compact.")])
    calls = []

    def launch(command, **options):
        with closing(sqlite3.connect(root / "agent0.db")) as db:
            assert db.execute("SELECT count(*) FROM records WHERE kind = 'record'").fetchone() == (1,)
        calls.append((command[-2:], options["start_new_session"]))

    monkeypatch.setattr(setup.subprocess, "Popen", launch)
    monkeypatch.delenv("MNEME_COMPACT", raising=False)
    assert main(["setup", "--yes", "--json"]) == 0
    assert calls == [(["compact", "--auto"], True)]
    monkeypatch.setenv("MNEME_COMPACT", "off")
    assert main(["setup", "--yes", "--json"]) == 0
    assert len(calls) == 1


@pytest.mark.parametrize(("lang", "message"), [
    ("en", "History import is already in progress. Try again when it finishes."),
    ("ko", "과거 기록 가져오기가 진행 중입니다. 끝난 뒤 다시 실행하세요."),
])
def test_setup_defers_history_import_when_lock_times_out(trees, monkeypatch, capsys, lang, message):
    from mneme import setup

    wait_local_lock = setup.wait_local_lock

    def busy_history_lock(path, timeout):
        if path.name == "history-import.lock":
            assert timeout == 5
            raise BlockingIOError(errno.EAGAIN, "busy")
        return wait_local_lock(path, timeout)

    monkeypatch.setattr(setup, "wait_local_lock", busy_history_lock)
    monkeypatch.setattr(setup, "_import_all", lambda *args: pytest.fail("import started with lock held"))
    monkeypatch.setenv("MNEME_LANG", lang)
    assert main(["setup", "--yes", "--json"]) == 0
    output = capsys.readouterr()
    assert message in output.err
    result = json.loads(output.out)
    assert result["consented"] and result["imports"] == {} and result["ingest"] is None


@pytest.mark.parametrize(("lang", "summary", "ingested"), [
    ("en", "claude-code: 1 imported, 0 duplicates, 0 errors", "Ingested: 1"),
    ("ko", "claude-code 추가 1건, 중복 0건, 오류 0건", "적재 1건"),
])
def test_setup_localizes_import_totals(trees, monkeypatch, capsys, lang, summary, ingested):
    source, _, _ = trees
    _write(source.parent / ".claude/projects/project/history.jsonl", [_claude("Synthetic setup history")])
    monkeypatch.setenv("MNEME_LANG", lang)
    monkeypatch.setenv("MNEME_COMPACT", "off")
    assert main(["setup", "--yes"]) == 0
    assert capsys.readouterr().out.splitlines()[-2:] == [summary, ingested]


@pytest.mark.parametrize(("lang", "variable", "message"), [
    ("en", "MNEME_IMPORT_HISTORY", "Skipping history import because MNEME_IMPORT_HISTORY=off."),
    ("en", "MNEME_CAPTURE", "Skipping history import because MNEME_CAPTURE=off."),
    ("ko", "MNEME_IMPORT_HISTORY", "MNEME_IMPORT_HISTORY=off로 과거 기록을 건너뜁니다."),
    ("ko", "MNEME_CAPTURE", "MNEME_CAPTURE=off로 가져오기를 건너뜁니다."),
])
def test_setup_localizes_disabled_history(trees, monkeypatch, capsys, lang, variable, message):
    monkeypatch.setenv("MNEME_LANG", lang)
    monkeypatch.setenv(variable, "off")
    assert main(["setup", "--yes", "--json"]) == 0
    output = capsys.readouterr()
    assert message in output.err.splitlines()
    assert json.loads(output.out)["ingest"] is None


def test_incremental_warns_when_format_changes(trees, capsys):
    source, _, _ = trees
    assert main(["setup", "--yes", "--json"]) == 0
    capsys.readouterr()
    _write(source / "sessions" / f"rollout-2026-{SESSION}.jsonl", [{"new_format": True}])
    _write(source.parent / ".claude/projects/project/history.jsonl", [
        _claude("summary", isCompactSummary=True),
    ])
    assert main(["import", "--all", "--incremental"]) == 0
    output = capsys.readouterr()
    results = json.loads(output.out)
    assert results["codex"]["prompts"] == results["claude-code"]["prompts"] == 0
    assert output.err.count("\n") == 1
    assert "codex" in output.err and "기록 형식" in output.err


def test_setup_finds_imports_and_skips_agy(trees, capsys):
    source, _, _ = trees
    path = source.parent / ".gemini/antigravity-cli/history.jsonl"
    _write(path, [{"display": "agy prompt", "timestamp": 1767323045123, "conversationId": SESSION}])
    assert main(["setup", "--yes", "--json"]) == 0
    setup = json.loads(capsys.readouterr().out)
    assert [(entry["name"], entry["live"]) for entry in setup["importable"]] == [("agy", "incremental")]
    assert setup["imports"]["agy"]["accepted"] == 1
    assert main(["import", "--all", "--incremental"]) == 0
    assert json.loads(capsys.readouterr().out)["agy"]["duplicate"] == 1
    assert main(["setup", "--yes", "--json", "--skip", "agy"]) == 0
    assert json.loads(capsys.readouterr().out)["imports"] == {}
    assert main(["import", "--all", "--incremental"]) == 0
    assert json.loads(capsys.readouterr().out) == {}


def test_claude_import_filters_and_combines_text(trees, capsys):
    source, home, _ = trees
    events = [
        _claude("typed prompt", turnOrigin="human"),
        _claude("This session is being continued from a previous conversation. Fake.", turnOrigin="human"),
        _claude([
            {"type": "text", "text": "first\n"},
            {"type": "tool_result", "text": "private tool output"},
            {"type": "text", "text": "second"},
        ]),
        *[_claude(origin, turnOrigin=origin) for origin in (
            "task_notification", "peer", "system", "plugin", "auto_continuation"
        )],
        _claude("injected", isMeta=True),
        _claude("sidechain", isSidechain=True),
        _claude("assistant reply", type="assistant"),
        _claude([{"type": "tool_result", "content": "only a result"}]),
        *[_claude(text) for text in INJECTED_CONTENT],
    ]
    _write(source / "project" / f"{SESSION}.jsonl", events)
    _write(source / "project" / "subagents" / "agent.jsonl", [_claude("never read")])
    _write(source / "subagents" / "agent.jsonl", [_claude("never read")])
    stats = _import("claude-code", source, capsys)
    assert stats == {"files": 1, "prompts": 4, "accepted": 4, "duplicate": 0,
                     "skipped": len(events) - 4, "errors": 0}
    records = _records(home)
    assert [row["content"] for row in records] == ["typed prompt", "first\nsecond", "peer", "sidechain"]
    assert [row["actor"] for row in records] == ["user", "unknown", "orchestrator", "orchestrator"]
    for row in records:
        assert row["session_id"] == f"cc:{SESSION}"
        assert (row["source"], row["created_at"]) == ("cli", TS)
        assert row["meta_json"]["agent"]["name"] == "claude-code"
        assert row["meta_json"] == {"version": 1, "agent": row["meta_json"]["agent"],
                                    "via": "transcript", "cwd": "/Users/fake/project",
                                    "project": "project"}


def test_claude_import_skips_command_output_with_human_turn_origin(trees, capsys):
    source, home, _ = trees
    command = "<bash-input>pwd</bash-input>"
    _write(source / "project" / "history.jsonl", [
        _claude(command, turnOrigin="human"),
        *[_claude(f"  <{tag}>output</{tag}>", turnOrigin="human") for tag in (
            "bash-stdout", "bash-stderr", "local-command-stdout", "local-command-stderr",
        )],
    ])

    stats = _import("claude-code", source, capsys)
    assert (stats["accepted"], stats["skipped"]) == (1, 4)
    row, = _records(home)
    assert row["content"] == command


def test_claude_import_keeps_peer_prompt_and_skips_handback_notification(trees, capsys):
    source, home, _ = trees
    _write(source / "project" / "history.jsonl", [
        _claude("Check the draft.", turnOrigin="peer"),
        _claude("Draft check complete.", turnOrigin="peer", isMeta=True,
                origin={"handback": True, "handbackReportText": "Check complete."}),
    ])

    stats = _import("claude-code", source, capsys)
    assert (stats["accepted"], stats["skipped"]) == (1, 1)
    row, = _records(home)
    assert (row["content"], row["actor"]) == ("Check the draft.", "orchestrator")
    assert row["meta_json"]["agent"]["turn_origin"] == "peer"


@pytest.mark.parametrize("empty_cwd", [False, True])
def test_transcript_without_cwd_omits_project_metadata(trees, capsys, empty_cwd):
    source, home, _ = trees
    row = _claude("prompt without a working directory", cwd="")
    if not empty_cwd:
        del row["cwd"]
    _write(source / "project" / "history.jsonl", [row])

    assert _import("claude-code", source, capsys)["accepted"] == 1
    record, = _records(home)
    assert {"cwd", "project"}.isdisjoint(record["meta_json"])


def test_codex_import_selects_completed_user_messages(trees, capsys):
    source, home, _ = trees
    project = source / "codex-project"
    project.mkdir(parents=True)
    (project / ".git").touch()
    cwd = str(project / "packages" / "cli")
    _write(source / "2026/01/02" / f"rollout-2026-01-02T03-04-05-{SESSION}.jsonl", [
        {"type": "session_meta", "payload": {"cwd": "/Users/fake/session-project"}},
        _codex("review this"), _codex("assistant response", kind="AssistantMessage"),
        _codex("still pending", payload_type="item_started"),
        {"type": "turn_context", "payload": {"cwd": cwd}},
        _codex("<environment_context>\nignore"), _codex("# AGENTS.md\nignore"),
        _codex("# Overview\n\nGenerate 0 to 3 hyperpersonalized examples"),
        _codex("You are an expert at upholding safety and compliance standards for Codex ambient suggestions. Fake."),
        *[_codex(text) for text in INJECTED_CONTENT],
    ])
    assert _import("codex", source, capsys)["accepted"] == 1
    row, = _records(home)
    assert (row["content"], row["session_id"], row["actor"]) == (
        "review this", f"codex:{SESSION}", "unknown"
    )
    assert row["meta_json"] == {"version": 1, "agent": {"name": "codex"}, "via": "transcript",
                                "cwd": cwd, "project": "codex-project"}


def test_codex_import_falls_back_to_session_metadata(trees, capsys):
    source, home, _ = trees
    cwd = str(source / "session-project")
    _write(source / f"rollout-2026-01-02T03-04-05-{SESSION}.jsonl", [
        {"type": "session_meta", "payload": {"cwd": cwd}},
        _codex("review this"),
    ])

    assert _import("codex", source, capsys)["accepted"] == 1
    row, = _records(home)
    assert (row["meta_json"]["cwd"], row["meta_json"]["project"]) == (cwd, "session-project")


def test_reimports_skip_existing_transcripts_before_and_after_ingest(trees, capsys, monkeypatch):
    source, home, _ = trees
    original = "6e7df15f-0d3c-48d3-b9a9-62fca2c08f51"
    fake_key = "sk-proj-" + "ABCDe12_34567890xyz00099"
    rows = [_claude(fake_key, uuid=original), _claude("second without UUID")]
    _write(source / "project" / "history.jsonl", rows)
    assert _import("claude-code", source, capsys)["accepted"] == 2
    records = _records(home)
    rerun = _import("claude-code", source, capsys)
    assert (rerun["accepted"], rerun["duplicate"]) == (0, 2)
    assert _records(home) == records
    ids = [row["id"] for row in records]
    assert len(set(ids)) == 2
    assert all(uuid.UUID(ident).version == 7 for ident in ids)
    assert int.from_bytes(uuid.UUID(ids[0]).bytes[:6], "big") == 1767323045123
    assert ids[0] == "019b7ca9-8d03-7b24-93b6-79949e39e0da"
    assert records[0]["content"] == "[REDACTED:openai_key]"
    assert fake_key not in next((home / "inbox").glob("*/*.jsonl")).read_text(encoding="utf-8")
    stats = ingest_once()
    assert (stats["ingested"], stats["duplicate"], stats["quarantined"]) == (2, 0, 0)
    with closing(sqlite3.connect(home / "agent0.db")) as db:
        assert db.execute("SELECT via FROM records WHERE id = ?", (ids[0],)).fetchone() == ("transcript",)
    with pytest.raises(ValueError, match="invalid via"):
        validate({**records[0], "source": "mobile"})
    # The local work DB can identify duplicates even when the inbox is unavailable.
    empty_home = home.with_name("unavailable")
    monkeypatch.setenv("MNEME_HOME", str(empty_home))
    rerun = _import("claude-code", source, capsys)
    assert (rerun["accepted"], rerun["duplicate"]) == (0, 2)
    assert not empty_home.exists()


def test_dry_run_and_since_skip_without_writing(trees, capsys):
    source, home, local = trees
    _write(source / "project" / "history.jsonl", [
        _claude("before cutoff", timestamp=datetime(2026, 1, 1, 23).astimezone(UTC).isoformat()),
        _claude("keep", timestamp=datetime(2026, 1, 2, 1).astimezone(UTC).isoformat()),
        _claude("x" * 65537),
        _claude("#nomneme\nexclude"),
    ])
    stats = _import("claude-code", source, capsys, "--dry-run", "--since", "2026-01-02")
    assert stats == {"files": 1, "prompts": 4, "accepted": 0, "duplicate": 0,
                     "skipped": 3, "errors": 0}
    assert not home.exists() and not local.exists()


def test_corrupt_lines_report_errors_and_other_files_continue(trees, capsys):
    source, home, _ = trees
    bad = source / "project" / "a.jsonl"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(b"\xff\n")
    _write(source / "project" / "b.jsonl", [_claude("still imported")])
    stats = _import("claude-code", source, capsys, code=1)
    assert (stats["files"], stats["accepted"], stats["errors"]) == (2, 1, 1)
    assert _records(home)[0]["content"] == "still imported"


def test_duplicate_source_uuid_in_one_run_is_counted(trees, capsys):
    source, home, _ = trees
    row = _claude("same original", uuid=SESSION)
    _write(source / "one" / "a.jsonl", [row])
    _write(source / "two" / "b.jsonl", [{**row, "sessionId": "other-session"}])
    stats = _import("claude-code", source, capsys)
    assert (stats["accepted"], stats["duplicate"]) == (1, 1)
    assert len(_records(home)) == 1


def test_incomplete_tail_is_skipped_and_appending_preserves_earlier_id(trees, capsys):
    source, home, _ = trees
    path = source / "project" / "open.jsonl"
    _write(path, [_claude("first")])
    tail = json.dumps(_claude("second")).encode()
    with path.open("ab") as stream:
        stream.write(tail[:20])
    stats = _import("claude-code", source, capsys)
    assert (stats["accepted"], stats["skipped"], stats["errors"]) == (1, 1, 0)
    first, = _records(home)
    with path.open("ab") as stream:
        stream.write(tail[20:] + b"\n")
    stats = _import("claude-code", source, capsys)
    assert (stats["accepted"], stats["duplicate"]) == (1, 1)
    second_pass = _records(home)
    assert second_pass[0] == first
    assert [row["content"] for row in second_pass] == ["first", "second"]


def test_future_timestamp_is_skipped_and_naive_timestamp_is_utc(trees, capsys):
    source, home, _ = trees
    future = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    _write(source / "project" / "history.jsonl", [
        _claude("future", timestamp=future),
        _claude("naive time", timestamp=TS.removesuffix("Z")),
    ])
    stats = _import("claude-code", source, capsys)
    assert (stats["accepted"], stats["skipped"], stats["errors"]) == (1, 1, 0)
    row, = _records(home)
    assert (row["content"], row["created_at"]) == ("naive time", TS)


def test_mobile_via_is_optional_in_capture_and_ingest(trees):
    from mneme.capture import record
    from mneme.envelope import make_envelope

    assert record(make_envelope("mobile prompt", source="mobile", session="mobile")) == "accepted"
    result = ingest_once()
    assert (result["ingested"], result["quarantined"]) == (1, 0)


def test_queued_prompt_is_not_counted_as_appended(trees, capsys, monkeypatch):
    from mneme import inbox

    source, _, local = trees
    _write(source / "project" / "history.jsonl", [_claude("queued prompt")])

    def unavailable(*_):
        raise OSError("inbox unavailable")

    monkeypatch.setattr(inbox, "_append", unavailable)
    assert _import("claude-code", source, capsys)["accepted"] == 0
    assert len(list((local / "queue").glob("*.json"))) == 1


def test_import_maps_claude_worktree_to_original_project(trees, capsys):
    source, root, _ = trees
    cwd = source.parent / "my-repo" / ".claude" / "worktrees" / "agent-example" / "src"
    _write(source / "project" / "history.jsonl", [_claude("Synthetic worktree request", cwd=str(cwd))])
    assert _import("claude-code", source, capsys)["accepted"] == 1
    [entry] = _records(root)
    assert entry["meta_json"]["project"] == "my-repo"


def test_codex_conversation_workspaces_have_no_project(trees, capsys):
    source, root, _ = trees
    parent = source.parent / "Documents" / "Codex" / "2026-01-02"
    cwd = parent / "synthetic-chatgpt-conversation-title"
    repo = parent / "real-repo"
    (repo / ".git").mkdir(parents=True)
    _write(source / f"rollout-day-{SESSION}.jsonl", [
        {"type": "session_meta", "payload": {"cwd": str(cwd), "originator": "codex_work_desktop"}},
        {"type": "turn_context", "payload": {"cwd": str(cwd)}},
        _codex("Synthetic imported conversation prompt"),
        {"type": "turn_context", "payload": {"cwd": str(repo)}},
        _codex("Synthetic request from a real Git checkout"),
    ])
    assert _import("codex", source, capsys)["accepted"] == 2
    assert ingest_once()["ingested"] == 2
    with closing(sqlite3.connect(root / "agent0.db")) as db:
        assert db.execute("SELECT project, cwd FROM records ORDER BY content").fetchall() == [
            (None, str(cwd)), ("real-repo", str(repo)),
        ]


def test_codex_history_and_rollout(trees, capsys):
    source, home, local = trees
    source.mkdir()
    cwd = "/gone/kms/.worktrees/codex2/app"
    other = "history-only"
    subagent = json.dumps({"subagent": {"thread_spawn": {}}})
    with closing(sqlite3.connect(source / "state_5.sqlite")) as db, db:
        db.execute("CREATE TABLE threads(id, cwd, source, originator, model)")
        db.executemany("INSERT INTO threads VALUES (?,?,?,?,?)", [
            (SESSION, cwd, "vscode", "Codex Desktop", "m"),
            (other, cwd, subagent, "codex-tui", "m"),
        ])
    user = {"id": "u", "type": "userMessage", "content": [{"type": "text", "text": "test"}]}
    ambient = {"id": "a", "type": "userMessage", "content": "# Overview\n\nGenerate 0 to 3 hyperpersonalized ideas"}
    edit = {"id": "e", "type": "fileChange", "changes": [
        {"path": path, "kind": {"type": "add"}} for path in ("x", "y", "z", "/tmp/foo", "/outside/x", ".cache/x")
    ]}
    move = {"id": "m", "type": "fileChange", "changes": [
        {"path": "x", "kind": {"type": "update", "move_path": "new"}},
        {"path": "y", "kind": {"type": "delete"}},
    ]}
    with closing(sqlite3.connect(source / "thread_history_1.sqlite")) as db, db:
        db.execute("CREATE TABLE thread_items(thread_id, turn_id, created_at_ms, item_type, item_json)")
        items = [(SESSION, user), (other, user), (SESSION, edit), (SESSION, move), (SESSION, ambient)]
        for i, (sid, item) in enumerate(items):
            db.execute("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                       (sid, "turn", 1767323045123 + i, item["type"], json.dumps(item)))
    event = _codex("test")
    event["payload"]["item"]["id"] = "u"
    file_event = _codex("", kind="FileChange")
    file_event["payload"]["item"].update(id="e", changes={"z": {"type": "add"}})
    extra = _codex("", kind="FileChange")
    extra["timestamp"] = "2026-01-02T03:04:06Z"
    extra["payload"]["item"].update(id="extra", changes={"z": {"type": "update"}})
    _write(source / f"rollout-day-{SESSION}.jsonl", [event, file_event, extra, _codex("rollout only")])
    assert _import("codex", source, capsys, "--dry-run")["prompts"] == 3
    assert not home.exists()
    for count in (3, 0):
        assert _import("codex", source, capsys)["accepted"] == count
        assert ingest_once()["quarantined"] == 0
    rebuilt = local.parent / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 0
    for folder in (home, rebuilt):
        with closing(sqlite3.connect(folder / "agent0.db")) as db:
            assert db.execute("SELECT actor,originator,thread_source,model,turn_id FROM records "
                              "WHERE content='test' ORDER BY actor").fetchall() == [
                ("orchestrator", "codex-tui", subagent, "m", "turn"),
                ("user", "Codex Desktop", "vscode", "m", "turn")]
            deleted = "2026-01-02T03:04:05.126Z"
            assert db.execute("SELECT project,root,path,edits,deleted_at FROM outputs ORDER BY path").fetchall() == [
                ("kms", "project", "app/.cache/x", 1, None),
                ("kms", "project", "app/new", 1, None),
                ("kms", "project", "app/x", 1, deleted),
                ("kms", "project", "app/y", 1, deleted),
                ("kms", "project", "app/z", 2, None),
                ("kms", "tmp", "foo", 1, None)]


def test_claude_outputs_and_signals(trees, capsys):
    source, home, _ = trees
    blocks = [{"type": "tool_use", "name": name, "input": {"file_path": "src/a"}}
              for name in ("Write", "Edit", "MultiEdit", "Read")]
    blocks.append({"type": "tool_use", "name": "NotebookEdit", "input": {"notebook_path": "b.ipynb"}})
    _write(source / "project/a.jsonl", [
        _claude("delegated", isSidechain=True, turnOrigin="human", promptSource="agent", turnId="t", model="m"),
        _claude(blocks, type="assistant"),
    ])
    assert _import("claude-code", source, capsys)["accepted"] == 1
    ingest_once()
    with closing(sqlite3.connect(home / "agent0.db")) as db:
        assert db.execute("SELECT actor,turn_origin,is_sidechain,prompt_source,turn_id,model FROM records").fetchone() == (
            "orchestrator", "human", 1, "agent", "t", "m")
        assert db.execute("SELECT path, edits FROM outputs ORDER BY path").fetchall() == [
            ("b.ipynb", 1), ("src/a", 3)]


def test_history_added_after_rollout_with_different_timestamp(trees, capsys):
    source, home, _ = trees
    event = _codex("same item")
    event["payload"]["item"]["id"] = "same"
    _write(source / f"rollout-day-{SESSION}.jsonl", [event])
    assert _import("codex", source, capsys)["accepted"] == 1
    with closing(sqlite3.connect(source / "thread_history_1.sqlite")) as db, db:
        db.execute("CREATE TABLE thread_items(thread_id, created_at_ms, item_type, item_json)")
        db.execute("INSERT INTO thread_items VALUES (?, ?, 'userMessage', ?)",
                   (SESSION, 1767323045000, json.dumps({"id": "same", "content": "same item"})))
    assert _import("codex", source, capsys)["duplicate"] == 1
    assert len(_records(home)) == 1


def test_import_rejects_pre_signal_schema(trees, capsys):
    source, home, local = trees
    local.mkdir()
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        db.execute("CREATE TABLE records(id, actor, model, turn_id)")
    _write(source / "project/history.jsonl", [_claude("test")])
    assert _import("claude-code", source, capsys, code=1)["errors"] == 1
    assert not home.exists()


def test_output_roots_delete_and_recreate(trees, capsys, monkeypatch):
    source, home, _ = trees
    monkeypatch.setenv("HOME", "/users/fake")
    monkeypatch.setenv("USERPROFILE", "/users/fake")
    monkeypatch.setenv("TMPDIR", "/scratch/tmp")
    path = source / f"rollout-day-{SESSION}.jsonl"
    events = [{"type": "session_meta", "payload": {"cwd": "/users/fake/project"}}]

    def append_change(kind, paths):
        event = _codex("", kind="FileChange")
        event["timestamp"] = f"2026-01-02T03:04:0{len(events)}Z"
        event["payload"]["item"].update(id=str(len(events)), changes={p: {"type": kind} for p in paths})
        events.append(event)

    append_change("add", ["file", "../file", "/tmp/file", "/private/tmp/other", "/scratch/tmp/claude/a", "/outside"])
    append_change("delete", ["file", "/tmp/gone"])
    for recreate in (False, True):
        if recreate:
            append_change("add", ["file"])
        _write(path, events)
        _import("codex", source, capsys)
        ingest_once()
        with closing(sqlite3.connect(home / "agent0.db")) as db:
            deleted = "2026-01-02T03:04:02.000Z"
            assert db.execute("SELECT root,path,edits,deleted_at FROM outputs ORDER BY root,path").fetchall() == [
                ("home", "file", 1, None),
                ("project", "file", 2 if recreate else 1, None if recreate else deleted),
                ("tmp", "claude/a", 1, None), ("tmp", "file", 1, None),
                ("tmp", "gone", 0, deleted), ("tmp", "other", 1, None)]


def test_codex_wal_and_unavailable_sources(trees, capsys):
    source, home, _ = trees
    _write(source / "sessions" / f"rollout-day-{SESSION}.jsonl", [_codex("rollout")])
    (source / "state_5.sqlite").write_bytes(b"bad")
    with closing(sqlite3.connect(source / "thread_history_1.sqlite")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE thread_items(thread_id, created_at_ms, item_type, item_json)")
        db.execute("INSERT INTO thread_items VALUES (?, ?, 'userMessage', ?)",
                   (SESSION, 1767323045000, json.dumps({"id": "wal", "content": "history"})))
        db.commit()
        with pytest.warns(UserWarning, match="state_5"):
            assert main(["import", "codex"]) == 0
        assert json.loads(capsys.readouterr().out)["accepted"] == 2
    assert {row["content"] for row in _records(home)} == {"rollout", "history"}
    (source / "state_5.sqlite").unlink()
    (source / "thread_history_1.sqlite").write_bytes(b"bad")
    with pytest.warns(UserWarning, match="thread_history"):
        assert _import("codex", source, capsys)["duplicate"] == 1


def test_output_conflict_damage_repair_and_failed_edit(trees, capsys):
    source, home, local = trees
    path = source / "project/a.jsonl"
    blocks = [{"type": "tool_use", "name": "Edit", "id": key, "input": {"file_path": key}}
              for key in ("ok", "failed")]
    events = [_claude("one"), _claude(blocks, type="assistant"),
              _claude([{"type": "tool_result", "tool_use_id": "failed", "is_error": True}])]
    _write(path, events)
    assert _import("claude-code", source, capsys)["accepted"] == 1
    batch, = home.glob("inbox/*/outputs/*.json")
    original = batch.read_bytes()
    batch.with_name(batch.stem + " 2.json").write_bytes(b"conflict")
    assert ingest_once()["quarantined"] == 0
    batch.write_bytes(b"partial")
    assert ingest_once()["quarantined"] == 1
    batch.write_bytes(original)
    assert ingest_once()["published"] == 1
    mixed = json.dumps({**json.loads(original), "a" * 64: [1]}).encode()
    batch.with_name(f"0-{SESSION}-{hashlib.sha256(mixed).hexdigest()}.json").write_bytes(mixed)
    batch.with_name(f"0-{SESSION}-{'0' * 64}.json").write_bytes(b"damaged")
    _write(path, [*events, _claude("two")])
    assert _import("claude-code", source, capsys)["accepted"] == 1
    assert ingest_once()["ingested"] == 1
    assert len(list((local / "quarantine").glob("*.json"))) == 3
    rebuilt = local.parent / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 0
    for folder in (home, rebuilt):
        with closing(sqlite3.connect(folder / "agent0.db")) as db:
            assert db.execute("SELECT path, edits FROM outputs").fetchall() == [("ok", 1)]
            assert db.execute("SELECT count(*) FROM records").fetchone() == (2,)


def test_output_alias_uses_real_project_root(trees):
    source, _, _ = trees
    source.mkdir()
    (source / ".git").mkdir()
    alias = source.parent / "alias"
    alias.symlink_to(source, target_is_directory=True)
    assert outputs.relative(str(alias), str(source / "file")) == ("source", "project", "file")


def test_late_tool_error_retracts_previously_counted_edit(trees, capsys):
    source, home, local = trees
    path = source / "project/a.jsonl"
    events = [_claude("one"), _claude([{"type": "tool_use", "name": "Edit", "id": "x",
                                        "input": {"file_path": "a"}}], type="assistant")]
    for expected in (1, 0):
        if expected == 0:
            (local / "ingest-state.json").unlink()
        _write(path, events)
        _import("claude-code", source, capsys)
        ingest_once()
        with closing(sqlite3.connect(home / "agent0.db")) as db:
            assert db.execute("SELECT count(*) FROM outputs").fetchone() == (expected,)
        events.append(_claude([{"type": "tool_result", "tool_use_id": "x", "is_error": True}]))


@pytest.mark.parametrize("rebuild", [False, True])
def test_writer_renews_lease_within_one_imported_batch(trees, capsys, monkeypatch, rebuild):
    source, _, _ = trees
    _write(source / "project/a.jsonl", [_claude(f"fake prompt {n}") for n in range(4)])
    _import("claude-code", source, capsys)
    if rebuild:
        assert ingest_once()["ingested"] == 4
    now = 1000.0
    decode = ingest._decode

    def slow_decode(line):
        nonlocal now
        now += 21
        decode(line)

    monkeypatch.setattr(lock, "time", SimpleNamespace(time=lambda: now, monotonic=lambda: now))
    monkeypatch.setattr(ingest, "_decode", slow_decode)
    if rebuild:
        assert main(["rebuild", "--apply"]) == 0
        assert json.loads(capsys.readouterr().out)["applied"]
    else:
        assert ingest_once()["ingested"] == 4
    assert now > 1060


def test_rebuild_retracts_late_tool_error_after_rollover(trees, capsys, monkeypatch):
    source, home, local = trees
    local.mkdir()
    monkeypatch.setenv("MNEME_MAX_SIZE_BYTES", str(rollover.empty_size(local) + 1))
    path = source / "project/a.jsonl"
    edits = [{"type": "tool_use", "name": "Edit", "id": name, "input": {"file_path": name}}
             for name in ("ok", "failed")]
    events = [_claude("fake " * 5000), _claude(edits, type="assistant")]
    _write(path, events)
    _import("claude-code", source, capsys)
    assert ingest_once()["rollover"] == 1
    with closing(sqlite3.connect(home / "agent0.db")) as db:
        assert db.execute("SELECT path FROM outputs ORDER BY path").fetchall() == [("failed",), ("ok",)]

    events.append(_claude([{"type": "tool_result", "tool_use_id": "failed", "is_error": True}]))
    _write(path, events)
    _import("claude-code", source, capsys)
    assert sorted(p.name.split("-", 1)[0] for p in home.glob("inbox/*/outputs/*.json")) == ["0", "1"]

    assert main(["rebuild", "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["differs"] == [0]
    for directory in (home, local):
        with closing(sqlite3.connect(directory / "agent0.db")) as db:
            assert db.execute("SELECT path, edits FROM outputs").fetchall() == [("ok", 1)]
        with closing(sqlite3.connect(directory / "agent1.db")) as db:
            assert db.execute("SELECT path FROM outputs").fetchall() == []


def test_claude_compact_summary_is_not_imported(trees, capsys):
    source, home, _ = trees
    _write(source / "project/a.jsonl", [
        _claude("fake compact summary", isCompactSummary=True, turnOrigin="human"),
        _claude("fake prompt", turnOrigin="human"),
    ])
    assert _import("claude-code", source, capsys)["accepted"] == 1
    assert [r["content"] for r in _records(home)] == ["fake prompt"]


def test_vscode_chat_import_json_and_incremental_log(trees, capsys):
    _, home, _ = trees
    root = home.parent / "Library/Application Support/Code/User/workspaceStorage"
    workspace = root / "work"
    chat = workspace / "chatSessions"
    chat.mkdir(parents=True)
    (workspace / "workspace.json").write_text('{"folder":"file:///Users/fake/My%20Project"}', encoding="utf-8")

    def request(text, ident, offset=0):
        return {"requestId": ident, "timestamp": 1767323045123 + offset, "message": {"text": text}}

    snapshot = {"sessionId": SESSION, "version": 3, "requests": [request("first turn", "request_1")]}
    (chat / "session.json").write_text(json.dumps({
        **snapshot, "requests": [request("outdated first turn", "request_1")],
    }), encoding="utf-8")
    log = chat / "session.jsonl"
    _write(log, [
        {"kind": 0, "v": snapshot},
        {"kind": 2, "k": ["requests"], "v": [
            request("old draft", "request_2", 1), request("# AGENTS.md\ninjected", "request_3", 2),
        ]},
        {"kind": 1, "k": ["requests", 1, "message", "text"], "v": "second turn"},
        {"kind": 3, "k": ["requests", 1, "response"]},
    ])
    with log.open("a", encoding="utf-8") as stream:
        stream.write('{"kind":2,"k":["requests"],"v":[')
    (chat / "future.json").write_text(json.dumps({**snapshot, "version": 4}), encoding="utf-8")
    _write(chat / "future.jsonl", [{"kind": 0, "v": {**snapshot, "version": 4}}])
    _write(chat / "unknown.jsonl", [{"kind": 0, "v": snapshot}, {"kind": 99, "k": ["requests"]}])

    with pytest.warns(UserWarning, match="vscode-chat: unsupported"):
        stats = _import("vscode-chat", root, capsys)
    assert (stats["accepted"], stats["duplicate"], stats["skipped"], stats["errors"]) == (2, 1, 2, 0)
    records = _records(home)
    assert [row["content"] for row in records] == ["first turn", "second turn"]
    assert [row["created_at"] for row in records] == [TS, "2026-01-02T03:04:05.124Z"]
    assert {row["session_id"] for row in records} == {"vscode-chat:" + SESSION}
    assert all(row["actor"] == "unknown" and row["meta_json"] == {
        "version": 1, "via": "transcript", "agent": {"name": "vscode-chat"},
        "cwd": "/Users/fake/My Project", "project": "My Project",
    } for row in records)
    assert ingest_once()["ingested"] == 2
    with pytest.warns(UserWarning, match="vscode-chat: unsupported"):
        assert _import("vscode-chat", root, capsys)["accepted"] == 0


def test_copilot_import_filters_initial_prompt_and_future_sessions(trees, capsys):
    source, home, _ = trees
    root = source.parent / ".copilot/session-state"
    events = root / SESSION / "events.jsonl"
    start = {"type": "session.start", "data": {"version": 1, "context": {"cwd": "/Users/fake/project"}}}
    user = {"type": "user.message", "id": "event-1", "timestamp": TS,
            "data": {"content": "typed input", "transformedContent": "rewritten input"}}
    _write(events, [
        start,
        {"type": "hook.start", "data": {"input": {"initialPrompt": "typed input"}}},
        user,
        {**user, "data": {"content": "  <environment_context>injected"}},
    ])
    with events.open("a", encoding="utf-8") as stream:
        stream.write('{"type":"user.message"')
    _write(root / "future" / "events.jsonl", [{**start, "data": {"version": 2}}, user])
    with pytest.warns(UserWarning, match="copilot-cli: unsupported"):
        stats = _import("copilot-cli", root, capsys)
    assert (stats["accepted"], stats["skipped"], stats["errors"]) == (1, 2, 0)
    [row] = _records(home)
    assert (row["content"], row["actor"], row["created_at"], row["session_id"]) == (
        "typed input", "unknown", TS, "copilot-cli:" + SESSION,
    )
    assert row["meta_json"] == {"version": 1, "via": "transcript", "agent": {"name": "copilot-cli"},
                                "cwd": "/Users/fake/project", "project": "project"}
    assert ingest_once()["ingested"] == 1
    with pytest.warns(UserWarning, match="copilot-cli: unsupported"):
        assert _import("copilot-cli", root, capsys)["duplicate"] == 1


@pytest.mark.parametrize("storage", ["rollout", "history"])
def test_incremental_warns_when_codex_user_content_changes(trees, capsys, storage):
    source, _, _ = trees
    assert main(["setup", "--yes", "--json"]) == 0
    capsys.readouterr()

    def write_item(item):
        if storage == "rollout":
            event = _codex("")
            event["payload"]["item"] = {"type": "UserMessage", **item}
            _write(source / "sessions" / f"rollout-2026-{SESSION}.jsonl", [event])
        else:
            source.mkdir(exist_ok=True)
            with closing(sqlite3.connect(source / "thread_history_1.sqlite")) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS thread_items("
                           "thread_id, item_id, created_at_ms, item_type, item_json)")
                db.execute("DELETE FROM thread_items")
                db.execute("INSERT INTO thread_items VALUES (?, ?, ?, ?, ?)",
                           (SESSION, "message", 1767323045123, "userMessage", json.dumps(item)))

    for fields, warn in [({"newBody": "typed input"}, True), ({"content": [{"type": "image"}]}, False),
                         ({"content": "<environment_context>injected"}, False)]:
        write_item(fields)
        assert main(["import", "--all", "--incremental"]) == 0
        output = capsys.readouterr()
        assert json.loads(output.out)["codex"]["prompts"] == 0
        assert ("codex" in output.err and "기록 형식" in output.err) == warn


def test_setup_imports_vscode_empty_window_chat(trees, capsys):
    source, home, _ = trees
    user = source.parent / "Library/Application Support/Code/User"
    path = user / "globalStorage/emptyWindowChatSessions/session.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "sessionId": SESSION, "version": 3,
        "requests": [{"requestId": "request", "timestamp": 1767323045123, "message": {"text": "empty window"}}],
    }), encoding="utf-8")
    (path.parents[1] / "workspace.json").write_text('{"folder":"file:///tmp/unrelated"}', encoding="utf-8")
    assert main(["setup", "--yes", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["imports"]["vscode-chat"]["accepted"] == 1
    [row] = [row for row in _records(home) if "content" in row]
    assert row["content"] == "empty window"
    assert "cwd" not in row["meta_json"]
    assert main(["import", "--all", "--incremental"]) == 0
    assert json.loads(capsys.readouterr().out)["vscode-chat"]["duplicate"] == 1


def test_dispatch_marker_only_at_start_of_transcript_prompt(trees, capsys):
    source, home, _ = trees
    marker = f"[mneme:orchestrator {SESSION}]"
    _write(source / "project/history.jsonl", [_claude(marker + " review")])
    _write(source / f"rollout-day-{SESSION}.jsonl", [
        _codex(marker + "\nreview"), _codex("Example " + marker), _codex("[mneme:orchestrator bad]"),
    ])
    _write(source / "history.jsonl", [
        {"display": marker + " review", "timestamp": 1767323045123, "conversationId": SESSION},
    ])
    for channel in ("claude-code", "agy", "codex"):
        assert _import(channel, source, capsys)["accepted"] == (2 if channel == "codex" else 0)
    assert {row["content"] for row in _records(home)} == {"Example " + marker, "[mneme:orchestrator bad]"}


@pytest.mark.parametrize("ingested", [False, True])
def test_codex_external_import_keeps_prompts_without_originals(trees, capsys, ingested):
    source, home, _ = trees
    claude = source.parent / "claude"
    _write(claude / "project/history.jsonl", [_claude("fix tests")])
    assert _import("claude-code", claude, capsys)["accepted"] == 1
    if ingested:
        assert ingest_once()["ingested"] == 1
    replay = _codex("fix   tests")
    replay["payload"]["turn_id"] = "external-import-turn-1"
    native = _codex("new prompt")
    native["payload"]["turn_id"] = "regular-turn"
    _write(source / f"rollout-day-{SESSION}.jsonl", [replay, native])
    with closing(sqlite3.connect(source / "thread_history_1.sqlite")) as db, db:
        db.execute("CREATE TABLE thread_items(thread_id, turn_id, created_at_ms, item_type, item_json)")
        item = {"id": "item-2", "content": "history copy"}
        db.execute("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                   (SESSION, "external-import-turn-2", 1767323045123, "userMessage", json.dumps(item)))
    assert _import("codex", source, capsys, "--dry-run")["skipped"] == 1
    assert _import("codex", source, capsys)["accepted"] == 2
    prompts = {row["content"]: row["meta_json"]["agent"].get("turn_id")
               for row in _records(home) if "event" not in row}
    assert prompts == {"fix tests": None, "new prompt": "regular-turn", "history copy": "external-import-turn-2"}
