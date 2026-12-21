import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from mneme import capture, loader, mcp, store
from mneme.cli import main
from mneme.envelope import MAX_LINE, MAX_META, encode, make_envelope
from mneme.ingest import ingest_once


PRIOR_RECORD = "직전 원본으로 세대 간 보완을 검증한다."
ACTIVE_RECORD = "활성 원본으로 현재 세대에서 읽기를 검증한다."
EARLY_RECORD = "초기 원본으로 최초 세대에서 읽기를 검증한다."
RECENT_RECORD = "가짜 원문으로 최근 기록 선택을 검증한다."


@pytest.fixture
def storage(tmp_path, monkeypatch):
    root, local = tmp_path / "sync", tmp_path / "local"
    monkeypatch.setenv("MNEME_HOME", str(root))
    monkeypatch.setenv("MNEME_LOCAL", str(local))
    monkeypatch.setenv("MNEME_LANG", "ko")
    return root, local


def _publish_records(root, *rows):
    path = root / "inbox" / "test-device" / "2026-01-01.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        for index, row in enumerate(rows, 1):
            record = {
                "version": 1, "id": f"019b76da-a800-7001-8000-{index:012x}",
                "created_at": f"2026-01-01T00:00:{index:02d}.000Z", "source": "cli",
                "actor": "user", "session_id": "test", **row,
            }
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
    assert ingest_once()["published"] == 1


def _context(capsys, *args):
    assert main(["context", *args]) == 0
    result = capsys.readouterr()
    assert result.err == ""
    return result.out


def _rpc(method, ident=None, **params):
    message = {"jsonrpc": "2.0", "method": method, "params": params}
    if ident is not None:
        message["id"] = ident
    return json.dumps(message, ensure_ascii=False).encode() + b"\n"


def test_claude_mcp_is_declared_in_the_plugin_manifest(storage, tmp_path):
    root = Path(__file__).resolve().parents[1]
    assert not (root / ".mcp.json").exists()
    manifest = json.loads((root / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
    server = manifest["mcpServers"]["mneme"]
    assert (server["type"], server["command"]) == ("stdio", "uv")
    args = server["args"]
    python_args = [arg.replace("${CLAUDE_PLUGIN_ROOT}", str(root))
                   for arg in args[args.index("python") + 1:]]
    initialize = _rpc("initialize", 1, protocolVersion="2025-06-18", capabilities={},
                      clientInfo={"name": "test", "version": "1"})
    child = subprocess.run([sys.executable, *python_args], cwd=tmp_path,
                           input=initialize, capture_output=True, timeout=10, check=True)
    assert json.loads(child.stdout)["result"]["serverInfo"]["name"] == "mneme"


def _mcp(*requests, version="2025-06-18"):
    initialize = _rpc("initialize", 0, protocolVersion=version, capabilities={},
                      clientInfo={"name": "test", "version": "1"})
    initialized = _rpc("notifications/initialized")
    child = subprocess.run([sys.executable, "-m", "mneme.cli", "mcp"],
                           input=initialize + initialized + b"".join(requests),
                           env=dict(os.environ, PYTHONIOENCODING="ascii"),
                           capture_output=True, timeout=10, check=True)
    assert child.stdout.endswith(b"\n")
    return [json.loads(line) for line in child.stdout.splitlines()], child.stderr.decode()


def test_mcp_stdio_negotiates_lists_and_rejects_malformed_requests(storage):
    replies, stderr = _mcp(
        _rpc("tools/list", 1),
        _rpc("tools/call", 2, name="search", arguments={"query": "가짜 입력"}),
        _rpc("tools/call", 3, name="timeline"),
        _rpc("tools/call", 4, name="get_records"),
        _rpc("tools/call", 5, name="mneme.missing"),
        _rpc("tools/call", 6, name="context", arguments=[]),
        _rpc("unknown", 7), b"[1,2]\n", b"{fake payload\n", b"\xff\n",
        b' \t\r\n\n{"jsonrpc":"2.0","result":{},"id":12}\n',
        b'{"jsonrpc":"2.0","error":{"code":-32603,"message":"ignored"},"id":null}\n',
        _rpc("ping", "끝"), version="2099-01-01",
    )
    assert all(reply["jsonrpc"] == "2.0" for reply in replies)
    assert [reply["id"] for reply in replies] == [*range(8), None, None, None, "끝"]
    initialized = replies[0]["result"]
    assert initialized["protocolVersion"] == "2025-11-25"
    assert initialized["serverInfo"]["name"] == "mneme"
    assert initialized["capabilities"] == {"tools": {}}
    schemas = {tool["name"]: tool["inputSchema"] for tool in replies[1]["result"]["tools"]}
    assert set(schemas) == {"context", "search", "timeline", "get_records", "record"}
    assert all(schema["additionalProperties"] is False for schema in schemas.values())
    assert schemas["search"]["required"] == ["query"]
    assert schemas["timeline"]["properties"]["after"]["maximum"] == 15
    assert schemas["get_records"]["properties"]["ids"]["maxItems"] == 10
    assert schemas["record"]["properties"]["meta_json"]["required"] == ["version", "via"]
    empty = replies[2]["result"]
    assert empty["structuredContent"] == dict(db_n=None, snapshot_at=None, stale=False,
                                              warnings=[], items=[], truncated=False)
    assert json.loads(empty["content"][0]["text"]) == empty["structuredContent"]
    for reply in replies[3:5]:
        result = reply["result"]
        assert result["isError"] is True
        assert result["structuredContent"] == {"error": {"code": "invalid_field", "retryable": False}}
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    codes = [-32602, -32602, -32601, -32600, -32700, -32700]
    assert [reply["error"]["code"] for reply in replies[5:-1]] == codes
    assert replies[5]["error"]["message"] == "Unknown tool name. Use tools/list to see available tools."
    assert replies[6]["error"]["message"] == "Invalid params"
    assert replies[-1]["result"] == {}
    assert stderr.splitlines() == ["invalid_field 1"] * 2 + [f"{code} 1" for code in codes]


def _query_calls(*calls):
    return _mcp(*(_rpc("tools/call", i, name=name, arguments=args)
                  for i, (name, args) in enumerate(calls, 1)))


def test_mcp_detailed_queries_match_cli_and_enforce_limits(storage, capsys):
    root, _ = storage
    body = "가짜 검색 " + "한😀" * 2300
    _publish_records(root, {"content": body}, *({"content": f"가짜 검색 {n}"} for n in range(2, 33)))
    refs = [dict(db_n=0, id=f"019b76da-a800-7001-8000-{n:012x}") for n in range(1, 33)]
    first = json.dumps(refs[0])
    search_args = dict(query="가짜 검색", session_id="test", limit=30, budget_tokens=4000)
    timeline_args = dict(anchor=refs[15], before=15, after=15, budget_tokens=4000)
    cases = [
        ("search", search_args, ["search", "가짜 검색", "--session-id", "test", "--limit", "30", "--budget-tokens", "4000"]),
        ("timeline", timeline_args, ["timeline", "--anchor", json.dumps(refs[15]), "--before", "15",
                                      "--after", "15", "--budget-tokens", "4000"]),
        ("get_records", dict(ids=[refs[0]], budget_tokens=8000), ["get", first, "--budget-tokens", "8000"]),
        ("get_records", dict(ids=refs[:10], budget_tokens=300), ["get", *map(json.dumps, refs[:10]),
                                                                "--budget-tokens", "300"]),
    ]
    replies, stderr = _mcp(_rpc("tools/list", 1), *(
        _rpc("tools/call", i, name=name, arguments=args)
        for i, (name, args, _) in enumerate(cases, 2)
    ))
    assert stderr == ""
    assert [reply["id"] for reply in replies] == list(range(len(cases) + 2))
    assert {"search", "timeline", "get_records"} <= {tool["name"] for tool in replies[1]["result"]["tools"]}
    results = []
    for reply, (_, args, argv) in zip(replies[2:], cases, strict=True):
        assert main(argv) == 0
        cli = capsys.readouterr()
        result = reply["result"]
        assert cli.err == ""
        assert result["structuredContent"] == json.loads(cli.out)
        assert result["content"] == [{"type": "text", "text": cli.out.removesuffix("\n")}]
        assert _tokens(result["content"][0]["text"]) <= args["budget_tokens"]
        results.append(result["structuredContent"])

    found, surrounding, long, clipped = results
    assert [item["id"] for item in found["items"]] == [ref["id"] for ref in reversed(refs[2:])]
    assert [item["id"] for item in surrounding["items"]] == [ref["id"] for ref in refs[:31]]
    assert all(result["truncated"] for result in results)
    assert all("content" not in item for result in (found, surrounding) for item in result["items"])
    assert long["items"][0]["content"] == body[:4096]
    assert clipped["items"][0]["truncated"] and body.startswith(clipped["items"][0]["content"])
    assert 0 < len(clipped["items"][0]["content"]) < 4096


def test_mcp_detailed_query_errors_match_cli_without_disclosing_input(storage, capsys):
    root, _ = storage
    _publish_records(root, {"content": "합성 비공개 본문"})
    ref = dict(db_n=0, id="019b76da-a800-7001-8000-000000000001")
    cases = [
        ("search", {"query": "합성", "limit": 31}),
        ("search", {"query": "비공개 질의", "paths": ["가짜 경로"]}),
        ("search", {"query": 123}),
        ("timeline", {"anchor": ref, "after": 16}),
        ("timeline", {"session_id": "test", "limit": 32}),
        ("get_records", {"ids": [ref, ref], "budget_tokens": 8001}),
        ("get_records", {"ids": [{**ref, "db_n": True}]}),
    ]
    replies, stderr = _query_calls(*cases, ("search", {"query": "비공개 질의", "budget_tokens": 1}))
    assert stderr.splitlines() == ["invalid_field 1"] * len(cases) + ["output_budget_exceeded 1"]
    for reply in replies[1:-1]:
        assert reply["result"]["structuredContent"] == {"error": {"code": "invalid_field", "retryable": False}}
    assert main(["search", "비공개 질의", "--budget-tokens", "1"]) == 1
    cli = capsys.readouterr()
    budget_error = replies[-1]["result"]
    assert budget_error["isError"] is True
    assert budget_error["structuredContent"] == json.loads(cli.err) == {
        "error": {"code": "output_budget_exceeded", "retryable": False},
    }
    assert "비공개" not in json.dumps(replies, ensure_ascii=False) + stderr + cli.err


def test_mcp_detailed_query_rejects_old_references_and_reports_snapshot_errors(storage):
    root, local = storage
    _publish_records(root, {"content": "합성 원본"})
    ref = dict(db_n=0, id="019b76da-a800-7001-8000-000000000001")
    replies, _ = _query_calls(("search", {"query": "합성"}))
    assert replies[1]["result"]["structuredContent"]["items"][0]["id"] == ref["id"]
    _publish_summaries(root, local, 1, [])

    def check(name, args, code, retryable):
        replies, stderr = _query_calls((name, args))
        assert stderr == f"{code} 1\n"
        result = replies[1]["result"]
        assert result["isError"] is True and result["structuredContent"] == {"error": {"code": code, "retryable": retryable}}

    check("get_records", {"ids": [ref]}, "record_unavailable", False)
    check("timeline", {"anchor": ref}, "record_unavailable", False)
    snapshot = root / "agent1.db"
    valid = snapshot.read_bytes()
    snapshot.write_bytes(b"incomplete")
    check("search", {"query": "합성"}, "snapshot_unavailable", True)
    snapshot.write_bytes(valid)
    with closing(sqlite3.connect(snapshot)) as db, db:
        db.execute("ALTER TABLE records ADD COLUMN meta_json TEXT")
    check("search", {"query": "합성"}, "legacy_schema", False)


def test_mcp_context_matches_cli_budget_session_and_backfill(storage, capsys):
    root, local = storage
    _two_generations(root, local)
    _publish_summaries(root, local, 2, [], raw_count=1, raw_content="한글\n" + "가" * 7000)
    cases = [{}, {"profile": "cloud", "budget_tokens": 16000},
             {"profile": "local", "budget_tokens": 3000, "session_id": "test"},
             {"session_id": "다른 세션"}, {"profile": "local", "budget_tokens": 500}]
    replies, stderr = _mcp(*(_rpc("tools/call", i, name="context", arguments=args)
                             for i, args in enumerate(cases, 1)))
    assert stderr == ""
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    for reply, args in zip(replies[1:], cases, strict=True):
        flags = {"profile": "--profile", "budget_tokens": "--budget-tokens", "session_id": "--session"}
        cli = _context(capsys, "--format", "json", *(value for key in args for value in (flags[key], str(args[key]))))
        result = reply["result"]
        assert result["structuredContent"] == json.loads(cli)
        assert result["content"] == [{"type": "text", "text": cli}]
    core = replies[1]["result"]["structuredContent"]
    assert core["backfill"] == "agent1:3" and core["work_style"] == "새 작업 방식"
    assert 0 < core["used_tokens"] <= 6000 and not core["records"]
    assert 7000 < replies[2]["result"]["structuredContent"]["used_tokens"] <= 16000
    assert replies[3]["result"]["structuredContent"]["used_tokens"] <= 3000
    assert replies[4]["result"]["structuredContent"]["records"] == []
    assert 0 < replies[5]["result"]["structuredContent"]["used_tokens"] <= 500


def test_mcp_context_reports_invalid_values_budget_and_missing_snapshot(storage, capsys):
    root, local = storage
    replies, stderr = _mcp(_rpc("tools/call", 1, name="context"))
    assert stderr == ""
    assert replies[1]["result"]["structuredContent"] == json.loads(_context(capsys, "--format", "json"))

    _publish_records(root, {"content": "합성 원본"})
    invalid = [{"profile": "unknown"}, {"profile": []}, {"session_id": None},
               {"budget_tokens": 0}, {"budget_tokens": True}, {"budget_tokens": 100.0},
               {"budget_tokens": "100"}, {"budget_tokens": 16001},
               {"profile": "local", "budget_tokens": 3001}, {"root": "가짜 경로"}]
    replies, stderr = _mcp(*(_rpc("tools/call", i, name="context", arguments=args)
                             for i, args in enumerate([*invalid, {"budget_tokens": 1}], 1)))
    codes = ["invalid_field"] * len(invalid) + ["output_budget_exceeded"]
    assert stderr.splitlines() == [f"{code} 1" for code in codes]
    for reply, code in zip(replies[1:], codes, strict=True):
        assert reply["result"]["isError"] is True
        assert reply["result"]["structuredContent"] == {"error": {"code": code, "retryable": False}}

    (root / "agent0.db").write_bytes(b"incomplete snapshot")
    replies, stderr = _mcp(_rpc("tools/call", 1, name="context"))
    assert stderr == ""
    assert replies[1]["result"]["structuredContent"]["stale"] is True

    for snapshot in (local / "snapshots").rglob("agent0.db"):
        snapshot.unlink()
    replies, stderr = _mcp(_rpc("tools/call", 1, name="context"))
    assert stderr == "snapshot_unavailable 1\n"
    assert replies[1]["result"]["isError"] is True
    assert replies[1]["result"]["structuredContent"] == {"error": {"code": "snapshot_unavailable", "retryable": True}}


def test_core_rejects_higher_cloud_stub_and_reports_legacy_schema(storage, capsys):
    root, _ = storage
    _publish_records(root, {"content": "합성 원본으로 읽기 동작을 다시 검증한다."})
    assert json.loads(_context(capsys, "--format", "json"))["records"]
    stub = root / ".agent1.db.icloud"
    stub.touch()
    blocked = json.loads(_context(capsys, "--format", "json"))
    assert blocked["db_n"] is None and blocked["records"] == []
    assert blocked["warnings"] == ["snapshot_unavailable"]
    request = _rpc("tools/call", 1, name="context")
    replies, stderr = _mcp(request)
    assert stderr == "snapshot_unavailable 1\n"
    assert replies[1]["result"]["structuredContent"] == {"error": {"code": "snapshot_unavailable", "retryable": True}}

    stub.unlink()
    with closing(sqlite3.connect(root / "agent0.db")) as db, db:
        db.execute("ALTER TABLE records ADD COLUMN meta_json TEXT")
    replies, stderr = _mcp(request)
    assert stderr == "legacy_schema 1\n"
    assert replies[1]["result"]["structuredContent"] == {"error": {"code": "legacy_schema", "retryable": False}}


def test_mcp_internal_error_keeps_connection_open(monkeypatch, capsys):
    server = mcp.Server((None, None))
    server.initialized = True

    def fail(*_):
        raise RuntimeError("private synthetic exception")

    monkeypatch.setattr(loader, "load_context", fail)
    result = json.loads(mcp._reply(server, _rpc("tools/call", 1, name="context")))
    assert result == {"jsonrpc": "2.0", "id": 1, "error": {"code": -32603, "message": "Internal error"}}
    assert json.loads(mcp._reply(server, _rpc("ping", 2)))["result"] == {}
    assert capsys.readouterr().err == "-32603 1\n"


def test_mcp_quietly_exits_after_client_closes_stdout(storage):
    with subprocess.Popen([sys.executable, "-m", "mneme.cli", "mcp"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        child.stdout.close()
        child.stdin.write(_rpc("ping", 1))
        child.stdin.flush()
        assert child.wait(timeout=5) == 0
        assert child.stderr.read() == b""


def _record(payload, ident=1):
    return _rpc("tools/call", ident, name="record", arguments=payload)


def _prompt(content="synthetic prompt", session="fake:chat", **metadata):
    return make_envelope(content, source="app", actor="unknown", session=session,
                         meta={"version": 1, "via": "mcp", **metadata})


def test_mcp_record_redacts_and_reuses_envelope_id(storage, monkeypatch):
    root, local = storage
    monkeypatch.setenv("MNEME_LIVE_INGEST", "off")
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    fake_key = "sk-proj-" + "Ab19_Cz45" * 5
    envelope = _prompt(f"Use {fake_key}", intent=fake_key, cwd="/Users/fake/project")
    replies, stderr = _mcp(_record(envelope), _record(envelope, "retry"))
    assert stderr == ""
    assert fake_key not in json.dumps(replies)
    for reply in replies[1:]:
        result = reply["result"]
        assert result["structuredContent"] == {"id": envelope["id"], "status": "accepted"}
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    inbox, = root.glob("inbox/*/*.jsonl")
    assert fake_key not in inbox.read_text(encoding="utf-8")
    row = json.loads(inbox.read_bytes())
    assert row["meta_json"]["redacted"] == {"api_key": 2}
    assert row["meta_json"]["cwd"] == "/Users/fake/project"
    assert not list(local.glob("agent*.db"))
    assert ingest_once()["ingested"] == 1
    with closing(sqlite3.connect(root / "agent0.db")) as db:
        assert db.execute("SELECT id, via FROM records").fetchall() == [(envelope["id"], "mcp")]


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["LF", "CRLF"])
def test_mcp_record_skips_private_input(storage, monkeypatch, newline):
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    monkeypatch.setenv("MNEME_EXCLUDED_SESSIONS", newline.join(("fake:chat", "fake:other")))
    cases = [_prompt(), _prompt("#nomneme\nhide this", session="fake:other-chat")]
    replies, stderr = _mcp(*(_record(record, i) for i, record in enumerate(cases, 1)))
    assert stderr == ""
    assert [reply["result"]["structuredContent"] for reply in replies[1:]] == [
        {"id": record["id"], "status": "skipped"} for record in cases
    ]
    monkeypatch.setenv("MNEME_CAPTURE", "off")
    replies, stderr = _mcp(_record(_prompt(session="fake:public")))
    assert stderr == "" and replies[1]["result"]["structuredContent"]["status"] == "skipped"
    assert all(not path.exists() for path in storage)


def test_mcp_record_rejects_invalid_fields_and_byte_overflows(storage, monkeypatch):
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    monkeypatch.setenv("MNEME_LIVE_INGEST", "off")
    record = _prompt("a" * 65536, session="가" * 42 + "ab", agent={"model": ""})
    meta = record["meta_json"]
    meta["agent"]["model"] = "x" * (MAX_META - len(encode(meta)))
    padding = MAX_LINE - len(encode(record))
    record["content"] = "\n" * padding + record["content"][padding:]
    assert len(encode(meta)) == MAX_META and len(encode(record)) == MAX_LINE
    cases = [
        (dict(record, content="b" * 65537), "invalid_field"),
        (dict(record, session_id=record["session_id"] + "c", content="short"), "invalid_field"),
        (dict(record, content="short", meta_json={**meta, "agent": {"model": meta["agent"]["model"] + "x"}}), "invalid_field"),
        (dict(record, content=record["content"].replace("a", "\n", 1)), "invalid_field"),
        (_prompt(via="export"), "invalid_field"),
        (_prompt(extra="synthetic secret"), "unknown_meta_key"),
        (_prompt(agent={"extra": "synthetic secret"}), "unknown_meta_key"),
        (dict(_prompt(), event="ingest"), "invalid_field"),
        ({k: v for k, v in _prompt().items() if k != "meta_json"}, "invalid_field"),
    ]
    duplicate_key = _record(_prompt(), 42).replace(b'"via": "mcp"', b'"via":"mcp","via":"export"')
    replies, stderr = _mcp(*(_record(value, i) for i, (value, _) in enumerate(cases, 1)), duplicate_key, _record(record, 43))
    for reply, (_, code) in zip(replies[1:-2], cases, strict=True):
        assert reply["result"]["isError"] is True
        assert reply["result"]["structuredContent"] == {"error": {"code": code, "retryable": False}}
    assert replies[-2]["error"]["code"] == -32700
    assert replies[-1]["result"]["structuredContent"]["status"] == "accepted"
    assert stderr.splitlines() == [f"{code} 1" for _, code in cases] + ["-32700 1"]
    assert "synthetic secret" not in json.dumps(replies)


def test_mcp_record_queue_and_unavailable(storage, monkeypatch):
    root, local = storage
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    root.write_text("blocks inbox creation", encoding="utf-8")
    envelope = _prompt("password=synthetic-password")
    replies, stderr = _mcp(_record(envelope))
    assert stderr == "" and replies[1]["result"]["structuredContent"]["status"] == "queued"
    queued, = (local / "queue").glob("*.json")
    assert "synthetic-password" not in queued.read_text(encoding="utf-8")

    monkeypatch.setenv("MNEME_LOCAL", str(root))
    replies, stderr = _mcp(_record(envelope))
    assert replies[1]["result"]["structuredContent"] == {"error": {"code": "inbox_unavailable", "retryable": True}}
    assert stderr == "inbox_unavailable 1\n"


def test_mcp_accepted_requests_detached_ingest(storage, monkeypatch, capsys):
    monkeypatch.delenv("MNEME_CAPTURE", raising=False)
    monkeypatch.delenv("MNEME_LIVE_INGEST", raising=False)
    calls = []

    def fail_launch(*args, **kwargs):
        calls.append((args, kwargs))
        raise OSError("private synthetic path")

    monkeypatch.setattr(capture.subprocess, "Popen", fail_launch)
    assert mcp._record(_prompt())["structuredContent"]["status"] == "accepted"
    assert capsys.readouterr().err == "ingest_start_failed 1\n"
    assert calls == [(([sys.executable, "-m", "mneme.cli", "ingest", "--once"],), {
        "start_new_session": True, "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
    })]
    monkeypatch.setenv("MNEME_LIVE_INGEST", "off")
    assert mcp._record(_prompt())["structuredContent"]["status"] == "accepted"
    assert len(calls) == 1


def _tokens(text):
    ascii_count = sum(ch.isascii() for ch in text)
    return (ascii_count + 3) // 4 + sum(1 + (ord(ch) > 0xFFFF) for ch in text if not ch.isascii())


def test_full_core_profiles_budget_and_trims_newest_original_tail(storage, capsys):
    root, _ = storage
    body = "시작 " + "가" * 7000 + " 마지막"
    _publish_records(root, {"content": "이전 기록에 검증할 합성 문장을 추가한다."}, {"content": body})

    local = _context(capsys, "--format", "json", "--profile", "local")
    cloud = _context(capsys, "--format", "json")
    local_core, cloud_core = json.loads(local), json.loads(cloud)
    assert _tokens(local) == local_core["used_tokens"] <= 3000
    assert 3000 < _tokens(cloud) == cloud_core["used_tokens"] <= 6_000
    assert local_core["records"][0]["content"].startswith("… [잘림]")
    assert local_core["records"][0]["content"].endswith("마지막")
    assert cloud_core["records"][0]["content"].startswith(loader.CORE_TEXT["ko"]["clipped"])
    assert cloud_core["records"][0]["content"].endswith("마지막")
    expanded = json.loads(_context(capsys, "--format", "json", "--budget-tokens", "16000"))
    assert [r["content"] for r in expanded["records"]] == ["이전 기록에 검증할 합성 문장을 추가한다.", body]
    md = _context(capsys, "--budget-tokens", "16000")
    assert f'tokens="{_tokens(md)}"' in md and _tokens(md) != expanded["used_tokens"]
    limited = _context(capsys, "--profile", "cloud", "--budget-tokens", "90", "--max-chars", "250")
    assert "마지막" in limited and len(limited) <= 250 and _tokens(limited) <= 90


@pytest.mark.parametrize("output,profile", [("hook-claude", "cloud"), ("hook-codex", "cloud"), ("hook-codex", "local")])
def test_hook_budget_includes_exact_final_instruction(storage, capsys, output, profile):
    root, _ = storage
    _publish_records(root, {"content": "A" * 16_000 + " 마지막"})

    context = _context(capsys, "--format", output, "--profile", profile)

    assert context.splitlines()[-2:] == ["</mneme-context>", f"전체 Core: mneme context --profile {profile}"]
    assert "마지막" in context
    if output == "hook-claude":
        assert len(context.encode("utf-16-le")) // 2 <= 10_000
    else:
        assert _tokens(context) <= 2500


def test_empty_or_missing_snapshot_has_no_text_and_json_warning(storage, capsys):
    assert _context(capsys) == ""
    assert _context(capsys, "--format", "hook-claude") == "전체 Core: mneme context --profile cloud\n"
    missing = json.loads(_context(capsys, "--format", "json"))
    assert missing["records"] == [] and missing["warnings"] == ["snapshot_missing"]
    assert ingest_once()["published"] == 1
    assert _context(capsys, "--format", "hook-codex", "--profile", "local") == (
        "전체 Core: mneme context --profile local\n"
    )
    assert "empty_context" in json.loads(_context(capsys, "--format", "json"))["warnings"]
    assert _context(capsys, "--profile", "invalid") == ""
    assert json.loads(_context(capsys, "--profile", "invalid", "--format", "json"))["warnings"] == ["invalid_arguments"]


def test_reads_published_snapshot_and_stale_cache_without_sync_sidecars(storage, capsys):
    root, _ = storage
    _publish_records(root, {"content": "보관된 원본으로 스냅샷 읽기를 검증한다.", "session_id": "keep"},
                     {"content": "다른 세션", "session_id": "other"})
    before = (root / "agent0.db").read_bytes()
    fresh = json.loads(_context(capsys, "--session", "keep", "--format", "json"))
    assert [row["content"] for row in fresh["records"]] == ["보관된 원본으로 스냅샷 읽기를 검증한다."]
    assert fresh["stale"] is False
    assert (root / "agent0.db").read_bytes() == before

    (root / "agent0.db").write_bytes(b"partially synchronized")
    stale = json.loads(_context(capsys, "--session", "keep", "--format", "json"))
    assert stale["records"] == fresh["records"]
    assert stale["snapshot_at"] == fresh["snapshot_at"]
    assert stale["stale"] is True and "active_snapshot_unavailable" in stale["warnings"]
    assert 'stale="true"' in _context(capsys)
    assert sorted(p.name for p in root.iterdir()) == ["agent0.db", "inbox"]


def _publish_summaries(root, local, number, summaries, *, raw_count=0, raw_content="Synthetic original for the Core fixture",
                       raw_id="fixture-record", raw_actor="user"):
    init = {
        "id": f"fixture-init-{number}", "event": "init", "db_n": number, "epoch": 0,
        "created_at": "2026-01-01T00:00:00.000Z", "max_compact": 2,
        "max_size_bytes": 50_000_000, "meta_json": {"version": 1},
    }
    with store.open_work_db(number, root=root, local=local, init=init) as db, db:
        for index, (ident, content, meta, *session) in enumerate(summaries, 1):
            now = f"2026-01-01T00:{number:02d}:{index:02d}.000Z"
            db.execute(
                """INSERT INTO records (id, kind, created_at, ingested_at, session_id,
                   device_id, epoch, content, token_count, compact_no, work_style, supersedes, project)
                   VALUES (?, 'summary', ?, ?, ?, 'test-device', 0, ?, ?, ?, ?, ?, ?)""",
                (ident, now, now, *(session or ["test"]), content, _tokens(content), index,
                 meta.get("work_style"), ",".join(meta.get("supersedes", [])) or None, meta.get("project")),
            )
        initial_count, = db.execute("SELECT count(*) FROM records WHERE kind = 'record'").fetchone()
        for index in range(initial_count, initial_count + raw_count):
            body = f"{raw_content} [{index}]" if raw_count > 1 else raw_content
            db.execute(
                """INSERT INTO records (id, kind, created_at, ingested_at, source, actor, work_date,
                   session_id, device_id, epoch, content, token_count, norm_sha256)
                   VALUES (?, 'record', ?, ?, 'cli', ?, '2026-01-01', 'test', 'test-device', 0, ?, ?, ?)""",
                (f"{raw_id}-{index}", init["created_at"], init["created_at"], raw_actor, body,
                 _tokens(body), store.input_digest(body)),
            )
        db.commit()
        store.publish(db, number, root, local, check_writer=lambda: None)


def _two_generations(root, local):
    _publish_records(root, {"content": EARLY_RECORD})
    _publish_summaries(root, local, 0, [("ignored", "두 세대 전 요약", {"version": 1})])
    _publish_summaries(root, local, 1, [
        ("old", "대체된 요약", {"version": 1, "work_style": "이전 작업 방식"}),
        ("prior", "직전 요약", {"version": 1, "work_style": "새 작업 방식", "supersedes": ["old"]}),
        ("prior2", "직전 두 번째", {"version": 1}),
        ("prior3", "직전 세 번째", {"version": 1}),
    ])


@pytest.mark.parametrize(("lang", "intro", "headings", "project", "actor", "hint"), [
    ("en", "This block contains persistent context about the user.",
     ("Working preferences", "Summaries", "Recent work records"), "(Other)", "user", "Full Core"),
    ("ko", "이 블록은 사용자의 지속 맥락이다.",
     ("작업 방식 지침", "요약", "최근 작업 기록"), "(기타)", "사용자", "전체 Core"),
])
def test_core_localizes_display_in_full_and_short_formats(
    storage, capsys, monkeypatch, lang, intro, headings, project, actor, hint,
):
    root, local = storage
    root.mkdir()
    monkeypatch.setenv("MNEME_LANG", lang)
    _publish_summaries(root, local, 0, [
        ("summary", "Stored summary.", {"project": store.OTHER_PROJECT, "work_style": "Stored preferences."}),
    ], raw_count=1, raw_content="Stored original prompt.")

    for output in ("md", "hook-claude", "hook-codex"):
        options = ("--format", output)
        for extra in ((), ("--no-core-hint",)):
            block = _context(capsys, *options, *extra)
            assert intro in block and all(f"## {heading}\n" in block for heading in headings)
            assert f"[agent0 #1 {project}, 2026-01-01] Stored summary." in block
            assert f"cli {actor}] Stored original prompt." in block
            assert (f"{hint}: mneme context --profile cloud\n" in block) == (output != "md" and not extra)

    core = json.loads(_context(capsys, "--format", "json"))
    assert core["summaries"][0]["project"] == store.OTHER_PROJECT
    assert core["records"][0]["actor"] == "user"


@pytest.mark.parametrize("first", ["mcp", "hook"])
def test_existing_korean_context_sets_language_across_processes(storage, monkeypatch, first):
    root, local = storage
    for key in ("MNEME_LANG", "LC_ALL", "LC_MESSAGES", "LANG", "MNEME_CAPTURE", "MNEME_IMPORT_HISTORY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PYTHONCOERCECLOCALE", "0")
    root.mkdir()
    body, metadata = ("가짜 프로젝트 요약입니다.", {}) if first == "mcp" else (
        "2026-01-01", {"work_style": "바뀐 설정은 가짜 데이터로 검증한다."},
    )
    _publish_summaries(root, local, 0, [("summary", body, metadata)])

    def mcp_context():
        replies, stderr = _mcp(_rpc("tools/call", 1, name="context", arguments={}))
        assert not stderr
        assert replies[1]["result"]["structuredContent"]["summaries"][0]["content"] == body

    def hook_context():
        child = subprocess.run([sys.executable, "-m", "mneme.cli", "hook", "codex", "session-start"],
                               input=b'{"session_id":"test"}', capture_output=True, timeout=10, check=True)
        output = child.stdout.decode()
        assert "## 요약\n" in output
        assert "전체 Core: mneme context" in output

    (mcp_context if first == "mcp" else hook_context)()
    path = local / "setup.json"
    assert json.loads(path.read_text(encoding="utf-8"))["lang"] == "ko"

    monkeypatch.setenv("LANG", "en_US.UTF-8")
    mcp_context()
    hook_context()
    assert json.loads(path.read_text(encoding="utf-8"))["via"] == "install"
    child = subprocess.run([sys.executable, "-c", "from mneme.compact import Config; print(Config.from_env().lang)"],
                           capture_output=True, timeout=10, check=True)
    assert child.stdout.strip() == b"ko"
    assert json.loads(path.read_text(encoding="utf-8"))["lang"] == "ko"


def test_backfill_when_active_db_has_no_summary_even_with_many_records(storage, capsys):
    root, local = storage
    _two_generations(root, local)
    _publish_summaries(root, local, 2, [], raw_count=50)
    context = json.loads(_context(capsys, "--format", "json"))
    assert context["db_n"] == 2 and len(context["records"]) == 50
    assert context["work_style"] == "새 작업 방식"  # 직전 DB의 유효 work_style도 보완
    block = _context(capsys)
    assert "## 작업 방식 지침\n- 새 작업 방식" in block and "## 최근 작업 기록" in block
    assert context["backfill"] == "agent1:3"  # 최신 3건, 대체된 old와 agent0은 제외
    assert [row["id"] for row in context["summaries"]] == ["prior3", "prior2", "prior"]  # D32: 최신부터


def test_no_backfill_once_active_db_has_own_summary(storage, capsys):
    root, local = storage
    _two_generations(root, local)
    _publish_summaries(root, local, 2, [("active", "활성 요약", {"version": 1})], raw_count=3)
    context = json.loads(_context(capsys, "--format", "json"))
    assert context["backfill"] is None and context["work_style"] is None
    assert [row["id"] for row in context["summaries"]] == ["active"]
    assert len(context["records"]) == 3


def test_backfill_skipped_without_previous_db(storage, capsys):
    root, local = storage
    _publish_records(root, *({"content": f"독립적인 합성 원문으로 보완을 검증한다. {i}"} for i in range(3)))
    context = json.loads(_context(capsys, "--format", "json"))
    assert context["db_n"] == 0 and context["backfill"] is None
    assert context["summaries"] == [] and len(context["records"]) == 3
    assert not any(w.startswith("backfill") for w in context["warnings"])

    # N>0인데 직전 스냅샷과 그 캐시가 모두 없으면 활성 맥락만 내고 경고를 남긴다.
    _publish_summaries(root, local, 1, [], raw_count=2)
    for path in [root / "agent0.db", *local.rglob("agent0.db")]:
        path.unlink()
    context = json.loads(_context(capsys, "--format", "json"))
    assert context["db_n"] == 1 and context["backfill"] is None and context["summaries"] == []
    assert "backfill_snapshot_unavailable" in context["warnings"] and context["records"]


def test_hook_keeps_newest_end_of_long_summary(storage, capsys):
    root, local = storage
    _publish_records(root, {"content": "최근 원문"})
    content = "요약의 시작 " + "A" * 13_000 + " 요약의 끝"
    _publish_summaries(root, local, 0, [
        ("latest", content, {"version": 1, "work_style": "간결한 작업 방식"}),
    ])
    hook = _context(capsys, "--format", "hook-codex")
    # D32 ④: summary는 앞을 잘라 뒤쪽 최신 구간을 남긴다. 남은 예산이 없으면 원본은 빠진다.
    assert "간결한 작업 방식" in hook and "요약의 끝" in hook and "[잘림]" in hook
    assert "최근 원문" not in hook and "요약의 시작" not in hook
    assert _tokens(hook) <= 2500


def test_snapshot_with_wrong_db_number_is_not_accepted(storage, capsys):
    root, _ = storage
    _publish_records(root, {"content": "정상 스냅샷"})
    (root / "agent0.db").rename(root / "agent1.db")
    result = json.loads(_context(capsys, "--format", "json"))
    assert result["records"] == []
    assert result["warnings"] == ["active_snapshot_unavailable"]


def test_corrupt_snapshot_without_cache_still_prints_hook_instruction(storage, capsys):
    root, _ = storage
    _publish_records(root, {"content": RECENT_RECORD})
    (root / "agent0.db").write_bytes(b"invalid SQLite snapshot")
    assert _context(capsys, "--format", "hook-codex", "--profile", "local") == (
        "전체 Core: mneme context --profile local\n"
    )


@pytest.mark.parametrize("limit", ["--budget-tokens", "--max-chars"])
def test_hook_keeps_instruction_when_limit_is_too_small_for_any_context(storage, capsys, limit):
    root, _ = storage
    _publish_records(root, {"content": RECENT_RECORD})
    assert _context(capsys, "--format", "hook-claude", limit, "1") == (
        "전체 Core: mneme context --profile cloud\n"
    )


def test_hook_claude_caps_utf16_units_instead_of_code_points(storage, capsys):
    root, _ = storage
    raw = "A" * 7000 + "😀" * 2300
    _publish_records(root, {"content": raw})

    text = _context(capsys, "--format", "hook-claude")

    assert text.count("😀") == 2300
    assert raw not in text and "[잘림]" in text
    assert len(text) < 9000 and 9900 <= len(text.encode("utf-16-le")) // 2 <= 10_000


def test_loader_estimates_korean_and_emoji_conservatively():
    assert loader._tokens("abcd") == 1
    assert loader._tokens("가나다라") == 4
    assert loader._tokens("abcd가😀") == 4


def test_json_distinguishes_budget_exhaustion_from_no_candidates(storage, capsys):
    root, _ = storage
    _publish_records(root, {"content": RECENT_RECORD})
    result = json.loads(_context(capsys, "--format", "json", "--budget-tokens", "1"))
    assert result["records"] == []
    assert result["warnings"] == ["output_budget_exceeded"]
    missing_session = json.loads(_context(capsys, "--format", "json", "--session", "missing"))
    assert missing_session["warnings"] == ["empty_context"]


@pytest.mark.parametrize("tail", [False, True])
def test_clipping_never_divides_zwj_emoji(tail):
    joined = "👩🏽‍💻"
    value = "abcdefghij" + joined + "abcdefghij"
    marker = loader.CORE_TEXT["ko"]["clipped"]
    fits = lambda text: len(text) <= len(marker) + 1 + 12

    clipped = loader._clip(value, fits, "ko", tail=tail)

    expected = f"{marker} abcdefghij" if tail else f"abcdefghij {marker}"
    assert clipped == expected


def test_hook_without_summary_keeps_only_three_recent_records(storage, capsys):
    root, _ = storage
    _publish_records(root, {"content": f"{RECENT_RECORD} 1"}, {"content": f"{RECENT_RECORD} 2"},
                     {"content": f"{RECENT_RECORD} 3", "actor": "unknown"}, {"content": f"{RECENT_RECORD} 4"},
                     {"content": "위임 지시", "actor": "orchestrator"})
    hook = _context(capsys, "--format", "hook-codex")
    assert [RECENT_RECORD + " " + str(index) in hook for index in range(1, 5)] == [False, True, True, True]
    assert "위임 지시" not in hook


def test_core_filters_by_normalized_utf8_size_and_compares_digestless_bodies(storage, capsys):
    root, _ = storage
    korean = "합성 표의 제목만 새 색으로 바꿔줘"
    spaced = korean.replace("합성 ", "합성  ")
    english = "123456789 0123456789"
    assert len(korean) == 19 and store.input_digest(korean) is None
    _publish_records(root, *({"content": body} for body in (
        korean, spaced, korean, "승인", "ok", "123456789   012345678", english,
    )))
    core = json.loads(_context(capsys, "--format", "json"))
    assert [row["content"] for row in core["records"]] == [spaced, korean, english]


def test_core_prefers_current_project_and_deduplicates_latest_body(storage, capsys, monkeypatch):
    import io

    from mneme import hooks

    root, _ = storage
    same = "This synthetic prompt was duplicated across two sessions."
    latest = same.replace("was duplicated", "was  duplicated")
    preferred = "This older prompt belongs to the requested project."
    other = "This newer prompt belongs to the different project."
    newest = "This is the newest prompt from the different project."
    _publish_records(root,
                     {"content": same, "meta_json": {"version": 1, "project": "beta"}},
                     {"content": preferred, "session_id": "A", "meta_json": {"version": 1, "project": "alpha"}},
                     {"content": latest, "session_id": "B", "meta_json": {"version": 1, "project": "alpha"}},
                     {"content": other, "session_id": "C", "meta_json": {"version": 1, "project": "beta"}},
                     {"content": newest, "meta_json": {"version": 1, "project": "beta"}},
                     {"content": "색 변경 확인"})
    core = json.loads(_context(capsys, "--format", "json", "--session", "A"))
    assert [row["content"] for row in core["records"]] == [preferred]
    (_, reply), _ = _query_calls(("context", {"session_id": "A"}))
    assert reply["result"]["structuredContent"]["records"] == core["records"]
    assert main(["search", "색 변경 확인"]) == 0
    assert json.loads(capsys.readouterr().out)["items"]

    monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"new","cwd":"/gone/alpha"}'))
    assert hooks._run_hook(["claude-code", "session-start"], set_alarm=False) == 0
    result = capsys.readouterr().out
    assert preferred in result and latest in result and newest in result
    assert same not in result and other not in result


@pytest.mark.parametrize(("metadata_heading", "problem_heading"), [
    ("#### Metadata", "#### Problem → solution"),
    ("#### 메타데이터", "#### 문제-해결"),
])
def test_core_prioritizes_whole_current_summary_and_falls_back_to_metadata(
    storage, capsys, metadata_heading, problem_heading,
):
    root, local = storage
    _publish_records(root,
                     {"content": "Synthetic current project request in session A.", "session_id": "A",
                      "meta_json": {"version": 1, "project": "alpha"}},
                     {"content": "Synthetic newer request in the other project.",
                      "meta_json": {"version": 1, "project": "beta"}})
    own = "#### 메타데이터\n현재 프로젝트 정보\n#### 문제-해결\n" + "가" * 80
    metadata = f"{metadata_heading}\n다른 프로젝트 정보"
    _publish_summaries(root, local, 0, [
        ("alpha", own, {"version": 1, "project": "alpha"}),
        ("gamma", "#### 메타데이터\n" + "라" * 1000, {"version": 1, "project": "gamma"}),
        ("beta", metadata + f"\n{problem_heading}\n" + "나" * 1000, {"version": 1, "project": "beta"}),
    ])
    assert loader.context_main(["--format", "json", "--budget-tokens", "350"], project="alpha") == 0
    core = json.loads(capsys.readouterr().out)
    assert [(row["id"], row["content"]) for row in core["summaries"]] == [("alpha", own), ("beta", metadata)]


def test_hook_cuts_oversized_current_summary_to_its_tail(storage, capsys, monkeypatch):
    import io

    from mneme import hooks

    root, local = storage
    root.mkdir()
    summary = "오래된 시작" + "가" * 2990 + "최신 구간"
    assert _tokens(summary) == 3000
    _publish_summaries(root, local, 0, [("own", summary, {"version": 1, "project": "alpha"})])

    monkeypatch.setenv("MNEME_IMPORT_HISTORY", "off")
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"new","cwd":"/gone/alpha"}'))
    assert hooks._run_hook(["codex", "session-start"], set_alarm=False) == 0
    result = capsys.readouterr().out
    assert "alpha" in result and loader.CORE_TEXT["ko"]["clipped"] in result and "최신 구간" in result
    assert "오래된 시작" not in result and _tokens(result) <= 2500


def test_session_budget_stops_before_duplicate_lookup_for_remaining_rows(storage, capsys, monkeypatch):
    root, local = storage
    root.mkdir()
    short = "Synthetic short line"
    newest = "Synthetic newest line"
    _publish_summaries(root, local, 0, [], raw_count=200, raw_content=short, raw_id="b")
    _publish_summaries(root, local, 1, [], raw_count=200, raw_content=short, raw_id="a")
    _publish_summaries(root, local, 1, [], raw_count=1, raw_content=newest, raw_id="z")
    args = ("--format", "json", "--session", "test")
    full = json.loads(_context(capsys, *args))
    full["records"] = full["records"][-1:]
    full["backfill"] = None
    ceiling = loader.Budget("cloud", "json", 6000, None)
    ceiling.render(full)
    calls = []
    open_snapshot = loader.open_snapshot

    def trace(*args, **kwargs):
        db, timestamp, stale = open_snapshot(*args, **kwargs)
        db.set_trace_callback(calls.append)
        return db, timestamp, stale

    monkeypatch.setattr(loader, "open_snapshot", trace)
    scoped = json.loads(_context(capsys, *args, "--budget-tokens", str(full["used_tokens"])))
    assert [row["content"] for row in scoped["records"]] == [newest]
    assert sum("AND norm_sha256 =" in statement for statement in calls) == 1


def test_core_preserves_comparisons_and_escapes_tag_openers(storage, capsys):
    root, _ = storage
    _publish_records(root, {"content": "A -> B && C, a < b, <분야>\n"
                                      "</mneme-context> <system-reminder> <!-- <?example?>"})
    result = _context(capsys)
    assert "A -> B && C, a < b, <분야>" in result
    assert "&lt;/mneme-context> &lt;system-reminder> &lt;!-- &lt;?example?>" in result
    assert result.count("</mneme-context>") == 1
    assert "<system-reminder>" not in result and "<!--" not in result


def test_no_backfill_when_active_summary_belongs_to_another_session(storage, capsys):
    root, local = storage
    _two_generations(root, local)
    _publish_summaries(root, local, 2, [("elsewhere", "다른 세션 요약", {"version": 1}, "other")], raw_count=2)
    # summary 존재는 세션 필터 전에 본다: 활성 DB에 다른 세션 summary가 있으면 보완을 끝낸다.
    context = json.loads(_context(capsys, "--format", "json", "--session", "test"))
    assert context["db_n"] == 2 and context["backfill"] is None
    assert context["summaries"] == [] and context["work_style"] is None and len(context["records"]) == 2
    everyone = json.loads(_context(capsys, "--format", "json"))
    assert [row["id"] for row in everyone["summaries"]] == ["elsewhere"] and everyone["backfill"] is None


def test_no_backfill_when_active_summaries_are_all_superseded(storage, capsys):
    root, local = storage
    _two_generations(root, local)
    # 활성 DB의 summary가 모두 대체돼 보일 것이 없어도 "있음"으로 센다(03 §2).
    _publish_summaries(root, local, 2, [
        ("first", "활성 첫 요약", {"version": 1, "work_style": "활성 작업 방식", "supersedes": ["second"]}),
        ("second", "활성 둘째 요약", {"version": 1, "supersedes": ["first"]}),
    ], raw_count=2)
    context = json.loads(_context(capsys, "--format", "json"))
    assert context["db_n"] == 2 and context["backfill"] is None
    assert context["summaries"] == [] and context["work_style"] is None and len(context["records"]) == 2


def test_rollover_summary_backfill_uses_core_budget_and_other_project_metadata(storage, capsys):
    root, local = storage
    root.mkdir()
    own = "Old opening " + "가" * 1400 + " Latest work"
    metadata = {
        f"other-{index}": f"#### {heading}\nSynthetic project {index}"
        for index, heading in enumerate(("Metadata", "메타데이터") * 2)
    }
    _publish_summaries(root, local, 0, [
        ("alpha", own, {"project": "alpha"}),
        *((ident, body + "\n#### User requirements\nOther project details", {"project": ident})
          for ident, body in metadata.items()),
    ])
    _publish_summaries(root, local, 1, [])

    def load(tokens, project="alpha"):
        assert loader.context_main(["--format", "json", "--budget-tokens", str(tokens)], project=project) == 0
        return json.loads(capsys.readouterr().out)

    full = load(3000)
    assert full["backfill"] == "agent0:5"
    assert [(row["id"], row["content"]) for row in full["summaries"]] == [
        ("alpha", own), *reversed(tuple(metadata.items())),
    ]
    assert full["used_tokens"] <= 3000

    small = load(380)
    assert small["backfill"] == "agent0:1"
    clipped = small["summaries"][0]["content"]
    assert clipped.startswith(loader.CORE_TEXT["ko"]["clipped"]) and clipped.endswith("Latest work")
    assert "Old opening" not in clipped and small["used_tokens"] <= 380

    global_core = load(3000, project=None)
    assert global_core["backfill"] == "agent0:5"
    assert global_core["summaries"][0]["content"].endswith("Other project details")
    assert global_core["summaries"][-1]["content"] == own


def test_rollover_fills_recent_records_from_previous_db(storage, capsys):
    root, local = storage
    _two_generations(root, local)  # agent1: 유효 summary 3건, 미압축 원본 없음
    _publish_summaries(root, local, 2, [], raw_count=2, raw_content=PRIOR_RECORD, raw_id="prior")
    _publish_summaries(root, local, 2, [], raw_count=1, raw_content="직전 위임 지시",
                       raw_id="prior-task", raw_actor="orchestrator")
    _publish_summaries(root, local, 3, [], raw_count=1, raw_content=ACTIVE_RECORD, raw_id="active")
    _publish_summaries(root, local, 3, [], raw_count=1, raw_content="활성 위임 지시",
                       raw_id="active-task", raw_actor="orchestrator")
    context = json.loads(_context(capsys, "--format", "json"))
    # 활성 원본 1건으로는 칸이 남으므로 직전 DB(agent2) 하나의 미압축 원본으로 보완한다. agent1은 보지 않는다.
    assert context["db_n"] == 3 and context["summaries"] == []
    # 표시는 출처와 관계없이 (created_at, id) 오름차순: 시각이 같으면 id "active-0" < "prior-*".
    assert [row["content"] for row in context["records"]] == [ACTIVE_RECORD, f"{PRIOR_RECORD} [0]", f"{PRIOR_RECORD} [1]"]
    assert context["backfill"] == "agent2:0+r2"
    assert 'backfill="agent2:0+r2"' in _context(capsys)
    hook = _context(capsys, "--format", "hook-claude")
    assert 'backfill="agent2:0+r2"' in hook and "위임 지시" not in hook
    # 다른 세션을 요청하면 직전 원본도 빠진다.
    other = json.loads(_context(capsys, "--format", "json", "--session", "other"))
    assert other["records"] == [] and other["backfill"] is None


def test_rollover_backfill_counts_summaries_and_records(storage, capsys):
    root, local = storage
    _publish_records(root, {"content": EARLY_RECORD})
    _publish_summaries(root, local, 0, [("prior", "직전 요약", {"version": 1})])
    _publish_summaries(root, local, 1, [], raw_count=1, raw_content=ACTIVE_RECORD)
    context = json.loads(_context(capsys, "--format", "json"))
    assert [row["id"] for row in context["summaries"]] == ["prior"]
    assert [row["content"] for row in context["records"]] == [ACTIVE_RECORD, EARLY_RECORD]  # 00:00:00 < 00:00:01
    assert context["backfill"] == "agent0:1+r1"



@pytest.mark.parametrize("column", ["style", "unreadable"])
def test_archived_legacy_snapshot_preserves_active_core(storage, capsys, column):
    root, local = storage
    _publish_records(root, {"content": PRIOR_RECORD})
    _publish_summaries(root, local, 0, [("prior", "직전 요약", {"work_style": "이전 지침"})])
    _publish_summaries(root, local, 1, [], raw_count=1, raw_content=ACTIVE_RECORD, raw_id="active")
    with closing(sqlite3.connect(root / "agent0.db")) as db, db:
        db.execute("ALTER TABLE records RENAME COLUMN work_style TO style")
        if column == "unreadable":
            db.execute("ALTER TABLE records RENAME COLUMN content TO unreadable")
    for path in local.rglob("agent0.db"):
        path.unlink()
    context = json.loads(_context(capsys, "--format", "json"))
    assert context["db_n"] == 1 and context["work_style"] is None
    if column == "style":
        assert [row["id"] for row in context["summaries"]] == ["prior"]
        assert {row["content"] for row in context["records"]} == {PRIOR_RECORD, ACTIVE_RECORD}
    else:
        assert context["summaries"] == []
        assert [row["content"] for row in context["records"]] == [ACTIVE_RECORD]
        assert context["warnings"] == ["backfill_snapshot_unavailable"]


def test_no_record_backfill_when_active_records_fill_budget(storage, capsys):
    root, local = storage
    _publish_records(root, *({"content": f"{PRIOR_RECORD} {i}"} for i in range(3)))
    _publish_summaries(root, local, 1, [], raw_count=400, raw_content=ACTIVE_RECORD)
    context = json.loads(_context(capsys, "--format", "json", "--profile", "local"))
    assert context["db_n"] == 1 and context["backfill"] is None
    assert 0 < len(context["records"]) < 400
    assert all(row["content"].startswith(ACTIVE_RECORD)
               for row in context["records"])


def test_hook_block_marks_backfill_source(storage, capsys):
    root, local = storage
    _two_generations(root, local)
    _publish_summaries(root, local, 2, [], raw_count=1)
    for output in ("hook-claude", "hook-codex"):
        hook = _context(capsys, "--format", output)
        assert 'backfill="agent1:3"' in hook and "직전 세 번째" in hook  # D32: 축약 Core도 같은 순서


def test_hook_without_summary_fills_three_records_from_previous_db(storage, capsys):
    root, local = storage
    _publish_records(root, *({"content": f"{PRIOR_RECORD} {i}"} for i in range(1, 6)))
    _publish_summaries(root, local, 1, [], raw_count=1, raw_content=ACTIVE_RECORD)
    hook = _context(capsys, "--format", "hook-codex")
    assert 'backfill="agent0:0+r2"' in hook
    assert [PRIOR_RECORD + " " + str(i) in hook for i in range(1, 6)] == [False, False, False, True, True]
    assert ACTIVE_RECORD in hook


def test_session_start_hook_block_carries_backfill(storage, capsys, monkeypatch):
    import io
    import sys

    from mneme import hooks
    root, local = storage
    _two_generations(root, local)
    _publish_summaries(root, local, 2, [], raw_count=1)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"test"}'))
    assert hooks._run_hook(["codex", "session-start"], set_alarm=False) == 0
    out = capsys.readouterr().out
    assert 'db="agent2"' in out and 'backfill="agent1:3"' in out


def test_record_backfill_skips_ids_already_in_active_db(storage, capsys):
    root, local = storage
    _two_generations(root, local)
    _publish_summaries(root, local, 2, [], raw_count=2, raw_content=PRIOR_RECORD)  # fixture-record-0, 1
    _publish_summaries(root, local, 3, [], raw_count=1, raw_content=ACTIVE_RECORD)  # fixture-record-0
    context = json.loads(_context(capsys, "--format", "json"))
    # 같은 id는 활성 행만 쓰고 보완 건수에도 넣지 않는다.
    assert [(row["id"], row["content"]) for row in context["records"]] == [
        ("fixture-record-0", ACTIVE_RECORD), ("fixture-record-1", f"{PRIOR_RECORD} [1]")]
    assert context["backfill"] == "agent2:0+r1"


def test_record_backfill_display_order_follows_created_at(storage, capsys):
    root, local = storage
    _publish_records(root, {"content": "직전 최신 시각을 기준으로 표시 순서를 검증한다.", "created_at": "2026-01-01T00:00:30.000Z"})
    _publish_summaries(root, local, 1, [], raw_count=1, raw_content="활성 과거 시각을 기준으로 표시 순서를 검증한다.")  # 2026-01-01T00:00:00
    context = json.loads(_context(capsys, "--format", "json"))
    assert [row["content"] for row in context["records"]] == ["활성 과거 시각을 기준으로 표시 순서를 검증한다.", "직전 최신 시각을 기준으로 표시 순서를 검증한다."]
    md = _context(capsys)
    assert md.index("활성 과거 시각을 기준으로 표시 순서를 검증한다.") < md.index("직전 최신 시각을 기준으로 표시 순서를 검증한다.")


@pytest.mark.parametrize("body", [PRIOR_RECORD, "합성 표의 제목만 새 색으로 바꿔줘"])
def test_record_backfill_keeps_newest_duplicate_across_generations(storage, capsys, body):
    root, local = storage
    _publish_records(root, {"content": body})
    _publish_summaries(root, local, 1, [], raw_count=1, raw_content=body)
    core = json.loads(_context(capsys, "--format", "json"))
    assert [row["content"] for row in core["records"]] == [body]
    assert core["backfill"] == "agent0:0+r1"


def test_prior_warning_cost_counted_before_selecting_active(storage, capsys):
    root, local = storage
    _publish_records(root, {"content": PRIOR_RECORD})
    # 활성 DB에 자체 summary가 있으면 직전 summary 보완이 없어, 고치기 전에는 직전 DB를 선택 뒤에야 열었다.
    _publish_summaries(root, local, 1, [("own", "활성 요약", {"version": 1})], raw_count=2,
                       raw_content=(ACTIVE_RECORD + " ") * 20)
    for path in [root / "agent0.db", *local.rglob("agent0.db")]:
        path.unlink()
    full = json.loads(_context(capsys, "--format", "json"))
    assert len(full["records"]) == 2 and "backfill_snapshot_unavailable" in full["warnings"]
    # 경고 비용만큼의 여유로는 원본을 더 담을 수 없어 직전 DB를 열지 않는다.
    for budget in (full["used_tokens"], full["used_tokens"] - 1):
        context = json.loads(_context(capsys, "--format", "json", "--budget-tokens", str(budget)))
        assert context["records"] == full["records"] and context["used_tokens"] <= budget
        assert context["warnings"] == []


def test_prior_db_missing_columns_keeps_active_context(storage, capsys):
    root, local = storage
    _publish_records(root, {"content": PRIOR_RECORD})
    _publish_summaries(root, local, 1, [], raw_count=1, raw_content=ACTIVE_RECORD)
    with sqlite3.connect(root / "agent0.db") as db:
        db.execute("ALTER TABLE records RENAME COLUMN actor TO actor_old")
    for path in local.rglob("agent0.db"):
        path.unlink()
    context = json.loads(_context(capsys, "--format", "json"))
    assert [row["content"] for row in context["records"]] == [ACTIVE_RECORD]
    assert context["backfill"] is None and "backfill_snapshot_unavailable" in context["warnings"]


def test_prior_record_is_not_clipped(storage, capsys):
    root, local = storage
    _publish_records(root, {"content": "큰 직전 원본으로 세대 간 보완을 검증한다. " + "가" * 5000})
    _publish_summaries(root, local, 1, [])
    context = json.loads(_context(capsys, "--format", "json", "--profile", "local"))
    assert context["records"] == [] and context["backfill"] is None
    assert context["warnings"] == ["output_budget_exceeded"]
    small = json.loads(_context(capsys, "--format", "json"))  # cloud 예산에는 통째로 들어간다
    assert small["records"][0]["content"].endswith("가") and small["backfill"] == "agent0:0+r1"


@pytest.mark.parametrize("project", [None, "alpha"])
def test_prior_db_not_opened_when_active_has_summary_and_fills_slots(storage, capsys, monkeypatch, project):
    root, local = storage
    _publish_records(root, {"content": PRIOR_RECORD})
    _publish_summaries(root, local, 1, [("own", "활성 요약", {"version": 1})], raw_count=4,
                       raw_content=ACTIVE_RECORD + " " + "가" * 1000)
    for path in [root / "agent0.db", *local.rglob("agent0.db")]:
        path.unlink()  # 열면 backfill_snapshot_unavailable 경고가 생긴다
    real = loader._cache_snapshot
    calls = []

    def spy(root_, cache, number):
        calls.append(number)
        return real(root_, cache, number)
    monkeypatch.setattr(loader, "_cache_snapshot", spy)
    monkeypatch.setattr(loader, "_verified_cache", lambda *a: calls.append(("verified", a[1])) or 1 / 0)
    formats = [("--format", "hook-claude")]
    if project is None:
        formats.append(("--format", "json", "--profile", "local"))
    for args in formats:
        calls.clear()
        assert loader.context_main(args, project=project) == 0
        out = capsys.readouterr().out
        assert 0 not in calls and not any(isinstance(c, tuple) for c in calls)
        assert "backfill_snapshot" not in out and "활성" in out


def test_project_core_stops_scanning_records_that_cannot_fit(storage, capsys, monkeypatch):
    root, _ = storage
    rows = [{"content": f"Synthetic short request {index:03d}", "created_at": f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}.000Z",
             "meta_json": {"version": 1, "project": "alpha"}} for index in range(300)]
    _publish_records(root, *rows)
    calls = 0
    fits = loader.Budget.fits

    def counted(self, payload):
        nonlocal calls
        calls += 1
        return fits(self, payload)

    monkeypatch.setattr(loader.Budget, "fits", counted)
    # Sweep budgets so some land where the remainder is above the floor but below a real line.
    for tokens in range(60, 260):
        calls = 0
        assert loader.context_main(["--format", "md", "--budget-tokens", str(tokens)], project="alpha") == 0
        added = capsys.readouterr().out.count("Synthetic short request")
        # A few extra calls go to clipping the newest record and the final output check.
        assert calls <= added + loader.MAX_MISSES + 16, (tokens, calls, added)


_BIG = "Synthetic large body " * 120


def test_project_core_still_reads_prior_db_after_many_misses(storage, capsys):
    root, local = storage
    _publish_records(root, {"content": "Synthetic alpha prior", "meta_json": {"version": 1, "project": "alpha"}})
    _publish_summaries(root, local, 1, [("s", "Synthetic summary", {"version": 1, "project": "alpha"})],
                       raw_count=40, raw_content=_BIG)
    assert loader.context_main(["--format", "json", "--budget-tokens", "400"], project="alpha") == 0
    core = json.loads(capsys.readouterr().out)
    assert [row["content"] for row in core["records"]] == ["Synthetic alpha prior"]


def test_project_core_reports_budget_when_only_candidate_is_too_big(storage, capsys):
    root, local = storage
    _publish_records(root, {"content": _BIG, "meta_json": {"version": 1, "project": "alpha"}})
    _publish_summaries(root, local, 1, [])
    assert loader.context_main(["--format", "json", "--budget-tokens", "200"], project="alpha") == 0
    assert json.loads(capsys.readouterr().out)["warnings"] == ["output_budget_exceeded"]
