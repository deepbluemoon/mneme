import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mneme import compact, ingest, lock, ops, store
from mneme.cli import main
from mneme.ingest import ingest_once
from mneme.language import SUMMARY_HEADINGS

FAKE = r'''
import json, os, sys
prompt = sys.stdin.read()
tag = prompt.split("]", 1)[0].lstrip("[")
rules = ("actor=orchestrator", "actor=unknown", "맥락으로만", "직접 지적했다고 단정하지", "첫 줄만")
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"tag": tag, "env": os.environ.get("MNEME_CAPTURE"), "cwd": os.getcwd(),
                          "actor_rule": all(term in prompt for term in rules)}) + "\n")
if os.environ.get("FAKE_MODE") == "fail":
    sys.exit(1)
if tag.endswith("style"):
    assert '"work_style"' in prompt
    if "working preferences" in prompt:
        work_style = "Run tests after changes."
    else:
        assert "작업 방식 지침" in prompt
        work_style = "변경 후 테스트를 실행한다."
    if os.environ.get("FAKE_EMPTY_WORK_STYLE"):
        assert f"work_style: {work_style}" in prompt.split("</previous>", 1)[0]
        work_style = ""
    print(json.dumps({"work_style": work_style}, ensure_ascii=False))
elif tag.endswith("final"):
    print(json.dumps({"summary": os.environ.get("FAKE_SUMMARY") or "변경 후 테스트로 검증함."}, ensure_ascii=False))
elif tag.endswith("condense"):
    for source in json.loads(os.environ.get("FAKE_ALIAS_SOURCES", "[]")):
        assert source in prompt.split("<previous>\n", 1)[1].split("\n</previous>", 1)[0]
    print(os.environ.get("FAKE_CONDENSED") or "### 줄인 구간\n짧게 줄임.")
else:
    print("부분 요약: " + "가" * int(os.environ.get("FAKE_PARTIAL", "10")))
'''


@pytest.fixture
def storage(tmp_path, monkeypatch):
    root, local = tmp_path / "sync", tmp_path / "local"
    script = tmp_path / "fake_summarizer.py"
    script.write_text(FAKE, encoding="utf-8")
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.setenv("MNEME_LANG", "ko")
    monkeypatch.setenv("MNEME_SUMMARIZER", f'"{sys.executable}" -X utf8 "{script}"')
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("MNEME_COMPACT_THRESHOLD", "100")
    monkeypatch.delenv("MNEME_COMPACT_KEEP", raising=False)
    monkeypatch.setenv("MNEME_COMPACT_KEEP_PER_PROJECT", "120")
    return root, local, log


def _publish(root, count, *, size=200, actor="user"):
    path = root / "inbox" / "test-device" / "2026-01-01.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        for index in range(1, count + 1):
            file.write(json.dumps({
                "version": 1, "id": f"019b76da-a800-7001-8000-{index:012x}",
                "created_at": f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}.000Z",
                "source": "cli", "actor": actor if index % 2 else "user", "session_id": "test",
                "content": f"가짜 기록 {index} " + "x" * size,
            }) + "\n")
    assert ingest_once()["published"] == 1


def _run(capsys, *args):
    code = main(["compact", *args])
    return code, json.loads(capsys.readouterr().out)


def _rows(local):
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        return db.execute("SELECT id, kind, compacted, summary_id, content, work_style, prompt_version, supersedes FROM records "
                          "ORDER BY kind, created_at, id").fetchall()


def _calls(log):
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def test_windows_summarizer_command():
    command = r'''"C:\Program Files\Python\python.exe" "C:\O'Brien\run.py" --out="D:\my files"'''
    assert compact._split_command(command, windows=True) == [
        r"C:\Program Files\Python\python.exe", r"C:\O'Brien\run.py", r"--out=D:\my files",
    ]


def test_windows_kill_defaults_to_windows_directory(monkeypatch):
    monkeypatch.setattr(compact, "os", SimpleNamespace(name="nt", environ={}))
    run = Mock(side_effect=FileNotFoundError)
    monkeypatch.setattr(compact.subprocess, "run", run)
    process = Mock(pid=123)

    compact._kill(process)

    assert run.call_args.args[0] == [
        Path(r"C:\Windows") / "System32" / "taskkill.exe", "/F", "/T", "/PID", "123",
    ]
    process.kill.assert_called_once_with()


def test_auto_below_threshold_is_skipped(storage, capsys, monkeypatch):
    root, local, log = storage
    monkeypatch.setenv("MNEME_COMPACT_THRESHOLD", "400000")
    _publish(root, 3)
    assert _run(capsys, "--auto") == (0, {"skipped": "below_threshold"})
    assert _calls(log) == []
    assert all(kind == "record" and compacted == 0 for _, kind, compacted, *_ in _rows(local))


@pytest.mark.parametrize(("change", "skipped"), [
    (None, None),
    (("MNEME_FIRST_COMPACT_MIN", "20001"), "below_threshold"),
    (("MNEME_COMPACT", "off"), "disabled"),
    (("MNEME_CAPTURE", "off"), "disabled"),
    (("MNEME_COMPACT_SETTLE_HOURS", "100000"), "no_settled_targets"),
])
def test_first_auto_compact_at_default_minimum(storage, capsys, monkeypatch, change, skipped):
    root, _, log = storage
    monkeypatch.delenv("MNEME_COMPACT_THRESHOLD")
    monkeypatch.delenv("MNEME_COMPACT_KEEP_PER_PROJECT")
    _publish(root, 2, size=40_000 - len("가짜 기록 1 ".encode()))
    if change:
        monkeypatch.setenv(*change)
    code, result = _run(capsys, "--auto", "--dry-run")
    assert code == 0 and result.get("skipped") == skipped
    if skipped == "below_threshold":
        assert "400,000토큰을 초과" in result["hint"]
    elif skipped != "disabled":
        assert "20,000토큰 이상" in result["hint"] and "첫 압축 보존 상한" in result["hint"]
    preview_targets = result.get("targets")
    code, result = _run(capsys, "--auto")
    assert code == 0 and result.get("skipped") == skipped
    if skipped:
        assert not _calls(log)
    else:
        assert result["compacted"] == preview_targets == 2 and _calls(log)


@pytest.mark.parametrize(("lang", "manual_hint", "auto_hint"), [
    ("en", "Manual preview", "at least 100 raw tokens"),
    ("ko", "수동 미리보기", "100토큰 이상"),
])
def test_dry_run_explains_first_compact_target_difference(storage, capsys, monkeypatch, lang, manual_hint, auto_hint):
    root, _, log = storage
    monkeypatch.setenv("MNEME_LANG", lang)
    monkeypatch.setenv("MNEME_COMPACT_KEEP_PER_PROJECT", "1000")
    monkeypatch.setenv("MNEME_FIRST_COMPACT_MIN", "100")
    _publish(root, 3)
    code, manual = _run(capsys, "--dry-run")
    assert code == 0 and manual["skipped"] == "no_settled_targets"
    assert manual_hint in manual["hint"] and "mneme compact --auto --dry-run" in manual["hint"]
    code, automatic = _run(capsys, "--auto", "--dry-run")
    assert code == 0 and automatic["targets"] == 2 and not _calls(log)
    assert auto_hint in automatic["hint"]


@pytest.mark.parametrize("archived", [False, True])
def test_first_auto_compact_does_not_repeat_after_summary(storage, capsys, monkeypatch, archived):
    root, _, log = storage
    monkeypatch.setenv("MNEME_COMPACT_THRESHOLD", "400000")
    monkeypatch.setenv("MNEME_FIRST_COMPACT_MIN", "100")
    if archived:
        monkeypatch.setenv("MNEME_MAX_COMPACT", "1")
    _project_records(root, _batch(0, 1, projects=("alpha",)))
    assert "summary_id" in _run(capsys, "--force")[1]
    _project_records(root, _batch(100, 2, projects=("alpha",)), name="2026-01-02.jsonl")
    count = len(_calls(log))
    assert _run(capsys, "--auto") == (0, {"skipped": "below_threshold"})
    assert len(_calls(log)) == count


def test_auto_compacts_settled_records_and_keeps_originals(storage, capsys):
    root, local, log = storage
    _publish(root, 6, actor="orchestrator")
    before = {row[0]: row[4] for row in _rows(local)}
    code, out = _run(capsys, "--auto")
    assert code == 0 and out["db_n"] == 0 and out["compact_no"] == 1
    rows = _rows(local)
    summaries = [r for r in rows if r[1] == "summary"]
    assert len(summaries) == 1 and summaries[0][0] == out["summary_id"]
    assert summaries[0][5:7] == ("변경 후 테스트를 실행한다.", "compact-v8-ko")
    originals = [r for r in rows if r[1] == "record"]
    assert {r[0]: r[4] for r in originals} == before  # 원본 보존
    compacted = [r for r in originals if r[2] == 1]
    assert len(compacted) == out["compacted"] >= 1 and all(r[3] == out["summary_id"] for r in compacted)
    assert any(r[2] == 0 for r in originals)  # 최신 보존분은 원본 그대로
    calls = _calls(log)
    assert all(c["env"] == "off" and c["actor_rule"] for c in calls)
    # D11: compact 이벤트가 writer inbox에 먼저, 그 뒤 ingest는 이를 보류하지 않고 건너뛴다.
    events = [json.loads(line) for path in (root / "inbox").glob("*/*.jsonl")
              for line in path.read_text(encoding="utf-8").splitlines() if '"compact"' in line]
    assert len(events) == 1 and events[0]["summary"]["id"] == out["summary_id"]
    assert ingest_once()["held"] == 0
    with closing(sqlite3.connect(root / "agent0.db")) as db:
        assert db.execute("SELECT compact_count FROM db_meta").fetchone() == (1,)
        assert db.execute("SELECT content FROM prompts ORDER BY content").fetchall() == [
            (text,) for text in sorted(before.values())
        ]
    assert not list(root.rglob("*-journal"))


def test_forgetting_compacted_original_preserves_summary(storage, capsys):
    root, local, _ = storage
    _publish(root, 3)
    code, report = _run(capsys, "--force")
    assert code == 0
    before = _rows(local)
    target = next(row[0] for row in before if row[1] == "record" and row[3] == report["summary_id"])

    assert main(["forget", "--search", "테스트로 검증함"]) == 0
    assert not json.loads(capsys.readouterr().out)["items"]
    assert main(["forget", target]) == 0
    assert "이미 압축된 기록" in capsys.readouterr().err
    assert _rows(local) == before
    assert not ops.rebuild(None, False)["differs"]


def test_many_chunks_map_then_reduce(storage, capsys, monkeypatch):
    root, local, log = storage
    monkeypatch.setenv("MNEME_COMPACT_CHUNK_TOKENS", str(compact.tokens(compact.FINAL_PROMPT) + 400))
    monkeypatch.setenv("FAKE_PARTIAL", "100")  # 부분 요약이 한 번에 안 들어가 합치기 단계를 거친다
    _publish(root, 30)
    code, out = _run(capsys, "--force")
    assert code == 0 and out["compacted"] == 30
    tags = [c["tag"] for c in _calls(log)]
    assert tags.count("mneme-compact:map") >= 3 and "mneme-compact:final" in tags and tags[-1] == "mneme-compact:style"
    assert "mneme-compact:merge" in tags


@pytest.mark.parametrize("chunk_limit, tag", [(2400, "final"), (1200, "map")])
def test_compact_attaches_target_session_outputs(storage, capsys, monkeypatch, chunk_limit, tag):
    root, local, _ = storage
    _publish(root, 6, size=350)
    with closing(sqlite3.connect(local / "agent0.db")) as db, db:
        db.execute("UPDATE records SET session_id='other-target' WHERE id LIKE '%000000000006'")
        db.executemany(
            """INSERT INTO outputs(session_id, root, path, agent, first_at, last_at, edits, deleted_at)
               VALUES (?, ?, ?, 'codex', ?, ?, 1, ?)""",
            [("test", "project", "src/example.py", "2026-01-01T00:00:01.000Z", "2026-01-01T00:00:07.000Z", None),
             ("test", "tmp", "scratch.txt", "2026-01-01T00:00:00.000Z", "2026-01-01T00:00:05.000Z", "2026-01-01"),
             ("other-target", "home", "notes/report.md", "2026-01-01T00:00:06.000Z", "2026-01-01T00:00:06.000Z", None),
             ("unrelated", "project", "excluded.txt", "2026-01-01T00:00:03.000Z", "2026-01-01T00:00:03.000Z", None)],
        )
    prompts = []

    def fake_call(config, prompt):
        prompts.append(prompt)
        return ('{"summary": "가짜 요약", "work_style": ""}'
                if prompt.startswith(("[mneme-compact:final]", "[mneme-compact:style]")) else "부분 요약")

    monkeypatch.setattr(compact, "_call", fake_call)
    monkeypatch.setenv("MNEME_COMPACT_CHUNK_TOKENS", str(chunk_limit))
    assert _run(capsys, "--force")[0] == 0
    project = prompts[:next(i for i, p in enumerate(prompts) if p.startswith("[mneme-compact:final]")) + 1]
    chunks = [p.split("<records>\n", 1)[1].split("</records>\n", 1)[0]
              for p in project if p.startswith(f"[mneme-compact:{tag}]")]
    first, = [chunk for chunk in chunks if "[session=1] 결과 경로" in chunk]
    second, = [chunk for chunk in chunks if "[session=6] 결과 경로" in chunk]
    assert first.count('project:"src/example.py"') == 1
    assert 'tmp:"scratch.txt" (edits=1) (삭제됨)' in first and "session=1] 가짜 기록 1 " in first
    assert 'home:"notes/report.md"' in second and "session=6] 가짜 기록 6" in second
    records = "".join(chunks)
    assert all(f"session=1] 가짜 기록 {index} " in records for index in range(2, 6))
    assert "excluded.txt" not in "".join(prompts)
    assert all("폴더 구조와 이름 규칙" in p for p in prompts if "<records>\n" in p)


def test_output_paths_use_chunk_budget_and_keep_highest_edits():
    row = {"created_at": "2026-01-01", "actor": "user", "session_id": "test", "content": "가짜 기록" * 30}
    path = "가" * 25
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(store.SCHEMA.read_text(encoding="utf-8"))
        db.executemany("INSERT INTO outputs VALUES ('test', NULL, 'project', ?, 'codex', "
                       "'2026-01-01', '2026-01-01', ?, NULL)",
                       [("a" + path, 1), ("z" + path, 20), ("m" + path, 10)])
        compact._attach_outputs(db, [row])
    chunks = compact._pieces([row], 110, "ko")
    assert len(chunks) > 1 and all(compact.tokens(chunk) <= 110 for chunk in chunks)
    assert "z" + path in chunks[0] and "경로 2개 생략" in chunks[0]
    assert all("a" + path not in chunk and "m" + path not in chunk for chunk in chunks)
    prompts = [line for chunk in chunks for line in chunk.splitlines() if line.startswith("- [2026-01-01")]
    assert "actor=user session=1] " in chunks[0]
    assert "".join(line.split("actor=user session=1] ", 1)[1] for line in prompts) == row["content"]


@pytest.mark.parametrize("has_table", [False, True])
def test_no_outputs_leave_chunk_input_unchanged(has_table):
    row = {"created_at": "2026-01-01", "actor": "user", "session_id": "test", "content": "가짜 기록"}
    before = compact._pieces([row], 100, "ko")
    with closing(sqlite3.connect(":memory:")) as db:
        if has_table:
            db.executescript(store.SCHEMA.read_text(encoding="utf-8"))
        compact._attach_outputs(db, [row])
    assert compact._pieces([row], 100, "ko") == before


def test_summarizer_failure_leaves_originals_unchanged(storage, capsys, monkeypatch):
    root, local, log = storage
    monkeypatch.setenv("FAKE_MODE", "fail")
    _publish(root, 6)
    before = _rows(local)
    code, out = _run(capsys, "--auto")
    assert code == 1 and out["held"] == "summarizer_failed"
    assert len(_calls(log)) == 2  # 한 번 재시도
    assert _rows(local) == before
    assert not any('"compact"' in p.read_text(encoding="utf-8") for p in (root / "inbox").glob("*/*.jsonl"))
    status = json.loads((local / "compact-status.json").read_text(encoding="utf-8"))
    assert status["held"] == "summarizer_failed"


def test_second_run_does_not_duplicate_summary(storage, capsys):
    root, local, _ = storage
    _publish(root, 6)
    assert _run(capsys, "--force")[0] == 0
    assert _run(capsys, "--force") == (0, {"skipped": "no_settled_targets"})
    assert _run(capsys, "--auto") == (0, {"skipped": "below_threshold"})
    assert sum(r[1] == "summary" for r in _rows(local)) == 1


def test_max_compact_reached_rolls_over_and_is_reported(storage, capsys):
    root, local, _ = storage
    _publish(root, 6)
    with closing(sqlite3.connect(local / "agent0.db")) as db, db:
        db.execute("UPDATE db_meta SET compact_count = max_compact")
    code, out = _run(capsys, "--force")
    assert code == 0 and out["skipped"] == "max_compact_reached" and out["rollover"] == 1
    assert main(["status", "--json"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["compact"]["rollover"] == 1 and status["active_db"] == 1


def test_concurrent_run_is_skipped(storage, capsys):
    root, local, _ = storage
    _publish(root, 6)
    with lock.local_lock(local / "compact.lock"):
        assert _run(capsys, "--auto") == (0, {"skipped": "already_running"})


def test_dry_run_writes_nothing(storage, capsys):
    root, local, log = storage
    _publish(root, 6)
    before = _rows(local)
    code, out = _run(capsys, "--dry-run", "--force")
    assert code == 0 and out["dry_run"] and out["targets"] == 6 and out["projects"] == 1
    assert out["chunks"] == 2  # 프로젝트 요약 1 + 작업 방식 지침 1
    assert _rows(local) == before and _calls(log) == []


@pytest.mark.parametrize("same_timestamp", [False, True])
def test_dry_run_matches_map_count_with_outputs_and_previous_summary(storage, capsys, monkeypatch, same_timestamp):
    root, local, _ = storage
    prompts = []

    def fake_call(config, prompt):
        prompts.append(prompt)
        return ('{"summary": "가짜 요약", "work_style": ""}'
                if prompt.startswith(("[mneme-compact:final]", "[mneme-compact:style]")) else "부분 요약")

    monkeypatch.setattr(compact, "_call", fake_call)
    _publish(root, 6)
    _publish_more(root)
    with closing(sqlite3.connect(local / "agent0.db")) as db, db:
        boundary = "2026-01-01T00:00:06.000Z"
        if same_timestamp:
            db.execute("UPDATE records SET created_at=? WHERE id LIKE '%000000000064'", (boundary,))
        db.executemany(
            "INSERT INTO outputs VALUES ('test', NULL, 'project', ?, 'codex', ?, ?, 1, NULL)",
            [(path, at, at) for path, at in [
                ("before.py", "2026-01-01T00:00:00.000Z"),
                ("boundary.py", boundary),
                ("gap.py", "2026-01-01T00:01:00.000Z"),
                ("second.py", "2026-01-02T00:00:03.000Z"),
                ("outside.py", "2026-01-03T00:00:00.000Z"),
            ]],
        )
    monkeypatch.setattr(compact, "MAX_TARGETS", 6)
    assert _run(capsys, "--force")[1]["compacted"] == 6
    first = "".join(prompts)
    assert first.count("before.py") == first.count("boundary.py") == 2  # 프로젝트 요약과 작업 방식 지침 입력
    assert all(path not in first for path in ("gap.py", "second.py", "outside.py"))
    prompts.clear()
    monkeypatch.setenv("MNEME_COMPACT_CHUNK_TOKENS", "1200")
    code, plan = _run(capsys, "--dry-run", "--force")
    assert code == 0 and plan["chunks"] > 1 and not prompts
    assert _run(capsys, "--force")[0] == 0
    assert sum("<records>\n" in prompt for prompt in prompts) == plan["chunks"]  # 조각마다 요약 호출 하나
    second = "".join(prompts)
    assert second.count("second.py") == second.count("gap.py") == 2
    assert all(path not in second for path in ("before.py", "boundary.py", "outside.py"))


def test_loader_puts_new_summary_and_work_style_in_core(storage, capsys):
    root, local, _ = storage
    _publish(root, 6)
    _, out = _run(capsys, "--auto")
    assert main(["context", "--format", "json"]) == 0
    core = json.loads(capsys.readouterr().out)
    assert core["work_style"] == "변경 후 테스트를 실행한다."
    assert [s["id"] for s in core["summaries"]] == [out["summary_id"]]
    assert all(r["id"] not in {row[0] for row in _rows(local) if row[2] == 1} for r in core["records"])


def test_second_compact_supersedes_previous_summary(storage, capsys, monkeypatch):
    root, local, log = storage
    _publish(root, 6)
    _, first = _run(capsys, "--auto")
    _publish_more(root)
    monkeypatch.setenv("FAKE_EMPTY_WORK_STYLE", "1")
    _, second = _run(capsys, "--force")
    assert second["compact_no"] == 2
    rebuilt = local / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 0
    capsys.readouterr()
    assert _rows(rebuilt) == _rows(local)
    summaries = {r[0]: r for r in _rows(rebuilt) if r[1] == "summary"}
    assert summaries[second["summary_id"]][5:] == ("변경 후 테스트를 실행한다.", "compact-v8-ko", first["summary_id"])


def test_switching_language_appends_an_english_section_to_korean_history(storage, capsys, monkeypatch):
    root, local, _ = storage
    korean = "\n".join(SUMMARY_HEADINGS["ko"]) + "\n테스트 실행"
    english = "\n".join(SUMMARY_HEADINGS["en"]) + "\nRun tests"
    monkeypatch.setenv("FAKE_SUMMARY", korean)
    _publish(root, 6)
    assert _run(capsys, "--auto")[0] == 0
    prior, = [row for row in _rows(local) if row[1] == "summary"]
    assert prior[6] == "compact-v8-ko" and prior[4].endswith(korean)

    _publish_more(root)
    monkeypatch.setenv("MNEME_LANG", "en")
    monkeypatch.setenv("FAKE_SUMMARY", english)
    code, second = _run(capsys, "--force")
    assert code == 0
    updated, = [row for row in _rows(local) if row[0] == second["summary_id"]]
    assert updated[4].startswith(prior[4] + "\n\n### ") and updated[4].endswith(english)
    assert updated[5:] == ("Run tests after changes.", "compact-v8-en", prior[0])


def test_unapplied_compact_event_is_replayed_not_regenerated(storage, capsys, monkeypatch):
    root, local, log = storage
    _publish(root, 6)

    def crash(*args, **kwargs):
        raise OSError("crash after event")
    monkeypatch.setattr(compact.store, "apply_compact", crash)
    assert main(["compact", "--force"]) == 1
    capsys.readouterr()
    monkeypatch.undo()
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.setenv("MNEME_SUMMARIZER", f'"{sys.executable}" -c "raise SystemExit(1)"')  # 재생에는 요약기가 필요 없다
    assert _run(capsys, "--force") == (0, {"skipped": "no_settled_targets"})
    assert sum(r[1] == "summary" for r in _rows(local)) == 1
    assert all(r[2] == 1 for r in _rows(local) if r[1] == "record")


def _publish_more(root):
    path = root / "inbox" / "test-device" / "2026-01-02.jsonl"
    with path.open("a", encoding="utf-8") as file:
        for index in range(100, 104):
            file.write(json.dumps({
                "version": 1, "id": f"019b76da-a800-7001-8000-{index:012x}",
                "created_at": f"2026-01-02T00:00:{index - 100:02d}.000Z", "source": "cli",
                "actor": "user", "session_id": "test", "content": f"나중 기록 {index} " + "y" * 200,
            }) + "\n")
    assert ingest_once()["published"] == 1


def _published(root):
    with closing(sqlite3.connect((root / "agent0.db").as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        return db.execute("SELECT count(*) FROM records WHERE kind='summary'").fetchone()[0]


def _many(root, count):
    path = root / "inbox" / "test-device" / "2026-01-03.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        for index in range(count):
            file.write(json.dumps({
                "version": 1, "id": f"019b76da-a800-7002-8000-{index:012x}",
                "created_at": f"2026-01-03T00:{index // 6000 % 60:02d}:{index // 100 % 60:02d}.{index % 100:03d}Z",
                "source": "cli", "actor": "user", "session_id": "bulk", "content": f"r{index}",
            }) + "\n")
    assert ingest_once()["published"] == 1


def test_bulk_targets_are_capped_so_event_line_fits_ingest(storage, capsys):
    root, local, _ = storage
    _many(root, compact.MAX_TARGETS + 400)
    code, out = _run(capsys, "--force")
    assert code == 0 and out["compacted"] == compact.MAX_TARGETS
    line = next(line for path in (root / "inbox").glob("*/*.jsonl")
                for line in path.read_bytes().split(b"\n") if b'"compact"' in line)
    assert len(line) + 1 <= 98_304
    stats = ingest_once()
    assert stats["quarantined"] == 0 and stats["held"] == 0
    code, out = _run(capsys, "--force")
    assert code == 0 and out["compacted"] == 400 and out["compact_no"] == 2


def test_crash_after_apply_before_publish_is_republished(storage, capsys, monkeypatch):
    root, local, _ = storage
    _publish(root, 6)
    real = store.publish
    calls = []

    def crash(*args, **kwargs):
        calls.append(1)
        raise OSError("crash before publish")
    monkeypatch.setattr(compact.store, "publish", crash)
    assert main(["compact", "--force"]) == 1
    capsys.readouterr()
    assert _published(root) == 0
    monkeypatch.setattr(compact.store, "publish", real)
    monkeypatch.setenv("MNEME_SUMMARIZER", f'"{sys.executable}" -c "raise SystemExit(1)"')
    assert _run(capsys, "--auto") == (0, {"skipped": "below_threshold"})
    assert _published(root) == 1 and sum(r[1] == "summary" for r in _rows(local)) == 1


def test_auto_waits_after_held_round(storage, capsys, monkeypatch):
    root, local, log = storage
    _publish(root, 6)
    monkeypatch.setenv("FAKE_MODE", "fail")
    assert _run(capsys, "--auto")[0] == 1
    monkeypatch.delenv("FAKE_MODE")
    code, out = _run(capsys, "--auto")
    assert code == 0 and out["skipped"] == "retry_wait" and out["held"] == "summarizer_failed"
    assert out["next_try"].startswith("after ")
    assert len(_calls(log)) == 2
    status = json.loads((local / "compact-status.json").read_text(encoding="utf-8"))
    old = (datetime.now(UTC) - timedelta(hours=7)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    lock.write_json(local / "compact-status.json", {**status, "at": old})
    code, out = _run(capsys, "--auto")
    assert code == 0 and out["compact_no"] == 1


def test_auto_below_threshold_does_not_take_writer_lease(storage, capsys, monkeypatch):
    root, local, _ = storage
    monkeypatch.setenv("MNEME_COMPACT_THRESHOLD", "400000")
    _publish(root, 3)
    device = ingest._device_id(root.resolve(), local)
    with lock.acquire(root.resolve(), local, 0, device):
        assert _run(capsys, "--auto") == (0, {"skipped": "below_threshold"})
        assert _run(capsys, "--force") == (0, {"skipped": "writer_busy"})


def test_timeout_kills_summarizer_grandchildren(storage, capsys, monkeypatch, tmp_path):
    root, local, _ = storage
    pid_file = tmp_path / "grandchild.pid"
    script = tmp_path / "slow.py"
    script.write_text(
        "import subprocess, sys, time\n"
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdout=sys.stdout)\n"
        f"open({str(pid_file)!r}, 'w', encoding='utf-8').write(str(child.pid))\n"
        "time.sleep(60)\n", encoding="utf-8")
    monkeypatch.setenv("MNEME_SUMMARIZER", f'"{sys.executable}" -X utf8 "{script}"')
    monkeypatch.setenv("MNEME_SUMMARIZER_TIMEOUT", "1")
    _publish(root, 6)
    start = time.monotonic()
    code, out = _run(capsys, "--force")
    assert code == 1 and out["held"] == "summarizer_TimeoutExpired"
    pid = int(pid_file.read_text(encoding="utf-8"))
    if os.name == "nt":
        # The grandchild inherits stdout, so communicate would wait 60s if it survived.
        assert time.monotonic() - start < 30
        return
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("grandchild survived the timeout")


def test_unreplayable_own_event_blocks_new_round(storage, capsys):
    root, local, log = storage
    _publish(root, 6)
    root = root.resolve()
    device = ingest._device_id(root, local)
    lease = lock.Lease(device, 0, 0.0, 60)
    bogus = ingest._new_event("compact", lease, 0, compact_no=1, compacted=["019b76da-a800-7001-8000-00000000ffff"],
                              summary={"id": "019b76da-a800-7001-8000-00000000fffe",
                                       "created_at": "2026-01-02T00:00:00.000Z", "content": "가짜",
                                       "token_count": 2, "meta_json": {"version": 1}})
    ingest._append_event(root, local, bogus, lambda: None)
    code, out = _run(capsys, "--force")
    assert code == 1 and out == {"blocked": "compact_replay_failed", "event_id": bogus["id"], "db_n": 0}
    assert _calls(log) == [] and not any(r[1] == "summary" for r in _rows(local))
    assert json.loads((local / "compact-status.json").read_text(encoding="utf-8"))["blocked"] == "compact_replay_failed"


def test_summarizer_runs_in_neutral_folder(storage, capsys):
    root, local, log = storage
    _publish(root, 6)
    assert _run(capsys, "--force")[0] == 0
    cwd = {c["cwd"] for c in _calls(log)}
    assert cwd == {os.path.realpath(local / "summarizer")}


def test_legacy_summary_does_not_reuse_tone_as_work_style():
    meta = {"version": 1, "style": "짧게", "prompt_version": "compact-v1"}
    assert store.summary_metadata(meta) == (None, None, None, "compact-v1", None, None, None)


def test_final_parse_finds_summary_object_among_text():
    parse = compact._final_parse(1000)
    text = '설명 {"note": 1} 그리고 ```json\n{"summary": "요약", "work_style": "짧게"}\n``` 끝 }'
    assert parse(text) == "요약"
    assert compact._style_parse("이전")(text) == "짧게"
    assert compact._style_parse("이전")('{"work_style": ""}') == "이전"
    with pytest.raises(compact.Held):
        parse("{깨진")
    assert compact.tokens(compact._partial("가" * 5000)) <= compact.PARTIAL_LIMIT


@pytest.mark.parametrize("model_heading", [
    "### 2026-01-02~2026-01-02",
    "### 2026-01-02",
    "### 기간: 2026-01-02 ~ 2026-01-02",
    "### Period: 2026-01-02 to 2026-01-02",
])
def test_appended_summary_keeps_one_current_period_heading(storage, model_heading):
    period = "2026-01-02~2026-01-02"
    heading = f"### {period}"
    body = "#### Metadata\nSynthetic work"
    parse = compact._final_parse(1000, compact.tokens(body), period=period)
    section = parse(json.dumps({"summary": f"{model_heading} \r\n\r\n{body}"}))
    previous = "### 2026-01-01~2026-01-01\nEarlier work"
    assert compact._append(compact.Config.from_env(), previous, period, section) == f"{previous}\n\n{heading}\n{body}"
    with pytest.raises(compact.Held, match="summary_empty"):
        parse(json.dumps({"summary": model_heading}))


def test_final_parse_keeps_dated_body_heading():
    body = "#### 2026-01-02\nSynthetic work"
    parse = compact._final_parse(1000, period="2026-01-02~2026-01-03")
    assert parse(json.dumps({"summary": body})) == body


def _add(root, name, index, created_at, size=200):
    path = root / "inbox" / "test-device" / name
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps({
            "version": 1, "id": f"019b76da-a800-7001-8000-{index:012x}", "created_at": created_at,
            "source": "cli", "actor": "user", "session_id": "test", "content": "가짜 추가 기록 " + "y" * size,
        }) + "\n")
    assert ingest_once()["published"] == 1


def _now(delta=timedelta()):
    return (datetime.now(UTC) + delta).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@pytest.fixture
def not_shorter(storage, capsys, monkeypatch):
    root, local, log = storage
    monkeypatch.setenv("MNEME_COMPACT_KEEP_PER_PROJECT", "0")
    monkeypatch.setenv("MNEME_COMPACT_THRESHOLD", "10")
    monkeypatch.setenv("FAKE_SUMMARY", "긴 요약 " * 60)
    _publish(root, 3, size=20)
    code, out = _run(capsys, "--auto")
    target = out["target_tokens"]
    assert code == 1 and out["held"] == "summary_not_shorter"
    assert out["next_try"] == f"target_tokens > {target}"
    return target


def test_summary_not_shorter_waits_for_settled_targets_to_grow(storage, not_shorter, capsys, monkeypatch):
    root, local, log = storage
    target, calls = not_shorter, len(_calls(log))
    wait = {"skipped": "retry_wait", "held": "summary_not_shorter", "next_try": f"target_tokens > {target}"}
    # 요약기 출력이 그대로여도 정착 대상이 그대로면 6시간을 기다리지 않고도 다시 부르지 않는다.
    assert _run(capsys, "--auto") == (0, wait)
    # 정착 전 원본이 늘어 미압축 합만 커져도 대상은 그대로라 다시 부르지 않는다.
    for index in range(3):
        _add(root, "2026-01-05.jsonl", 0x100 + index, _now(), size=1)
        assert _run(capsys, "--auto") == (0, wait)
    assert len(_calls(log)) == calls
    main(["status"])
    assert f"압축  보류 summary_not_shorter  재시도 target_tokens > {target}" in capsys.readouterr().out
    # 정착한 대상이 늘면 바로 다시 시도한다.
    monkeypatch.delenv("FAKE_SUMMARY")
    _add(root, "2026-01-02.jsonl", 0xff, "2026-01-02T00:00:00.000Z")
    code, out = _run(capsys, "--auto")
    assert code == 0 and out["compact_no"] == 1


@pytest.mark.parametrize("summary,reason", [(" ", "summary_empty"), ("가" * 1100, "summary_too_long")])
def test_empty_or_over_limit_summary_waits_by_time(storage, capsys, monkeypatch, summary, reason):
    root, local, log = storage
    monkeypatch.setenv("FAKE_SUMMARY", summary)
    _publish(root, 6)
    code, out = _run(capsys, "--auto")
    assert code == 1 and out["held"] == reason and out["next_try"].startswith("after ")
    _add(root, "2026-01-02.jsonl", 0xff, "2026-01-02T00:00:00.000Z")  # 대상이 늘어도 시간을 기다린다
    code, out = _run(capsys, "--auto")
    assert code == 0 and out["skipped"] == "retry_wait" and out["held"] == reason


def test_retry_wait_ignores_other_db_and_accepts_naive_time(storage, capsys):
    root, local, log = storage
    _publish(root, 6)
    status = local / "compact-status.json"
    local.mkdir(parents=True, exist_ok=True)
    lock.write_json(status, {"at": _now(), "held": "summarizer_failed", "db_n": 1})
    naive = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="milliseconds")
    assert compact._retry_wait(compact.Config.from_env(), local, 0, 0) is None  # 이전·다른 DB의 보류
    for held in ("summarizer_failed", "summary_too_long"):  # 구형 기록(대상 토큰 없음)도 시간 대기
        lock.write_json(status, {"at": naive, "held": held, "db_n": 0, "uncompacted_tokens": 1})
        code, out = _run(capsys, "--auto")
        assert code == 0 and out["skipped"] == "retry_wait" and out["held"] == held
    for bad in ({"at": 1, "held": "x", "db_n": 0}, {"held": "x", "db_n": True}, ["held"],
                {"at": _now(), "held": 3, "db_n": 0}):
        lock.write_json(status, bad)
        assert compact._retry_wait(compact.Config.from_env(), local, 0, 0) is None
    assert _calls(log) == []


def test_retry_wait_is_reported_even_below_threshold(storage, capsys, monkeypatch):
    root, local, log = storage
    _publish(root, 6)
    monkeypatch.setenv("FAKE_MODE", "fail")
    assert _run(capsys, "--auto")[0] == 1
    monkeypatch.setenv("MNEME_COMPACT_THRESHOLD", "400000")
    code, out = _run(capsys, "--auto")
    assert code == 0 and out["skipped"] == "retry_wait" and out["held"] == "summarizer_failed"


def test_recovery_runs_first_then_wait_blocks_new_summary(storage, capsys, monkeypatch):
    root, local, log = storage
    _publish(root, 6)
    real = store.publish
    monkeypatch.setattr(compact, "MAX_TARGETS", 3)  # 나머지 3건은 다음 회차 대상으로 남는다
    monkeypatch.setattr(compact.store, "publish", lambda *a, **k: (_ for _ in ()).throw(OSError("crash")))
    assert main(["compact", "--force"]) == 1
    capsys.readouterr()
    monkeypatch.setattr(compact.store, "publish", real)
    calls = len(_calls(log))
    lock.write_json(local / "compact-status.json", {"at": _now(), "held": "summarizer_failed", "db_n": 0})
    assert _published(root) == 0, "ingest가 대신 발행하면 복구 경로를 시험하지 못한다"
    code, out = _run(capsys, "--auto")
    assert code == 0 and out["skipped"] == "retry_wait"
    assert _published(root) == 1  # 발행본 복구는 대기 중에도 먼저 한다
    assert len(_calls(log)) == calls  # 새 요약은 부르지 않는다


@pytest.mark.parametrize("actor", ["unknown", "orchestrator"])
def test_long_record_repeats_actor_within_budget(actor):
    content = "😀가abcdef" * 512
    row = {"created_at": "2026-01-01T00:00:00Z", "actor": actor, "content": content}
    prefix = f'- [{row["created_at"]} actor={actor}] '
    chunks = compact._pieces([row], 512, "ko")
    assert len(chunks) > 1 and all(compact.tokens(chunk) <= 512 for chunk in chunks)
    parts = "".join(chunks).splitlines()
    assert all(part.startswith(prefix) for part in parts)
    assert "".join(part.removeprefix(prefix) for part in parts) == content


# ---- D32: 프로젝트별 이어 붙이는 압축과 Core 순서 ----

def _project_records(root, records, name="2026-01-01.jsonl", session=None):
    """records: (index, project, actor, content, created_at). 짧은 가짜 기록만 쓴다."""
    path = root / "inbox" / "test-device" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        for index, project, actor, content, created_at in records:
            record = {"version": 1, "id": f"019b76da-a800-7003-8000-{index:012x}", "created_at": created_at,
                      "source": "cli", "actor": actor, "session_id": session or f"s-{project}", "content": content}
            if project:
                record["meta_json"] = {"version": 1, "project": project}
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
    assert ingest_once()["published"] == 1


def _batch(start, day, projects=("alpha", "beta", None), size=200):
    return [(start + i * 10 + j, project, "user", f"가짜 {project} {j} " + "z" * size,
             f"2026-01-{day:02d}T00:00:{i * 10 + j:02d}.000Z")
            for i, project in enumerate(projects) for j in range(3)]


def _summaries(local, number=0):
    with closing(sqlite3.connect(local / f"agent{number}.db")) as db:
        return db.execute("SELECT id, project, compact_no, content, work_style, supersedes FROM records "
                          "WHERE kind='summary' ORDER BY compact_no, project").fetchall()


@pytest.fixture
def projects(storage, monkeypatch):
    monkeypatch.setenv("MNEME_COMPACT_MIN_PROJECT_TOKENS", "0")
    return storage


@pytest.mark.parametrize("first", [False, True])
def test_auto_keeps_recent_originals_per_project(projects, capsys, monkeypatch, first):
    root, local, _ = projects
    monkeypatch.delenv("MNEME_COMPACT_KEEP_PER_PROJECT")
    monkeypatch.setenv("MNEME_COMPACT_THRESHOLD", "400000" if first else "100")
    if not first:
        monkeypatch.setenv("MNEME_FIRST_COMPACT_MIN", "400000")

    alpha = _batch(0, 1, projects=("alpha",), size=12_400)
    beta = _batch(10, 5, projects=("beta",), size=12_400)
    recent = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    unsettled = [(index, None, "user", f"정착 전 가짜 기록 {index} " + "x" * 18_000, recent)
                 for index in (20, 21)]
    _project_records(root, alpha + beta + unsettled)

    code, out = _run(capsys, "--auto")
    assert code == 0 and out["summaries"] == 2
    assert {row[1] for row in _summaries(local)} == {"alpha", "beta"}
    compacted_per_project = 2 if first else 1
    expected = {row[3] for row in alpha[:compacted_per_project] + beta[:compacted_per_project]}
    assert {content for _, kind, compacted, _, content, *_ in _rows(local) if kind == "record" and compacted} == expected


def test_auto_global_keep_limit_with_many_small_projects(storage, capsys, monkeypatch):
    root, local, _ = storage
    monkeypatch.delenv("MNEME_COMPACT_THRESHOLD")
    monkeypatch.delenv("MNEME_COMPACT_KEEP_PER_PROJECT")
    monkeypatch.setenv("MNEME_FIRST_COMPACT_MIN", "500000")
    records = [
        (index, f"project-{index}", "user", f"Fake record {index}".ljust(32_000, "x"),
         f"2026-01-01T00:01:{index:02d}.000Z")
        for index in range(1, 51)
    ]
    _project_records(root, records + [(0, "old", "user", "Old fake record".ljust(4000, "x"),
                                       "2026-01-01T00:00:00.000Z")])
    code, result = _run(capsys, "--auto", "--dry-run")
    assert code == 0 and result["targets"] == 46
    assert result["uncompacted_tokens"] - result["target_tokens"] == 40_000
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        _, targets, _ = compact._plan(db, compact.Config.from_env(), root, local, 0, auto=True, force=False)
    assert [row["project"] for row in targets] == ["old", *(f"project-{index}" for index in range(1, 46))]


def test_auto_records_without_project_share_keep_budget(storage, capsys):
    root, local, _ = storage
    records = _batch(0, 1, projects=(None,), size=300)
    _project_records(root, records)
    code, result = _run(capsys, "--auto")
    assert code == 0 and result["compacted"] == 2
    assert [(row[1], row[2]) for row in _summaries(local)] == [(compact.OTHER, 1)]
    assert [row[4] for row in _rows(local) if row[1] == "record" and row[2] == 0] == [records[-1][3]]


def test_auto_global_keep_boundary_does_not_compact_unsettled_records(storage, capsys, monkeypatch):
    root, local, _ = storage
    monkeypatch.setenv("MNEME_COMPACT_KEEP", "60")
    monkeypatch.setenv("MNEME_COMPACT_KEEP_PER_PROJECT", "200")
    old, *recent = _batch(0, 1, projects=("alpha",), size=200)
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    _project_records(root, [old, *(row[:4] + (now,) for row in recent)])
    code, result = _run(capsys, "--auto")
    assert code == 0 and result["compacted"] == 1
    assert [row[4] for row in _rows(local) if row[1] == "record" and row[2]] == [old[3]]


def test_first_auto_compacts_project_with_one_original(projects, capsys, monkeypatch):
    root, local, _ = projects
    monkeypatch.setenv("MNEME_COMPACT_THRESHOLD", "400000")
    monkeypatch.setenv("MNEME_FIRST_COMPACT_MIN", "100")
    monkeypatch.delenv("MNEME_COMPACT_KEEP_PER_PROJECT")
    _project_records(root, _batch(0, 1, projects=("alpha",), size=800)[:1])
    code, result = _run(capsys, "--auto")
    assert code == 0 and result["compacted"] == 1
    assert [(row[1], row[2]) for row in _summaries(local)] == [("alpha", 1)]


def test_one_run_makes_one_summary_per_project_sharing_compact_no(projects, capsys):
    root, local, log = projects
    _project_records(root, _batch(0, 1))
    code, out = _run(capsys, "--force")
    assert code == 0 and out["compact_no"] == 1 and out["summaries"] == 3 and out["compacted"] == 9
    rows = _summaries(local)
    assert [(r[1], r[2]) for r in rows] == [("(기타)", 1), ("alpha", 1), ("beta", 1)]
    assert sum(r[4] is not None for r in rows) == 1  # 작업 방식 지침은 회차에 한 번
    assert all(r[3].startswith("### ") and r[3].endswith("변경 후 테스트로 검증함.") for r in rows)
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        assert db.execute("SELECT compact_count FROM db_meta").fetchone() == (1,)  # 실행 1회 = 1
        linked = db.execute("""SELECT r.project, s.project FROM records r JOIN records s ON s.id = r.summary_id
                               WHERE r.kind='record'""").fetchall()
    assert all(summary == (record or "(기타)") for record, summary in linked) and len(linked) == 9
    tags = [c["tag"] for c in _calls(log)]
    assert tags.count("mneme-compact:final") == 3 and tags.count("mneme-compact:style") == 1


def test_exclusion_applies_to_project_summaries_work_style_and_core(projects, capsys, monkeypatch):
    root, _, _ = projects
    sender = "019b76da-a800-7003-8000-000000000064"
    excluded = "019b76da-a800-7003-8000-000000000065"
    copy_text = "제외할 가짜 사본"
    originals = _batch(0, 1, projects=("alpha", "beta"))
    _project_records(root, originals + [
        (100, "alpha", "orchestrator", "가짜 지시", "2026-01-01T00:00:03.000Z"),
        (101, "alpha", "user", f"[mneme:orchestrator {sender}] {copy_text}", "2026-01-01T00:00:20.000Z"),
    ])
    assert main(["reclassify", "--apply"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["reasons"]["orchestrator_marker"]["examples"] == [excluded]

    assert main(["context", "--format", "json"]) == 0
    core = json.loads(capsys.readouterr().out)
    assert len(core["records"]) == len(originals) and all(r["id"] != excluded for r in core["records"])

    prompts = []

    def fake_call(config, prompt):
        prompts.append(prompt)
        return '{"summary": "가짜 요약", "work_style": "가짜 지침"}'

    monkeypatch.setattr(compact, "_call", fake_call)
    code, out = _run(capsys, "--force")
    assert code == 0 and out["summaries"] == 2 and out["compacted"] == len(originals) + 1
    alpha, beta, style = prompts
    assert '프로젝트: "alpha"' in alpha and "가짜 alpha 0" in alpha
    assert '프로젝트: "beta"' in beta and "가짜 beta 0" in beta
    assert style.startswith("[mneme-compact:style]") and all(f"가짜 {p} 0" in style for p in ("alpha", "beta"))
    assert all(copy_text not in prompt for prompt in prompts)

    assert main(["context", "--format", "json"]) == 0
    core = json.loads(capsys.readouterr().out)
    assert core["work_style"] == "가짜 지침" and core["records"] == []
    assert [summary["project"] for summary in core["summaries"]] == ["beta", "alpha"]


def test_small_projects_fold_into_other(storage, capsys):
    root, local, _ = storage  # 기본 2,000토큰 미만은 (기타)
    _project_records(root, _batch(0, 1))
    _, out = _run(capsys, "--force")
    assert out["summaries"] == 1 and [r[1] for r in _summaries(local)] == ["(기타)"]


def test_second_run_appends_to_project_summary_and_supersedes(projects, capsys):
    root, local, log = projects
    _project_records(root, _batch(0, 1))
    _run(capsys, "--force")
    first = {r[1]: r for r in _summaries(local)}
    _project_records(root, _batch(100, 2, projects=("alpha",)), name="2026-01-02.jsonl")
    code, out = _run(capsys, "--force")
    assert code == 0 and out["compact_no"] == 2 and out["summaries"] == 1
    new = [r for r in _summaries(local) if r[2] == 2]
    assert len(new) == 1 and new[0][1] == "alpha" and new[0][5] == first["alpha"][0]
    assert new[0][3].startswith(first["alpha"][3] + "\n\n### ")  # 이전 본문은 그대로, 아래에 이번 구간
    assert {r[0]: r[3] for r in _summaries(local) if r[2] == 1} == {r[0]: r[3] for r in first.values()}  # 옛 행 불변
    final = [c for c in _calls(log) if c["tag"] == "mneme-compact:final"]
    assert len(final) == 4  # beta·(기타)는 이번 대상이 없어 다시 요약하지 않는다


def test_long_project_summary_condenses_only_older_sections(projects, capsys, monkeypatch):
    root, local, log = projects
    _project_records(root, _batch(0, 1, projects=("alpha",)))
    _run(capsys, "--force")
    monkeypatch.setenv("MNEME_COMPACT_PROJECT_TOKENS", "25")  # 이어 붙인 본문 32토큰 > 25
    monkeypatch.setenv("FAKE_SUMMARY", "둘째 구간 요약.")
    _project_records(root, _batch(100, 2, projects=("alpha",)), name="2026-01-02.jsonl")
    assert _run(capsys, "--force")[0] == 0
    latest = _summaries(local)[-1][3]
    head, _, newest = latest.partition("\n\n")
    assert head == "### 줄인 구간\n짧게 줄임." and newest.startswith("### ") and newest.endswith("둘째 구간 요약.")
    assert [c["tag"] for c in _calls(log)].count("mneme-compact:condense") == 1


def test_orchestrator_rows_are_shortened_and_left_out_of_work_style(projects, capsys, monkeypatch):
    root, local, _ = projects
    prompts = []

    def fake_call(config, prompt):
        prompts.append(prompt)
        return '{"summary": "가짜 요약", "work_style": "가짜 지침"}'

    monkeypatch.setattr(compact, "_call", fake_call)
    long = "첫 줄 지시\n둘째 줄 세부 " + "q" * 3000
    _project_records(root, [(1, "alpha", "orchestrator", long, "2026-01-01T00:00:01.000Z"),
                            (2, "alpha", "user", "사용자 가짜 요청 " + "w" * 400, "2026-01-01T00:00:02.000Z")])
    monkeypatch.setenv("MNEME_COMPACT_THRESHOLD", "300")  # 원본 합은 넘지만 줄인 합은 넘지 않는다
    assert _run(capsys, "--auto") == (0, {"skipped": "below_threshold"})
    assert _run(capsys, "--force")[0] == 0
    final, = [p for p in prompts if p.startswith("[mneme-compact:final]")]
    style, = [p for p in prompts if p.startswith("[mneme-compact:style]")]
    assert "actor=orchestrator] 첫 줄 지시\n" in final and "둘째 줄" not in final
    assert "actor=orchestrator]" not in style and "사용자 가짜 요청" in style
    assert compact._short("x" * 300) == "x" * 200 and compact._short("\n\n  둘째\n셋째") == "둘째"


def test_core_puts_project_summaries_before_many_recent_records(projects, capsys):
    root, local, _ = projects
    _project_records(root, _batch(0, 1))
    _project_records(root, [(500, "beta", "user", "베타 늦은 기록 " + "r" * 50, "2026-01-05T00:00:00.000Z")],
                     name="2026-01-05.jsonl")
    _run(capsys, "--force")
    # 압축 뒤 alpha에 최근 원본이 대량으로 들어와도 프로젝트 summary가 먼저 담긴다.
    _project_records(root, [(1000 + i, "alpha", "user", "최근 가짜 기록 " + "n" * 400,
                             f"2026-01-03T00:{i // 60:02d}:{i % 60:02d}.000Z") for i in range(400)],
                     name="2026-01-03.jsonl")
    assert main(["context", "--format", "json"]) == 0
    core = json.loads(capsys.readouterr().out)
    assert core["work_style"] and core["records"] and core["used_tokens"] <= 16_000
    # 최근에 원본이 들어온 프로젝트부터: beta(1/5) → alpha(1/3) → (기타)(1/1)
    assert [s["project"] for s in core["summaries"]] == ["beta", "alpha", "(기타)"]
    assert main(["context", "--format", "hook-codex"]) == 0
    hook = capsys.readouterr().out
    assert "## 요약" in hook and "#1 beta" in hook


def test_old_single_summary_compact_event_still_replays(storage, capsys):
    root, local, _ = storage
    _publish(root, 6)
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        ids = [row[0] for row in db.execute("SELECT id FROM records ORDER BY created_at LIMIT 4")]
        epoch, = db.execute("SELECT epoch FROM db_meta").fetchone()
    device = next(p.name for p in (root / "inbox").iterdir() if p.name != "test-device")
    old = {"version": 1, "event": "compact", "id": "019b76da-a800-7009-8000-000000000001",
           "device_id": device, "epoch": epoch, "db_n": 0, "created_at": "2026-01-02T00:00:00.000Z",
           "compact_no": 1, "compacted": ids,
           "summary": {"id": "019b76da-a800-7009-8000-000000000002", "created_at": "2026-01-02T00:00:00.000Z",
                       "content": "옛 형식 가짜 요약", "token_count": 3,
                       "meta_json": {"version": 1, "prompt_version": "compact-v4", "work_style": "옛 지침"}}}
    with (root / "inbox" / device / "2026-01-02.jsonl").open("a", encoding="utf-8") as file:
        file.write(json.dumps(old, ensure_ascii=False) + "\n")
    rebuilt = local / "rebuilt"
    main(["rebuild", "--out", str(rebuilt)])  # 작업 DB엔 없던 이벤트라 differs로 1을 낸다
    assert json.loads(capsys.readouterr().out)["conflicts"] == []  # 옛 형식도 충돌 없이 재생
    with closing(sqlite3.connect(rebuilt / "agent0.db")) as db:
        assert db.execute("SELECT project, compact_no, work_style FROM records WHERE kind='summary'").fetchall() == [
            (None, 1, "옛 지침")]
        assert db.execute("SELECT compact_count FROM db_meta").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM records WHERE compacted=1").fetchone() == (4,)


def test_rebuild_reproduces_per_project_summaries(projects, capsys):
    root, local, _ = projects
    _project_records(root, _batch(0, 1))
    _run(capsys, "--force")
    _project_records(root, _batch(100, 2, projects=("alpha", None)), name="2026-01-02.jsonl")
    _run(capsys, "--force")
    rebuilt = local / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 0
    capsys.readouterr()
    query = "SELECT * FROM records ORDER BY id"
    with closing(sqlite3.connect(local / "agent0.db")) as a, closing(sqlite3.connect(rebuilt / "agent0.db")) as b:
        assert a.execute(query).fetchall() == b.execute(query).fetchall()
        assert a.execute("SELECT compact_count FROM db_meta").fetchone() == (2,)
        assert b.execute("SELECT compact_count FROM db_meta").fetchone() == (2,)


def test_old_unique_index_is_migrated(storage):
    root, local, _ = storage
    _publish(root, 1)
    with closing(sqlite3.connect(local / "agent0.db")) as db, db:
        db.execute("DROP INDEX records_compact_project")
        db.execute("CREATE UNIQUE INDEX records_compact_no ON records(compact_no)")
    with store.open_work_db(0, root=root, local=local) as db:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "records_compact_project" in names and "records_compact_no" not in names


def test_summary_prompts_ask_for_four_knowledge_headings():
    # 2026-12-19 사용자 지침: 네 머리, 근거 없는 항목은 "없음", 요구사항은 user·unknown 줄에서만.
    for prompt in (compact.MAP_PROMPT, compact.MERGE_PROMPT, compact.FINAL_PROMPT, compact.CONDENSE_PROMPT):
        assert all(heading in prompt for heading in SUMMARY_HEADINGS["ko"])
    for prompt in (compact.MAP_PROMPT, compact.MERGE_PROMPT, compact.FINAL_PROMPT):
        positions = [prompt.index(heading) for heading in SUMMARY_HEADINGS["ko"]]
        assert positions == sorted(positions) and '"없음"' in prompt and "actor=user·unknown 줄에서만" in prompt
        assert "최종 해결책이나 확정된 결론이 있는 사안만" in prompt
        assert '내용이 없는 절의 본문은 "없음" 한 단어만' in prompt
        assert "메타데이터의 작업 흐름 설명에만 쓰고 재사용 아티팩트에 넣지 마라" in prompt
        assert '"원인 기록 없음"이나 "미기재" 같은 문구를 쓰지 않는다' in prompt
        assert "모델·effort·사용량 기준 같은 에이전트 운영 설정" in prompt
        assert "사용자 요구사항에서 빼고, 맥락에 꼭 필요할 때만 날짜를 붙여" in prompt
    assert '{"summary": "<1,000자 이내>"}' in compact.FINAL_PROMPT and compact.PROMPT_VERSION == "compact-v8"


def test_english_prompts_use_english_headings_and_output_instructions():
    prompts = compact.PROMPTS["en"]
    for stage in ("map", "merge", "final", "condense"):
        positions = [prompts[stage].index(heading) for heading in SUMMARY_HEADINGS["en"]]
        assert positions == sorted(positions)
    for stage in ("map", "merge", "final"):
        assert 'single word "None" as the body of any empty section' in prompts[stage]
        assert "workflow in Metadata and exclude them from Reusable artifacts" in prompts[stage]
        assert "model choice, reasoning effort, and usage thresholds" in prompts[stage]
    assert all("English" in prompt for prompt in prompts.values())
    assert '{"summary": "<within 1,000 characters>"}' in prompts["final"]
    assert '{"work_style": "<within 200 characters>"}' in prompts["style"]


def test_small_project_with_own_summary_appends_instead_of_folding(projects, capsys, monkeypatch):
    root, local, _ = projects
    _project_records(root, _batch(0, 1))
    _run(capsys, "--force")
    first = {r[1]: r[0] for r in _summaries(local)}
    monkeypatch.delenv("MNEME_COMPACT_MIN_PROJECT_TOKENS")  # 기본 2,000토큰: 아래 두 프로젝트 모두 작다
    _project_records(root, _batch(100, 2, projects=("alpha", "gamma")), name="2026-01-02.jsonl")
    code, out = _run(capsys, "--force")
    assert code == 0 and out["summaries"] == 2
    new = {r[1]: r for r in _summaries(local) if r[2] == 2}
    # D32 ⑥: 자기 summary가 있는 alpha는 거기에 잇고, 처음 보는 작은 gamma만 (기타)로 묶는다.
    assert set(new) == {"alpha", "(기타)"}
    assert new["alpha"][5] == first["alpha"] and new["(기타)"][5] == first["(기타)"]
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        assert db.execute("""SELECT DISTINCT s.project FROM records r JOIN records s ON s.id = r.summary_id
                             WHERE r.project = 'gamma'""").fetchall() == [("(기타)",)]


def _summary_sessions(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT compact_no, session_id FROM records WHERE kind='summary' ORDER BY compact_no").fetchall()


def test_appended_summary_from_another_session_is_multi_session(projects, capsys):
    root, local, _ = projects
    _project_records(root, _batch(0, 1, projects=("alpha",)), session="A")
    _run(capsys, "--force")
    _project_records(root, _batch(100, 2, projects=("alpha",)), name="2026-01-02.jsonl", session="A")
    _run(capsys, "--force")
    assert _summary_sessions(local / "agent0.db") == [(1, "A"), (2, "A")]  # 같은 한 세션이면 그 세션
    _project_records(root, _batch(200, 3, projects=("alpha",)), name="2026-01-03.jsonl", session="B")
    assert _run(capsys, "--force")[1]["db_n"] == 1  # 두 번째 실행 뒤 전환됐다: 직전 DB의 A summary에 잇는다
    # A의 본문을 이어 받은 요약은 전체 Core에 표시된다.
    assert _summary_sessions(local / "agent1.db") == [(1, None)]
    assert main(["context", "--format", "json", "--session", "B"]) == 0
    assert json.loads(capsys.readouterr().out)["summaries"] == []
    assert main(["context", "--format", "json"]) == 0
    assert [row["project"] for row in json.loads(capsys.readouterr().out)["summaries"]] == ["alpha"]
    events = [json.loads(line) for path in (root / "inbox").glob("*/*.jsonl")
              for line in path.read_text(encoding="utf-8").splitlines() if '"compact"' in line]
    events.sort(key=lambda e: (e["db_n"], e["compact_no"]))
    assert [e.get("multi_session") for e in events] == [None, None, True]
    rebuilt = local / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 0
    capsys.readouterr()
    assert _summary_sessions(rebuilt / "agent1.db") == [(1, None)]  # 재생해도 같다


def test_one_run_with_two_projects_counts_once_toward_max_compact(projects, capsys):
    root, local, _ = projects
    _project_records(root, _batch(0, 1, projects=("alpha", "beta")))
    code, out = _run(capsys, "--force")
    assert code == 0 and out["summaries"] == 2 and "rollover" not in out  # max_compact 2에 닿지 않는다
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        assert db.execute("SELECT compact_count FROM db_meta").fetchone() == (1,)
    rebuilt = local / "rebuilt"
    assert main(["rebuild", "--out", str(rebuilt)]) == 0
    capsys.readouterr()
    with closing(sqlite3.connect(rebuilt / "agent0.db")) as db:
        assert db.execute("SELECT compact_count FROM db_meta").fetchone() == (1,)
    _project_records(root, _batch(100, 2, projects=("alpha",)), name="2026-01-02.jsonl")
    code, out = _run(capsys, "--force")
    assert code == 0 and out["compact_no"] == 2 and out["rollover"] == 1  # 두 번째 실행에서 상한


def test_run_work_style_is_not_scoped_to_one_session_when_it_used_others(projects, capsys):
    root, local, _ = projects
    _project_records(root, _batch(0, 1, projects=("alpha",)), session="A")
    _project_records(root, _batch(10, 1, projects=("beta",)), name="2026-01-01b.jsonl", session="B")
    assert _run(capsys, "--force")[1]["summaries"] == 2
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        rows = db.execute("SELECT project, session_id, work_style IS NOT NULL FROM records WHERE kind='summary' "
                          "ORDER BY project").fetchall()
    # 지침은 A·B 기록에서 나왔으므로 그것을 실은 alpha summary는 A 전용이 아니다. beta는 B 전용 그대로.
    assert rows == [("alpha", None, 1), ("beta", "B", 0)]
    assert main(["context", "--format", "json", "--session", "A"]) == 0
    core = json.loads(capsys.readouterr().out)
    assert core["work_style"] is None and core["summaries"] == []
    assert main(["context", "--format", "json"]) == 0
    core = json.loads(capsys.readouterr().out)
    assert core["work_style"] and {row["project"] for row in core["summaries"]} == {"alpha", "beta"}


def test_readable_previous_db_without_summaries_does_not_hold(storage, capsys):
    root, local, _ = storage
    _publish(root, 6)
    with closing(sqlite3.connect(local / "agent0.db")) as db, db:
        db.execute("UPDATE db_meta SET compact_count = max_compact")
    assert _run(capsys, "--force")[1]["rollover"] == 1  # agent0은 summary 0건으로 보관
    _publish_more(root)
    code, out = _run(capsys, "--force")
    assert code == 0 and out["db_n"] == 1 and out["compact_no"] == 1  # 0건은 조회 실패가 아니다


def _compact_event(ident, compact_no, epoch, device, project, targets):
    meta = {"version": 1} if project is None else {"version": 1, "project": project}
    return {"id": ident, "compact_no": compact_no, "epoch": epoch, "device_id": device, "created_at": "2026-01-01",
            "compacted": targets, "summary": {"meta_json": meta}}


def test_rebuild_resolves_compact_contention_before_replay():
    from mneme import ops
    events = [
        _compact_event("run-a", 2, 3, "dev-b", "alpha", ["r1"]),
        _compact_event("run-b", 2, 3, "dev-b", "beta", ["r2"]),     # 같은 실행의 다른 프로젝트: 함께 둔다
        _compact_event("rival", 2, 2, "dev-a", "gamma", ["r3"]),    # 다른 실행이 같은 번호: 낮은 epoch가 진다
        _compact_event("overlap", 4, 1, "dev-a", "delta", ["r1"]),  # 대상이 겹친다: 진다
        _compact_event("old-1", 3, 1, "dev-a", None, ["r4"]),
        _compact_event("old-2", 3, 1, "dev-a", None, ["r5"]),       # 옛 단일 요약 둘이 같은 번호: 하나만
        _compact_event("tie", 5, 3, "dev-c", "alpha", ["r6"]),
        _compact_event("tie-win", 5, 3, "dev-a", "beta", ["r7"]),   # 같은 epoch면 작은 device_id가 이긴다
    ]
    kept, lost = ops._resolve_compacts(events)
    assert [e["id"] for e in kept] == ["run-a", "run-b", "old-1", "tie-win"]
    assert {e["id"] for e in lost} == {"rival", "overlap", "old-2", "tie"}


@pytest.mark.parametrize("events", [
    # (epoch, compact_no, 대상): 진 이벤트는 번호도 대상도 차지하지 않는다. 채택된 승자와만 비교한다.
    [(3, 1, "x"), (2, 2, "x"), (1, 2, "y")],
    [(3, 1, "x"), (2, 1, "y"), (1, 2, "y")],
])
def test_compact_contention_compares_only_with_accepted_winners(events):
    from mneme import ops
    kept, lost = ops._resolve_compacts([_compact_event(f"e{epoch}", number, epoch, "dev", f"p{epoch}", [target])
                                        for epoch, number, target in events])
    assert [e["epoch"] for e in kept] == [3, 1] and [e["epoch"] for e in lost] == [2]


def test_contention_loser_device_recovers_after_rebuild_apply(storage, capsys):
    root, local, _ = storage
    _publish(root, 6)
    _, out = _run(capsys, "--force")
    own = next(json.loads(line) for path in (root / "inbox").glob("*/*.jsonl")
               for line in path.read_text(encoding="utf-8").splitlines() if '"compact"' in line)
    # 다른 기기가 같은 회차·대상을 더 높은 epoch로 요약했다(split-brain). 이 기기가 진다.
    winner = dict(own, id="019b76da-a800-7009-8000-0000000000a1", device_id="f" * 32, epoch=own["epoch"] + 1,
                  summary=dict(own["summary"], id="019b76da-a800-7009-8000-0000000000a2", content="승자 가짜 요약"))
    path = root / "inbox" / winner["device_id"] / "2026-01-02.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(winner, ensure_ascii=False) + "\n", encoding="utf-8")
    assert main(["rebuild", "--apply", "--force"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["conflicts"] == [] and result["superseded"] == [{"event": own["id"], "reason": "compact_contention"}]
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        assert db.execute("SELECT id FROM records WHERE kind='summary'").fetchall() == [(winner["summary"]["id"],)]
        assert db.execute("SELECT compact_count FROM db_meta").fetchone() == (1,)
    # 진 자기 이벤트를 다시 재생하려다 막히지 않는다.
    assert _run(capsys, "--force") == (0, {"skipped": "no_settled_targets"})
    assert ingest_once()["quarantined"] == 0


def test_apply_compact_rejects_same_number_from_another_run(projects, capsys):
    root, local, _ = projects
    _project_records(root, _batch(0, 1, projects=("alpha", "beta")))
    with closing(sqlite3.connect(local / "agent0.db")) as db:
        ids = [row[0] for row in db.execute("SELECT id FROM records ORDER BY created_at")]
    with store.open_work_db(0, root=root, local=local) as db:
        def event(ident, device, project, targets):
            meta = {"version": 1} if project is None else {"version": 1, "project": project}
            return {"version": 1, "event": "compact", "id": ident, "device_id": device, "epoch": 0, "db_n": 0,
                    "created_at": "2026-01-02T00:00:00.000Z", "compact_no": 1, "compacted": targets,
                    "summary": {"id": ident, "created_at": "2026-01-02T00:00:00.000Z", "content": "가짜",
                                "token_count": 1, "meta_json": meta}}
        store.apply_compact(db, event("019b76da-a800-7009-8000-000000000011", "dev-a", "alpha", ids[:1]))
        store.apply_compact(db, event("019b76da-a800-7009-8000-000000000012", "dev-a", "beta", ids[1:2]))
        for bad in (event("019b76da-a800-7009-8000-000000000013", "dev-b", "gamma", ids[2:3]),
                    event("019b76da-a800-7009-8000-000000000014", "dev-a", None, ids[3:4])):
            with pytest.raises(ValueError, match="another run"):
                store.apply_compact(db, bad)
        assert db.execute("SELECT compact_count FROM db_meta").fetchone() == (1,)


@pytest.mark.parametrize("state", ["neither", "both"])
def test_unique_index_recovers_from_interrupted_swap(storage, state):
    root, local, _ = storage
    _publish(root, 1)
    with closing(sqlite3.connect(local / "agent0.db")) as db, db:
        if state == "neither":
            db.execute("DROP INDEX records_compact_project")
        else:
            db.execute("CREATE UNIQUE INDEX records_compact_no ON records(compact_no)")
    with store.open_work_db(0, root=root, local=local) as db:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "records_compact_project" in names and "records_compact_no" not in names


def test_first_section_respects_project_limit():
    config = compact.Config.from_env()
    small = compact.Config(**{**config.__dict__, "project_limit": 10})
    with pytest.raises(compact.Held, match="summary_too_long"):
        compact._append(small, None, "2026-01-01~2026-01-02", "가" * 10)
    assert compact._append(config, None, "2026-01-01~2026-01-02", "가" * 10).startswith("### 2026-01-01")


def test_dry_run_work_style_input_uses_capped_targets(storage, capsys, monkeypatch):
    root, local, _ = storage
    _publish(root, 6)
    monkeypatch.setattr(compact, "MAX_TARGETS", 3)
    seen = []
    real = compact._style_input

    def spy(rows, previous):
        seen.append(len(rows))
        return real(rows, previous)

    monkeypatch.setattr(compact, "_style_input", spy)
    code, out = _run(capsys, "--dry-run", "--force")
    assert code == 0 and out["targets"] == 3 and seen == [3]


def _rival(root, own, **summary):
    """다른 기기가 같은 회차·대상을 더 높은 epoch로 요약한 이벤트를 inbox에 둔다."""
    winner = dict(own, id="019b76da-a800-7009-8000-0000000000b1", device_id="e" * 32, epoch=own["epoch"] + 1,
                  summary=dict(own["summary"], **summary))
    path = root / "inbox" / winner["device_id"] / "2026-01-02.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(winner, ensure_ascii=False) + "\n", encoding="utf-8")
    return winner


def _own_compact(root):
    return next(json.loads(line) for path in (root / "inbox").glob("*/*.jsonl")
                for line in path.read_text(encoding="utf-8").splitlines() if '"compact"' in line)


def test_same_summary_id_with_different_body_blocks_apply_even_with_force(storage, capsys):
    root, local, _ = storage
    _publish(root, 6)
    _run(capsys, "--force")
    own = _own_compact(root)
    _rival(root, own, content="다른 가짜 본문")  # summary.id는 같고 본문만 다르다
    assert main(["rebuild", "--apply", "--force"]) == 1
    capsys.readouterr()
    for path in (local / "agent0.db", root / "agent0.db"):
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT content FROM records WHERE kind='summary'").fetchall() == [
                (own["summary"]["content"],)]
    main(["rebuild", "--out", str(local / "rebuilt")])
    result = json.loads(capsys.readouterr().out)
    assert {c["reason"] for c in result["conflicts"]} == {"summary_id_conflict"}


def test_superseded_marker_skips_only_identical_resend(storage, capsys):
    root, local, _ = storage
    _publish(root, 6)
    _run(capsys, "--force")
    own = _own_compact(root)
    _rival(root, own, id="019b76da-a800-7009-8000-0000000000b2", content="승자 가짜 요약")
    assert main(["rebuild", "--apply", "--force"]) == 0
    capsys.readouterr()
    inbox = next(path for path in (root / "inbox").glob("*/*.jsonl") if own["id"] in path.read_text(encoding="utf-8"))
    with inbox.open("a", encoding="utf-8") as file:
        file.write(json.dumps(own, ensure_ascii=False) + "\n")  # 같은 재전송: 건너뛴다
    assert ingest_once()["quarantined"] == 0
    changed = dict(own, summary=dict(own["summary"], content="바뀐 가짜 본문"))
    with inbox.open("a", encoding="utf-8") as file:
        file.write(json.dumps(changed, ensure_ascii=False) + "\n")  # 같은 id, 다른 내용: 격리한다
    assert ingest_once()["quarantined"] == 1
    main(["rebuild", "--out", str(local / "rebuilt")])
    assert "id_conflict" in {c["reason"] for c in json.loads(capsys.readouterr().out)["conflicts"]}


def _alias(capsys, *args):
    assert main(["project", "alias", *args]) == 0
    return json.loads(capsys.readouterr().out)


def test_alias_preview_filters_keep_and_undo(projects, capsys):
    from mneme import loader, query

    root, local, _ = projects
    _project_records(root, _batch(0, 1))
    preview = _alias(capsys, "alpha", "beta")
    assert preview["dry_run"] and preview["affected"] == 3
    assert preview["tokens_after"]["beta"] == sum(preview["tokens_before"][p] for p in ("alpha", "beta"))
    assert not ops._inbox_lines(root, contains=b'"project_alias"')
    assert _alias(capsys, "--list")["aliases"] == {}
    for _ in range(2):
        _alias(capsys, "alpha", "beta", "--apply")
    assert len(ops._inbox_lines(root, contains=b'"project_alias"')) == 1
    for old, new in (("beta", "alpha"), ("beta", "gamma"), ("gamma", "alpha"), ("x", "x")):
        assert main(["project", "alias", old, new, "--apply"]) == 1
    hits = query.search("가짜", project="alpha")["items"]
    assert hits == query.search("가짜", project="beta")["items"] and len(hits) == 6
    assert len(query.timeline(session_id="s-alpha", project="alpha")["items"]) == 3
    ref = {key: hits[0][key] for key in ("id", "db_n")}
    assert query.get_records([ref], project="alpha")["items"][0]["project"] == "beta"
    assert main(["forget", "--search", "가짜", "--project", "alpha"]) == 0
    assert {row["id"] for row in json.loads(capsys.readouterr().out)["items"]} == {row["id"] for row in hits}
    core = loader.load_context(root, local / "cache", None, loader.Budget("cloud", "json", 220, None),
                               project="alpha")
    assert "beta" in core["records"][0]["content"]
    with ops._read(root / "agent0.db") as db:
        _, plan, _ = compact._plan(db, compact.Config.from_env(), root, local, 0, auto=False, force=False)
        assert sum(r["project"] == "beta" for r in plan) == 4
    assert _alias(capsys, "--undo", "alpha")["dry_run"]
    assert _alias(capsys, "--list")["aliases"] == {"alpha": "beta"}
    _alias(capsys, "--undo", "alpha", "--apply")
    assert len(query.search("가짜", project="alpha")["items"]) == 3
    _alias(capsys, "beta", "(기타)", "--apply")
    other = query.search("가짜", project="beta")["items"]
    assert other == query.search("가짜", project="(기타)")["items"]
    assert len(other) == 6 and all(row["project"] is None for row in other)
    assert not ops.replay(root, local / "rebuilt")["conflicts"]
    with ops._read(local / "rebuilt/agent0.db") as db:
        assert store.project_aliases(db) == {"beta": "(기타)"}


@pytest.mark.parametrize("archived", [False, True])
def test_alias_merges_summary_chains(projects, capsys, monkeypatch, archived):
    from mneme import query

    root, local, log = projects
    monkeypatch.setenv("MNEME_MAX_COMPACT", "2" if archived else "20")
    for day, name in enumerate(("alpha", "beta"), 1):
        _project_records(root, _batch(day * 100, day, projects=(name,)))
        monkeypatch.setenv("MNEME_MAX_COMPACT", "20")
        monkeypatch.setenv("FAKE_SUMMARY", f"테스트 {name} 가짜 요약")
        assert _run(capsys, "--force")[0] == 0
    first, second = _summaries(local)
    for name in ("alpha", "beta"):
        _alias(capsys, name, "combined", "--apply")
    hits = query.search("테스트", project="alpha", scope="previous_summary" if archived else "active")
    hits["items"] = [row for row in hits["items"] if row["kind"] == "summary"]
    assert {item["id"] for item in hits["items"]} == {first[0], second[0]}
    assert main(["context", "--format", "json"]) == 0
    summary, = json.loads(capsys.readouterr().out)["summaries"]
    assert summary["project"] == "combined" and summary["id"] in {first[0], second[0]}
    monkeypatch.setenv("FAKE_ALIAS_SOURCES", json.dumps([first[3], second[3]]))
    monkeypatch.setenv("MNEME_COMPACT_PROJECT_TOKENS", str(compact.tokens(first[3] + "\n\n" + second[3])))
    _project_records(root, _batch(300, 3, projects=("alpha", "beta")))
    assert _run(capsys, "--force")[1]["summaries"] == 1
    number = int(archived)
    latest = _summaries(local, number)[-1]
    assert latest[1] == "combined" and latest[3].startswith("### 줄인 구간")
    assert latest[5] is None
    assert any(call["tag"].endswith("condense") for call in _calls(log))
    monkeypatch.delenv("FAKE_ALIAS_SOURCES")
    monkeypatch.delenv("MNEME_COMPACT_PROJECT_TOKENS")
    with monkeypatch.context() as patch:
        def archive_read(*args, **kwargs):
            pytest.fail("An already merged alias target must not read the archive again")

        patch.setattr(compact, "_archived_previous", archive_read)
        _project_records(root, _batch(400, 4, projects=("alpha",)))
        assert _run(capsys, "--force")[1]["summaries"] == 1
    latest = _summaries(local, number)[-1]
    assert latest[3].count("### 줄인 구간") == 1 and first[3] not in latest[3] and second[3] not in latest[3]
    _alias(capsys, "--undo", "alpha", "--apply")
    _alias(capsys, "--undo", "beta", "--apply")
    assert main(["context", "--format", "json"]) == 0
    assert {row["project"]: row["id"] for row in json.loads(capsys.readouterr().out)["summaries"]} == {
        "alpha": first[0], "beta": second[0], "combined": latest[0],
    }
    assert not ops.replay(root, local / "rebuilt")["conflicts"]
    assert _summaries(local / "rebuilt", number) == _summaries(local, number)


@pytest.mark.parametrize("failure", ["apply_alias", "publish"])
def test_alias_retry_after_append(projects, capsys, monkeypatch, failure):
    root, _, _ = projects
    _project_records(root, _batch(0, 1))

    def fail(*args, **kwargs):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(store, failure, fail)
        assert main(["project", "alias", "alpha", "beta", "--apply"]) == 1
    _alias(capsys, "--apply", "alpha", "beta")
    assert _alias(capsys, "--list")["aliases"] == {"alpha": "beta"}
    assert len(ops._inbox_lines(root, contains=b'"project_alias"')) == 1


def test_rollover_replays_alias_after_interrupted_append(projects, capsys, monkeypatch):
    root, local, _ = projects
    monkeypatch.setenv("MNEME_MAX_COMPACT", "1")
    _project_records(root, _batch(100, 1))

    def fail(*args, **kwargs):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(store, "apply_alias", fail)
        assert main(["project", "alias", "alpha", "beta", "--apply"]) == 1
    assert _run(capsys, "--force")[1]["rollover"] == 1
    assert _alias(capsys, "--list")["aliases"] == {"alpha": "beta"}
    rebuilt = local / "rebuilt"
    assert not ops.replay(root, rebuilt)["conflicts"]
    assert ops._compare(rebuilt, root, 1) == []
    with closing(sqlite3.connect(rebuilt / "agent1.db")) as db, db:
        store.set_aliases(db, {})
    assert ops._compare(rebuilt, root, 1) == [1]


def test_alias_target_with_existing_summary_stays_out_of_other(projects, capsys, monkeypatch):
    root, local, _ = projects
    _project_records(root, _batch(100, 1, projects=("alpha",)))
    assert _run(capsys, "--force")[0] == 0
    _alias(capsys, "alpha", "combined", "--apply")
    _alias(capsys, "beta", "(기타)", "--apply")
    _project_records(root, _batch(200, 2, projects=("alpha", "beta", None, "tiny")))
    monkeypatch.setenv("MNEME_COMPACT_MIN_PROJECT_TOKENS", "2000")
    assert _run(capsys, "--force")[1]["summaries"] == 2
    with ops._read(local / "agent0.db") as db:
        assert dict(db.execute("""
            SELECT r.project, s.project FROM records r JOIN records s ON r.summary_id=s.id
            WHERE s.compact_no=2
        """)) == {"alpha": "combined", "beta": "(기타)", None: "(기타)", "tiny": "(기타)"}


@pytest.mark.parametrize("rollover", [False, True])
def test_resummarize_chain_after_forget(projects, capsys, monkeypatch, rollover):
    root, local, log = projects
    monkeypatch.setenv("MNEME_MAX_COMPACT", "2" if rollover else "10")
    monkeypatch.setenv("FAKE_SUMMARY", "예전 가짜 요약")
    for day in (1, 2):
        _project_records(root, _batch(day * 100, day, projects=("alpha",)))
        assert _run(capsys, "--force")[0] == 0
    old = _summaries(local)[-1]
    ident = _rows(local)[0][0]
    assert main(["forget", ident]) == 0
    assert "mneme compact --resummarize" in capsys.readouterr().err
    calls = _calls(log)
    assert _run(capsys, "--resummarize", "--project", "beta")[1]["projects"] == 0
    preview = _run(capsys, "--resummarize")[1]
    assert preview["targets"] == 5 and preview["project_tokens"]["alpha"] == preview["target_tokens"] > 0
    assert _calls(log) == calls
    monkeypatch.setenv("MNEME_COMPACT", "off")
    assert _run(capsys, "--auto")[1]["skipped"] == "disabled"
    monkeypatch.delenv("MNEME_COMPACT")
    prompts = []

    def fake(config, prompt):
        prompts.append(prompt)
        return '{"work_style":""}' if "work_style" in prompt else '{"summary":"새 가짜 요약"}'

    monkeypatch.setattr(compact, "_call", fake)
    args = ["--auto"] if rollover else ["--resummarize", "--project", "alpha", "--apply"]
    code, result = _run(capsys, *args)
    assert code == 0 and result["summaries"] == 1
    assert all("예전 가짜 요약" not in p and "2026-01-01T00:00:00.000Z" not in p for p in prompts)
    assert any("2026-01-01T00:00:01.000Z" in p for p in prompts)
    latest = _summaries(local, int(rollover))[-1]
    assert latest[5] == old[0] and latest[3].count("새 가짜 요약") == (1 if rollover else 2)
    assert latest[4] == old[4] and latest[4]
    assert len(prompts) == (1 if rollover else 2)
    if rollover:
        assert "예전 가짜 요약" in latest[3] and "2026-01-02T" not in prompts[0]
    with closing(sqlite3.connect(local / f"agent{int(rollover)}.db")) as db:
        assert db.execute("SELECT compact_count FROM db_meta").fetchone() == ((0 if rollover else 2),)
    assert main(["context", "--format", "json"]) == 0
    summary, = json.loads(capsys.readouterr().out)["summaries"]
    assert summary["id"] == latest[0]
    assert _run(capsys, "--resummarize")[1]["projects"] == 0
    assert not ops.rebuild(None, False)["differs"]
    assert main(["forget", "--undo", ident]) == 0
    capsys.readouterr()
    assert _run(capsys, "--resummarize")[1]["targets"] == 6
    assert not ops.rebuild(None, False)["differs"]


def test_resummarize_merged_alias_and_empty_chain(projects, capsys, monkeypatch):
    root, local, log = projects
    monkeypatch.setenv("MNEME_MAX_COMPACT", "10")
    _project_records(root, _batch(0, 1, projects=("alpha", "beta")))
    assert _run(capsys, "--force")[0] == 0
    _alias(capsys, "alpha", "beta", "--apply")
    ids = [row[0] for row in _rows(local) if row[1] == "record"]
    assert main(["forget", *ids]) == 0
    capsys.readouterr()
    assert _run(capsys, "--resummarize", "--project", "alpha")[1]["project_tokens"] == {"beta": 0}
    calls = _calls(log)
    assert _run(capsys, "--resummarize", "--apply")[0] == 0
    assert _calls(log) == calls
    assert _summaries(local)[-1][3] == "없음"
    assert _run(capsys, "--resummarize")[1]["projects"] == 0
    assert not ops.rebuild(None, False)["differs"]


def test_resummary_undo_cap_and_short_original(projects, capsys, monkeypatch):
    root, local, log = projects
    batch = _batch(0, 1, projects=("alpha",))
    _project_records(root, batch)
    assert _run(capsys, "--force")[0] == 0
    ids = [r[0] for r in _rows(local) if r[1] == "record"]
    calls = _calls(log)
    assert main(["forget", ids[0]]) == main(["forget", "--undo", ids[0]]) == 0
    capsys.readouterr()
    assert _run(capsys, "--resummarize")[1]["projects"] == 0
    assert "skipped" in _run(capsys, "--auto")[1]
    assert main(["forget", *ids[:2]]) == 0
    capsys.readouterr()
    monkeypatch.setenv("MNEME_RESUMMARIZE_AUTO_MAX", "1")
    for lang, hint in (("en", "Run mneme compact --resummarize --apply manually."),
                       ("ko", "mneme compact --resummarize --apply 필요")):
        monkeypatch.setenv("MNEME_LANG", lang)
        for args in (("--dry-run",), ("--auto", "--dry-run"), ("--resummarize",)):
            assert _run(capsys, *args)[1]["resummarize_hint"] == hint
        assert main(["status"]) == 0
        assert hint in capsys.readouterr().out
    assert "skipped" in _run(capsys, "--auto")[1]
    assert _calls(log) == calls
    monkeypatch.setenv("FAKE_SUMMARY", "x" * 300)
    assert _run(capsys, "--resummarize", "--apply")[0] == 0
    body = _summaries(local)[-1][3]
    assert batch[2][3] in body and batch[0][3] not in body
    assert _run(capsys, "--resummarize")[1]["projects"] == 0


def test_resummary_held_allows_auto_compact(projects, capsys, monkeypatch):
    root, local, _ = projects
    monkeypatch.setenv("MNEME_MAX_COMPACT", "10")
    _project_records(root, _batch(0, 1, projects=("alpha",)))
    assert _run(capsys, "--force")[0] == 0
    assert main(["forget", _rows(local)[0][0]]) == 0
    capsys.readouterr()
    original = compact.summarize

    def fail_rebuild(*args, **kwargs):
        if kwargs.get("rebuild"):
            raise compact.Held("summarizer_failed")
        return original(*args, **kwargs)

    monkeypatch.setattr(compact, "summarize", fail_rebuild)
    for day in (2, 3):
        _project_records(root, _batch(day * 100, day, projects=("beta",), size=800))
        assert _run(capsys, "--auto")[1]["compacted"] > 0
        assert json.loads((local / "resummary-status.json").read_text(encoding="utf-8"))["held"] == "summarizer_failed"
