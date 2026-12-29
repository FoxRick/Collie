"""Collie SQLite storage layer.

Single database at ``~/.collie/collie.db`` holding everything structured:
conversations, messages, profile, people, important dates, automations,
services, subagents, settings, providers, and usage.

Design:
- One writer connection guarded by a lock; WAL mode so readers never block.
- ``schema_version`` table + ordered migration list for upgrades.
- All timestamps are ISO-8601 UTC strings.
- Connection plumbing, schema and migrations live in this module. One storage
  domain per module lives in :mod:`collie_core.db_domains`; those modules are
  mixed into :class:`CollieDB`, so ``db.<method>`` stays the public interface.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from collie_core.db_domains import (
    ApprovalsDomain,
    ArtifactsDomain,
    AutomationsDomain,
    ChecklistsDomain,
    ConnectorsDomain,
    ConversationsDomain,
    LifeDomain,
    ProvidersDomain,
    SettingsDomain,
)
from collie_core.db_primitives import collie_home, new_id, utc_now

__all__ = ["CollieDB", "collie_home", "new_id", "utc_now"]


_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT,
    created_at TEXT,
    updated_at TEXT,
    archived INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT,
    role TEXT,
    content TEXT,
    tool_calls TEXT,
    tool_results TEXT,
    card_type TEXT,
    card_data TEXT,
    token_count INTEGER,
    created_at TEXT,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id)
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation
    ON messages(conversation_id, created_at);

CREATE TABLE IF NOT EXISTS profile (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS people (
    id TEXT PRIMARY KEY,
    name TEXT,
    relationship TEXT,
    birthday TEXT,
    allergies TEXT,
    preferences TEXT,
    gift_ideas TEXT,
    notes TEXT,
    created_at TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS important_dates (
    id TEXT PRIMARY KEY,
    date TEXT,
    label TEXT,
    recurring INTEGER DEFAULT 0,
    reminder_days_before INTEGER DEFAULT 7,
    person_id TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS automations (
    id TEXT PRIMARY KEY,
    name TEXT,
    description TEXT,
    schedule TEXT,
    action_type TEXT,
    action_config TEXT,
    enabled INTEGER DEFAULT 1,
    delivery_channels TEXT,
    last_run TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS services (
    id TEXT PRIMARY KEY,
    name TEXT,
    provider TEXT,
    auth_type TEXT,
    status TEXT,
    account_info TEXT,
    connected_at TEXT,
    last_error TEXT
);

CREATE TABLE IF NOT EXISTS subagents (
    id TEXT PRIMARY KEY,
    name TEXT,
    description TEXT,
    system_prompt TEXT,
    filename TEXT,
    created_at TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS providers (
    id TEXT PRIMARY KEY,
    name TEXT,
    auth_type TEXT,
    is_default INTEGER DEFAULT 0,
    model TEXT,
    created_at TEXT,
    last_used TEXT
);

CREATE TABLE IF NOT EXISTS usage (
    id TEXT PRIMARY KEY,
    provider_id TEXT,
    date TEXT,
    message_count INTEGER DEFAULT 0,
    token_count INTEGER DEFAULT 0,
    FOREIGN KEY (provider_id) REFERENCES providers(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_provider_date
    ON usage(provider_id, date);

CREATE TABLE IF NOT EXISTS reminders (
    id TEXT PRIMARY KEY,
    text TEXT,
    due_at TEXT,
    recurrence TEXT,
    completed INTEGER DEFAULT 0,
    snoozed_until TEXT,
    created_at TEXT
);
"""

# Phase 3 in-app life-tool tables: shopping list, budget, health (F027, F031, F032).
_SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS shopping_items (
    id TEXT PRIMARY KEY,
    list_name TEXT DEFAULT 'Groceries',
    item TEXT,
    category TEXT DEFAULT 'Other',
    quantity TEXT,
    checked INTEGER DEFAULT 0,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_shopping_list ON shopping_items(list_name, checked);

CREATE TABLE IF NOT EXISTS expenses (
    id TEXT PRIMARY KEY,
    amount REAL,
    category TEXT DEFAULT 'Other',
    description TEXT,
    spent_at TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_expenses_date ON expenses(spent_at);

CREATE TABLE IF NOT EXISTS budgets (
    category TEXT PRIMARY KEY,
    monthly_limit REAL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS health_logs (
    id TEXT PRIMARY KEY,
    metric TEXT,
    value REAL,
    logged_on TEXT,
    note TEXT,
    created_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_health_metric_day
    ON health_logs(metric, logged_on);
"""

_SCHEMA_V3 = """
ALTER TABLE messages ADD COLUMN attachments TEXT;
"""

_SCHEMA_V4 = """
ALTER TABLE conversations ADD COLUMN execution_mode TEXT DEFAULT 'plan';

ALTER TABLE automations ADD COLUMN timezone TEXT DEFAULT 'UTC';
ALTER TABLE automations ADD COLUMN schedule_json TEXT;
ALTER TABLE automations ADD COLUMN plan_id TEXT;
ALTER TABLE automations ADD COLUMN plan_version INTEGER;
ALTER TABLE automations ADD COLUMN next_run_at TEXT;
ALTER TABLE automations ADD COLUMN last_success_at TEXT;
ALTER TABLE automations ADD COLUMN last_failure_at TEXT;
ALTER TABLE automations ADD COLUMN consecutive_failures INTEGER DEFAULT 0;
ALTER TABLE automations ADD COLUMN missed_run_policy TEXT DEFAULT 'recent_once';
ALTER TABLE automations ADD COLUMN routine_status TEXT DEFAULT 'paused';
ALTER TABLE automations ADD COLUMN updated_at TEXT;

CREATE TABLE IF NOT EXISTS plans (
    id TEXT NOT NULL,
    conversation_id TEXT,
    routine_id TEXT,
    title TEXT NOT NULL,
    goal TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    plan_hash TEXT NOT NULL,
    source_message_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    approved_at TEXT,
    PRIMARY KEY(id, version)
);
CREATE INDEX IF NOT EXISTS idx_plans_conversation
    ON plans(conversation_id, updated_at);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    plan_id TEXT,
    plan_version INTEGER,
    routine_id TEXT,
    conversation_id TEXT,
    trigger_type TEXT NOT NULL,
    scheduled_for TEXT,
    status TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    attempt INTEGER NOT NULL DEFAULT 1,
    started_at TEXT,
    finished_at TEXT,
    heartbeat_at TEXT,
    error_code TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(routine_id, scheduled_for, plan_version)
);
CREATE INDEX IF NOT EXISTS idx_runs_routine_created
    ON runs(routine_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status, heartbeat_at);

CREATE TABLE IF NOT EXISTS run_steps (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    step_key TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    tool_name TEXT,
    input_summary TEXT,
    output_summary TEXT,
    approval_request_id TEXT,
    started_at TEXT,
    finished_at TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    UNIQUE(run_id, step_key),
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_run_steps_run ON run_steps(run_id, ordinal);

CREATE TABLE IF NOT EXISTS approval_rules (
    id TEXT PRIMARY KEY,
    action TEXT NOT NULL,
    resource_pattern TEXT NOT NULL,
    effect TEXT NOT NULL,
    scope_type TEXT NOT NULL,
    scope_value TEXT,
    created_by TEXT NOT NULL,
    expires_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_approval_rules_action
    ON approval_rules(action, effect);

CREATE TABLE IF NOT EXISTS approval_requests (
    id TEXT PRIMARY KEY,
    run_id TEXT,
    conversation_id TEXT,
    step_id TEXT,
    tool_call_id TEXT,
    action TEXT NOT NULL,
    resource TEXT NOT NULL,
    risk TEXT NOT NULL,
    display_json TEXT NOT NULL,
    status TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    resolved_at TEXT,
    resolution TEXT,
    rule_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_approval_requests_status
    ON approval_requests(status, requested_at);
"""

_SCHEMA_V5 = """
ALTER TABLE conversations ADD COLUMN project_path TEXT;
"""

_SCHEMA_V6 = """
ALTER TABLE providers ADD COLUMN runtime_name TEXT;
ALTER TABLE providers ADD COLUMN protocol TEXT DEFAULT 'openai';
ALTER TABLE providers ADD COLUMN api_base TEXT;
ALTER TABLE providers ADD COLUMN secret_name TEXT;

ALTER TABLE subagents ADD COLUMN execution_posture TEXT DEFAULT 'read_only';

UPDATE providers SET runtime_name = name WHERE runtime_name IS NULL;
UPDATE providers SET secret_name = name WHERE secret_name IS NULL;
UPDATE providers
SET api_base = (
    SELECT json_extract(value, '$') FROM settings WHERE key = 'provider.api_base'
)
WHERE is_default = 1
  AND api_base IS NULL
  AND EXISTS (SELECT 1 FROM settings WHERE key = 'provider.api_base');
UPDATE providers
SET protocol = 'anthropic'
WHERE lower(runtime_name) = 'anthropic';
"""

_SCHEMA_V7 = """
CREATE TABLE IF NOT EXISTS connector_connections (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL,
    display_name TEXT,
    account_label TEXT,
    driver TEXT NOT NULL,
    auth_type TEXT NOT NULL,
    status TEXT NOT NULL,
    granted_scopes_json TEXT,
    enabled_capabilities_json TEXT,
    enabled_tools_json TEXT,
    tool_policy_json TEXT,
    remote_account_id TEXT,
    connected_at TEXT,
    updated_at TEXT,
    last_verified_at TEXT,
    last_error_code TEXT,
    last_error_message TEXT
);
CREATE INDEX IF NOT EXISTS connector_connections_provider
    ON connector_connections(provider_id);

CREATE TABLE IF NOT EXISTS connector_tool_cache (
    connection_id TEXT NOT NULL,
    remote_tool_name TEXT NOT NULL,
    schema_hash TEXT NOT NULL,
    annotations_json TEXT,
    risk TEXT NOT NULL,
    discovered_at TEXT NOT NULL,
    PRIMARY KEY(connection_id, remote_tool_name),
    FOREIGN KEY(connection_id) REFERENCES connector_connections(id) ON DELETE CASCADE
);

INSERT OR IGNORE INTO connector_connections (
    id, provider_id, display_name, account_label, driver, auth_type, status,
    connected_at, updated_at, last_error_message
)
SELECT
    'con_legacy_' || replace(id, '-', '_'), id, name, account_info,
    'legacy_service', auth_type, status, connected_at,
    COALESCE(connected_at, CURRENT_TIMESTAMP), last_error
FROM services
WHERE status IN ('connected', 'failed', 'disconnected');
"""

_SCHEMA_V8 = """
DELETE FROM approval_rules
WHERE action = 'subagent.spawn'
  AND resource_pattern = '*'
  AND effect = 'allow'
  AND scope_type = 'global'
  AND created_by = 'system';
"""

_SCHEMA_V9 = """
ALTER TABLE messages ADD COLUMN task_state TEXT;

CREATE TABLE IF NOT EXISTS conversation_review_gates (
    conversation_id TEXT PRIMARY KEY,
    reasons_json TEXT NOT NULL,
    declared_at TEXT NOT NULL,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS task_checklists (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    goal TEXT NOT NULL,
    status TEXT NOT NULL,
    current_step_key TEXT,
    review_plan_id TEXT,
    review_plan_version INTEGER,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_task_checklists_active_conversation
    ON task_checklists(conversation_id) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_task_checklists_conversation_updated
    ON task_checklists(conversation_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS task_checklist_steps (
    id TEXT PRIMARY KEY,
    checklist_id TEXT NOT NULL,
    step_key TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    summary TEXT,
    error_message TEXT,
    started_at TEXT,
    finished_at TEXT,
    UNIQUE(checklist_id, step_key),
    FOREIGN KEY (checklist_id) REFERENCES task_checklists(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_task_checklist_steps_checklist
    ON task_checklist_steps(checklist_id, ordinal);

CREATE TABLE IF NOT EXISTS run_task_state_revisions (
    run_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE
);
INSERT OR IGNORE INTO run_task_state_revisions (run_id, revision, updated_at)
SELECT id, 1, COALESCE(heartbeat_at, started_at, created_at, CURRENT_TIMESTAMP)
FROM runs;

CREATE TABLE IF NOT EXISTS plan_change_requests (
    run_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    plan_version INTEGER NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    finalized_at TEXT,
    replacement_plan_version INTEGER,
    FOREIGN KEY (run_id) REFERENCES runs(id) ON DELETE CASCADE,
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_plan_change_requests_conversation
    ON plan_change_requests(conversation_id, requested_at DESC);
"""

_SCHEMA_V10 = """
ALTER TABLE plan_change_requests ADD COLUMN terminal_message_id TEXT;
"""

_SCHEMA_V11 = """
CREATE TABLE IF NOT EXISTS turn_events (
  id TEXT PRIMARY KEY,
  conversation_id TEXT,
  session_key TEXT,
  turn_kind TEXT NOT NULL,          -- chat|plan|routine|cron|subagent|automation
  provider TEXT, model TEXT,
  status TEXT NOT NULL,             -- running|ok|error|stopped|cancelled
  error_message TEXT,
  tokens_in INTEGER, tokens_out INTEGER,
  latency_ms INTEGER,
  tool_count INTEGER DEFAULT 0,
  started_at TEXT NOT NULL, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_turn_events_conv ON turn_events(conversation_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_turn_events_status ON turn_events(status, started_at DESC);

CREATE TABLE IF NOT EXISTS tool_events (
  id TEXT PRIMARY KEY,
  turn_id TEXT NOT NULL,
  tool_name TEXT NOT NULL,
  action TEXT, resource TEXT,       -- from permission classifier (join to approval_requests)
  input_summary TEXT,               -- redacted + truncated (<=500 chars)
  output_summary TEXT,              -- redacted + truncated (<=1000 chars)
  status TEXT NOT NULL,             -- running|ok|error|denied|timeout
  error_message TEXT,
  latency_ms INTEGER,
  started_at TEXT NOT NULL, finished_at TEXT,
  FOREIGN KEY (turn_id) REFERENCES turn_events(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_tool_events_tool ON tool_events(tool_name, status, started_at DESC);
"""

_SCHEMA_V12 = """
ALTER TABLE turn_events ADD COLUMN prompt_hash TEXT;
ALTER TABLE turn_events ADD COLUMN tool_schema_hash TEXT;
ALTER TABLE turn_events ADD COLUMN config_hash TEXT;
"""

# Append-only journal of every memory mutation. Powers the Settings -> Memory
# "recently remembered" view and one-action undo (Gardener rollback rail):
# kind (fact|person|date), subject (key/name/label), action (add|update|delete),
# value (new value / snapshot for undo), created_at.
_SCHEMA_V13 = """
CREATE TABLE IF NOT EXISTS memory_journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    action TEXT NOT NULL,
    value TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memory_journal_created
    ON memory_journal(created_at DESC);
"""

# Versioned artifact store (PR 2 of the Gardener Foundations plan): every
# user-visible artifact edit (subagent files, VISION.md / AGENTS.md /
# MEMORY.md, dream consolidations, Gardener applies) is snapshotted with a
# before/after text pair + unified diff so any change can be rolled back
# without clobbering newer owner edits. Complementary to the memory_journal
# (which records per-key memory mutations) — this records full-file states.
_SCHEMA_V14 = """
CREATE TABLE IF NOT EXISTS artifact_versions (
  id TEXT PRIMARY KEY,
  artifact_type TEXT NOT NULL,      -- subagent|vision|agents|memory_profile|memory_dream|skill
  artifact_key TEXT NOT NULL,       -- subagent filename | "VISION.md" | "AGENTS.md" | "MEMORY.md" | "memory/MEMORY.md"
  version INTEGER NOT NULL,
  before_text TEXT,
  after_text TEXT,
  diff_text TEXT,                   -- difflib.unified_diff
  evidence_json TEXT,               -- Gardener trigger evidence (run ids, tool stats)
  source TEXT NOT NULL DEFAULT 'user',  -- user|collie|gardener
  status TEXT NOT NULL DEFAULT 'applied', -- applied|rolled_back
  created_at TEXT NOT NULL,
  UNIQUE(artifact_type, artifact_key, version)
);
CREATE INDEX IF NOT EXISTS idx_artifact_versions_type
  ON artifact_versions(artifact_type, artifact_key, version DESC);
"""

_SCHEMA_V15 = """
CREATE TABLE product_metrics_source (id TEXT PRIMARY KEY);
CREATE TABLE product_metrics_daily (
  day TEXT PRIMARY KEY,
  runs INTEGER NOT NULL DEFAULT 0,
  interactive_runs INTEGER NOT NULL DEFAULT 0,
  tool_calls INTEGER NOT NULL DEFAULT 0
);
"""

# Main's connections feature (V16) then the feature's shared-delivery
# automation columns (V17), so installs that already ran V16 (connections)
# still receive the collaboration automations columns.
_SCHEMA_V16 = """
CREATE TABLE connector_definitions (
    id TEXT PRIMARY KEY,
    provider_id TEXT,
    recipe_id TEXT,
    recipe_version TEXT,
    driver TEXT NOT NULL,
    transport TEXT NOT NULL,
    auth_strategy TEXT NOT NULL,
    provenance TEXT NOT NULL,
    config_json TEXT NOT NULL,
    unresolved INTEGER NOT NULL DEFAULT 0 CHECK(unresolved IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX connector_definitions_provider ON connector_definitions(provider_id);

ALTER TABLE connector_connections ADD COLUMN definition_id TEXT;
ALTER TABLE connector_connections ADD COLUMN credential_ref TEXT;
ALTER TABLE connector_connections ADD COLUMN operation_revision INTEGER NOT NULL DEFAULT 0;

ALTER TABLE connector_tool_cache ADD COLUMN tool_identity TEXT;
ALTER TABLE connector_tool_cache ADD COLUMN description TEXT;
ALTER TABLE connector_tool_cache ADD COLUMN input_schema_json TEXT;
ALTER TABLE connector_tool_cache ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1;

INSERT INTO connector_definitions (
    id, provider_id, recipe_id, driver, transport, auth_strategy, provenance,
    config_json, unresolved, created_at, updated_at
)
SELECT
    'def_' || id, provider_id, provider_id, driver,
    CASE WHEN driver LIKE '%api' THEN 'api' ELSE 'streamable_http' END,
    CASE WHEN auth_type = 'oauth' THEN 'oauth'
         WHEN auth_type IN ('token', 'api_key') THEN 'token'
         WHEN auth_type = 'none' THEN 'none' ELSE 'headers' END,
    'curated', '{}', 1, COALESCE(connected_at, updated_at, CURRENT_TIMESTAMP),
    COALESCE(updated_at, connected_at, CURRENT_TIMESTAMP)
FROM connector_connections;

UPDATE connector_connections
SET definition_id = 'def_' || id,
    credential_ref = 'connector:' || id;

UPDATE connector_tool_cache
SET tool_identity = length(connection_id) || ':' || connection_id || ':' ||
                    length(remote_tool_name) || ':' || remote_tool_name,
    enabled = CASE
        WHEN (SELECT enabled_tools_json FROM connector_connections c
              WHERE c.id = connector_tool_cache.connection_id) IS NULL THEN 1
        WHEN EXISTS (
            SELECT 1 FROM json_each((SELECT enabled_tools_json FROM connector_connections c
                                     WHERE c.id = connector_tool_cache.connection_id))
            WHERE value = connector_tool_cache.remote_tool_name OR value = '*'
        ) THEN 1 ELSE 0 END;

CREATE UNIQUE INDEX connector_tool_cache_identity ON connector_tool_cache(tool_identity);

CREATE TRIGGER connector_connection_definition_insert
BEFORE INSERT ON connector_connections
WHEN NEW.definition_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM connector_definitions WHERE id = NEW.definition_id)
BEGIN SELECT RAISE(ABORT, 'unknown connector definition'); END;
CREATE TRIGGER connector_connection_definition_update
BEFORE UPDATE OF definition_id ON connector_connections
WHEN NEW.definition_id IS NOT NULL
 AND NOT EXISTS (SELECT 1 FROM connector_definitions WHERE id = NEW.definition_id)
BEGIN SELECT RAISE(ABORT, 'unknown connector definition'); END;
CREATE TRIGGER connector_definition_referenced_delete
BEFORE DELETE ON connector_definitions
WHEN EXISTS (SELECT 1 FROM connector_connections WHERE definition_id = OLD.id)
BEGIN SELECT RAISE(ABORT, 'connector definition is in use'); END;
"""

_SCHEMA_V17 = """
ALTER TABLE automations ADD COLUMN shared_delivery TEXT;
ALTER TABLE automations ADD COLUMN shared_delivery_status TEXT;
ALTER TABLE automations ADD COLUMN shared_delivery_event_id TEXT;
ALTER TABLE automations ADD COLUMN shared_delivery_error TEXT;
"""

# Daily rows from older versions have no hour or local timezone. Preserve
# them as-is and keep new writes disjoint so no backfill or subtraction is needed.
_SCHEMA_V18 = """
CREATE TABLE usage_hourly (
    hour_start INTEGER NOT NULL,
    provider_id TEXT NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
    message_count INTEGER NOT NULL,
    token_count INTEGER NOT NULL,
    incomplete INTEGER NOT NULL,
    PRIMARY KEY (hour_start, provider_id)
);
"""

_SCHEMA_V19 = """
ALTER TABLE conversations ADD COLUMN desktop_origin INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN copied_ordinal INTEGER;
CREATE UNIQUE INDEX copied_order ON messages(conversation_id, copied_ordinal)
    WHERE copied_ordinal IS NOT NULL;
CREATE TABLE conversation_branches (
    child_id TEXT PRIMARY KEY REFERENCES conversations(id),
    parent_id TEXT REFERENCES conversations(id),
    anchor_id TEXT REFERENCES messages(id),
    copied_count INTEGER NOT NULL CHECK(copied_count > 0),
    omitted_count INTEGER NOT NULL,
    request_id TEXT NOT NULL UNIQUE
);
CREATE INDEX branch_children ON conversation_branches(parent_id, anchor_id);
CREATE TABLE branch_request_tombstones (request_id TEXT PRIMARY KEY);
"""

# Ordered migrations: index 0 == schema version 1, etc.
_MIGRATIONS: list[str] = [
    _SCHEMA_V1,
    _SCHEMA_V2,
    _SCHEMA_V3,
    _SCHEMA_V4,
    _SCHEMA_V5,
    _SCHEMA_V6,
    _SCHEMA_V7,
    _SCHEMA_V8,
    _SCHEMA_V9,
    _SCHEMA_V10,
    _SCHEMA_V11,
    _SCHEMA_V12,
    _SCHEMA_V13,
    _SCHEMA_V14,
    _SCHEMA_V15,
    _SCHEMA_V16,
    _SCHEMA_V17,
    _SCHEMA_V18,
    _SCHEMA_V19,
]


class CollieDB(
    SettingsDomain,
    ConversationsDomain,
    LifeDomain,
    AutomationsDomain,
    ChecklistsDomain,
    ApprovalsDomain,
    ConnectorsDomain,
    ProvidersDomain,
    ArtifactsDomain,
):
    """Thread-safe SQLite wrapper for all Collie structured storage.

    The connection, schema, migrations and shared row helpers live here; each
    storage domain is mixed in from :mod:`collie_core.db_domains` and owns its
    own tables. Callers keep using ``db.<method>`` for everything.
    """

    def __init__(self, db_path: Path | None = None):
        self.path = db_path or (collie_home() / "collie.db")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # Only the packaged desktop launcher enables collection. Development
        # cores and standalone headless benchmarks cannot pollute these counts.
        self._product_metrics_enabled = os.environ.get("COLLIE_PRODUCT_METRICS") == "1"
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        # Second instances (double-launched cores) must wait instead of
        # failing mid-write with "database is locked".
        self._conn.execute("PRAGMA busy_timeout=30000")
        self._migrate()

    # -- lifecycle -----------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> CollieDB:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- migrations ----------------------------------------------------------

    def _migrate(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)"
            )
            row = self._conn.execute("SELECT version FROM schema_version").fetchone()
            current = row["version"] if row else 0
            for i, script in enumerate(_MIGRATIONS, start=1):
                if i > current:
                    # executescript() commits any pending transaction first, so
                    # the DDL and the version bump must share one explicit
                    # BEGIN/COMMIT block: a crash between them used to re-run
                    # the migration on the next boot (failing on ALTERs).
                    self._conn.executescript(
                        f"BEGIN IMMEDIATE;\n{script}\n"
                        "DELETE FROM schema_version;\n"
                        f"INSERT INTO schema_version (version) VALUES ({i});\n"
                        "COMMIT;"
                    )

    @property
    def schema_version(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT version FROM schema_version").fetchone()
            return int(row["version"]) if row else 0

    # -- low-level helpers -----------------------------------------------------

    @staticmethod
    def _local_today() -> str:
        return date.today().isoformat()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._conn:
            yield self._conn

    @contextmanager
    def _write_immediate(self) -> Iterator[sqlite3.Connection]:
        """Open a write transaction before performing any validation reads.

        ``BEGIN IMMEDIATE`` makes a plan claim serialize across separate
        ``CollieDB`` instances as well as across threads sharing this instance.
        That keeps the compare-and-set and idempotency lookup in one SQLite
        transaction instead of relying only on the in-process ``RLock``.
        """
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.rollback()
                raise
            else:
                self._conn.commit()

    def _rows(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]

    def _row(self, sql: str, params: tuple = ()) -> dict[str, Any] | None:
        with self._lock:
            cur = self._conn.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row else None

    # -- shared status vocabulary (checklists and run tasks) ------------------

    _CHECKLIST_STEP_STATUSES = frozenset(
        {"pending", "in_progress", "completed", "blocked", "skipped", "failed"}
    )
    _CHECKLIST_TERMINAL_STATUSES = frozenset({"completed", "blocked", "failed", "cancelled"})

    @staticmethod
    def _normalize_run_step_status(status: str) -> str:
        return {"queued": "pending", "running": "in_progress", "waiting": "in_progress"}.get(
            status, status
        )

    @staticmethod
    def _ensure_run_task_revision_with(
        conn: sqlite3.Connection, run_id: str, *, now: str | None = None
    ) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO run_task_state_revisions "
            "(run_id, revision, updated_at) VALUES (?, 1, ?)",
            (run_id, now or utc_now()),
        )

    @classmethod
    def _bump_run_task_revision_with(
        cls, conn: sqlite3.Connection, run_id: str, *, now: str | None = None
    ) -> None:
        changed_at = now or utc_now()
        cls._ensure_run_task_revision_with(conn, run_id, now=changed_at)
        conn.execute(
            "UPDATE run_task_state_revisions SET revision = revision + 1, updated_at = ? "
            "WHERE run_id = ?",
            (changed_at, run_id),
        )

    @classmethod
    def _plan_run_task_with(cls, conn: sqlite3.Connection, run: sqlite3.Row) -> dict[str, Any]:
        raw_steps = conn.execute(
            "SELECT * FROM run_steps WHERE run_id = ? ORDER BY ordinal", (run["id"],)
        ).fetchall()
        steps = [
            {
                "key": str(step["step_key"]),
                "title": str(step["title"]),
                "status": cls._normalize_run_step_status(str(step["status"])),
                "summary": step["output_summary"],
                "error_message": step["error_message"],
            }
            for step in raw_steps
        ]
        plan = conn.execute(
            "SELECT title, goal FROM plans WHERE id = ? AND version = ?",
            (run["plan_id"], run["plan_version"]),
        ).fetchone()
        failed = any(step["status"] == "failed" for step in steps)
        blocked = any(step["status"] == "blocked" for step in steps)
        run_status = str(run["status"])
        if blocked:
            task_status = "blocked"
        elif failed or run_status in {"failed", "interrupted"}:
            task_status = "failed"
        elif run_status in {"cancelled", "skipped"}:
            task_status = "cancelled"
        elif run_status == "completed":
            task_status = "completed"
        else:
            task_status = "active"

        revision_row = conn.execute(
            "SELECT revision FROM run_task_state_revisions WHERE run_id = ?",
            (run["id"],),
        ).fetchone()
        revision = int(revision_row["revision"]) if revision_row is not None else 1
        current = next((step["key"] for step in steps if step["status"] == "in_progress"), None)
        return {
            "id": str(run["id"]),
            "conversation_id": str(run["conversation_id"] or ""),
            "source": "plan_run",
            "status": task_status,
            "revision": revision,
            "title": str(
                (plan["title"] if plan else None) or (plan["goal"] if plan else None) or "Plan"
            ),
            "completed_count": sum(1 for step in steps if step["status"] == "completed"),
            "total_count": len(steps),
            "current_step_key": current,
            "steps": steps,
            "created_at": run["created_at"],
            "completed_at": run["finished_at"],
        }

    def get_run_task(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            run = self._conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if run is None or not run["plan_id"] or run["plan_version"] is None:
                return None
            return self._plan_run_task_with(self._conn, run)

    def get_active_task(self, conversation_id: str) -> dict[str, Any] | None:
        with self._lock:
            run = self._conn.execute(
                "SELECT * FROM runs WHERE conversation_id = ? AND trigger_type = 'plan_approval' "
                "AND status IN ('queued', 'running', 'waiting') ORDER BY created_at DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
            if run is not None:
                return self._plan_run_task_with(self._conn, run)
            checklist = self._conn.execute(
                "SELECT * FROM task_checklists WHERE conversation_id = ? AND status = 'active' "
                "ORDER BY updated_at DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
            return (
                self._checklist_task_with(self._conn, checklist) if checklist is not None else None
            )

    def get_current_run_step(self, run_id: str) -> dict[str, Any] | None:
        return self._row(
            "SELECT * FROM run_steps WHERE run_id = ? AND status IN ('running', 'waiting') "
            "ORDER BY ordinal LIMIT 1",
            (run_id,),
        )

    def update_run_task_step(
        self,
        run_id: str,
        step_key: str,
        *,
        status: str,
        summary: str | None = None,
        error_message: str | None = None,
    ) -> dict[str, Any]:
        status = str(status or "").strip()
        if status not in self._CHECKLIST_STEP_STATUSES:
            raise ValueError(f"Unknown plan step status: {status}")
        if status in {"blocked", "failed"} and not str(error_message or "").strip():
            raise ValueError(f"A {status} plan step needs an error message.")
        stored_status = {"pending": "queued", "in_progress": "running"}.get(status, status)
        now = utc_now()
        with self._write_immediate() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if run is None or str(run["status"]) not in {"queued", "running", "waiting"}:
                raise ValueError("This plan run is not active.")
            step = conn.execute(
                "SELECT * FROM run_steps WHERE run_id = ? AND step_key = ?",
                (run_id, step_key),
            ).fetchone()
            if step is None:
                raise ValueError("Plan step not found.")
            previous = self._normalize_run_step_status(str(step["status"]))
            if previous == "completed" and status != "completed":
                raise ValueError("A completed plan step cannot move backwards.")
            if previous in {"blocked", "failed", "skipped"} and status != previous:
                raise ValueError("A finished plan step cannot move backwards.")
            if status == "in_progress":
                other = conn.execute(
                    "SELECT 1 FROM run_steps WHERE run_id = ? AND status IN ('running', 'waiting') "
                    "AND step_key != ? LIMIT 1",
                    (run_id, step_key),
                ).fetchone()
                if other is not None:
                    raise ValueError("Only one plan step can be in progress.")
            started_at = step["started_at"] or (now if status == "in_progress" else None)
            finished_at = now if status in {"completed", "blocked", "failed", "skipped"} else None
            conn.execute(
                "UPDATE run_steps SET status = ?, "
                "output_summary = COALESCE(?, output_summary), "
                "error_message = COALESCE(?, error_message), "
                "started_at = ?, finished_at = ? WHERE run_id = ? AND step_key = ?",
                (
                    stored_status,
                    str(summary).strip() if summary is not None else None,
                    str(error_message).strip() if error_message is not None else None,
                    started_at,
                    finished_at,
                    run_id,
                    step_key,
                ),
            )
            if status == "blocked":
                conn.execute(
                    "UPDATE runs SET status = 'waiting', heartbeat_at = ? WHERE id = ?",
                    (now, run_id),
                )
            self._bump_run_task_revision_with(conn, run_id, now=now)
            refreshed = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            assert refreshed is not None
            return self._plan_run_task_with(conn, refreshed)

    def request_plan_change(
        self,
        run_id: str,
        *,
        conversation_id: str,
        reason: str = "Plan change requested by the user.",
    ) -> dict[str, Any]:
        """Durably request that a reviewed run stop at its next safe boundary."""
        reason = str(reason or "").strip() or "Plan change requested by the user."
        now = utc_now()
        with self._write_immediate() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if run is None:
                raise ValueError("run not found")
            if str(run["conversation_id"] or "") != conversation_id:
                raise ValueError("This plan run does not belong to the current conversation.")
            if not run["plan_id"] or run["plan_version"] is None:
                raise ValueError("Only a reviewed plan run can be changed this way.")
            if str(run["status"]) not in {"queued", "running", "waiting"}:
                raise ValueError("This plan run is no longer active.")
            conn.execute(
                "INSERT INTO plan_change_requests "
                "(run_id, conversation_id, plan_id, plan_version, reason, status, "
                "requested_at) VALUES (?, ?, ?, ?, ?, 'requested', ?) "
                "ON CONFLICT(run_id) DO UPDATE SET "
                "reason = CASE WHEN plan_change_requests.status = 'requested' "
                "THEN excluded.reason ELSE plan_change_requests.reason END",
                (
                    run_id,
                    conversation_id,
                    str(run["plan_id"]),
                    int(run["plan_version"]),
                    reason,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM plan_change_requests WHERE run_id = ?", (run_id,)
            ).fetchone()
            assert row is not None
            return dict(row)

    def get_plan_change_request(self, run_id: str) -> dict[str, Any] | None:
        return self._row("SELECT * FROM plan_change_requests WHERE run_id = ?", (run_id,))

    def get_plan_change_context(self, conversation_id: str) -> dict[str, Any] | None:
        return self._row(
            "SELECT * FROM plan_change_requests WHERE conversation_id = ? "
            "AND status IN ('requested', 'finalized') ORDER BY requested_at DESC LIMIT 1",
            (conversation_id,),
        )

    def finalize_plan_change(self, run_id: str) -> dict[str, Any]:
        """Stop a run without undoing work and preserve every terminal step."""
        now = utc_now()
        with self._write_immediate() as conn:
            change = conn.execute(
                "SELECT * FROM plan_change_requests WHERE run_id = ?", (run_id,)
            ).fetchone()
            if change is None:
                raise ValueError("No plan change was requested for this run.")
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if run is None:
                raise ValueError("run not found")
            changed = str(change["status"]) == "requested"
            if changed:
                if str(run["status"]) not in {"queued", "running", "waiting"}:
                    raise ValueError("This plan run is no longer active.")
                current = conn.execute(
                    "SELECT * FROM run_steps WHERE run_id = ? "
                    "AND status IN ('running', 'waiting') ORDER BY ordinal LIMIT 1",
                    (run_id,),
                ).fetchone()
                if current is not None:
                    conn.execute(
                        "UPDATE run_steps SET status = 'skipped', finished_at = ?, "
                        "error_message = COALESCE(error_message, ?) "
                        "WHERE id = ? AND status IN ('running', 'waiting')",
                        (now, str(change["reason"]), str(current["id"])),
                    )
                conn.execute(
                    "UPDATE runs SET status = 'cancelled', finished_at = ?, heartbeat_at = ?, "
                    "error_code = 'plan_superseded', error_message = ? WHERE id = ?",
                    (now, now, str(change["reason"]), run_id),
                )
                conn.execute(
                    "UPDATE plan_change_requests SET status = 'finalized', finalized_at = ? "
                    "WHERE run_id = ? AND status = 'requested'",
                    (now, run_id),
                )
                self._bump_run_task_revision_with(conn, run_id, now=now)
                run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
                change = conn.execute(
                    "SELECT * FROM plan_change_requests WHERE run_id = ?", (run_id,)
                ).fetchone()
                assert run is not None and change is not None
            return {
                "changed": changed,
                "request": dict(change),
                "run": dict(run),
                "task": self._plan_run_task_with(conn, run),
            }

    def mark_plan_change_replanned(self, run_id: str, replacement_version: int) -> None:
        with self._write() as conn:
            conn.execute(
                "UPDATE plan_change_requests SET status = 'replanned', "
                "replacement_plan_version = ? WHERE run_id = ? AND status = 'finalized'",
                (replacement_version, run_id),
            )

    def claim_plan_change_terminal_message(
        self,
        run_id: str,
        *,
        content: str = "I stopped before the next action so we can change the plan.",
    ) -> dict[str, Any] | None:
        """Atomically persist the one terminal assistant message for a plan change."""
        now = utc_now()
        message_id = new_id()
        with self._write_immediate() as conn:
            change = conn.execute(
                "SELECT * FROM plan_change_requests WHERE run_id = ?", (run_id,)
            ).fetchone()
            if change is None or str(change["status"]) not in {"finalized", "replanned"}:
                raise ValueError("This plan change has not reached a safe boundary.")
            if change["terminal_message_id"]:
                return None
            run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if run is None:
                raise ValueError("run not found")
            task = self._plan_run_task_with(conn, run)
            renderer_task = {key: value for key, value in task.items() if key != "conversation_id"}
            cursor = conn.execute(
                "UPDATE plan_change_requests SET terminal_message_id = ? "
                "WHERE run_id = ? AND terminal_message_id IS NULL",
                (message_id, run_id),
            )
            if cursor.rowcount != 1:
                return None
            conversation_id = str(change["conversation_id"])
            conn.execute(
                "INSERT INTO messages (id, conversation_id, role, content, task_state, "
                "created_at) VALUES (?, ?, 'assistant', ?, ?, ?)",
                (
                    message_id,
                    conversation_id,
                    str(content),
                    json.dumps(renderer_task),
                    now,
                ),
            )
            conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
            return {
                "id": message_id,
                "conversation_id": conversation_id,
                "role": "assistant",
                "content": str(content),
                "card_type": None,
                "card_data": None,
                "task_state": renderer_task,
                "attachments": None,
                "created_at": now,
            }

    # -- plans and durable runs ---------------------------------------------------------

    @staticmethod
    def _canonical_json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def create_plan(
        self,
        *,
        title: str,
        goal: str,
        plan: dict[str, Any],
        conversation_id: str | None = None,
        routine_id: str | None = None,
        source_message_id: str | None = None,
        plan_id: str | None = None,
    ) -> dict[str, Any]:
        pid = plan_id or new_id()
        canonical = self._canonical_json(plan)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        now = utc_now()
        with self._write() as conn:
            previous = conn.execute(
                "SELECT MAX(version) AS version FROM plans WHERE id = ?", (pid,)
            ).fetchone()
            version = int(previous["version"] or 0) + 1
            conn.execute(
                "UPDATE plans SET status = 'superseded', updated_at = ? "
                "WHERE id = ? AND status != 'superseded'",
                (now, pid),
            )
            conn.execute(
                "INSERT INTO plans (id, conversation_id, routine_id, title, goal, "
                "version, status, plan_json, plan_hash, source_message_id, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?)",
                (
                    pid,
                    conversation_id,
                    routine_id,
                    title,
                    goal,
                    version,
                    canonical,
                    digest,
                    source_message_id,
                    now,
                    now,
                ),
            )
        return self.get_plan(pid, version)  # type: ignore[return-value]

    def get_plan(self, plan_id: str, version: int | None = None) -> dict[str, Any] | None:
        if version is None:
            row = self._row(
                "SELECT * FROM plans WHERE id = ? ORDER BY version DESC LIMIT 1",
                (plan_id,),
            )
        else:
            row = self._row(
                "SELECT * FROM plans WHERE id = ? AND version = ?",
                (plan_id, version),
            )
        if row and isinstance(row.get("plan_json"), str):
            row["plan"] = json.loads(row["plan_json"])
        return row

    def approve_plan(self, plan_id: str, version: int, plan_hash: str) -> dict[str, Any]:
        now = utc_now()
        with self._write() as conn:
            row = conn.execute(
                "SELECT plan_hash, status FROM plans WHERE id = ? AND version = ?",
                (plan_id, version),
            ).fetchone()
            if row is None:
                raise ValueError("plan version not found")
            if row["plan_hash"] != plan_hash:
                raise ValueError("plan changed; review the new version before approving")
            if row["status"] == "superseded":
                raise ValueError("this plan version has been superseded")
            conn.execute(
                "UPDATE plans SET status = 'approved', approved_at = ?, updated_at = ? "
                "WHERE id = ? AND version = ?",
                (now, now, plan_id, version),
            )
        return self.get_plan(plan_id, version)  # type: ignore[return-value]

    @staticmethod
    def _plan_result(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        if isinstance(result.get("plan_json"), str):
            result["plan"] = json.loads(result["plan_json"])
        return result

    def get_run_by_idempotency_key(self, idempotency_key: str) -> dict[str, Any] | None:
        return self._row("SELECT * FROM runs WHERE idempotency_key = ?", (idempotency_key,))

    @classmethod
    def _cancel_active_checklist_with(
        cls, conn: sqlite3.Connection, conversation_id: str, *, now: str
    ) -> dict[str, Any] | None:
        checklist = conn.execute(
            "SELECT * FROM task_checklists WHERE conversation_id = ? AND status = 'active' "
            "ORDER BY updated_at DESC LIMIT 1",
            (conversation_id,),
        ).fetchone()
        if checklist is None:
            return None
        conn.execute(
            "UPDATE task_checklist_steps SET status = 'skipped', finished_at = ?, "
            "error_message = COALESCE(error_message, 'Superseded by an approved plan.') "
            "WHERE checklist_id = ? AND status = 'in_progress'",
            (now, str(checklist["id"])),
        )
        conn.execute(
            "UPDATE task_checklists SET status = 'cancelled', current_step_key = NULL, "
            "revision = revision + 1, updated_at = ?, completed_at = ? WHERE id = ?",
            (now, now, str(checklist["id"])),
        )
        refreshed = conn.execute(
            "SELECT * FROM task_checklists WHERE id = ?", (str(checklist["id"]),)
        ).fetchone()
        assert refreshed is not None
        return cls._checklist_task_with(conn, refreshed)

    def claim_plan_execution(
        self,
        plan_id: str,
        version: int,
        plan_hash: str,
    ) -> dict[str, Any]:
        """Atomically approve a plan version and create its one execution run.

        An already approved plan can still be claimed when it was approved for
        use as a routine but has no direct-execution run. A duplicate direct
        claim returns that run without starting a second execution.
        """
        key = f"plan:{plan_id}:v{version}"
        now = utc_now()
        with self._write_immediate() as conn:
            plan_row = conn.execute(
                "SELECT * FROM plans WHERE id = ? AND version = ?",
                (plan_id, version),
            ).fetchone()
            if plan_row is None:
                raise ValueError("plan version not found")
            if plan_row["plan_hash"] != plan_hash:
                raise ValueError("plan changed; review the new version before approving")
            if plan_row["status"] == "superseded":
                raise ValueError("this plan version has been superseded")
            if plan_row["status"] not in {"draft", "approved"}:
                raise ValueError("this plan version is not reviewable")

            conversation_id = str(plan_row["conversation_id"] or "")
            if not conversation_id:
                raise ValueError("this plan has no conversation to run in")
            conversation = conn.execute(
                "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            if conversation is None:
                raise ValueError("this plan's conversation no longer exists")

            existing = conn.execute(
                "SELECT * FROM runs WHERE idempotency_key = ?", (key,)
            ).fetchone()
            if existing is not None:
                if plan_row["status"] != "approved":
                    raise ValueError("an execution run exists for an unapproved plan")
                superseded_checklist = None
                if str(existing["status"]) in {"queued", "running", "waiting"}:
                    superseded_checklist = self._cancel_active_checklist_with(
                        conn, conversation_id, now=now
                    )
                    conn.execute(
                        "DELETE FROM conversation_review_gates WHERE conversation_id = ?",
                        (conversation_id,),
                    )
                return {
                    "plan": self._plan_result(plan_row),
                    "run": dict(existing),
                    "created": False,
                    "superseded_checklist": superseded_checklist,
                }

            if plan_row["status"] == "draft":
                cursor = conn.execute(
                    "UPDATE plans SET status = 'approved', approved_at = ?, updated_at = ? "
                    "WHERE id = ? AND version = ? AND plan_hash = ? AND status = 'draft'",
                    (now, now, plan_id, version, plan_hash),
                )
                if cursor.rowcount != 1:
                    raise ValueError("plan changed; review the new version before approving")

            run_id = new_id()
            conn.execute(
                "INSERT INTO runs (id, plan_id, plan_version, conversation_id, "
                "trigger_type, status, idempotency_key, created_at) "
                "VALUES (?, ?, ?, ?, 'plan_approval', 'queued', ?, ?)",
                (run_id, plan_id, version, conversation_id, key, now),
            )
            self._ensure_run_task_revision_with(conn, run_id, now=now)
            self._seed_run_steps_with(conn, run_id, plan_id, version)
            superseded_checklist = self._cancel_active_checklist_with(
                conn, conversation_id, now=now
            )
            conn.execute(
                "DELETE FROM conversation_review_gates WHERE conversation_id = ?",
                (conversation_id,),
            )
            approved_plan = conn.execute(
                "SELECT * FROM plans WHERE id = ? AND version = ?",
                (plan_id, version),
            ).fetchone()
            run_row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            assert approved_plan is not None and run_row is not None
            return {
                "plan": self._plan_result(approved_plan),
                "run": dict(run_row),
                "created": True,
                "superseded_checklist": superseded_checklist,
            }

    def requeue_failed_plan_execution(self, run_id: str) -> dict[str, Any]:
        """Retry a run that failed before its task could start.

        The same idempotent run row is reused. This preserves exactly-once run
        creation while recording retries through ``attempt``.
        """
        with self._write_immediate() as conn:
            run_row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if run_row is None:
                raise ValueError("run not found")
            if (
                run_row["trigger_type"] != "plan_approval"
                or run_row["status"] != "failed"
                or run_row["error_code"] != "task_start_failed"
            ):
                raise ValueError("Only a plan run that failed to start can be retried.")

            plan_row = conn.execute(
                "SELECT * FROM plans WHERE id = ? AND version = ?",
                (run_row["plan_id"], run_row["plan_version"]),
            ).fetchone()
            if plan_row is None or plan_row["status"] != "approved":
                raise ValueError("The plan changed and needs review before retrying.")
            expected_key = f"plan:{plan_row['id']}:v{plan_row['version']}"
            if run_row["idempotency_key"] != expected_key:
                raise ValueError("The failed run does not match this approved plan.")

            conversation_id = str(run_row["conversation_id"] or "")
            conversation = conn.execute(
                "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            if not conversation_id or conversation is None:
                raise ValueError("This plan's conversation no longer exists.")

            cursor = conn.execute(
                "UPDATE runs SET status = 'queued', attempt = attempt + 1, "
                "started_at = NULL, finished_at = NULL, heartbeat_at = NULL, "
                "error_code = NULL, error_message = NULL "
                "WHERE id = ? AND status = 'failed' AND error_code = 'task_start_failed'",
                (run_id,),
            )
            if cursor.rowcount != 1:
                raise ValueError("This failed run was already retried.")
            conn.execute(
                "UPDATE run_steps SET status = 'queued', tool_name = NULL, "
                "input_summary = NULL, output_summary = NULL, approval_request_id = NULL, "
                "started_at = NULL, finished_at = NULL, retry_count = retry_count + 1, "
                "error_message = NULL WHERE run_id = ?",
                (run_id,),
            )
            self._bump_run_task_revision_with(conn, run_id)
            refreshed_run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            assert refreshed_run is not None
            return {
                "plan": self._plan_result(plan_row),
                "run": dict(refreshed_run),
            }

    def attach_plan_to_routine(self, plan_id: str, version: int, routine_id: str) -> None:
        with self._write() as conn:
            conn.execute(
                "UPDATE plans SET routine_id = ?, updated_at = ? WHERE id = ? AND version = ?",
                (routine_id, utc_now(), plan_id, version),
            )

    def create_run(
        self,
        *,
        trigger_type: str,
        idempotency_key: str,
        plan_id: str | None = None,
        plan_version: int | None = None,
        routine_id: str | None = None,
        conversation_id: str | None = None,
        scheduled_for: str | None = None,
        status: str = "queued",
    ) -> dict[str, Any]:
        rid = new_id()
        now = utc_now()
        with self._write() as conn:
            conn.execute(
                "INSERT INTO runs (id, plan_id, plan_version, routine_id, "
                "conversation_id, trigger_type, scheduled_for, status, "
                "idempotency_key, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rid,
                    plan_id,
                    plan_version,
                    routine_id,
                    conversation_id,
                    trigger_type,
                    scheduled_for,
                    status,
                    idempotency_key,
                    now,
                ),
            )
            self._ensure_run_task_revision_with(conn, rid, now=now)
            self._seed_run_steps_with(conn, rid, plan_id, plan_version)
        return self.get_run(rid)  # type: ignore[return-value]

    def claim_scheduled_run(
        self,
        routine_id: str,
        *,
        scheduled_for: str,
        next_run_at: str | None,
        plan_id: str | None,
        plan_version: int | None,
    ) -> dict[str, Any] | None:
        """Atomically claim one due occurrence and advance its routine."""
        now = utc_now()
        key = f"routine:{routine_id}:{scheduled_for}:v{plan_version or 0}"
        with self._write() as conn:
            active = conn.execute(
                "SELECT 1 FROM runs WHERE routine_id = ? "
                "AND status IN ('queued', 'running', 'waiting') LIMIT 1",
                (routine_id,),
            ).fetchone()
            if active:
                return None
            rid = new_id()
            try:
                conn.execute(
                    "INSERT INTO runs (id, plan_id, plan_version, routine_id, "
                    "trigger_type, scheduled_for, status, idempotency_key, created_at) "
                    "VALUES (?, ?, ?, ?, 'schedule', ?, 'queued', ?, ?)",
                    (rid, plan_id, plan_version, routine_id, scheduled_for, key, now),
                )
            except sqlite3.IntegrityError:
                return None
            conn.execute(
                "UPDATE automations SET next_run_at = ?, updated_at = ? WHERE id = ?",
                (next_run_at, now, routine_id),
            )
            self._ensure_run_task_revision_with(conn, rid, now=now)
            self._seed_run_steps_with(conn, rid, plan_id, plan_version)
        return self.get_run(rid)

    def _seed_run_steps_with(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        plan_id: str | None,
        plan_version: int | None,
    ) -> None:
        """Seed queued run steps inside the caller's open transaction."""
        if not plan_id or plan_version is None:
            return
        plan = conn.execute(
            "SELECT plan_json FROM plans WHERE id = ? AND version = ?",
            (plan_id, plan_version),
        ).fetchone()
        if plan is None:
            return
        try:
            payload = json.loads(plan["plan_json"])
        except (TypeError, ValueError):
            payload = None
        steps = payload.get("steps") if isinstance(payload, dict) else None
        if not isinstance(steps, list):
            return
        seeded = False
        for ordinal, step in enumerate(steps):
            if not isinstance(step, dict):
                continue
            conn.execute(
                "INSERT INTO run_steps (id, run_id, step_key, ordinal, title, status) "
                "VALUES (?, ?, ?, ?, ?, 'queued')",
                (
                    new_id(),
                    run_id,
                    str(step.get("key") or f"step-{ordinal + 1}"),
                    ordinal,
                    str(step.get("title") or f"Step {ordinal + 1}"),
                ),
            )
            seeded = True
        if seeded:
            self._bump_run_task_revision_with(conn, run_id)

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        return self._row("SELECT * FROM runs WHERE id = ?", (run_id,))

    def list_runs(self, *, routine_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if routine_id:
            return self._rows(
                "SELECT * FROM runs WHERE routine_id = ? ORDER BY created_at DESC LIMIT ?",
                (routine_id, limit),
            )
        return self._rows("SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,))

    def transition_run(
        self,
        run_id: str,
        status: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        started = now if status == "running" else None
        finished = (
            now
            if status in {"completed", "failed", "cancelled", "interrupted", "skipped"}
            else None
        )
        with self._write() as conn:
            previous = conn.execute(
                "SELECT status, routine_id FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            cursor = conn.execute(
                "UPDATE runs SET status = ?, started_at = COALESCE(started_at, ?), "
                "finished_at = COALESCE(?, finished_at), heartbeat_at = ?, "
                "error_code = ?, error_message = ? WHERE id = ?",
                (status, started, finished, now, error_code, error_message, run_id),
            )
            if cursor.rowcount:
                self._bump_run_task_revision_with(conn, run_id, now=now)
                if (
                    previous is not None
                    and previous["routine_id"]
                    and previous["status"] != status
                    and status in {"completed", "failed"}
                ):
                    self._mark_routine_result_with(
                        conn, previous["routine_id"], success=status == "completed", now=now
                    )
        return self.get_run(run_id)  # type: ignore[return-value]

    def recover_stale_runs(self, stale_before: str) -> int:
        with self._write() as conn:
            stale = conn.execute(
                "SELECT id FROM runs WHERE status IN ('running', 'waiting', 'queued') "
                "AND COALESCE(heartbeat_at, started_at, created_at) < ?",
                (stale_before,),
            ).fetchall()
            now = utc_now()
            cursor = conn.execute(
                "UPDATE runs SET status = 'interrupted', finished_at = ?, "
                "error_code = 'process_restart', "
                "error_message = 'Collie restarted while this run was active.' "
                "WHERE status IN ('running', 'waiting', 'queued') "
                "AND COALESCE(heartbeat_at, started_at, created_at) < ?",
                (now, stale_before),
            )
            for row in stale:
                self._bump_run_task_revision_with(conn, str(row["id"]), now=now)
            return cursor.rowcount

    def upsert_run_step(
        self,
        run_id: str,
        step_key: str,
        *,
        ordinal: int,
        title: str,
        status: str,
        tool_name: str | None = None,
        input_summary: str | None = None,
        output_summary: str | None = None,
        error_message: str | None = None,
    ) -> dict[str, Any]:
        sid = new_id()
        now = utc_now()
        with self._write() as conn:
            existing = conn.execute(
                "SELECT * FROM run_steps WHERE run_id = ? AND step_key = ?",
                (run_id, step_key),
            ).fetchone()
            existing_status = (
                self._normalize_run_step_status(str(existing["status"]))
                if existing is not None
                else None
            )
            incoming_status = self._normalize_run_step_status(status)
            status_rank = {
                "pending": 0,
                "in_progress": 1,
                "completed": 2,
                "failed": 2,
                "skipped": 2,
                "blocked": 2,
            }
            if existing_status is not None and status_rank.get(
                incoming_status, -1
            ) < status_rank.get(existing_status, -1):
                raise ValueError("A run step cannot move backwards.")
            preserve_terminal = (
                existing_status in {"completed", "failed", "skipped", "blocked"}
                and incoming_status != existing_status
            )
            if preserve_terminal:
                raise ValueError("A terminal run step cannot move backwards.")
            started = (
                now if status in {"running", "waiting", "completed", "failed", "blocked"} else None
            )
            finished = now if status in {"completed", "failed", "skipped", "blocked"} else None
            conn.execute(
                "INSERT INTO run_steps (id, run_id, step_key, ordinal, title, status, "
                "tool_name, input_summary, output_summary, started_at, finished_at, "
                "error_message) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(run_id, step_key) DO UPDATE SET status = excluded.status, "
                "tool_name = COALESCE(excluded.tool_name, run_steps.tool_name), "
                "input_summary = COALESCE(excluded.input_summary, run_steps.input_summary), "
                "output_summary = COALESCE(excluded.output_summary, run_steps.output_summary), "
                "started_at = COALESCE(run_steps.started_at, excluded.started_at), "
                "finished_at = excluded.finished_at, error_message = excluded.error_message",
                (
                    sid,
                    run_id,
                    step_key,
                    ordinal,
                    title,
                    status,
                    tool_name,
                    input_summary,
                    output_summary,
                    started,
                    finished,
                    error_message,
                ),
            )
            self._bump_run_task_revision_with(conn, run_id, now=now)
        return self._row(
            "SELECT * FROM run_steps WHERE run_id = ? AND step_key = ?",
            (run_id, step_key),
        )  # type: ignore[return-value]

    def list_run_steps(self, run_id: str) -> list[dict[str, Any]]:
        return self._rows("SELECT * FROM run_steps WHERE run_id = ? ORDER BY ordinal", (run_id,))

    # -- run records (telemetry) ----------------------------------------------------------------

    def record_turn_event(
        self,
        *,
        turn_id: str,
        conversation_id: str | None = None,
        session_key: str | None = None,
        turn_kind: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        status: str | None = None,
        error_message: str | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
        latency_ms: int | None = None,
        tool_count: int = 0,
        prompt_hash: str | None = None,
        tool_schema_hash: str | None = None,
        config_hash: str | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> None:
        """Insert or update one turn event row (upsert keyed by id).

        The recorder writes a ``running`` row when a turn starts and an
        upsert with the final status when it finishes; COALESCE keeps the
        start-time fields (and the ``turn_kind`` captured at start) intact
        across the two writes. Defaults are applied on INSERT only so a
        finishing write can never clobber values it does not carry.
        """
        with self._write() as conn:
            updated = conn.execute(
                """
                UPDATE turn_events SET
                    conversation_id = COALESCE(?, conversation_id),
                    session_key = COALESCE(?, session_key),
                    turn_kind = COALESCE(?, turn_kind),
                    provider = COALESCE(?, provider),
                    model = COALESCE(?, model),
                    status = COALESCE(?, status),
                    error_message = COALESCE(?, error_message),
                    tokens_in = COALESCE(?, tokens_in),
                    tokens_out = COALESCE(?, tokens_out),
                    latency_ms = COALESCE(?, latency_ms),
                    tool_count = COALESCE(?, tool_count),
                    prompt_hash = COALESCE(?, prompt_hash),
                    tool_schema_hash = COALESCE(?, tool_schema_hash),
                    config_hash = COALESCE(?, config_hash),
                    started_at = COALESCE(?, started_at),
                    finished_at = COALESCE(?, finished_at)
                WHERE id = ?
                """,
                (
                    conversation_id,
                    session_key,
                    turn_kind,
                    provider,
                    model,
                    status,
                    error_message,
                    tokens_in,
                    tokens_out,
                    latency_ms,
                    tool_count,
                    prompt_hash,
                    tool_schema_hash,
                    config_hash,
                    started_at,
                    finished_at,
                    turn_id,
                ),
            )
            if updated.rowcount == 0:
                conn.execute(
                    """
                    INSERT INTO turn_events (
                        id, conversation_id, session_key, turn_kind, provider, model,
                        status, error_message, tokens_in, tokens_out, latency_ms,
                        tool_count, prompt_hash, tool_schema_hash, config_hash,
                        started_at, finished_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        turn_id,
                        conversation_id,
                        session_key,
                        turn_kind or "chat",
                        provider,
                        model,
                        status or "running",
                        error_message,
                        tokens_in,
                        tokens_out,
                        latency_ms,
                        tool_count,
                        prompt_hash,
                        tool_schema_hash,
                        config_hash,
                        started_at or utc_now(),
                        finished_at,
                    ),
                )

                if started_at is not None and (turn_kind or "chat") != "subagent":
                    self._increment_product_metrics(
                        conn,
                        started_at,
                        runs=1,
                        interactive_runs=int((turn_kind or "chat") in {"chat", "plan"}),
                    )

    def record_tool_event(
        self,
        *,
        tool_id: str,
        turn_id: str,
        tool_name: str,
        action: str | None = None,
        resource: str | None = None,
        input_summary: str | None = None,
        output_summary: str | None = None,
        status: str = "running",
        error_message: str | None = None,
        latency_ms: int | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> None:
        """Insert or update one tool event row (upsert keyed by id).

        ``started_at`` defaults to now on INSERT only, so the finishing
        write preserves the original start time.
        """
        with self._write() as conn:
            updated = conn.execute(
                """
                UPDATE tool_events SET
                    action = COALESCE(?, action),
                    resource = COALESCE(?, resource),
                    input_summary = COALESCE(?, input_summary),
                    output_summary = COALESCE(?, output_summary),
                    status = COALESCE(?, status),
                    error_message = COALESCE(?, error_message),
                    latency_ms = COALESCE(?, latency_ms),
                    started_at = COALESCE(?, started_at),
                    finished_at = COALESCE(?, finished_at)
                WHERE id = ?
                """,
                (
                    action,
                    resource,
                    input_summary,
                    output_summary,
                    status,
                    error_message,
                    latency_ms,
                    started_at,
                    finished_at,
                    tool_id,
                ),
            )
            if updated.rowcount == 0:
                conn.execute(
                    """
                    INSERT INTO tool_events (
                        id, turn_id, tool_name, action, resource, input_summary,
                        output_summary, status, error_message, latency_ms,
                        started_at, finished_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tool_id,
                        turn_id,
                        tool_name,
                        action,
                        resource,
                        input_summary,
                        output_summary,
                        status,
                        error_message,
                        latency_ms,
                        started_at or utc_now(),
                        finished_at,
                    ),
                )

                self._increment_product_metrics(conn, started_at, tool_calls=1)

    def list_turn_events(
        self,
        conversation_id: str | None = None,
        session_key: str | None = None,
        since: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """List turn events, most recent first, with optional filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if conversation_id:
            clauses.append("conversation_id = ?")
            params.append(conversation_id)
        if session_key:
            clauses.append("session_key = ?")
            params.append(session_key)
        if since:
            clauses.append("started_at >= ?")
            params.append(since)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        return self._rows(
            f"SELECT * FROM turn_events {where} ORDER BY started_at DESC LIMIT ?",
            tuple(params),
        )

    def list_tool_events(
        self,
        turn_id: str | None = None,
        tool_name: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """List tool events, most recent first, with optional filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if turn_id:
            clauses.append("turn_id = ?")
            params.append(turn_id)
        if tool_name:
            clauses.append("tool_name = ?")
            params.append(tool_name)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        return self._rows(
            f"SELECT * FROM tool_events {where} ORDER BY started_at DESC LIMIT ?",
            tuple(params),
        )

    def turn_event_stats(self, since: str | None = None) -> list[dict[str, Any]]:
        """Per-tool status counts (feeds Gardener evidence queries)."""
        if since:
            rows = self._rows(
                """
                SELECT tool_name, status, COUNT(*) AS count FROM tool_events
                WHERE started_at >= ? GROUP BY tool_name, status
                ORDER BY tool_name, status
                """,
                (since,),
            )
        else:
            rows = self._rows(
                """
                SELECT tool_name, status, COUNT(*) AS count FROM tool_events
                GROUP BY tool_name, status ORDER BY tool_name, status
                """
            )
        return [
            {"tool_name": row["tool_name"], "status": row["status"], "count": int(row["count"])}
            for row in rows
        ]

    # -- data management ----------------------------------------------------------------------------

    # Append-only telemetry and journal rows are read back as Gardener evidence
    # and as the "recently remembered" history, so they are bounded by age rather
    # than by row count. Artifact snapshots are bounded per artifact instead:
    # the rollback rail only needs the recent chain.
    TELEMETRY_RETENTION_DAYS = 90
    ARTIFACT_VERSION_RETENTION = 20
    _VACUUM_FREELIST_PAGES = 2000

    def sweep_telemetry(
        self,
        *,
        retention_days: int = TELEMETRY_RETENTION_DAYS,
        max_artifact_versions: int = ARTIFACT_VERSION_RETENTION,
    ) -> dict[str, int]:
        """Drop telemetry and journal rows that fell outside their bounds.

        Returns how many rows each table lost. ``tool_events`` is deleted
        explicitly rather than left to the ``turn_events`` cascade so its count
        stays meaningful.
        """
        if retention_days < 1 or max_artifact_versions < 1:
            raise ValueError("Retention bounds must be positive")
        cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).isoformat(timespec="seconds")
        with self._write() as conn:
            tool_events = conn.execute(
                "DELETE FROM tool_events WHERE turn_id IN ("
                "SELECT id FROM turn_events WHERE started_at < ?)",
                (cutoff,),
            ).rowcount
            turn_events = conn.execute(
                "DELETE FROM turn_events WHERE started_at < ?", (cutoff,)
            ).rowcount
            memory_journal = conn.execute(
                "DELETE FROM memory_journal WHERE created_at < ?", (cutoff,)
            ).rowcount
            artifact_versions = conn.execute(
                "DELETE FROM artifact_versions WHERE id IN ("
                "SELECT id FROM (SELECT id, ROW_NUMBER() OVER ("
                "PARTITION BY artifact_type, artifact_key ORDER BY version DESC"
                ") AS artifact_rank FROM artifact_versions) WHERE artifact_rank > ?)",
                (max_artifact_versions,),
            ).rowcount
        self._compact_if_fragmented()
        return {
            "tool_events": tool_events,
            "turn_events": turn_events,
            "memory_journal": memory_journal,
            "artifact_versions": artifact_versions,
        }

    def _compact_if_fragmented(self) -> None:
        """Reclaim freed pages once a sweep has left enough slack to be worth it.

        Best-effort: the rows are already gone and their pages are reusable, so
        a failed compaction (a concurrent reader holding the file, say) must not
        interrupt startup.
        """
        with self._lock:
            row = self._conn.execute("PRAGMA freelist_count").fetchone()
            if row is None or int(row[0]) < self._VACUUM_FREELIST_PAGES:
                return
            with suppress(sqlite3.Error):
                self._conn.execute("VACUUM")

    def export_all(self) -> dict[str, Any]:
        """Full data export (for F104 data export)."""
        # Include telemetry that is still queued in the writer thread, or the
        # export would silently omit recent-but-not-yet-durable records.
        from collie_core.telemetry.recorder import RunRecorder

        recorder = RunRecorder.active_for(self)
        if recorder is not None:
            recorder.flush()
        return {
            "exported_at": utc_now(),
            "schema_version": self.schema_version,
            "conversations": self.list_conversations(include_archived=True),
            "messages": self._rows("SELECT * FROM messages ORDER BY created_at"),
            "profile": self.all_profile(),
            "people": self.list_people(),
            "important_dates": self.list_dates(),
            "reminders": self.list_reminders(include_completed=True),
            "automations": self.list_automations(),
            "plans": self._rows("SELECT * FROM plans ORDER BY created_at"),
            "runs": self.list_runs(limit=10000),
            "run_steps": self._rows("SELECT * FROM run_steps ORDER BY run_id, ordinal"),
            "run_task_state_revisions": self._rows(
                "SELECT * FROM run_task_state_revisions ORDER BY run_id"
            ),
            "plan_change_requests": self._rows(
                "SELECT * FROM plan_change_requests ORDER BY requested_at"
            ),
            "task_checklists": self._rows("SELECT * FROM task_checklists ORDER BY created_at"),
            "task_checklist_steps": self._rows(
                "SELECT * FROM task_checklist_steps ORDER BY checklist_id, ordinal"
            ),
            "conversation_review_gates": self._rows(
                "SELECT * FROM conversation_review_gates ORDER BY declared_at"
            ),
            "turn_events": self._rows("SELECT * FROM turn_events ORDER BY started_at"),
            "tool_events": self._rows("SELECT * FROM tool_events ORDER BY started_at"),
            "memory_journal": self._rows("SELECT * FROM memory_journal ORDER BY created_at"),
            "artifact_versions": self._rows(
                "SELECT * FROM artifact_versions ORDER BY created_at, version"
            ),
            "approval_rules": self.list_approval_rules(),
            "approval_requests": self._rows(
                "SELECT * FROM approval_requests ORDER BY requested_at"
            ),
            "shopping_items": self._rows("SELECT * FROM shopping_items ORDER BY created_at"),
            "expenses": self._rows("SELECT * FROM expenses ORDER BY spent_at"),
            "budgets": self.list_budgets(),
            "health_logs": self._rows("SELECT * FROM health_logs ORDER BY logged_on"),
            "services": self.list_services(),
            "connector_definitions": self.list_connector_definitions(),
            "connector_connections": self.list_connector_connections(),
            "connector_tools": self._rows(
                "SELECT * FROM connector_tool_cache ORDER BY connection_id, remote_tool_name"
            ),
            "subagents": self.list_subagents(),
            "providers": self.list_providers(),
            "settings": self.all_settings(),
        }

    def clear_all(self) -> None:
        """Wipe all user data (for F105 data deletion)."""
        # Suspend + drain telemetry first: queued recorder writes must not
        # execute after the wipe and resurrect deleted rows. The recorder
        # stays suspended until the deletes finish, so hooks enqueueing
        # mid-wipe are dropped too, then recording resumes for new turns.
        from collie_core.telemetry.recorder import RunRecorder

        recorder = RunRecorder.active_for(self)
        if recorder is not None:
            recorder.suspend_and_drain()
        try:
            # Children before parents: run_steps cascades from runs anyway, but
            # usage (FK -> providers), connector_tool_cache (FK -> connections),
            # messages (FK -> conversations), and plans/runs must go first so no
            # foreign-key violation aborts the wipe halfway.
            tables = [
                "conversation_branches",
                "branch_request_tombstones",
                "product_metrics_daily",
                "product_metrics_source",
                "task_checklist_steps",
                "task_checklists",
                "conversation_review_gates",
                "plan_change_requests",
                "run_task_state_revisions",
                "tool_events",
                "turn_events",
                "memory_journal",
                "artifact_versions",
                "run_steps",
                "approval_requests",
                "approval_rules",
                "runs",
                "plans",
                "messages",
                "conversations",
                "profile",
                "people",
                "important_dates",
                "reminders",
                "automations",
                "shopping_items",
                "expenses",
                "budgets",
                "health_logs",
                "services",
                "connector_tool_cache",
                "connector_connections",
                "connector_definitions",
                "subagents",
                "usage",
                "usage_hourly",
                "providers",
                "settings",
            ]
            with self._write() as conn:
                for table in tables:
                    conn.execute(f"DELETE FROM {table}")
        finally:
            if recorder is not None:
                recorder.resume()
