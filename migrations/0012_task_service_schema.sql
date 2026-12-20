-- SAGE Task Service Schema
-- Migration ID: 0012_task_service_schema
-- Version: 12
-- Name: task_service_schema
-- Destructive: false
--
-- Canonical Reference:
--   Round 11: TaskService, lanes, live task status.
--
-- One row per request SAGE has accepted, regardless of where it came from.
-- The task table is the single source of truth the UI reads after a reload
-- or a restart. Rows live in the encrypted database like every other table.

CREATE TABLE IF NOT EXISTS request_tasks (
    task_id         TEXT PRIMARY KEY,
    source          TEXT NOT NULL CHECK (source IN ('chat', 'whatsapp', 'api')),
    session_id      TEXT NULL,
    lane            TEXT NOT NULL CHECK (lane IN ('model', 'desktop', 'tool')),
    priority        INTEGER NOT NULL DEFAULT 1 CHECK (priority IN (0, 1, 2)),
    text            TEXT NOT NULL,
    state           TEXT NOT NULL DEFAULT 'queued'
                    CHECK (state IN ('queued', 'running', 'waiting_approval',
                                     'done', 'failed', 'cancelled', 'interrupted')),
    step            TEXT NOT NULL DEFAULT 'Queued',
    result_summary  TEXT NULL,
    artifact_path   TEXT NULL,
    error_summary   TEXT NULL,
    approval_json   TEXT NULL,
    reply_target    TEXT NULL,
    created_at      TEXT NOT NULL,
    started_at      TEXT NULL,
    updated_at      TEXT NOT NULL,
    heartbeat_at    TEXT NULL,
    finished_at     TEXT NULL
);

CREATE INDEX IF NOT EXISTS idx_request_tasks_state ON request_tasks (state);
CREATE INDEX IF NOT EXISTS idx_request_tasks_lane_state ON request_tasks (lane, state);
CREATE INDEX IF NOT EXISTS idx_request_tasks_session_created ON request_tasks (session_id, created_at);
