"""Claude Code, Codex and Cursor hook adapters (05)."""
import io
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout

from .capture import Parser, capture_disabled, record, request_ingest
from .cli import child_command
from .envelope import UUID7, json_object, make_envelope, session_id
from .home import local_dir
from .injected import PREFIXES
from .project import project_metadata
from .signals import codex_home, signals, threads

CHANNELS = {"claude-code": "cc:", "codex": "codex:", "cursor": "cursor:"}
EVENTS = {
    "session-start": "SessionStart",
    "user-prompt-submit": "UserPromptSubmit",
    "pre-tool-use": "PreToolUse",
}
_ORCHESTRATOR = re.compile(r"\[mneme:orchestrator (" + UUID7.pattern + r")\]")
_SLASH_COMMANDS = {"/clear", "/compact", "/hooks", "/help", "/status", "/exit"}
DEADLINE = {"session-start": 3, "user-prompt-submit": 1, "pre-tool-use": 1}
SESSION_MAINTENANCE = (
    'if [ "${MNEME_CAPTURE:-}" != off ]; then '
    'mneme import --all --incremental; mneme ingest --once; mneme compact --auto; fi'
)


class HookDeadline(Exception):
    pass


def _log(event: str | None, code: str, ident: str | None = None) -> None:
    path = local_dir() / "logs" / "hook.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"id": ident, "event": event, "code": code}).encode() + b"\n"
        fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        pass


def _adapt(args, state: dict) -> None:
    stream = getattr(sys.stdin, "buffer", sys.stdin)
    raw = stream.read(524289)
    if len(raw) > 524288:
        raise ValueError("oversize hook input")
    payload = json_object(raw)
    if args.channel == "cursor" and args.event != "user-prompt-submit":
        return
    if args.event == "session-start":
        try:
            from .loader import _tokens, _utf16_units, context_main
        except ModuleNotFoundError as exc:
            if exc.name == "mneme.loader":
                return
            raise

        from .setup import session_history_notice, write_session_context

        claude = args.channel == "claude-code"
        fmt = "hook-claude" if claude else "hook-codex"
        notice = session_history_notice()
        options = ["--format", fmt]
        if notice:
            options.extend(("--max-chars", str(10_000 - _utf16_units(notice))) if claude
                           else ("--budget-tokens", str(2_500 - _tokens(notice))))
        output = io.StringIO()
        with redirect_stdout(output):
            status = context_main(options)
        if status == 0:
            write_session_context(output.getvalue(), notice=notice)
        else:
            _log(args.event, "context_failed")
        return

    value = payload["conversation_id" if args.channel == "cursor" else "session_id"]
    if not isinstance(value, str) or not value.strip():
        return
    if args.channel == "codex":
        try:
            thread = threads(codex_home(), value).get(value, {})
            payload = {**thread, **payload}
            if "source" in thread:
                payload["source"] = thread["source"]
        except sqlite3.Error:
            _log(args.event, "state_db_unavailable")
    cwd = payload.get("cwd")
    if args.channel == "cursor":
        actor, agent = "unknown", {"name": "cursor"}
        roots = payload.get("workspace_roots")
        if not cwd and isinstance(roots, list) and len(roots) == 1:
            cwd = roots[0]
    else:
        actor, agent = signals(args.channel, payload)
    if args.event == "pre-tool-use":
        if args.channel != "claude-code" or payload.get("tool_name") not in ("Agent", "Task"):
            return
        prompt = payload["tool_input"]["prompt"]
        actor = "orchestrator"
        target = payload["tool_input"].get("subagent_type")
        if isinstance(target, str):
            agent["target"] = target
    elif actor is None:
        return
    else:
        prompt = payload["prompt"]

    if not isinstance(prompt, str) or not prompt.strip() or prompt.strip() in _SLASH_COMMANDS:
        return
    if args.event == "user-prompt-submit" and prompt.lstrip().startswith(PREFIXES[CHANNELS[args.channel]]):
        return
    if prompt.startswith("#nomneme") or _ORCHESTRATOR.fullmatch(prompt.split("\n", 1)[0].rstrip("\r")):
        return
    keys = ("permission_mode", "agent_type") if args.channel == "claude-code" else ()
    agent.update({key: payload[key] for key in keys if isinstance(payload.get(key), str)})
    envelope = make_envelope(prompt, source=args.source, actor=actor,
                             session=session_id(CHANNELS[args.channel], value),
                             meta={"version": 1, "agent": agent, **project_metadata(cwd)})
    state["id"] = envelope["id"]
    status = record(envelope)
    if status == "queued":
        _log(args.event, "inbox_queued", envelope["id"])
    elif status == "accepted":
        request_ingest()


def _timed_out(*_):
    raise HookDeadline


def _run_hook(argv, *, set_alarm: bool) -> int:
    event = _event(argv)
    state = {}
    try:
        with redirect_stderr(io.StringIO()):
            parser = Parser(prog="mneme hook", add_help=False)
            parser.add_argument("channel", choices=CHANNELS)
            parser.add_argument("event", choices=EVENTS)
            parser.add_argument("--source", choices=("cli", "app"), default="cli")
            args = parser.parse_args(argv)
            if set_alarm:
                previous = signal.signal(signal.SIGALRM, _timed_out)
                signal.setitimer(signal.ITIMER_REAL, DEADLINE[args.event])
                try:
                    _adapt(args, state)
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
                    signal.signal(signal.SIGALRM, previous)
            else:
                _adapt(args, state)
    except HookDeadline:
        _log(event, "deadline", state.get("id"))
    except (ValueError, KeyError, RecursionError, SystemExit):
        _log(event, "invalid_input", state.get("id"))
    except Exception:
        # Capture errors can contain raw input or a sensitive path.
        _log(event, "hook_failed", state.get("id"))
    return 0


def _event(argv) -> str | None:
    return argv[1] if len(argv) > 1 and argv[1] in EVENTS else None


def hook_main(argv) -> int:
    if argv[:2] == ["cursor", "user-prompt-submit"]:
        print('{"continue":true}')
    if capture_disabled():
        return 0
    if hasattr(signal, "setitimer"):
        return _run_hook(argv, set_alarm=True)
    event = _event(argv)
    try:
        # Windows has no SIGALRM. Run the adapter with the same deadline.
        subprocess.run(child_command("mneme.hooks", *argv),
                       timeout=DEADLINE.get(event, 1), stderr=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired:
        _log(event, "deadline")
    except OSError:
        _log(event, "hook_failed")
    return 0


def install_main(argv) -> int:
    parser = Parser(prog="mneme install")
    parser.add_argument("channel", choices=(*CHANNELS, "mcp"))
    parser.add_argument("--source", choices=("cli", "app"))
    parser.add_argument("--dry-run", action="store_true")
    try:
        args = parser.parse_args(argv)
    except ValueError:
        return 1
    if args.channel == "mcp":
        from . import mcp_install

        if args.dry_run:
            return mcp_install.preview()
        results = mcp_install.register(yes=False, stream=sys.stdout)
        return int(any(item["status"] in ("failed", "conflict") for item in results.values()))
    if not args.dry_run:
        print("mneme install requires --dry-run")
        return 1
    if args.channel == "cursor":
        source = args.source or "app"
        hooks = {"beforeSubmitPrompt": [{
            "command": f"mneme hook cursor user-prompt-submit --source {source}",
            "timeout": 5,
            "failClosed": False,
        }]}
        print(json.dumps({"version": 1, "hooks": hooks}, indent=2))
        return 0
    hooks = {}
    for event, name in EVENTS.items():
        if event == "pre-tool-use" and args.channel != "claude-code":
            continue
        handler = {"type": "command", "timeout": 10 if event == "session-start" else 5,
                   "command": f"mneme hook {args.channel} {event} --source {args.source or 'cli'}"}
        if event == "session-start":
            handler["command"] = (
                f"( {SESSION_MAINTENANCE} ) </dev/null >/dev/null 2>&1 & {handler['command']}"
            )
        group = {"hooks": [handler]}
        if args.channel == "claude-code":
            handler["onFailure"] = "continue"
        # Codex has no onFailure field. The adapter exits 0 on failures
        # and does not emit any blocking decision.
        if event == "pre-tool-use":
            group["matcher"] = "Agent|Task"
        hooks[name] = [group]
    print(json.dumps({"hooks": hooks}, indent=2))
    return 0


if __name__ == "__main__":
    from .cli import utf8_stdio

    utf8_stdio()  # Windows runs hooks in this child process (no SIGALRM)
    sys.exit(_run_hook(sys.argv[1:], set_alarm=False))
