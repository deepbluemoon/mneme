"""The record command and the shared capture boundary."""
import argparse
import json
import os
import re
import subprocess
import sys

from . import inbox
from .cli import child_command
from .envelope import MAX_LINE, UUID7, json_object, make_envelope, session_id, uuid7, validate
from .redact import redact_envelope
from .store import record_metadata


ORCHESTRATOR_MARKER = re.compile(r"\[mneme:orchestrator (" + UUID7.pattern + r")\]")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default error can include a prompt passed as an argument.
        raise ValueError("invalid arguments")


def capture_disabled() -> bool:
    return os.environ.get("MNEME_CAPTURE") == "off"


def capture_skipped(envelope: dict) -> bool:
    return (capture_disabled() or envelope["content"].startswith("#nomneme")
            or (envelope.get("meta_json", {}).get("via") == "transcript"
                and ORCHESTRATOR_MARKER.match(envelope["content"]) is not None)
            or envelope["session_id"] in os.environ.get("MNEME_EXCLUDED_SESSIONS", "").splitlines())


def record(envelope: dict) -> str:
    envelope = prepare_record(envelope)
    return "skipped" if envelope is None else inbox.append(envelope)


def prepare_record(envelope: dict) -> dict | None:
    if capture_skipped(envelope):
        return None
    return validate(redact_envelope(validate(envelope)))


def request_ingest() -> None:
    if os.environ.get("MNEME_LIVE_INGEST") != "off":
        subprocess.Popen(child_command("mneme.cli", "ingest", "--once"),
                         start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _record_session(args) -> str:
    if args.session is not None:
        return args.session
    if args.actor == "orchestrator":
        claude = os.getenv("CLAUDE_CODE_SESSION_ID", "").strip()
        codex = os.getenv("CODEX_THREAD_ID", "").strip()
        # Nested agents may inherit both IDs. Neither identifies the sender reliably then.
        if claude and not codex:
            return session_id("cc:", claude)
        if codex and not claude:
            return session_id("codex:", codex)
    return uuid7()


def _input(args) -> dict:
    if args.content is None:
        if any(value is not None for value in (args.source, args.actor, args.session, args.meta)):
            raise ValueError("record flags require content")
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        raw = stream.read(MAX_LINE + 1)
        if len(raw if isinstance(raw, bytes) else raw.encode()) > MAX_LINE:
            raise ValueError("input exceeds size limit")
        return validate(json_object(raw))
    return make_envelope(args.content, source="cli" if args.source is None else args.source,
                         actor="user" if args.actor is None else args.actor,
                         session=_record_session(args),
                         meta=json_object(args.meta) if args.meta is not None else None)


def record_main(argv) -> int:
    parser = Parser(prog="mneme record")
    for flag in ("content", "source", "actor", "session", "meta"):
        parser.add_argument("--" + flag)
    parser.add_argument("--json", action="store_true")
    try:
        args = parser.parse_args(argv)
        if capture_disabled():
            print(json.dumps({"id": uuid7(), "status": "skipped"}))
            return 0
        envelope = _input(args)
        try:
            # Reject keys ingest would quarantine (D26). Hooks call record() directly and never hit this.
            record_metadata(envelope)
        except ValueError:
            print('{"error":{"code":"unknown_meta_key","retryable":false}}')
            return 1
        status = record(envelope)
    except (ValueError, RecursionError):
        print('{"error":{"code":"invalid_field","retryable":false}}')
        return 1
    except OSError:
        print('{"error":{"code":"inbox_unavailable","retryable":true}}')
        return 4
    print(json.dumps({"id": envelope["id"], "status": status}))
    return 3 if status == "queued" else 0
