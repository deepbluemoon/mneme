"""Read the local capture, writer, and snapshot status."""
import argparse
import json
import shlex
import sys
from datetime import UTC, datetime
from pathlib import Path

from .home import home, local_dir
from .language import resolve_language
from .lock import Lease
from .signals import claude_home, codex_home
from .store import LegacySchemaError, active_number, check_snapshot_schema


def claude_settings_path() -> Path:
    return claude_home() / "settings.json"


def mneme_plugin_enabled(settings) -> bool:
    plugins = settings.get("enabledPlugins") if isinstance(settings, dict) else None
    return isinstance(plugins, dict) and any(k.startswith("mneme@") and v is True for k, v in plugins.items())


def hook_settings_path(channel: str) -> Path:
    if channel == "codex":
        return codex_home() / "hooks.json"
    if channel == "cursor":
        return Path.home() / ".cursor/hooks.json"
    return claude_settings_path()


def hook_install_hint(channel: str, *, lang: str) -> str:
    command = f"mneme install {channel} --dry-run"
    path = hook_settings_path(channel)
    if lang == "ko":
        return f"{command}을 실행하고 출력을 {path}에 병합하세요."
    return f"Run {command} and merge the output into {path}."


def _capture_status(channel: str) -> str:
    config = hook_settings_path(channel)
    if channel == "codex":
        from .mcp_install import codex_plugin_enabled

        if codex_plugin_enabled(config.with_name("config.toml")):
            # Codex verifies trust against installed hook content at runtime.
            return "unknown"
    try:
        settings = json.loads(config.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "none"
    except (OSError, ValueError, RecursionError):
        return "unknown"
    if channel == "claude-code" and mneme_plugin_enabled(settings):
        return "active"
    if not isinstance(settings, dict) or not isinstance(hooks := settings.get("hooks", {}), dict):
        return "unknown"
    if channel == "cursor":
        hooks = {"beforeSubmitPrompt": hooks.get("beforeSubmitPrompt")}
    for groups in hooks.values():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            handlers = [group] if channel == "cursor" else group.get("hooks")
            if not isinstance(handlers, list):
                continue
            for handler in handlers:
                command = handler.get("command") if isinstance(handler, dict) else None
                if not isinstance(command, str):
                    continue
                try:
                    args = shlex.split(command)
                except ValueError:
                    continue
                if args and Path(args[0]).name in ("mneme", "mneme.exe") and args[1:3] == ["hook", channel]:
                    # shortcut: inspect installation, check runtime trust when Codex exposes it.
                    return "active"
    return "none"


def _read_lease(path: Path) -> Lease | None:
    try:
        lease = Lease(**json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError, RecursionError):
        return None
    if isinstance(lease.device_id, str) and lease.device_id and type(lease.epoch) is int and lease.epoch >= 0:
        return lease
    return None


def _count(directory: Path) -> int:
    try:
        return sum(path.is_file() for path in directory.glob("*.json"))
    except OSError:
        return 0


def _compact_status(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def read_status() -> dict:
    root, local = home(), local_dir()

    # Calling device_id() would register an installation during a diagnostic.
    try:
        ident = (local / "device_id").read_text(encoding="ascii").strip() or None
    except (OSError, UnicodeError):
        ident = None
    snapshot_at = None
    try:
        number = active_number(root)
        if number is not None:
            mtime = (root / f"agent{number}.db").stat().st_mtime
            snapshot_at = datetime.fromtimestamp(mtime, UTC).isoformat(
                timespec="milliseconds"
            ).replace("+00:00", "Z")
    except (OSError, ValueError, OverflowError):
        number = None
    filename = f"agent{number if number is not None else 0}.db"
    for path in (root / filename, local / filename):
        if path.is_file() and not path.is_symlink():
            check_snapshot_schema(path)
    extra = {}
    if number is not None and (local / filename).is_file():
        from . import compact
        with compact._read_only(local, number) as db:
            extra.update(compact.resummary_hint(db, root, number))
    if result := _compact_status(local / "resummary-status.json"):
        extra["resummary"] = result
    lease = _read_lease(root / f"agent{number if number is not None else 0}.db.lock")
    return {
        **extra,
        "device_id": ident,
        "writer": lease.device_id if lease else None,
        "epoch": lease.epoch if lease else None,
        "active_db": number,
        "snapshot_at": snapshot_at,
        "queue": _count(local / "queue"),
        "quarantined": _count(local / "quarantine"),
        "compact": _compact_status(local / "compact-status.json"),  # T022: 마지막 compact 결과
        "capture": {channel: _capture_status(channel) for channel in ("claude-code", "codex", "cursor")},
    }


def status_main(argv) -> int:
    parser = argparse.ArgumentParser(prog="mneme status")
    parser.add_argument("--json", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit:
        return 0
    try:
        status = read_status()
    except LegacySchemaError as error:
        print(f"mneme status: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(status))
    else:
        ko = resolve_language() == "ko"
        device, writer, epoch = ("기기", "쓰기 담당", "에포크") if ko else ("Device", "Writer", "Epoch")
        print(f"{device} {status['device_id'] or '-'}  {writer} {status['writer'] or '-'}"
              f"  {epoch} {status['epoch'] if status['epoch'] is not None else '-'}")
        snapshot = "-" if status["active_db"] is None else f"agent{status['active_db']}.db"
        snapshot_label, updated = ("스냅샷", "갱신") if ko else ("Snapshot", "Updated")
        queued, quarantined = ("대기", "격리") if ko else ("Queued", "Quarantined")
        print(f"{snapshot_label} {snapshot}  {updated} {status['snapshot_at'] or '-'}")
        print(f"{queued} {status['queue']}  {quarantined} {status['quarantined']}")
        if "resummarize_hint" in status:
            print(status["resummarize_hint"])
        if "resummary" in status:
            print("Resummary  " + json.dumps(status["resummary"], ensure_ascii=False))
        compact = status["compact"]
        if compact:
            compact_label = "압축" if ko else "Compact"
            if compact.get("held"):  # 보류 사유와 다음 시도 조건을 한 줄로
                held, next_try, at = ("보류", "재시도", "기록 시각") if ko else ("held", "next", "at")
                print(f"{compact_label}  {held} {compact['held']}  {next_try} {compact.get('next_try') or '-'}"
                      f"  {at} {compact.get('at') or '-'}")
            else:
                print(f"{compact_label}  " + json.dumps(compact, ensure_ascii=False))
        capture = "수집" if ko else "Capture"
        states = {"active": "활성", "none": "없음", "unknown": "미상"} if ko else {}
        print(f"{capture}  " + "  ".join(f"{name} {states.get(value, value)}"
                                        for name, value in status["capture"].items()))
    return 0
