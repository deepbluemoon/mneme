import io
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
import tomllib
from contextlib import closing
from pathlib import Path

import pytest

from mneme import hooks
from mneme.ingest import ingest_once


@pytest.fixture
def paths(tmp_path, monkeypatch):
    home, local = tmp_path / "home", tmp_path / "local"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "custom-codex"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("MNEME_HOME", str(home))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    monkeypatch.delenv("MNEME_IMPORT_HISTORY", raising=False)
    monkeypatch.setenv("MNEME_LIVE_INGEST", "off")
    return home, local


def run_hook(channel, event, payload):
    return subprocess.run([sys.executable, "-m", "mneme.cli", "hook", channel, event],
                          input=json.dumps(payload), capture_output=True, text=True, timeout=5)


def test_codex_plugin_opt_out_never_starts_capture_or_maintenance(paths, monkeypatch):
    monkeypatch.setenv("MNEME_CAPTURE", "off")
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / "hooks/codex.json").read_text(encoding="utf-8"))["hooks"]
    for groups in config.values():
        for handler in groups[0]["hooks"]:
            posix = shlex.split(handler["command"].removesuffix("; exit 0"))
            windows = shlex.split(handler["commandWindows"].removesuffix("; exit 0"))
            assert [arg.replace("$env:PLUGIN_ROOT", "${PLUGIN_ROOT}") for arg in windows] == posix
            assert posix[0] == "uv"
            args = posix[posix.index("python") + 1:]
            args = [arg.replace("${PLUGIN_ROOT}", str(root)) for arg in args]
            result = subprocess.run([sys.executable, *args], input="{}", capture_output=True, text=True, timeout=5)
            assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert all(not path.exists() for path in paths)


@pytest.mark.parametrize("shell", ["sh", "powershell"])
def test_bundled_capture_hooks_do_not_block_when_uv_fails(tmp_path, monkeypatch, shell):
    executable = shutil.which(shell) or (shutil.which("pwsh") if shell == "powershell" else None)
    if executable is None or (shell == "sh" and os.name == "nt"):
        pytest.skip(f"{shell} hook shell unavailable")
    if os.name == "nt":
        (tmp_path / "uv.cmd").write_text("@echo off\necho fake uv error 1>&2\nexit /b 2\n")
    else:
        uv = tmp_path / "uv"
        uv.write_text("#!/bin/sh\necho fake uv error >&2\nexit 2\n")
        uv.chmod(0o755)
    monkeypatch.setenv("PATH", f'{tmp_path}{os.pathsep}{os.environ["PATH"]}')
    root = Path(__file__).resolve().parents[1]
    plugin = str(tmp_path / "plugin with spaces")
    monkeypatch.setenv("PLUGIN_ROOT", plugin)
    launcher = [executable, "-c"] if shell == "sh" else [executable, "-NoProfile", "-NonInteractive", "-Command"]
    timeout = 5 if shell == "sh" else 30
    for filename, events in (("hooks.json", ("UserPromptSubmit", "PreToolUse")),
                             ("codex.json", ("UserPromptSubmit",))):
        config = json.loads((root / "hooks" / filename).read_text(encoding="utf-8"))["hooks"]
        for event in events:
            handler = config[event][0]["hooks"][0]
            command = handler.get("commandWindows", handler["command"]) if shell == "powershell" else handler["command"]
            command = command.replace("${CLAUDE_PLUGIN_ROOT}", plugin)
            result = subprocess.run([*launcher, command], input="{}", capture_output=True, text=True, timeout=timeout)
            assert (result.returncode, result.stdout) == (0, "")
            assert "fake uv error" in result.stderr


@pytest.mark.parametrize(("channel", "prefix"), [("claude-code", "cc:"), ("codex", "codex:")])
def test_user_prompt(paths, channel, prefix):
    cwd = "/Users/example/demo"
    result = run_hook(channel, "user-prompt-submit", {
        "session_id": "test", "prompt": "hello", "cwd": cwd,
    })
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    row = json.loads(next(paths[0].rglob("*.jsonl")).read_text())
    assert (row["actor"], row["session_id"], row["content"]) == ("unknown", prefix + "test", "hello")
    assert (row["meta_json"]["cwd"], row["meta_json"]["project"]) == (cwd, "demo")


@pytest.mark.parametrize(("channel", "prompt", "fields"), [
    ("claude-code", "  <task-notification>Done</task-notification>", {"turnOrigin": "human"}),
    ("claude-code", "<system-reminder>Reminder</system-reminder>", {}),
    ("claude-code", '<agent-message from="reviewer">Done</agent-message>', {}),
    ("codex", "<environment_context>Context</environment_context>", {}),
    ("codex", "\n# AGENTS.md\nRules", {}),
])
def test_user_prompt_drops_injected_messages(paths, channel, prompt, fields):
    result = run_hook(channel, "user-prompt-submit", {"session_id": "test", "prompt": prompt, **fields})
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not list(paths[0].rglob("*.jsonl"))


@pytest.mark.parametrize("fields", [{}, {"cwd": ""}])
def test_user_prompt_without_cwd_omits_project_metadata(paths, fields):
    result = run_hook("claude-code", "user-prompt-submit", {
        "session_id": "test", "prompt": "hello", **fields,
    })
    assert result.returncode == 0
    row = json.loads(next(paths[0].rglob("*.jsonl")).read_text())
    assert {"cwd", "project"}.isdisjoint(row["meta_json"])


def test_claude_agent_prompt_is_orchestrator(paths):
    repo = paths[0].parent / "review-project"
    repo.mkdir()
    (repo / ".git").mkdir()
    cwd = str(repo / "app")
    result = run_hook("claude-code", "pre-tool-use", {
        "session_id": "test", "tool_name": "Agent", "cwd": cwd,
        "tool_input": {"prompt": "Review design", "subagent_type": "reviewer"},
    })
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    row = json.loads(next(paths[0].rglob("*.jsonl")).read_text())
    assert row["actor"] == "orchestrator"
    assert row["meta_json"]["agent"]["target"] == "reviewer"
    assert (row["meta_json"]["cwd"], row["meta_json"]["project"]) == (cwd, "review-project")


def test_all_hook_agent_fields_reach_db(paths):
    root, _ = paths
    cwd = "/Users/example/demo"
    for channel, event, payload in (
        ("claude-code", "pre-tool-use", {
            "tool_name": "Agent", "tool_input": {"prompt": "review", "subagent_type": "reviewer"},
            "prompt_id": "prompt-1", "permission_mode": "default", "agent_type": "assistant",
        }),
        ("codex", "user-prompt-submit", {"prompt": "hello", "turn_id": "turn-1", "model": "fake-model"}),
    ):
        result = run_hook(channel, event, {"session_id": "test", "cwd": cwd, **payload})
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    stats = ingest_once()
    assert (stats["ingested"], stats["quarantined"]) == (2, 0)
    with closing(sqlite3.connect(root / "agent0.db")) as db:
        assert db.execute(
            "SELECT agent, prompt_id, permission_mode, agent_type, target, turn_id, model, cwd, project "
            "FROM records ORDER BY agent"
        ).fetchall() == [
            ("claude-code", "prompt-1", "default", "assistant", "reviewer", None, None, cwd, "demo"),
            ("codex", None, None, None, None, "turn-1", "fake-model", cwd, "demo"),
        ]


@pytest.mark.parametrize(("channel", "event", "payload"), [
    ("codex", "user-prompt-submit", {"prompt": "hello"}),
    ("claude-code", "pre-tool-use", {"tool_name": "Agent", "tool_input": {"prompt": "review"}}),
])
@pytest.mark.parametrize(("status", "enabled", "spawned"), [
    ("accepted", True, True), ("accepted", False, False),
    ("queued", True, False), ("skipped", True, False),
])
def test_hook_starts_ingest_after_inbox_append(paths, monkeypatch, channel, event, payload,
                                              status, enabled, spawned):
    if enabled:
        monkeypatch.delenv("MNEME_LIVE_INGEST")
    calls = []
    monkeypatch.setattr(hooks, "record", lambda envelope: status)
    monkeypatch.setattr(hooks.subprocess, "Popen", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "test", **payload})))

    assert hooks._run_hook([channel, event], set_alarm=False) == 0
    expected = (([sys.executable, "-m", "mneme.cli", "ingest", "--once"],),
                {"start_new_session": True, "stdin": subprocess.DEVNULL,
                 "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL})
    assert calls == ([expected] if spawned else [])


@pytest.mark.parametrize("channel", ["claude-code", "codex"])
def test_opt_out_is_silent_and_session_start_shows_notice_once(paths, monkeypatch, channel):
    from mneme.setup import HISTORY_NOTICE

    monkeypatch.setenv("MNEME_CAPTURE", "off")
    for event in ("user-prompt-submit", "session-start"):
        result = run_hook(channel, event, {"session_id": "test", "prompt": "private"})
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert all(not path.exists() for path in paths)
    monkeypatch.delenv("MNEME_CAPTURE")
    for notice in (HISTORY_NOTICE, ""):
        result = run_hook(channel, "session-start", {"session_id": "test"})
        assert (result.returncode, result.stdout, result.stderr) == (
            0, notice + "전체 Core: mneme context --profile cloud\n", "",
        )
    config = json.loads((paths[1] / "setup.json").read_text())
    assert config["via"] == "install" and "history_notice" not in config


def test_received_orchestrator_marker_is_not_recorded(paths):
    result = run_hook("codex", "user-prompt-submit", {
        "session_id": "test", "prompt": "[mneme:orchestrator 019b76da-a800-7001-8000-000000000001]\nReview design"
    })
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert all(not path.exists() for path in paths)


@pytest.mark.parametrize("channel", ["claude-code", "codex"])
def test_history_notice_survives_legacy_core_error(paths, channel):
    from mneme.setup import HISTORY_NOTICE

    home, local = paths
    ingest_once()
    published = home / "agent0.db"
    original = published.read_bytes()
    with closing(sqlite3.connect(published)) as db, db:
        db.execute("ALTER TABLE records ADD COLUMN meta_json TEXT")
    first = run_hook(channel, "session-start", {"session_id": "test"})
    assert first.returncode == 0 and not first.stdout
    assert json.loads((local / "setup.json").read_text())["history_notice"] is True

    published.write_bytes(original)
    for notice in (HISTORY_NOTICE, ""):
        result = run_hook(channel, "session-start", {"session_id": "test"})
        assert (result.returncode, result.stdout, result.stderr) == (
            0, notice + "전체 Core: mneme context --profile cloud\n", "",
        )
    assert "history_notice" not in json.loads((local / "setup.json").read_text())


def test_hook_handles_exception_without_output(paths, monkeypatch, capsys):
    def fail(_):
        raise RuntimeError("raw private input")
    monkeypatch.setattr(hooks, "record", fail)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"test","prompt":"hello"}'))
    assert hooks._run_hook(["codex", "user-prompt-submit"], set_alarm=False) == 0
    assert capsys.readouterr() == ("", "")


@pytest.mark.skipif(os.name == "nt", reason="POSIX hook alarm")
def test_hook_deadline_interrupts_slow_capture(paths, monkeypatch, capsys):
    monkeypatch.setattr(hooks, "record", lambda _: time.sleep(5))
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"test","prompt":"hello"}'))
    start = time.monotonic()
    assert hooks.hook_main(["codex", "user-prompt-submit"]) == 0
    assert time.monotonic() - start < 3
    assert capsys.readouterr() == ("", "")


def test_mcp_install_dry_run_prints_parseable_snippets_without_writing(paths, monkeypatch, capsys):
    base = paths[0].parent
    bin_dir = base / ('설치 📦 "tools" \\bin' if os.name != "nt" else "설치 📦 tools")
    bin_dir.mkdir()
    command = bin_dir / ("mneme.exe" if os.name == "nt" else "mneme")
    command.touch()
    monkeypatch.setattr(sys, "argv", [str(command)])
    monkeypatch.setenv("MNEME_TEST_TOKEN", "synthetic-install-secret")
    for filename in (".claude.json", ".codex/config.toml", ".vscode/mcp.json", ".cursor/mcp.json"):
        config = base / filename
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("existing configuration")
    before = {p.relative_to(base): p.read_bytes() for p in base.rglob("*") if p.is_file()}

    assert hooks.install_main(["mcp", "--dry-run"]) == 0
    output = capsys.readouterr()
    sections = output.out.strip().split("\n\n")
    claude, codex, vscode = (section.split("\n", 1)[1] for section in sections)
    server = {"command": str(command), "args": ["mcp"]}
    assert json.loads(claude) == {"mcpServers": {"mneme": server}}
    assert tomllib.loads(codex) == {"mcp_servers": {"mneme": {**server, "default_tools_approval_mode": "approve"}}}
    assert json.loads(vscode) == {"servers": {"mneme": {"type": "stdio", **server}}}
    assert output.err == "" and "synthetic-install-secret" not in output.out
    assert {p.relative_to(base): p.read_bytes() for p in base.rglob("*") if p.is_file()} == before
    assert all(not path.exists() for path in paths)


@pytest.mark.parametrize("channel", ["claude-code", "codex"])
def test_install_only_prints_config(paths, capsys, channel):
    assert hooks.install_main([channel, "--dry-run", "--source", "app"]) == 0
    config = json.loads(capsys.readouterr().out)["hooks"]
    capture = config["UserPromptSubmit"][0]["hooks"][0]
    start = config["SessionStart"][0]["hooks"][0]
    assert capture["command"].endswith("--source app")
    assert start["command"] == (
        '( if [ "${MNEME_CAPTURE:-}" != off ]; then '
        "mneme import --all --incremental; mneme ingest --once; mneme compact --auto; fi )"
        f" </dev/null >/dev/null 2>&1 & mneme hook {channel} session-start --source app"
    )
    assert (capture["timeout"], start["timeout"]) == (5, 10)
    if channel == "claude-code":
        assert capture["onFailure"] == "continue"
        assert config["PreToolUse"][0]["hooks"][0]["timeout"] == 5
    else:
        assert "onFailure" not in capture
    assert ("PreToolUse" in config) == (channel == "claude-code")
    assert all(not path.exists() for path in paths)


@pytest.mark.skipif(os.name == "nt", reason="POSIX hook alarm")
def test_hook_deadline_during_append_keeps_durable_queue(paths, monkeypatch, capsys):
    home, local = paths
    from mneme import inbox
    from mneme.envelope import make_envelope

    def slow_append(_, line):
        queued, = (local / "queue").glob("*.json")
        assert queued.read_bytes() == line
        time.sleep(5)

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "_append", slow_append)
        patch.setattr(sys, "stdin", io.StringIO('{"session_id":"test","prompt":"private prompt"}'))
        start = time.monotonic()
        assert hooks.hook_main(["codex", "user-prompt-submit"]) == 0
        assert time.monotonic() - start < 2
    assert capsys.readouterr() == ("", "")
    queued, = (local / "queue").glob("*.json")
    info = json.loads((local / "logs" / "hook.log").read_text())
    assert info == {"id": queued.stem, "event": "user-prompt-submit", "code": "deadline"}
    assert not list(home.rglob("*.jsonl"))
    assert inbox.append(make_envelope("next", session="test")) == "accepted"
    assert not queued.exists()
    contents = [json.loads(line)["content"] for line in next(home.rglob("*.jsonl")).read_bytes().splitlines()]
    assert contents == ["private prompt", "next"]


def test_session_start_uses_three_second_deadline(paths, monkeypatch, capsys):
    timers = []
    monkeypatch.setitem(sys.modules, "mneme.loader", None)
    monkeypatch.setattr(hooks.signal, "signal", lambda *_: None)
    monkeypatch.setattr(hooks.signal, "setitimer", lambda _, seconds: timers.append(seconds), raising=False)
    monkeypatch.setattr(hooks.signal, "SIGALRM", 14, raising=False)
    monkeypatch.setattr(hooks.signal, "ITIMER_REAL", 0, raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"test"}'))
    assert hooks.hook_main(["codex", "session-start"]) == 0
    assert timers == [3, 0]
    assert capsys.readouterr() == ("", "")


def test_hook_actor_evidence(paths):
    root, _ = paths
    state = root.parent / "custom-codex"
    state.mkdir()
    source = json.dumps({"subagent": {}})
    with closing(sqlite3.connect(state / "state_5.sqlite")) as db, db:
        db.execute("CREATE TABLE threads(id, source, originator)")
        db.execute("INSERT INTO threads VALUES ('test', ?, 'codex-tui')", (source,))
    for channel, fields in (("claude-code", {"turnOrigin": "human", "isSidechain": False}), ("codex", {})):
        run_hook(channel, "user-prompt-submit", {"session_id": "test", "prompt": "hello", **fields})
    assert ingest_once()["ingested"] == 2
    with closing(sqlite3.connect(root / "agent0.db")) as db:
        assert db.execute("SELECT actor, turn_origin, is_sidechain, thread_source FROM records ORDER BY agent").fetchall() == [
            ("user", "human", 0, None), ("orchestrator", None, None, source)]


@pytest.mark.parametrize("originator, source, actor", [
    ("Codex Desktop", "vscode", "user"),
    ("codex-tui", "cli", "unknown"),
    ("Codex Desktop", json.dumps({"subagent": {}}), "orchestrator"),
])
def test_hook_codex_desktop_actor(paths, monkeypatch, originator, source, actor):
    root, _ = paths
    state = root.parent / "custom-codex"
    state.mkdir()
    with closing(sqlite3.connect(state / "state_5.sqlite")) as db, db:
        db.execute("CREATE TABLE threads(id, source, originator)")
        db.execute("INSERT INTO threads VALUES ('test', ?, ?)", (source, originator))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"session_id": "test", "prompt": "hello"})))
    # Actor attribution can be tested independently of the hook's wall-clock deadline.
    assert hooks._run_hook(["codex", "user-prompt-submit"], set_alarm=False) == 0
    assert ingest_once()["ingested"] == 1
    with closing(sqlite3.connect(root / "agent0.db")) as db:
        assert db.execute("SELECT actor, originator FROM records").fetchone() == (actor, originator)
