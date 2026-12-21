"""Source evidence shared by live hooks and transcript imports."""
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path


def claude_home():
    return Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()


def codex_home():
    return Path(os.getenv("CODEX_HOME") or Path.home() / ".codex").expanduser()


def codex_db(path, *, timeout=5):
    return closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=timeout))


def threads(root, session=None, *, timeout=5):
    path = root / "state_5.sqlite"
    if not path.is_file() or path.is_symlink():
        return {}
    with codex_db(path, timeout=timeout) as db:
        db.row_factory = sqlite3.Row
        columns = {row["name"] for row in db.execute("PRAGMA table_info(threads)")}
        fields = [key for key in ("id", "source", "originator", "cwd", "model") if key in columns]
        if "id" not in fields:
            raise sqlite3.DatabaseError("Missing threads.id")
        sql = "SELECT " + ",".join(fields) + " FROM threads"
        rows = db.execute(sql + " WHERE id=?", (session,)) if session else db.execute(sql)
        return {row["id"]: dict(row) for row in rows}


def signals(channel, data):
    agent = {"name": channel}
    for key, alias in (("model", "model"), ("turn_id", "turnId"), ("prompt_id", "promptId")):
        value = data.get(key, data.get(alias))
        if isinstance(value, str):
            agent[key] = value
    actor = "unknown"
    if channel == "claude-code":
        origin = data.get("turnOrigin", data.get("turn_origin"))
        if origin in ("system", "task_notification", "plugin", "auto_continuation"):
            return None, agent
        if isinstance(origin, str):
            agent["turn_origin"] = origin
        source = data.get("promptSource", data.get("prompt_source"))
        if isinstance(source, str):
            agent["prompt_source"] = source
        side = data.get("isSidechain", data.get("is_sidechain"))
        if isinstance(side, bool):
            agent["is_sidechain"] = side
        if side is True or origin == "peer":
            actor = "orchestrator"
        elif origin == "human":
            actor = "user"
    else:
        if isinstance(data.get("originator"), str):
            agent["originator"] = data["originator"]
        source = data.get("source", data.get("thread_source"))
        if isinstance(source, dict):
            source = json.dumps(source, separators=(",", ":"))
        if isinstance(source, str):
            agent["thread_source"] = source
            if source.lstrip().startswith("{"):
                try:
                    if "subagent" in json.loads(source):
                        actor = "orchestrator"
                except (ValueError, RecursionError):
                    pass
        # D28: Codex Desktop input is typed by the user; codex-tui and others stay unknown.
        if actor == "unknown" and agent.get("originator") == "Codex Desktop":
            actor = "user"
    return actor, agent
