PRAGMA journal_mode = DELETE;
PRAGMA foreign_keys = ON;

BEGIN;

CREATE TABLE IF NOT EXISTS records (
    id TEXT NOT NULL PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('record', 'summary')),
    created_at TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    source TEXT CHECK (source IN ('cli', 'app', 'mobile', 'web')),
    actor TEXT CHECK (actor IN ('user', 'orchestrator', 'unknown')),
    session_id TEXT,
    work_date TEXT,
    project TEXT,
    device_id TEXT NOT NULL,
    epoch INTEGER NOT NULL CHECK (epoch >= 0),
    content TEXT NOT NULL CHECK (length(content) > 0),
    token_count INTEGER NOT NULL CHECK (token_count >= 0),
    compacted INTEGER NOT NULL DEFAULT 0 CHECK (compacted IN (0, 1)),
    summary_id TEXT REFERENCES records(id),
    compact_no INTEGER CHECK (compact_no >= 1),
    agent TEXT,
    via TEXT,
    cwd TEXT,
    prompt_id TEXT,
    permission_mode TEXT,
    agent_type TEXT,
    model TEXT,
    turn_id TEXT,
    turn_origin TEXT,
    prompt_source TEXT,
    is_sidechain INTEGER CHECK (is_sidechain IN (0, 1)),
    originator TEXT,
    thread_source TEXT,
    target TEXT,
    mode TEXT,
    redacted TEXT,
    tags TEXT,
    intent TEXT,
    work_style TEXT,
    supersedes TEXT,
    prompt_version TEXT,
    base_actor TEXT CHECK (base_actor IN ('user', 'orchestrator', 'unknown')),
    norm_sha256 TEXT,
    dispatched_by TEXT,
    fanout INTEGER CHECK (fanout >= 0),
    timestamp_source TEXT,
    CHECK (
        (kind = 'record' AND source IS NOT NULL AND actor IS NOT NULL
         AND session_id IS NOT NULL AND work_date IS NOT NULL AND compact_no IS NULL
         AND compacted = (summary_id IS NOT NULL))
        OR
        (kind = 'summary' AND source IS NULL AND actor IS NULL
         AND compact_no IS NOT NULL AND compacted = 0 AND summary_id IS NULL)
    )
);

CREATE INDEX IF NOT EXISTS records_recent ON records(created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS records_session ON records(session_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS records_project ON records(project, created_at);
CREATE INDEX IF NOT EXISTS records_summary ON records(summary_id);
CREATE UNIQUE INDEX IF NOT EXISTS records_compact_project ON records(compact_no, project);
CREATE INDEX IF NOT EXISTS records_input ON records(norm_sha256, created_at);

CREATE VIEW IF NOT EXISTS prompts AS
    SELECT session_id, work_date, project, content
    FROM records WHERE kind = 'record'
    ORDER BY created_at, id;

CREATE TABLE IF NOT EXISTS outputs (
    session_id TEXT NOT NULL,
    project TEXT,
    root TEXT NOT NULL CHECK (root IN ('project', 'home', 'tmp')),
    path TEXT NOT NULL,
    agent TEXT NOT NULL,
    first_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    edits INTEGER NOT NULL CHECK (edits >= 0),
    deleted_at TEXT,
    PRIMARY KEY (session_id, root, path)
);

-- D29: digests of text an agent sent to another agent (never the text).
CREATE TABLE IF NOT EXISTS dispatches (
    session_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    created_at TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    PRIMARY KEY (content_sha256, created_at, session_id)  -- unique (session_id, content_sha256, created_at), hash first for lookups
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS db_meta (
    db_n INTEGER NOT NULL PRIMARY KEY CHECK (db_n >= 0),
    created_at TEXT NOT NULL,
    epoch INTEGER NOT NULL CHECK (epoch >= 0),
    compact_count INTEGER NOT NULL DEFAULT 0 CHECK (compact_count >= 0),
    max_compact INTEGER NOT NULL CHECK (max_compact >= 1),
    max_size_bytes INTEGER NOT NULL CHECK (max_size_bytes >= 1),
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1)),
    archived_at TEXT,
    creator_version TEXT,
    CHECK (archived = (archived_at IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS applied_events (
    id TEXT NOT NULL PRIMARY KEY,
    event_json TEXT NOT NULL CHECK (json_type(event_json) = 'object')
);

COMMIT;
