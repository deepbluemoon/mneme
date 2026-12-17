import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from mneme import compact, ingest, lock, store
from mneme.cli import main
from mneme.ingest import ingest_once

FAKE = r'''
import json, os, sys
prompt = sys.stdin.read()
tag = prompt.split("]", 1)[0].lstrip("[")
rules = ("actor=orchestrator", "actor=unknown", "맥락으로만", "직접 지적했다고 단정하지", "결정·위임·검증")
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps({"tag": tag, "env": os.environ.get("MNEME_CAPTURE"), "cwd": os.getcwd(),
                          "actor_rule": all(term in prompt for term in rules)}) + "\n")
if os.environ.get("FAKE_MODE") == "fail":
    sys.exit(1)
if tag.endswith("final"):
    assert "작업 방식 지침" in prompt and '"work_style"' in prompt
    work_style = "변경 후 테스트를 실행한다."
    if os.environ.get("FAKE_EMPTY_WORK_STYLE"):
        assert f"work_style: {work_style}" in prompt.split("</previous>", 1)[0]
        work_style = ""
    print(json.dumps({"summary": os.environ.get("FAKE_SUMMARY") or "변경 후 테스트로 검증함.",
                      "work_style": work_style}, ensure_ascii=False))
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
    monkeypatch.setenv("MNEME_SUMMARIZER", f"{sys.executable} {script}")
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("MNEME_COMPACT_THRESHOLD", "100")
    monkeypatch.setenv("MNEME_COMPACT_KEEP", "120")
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
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_auto_below_threshold_is_skipped(storage, capsys, monkeypatch):
    root, local, log = storage
    monkeypatch.setenv("MNEME_COMPACT_THRESHOLD", "400000")
    _publish(root, 3)
    assert _run(capsys, "--auto") == (0, {"skipped": "below_threshold"})
    assert _calls(log) == []
    assert all(kind == "record" and compacted == 0 for _, kind, compacted, *_ in _rows(local))


def test_auto_compacts_settled_records_and_keeps_originals(storage, capsys):
    root, local, log = storage
    _publish(root, 6, actor="orchestrator")
    before = {row[0]: row[4] for row in _rows(local)}
    code, out = _run(capsys, "--auto")
    assert code == 0 and out["db_n"] == 0 and out["compact_no"] == 1
    rows = _rows(local)
    summaries = [r for r in rows if r[1] == "summary"]
    assert len(summaries) == 1 and summaries[0][0] == out["summary_id"]
    assert summaries[0][5:7] == ("변경 후 테스트를 실행한다.", compact.PROMPT_VERSION)
    originals = [r for r in rows if r[1] == "record"]
    assert {r[0]: r[4] for r in originals} == before  # 원본 보존
    compacted = [r for r in originals if r[2] == 1]
    assert len(compacted) == out["compacted"] >= 1 and all(r[3] == out["summary_id"] for r in compacted)
    assert any(r[2] == 0 for r in originals)  # 최신 보존분은 원본 그대로
    calls = _calls(log)
    assert all(c["env"] == "off" and c["actor_rule"] for c in calls)
    # D11: compact 이벤트가 writer inbox에 먼저, 그 뒤 ingest는 이를 보류하지 않고 건너뛴다.
    events = [json.loads(line) for path in (root / "inbox").glob("*/*.jsonl")
              for line in path.read_text().splitlines() if '"compact"' in line]
    assert len(events) == 1 and events[0]["summary"]["id"] == out["summary_id"]
    assert ingest_once()["held"] == 0
    with closing(sqlite3.connect(root / "agent0.db")) as db:
        assert db.execute("SELECT compact_count FROM db_meta").fetchone() == (1,)
        assert db.execute("SELECT content FROM prompts ORDER BY content").fetchall() == [
            (text,) for text in sorted(before.values())
        ]
    assert not list(root.rglob("*-journal"))


def test_many_chunks_map_then_reduce(storage, capsys, monkeypatch):
    root, local, log = storage
    monkeypatch.setenv("MNEME_COMPACT_CHUNK_TOKENS", "850")
    monkeypatch.setenv("FAKE_PARTIAL", "60")  # 부분 요약이 한 번에 안 들어가 합치기 단계를 거친다
    _publish(root, 30)
    code, out = _run(capsys, "--force")
    assert code == 0 and out["compacted"] == 30
    tags = [c["tag"] for c in _calls(log)]
    assert tags.count("mneme-compact:map") >= 3 and tags[-1] == "mneme-compact:final"
    assert "mneme-compact:merge" in tags


@pytest.mark.parametrize("chunk_limit, tag", [(2000, "final"), (850, "map")])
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
        return '{"summary": "가짜 요약"}' if prompt.startswith("[mneme-compact:final]") else "부분 요약"

    monkeypatch.setattr(compact, "_call", fake_call)
    monkeypatch.setenv("MNEME_COMPACT_CHUNK_TOKENS", str(chunk_limit))
    assert _run(capsys, "--force")[0] == 0
    chunks = [p.split("<records>\n", 1)[1].split("</records>\n", 1)[0]
              for p in prompts if p.startswith(f"[mneme-compact:{tag}]")]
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
    chunks = compact._pieces([row], 110)
    assert len(chunks) > 1 and all(compact.tokens(chunk) <= 110 for chunk in chunks)
    assert "z" + path in chunks[0] and "경로 2개 생략" in chunks[0]
    assert all("a" + path not in chunk and "m" + path not in chunk for chunk in chunks)
    prompts = [line for chunk in chunks for line in chunk.splitlines() if line.startswith("- [2026-01-01")]
    assert "actor=user session=1] " in chunks[0]
    assert "".join(line.split("actor=user session=1] ", 1)[1] for line in prompts) == row["content"]


@pytest.mark.parametrize("has_table", [False, True])
def test_no_outputs_leave_chunk_input_unchanged(has_table):
    row = {"created_at": "2026-01-01", "actor": "user", "session_id": "test", "content": "가짜 기록"}
    before = compact._pieces([row], 100)
    with closing(sqlite3.connect(":memory:")) as db:
        if has_table:
            db.executescript(store.SCHEMA.read_text(encoding="utf-8"))
        compact._attach_outputs(db, [row])
    assert compact._pieces([row], 100) == before


def test_summarizer_failure_leaves_originals_unchanged(storage, capsys, monkeypatch):
    root, local, log = storage
    monkeypatch.setenv("FAKE_MODE", "fail")
    _publish(root, 6)
    before = _rows(local)
    code, out = _run(capsys, "--auto")
    assert code == 1 and out["held"] == "summarizer_failed"
    assert len(_calls(log)) == 2  # 한 번 재시도
    assert _rows(local) == before
    assert not any('"compact"' in p.read_text() for p in (root / "inbox").glob("*/*.jsonl"))
    status = json.loads((local / "compact-status.json").read_text())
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
    assert code == 0 and out["dry_run"] and out["targets"] == 6 and out["chunks"] == 1
    assert _rows(local) == before and _calls(log) == []


@pytest.mark.parametrize("same_timestamp", [False, True])
def test_dry_run_matches_map_count_with_outputs_and_previous_summary(storage, capsys, monkeypatch, same_timestamp):
    root, local, _ = storage
    prompts = []

    def fake_call(config, prompt):
        prompts.append(prompt)
        return '{"summary": "가짜 요약"}' if prompt.startswith("[mneme-compact:final]") else "부분 요약"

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
    assert first.count("before.py") == first.count("boundary.py") == 1
    assert all(path not in first for path in ("gap.py", "second.py", "outside.py"))
    prompts.clear()
    monkeypatch.setenv("MNEME_COMPACT_CHUNK_TOKENS", "850")
    code, plan = _run(capsys, "--dry-run", "--force")
    assert code == 0 and plan["chunks"] > 1 and not prompts
    assert _run(capsys, "--force")[0] == 0
    assert sum(prompt.startswith("[mneme-compact:map]") for prompt in prompts) == plan["chunks"]
    second = "".join(prompts)
    assert second.count("second.py") == second.count("gap.py") == 1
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
    assert summaries[second["summary_id"]][5:] == ("변경 후 테스트를 실행한다.", compact.PROMPT_VERSION, first["summary_id"])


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
    monkeypatch.setenv("MNEME_SUMMARIZER", "false")  # 재생에는 요약기가 필요 없다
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
    monkeypatch.setenv("MNEME_SUMMARIZER", "false")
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
    status = json.loads((local / "compact-status.json").read_text())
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
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)\n")
    monkeypatch.setenv("MNEME_SUMMARIZER", f"{sys.executable} {script}")
    monkeypatch.setenv("MNEME_SUMMARIZER_TIMEOUT", "1")
    _publish(root, 6)
    code, out = _run(capsys, "--force")
    assert code == 1 and out["held"] == "summarizer_TimeoutExpired"
    pid = int(pid_file.read_text())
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
    assert json.loads((local / "compact-status.json").read_text())["blocked"] == "compact_replay_failed"


def test_summarizer_runs_in_neutral_folder(storage, capsys):
    root, local, log = storage
    _publish(root, 6)
    assert _run(capsys, "--force")[0] == 0
    cwd = {c["cwd"] for c in _calls(log)}
    assert cwd == {os.path.realpath(local / "summarizer")}


def test_legacy_summary_does_not_reuse_tone_as_work_style():
    meta = {"version": 1, "style": "짧게", "prompt_version": "compact-v1"}
    assert store.summary_metadata(meta) == (None, None, None, "compact-v1", None, None)


def test_final_parse_finds_summary_object_among_text():
    parse = compact._final_parse(1000)
    text = '설명 {"note": 1} 그리고 ```json\n{"summary": "요약", "work_style": "짧게"}\n``` 끝 }'
    assert parse(text) == {"summary": "요약", "work_style": "짧게"}
    with pytest.raises(compact.Held):
        parse("{깨진")
    assert compact.tokens(compact._partial("가" * 5000)) <= compact.PARTIAL_LIMIT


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
    monkeypatch.setenv("MNEME_COMPACT_KEEP", "0")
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
    assert f"Compact  held summary_not_shorter  next target_tokens > {target}" in capsys.readouterr().out
    # 정착한 대상이 늘면 바로 다시 시도한다.
    monkeypatch.delenv("FAKE_SUMMARY")
    _add(root, "2026-01-02.jsonl", 0xff, "2026-01-02T00:00:00.000Z")
    code, out = _run(capsys, "--auto")
    assert code == 0 and out["compact_no"] == 1


@pytest.mark.parametrize("summary,reason", [(" ", "summary_empty"), ("가" * 600, "summary_too_long")])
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
    chunks = compact._pieces([row], 512)
    assert len(chunks) > 1 and all(compact.tokens(chunk) <= 512 for chunk in chunks)
    parts = "".join(chunks).splitlines()
    assert all(part.startswith(prefix) for part in parts)
    assert "".join(part.removeprefix(prefix) for part in parts) == content
