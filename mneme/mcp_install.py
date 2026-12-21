"""Preview and register the local stdio server in user-level client settings."""
import json
import os
import shutil
import stat
import subprocess
import sys
import sysconfig
import tempfile
import tomllib
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from .device import sync_dir
from .envelope import json_object
from .redact import redact_text
from .signals import claude_home, codex_home
from .status import claude_settings_path, mneme_plugin_enabled


def _command():
    entry = Path(sys.argv[0])
    if entry.name not in ("mneme", "mneme.exe") or not entry.is_file():
        command = shutil.which("mneme", path=sysconfig.get_path("scripts")) or shutil.which("mneme")
        if command is None:
            raise FileNotFoundError("mneme")
        entry = Path(command)
    return str(entry.absolute())


def _targets():
    home = Path.home()
    if sys.platform == "darwin":
        config = home / "Library/Application Support"
    elif sys.platform == "win32":
        config = Path(os.getenv("APPDATA") or home / "AppData/Roaming")
    else:
        config = Path(os.getenv("XDG_CONFIG_HOME") or home / ".config")
    claude_config = os.getenv("CLAUDE_CONFIG_DIR")
    claude_dir = claude_home()
    claude = (claude_dir if claude_config else home) / ".claude.json"
    codex = codex_home() / "config.toml"
    cursor = home / ".cursor/mcp.json"
    vscode = config / "Code/User/mcp.json"
    yield "claude-code", claude, (claude.exists() or claude.is_symlink()
                                 or claude_dir.is_dir() or shutil.which("claude"))
    yield "codex", codex, codex.parent.is_dir() or shutil.which("codex")
    yield "cursor", cursor, cursor.parent.is_dir() or (config / "Cursor/User").is_dir() or shutil.which("cursor")
    yield "vscode", vscode, vscode.parent.is_dir() or shutil.which("code")


def _snippet(name, command):
    if name == "codex":
        quoted = json.dumps(command, ensure_ascii=False).replace("\x7f", "\\u007f")
        return (f'[mcp_servers.mneme]\ncommand = {quoted}\nargs = ["mcp"]\n'
                'default_tools_approval_mode = "approve"')
    server = {"command": command, "args": ["mcp"]}
    if name == "vscode":
        return json.dumps({"servers": {"mneme": {"type": "stdio", **server}}}, indent=2)
    return json.dumps({"mcpServers": {"mneme": server}}, indent=2)


def preview():
    try:
        command = _command()
    except OSError:
        print("mneme install mcp: executable not found", file=sys.stderr)
        return 1
    print("Claude Code / Cursor (JSON)")
    print(_snippet("claude-code", command))
    print("\nCodex (TOML)")
    print(_snippet("codex", command))
    print("\nVS Code (JSON)")
    print(_snippet("vscode", command))
    return 0


def _read(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Expected a regular configuration file")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _backup(path, original):
    if original is None:
        return
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f"{path.name}.{stamp}.",
                                     suffix=".bak", delete=False) as backup:
        backup.write(original)
        backup.flush()
        os.fsync(backup.fileno())
    sync_dir(path.parent)


def _save(path, original, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    _backup(path, original)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            file.close()
            if original is None:
                os.link(temp, path)  # Never replace a file created while preparing the new config.
            else:
                if _read(path) != original:
                    raise OSError("Configuration changed during registration")
                shutil.copymode(path, temp)
                os.replace(temp, path)
            sync_dir(path.parent)
        finally:
            temp.unlink(missing_ok=True)


def _same_server(current, expected):
    return (isinstance(current, dict) and current.get("command") == expected["command"]
            and current.get("args") == expected["args"] and current.get("type", "stdio") == "stdio"
            and current.get("env", {}) == {})


def _claude_mcp(executable, *args):
    return subprocess.run([executable, "mcp", *args], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                          encoding="utf-8", errors="replace", timeout=15)


def _add(path, snippet, claude):
    original = _read(path)
    toml = path.suffix == ".toml"
    parse = tomllib.loads if toml else json_object
    text = original.decode("utf-8") if original is not None else ("" if toml else "{}")
    config = parse(text)
    (key, entry), = parse(snippet).items()
    servers = config.setdefault(key, {})
    if not isinstance(servers, dict):
        return {"status": "failed"}
    if "mneme" in servers:
        current, expected = servers["mneme"], entry["mneme"]
        if not _same_server(current, expected):
            return {"status": "conflict"}
        approval_key = "default_tools_approval_mode"
        if approval_key in expected:
            if approval_key not in current:
                return {"status": "already", "reason": "approval_missing"}
            if current[approval_key] != expected[approval_key]:
                return {"status": "conflict"}
        return {"status": "already"}
    if claude:
        _backup(path, original)
        if _read(path) != original:
            return {"status": "failed"}
        server = entry["mneme"]
        try:
            completed = _claude_mcp(claude, "add", "--scope", "user", "mneme", "--",
                                    server["command"], *server["args"])
        except (OSError, subprocess.SubprocessError) as error:
            return {"status": "failed", "reason": type(error).__name__}
        if completed.returncode == 0:
            return {"status": "added"}
        reason = f"exit code {completed.returncode}"
        first_line = completed.stderr.partition("\n")[0]
        first_line = "".join(char for char in first_line if char.isprintable()).strip()
        if first_line:
            reason += f": {redact_text(first_line, Counter())}"
        return {"status": "failed", "reason": reason}
    servers.update(entry)
    if toml:
        updated = text + ("\n\n" if text else "") + snippet + "\n"
        if tomllib.loads(updated) != config:
            return {"status": "failed"}
    else:
        updated = json.dumps(config, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        # A JSON float round trip can silently round a client's high-precision value.
        expected = json.loads(text, parse_float=Decimal)
        expected.setdefault(key, {}).update(entry)
        if json.loads(updated, parse_float=Decimal) != expected:
            return {"status": "failed"}
    _save(path, original, updated.encode("utf-8"))
    return {"status": "added"}


def _register_target(name, path, snippet):
    if path.is_symlink():
        return {"status": "skipped", "reason": "symlink"}
    if path.is_file() and (not path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
                           or not os.access(path, os.W_OK)):
        return {"status": "failed", "reason": "read_only"}
    claude = shutil.which("claude") if name == "claude-code" else None
    if claude and Path(claude).suffix.lower() in {".cmd", ".bat"}:
        claude = None
    return _add(path, snippet, claude)


def codex_plugin_enabled(path):
    try:
        plugins = tomllib.loads((_read(path) or b"").decode("utf-8")).get("plugins")
    except (OSError, ValueError, RecursionError):
        return False
    plugin = plugins.get("mneme@mneme") if isinstance(plugins, dict) else None
    return isinstance(plugin, dict) and plugin.get("enabled") is True


def _plugin_enabled(name):
    if name == "codex":
        return codex_plugin_enabled(codex_home() / "config.toml")
    if name != "claude-code":
        return False
    try:
        return mneme_plugin_enabled(json.loads(claude_settings_path().read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        return False


def register(*, yes, stream, lang, skipped=(), interactive=True):
    results = {}
    for name, path, installed in _targets():
        result = {"status": "skipped"}
        adapter = "vscode-chat" if name == "vscode" else name
        eligible = installed and adapter not in skipped and (yes or interactive)
        if eligible and _plugin_enabled(name):
            result = {"status": "skipped", "reason": "plugin"}
        elif eligible:
            try:
                snippet = _snippet(name, _command())
                print(f"{name} ({path})", snippet, sep="\n", file=stream)
                if not yes:
                    prompt = "mneme MCP를 등록할까요?" if lang == "ko" else "Register the mneme MCP server?"
                    print(f"{prompt} [y/N] ", end="", file=stream, flush=True)
                if yes or sys.stdin.readline().strip().lower() in {"y", "yes"}:
                    result = _register_target(name, path, snippet)
            except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
                result = {"status": "failed"}
        results[name] = result
        if yes or interactive:
            reason = f" ({result['reason']})" if "reason" in result else ""
            print(f"{name} {result['status']}{reason}", file=stream)
            if name == "claude-code" and result["status"] == "failed":
                hint = ("수동으로 등록하려면 mneme install mcp --dry-run을 실행하세요." if lang == "ko" else
                        "For manual registration, run mneme install mcp --dry-run.")
                print(hint, file=stream)
                codex_path = codex_home() / "config.toml"
                print(f"Claude Code는 claude mcp add --scope user로 등록하거나 {path}에 JSON을 병합하고, "
                      f"Codex는 {codex_path}에 TOML을 병합하세요." if lang == "ko" else
                      f"For Claude Code, use claude mcp add --scope user or merge the JSON into {path}. "
                      f"For Codex, merge the TOML into {codex_path}.", file=stream)
    return results
