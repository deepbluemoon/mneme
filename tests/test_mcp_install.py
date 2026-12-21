import io
import json
import os
import stat
import sys
import tomllib

import pytest

from mneme import mcp_install, setup
from mneme.cli import main


@pytest.fixture
def clients(tmp_path, monkeypatch):
    for key, folder in {
        "HOME": ".", "USERPROFILE": ".", "CODEX_HOME": ".codex", "GEMINI_HOME": ".gemini",
        "MNEME_HOME": "sync", "MNEME_LOCAL": "local", "APPDATA": "AppData/Roaming",
        "XDG_CONFIG_HOME": ".config",
    }.items():
        monkeypatch.setenv(key, str(tmp_path / folder))
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    command = tmp_path / "mneme"
    command.touch()
    monkeypatch.setattr(sys, "argv", [str(command)])
    return {name: path for name, path, _ in mcp_install._targets()}


def _answer(monkeypatch, text):
    stdin = io.StringIO(text)
    monkeypatch.setattr(stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stdin", stdin)


def test_setup_yes_does_not_read_noninteractive_stdin(clients, monkeypatch, capsys):
    class UnreadableStdin(io.StringIO):
        def read(self, *args, **kwargs):
            pytest.fail("setup must not read noninteractive stdin with --yes")

        readline = read

    monkeypatch.setattr(sys, "stdin", UnreadableStdin())
    monkeypatch.delenv("MNEME_IMPORT_HISTORY", raising=False)
    clients["codex"].parent.mkdir()
    assert main(["setup", "--yes", "--json"]) == 0
    result = capsys.readouterr()
    assert "[y/N]" not in result.err
    setup = json.loads(result.out)
    assert setup["consented"] and setup["mcp"]["codex"]["status"] == "added"


def test_setup_registers_mcp_before_history_import_fails(clients, monkeypatch, capsys):
    config = clients["codex"]
    config.parent.mkdir()
    monkeypatch.delenv("MNEME_IMPORT_HISTORY", raising=False)

    def fail_import(*args, **kwargs):
        assert "mneme" in tomllib.loads(config.read_text(encoding="utf-8"))["mcp_servers"]
        raise OSError("history unreadable")

    monkeypatch.setattr(setup, "_import_all", fail_import)
    assert main(["setup", "--yes", "--json"]) == 1
    result = capsys.readouterr()
    assert "mneme setup: OSError" in result.err
    assert json.loads(result.out)["mcp"]["codex"] == {"status": "added"}


def test_setup_registers_installed_clients_and_preserves_settings(clients, tmp_path, capsys):
    claude, codex, cursor, vscode = clients.values()
    original = {
        claude: b'{"theme":"dark","mcpServers":{"other":{"command":"first"}}}',
        codex: b'# keep this\r\n[mcp_servers.other]\r\ncommand = "first" # comment',
    }
    for path, data in original.items():
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
    cursor.parent.mkdir()
    vscode.parent.mkdir(parents=True)
    expected = {"command": str(tmp_path / "mneme"), "args": ["mcp"]}
    for status in ("added", "already"):
        assert main(["setup", "--yes", "--json"]) == 0
        output = capsys.readouterr()
        assert json.loads(output.out)["mcp"] == {name: {"status": status} for name in clients}
        assert "mcp_servers.mneme" in output.err and "first" not in output.err
        for path, data in original.items():
            backup, = path.parent.glob(path.name + ".*.bak")
            assert backup.read_bytes() == data
    settings = json.loads(claude.read_bytes())
    assert list(settings) == ["theme", "mcpServers"] and settings["theme"] == "dark"
    servers = {"other": {"command": "first"}, "mneme": expected}
    assert settings["mcpServers"] == servers
    assert codex.read_bytes().startswith(original[codex])
    assert tomllib.loads(codex.read_text(encoding="utf-8"))["mcp_servers"] == {
        **servers, "mneme": {**expected, "default_tools_approval_mode": "approve"},
    }
    assert json.loads(cursor.read_bytes()) == {"mcpServers": {"mneme": expected}}
    assert json.loads(vscode.read_bytes()) == {"servers": {"mneme": {"type": "stdio", **expected}}}


@pytest.mark.parametrize(("approval", "code", "expected"), [
    ("", 0, {"status": "already", "reason": "approval_missing"}),
    ('default_tools_approval_mode = "prompt"\n', 1, {"status": "conflict"}),
])
def test_preserves_existing_codex_approval(clients, tmp_path, capsys, approval, code, expected):
    path = clients["codex"]
    path.parent.mkdir()
    command = json.dumps(str(tmp_path / "mneme"))
    original = f'[mcp_servers.mneme]\ncommand = {command}\nargs = ["mcp"]\n{approval}'.encode()
    path.write_bytes(original)
    assert main(["setup", "--yes", "--json"]) == code
    assert json.loads(capsys.readouterr().out)["mcp"]["codex"] == expected
    assert path.read_bytes() == original
    assert not list(path.parent.glob("*.bak"))


@pytest.mark.parametrize("enabled", [True, False])
def test_setup_uses_enabled_codex_plugin_instead_of_registering_again(clients, capsys, enabled):
    path = clients["codex"]
    path.parent.mkdir()
    original = f'[plugins."mneme@mneme"]\nenabled = {str(enabled).lower()}\n'
    path.write_text(original, encoding="utf-8")
    assert main(["setup", "--yes", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)["mcp"]["codex"]
    if enabled:
        assert result == {"status": "skipped", "reason": "plugin"}
        assert path.read_text(encoding="utf-8") == original and not list(path.parent.glob("*.bak"))
    else:
        assert result == {"status": "added"}
        assert "mneme" in tomllib.loads(path.read_text(encoding="utf-8"))["mcp_servers"]
    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["capture"]["codex"] == ("unknown" if enabled else "none")


def test_install_asks_per_client_and_skips_absent_clients(clients, monkeypatch, capsys):
    claude, codex, cursor, vscode = clients.values()
    claude.write_bytes(b'{"secret":"fake-config-secret"}')
    codex.parent.mkdir()
    _answer(monkeypatch, "n\ny\n")
    assert main(["install", "mcp"]) == 0
    output = capsys.readouterr().out
    assert output.count("[y/N]") == 2 and "fake-config-secret" not in output
    assert claude.read_bytes() == b'{"secret":"fake-config-secret"}'
    assert "mneme" in tomllib.loads(codex.read_text(encoding="utf-8"))["mcp_servers"]
    assert not cursor.exists() and not vscode.exists()


def test_setup_consent_is_independent_of_history(clients, tmp_path, monkeypatch, capsys):
    (tmp_path / ".claude").mkdir()
    clients["codex"].parent.mkdir()
    _answer(monkeypatch, "n\ny\nn\n")
    assert main(["setup", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert not result["consented"]
    assert result["mcp"]["claude-code"]["status"] == "added"
    assert result["mcp"]["codex"]["status"] == "skipped"
    assert not clients["codex"].exists()


@pytest.mark.parametrize("args", [["setup", "--yes", "--json"], ["install", "mcp"]])
def test_enabled_plugins_skip_manual_mcp_registration(clients, tmp_path, monkeypatch, capsys, args):
    custom = tmp_path / "custom-claude"
    custom.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(custom))
    (custom / "settings.json").write_text('{"enabledPlugins":{"mneme@local":true}}', encoding="utf-8")
    default_settings = tmp_path / ".claude" / "settings.json"
    default_settings.parent.mkdir()
    default_settings.write_text('{"enabledPlugins":{"mneme@local":false}}', encoding="utf-8")
    codex = clients["codex"]
    codex.parent.mkdir()
    original = '[plugins."mneme@mneme"]\nenabled = true\n'
    codex.write_text(original, encoding="utf-8")
    _answer(monkeypatch, "")

    assert main(args) == 0
    output = capsys.readouterr()
    assert "claude-code skipped (plugin)" in output.out + output.err
    assert "codex skipped (plugin)" in output.out + output.err
    assert "[y/N]" not in output.out + output.err
    if "--json" in args:
        results = json.loads(output.out)["mcp"]
        assert results["claude-code"] == results["codex"] == {"status": "skipped", "reason": "plugin"}
    assert not (custom / ".claude.json").exists()
    assert codex.read_text(encoding="utf-8") == original and not list(codex.parent.glob("*.bak"))


@pytest.mark.parametrize(("name", "data", "status"), [
    ("claude-code", b'{"mcpServers":{"mneme":{"command":"other"}}}', "conflict"),
    ("codex", b'[mcp_servers.mneme]\ncommand = "other"', "conflict"),
    ("cursor", b'{"mcpServers":', "failed"),
    ("claude-code", b'{"key":1,"key":2}', "failed"),
    ("claude-code", b'{"key":1.1234567890123456789}', "failed"),
    ("codex", b'[mcp_servers', "failed"),
    ("codex", b'mcp_servers = {}', "failed"),
    ("vscode", b'{"servers":[]}', "failed"),
])
def test_setup_preserves_other_results_on_error(clients, name, data, status, capsys):
    path = clients[name]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    other = "cursor" if name != "cursor" else "codex"
    clients[other].parent.mkdir()
    assert main(["setup", "--yes", "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["consented"] and result["ingest"]["ingested"] == 0
    assert result["mcp"][name]["status"] == status
    assert result["mcp"][other]["status"] == "added"
    assert path.read_bytes() == data and not list(path.parent.glob(path.name + ".*.bak"))


def test_replace_failure_preserves_original_and_backup(clients, monkeypatch):
    path = clients["cursor"]
    path.parent.mkdir()
    path.write_bytes(b"{}")

    def fail_replace(source, destination):
        assert destination == path and source.parent == path.parent
        raise OSError("interrupted")

    monkeypatch.setattr(os, "replace", fail_replace)
    _answer(monkeypatch, "y\n")
    assert main(["install", "mcp"]) == 1
    backup, = path.parent.glob("*.bak")
    assert set(path.parent.iterdir()) == {path, backup}
    assert path.read_bytes() == backup.read_bytes() == b"{}"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_keeps_permissions_and_skips_writing_read_only_config(clients, capsys):
    cursor, codex = clients["cursor"], clients["codex"]
    cursor.parent.mkdir()
    cursor.write_bytes(b"{}")
    cursor.chmod(0o644)
    codex.parent.mkdir()
    codex.write_bytes(b"# read only\n")
    codex.chmod(0o444)

    assert main(["setup", "--yes", "--json"]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["mcp"]["codex"] == {"status": "failed", "reason": "read_only"}
    assert "codex failed (read_only)" in output.err
    assert cursor.stat().st_mode & 0o777 == 0o644
    backup, = cursor.parent.glob("*.bak")
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert codex.read_bytes() == b"# read only\n" and stat.S_IMODE(codex.stat().st_mode) == 0o444
    assert not list(codex.parent.glob("*.bak"))


@pytest.mark.parametrize(("name", "key", "extra"), [
    ("claude-code", "mcpServers", {"type": "stdio", "env": {}}),
    ("vscode", "servers", {}),
])
def test_accepts_equivalent_stdio_config(clients, tmp_path, capsys, name, key, extra):
    path = clients[name]
    path.parent.mkdir(parents=True, exist_ok=True)
    original = json.dumps({key: {"mneme": {"command": str(tmp_path / "mneme"), "args": ["mcp"], **extra}}})
    path.write_text(original, encoding="utf-8")
    assert main(["setup", "--yes", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["mcp"][name] == {"status": "already"}
    assert path.read_text(encoding="utf-8") == original and not list(path.parent.glob("*.bak"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink fixture")
def test_reports_and_preserves_symlink(clients, tmp_path, capsys):
    config = clients["claude-code"]
    target = tmp_path / "shared-config"
    target.write_text("{}", encoding="utf-8")
    config.symlink_to(target)
    assert main(["setup", "--yes", "--json"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["mcp"]["claude-code"] == {"status": "skipped", "reason": "symlink"}
    assert output.err.splitlines().count("claude-code skipped (symlink)") == 1
    assert config.is_symlink() and target.read_text(encoding="utf-8") == "{}"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable fixture")
@pytest.mark.parametrize("scope", [None, "user", "local"])
def test_registers_through_claude_cli(clients, tmp_path, monkeypatch, capsys, scope):
    claude = tmp_path / "claude"
    claude.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" >> "$CLAUDE_TEST_CALLS"\n'
        'if [ "$2" = get ]; then exit 0; fi\n', encoding="utf-8")
    claude.chmod(0o700)
    calls = tmp_path / "claude-calls"
    monkeypatch.setenv("CLAUDE_TEST_CALLS", str(calls))
    command = str(tmp_path / "mneme")
    servers = {"mcpServers": {
        "mneme": {"type": "stdio", "command": command, "args": ["mcp"], "env": {}}
    }}
    values_by_scope = {None: {}, "local": {"projects": {"/w": servers}}, "user": servers}
    original = json.dumps(values_by_scope[scope])
    config = clients["claude-code"]
    config.write_text(original, encoding="utf-8")
    assert main(["setup", "--yes", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)["mcp"]["claude-code"]
    if scope == "user":
        assert result == {"status": "already"}
        assert not calls.exists()
    else:
        assert result == {"status": "added"}
        assert calls.read_text(encoding="utf-8").splitlines() == ["mcp", "add", "--scope", "user", "mneme", "--", command, "mcp"]
        backup, = config.parent.glob(config.name + ".*.bak")
        assert backup.read_text(encoding="utf-8") == original
    assert config.read_text(encoding="utf-8") == original


def test_uses_claude_config_dir_for_comparison_backup_and_write(clients, tmp_path, monkeypatch, capsys):
    config_dir = tmp_path / "custom-claude"
    config_dir.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))
    path = config_dir / ".claude.json"
    path.write_text("{}", encoding="utf-8")
    default = clients["claude-code"]
    default.write_text('{"mcpServers":{"mneme":{"command":"other"}}}', encoding="utf-8")

    for status in ("added", "already"):
        assert main(["setup", "--yes", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["mcp"]["claude-code"] == {"status": status}
    backup, = config_dir.glob(".claude.json.*.bak")
    assert backup.read_text(encoding="utf-8") == "{}"
    assert default.read_text(encoding="utf-8") == '{"mcpServers":{"mneme":{"command":"other"}}}'
    assert not list(default.parent.glob(".claude.json.*.bak"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable fixture")
@pytest.mark.parametrize(("lang", "custom_config", "instruction"), [
    ("en", False, "merge the JSON"),
    ("ko", True, "JSON을 병합"),
])
def test_claude_cli_failure_reports_exit_code_and_first_stderr_line(
    clients, tmp_path, monkeypatch, capsys, lang, custom_config, instruction,
):
    claude = tmp_path / "claude"
    claude.write_text("#!/bin/sh\nprintf '%s\\n' 'Could not update config' 'More details' >&2\nexit 137\n", encoding="utf-8")
    claude.chmod(0o700)
    claude_dir = tmp_path / "custom claude" if custom_config else tmp_path
    if custom_config:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude_dir))
    monkeypatch.setenv("MNEME_LANG", lang)
    monkeypatch.setenv("MNEME_COMPACT", "off")

    assert main(["setup", "--yes", "--json"]) == 1
    output = capsys.readouterr()
    reason = "exit code 137: Could not update config"
    assert json.loads(output.out)["mcp"]["claude-code"] == {"status": "failed", "reason": reason}
    assert f"claude-code failed ({reason})" in output.err
    assert "More details" not in output.err and "mneme install mcp --dry-run" in output.err
    guidance = next(line for line in output.err.splitlines() if "claude mcp add --scope user" in line)
    assert instruction in guidance
    assert str(claude_dir / ".claude.json") in guidance and str(clients["codex"]) in guidance


@pytest.mark.parametrize("suffix", [".cmd", ".BAT"])
def test_claude_batch_launcher_uses_file_registration(clients, tmp_path, monkeypatch, capsys, suffix):
    monkeypatch.setattr(mcp_install.shutil, "which", lambda name: str(tmp_path / ("claude" + suffix))
                        if name == "claude" else None)
    monkeypatch.setattr(mcp_install.subprocess, "run", lambda *a, **kw: pytest.fail("ran batch launcher"))
    assert main(["setup", "--yes", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["mcp"]["claude-code"] == {"status": "added"}
    assert json.loads(clients["claude-code"].read_text(encoding="utf-8"))["mcpServers"]["mneme"]["args"] == ["mcp"]
