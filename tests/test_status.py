import json
import sqlite3
from contextlib import closing
from dataclasses import asdict

import pytest

from mneme.cli import main
from mneme.ingest import ingest_once
from mneme.lock import Lease


@pytest.fixture
def paths(tmp_path, monkeypatch):
    user = tmp_path / "user"
    root = tmp_path / "sync"
    local = tmp_path / "local"
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("CODEX_HOME", str(user / "custom-codex"))
    monkeypatch.setenv("USERPROFILE", str(user))
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.delenv("MNEME_LANG", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return user, root, local


def test_empty_status_is_read_only(paths, capsys):
    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "device_id": None, "writer": None, "epoch": None, "active_db": None,
        "snapshot_at": None, "queue": 0, "quarantined": 0, "compact": None,
        "capture": {"claude-code": "none", "codex": "none", "cursor": "none"},
    }
    assert all(not path.exists() for path in paths)


def test_status_after_ingest_reads_snapshot_and_local_state(paths, capsys):
    _, root, local = paths
    assert ingest_once()["published"] == 1
    for directory in ("queue", "quarantine"):
        folder = local / directory
        folder.mkdir(exist_ok=True)
        (folder / "example.json").write_text("{}", encoding="utf-8")
        (folder / "unfinished.tmp").touch()
    (root / "agent0.db.lock").write_text(json.dumps(asdict(Lease("writer-1", 0, 1, 60))), encoding="utf-8")
    assert main(["status", "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["device_id"] == (local / "device_id").read_text(encoding="utf-8").strip()
    assert status["active_db"] == 0
    assert status["snapshot_at"].endswith("Z")
    assert (status["writer"], status["epoch"]) == ("writer-1", 0)
    assert (status["queue"], status["quarantined"]) == (1, 1)
    (local / "setup.json").write_text('{"lang":"ko","skip":[]}', encoding="utf-8")
    assert main(["status"]) == 0
    human = capsys.readouterr().out
    assert "스냅샷 agent0.db" in human and "대기 1  격리 1" in human
    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == status


def test_status_omits_resummary_hint_with_a_corrupt_event(paths, capsys):
    _, _, local = paths
    assert ingest_once()["published"] == 1
    with closing(sqlite3.connect(local / "agent0.db")) as db, db:
        db.execute("PRAGMA ignore_check_constraints = ON")
        db.execute("INSERT INTO applied_events VALUES (?, ?)", ("broken", '{"event":"reclassify"'))
    assert main(["status", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["active_db"] == 0
    assert "resummarize_hint" not in result


def test_capture_recognizes_installed_hooks_without_writing_settings(paths, capsys):
    user, _, _ = paths
    for channel, relative in [("claude-code", ".claude/settings.json"), ("codex", "custom-codex/hooks.json")]:
        config = user / relative
        config.parent.mkdir(parents=True)
        assert main(["install", channel, "--dry-run"]) == 0
        config.write_text(capsys.readouterr().out, encoding="utf-8")
    before = {p: p.read_bytes() for p in user.rglob("*.json")}
    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["capture"] == {
        "claude-code": "active", "codex": "active", "cursor": "none",
    }
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize("enabled, expected", [(True, "active"), (False, "none")])
def test_enabled_claude_plugin_counts_as_capture(paths, capsys, enabled, expected):
    user, _, _ = paths
    claude = user / ".claude" / "settings.json"
    claude.parent.mkdir(parents=True)
    claude.write_text(json.dumps({"enabledPlugins": {"mneme@mneme": enabled, "other@x": True}}), encoding="utf-8")
    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["capture"]["claude-code"] == expected


def test_claude_config_dir_is_used_for_capture(paths, monkeypatch, capsys):
    user, _, _ = paths
    config = user / "alt-claude"
    config.mkdir(parents=True)
    (config / "settings.json").write_text(json.dumps({"enabledPlugins": {"mneme@mneme": True}}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["capture"]["claude-code"] == "active"


def test_invalid_settings_are_unknown_and_unrelated_commands_are_none(paths, capsys):
    user, _, _ = paths
    claude = user / ".claude" / "settings.json"
    claude.parent.mkdir(parents=True)
    claude.write_text("{", encoding="utf-8")
    codex = user / "custom-codex" / "hooks.json"
    codex.parent.mkdir()
    codex.write_text('{"hooks":{"UserPromptSubmit":[{"hooks":[{"command":"echo mneme hook codex"}]}]}}', encoding="utf-8")
    assert main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["capture"] == {
        "claude-code": "unknown", "codex": "none", "cursor": "none",
    }
