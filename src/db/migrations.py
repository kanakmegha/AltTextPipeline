"""
Database Schema Migrations
--------------------------
Handles initialization and incremental schema migrations.
"""

from datetime import datetime, timezone
from pathlib import Path
from .connection import DatabaseConnection


SCHEMA_FILE = Path(__file__).parent / "schema.sql"


def apply_migrations(db: DatabaseConnection) -> int:
    """
    Applies baseline schema and any incremental migrations.
    Returns the current migration version.
    """
    with db.session() as conn:
        # 1. Ensure migrations table exists
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            """
        )

        cursor = conn.execute("SELECT MAX(version) FROM schema_migrations;")
        row = cursor.fetchone()
        current_version = row[0] if (row and row[0] is not None) else 0

        # Migration 1: Baseline schema
        if current_version < 1:
            schema_sql = SCHEMA_FILE.read_text(encoding="utf-8")
            conn.executescript(schema_sql)

            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                (1, now_iso)
            )
            current_version = 1

        # Migration 2: AI Generation audit columns and ai_usage_ledger table
        if current_version < 2:
            # Check existing columns in alt_text_versions
            cursor = conn.execute("PRAGMA table_info(alt_text_versions);")
            existing_cols = {col[1] for col in cursor.fetchall()}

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
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE alt_text_versions ADD COLUMN {col_name} {col_def};")

            # Create ai_usage_ledger table
            conn.execute(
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
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_usage_project ON ai_usage_ledger(project_id);")

            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                (2, now_iso)
            )
            current_version = 2

        # Migration 3: Figure Groups & Multi-Image Caption Association (Phase 4.1)
        if current_version < 3:
            # 1. Create figure_groups table
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS figure_groups (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    caption_text TEXT NOT NULL,
                    caption_page_number INTEGER NOT NULL,
                    caption_position TEXT,
                    figure_label TEXT,
                    is_cross_page INTEGER NOT NULL DEFAULT 0,
                    review_status TEXT NOT NULL DEFAULT 'candidate',
                    review_reasons TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_figure_groups_project ON figure_groups(project_id);")

            # 2. Add group association columns to image_assets if missing
            cursor = conn.execute("PRAGMA table_info(image_assets);")
            existing_image_cols = {col[1] for col in cursor.fetchall()}

            image_group_cols = [
                ("group_id", "TEXT REFERENCES figure_groups(id) ON DELETE SET NULL"),
                ("association_type", "TEXT NOT NULL DEFAULT 'single'"),
                ("association_confidence", "REAL NOT NULL DEFAULT 1.0"),
                ("panel_label", "TEXT"),
            ]

            for col_name, col_def in image_group_cols:
                if col_name not in existing_image_cols:
                    conn.execute(f"ALTER TABLE image_assets ADD COLUMN {col_name} {col_def};")

            conn.execute("CREATE INDEX IF NOT EXISTS idx_image_assets_group ON image_assets(group_id);")

            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                (3, now_iso)
            )
            current_version = 3

        # Migration 4: Audit Events Table (Editor Workflow)
        if current_version < 4:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    event_type TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT '{}',
                    actor_id TEXT DEFAULT 'editor',
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_events_project ON audit_events(project_id);")

            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                (4, now_iso)
            )
            current_version = 4

        # Migration 5: Add figure_count column to exports table and backfill existing records
        if current_version < 5:
            cursor = conn.execute("PRAGMA table_info(exports);")
            existing_export_cols = {col[1] for col in cursor.fetchall()}
            if "figure_count" not in existing_export_cols:
                conn.execute("ALTER TABLE exports ADD COLUMN figure_count INTEGER NOT NULL DEFAULT 0;")

            # Backfill existing export figure_counts from audit_events if available
            cursor = conn.execute(
                "SELECT target_id, details FROM audit_events WHERE target_type = 'export' AND event_type = 'docx_exported';"
            )
            for row in cursor.fetchall():
                target_id, details_str = row[0], row[1]
                try:
                    import json
                    details = json.loads(details_str)
                    fc = details.get("figure_count")
                    if fc is not None:
                        conn.execute("UPDATE exports SET figure_count = ? WHERE id = ?;", (int(fc), target_id))
                except Exception:
                    pass

            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                (5, now_iso)
            )
            current_version = 5

        # Ensure owner_id column exists on projects for multi-user authorization
        cursor = conn.execute("PRAGMA table_info(projects);")
        existing_project_cols = {col[1] for col in cursor.fetchall()}
        if existing_project_cols and "owner_id" not in existing_project_cols:
            conn.execute("ALTER TABLE projects ADD COLUMN owner_id TEXT;")
        if existing_project_cols:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_projects_owner ON projects(owner_id);")

        # Migration 6: Upload keys table for direct-to-Blob uploads
        if current_version < 6:
            conn.execute(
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
                    token_issued INTEGER NOT NULL DEFAULT 0,
                    content_type TEXT NOT NULL,
                    source_storage_key TEXT,
                    source_checksum TEXT,
                    source_size INTEGER,
                    total_chunks INTEGER,
                    chunk_size INTEGER,
                    uploaded_chunks INTEGER DEFAULT 0,
                    temp_dir TEXT,
                    expires_at TEXT NOT NULL,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_upload_keys_status ON upload_keys(status);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_upload_keys_project ON upload_keys(project_id);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_upload_keys_expires ON upload_keys(expires_at);")

            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);",
                (6, now_iso)
            )
            current_version = 6

        # Migration 7: durable upload intent and worker retry metadata
        if current_version < 7:
            cursor = conn.execute("PRAGMA table_info(upload_keys);")
            existing = {col[1] for col in cursor.fetchall()}
            for name, definition in (
                ("owner_id", "TEXT"),
                ("filename", "TEXT NOT NULL DEFAULT 'upload.pdf'"),
                ("expected_size", "INTEGER NOT NULL DEFAULT 0"),
                ("blob_key", "TEXT"),
                ("token_issued", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in existing:
                    conn.execute(f"ALTER TABLE upload_keys ADD COLUMN {name} {definition};")
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (7, now_iso))
            current_version = 7

        if current_version < 8:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()}
            if "jobs" in tables:
                cursor = conn.execute("PRAGMA table_info(jobs);")
                existing = {col[1] for col in cursor.fetchall()}
                if "lease_updated_at" not in existing:
                    conn.execute("ALTER TABLE jobs ADD COLUMN lease_updated_at TEXT;")
            if "image_assets" in tables:
                conn.execute("CREATE INDEX IF NOT EXISTS idx_image_project_dedupe ON image_assets(project_id, page_number, xref, placement_index);")
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (8, now_iso))
            current_version = 8

        if current_version < 9:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()}
            if "jobs" in tables:
                cursor = conn.execute("PRAGMA table_info(jobs);")
                existing = {col[1] for col in cursor.fetchall()}
                if "page_numbers" not in existing:
                    conn.execute("ALTER TABLE jobs ADD COLUMN page_numbers TEXT;")
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (9, now_iso))
            current_version = 9

        if current_version < 10:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()}
            if "jobs" in tables:
                existing = {col[1] for col in conn.execute("PRAGMA table_info(jobs);").fetchall()}
                for name, definition in (
                    ("total_pages", "INTEGER NOT NULL DEFAULT 0"),
                    ("completed_pages", "INTEGER NOT NULL DEFAULT 0"),
                    ("pages_to_process", "INTEGER NOT NULL DEFAULT 0"),
                    ("total_batches", "INTEGER NOT NULL DEFAULT 0"),
                    ("completed_batches", "INTEGER NOT NULL DEFAULT 0"),
                    ("worker_id", "TEXT"),
                ):
                    if name not in existing:
                        conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition};")
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS job_batches (
                        job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                        batch_index INTEGER NOT NULL,
                        page_numbers TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'queued',
                        attempt_count INTEGER NOT NULL DEFAULT 0,
                        max_attempts INTEGER NOT NULL DEFAULT 3,
                        error_message TEXT,
                        started_at TEXT,
                        completed_at TEXT,
                        lease_updated_at TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (job_id, batch_index)
                    );"""
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_job_batches_status ON job_batches(job_id,status);")
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (10, now_iso))
            current_version = 10

        # Migration 11: Durable Cleanup Operations Manifest Table
        if current_version < 11:
            conn.execute(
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
                    started_at TEXT,
                    completed_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_cleanup_ops_project ON cleanup_operations(project_id, status);"
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (11, now_iso))
            current_version = 11

        # Migration 12: Lease token and expiration columns on cleanup_operations for crash recovery
        if current_version < 12:
            cols = [
                row[1]
                for row in conn.execute("PRAGMA table_info(cleanup_operations);").fetchall()
            ]
            if "lease_token" not in cols:
                conn.execute("ALTER TABLE cleanup_operations ADD COLUMN lease_token TEXT;")
            if "lease_expires_at" not in cols:
                conn.execute("ALTER TABLE cleanup_operations ADD COLUMN lease_expires_at TEXT;")
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (12, now_iso))
            current_version = 12

        # Migration 13: Persistent Word document design configuration on projects
        if current_version < 13:
            pcols = [
                row[1]
                for row in conn.execute("PRAGMA table_info(projects);").fetchall()
            ]
            if "doc_design_config" not in pcols:
                conn.execute("ALTER TABLE projects ADD COLUMN doc_design_config TEXT;")
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (13, now_iso))
            current_version = 13

        # Migration 14: User-level Word document preferences + safe migration from owned projects
        if current_version < 14:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_doc_preferences (
                    user_id TEXT PRIMARY KEY,
                    doc_design_config TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            pcols = [
                row[1]
                for row in conn.execute("PRAGMA table_info(projects);").fetchall()
            ]
            if "owner_id" in pcols and "doc_design_config" in pcols:
                rows = conn.execute(
                    """
                    SELECT owner_id, doc_design_config, updated_at
                    FROM projects
                    WHERE owner_id IS NOT NULL AND TRIM(owner_id) != ''
                      AND doc_design_config IS NOT NULL AND TRIM(doc_design_config) != ''
                    ORDER BY updated_at DESC;
                    """
                ).fetchall()
                for row in rows:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO user_doc_preferences (user_id, doc_design_config, updated_at)
                        VALUES (?, ?, ?);
                        """,
                        (row[0], row[1], row[2] or now_iso),
                    )
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (14, now_iso))
            current_version = 14

        # Migration 15: Database-level unique constraint on (project_id, page_number, xref, placement_index)
        if current_version < 15:
            has_image_assets = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='image_assets';"
            ).fetchone()
            if has_image_assets:
                dups = conn.execute(
                    """
                    SELECT project_id, page_number, xref, placement_index, COUNT(*) AS cnt
                    FROM image_assets
                    GROUP BY project_id, page_number, xref, placement_index
                    HAVING COUNT(*) > 1;
                    """
                ).fetchall()
                if dups:
                    dup_summary = [tuple(r) for r in dups[:10]]
                    raise RuntimeError(
                        f"Cannot apply unique index uq_image_assets_source: found {len(dups)} duplicate "
                        f"source key(s) in image_assets (sample: {dup_summary}). Resolve duplicates explicitly first."
                    )
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_image_assets_source "
                    "ON image_assets(project_id, page_number, xref, placement_index);"
                )
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (15, now_iso))
            current_version = 15

        # Migration 16: User-level custom system prompts
        if current_version < 16:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_system_prompts (
                    id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    prompt_text TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_user_system_prompts_user_id ON user_system_prompts(user_id);"
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (16, now_iso))
            current_version = 16

        # Migration 17: Tombstones for permanently deleted extracted images
        if current_version < 17:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS deleted_image_tombstones (
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    page_number INTEGER NOT NULL,
                    xref INTEGER NOT NULL,
                    placement_index INTEGER NOT NULL,
                    deleted_image_id TEXT NOT NULL,
                    deleted_at TEXT NOT NULL,
                    PRIMARY KEY (project_id, page_number, xref, placement_index)
                );
                """
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (17, now_iso))
            current_version = 17

        # Migration 18: Scope deleted_image_tombstones by source_checksum
        if current_version < 18:
            cursor = conn.execute("PRAGMA table_info(deleted_image_tombstones);")
            cols = {row[1] for row in cursor.fetchall()}
            if "source_checksum" not in cols:
                conn.execute(
                    "ALTER TABLE deleted_image_tombstones ADD COLUMN source_checksum TEXT NOT NULL DEFAULT '';"
                )
            conn.execute(
                """
                UPDATE deleted_image_tombstones
                SET source_checksum = COALESCE(
                    (SELECT p.source_checksum FROM projects p WHERE p.id = deleted_image_tombstones.project_id),
                    ''
                )
                WHERE source_checksum = '';
                """
            )
            now_iso = datetime.now(timezone.utc).isoformat()
            conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?);", (18, now_iso))
            current_version = 18

    return current_version
