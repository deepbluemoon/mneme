import json
import os
import subprocess
import sys

TEXT = "한글 프롬프트가 UTF-8로 올바르게 전달되는지 확인한다."


def _run(args, env, stdin=None):
    return subprocess.run([sys.executable, "-m", "mneme.cli", *args], env=env, input=stdin,
                          capture_output=True, check=False)


def test_cp949_locale_still_reads_and_writes_utf8(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), MNEME_HOME=str(tmp_path / "h"), MNEME_LOCAL=str(tmp_path / "l"),
               MNEME_LIVE_INGEST="off", PYTHONIOENCODING="cp949", PYTHONUTF8="0")
    env.pop("MNEME_CAPTURE", None)
    envelope = json.loads(_run(["record", "--content", "x", "--json"], dict(env, MNEME_CAPTURE="off")).stdout or "{}")
    assert envelope.get("status") == "skipped"
    # UTF-8 bytes on stdin must round-trip even though the locale says cp949.
    from mneme.envelope import make_envelope
    line = json.dumps(make_envelope(TEXT, source="cli", actor="user", session="s1", meta=None), ensure_ascii=False)
    assert _run(["record"], env, stdin=line.encode("utf-8")).returncode == 0
    assert _run(["ingest", "--once"], env).returncode == 0
    out = _run(["context"], env).stdout
    assert TEXT in out.decode("utf-8")


def test_hook_child_process_writes_utf8_core(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), MNEME_HOME=str(tmp_path / "h"), MNEME_LOCAL=str(tmp_path / "l"),
               MNEME_LIVE_INGEST="off", PYTHONIOENCODING="cp949", PYTHONUTF8="0", MNEME_IMPORT_HISTORY="off")
    env.pop("MNEME_CAPTURE", None)
    from mneme.envelope import make_envelope
    line = json.dumps(make_envelope(TEXT + " ✓", source="cli", actor="user", session="s1", meta=None), ensure_ascii=False)
    assert _run(["record"], env, stdin=line.encode("utf-8")).returncode == 0
    assert _run(["ingest", "--once"], env).returncode == 0
    # The Windows path: hook_main hands off to `python -m mneme.hooks` (no SIGALRM).
    out = subprocess.run([sys.executable, "-m", "mneme.hooks", "codex", "session-start"], env=env,
                         input=b'{"session_id":"s2"}', capture_output=True, check=False).stdout
    assert TEXT in out.decode("utf-8")
