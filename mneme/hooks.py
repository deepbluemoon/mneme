"""Claude Code, Codex and Cursor hook adapters (05)."""
import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout

from . import inbox
from .capture import ORCHESTRATOR_MARKER, Parser, capture_disabled, prepare_record, request_ingest
from .cli import child_command
from .envelope import UUID7, json_object, make_envelope, session_id
from .home import local_dir
from .injected import CODEX_INPUT_PREFIXES, PREFIXES
from .project import project_metadata
from .signals import codex_home, signals, threads

CHANNELS = {"claude-code": "cc:", "codex": "codex:", "cursor": "cursor:"}
EVENTS = {
    "session-start": "SessionStart",
    "user-prompt-submit": "UserPromptSubmit",
    "pre-tool-use": "PreToolUse",
}
_SLASH_COMMANDS = {"/clear", "/compact", "/hooks", "/help", "/status", "/exit"}
DEADLINE = {"session-start": 3, "user-prompt-submit": 1, "pre-tool-use": 1}
PREPARE_DEADLINE = 3
INBOX_LOCK_TIMEOUT = 0.8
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


def _adapt(args) -> dict | None:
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
        if payload.get("source") == "compact":
            options.append("--no-core-hint")  # after compaction keep abbreviated Core only
        if notice:
            options.extend(("--max-chars", str(10_000 - _utf16_units(notice))) if claude
                           else ("--budget-tokens", str(2_500 - _tokens(notice))))
        output = io.StringIO()
        current = payload.get("session_id")
        workspace = project_metadata(payload.get("cwd"))
        requesting_session = session_id(CHANNELS[args.channel], current) if (
            not workspace and isinstance(current, str) and current
        ) else None
        with redirect_stdout(output):
            status = context_main(options, project=workspace.get("project"), requesting_session=requesting_session)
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
            thread = threads(codex_home(), value, timeout=0.3).get(value, {})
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
    if args.event == "user-prompt-submit":
        prefixes = CODEX_INPUT_PREFIXES if args.channel == "codex" else PREFIXES[CHANNELS[args.channel]]
        if prompt.lstrip().startswith(prefixes):
            return
    if prompt.startswith("#nomneme") or ORCHESTRATOR_MARKER.match(prompt):
        return
    keys = ("permission_mode", "agent_type") if args.channel == "claude-code" else ()
    agent.update({key: payload[key] for key in keys if isinstance(payload.get(key), str)})
    return make_envelope(prompt, source=args.source, actor=actor,
                         session=session_id(CHANNELS[args.channel], value),
                         meta={"version": 1, "agent": agent, **project_metadata(cwd)})


def _timed_out(*_):
    raise HookDeadline


@contextmanager
def _alarm(seconds):
    previous = signal.signal(signal.SIGALRM, _timed_out)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _run_hook(argv, *, set_alarm: bool, use_workers: bool = False, prepare_only: bool = False) -> int:
    if capture_disabled():
        return 0
    event = _event(argv)
    ident = None
    try:
        with redirect_stderr(io.StringIO()):
            parser = Parser(prog="mneme hook", add_help=False)
            parser.add_argument("channel", choices=CHANNELS)
            parser.add_argument("event", choices=EVENTS)
            parser.add_argument("--source", choices=("cli", "app"), default="cli")
            args = parser.parse_args(argv)
            if args.event == "session-start":
                with _alarm(DEADLINE[args.event]) if set_alarm else nullcontext():
                    _adapt(args)
                return 0
            if use_workers:
                result = subprocess.run(child_command("mneme.hooks", "prepare", *argv),
                                        timeout=PREPARE_DEADLINE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, check=True)
                envelope = json_object(result.stdout) if result.stdout else None
            else:
                with _alarm(PREPARE_DEADLINE) if set_alarm else nullcontext():
                    envelope = _adapt(args)
                    if envelope is not None:
                        envelope = prepare_record(envelope)
            if envelope is None:
                return 0
            if prepare_only:
                print(json.dumps(envelope))
                return 0
            ident = envelope["id"]
            try:
                pending = inbox.enqueue(envelope)
            except OSError:
                _log(event, "queue_failed", ident)
                return 0
            if use_workers:
                result = subprocess.run(child_command("mneme.hooks", "drain", ident),
                                        timeout=DEADLINE[args.event], stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
                queued = result.returncode == 3
                if not queued:
                    result.check_returncode()
            else:
                with _alarm(DEADLINE[args.event]) if set_alarm else nullcontext():
                    queued = inbox.flush(pending, lock_timeout=INBOX_LOCK_TIMEOUT) == "queued"
            if queued:
                _log(event, "inbox_queued", ident)
            else:
                request_ingest()
    except (HookDeadline, subprocess.TimeoutExpired):
        _log(event, "deadline", ident)
    except (ValueError, KeyError, RecursionError, SystemExit):
        _log(event, "invalid_input", ident)
    except Exception:
        # Capture errors can contain raw input or a sensitive path.
        _log(event, "hook_failed", ident)
    return 0


def _event(argv) -> str | None:
    return argv[1] if len(argv) > 1 and argv[1] in EVENTS else None


def hook_main(argv) -> int:
    if argv[:2] == ["cursor", "user-prompt-submit"]:
        print('{"continue":true}')
    if hasattr(signal, "setitimer"):
        return _run_hook(argv, set_alarm=True)
    event = _event(argv)
    if event != "session-start":
        return _run_hook(argv, set_alarm=False, use_workers=True)
    if capture_disabled():
        return 0
    try:
        # Windows uses timed subprocesses in place of SIGALRM.
        subprocess.run(child_command("mneme.hooks", *argv),
                       timeout=DEADLINE[event], stderr=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired:
        _log(event, "deadline")
    except OSError:
        _log(event, "hook_failed")
    return 0


def hook_worker(argv) -> int:
    if argv[:1] == ["prepare"]:
        return _run_hook(argv[1:], set_alarm=False, prepare_only=True)
    if argv[:1] == ["drain"]:
        if len(argv) != 2 or UUID7.fullmatch(argv[1]) is None:
            return 1
        pending = local_dir() / "queue" / f"{argv[1]}.json"
        return 3 if inbox.flush(pending, lock_timeout=INBOX_LOCK_TIMEOUT) == "queued" else 0
    return _run_hook(argv, set_alarm=False)


def install_main(argv) -> int:
    parser = Parser(prog="mneme install")
    parser.add_argument("channel", choices=(*CHANNELS, "mcp"))
    parser.add_argument("--source", choices=("cli", "app"))
    parser.add_argument("--dry-run", action="store_true")
    try:
        args = parser.parse_args(argv)
    except ValueError:
        return 1
    from .language import resolve_language

    if args.channel == "mcp":
        from . import mcp_install

        if args.dry_run:
            return mcp_install.preview()
        results = mcp_install.register(yes=False, stream=sys.stdout, lang=resolve_language(persist=False))
        return int(any(item["status"] in ("failed", "conflict") for item in results.values()))
    if not args.dry_run:
        from .status import hook_install_hint

        lang = resolve_language(persist=False)
        print("mneme install에는 --dry-run이 필요합니다." if lang == "ko" else
              "mneme install requires --dry-run")
        print(hook_install_hint(args.channel, lang=lang))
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
    sys.exit(hook_worker(sys.argv[1:]))
