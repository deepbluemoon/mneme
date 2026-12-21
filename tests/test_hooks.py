import io
import json
import os
import runpy
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
from contextlib import ExitStack, closing, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from mneme import hooks, inbox, lock
from mneme.device import local_lock
from mneme.envelope import make_envelope
from mneme.ingest import ingest_once


@pytest.fixture
def paths(tmp_path, monkeypatch):
    home, local = tmp_path / "home", tmp_path / "local"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "custom-codex"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("MNEME_HOME", str(home))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.setenv("MNEME_LANG", "ko")
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    monkeypatch.delenv("MNEME_IMPORT_HISTORY", raising=False)
    monkeypatch.setenv("MNEME_LIVE_INGEST", "off")
    return home, local


def run_hook(channel, event, payload):
    argv = [channel, event]
    stdout, stderr = io.StringIO(), io.StringIO()
    with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), redirect_stdout(stdout), redirect_stderr(stderr):
        status = hooks._run_hook(argv, set_alarm=False)
    return subprocess.CompletedProcess(argv, status, stdout.getvalue(), stderr.getvalue())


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


def test_plugin_compacts_after_ingest_failure(paths, monkeypatch):
    from mneme import cli

    calls = []

    def fake_main(args):
        calls.append(args)
        return int(args[0] == "ingest")

    plugin = Path(__file__).resolve().parents[1] / "mneme_plugin.py"
    monkeypatch.setattr(cli, "main", fake_main)
    monkeypatch.setattr(sys, "argv", [str(plugin), "maintenance"])
    monkeypatch.setattr(sys, "path", sys.path.copy())
    runpy.run_path(str(plugin), run_name="__main__")
    assert calls == [["import", "--all", "--incremental"], ["ingest", "--once"], ["compact", "--auto"]]


@pytest.mark.parametrize("shell", ["sh", "powershell"])
def test_bundled_capture_hooks_do_not_block_when_uv_fails(tmp_path, monkeypatch, shell):
    executable = shutil.which(shell) or (shutil.which("pwsh") if shell == "powershell" else None)
    if executable is None or (shell == "sh" and os.name == "nt"):
        pytest.skip(f"{shell} hook shell unavailable")
    if os.name == "nt":
        (tmp_path / "uv.cmd").write_text("@echo off\necho fake uv error 1>&2\nexit /b 2\n", encoding="utf-8")
    else:
        uv = tmp_path / "uv"
        uv.write_text("#!/bin/sh\necho fake uv error >&2\nexit 2\n", encoding="utf-8")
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
    row = json.loads(next(paths[0].rglob("*.jsonl")).read_text(encoding="utf-8"))
    assert (row["actor"], row["session_id"], row["content"]) == ("unknown", prefix + "test", "hello")
    assert (row["meta_json"]["cwd"], row["meta_json"]["project"]) == (cwd, "demo")


@pytest.mark.parametrize(("channel", "prompt", "fields"), [
    ("claude-code", "  <task-notification>Done</task-notification>", {"turnOrigin": "human"}),
    ("claude-code", "<system-reminder>Reminder</system-reminder>", {}),
    ("claude-code", '<agent-message from="reviewer">Done</agent-message>', {}),
    ("codex", "<environment_context>Context</environment_context>", {}),
    ("codex", "\n# AGENTS.md\nRules", {}),
    ("codex", "# Overview\n\nGenerate 0 to 3 hyperpersonalized examples", {}),
    ("codex", "You are an expert at upholding safety and compliance standards for Codex ambient suggestions. Fake.",
     {"originator": "Codex Desktop", "source": "vscode"}),
    ("claude-code", "This session is being continued from a previous conversation. Fake.", {"turnOrigin": "human"}),
    ("codex", " This session is being continued from a previous conversation. Fake.", {}),
])
def test_user_prompt_drops_injected_messages(paths, channel, prompt, fields):
    result = run_hook(channel, "user-prompt-submit", {"session_id": "test", "prompt": prompt, **fields})
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not list(paths[0].rglob("*.jsonl"))


@pytest.mark.parametrize("channel", ["claude-code", "codex"])
def test_user_prompt_mentioning_injected_text_mid_prompt_is_kept(paths, channel):
    prompt = "why does 'This session is being continued from a previous conversation' or <system-reminder> leak?"
    result = run_hook(channel, "user-prompt-submit", {"session_id": "test", "prompt": prompt})
    assert result.returncode == 0
    assert json.loads(next(paths[0].rglob("*.jsonl")).read_text(encoding="utf-8"))["content"] == prompt


@pytest.mark.parametrize("fields", [{}, {"cwd": ""}])
def test_user_prompt_without_cwd_omits_project_metadata(paths, fields):
    result = run_hook("claude-code", "user-prompt-submit", {
        "session_id": "test", "prompt": "hello", **fields,
    })
    assert result.returncode == 0
    row = json.loads(next(paths[0].rglob("*.jsonl")).read_text(encoding="utf-8"))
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
    row = json.loads(next(paths[0].rglob("*.jsonl")).read_text(encoding="utf-8"))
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
    if status == "skipped":
        monkeypatch.setenv("MNEME_EXCLUDED_SESSIONS", f"{hooks.CHANNELS[channel]}test")
    monkeypatch.setattr(inbox, "flush", lambda *_, **__: status)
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
    for notice in (HISTORY_NOTICE["ko"], ""):
        result = run_hook(channel, "session-start", {"session_id": "test"})
        assert (result.returncode, result.stdout, result.stderr) == (
            0, notice + "전체 Core: mneme context --profile cloud\n", "",
        )
    config = json.loads((paths[1] / "setup.json").read_text(encoding="utf-8"))
    assert config["via"] == "install" and "history_notice" not in config


@pytest.mark.parametrize("channel", ["claude-code", "codex"])
@pytest.mark.parametrize("source", ["compact", "startup", "clear", "resume", None])
def test_session_start_omits_full_core_hint_after_compact(paths, channel, source):
    run_hook(channel, "session-start", {"session_id": "test"})  # consume the one-time history notice
    payload = {"session_id": "test"} if source is None else {"session_id": "test", "source": source}
    result = run_hook(channel, "session-start", payload)
    hint = "" if source == "compact" else "전체 Core: mneme context --profile cloud\n"
    assert (result.returncode, result.stdout, result.stderr) == (0, hint, "")


@pytest.mark.parametrize("separator", [" ", "\n", "\r\n"])
def test_received_orchestrator_marker_is_not_recorded(paths, separator):
    result = run_hook("codex", "user-prompt-submit", {
        "session_id": "test", "prompt": "[mneme:orchestrator 019b76da-a800-7001-8000-000000000001]" + separator + "Review design"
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
    assert json.loads((local / "setup.json").read_text(encoding="utf-8"))["history_notice"] is True

    published.write_bytes(original)
    for notice in (HISTORY_NOTICE["ko"], ""):
        result = run_hook(channel, "session-start", {"session_id": "test"})
        assert (result.returncode, result.stdout, result.stderr) == (
            0, notice + "전체 Core: mneme context --profile cloud\n", "",
        )
    assert "history_notice" not in json.loads((local / "setup.json").read_text(encoding="utf-8"))


def test_hook_handles_exception_without_output(paths, monkeypatch, capsys):
    def fail(_):
        raise RuntimeError("raw private input")
    monkeypatch.setattr(hooks, "prepare_record", fail)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"test","prompt":"hello"}'))
    assert hooks._run_hook(["codex", "user-prompt-submit"], set_alarm=False) == 0
    assert capsys.readouterr() == ("", "")
    info = json.loads((paths[1] / "logs" / "hook.log").read_text(encoding="utf-8"))
    assert info == {"id": None, "event": "user-prompt-submit", "code": "hook_failed"}


def test_busy_inbox_keeps_hook_in_queue_until_next_capture(paths):
    home, local = paths
    argv = [sys.executable, "-m", "mneme.cli", "hook", "claude-code", "user-prompt-submit"]
    # The child exits before the lock is released, regardless of scheduling.
    with local_lock(local / "inbox.lock"):
        result = subprocess.run(argv, input='{"session_id":"test","prompt":"first"}',
                                capture_output=True, text=True, timeout=10)
        assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
        queued, = (local / "queue").glob("*.json")
        saved = json.loads(queued.read_bytes())
        assert saved["content"] == "first"
        assert not list(home.rglob("*.jsonl"))

    assert run_hook("claude-code", "user-prompt-submit", {"session_id": "test", "prompt": "next"}).returncode == 0
    assert not list((local / "queue").glob("*.json"))
    output, = home.rglob("*.jsonl")
    first, second = map(json.loads, output.read_bytes().splitlines())
    assert first == saved
    assert second["content"] == "next"


def test_hook_retries_inbox_lock_before_leaving_record_queued(paths, monkeypatch):
    home, local = paths
    with ExitStack() as held:
        held.enter_context(local_lock(local / "inbox.lock"))
        monkeypatch.setattr(lock, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: held.close()))
        assert run_hook("claude-code", "user-prompt-submit", {"session_id": "test", "prompt": "hello"}).returncode == 0

    assert not list((local / "queue").glob("*.json"))
    output, = home.rglob("*.jsonl")
    assert json.loads(output.read_bytes())["content"] == "hello"


def test_drain_worker_validates_id_retries_queue_and_removes_stale_temp(paths):
    home, local = paths
    envelope = make_envelope("fake prompt", source="cli", actor="user", session="test")
    pending = inbox.enqueue(envelope)
    with tempfile.NamedTemporaryFile(dir=pending.parent, delete=False) as file:
        stale = Path(file.name)
        file.write(b"interrupted write")
    old = time.time() - 7200
    os.utime(stale, (old, old))
    fresh = pending.parent / "tmpfresh"
    fresh.write_bytes(b"in-progress write")
    argv = [sys.executable, "-m", "mneme.hooks", "drain"]

    invalid = pending.stem[:14] + "4" + pending.stem[15:]
    assert subprocess.run([*argv, invalid], timeout=10).returncode == 1
    assert pending.exists() and stale.exists()
    assert not list(home.rglob("*.jsonl"))

    with local_lock(local / "inbox.lock"):
        assert subprocess.run([*argv, pending.stem], timeout=10).returncode == 3
        assert pending.exists()

    assert subprocess.run([*argv, pending.stem], timeout=10).returncode == 0
    assert not pending.exists() and not stale.exists()
    assert fresh.read_bytes() == b"in-progress write"
    output, = home.rglob("*.jsonl")
    assert json.loads(output.read_bytes()) == envelope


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
        config.write_text("existing configuration", encoding="utf-8")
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


@pytest.mark.parametrize("worker", [False, True])
def test_hook_drain_deadline_starts_after_queue_save(paths, monkeypatch, capsys, worker):
    home, local = paths
    atomic_write = inbox.atomic_write
    alarms = []

    def slow_queue(path, line):
        if (alarms[-1] if alarms else 0) != 0:
            hooks._timed_out()
        atomic_write(path, line)

    def slow_append(_, line):
        queued, = (local / "queue").glob("*.json")
        assert queued.read_bytes() == line
        assert alarms == [3, 0, 1]
        hooks._timed_out()

    def slow_worker(command, *, timeout, **_):
        if command[-3] == "prepare":
            assert timeout == 3
            with redirect_stdout(io.StringIO()) as stdout:
                assert hooks.hook_worker(command[-3:]) == 0
            return subprocess.CompletedProcess(command, 0, stdout.getvalue().encode())
        queued, = (local / "queue").glob("*.json")
        assert command[-2:] == ["drain", queued.stem]
        assert timeout == 1
        raise subprocess.TimeoutExpired(command, timeout)

    with monkeypatch.context() as patch:
        patch.setattr(inbox, "atomic_write", slow_queue)
        patch.setattr(inbox, "_append", slow_append)
        patch.setattr(hooks.signal, "signal", lambda *_: None)
        patch.setattr(hooks.signal, "setitimer", lambda _, seconds: alarms.append(seconds), raising=False)
        patch.setattr(hooks.signal, "SIGALRM", 14, raising=False)
        patch.setattr(hooks.signal, "ITIMER_REAL", 0, raising=False)
        if worker:
            patch.setattr(hooks.subprocess, "run", slow_worker)
        patch.setattr(sys, "stdin", io.StringIO('{"session_id":"test","prompt":"private prompt"}'))
        assert hooks._run_hook(["codex", "user-prompt-submit"], set_alarm=not worker, use_workers=worker) == 0
    assert alarms == ([] if worker else [3, 0, 1, 0])
    assert capsys.readouterr() == ("", "")
    queued, = (local / "queue").glob("*.json")
    info = json.loads((local / "logs" / "hook.log").read_text(encoding="utf-8"))
    assert info == {"id": queued.stem, "event": "user-prompt-submit", "code": "deadline"}
    assert not list(home.rglob("*.jsonl"))
    assert run_hook("codex", "user-prompt-submit", {"session_id": "test", "prompt": "next"}).returncode == 0
    assert not queued.exists()
    contents = [json.loads(line)["content"] for line in next(home.rglob("*.jsonl")).read_bytes().splitlines()]
    assert contents == ["private prompt", "next"]


@pytest.mark.parametrize("stage", ["_adapt", "prepare_record", "worker"])
def test_hook_preparation_deadline_is_logged(paths, monkeypatch, capsys, stage):
    @contextmanager
    def alarm(seconds):
        assert seconds == 3
        yield

    def slow_preparation(*_):
        hooks._timed_out()

    def slow_worker(command, *, timeout, **_):
        assert command[-3:] == ["prepare", "claude-code", "user-prompt-submit"]
        assert timeout == 3
        raise subprocess.TimeoutExpired(command, timeout)

    worker = stage == "worker"
    if worker:
        monkeypatch.setattr(hooks.subprocess, "run", slow_worker)
    else:
        monkeypatch.setattr(hooks, stage, slow_preparation)
        monkeypatch.setattr(hooks, "_alarm", alarm)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"test","prompt":"private prompt"}'))

    assert hooks._run_hook(["claude-code", "user-prompt-submit"], set_alarm=not worker, use_workers=worker) == 0
    assert capsys.readouterr() == ("", "")
    home, local = paths
    assert not (local / "queue").exists()
    assert not home.exists()
    info = json.loads((local / "logs" / "hook.log").read_text(encoding="utf-8"))
    assert info == {"id": None, "event": "user-prompt-submit", "code": "deadline"}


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
