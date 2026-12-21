"""Local MCP tools over newline-delimited JSON-RPC."""
import errno
import json
import os
import sys

from . import capture, loader, query, store
from .envelope import ACTORS, FIELDS, REDACTION_KINDS, UUID7, VIA, _reject_constant, _unique_object, encode, validate

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18")
TEXT = {"type": "string"}


def _integer(minimum, maximum, default):
    return {"type": "integer", "minimum": minimum, "maximum": maximum, "default": default}


def _object(properties, required=()):
    schema = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return schema


_REFERENCE = _object({
    "db_n": {"type": "integer", "minimum": 0},
    "id": {**TEXT, "pattern": f"^{UUID7.pattern}$"},
}, ("db_n", "id"))
_UTC = {**TEXT, "format": "date-time", "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$"}
_FILTERS = {
    "scope": {**TEXT, "enum": ["active", "previous_summary"], "default": "active"},
    "agent": TEXT,
    "project": TEXT,
    "actor": {**TEXT, "enum": list(ACTORS)},
    "via": {**TEXT, "enum": list(VIA)},
    "session_id": TEXT,
    "work_date": {**TEXT, "format": "date"},
    "from": _UTC,
    "to": _UTC,
}

TOOLS = [
    {
        "name": "context",
        "description": "Load the current Core, optionally prioritizing a session's project.",
        "inputSchema": {
            **_object({
                "profile": {**TEXT, "enum": list(loader.PROFILES), "default": "cloud"},
                "budget_tokens": {"type": "integer", "minimum": 1, "maximum": loader.MAX_BUDGETS["cloud"]},
                "session_id": TEXT,
            }),
            "if": {"required": ["profile"], "properties": {"profile": {"const": "local"}}},
            "then": {"properties": {"budget_tokens": {"maximum": loader.PROFILES["local"]}}},
        },
    },
    {
        "name": "search",
        "description": "Find recent record metadata by literal substring.",
        "inputSchema": _object({
            **_FILTERS,
            "query": {**TEXT, "minLength": 1, "maxLength": 256, "pattern": r"\S"},
            "limit": _integer(1, 30, 10),
            "budget_tokens": _integer(1, 4000, 2000),
        }, ("query",)),
    },
    {
        "name": "timeline",
        "description": "List metadata around an anchor or for a session or work date.",
        "inputSchema": {
            **_object({
                **_FILTERS,
                "anchor": _REFERENCE,
                "before": _integer(0, 15, 5),
                "after": _integer(0, 15, 5),
                "limit": _integer(1, 31, 15),
                "budget_tokens": _integer(1, 4000, 2000),
            }),
            "if": {"required": ["anchor"]},
            "then": {"not": {"required": ["limit"]}},
            "else": {
                "anyOf": [{"required": ["session_id"]}, {"required": ["work_date"]}],
                "not": {"anyOf": [{"required": ["before"]}, {"required": ["after"]}]},
            },
        },
    },
    {
        "name": "get_records",
        "description": "Read selected records by reference in the requested order.",
        "inputSchema": _object({
            **_FILTERS,
            "ids": {"type": "array", "items": _REFERENCE, "minItems": 1, "maxItems": 10, "uniqueItems": True},
            "budget_tokens": _integer(1, 8000, 3000),
        }, ("ids",)),
    },
    {
        "name": "record",
        "description": "Capture one prompt. Reuse its envelope and UUIDv7 when retrying.",
        "inputSchema": _object({
            "version": {"type": "integer", "const": 1},
            "id": _REFERENCE["properties"]["id"],
            "created_at": _UTC,
            "source": {**TEXT, "enum": ["cli", "app", "mobile", "web"]},
            "actor": _FILTERS["actor"],
            "session_id": {**TEXT, "minLength": 1, "description": "At most 128 UTF-8 bytes."},
            "content": {**TEXT, "minLength": 1, "description": "At most 65,536 UTF-8 bytes."},
            "meta_json": _object({
                "version": {"type": "integer", "const": 1},
                "via": {**TEXT, "const": "mcp"},
                "project": TEXT,
                "cwd": TEXT,
                "agent": _object({**dict.fromkeys(store.AGENT_FIELDS, TEXT), "is_sidechain": {"type": "boolean"}}),
                "tags": {"type": "array", "items": TEXT, "maxItems": 32, "uniqueItems": True},
                "intent": TEXT,
                "redacted": _object(dict.fromkeys(sorted(REDACTION_KINDS), {"type": "integer", "minimum": 1})),
            }, ("version", "via")),
        }, (*sorted(FIELDS), "meta_json")),
    },
]
TOOL_NAMES = {tool["name"] for tool in TOOLS}
QUERY_TOOLS = {"search": query.search, "timeline": query.timeline, "get_records": query.get_records}
RPC_MESSAGES = {
    -32700: "Parse error",
    -32600: "Invalid request",
    -32601: "Method not found",
    -32602: "Invalid params",
    -32603: "Internal error",
}


def _log(code):
    print(f"{code} 1", file=sys.stderr)


def _tool_result(payload, *, text=None):
    return {
        "content": [{"type": "text", "text": encode(payload).decode() if text is None else text}],
        "structuredContent": payload,
    }


def _tool_error(code, *, retryable=False):
    _log(code)
    result = _tool_result({"error": {"code": code, "retryable": retryable}})
    return dict(result, isError=True)


def _context(arguments, paths):
    if arguments.keys() - {"profile", "budget_tokens", "session_id"}:
        return _tool_error("invalid_field")
    profile = arguments.get("profile", "cloud")
    if not isinstance(profile, str) or profile not in loader.PROFILES:
        return _tool_error("invalid_field")
    ceiling = loader.MAX_BUDGETS[profile]
    tokens = arguments.get("budget_tokens", loader.PROFILES[profile])
    session = arguments.get("session_id")
    if type(tokens) is not int or not 1 <= tokens <= ceiling:
        return _tool_error("invalid_field")
    if "session_id" in arguments:
        if not isinstance(session, str):
            return _tool_error("invalid_field")
        try:
            session.encode()
        except UnicodeError:
            return _tool_error("invalid_field")
    if paths is None:
        return _tool_error("snapshot_unavailable", retryable=True)

    budget = loader.Budget(profile, "json", tokens, None)
    try:
        payload = loader.load_context(*paths, session, budget)
        text = budget.render(payload)
    except store.LegacySchemaError:
        return _tool_error("legacy_schema")
    except loader.SNAPSHOT_ERRORS:
        return _tool_error("snapshot_unavailable", retryable=True)
    unavailable = {"active_snapshot_unavailable", "active_snapshot_changed"}
    if payload["db_n"] is None and unavailable.intersection(payload["warnings"]):
        return _tool_error("snapshot_unavailable", retryable=True)
    if "output_budget_exceeded" in payload["warnings"] or loader._tokens(text) > tokens:
        return _tool_error("output_budget_exceeded")
    return _tool_result(payload, text=text)


def _record(arguments):
    try:
        validate(arguments)
    except (ValueError, RecursionError):
        return _tool_error("invalid_field")
    if arguments.get("meta_json", {}).get("via") != "mcp":
        return _tool_error("invalid_field")
    try:
        store.record_metadata(arguments)
    except ValueError:
        return _tool_error("unknown_meta_key")
    try:
        status = capture.record(arguments)
    except (ValueError, RecursionError):
        return _tool_error("invalid_field")
    except OSError:
        return _tool_error("inbox_unavailable", retryable=True)
    if status == "accepted":
        try:
            capture.request_ingest()
        except OSError:
            _log("ingest_start_failed")
    return _tool_result({"id": arguments["id"], "status": status})


class RpcError(Exception):
    pass


class Server:
    def __init__(self, paths):
        self.paths = paths
        self.initialized = False

    def request(self, method, params):
        if not isinstance(params, dict):
            raise RpcError(-32602)
        if method == "ping":
            return {}
        if method == "initialize":
            requested = params.get("protocolVersion")
            client = params.get("clientInfo")
            if (self.initialized or not isinstance(requested, str) or not requested
                    or not isinstance(params.get("capabilities"), dict) or not isinstance(client, dict)
                    or not all(isinstance(client.get(key), str) and client[key] for key in ("name", "version"))):
                raise RpcError(-32602)
            self.initialized = True
            return {
                "protocolVersion": requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "serverInfo": {"name": "mneme", "version": "0.1.5"},
                "capabilities": {"tools": {}},
            }
        if method not in ("tools/list", "tools/call"):
            raise RpcError(-32601)
        if not self.initialized:
            raise RpcError(-32600)
        if method == "tools/list":
            if params.keys() - {"_meta"}:
                raise RpcError(-32602)  # This server issues no pagination cursors.
            return {"tools": TOOLS}
        name = params.get("name")
        arguments = params.get("arguments", {})
        if (params.keys() - {"name", "arguments", "_meta"} or not isinstance(name, str)
                or not isinstance(arguments, dict)):
            raise RpcError(-32602)
        if name not in TOOL_NAMES:
            raise RpcError(-32602, "Unknown tool name. Use tools/list to see available tools.")
        if name == "context":
            return _context(arguments, self.paths)
        if name == "record":
            return _record(arguments)
        if "paths" in arguments:
            return _tool_error("invalid_field")
        if self.paths is None:
            return _tool_error("snapshot_unavailable", retryable=True)
        try:
            return _tool_result(QUERY_TOOLS[name](paths=self.paths, **arguments))
        except query.QueryError as error:
            return _tool_error(error.code, retryable=error.retryable)


def _valid_id(value):
    if type(value) is int:
        return True
    if not isinstance(value, str):
        return False
    try:
        value.encode()
    except UnicodeError:
        return False
    return True


def _rpc_error(ident, code, message=None):
    _log(code)
    return encode({"jsonrpc": "2.0", "id": ident,
                   "error": {"code": code, "message": message or RPC_MESSAGES[code]}})


def _reply(server, line):
    try:
        message = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return _rpc_error(None, -32700)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _rpc_error(None, -32600)
    if "method" not in message and ("result" in message or "error" in message):
        return None  # A response never gets another response.
    if (not isinstance(message.get("method"), str)
            or ("id" in message and not _valid_id(message["id"]))):
        return _rpc_error(None, -32600)
    if "id" not in message:
        return None  # Notifications, including notifications/initialized, have no reply.
    ident = message["id"]
    try:
        result = server.request(message["method"], message.get("params", {}))
        return encode({"jsonrpc": "2.0", "id": ident, "result": result})
    except RpcError as error:
        return _rpc_error(ident, *error.args)
    except Exception:
        return _rpc_error(ident, -32603)


def main(argv):
    if argv:
        _log(-32602)
        return 2
    try:
        paths = loader.context_paths()
    except (OSError, ValueError, RuntimeError):
        paths = None
    server = Server(paths)
    try:
        for line in sys.stdin.buffer:
            if not line.strip(b" \t\r\n"):
                continue
            reply = _reply(server, line)
            if reply is not None:
                sys.stdout.buffer.write(reply + b"\n")
                sys.stdout.buffer.flush()
    except OSError as error:
        # Windows pipes can report EINVAL when the reader has disconnected.
        if not isinstance(error, BrokenPipeError) and not (os.name == "nt" and error.errno == errno.EINVAL):
            raise
        # Interpreter shutdown may retry flushing the buffered response.
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
    finally:
        query.close_search_index()
    return 0
