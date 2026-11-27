"""
Database Schema Migrations (PostgreSQL)
---------------------------------------
Handles initialization and incremental schema migrations for PostgreSQL.

Adapted from src/db/migrations.py (SQLite). Key differences:
  - Uses information_schema.columns instead of PRAGMA table_info
  - Executes migration SQL statement-by-statement (no executescript)
  - Uses ALTER TABLE ... ADD COLUMN IF NOT EXISTS (PostgreSQL 9.6+)
  - Boolean flags are native BOOLEAN (not INTEGER 0/1)
  - Timestamps are TIMESTAMPTZ with server-side defaults
"""

from datetime import datetime, timezone
from pathlib import Path
from .postgres_connection import PostgresConnection


SCHEMA_FILE = Path(__file__).parent / "postgres_schema.sql"


def _column_exists(conn, table_name: str, column_name: str) -> bool:
    """Check whether a column exists in a PostgreSQL table."""
    with conn.session() as c:
        with c.cursor() as cur:
            cur.execute(
                """
                SELECT 1 FROM information_schema.columns
                WHERE table_name = %s AND column_name = %s;
                """,
                (table_name, column_name),
            )
            return cur.fetchone() is not None


def _execute_sql_script(conn, sql: str) -> None:
    """Execute a multi-statement SQL script, stripping comments and empties."""
    cleaned_lines = []
    for line in sql.split("\n"):
        stripped = line.strip()
        # Skip full-line comments
        if stripped.startswith("--"):
            continue
        # Remove inline comments (everything after --)
        if "--" in line and not stripped.startswith("--"):
            line = line.split("--", 1)[0]
        cleaned_lines.append(line)
    cleaned = "\n".join(cleaned_lines)
    with conn.session() as c:
        with c.cursor() as cur:
            for statement in cleaned.split(";"):
                stmt = statement.strip()
                if stmt:
                    cur.execute(stmt)



def _current_version(conn) -> int:
    """Return the current schema migration version."""

    try:
        with conn.session() as c:
            with c.cursor() as cur:
                cur.execute("""
                    SELECT MAX(version) AS max_version
                    FROM schema_migrations;
                """)

                row = cur.fetchone()

                if not row:
                    return 0

                version = row["max_version"]

                return int(version) if version is not None else 0

    except Exception as exc:
        # Only treat a genuinely missing migration table as version 0.
        # Do not silently hide connection, permission or query errors.
        if "does not exist" in str(exc).lower():
            return 0
        raise


def _record_version(conn, version: int) -> None:
    """Record a completed migration version."""
    with conn.session() as c:
        with c.cursor() as cur:
            cur.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (%s, %s);",
                (version, datetime.now(timezone.utc).isoformat()),
            )


def apply_migrations(db: PostgresConnection) -> int:
    """
    Applies baseline schema and any incremental migrations.
    Returns the current migration version.
    """
    current_version = _current_version(db)

    # Migration 1: Baseline schema
    if current_version < 1:
        schema_sql = SCHEMA_FILE.read_text(encoding="utf-8")
        _execute_sql_script(db, schema_sql)
        _record_version(db, 1)
        current_version = 1

    # Migration 2: AI Generation audit columns and ai_usage_ledger table
    if current_version < 2:
        with db.session() as c:
            with c.cursor() as cur:
                new_columns = [
                    ("language", "TEXT NOT NULL DEFAULT 'en-GB'"),
                    ("prompt_text", "TEXT"),
                    ("prompt_hash", "TEXT"),
                    ("caption_snapshot", "TEXT"),
                    ("context_snapshot", "TEXT"),
                    ("status", "TEXT NOT NULL DEFAULT 'success'"),
                    ("error_message", "TEXT"),
                    ("input_tokens", "INTEGER NOT NULL DEFAULT 0"),
                    ("output_tokens", "INTEGER NOT NULL DEFAULT 0"),
                    ("estimated_cost_usd", "REAL NOT NULL DEFAULT 0.0"),
                    ("duration_seconds", "REAL NOT NULL DEFAULT 0.0"),
                    ("provider_request_id", "TEXT"),
                ]
                for col_name, col_def in new_columns:
                    if not _column_exists(db, "alt_text_versions", col_name):
                        cur.execute(
                            f"ALTER TABLE alt_text_versions ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
                        )

                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ai_usage_ledger (
                        id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                        image_id TEXT REFERENCES image_assets(id) ON DELETE SET NULL,
                        provider TEXT NOT NULL,
                        model TEXT NOT NULL,
                        input_tokens INTEGER NOT NULL DEFAULT 0,
                        output_tokens INTEGER NOT NULL DEFAULT 0,
                        estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_ai_usage_project ON ai_usage_ledger(project_id);"
                )
        _record_version(db, 2)
        current_version = 2

    # Migration 3: Figure Groups & Multi-Image Caption Association (Phase 4.1)
    if current_version < 3:
        with db.session() as c:
            with c.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS figure_groups (
                        id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                        caption_text TEXT NOT NULL,
                        caption_page_number INTEGER NOT NULL,
                        caption_position TEXT,
                        figure_label TEXT,
                        is_cross_page BOOLEAN NOT NULL DEFAULT FALSE,
                        review_status TEXT NOT NULL DEFAULT 'candidate',
                        review_reasons TEXT NOT NULL DEFAULT '[]',
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_figure_groups_project ON figure_groups(project_id);"
                )

                image_group_cols = [
                    ("group_id", "TEXT REFERENCES figure_groups(id) ON DELETE SET NULL"),
                    ("association_type", "TEXT NOT NULL DEFAULT 'single'"),
                    ("association_confidence", "REAL NOT NULL DEFAULT 1.0"),
                    ("panel_label", "TEXT"),
                ]
                for col_name, col_def in image_group_cols:
                    if not _column_exists(db, "image_assets", col_name):
                        cur.execute(
                            f"ALTER TABLE image_assets ADD COLUMN IF NOT EXISTS {col_name} {col_def};"
                        )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_image_assets_group ON image_assets(group_id);"
                )
        _record_version(db, 3)
        current_version = 3

    # Migration 4: Audit Events Table (Editor Workflow)
    if current_version < 4:
        with db.session() as c:
            with c.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS audit_events (
                        id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                        event_type TEXT NOT NULL,
                        target_type TEXT NOT NULL,
                        target_id TEXT NOT NULL,
                        details TEXT NOT NULL DEFAULT '{}',
                        actor_id TEXT DEFAULT 'editor',
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_audit_events_project ON audit_events(project_id);"
                )
        _record_version(db, 4)
        current_version = 4

    # Migration 5: Add figure_count column to exports table and backfill
    if current_version < 5:
        with db.session() as c:
            with c.cursor() as cur:
                if not _column_exists(db, "exports", "figure_count"):
                    cur.execute(
                        "ALTER TABLE exports ADD COLUMN IF NOT EXISTS figure_count INTEGER NOT NULL DEFAULT 0;"
                    )
                # Backfill existing export figure_counts from audit_events
                cur.execute(
                    """
                    SELECT target_id, details FROM audit_events
                    WHERE target_type = 'export' AND event_type = 'docx_exported';
                    """
                )
                import json

                for row in cur.fetchall():
                    target_id = row["target_id"]
                    details_str = row["details"]
                    try:
                        details = json.loads(details_str) if isinstance(details_str, str) else details_str or {}
                        fc = details.get("figure_count")
                        if fc is not None:
                            cur.execute(
                                "UPDATE exports SET figure_count = %s WHERE id = %s;",
                                (int(fc), target_id),
                            )
                    except Exception:
                        pass
        _record_version(db, 5)
        current_version = 5

    # Ensure owner_id column exists on projects for multi-user authorization
    if not _column_exists(db, "projects", "owner_id"):
        with db.session() as c:
            with c.cursor() as cur:
                cur.execute(
                    "ALTER TABLE projects ADD COLUMN IF NOT EXISTS owner_id TEXT;"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_projects_owner ON projects(owner_id);"
                )

    # Migration 6: Upload keys table for direct-to-Blob uploads
    if current_version < 6:
        with db.session() as c:
            with c.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS upload_keys (
                        id TEXT PRIMARY KEY,
                        upload_key TEXT NOT NULL UNIQUE,
                        project_id TEXT,
                        status TEXT NOT NULL DEFAULT 'uploading',
                        owner_id TEXT,
                        filename TEXT NOT NULL DEFAULT 'upload.pdf',
                        expected_size INTEGER NOT NULL DEFAULT 0,
                        blob_key TEXT,
                        token_issued BOOLEAN NOT NULL DEFAULT FALSE,
                        content_type TEXT NOT NULL,
                        source_storage_key TEXT,
                        source_checksum TEXT,
                        source_size INTEGER,
                        total_chunks INTEGER,
                        chunk_size INTEGER,
                        uploaded_chunks INTEGER DEFAULT 0,
                        temp_dir TEXT,
                        expires_at TIMESTAMPTZ NOT NULL,
                        error_message TEXT,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_upload_keys_status ON upload_keys(status);"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_upload_keys_project ON upload_keys(project_id);"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_upload_keys_expires ON upload_keys(expires_at);"
                )
        _record_version(db, 6)
        current_version = 6

    if current_version < 7:
        with db.session() as c:
            with c.cursor() as cur:
                cur.execute("ALTER TABLE upload_keys ADD COLUMN IF NOT EXISTS owner_id TEXT;")
                cur.execute("ALTER TABLE upload_keys ADD COLUMN IF NOT EXISTS filename TEXT NOT NULL DEFAULT 'upload.pdf';")
                cur.execute("ALTER TABLE upload_keys ADD COLUMN IF NOT EXISTS expected_size BIGINT NOT NULL DEFAULT 0;")
                cur.execute("ALTER TABLE upload_keys ADD COLUMN IF NOT EXISTS blob_key TEXT;")
                cur.execute("ALTER TABLE upload_keys ADD COLUMN IF NOT EXISTS token_issued BOOLEAN NOT NULL DEFAULT FALSE;")
        _record_version(db, 7)
        current_version = 7

    if current_version < 8:
        with db.session() as c:
            with c.cursor() as cur:
                cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS lease_updated_at TIMESTAMPTZ;")
                cur.execute("CREATE INDEX IF NOT EXISTS idx_image_project_dedupe ON image_assets(project_id, page_number, xref, placement_index);")
        _record_version(db, 8)
        current_version = 8

    if current_version < 9:
        with db.session() as c:
            with c.cursor() as cur:
                cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS page_numbers TEXT;")
        _record_version(db, 9)
        current_version = 9

    if current_version < 10:
        with db.session() as c:
            with c.cursor() as cur:
                cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS total_pages INTEGER NOT NULL DEFAULT 0;")
                cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS completed_pages INTEGER NOT NULL DEFAULT 0;")
                cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS pages_to_process INTEGER NOT NULL DEFAULT 0;")
                cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS total_batches INTEGER NOT NULL DEFAULT 0;")
                cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS completed_batches INTEGER NOT NULL DEFAULT 0;")
                cur.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS worker_id TEXT;")
                cur.execute(
                    """CREATE TABLE IF NOT EXISTS job_batches (
                        job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                        batch_index INTEGER NOT NULL,
                        page_numbers TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'queued',
                        attempt_count INTEGER NOT NULL DEFAULT 0,
                        max_attempts INTEGER NOT NULL DEFAULT 3,
                        error_message TEXT,
                        started_at TIMESTAMPTZ,
                        completed_at TIMESTAMPTZ,
                        lease_updated_at TIMESTAMPTZ,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (job_id, batch_index)
                    );"""
                )
                cur.execute("CREATE INDEX IF NOT EXISTS idx_job_batches_status ON job_batches(job_id,status);")
        _record_version(db, 10)
        current_version = 10

    # Migration 11: Durable Cleanup Operations Manifest Table
    if current_version < 11:
        with db.session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS cleanup_operations (
                        id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                        cleanup_mode TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'pending',
                        target_blob_keys TEXT NOT NULL,
                        deleted_blob_keys TEXT NOT NULL DEFAULT '[]',
                        missing_blob_keys TEXT NOT NULL DEFAULT '[]',
                        failed_blob_keys TEXT NOT NULL DEFAULT '{}',
                        db_records_summary TEXT NOT NULL DEFAULT '{}',
                        audit_summary TEXT NOT NULL DEFAULT '[]',
                        error_message TEXT,
                        retry_count INTEGER NOT NULL DEFAULT 0,
                        started_at TIMESTAMPTZ,
                        completed_at TIMESTAMPTZ,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_cleanup_ops_project ON cleanup_operations(project_id, status);"
                )
        _record_version(db, 11)
        current_version = 11

    # Migration 12: Lease token and expiration columns on cleanup_operations for crash recovery
    if current_version < 12:
        with db.session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "ALTER TABLE cleanup_operations ADD COLUMN IF NOT EXISTS lease_token TEXT;"
                )
                cur.execute(
                    "ALTER TABLE cleanup_operations ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ;"
                )
        _record_version(db, 12)
        current_version = 12

    # Migration 13: Persistent Word document design configuration on projects
    if current_version < 13:
        with db.session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "ALTER TABLE projects ADD COLUMN IF NOT EXISTS doc_design_config TEXT;"
                )
        _record_version(db, 13)
        current_version = 13

    # Migration 14: User-level Word document preferences + safe migration from owned projects
    if current_version < 14:
        with db.session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS user_doc_preferences (
                        user_id TEXT PRIMARY KEY,
                        doc_design_config TEXT NOT NULL,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                if _column_exists(db, "projects", "owner_id") and _column_exists(db, "projects", "doc_design_config"):
                    cur.execute(
                        """
                        INSERT INTO user_doc_preferences (user_id, doc_design_config, updated_at)
                        SELECT DISTINCT ON (owner_id)
                            owner_id,
                            doc_design_config,
                            COALESCE(updated_at, CURRENT_TIMESTAMP)
                        FROM projects
                        WHERE owner_id IS NOT NULL AND BTRIM(owner_id) <> ''
                          AND doc_design_config IS NOT NULL AND BTRIM(doc_design_config) <> ''
                        ORDER BY owner_id, updated_at DESC
                        ON CONFLICT (user_id) DO NOTHING;
                        """
                    )
        _record_version(db, 14)
        current_version = 14

    # Migration 15: Database-level unique constraint on (project_id, page_number, xref, placement_index)
    if current_version < 15:
        with db.session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT project_id, page_number, xref, placement_index, COUNT(*) AS cnt
                    FROM image_assets
                    GROUP BY project_id, page_number, xref, placement_index
                    HAVING COUNT(*) > 1;
                    """
                )
                dups = cur.fetchall()
                if dups:
                    dup_summary = [dict(r) for r in dups[:10]]
                    raise RuntimeError(
                        f"Cannot apply unique index uq_image_assets_source: found {len(dups)} duplicate "
                        f"source key(s) in image_assets (sample: {dup_summary}). Resolve duplicates explicitly first."
                    )
                cur.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_image_assets_source "
                    "ON image_assets(project_id, page_number, xref, placement_index);"
                )
        _record_version(db, 15)
        current_version = 15

    # Migration 16: User-level custom system prompts
    if current_version < 16:
        with db.session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS user_system_prompts (
                        id TEXT PRIMARY KEY,
                        user_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        prompt_text TEXT NOT NULL,
                        is_active BOOLEAN NOT NULL DEFAULT FALSE,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                    );
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_user_system_prompts_user_id ON user_system_prompts(user_id);"
                )
        _record_version(db, 16)
        current_version = 16

    # Migration 17: Tombstones for permanently deleted extracted images
    if current_version < 17:
        with db.session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS deleted_image_tombstones (
                        project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                        page_number INTEGER NOT NULL,
                        xref INTEGER NOT NULL,
                        placement_index INTEGER NOT NULL,
                        deleted_image_id TEXT NOT NULL,
                        deleted_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY (project_id, page_number, xref, placement_index)
                    );
                    """
                )
        _record_version(db, 17)
        current_version = 17

    # Migration 18: Scope deleted_image_tombstones by source_checksum
    if current_version < 18:
        with db.session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "ALTER TABLE deleted_image_tombstones ADD COLUMN IF NOT EXISTS source_checksum TEXT NOT NULL DEFAULT '';"
                )
                cur.execute(
                    """
                    UPDATE deleted_image_tombstones d
                    SET source_checksum = COALESCE(p.source_checksum, '')
                    FROM projects p
                    WHERE p.id = d.project_id AND d.source_checksum = '';
                    """
                )
        _record_version(db, 18)
        current_version = 18

    return current_version
