"""First-run discovery, consent and bulk history import."""
import argparse
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import ExitStack

from .adapters import ADAPTERS
from .capture import capture_disabled
from .cli import child_command
from .envelope import utc_now
from .home import local_dir
from .importer import warn_unrecognized
from .ingest import ingest_pending
from .language import SUMMARY_HEADINGS, ensure_language, read_settings, resolve_language
from .lock import local_lock_busy, wait_local_lock, write_json
from .mcp_install import register

HISTORY_NOTICE = {
    "en": ("mneme imports past history automatically. "
           "To turn it off, use MNEME_IMPORT_HISTORY=off or mneme setup.\n"),
    "ko": ("mneme가 과거 기록을 자동으로 가져옵니다. "
           "끄려면 MNEME_IMPORT_HISTORY=off 또는 mneme setup을 사용하세요.\n"),
}


def _save_decision(path, consent, skips, *, interactive, lang):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wait_local_lock(path.with_suffix(".lock"), timeout=5):
        current = read_settings(path)
        ensure_language(current, explicit=lang)
        if consent:
            current.update(consented_at=utc_now(), declined=False,
                           skip=sorted(set(current["skip"]).union(skips)))
        elif interactive or "declined" not in current:
            current.update(consented_at=None, declined=True)
        if consent or interactive:
            current.pop("history_notice", None)
            current.pop("via", None)
        write_json(path, current)
        return set(current["skip"])


def _history_config(*, timeout=5):
    path = local_dir() / "setup.json"
    with wait_local_lock(path.with_suffix(".lock"), timeout=timeout):
        config = read_settings(path)
        disabled = os.environ.get("MNEME_IMPORT_HISTORY") == "off"
        changed = "declined" not in config or (disabled and config.get("declined") is not True)
        if changed:
            config.update(consented_at=None if disabled else utc_now(), declined=disabled, via="install")
            if disabled:
                config.pop("history_notice", None)
            else:
                config["history_notice"] = True
        if ensure_language(config) or changed:
            write_json(path, config)
        return config


def session_history_notice() -> str:
    if capture_disabled():
        return ""
    try:
        config = _history_config(timeout=0.5)
    except (OSError, ValueError, RecursionError):
        return ""
    return HISTORY_NOTICE[resolve_language()] if config.get("history_notice") is True else ""


def write_session_context(text: str, *, notice: str) -> None:
    if notice:
        path = local_dir() / "setup.json"
        with ExitStack() as stack:
            try:
                stack.enter_context(wait_local_lock(path.with_suffix(".lock"), timeout=0.5))
                config = read_settings(path)
            except (OSError, ValueError, RecursionError):
                config = {}
            # Another session or an explicit setup decision may have cleared the notice.
            if config.pop("history_notice", None) is True:
                print(notice + text, end="", flush=True)
                write_json(path, config)
                return
    sys.stdout.write(text)


def _import_all(detected, skipped, *, dry_run=False):
    results = {}
    if capture_disabled():
        return results
    for adapter, detection in detected:
        if adapter.import_history is None or adapter.name in skipped or not detection.sources:
            continue
        stats = adapter.import_history(dry_run=dry_run)
        results[adapter.name] = stats
        warn_unrecognized(adapter.name, stats)
        stats.pop("recognized")
        stats.pop("unrecognized")
    return results


def incremental_main(*, dry_run=False):
    if capture_disabled():
        print("{}")
        return 0
    try:
        with ExitStack() as stack:
            if not dry_run:
                try:
                    stack.enter_context(wait_local_lock(local_dir() / "history-import.lock", timeout=0))
                except OSError as error:
                    if not local_lock_busy(error):
                        raise
                    print("{}")
                    return 0
            config = read_settings(local_dir() / "setup.json") if dry_run else _history_config()
            if (config.get("declined") is not False or not config.get("consented_at")
                    or os.environ.get("MNEME_IMPORT_HISTORY") == "off"):
                print("mneme import: 과거 기록 가져오기 꺼짐", file=sys.stderr)
                print("{}")
                return 0
            skipped = set(config["skip"])
            detected = (
                (adapter, adapter.detect())
                for adapter in ADAPTERS
                if adapter.import_history is not None and adapter.name not in skipped
            )
            results = _import_all(detected, skipped, dry_run=dry_run)
    except (OSError, ValueError, RecursionError) as error:
        print(f"mneme import: {type(error).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(results))
    return int(any(stats["errors"] for stats in results.values()))


def _show_scan(groups, stream):
    labels = {
        "importable": "가져올 수 있음",
        "unsupported": "찾았지만 미지원",
        "unavailable": "기록 없음·자동 불가",
    }
    for key, entries in groups.items():
        print(labels[key], file=stream)
        for entry in entries:
            count = f" (경로 약 {entry['sources']}개)" if entry["sources"] else ""
            note = f" — {entry['note']}" if "note" in entry else ""
            skip = " [건너뜀]" if entry["skipped"] else ""
            print(f"  {entry['name']}{count}{note}{skip}", file=stream)


def setup_main(argv):
    parser = argparse.ArgumentParser(prog="mneme setup")
    parser.add_argument("--yes", action="store_true", help="과거 기록 가져오기와 발견된 도구의 MCP 등록에 동의")
    parser.add_argument("--skip", action="append", default=[], choices=[adapter.name for adapter in ADAPTERS])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--lang", choices=SUMMARY_HEADINGS, help="language for Core and generated summaries")
    args = parser.parse_args(argv)

    path = local_dir() / "setup.json"
    groups = {"importable": [], "unsupported": [], "unavailable": []}
    result = {**groups, "consented": False, "imports": {}, "ingest": None}
    stream = sys.stderr if args.json else sys.stdout
    status = 0
    try:
        skipped = set(read_settings(path)["skip"]).union(args.skip)
        detected = [(adapter, adapter.detect()) for adapter in ADAPTERS]
        for adapter, detection in detected:
            group = "unavailable"
            if detection.sources:
                group = "importable" if adapter.import_history is not None else "unsupported"
            entry = {"name": adapter.name, "found": detection.found,
                     "sources": detection.sources, "live": adapter.live,
                     "skipped": adapter.name in skipped}
            if detection.note:
                entry["note"] = detection.note
            groups[group].append(entry)

        interactive = sys.stdin.isatty()
        if not args.json or (interactive and not args.yes):
            _show_scan(groups, stream)
        consent = args.yes
        if not args.yes and interactive:
            print("지원 도구의 과거 기록을 가져올까요? [y/N] ", end="", file=stream, flush=True)
            consent = sys.stdin.readline().strip().lower() in {"y", "yes"}
        history_disabled = os.environ.get("MNEME_IMPORT_HISTORY") == "off"
        if history_disabled:
            consent = False
        result["consented"] = consent
        skipped = _save_decision(path, consent, args.skip, interactive=interactive or history_disabled, lang=args.lang)
        result["mcp"] = register(yes=args.yes, stream=stream, skipped=skipped.union(args.skip),
                                 interactive=interactive)
        status = int(any(item["status"] in ("failed", "conflict") for item in result["mcp"].values()))
        if history_disabled:
            print("MNEME_IMPORT_HISTORY=off로 과거 기록을 건너뜁니다.", file=stream)
        elif not consent:
            print("가져오기와 MCP 등록에 모두 동의하면 mneme setup --yes를 실행하세요.", file=stream)
        elif capture_disabled():
            print("MNEME_CAPTURE=off로 가져오기를 건너뜁니다.", file=stream)
        else:
            with ExitStack() as stack:
                try:
                    stack.enter_context(wait_local_lock(local_dir() / "history-import.lock", timeout=5))
                except OSError as error:
                    if not local_lock_busy(error):
                        raise
                    print("과거 기록 가져오기가 진행 중입니다. 끝난 뒤 다시 실행하세요.", file=stream)
                else:
                    result["imports"] = _import_all(detected, skipped)
                    result["ingest"] = ingest_pending()
            if result["ingest"] is not None:
                if not result["ingest"].get("blocked") and os.environ.get("MNEME_COMPACT") != "off":
                    subprocess.Popen(child_command("mneme.cli", "compact", "--auto"),
                                     start_new_session=True, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                status |= int(any(stats["errors"] for stats in result["imports"].values()))
                if not args.json:
                    for name, stats in result["imports"].items():
                        print(f"{name} 추가 {stats['accepted']}건, 중복 {stats['duplicate']}건, 오류 {stats['errors']}건")
                    print(f"적재 {result['ingest']['ingested']}건")
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"mneme setup: {type(error).__name__}", file=sys.stderr)
        status = 1
    if args.json:
        print(json.dumps(result))
    return status
