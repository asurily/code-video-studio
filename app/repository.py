from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row

from app.domain import Asset, Artifact, ConversationMessage, Project, ProjectStatus, RenderJob, RenderStatus, Stage, WorkflowTemplateRecord


class PostgresConnection:
    def __init__(self, connection: Connection):
        self.connection = connection

    def execute(self, sql: str, params: Any = None):
        if isinstance(params, dict):
            sql = re.sub(r":([a-zA-Z_][a-zA-Z0-9_]*)", r"%(\1)s", sql)
        elif params is not None:
            sql = sql.replace("?", "%s")
        return self.connection.execute(sql, params)

    def executescript(self, script: str) -> None:
        for statement in script.split(";"):
            if statement.strip():
                self.connection.execute(statement)


class _PostgresContext:
    def __init__(self, connection: Connection):
        self.connection = connection

    def __enter__(self) -> PostgresConnection:
        return PostgresConnection(self.connection)

    def __exit__(self, exc_type, exc, traceback) -> None:
        try:
            if exc_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self.connection.close()


class Repository:
    SCHEMA_VERSION = 2
    SCHEMA_MIGRATIONS = (
        (1, "baseline-v0.11"),
        (2, "identity-management-v0.12"),
    )

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        self.is_postgres = self.db_path.startswith(("postgresql://", "postgres://"))
        if not self.is_postgres:
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self):
        if self.is_postgres:
            connection = __import__("psycopg").connect(self.db_path, row_factory=dict_row)
            return _PostgresContext(connection)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        if self.is_postgres:
            self._init_postgres_schema()
            return
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    org_id TEXT NOT NULL DEFAULT 'local',
                    title TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    audience TEXT NOT NULL,
                    duration_seconds INTEGER NOT NULL,
                    visual_style TEXT NOT NULL,
                    approval_mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    content TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    approved INTEGER NOT NULL DEFAULT 0,
                    stale INTEGER NOT NULL DEFAULT 0,
                    generator TEXT NOT NULL DEFAULT 'local_fallback',
                    model TEXT,
                    prompt_version TEXT NOT NULL DEFAULT 'stage-json-v1',
                    approval_actor TEXT,
                    approval_comment TEXT,
                    UNIQUE(project_id, stage, version),
                    FOREIGN KEY(project_id) REFERENCES projects(id)
                );
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS render_jobs (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    progress INTEGER NOT NULL DEFAULT 0,
                    message TEXT NOT NULL DEFAULT '',
                    output_path TEXT,
                    output_url TEXT,
                    subtitle_url TEXT,
                    has_audio INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    attempt INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    worker_id TEXT,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    started_at TEXT,
                    finished_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    traceparent TEXT,
                    FOREIGN KEY(project_id) REFERENCES projects(id)
                );
                CREATE TABLE IF NOT EXISTS stage_messages (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    artifact_version INTEGER,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(project_id) REFERENCES projects(id)
                );
                CREATE INDEX IF NOT EXISTS idx_stage_messages
                    ON stage_messages(project_id, stage, created_at);
                CREATE INDEX IF NOT EXISTS idx_render_queue
                    ON render_jobs(status, created_at);
                CREATE TABLE IF NOT EXISTS worker_heartbeats (
                    worker_id TEXT PRIMARY KEY,
                    last_seen_at TEXT NOT NULL,
                    state TEXT NOT NULL,
                    current_job_id TEXT
                );
                CREATE TABLE IF NOT EXISTS assets (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    storage_path TEXT NOT NULL,
                    url TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    checksum TEXT NOT NULL,
                    license_type TEXT NOT NULL,
                    source_url TEXT,
                    attribution TEXT,
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(project_id) REFERENCES projects(id)
                );
                CREATE INDEX IF NOT EXISTS idx_assets_project
                    ON assets(project_id, created_at);
                CREATE TABLE IF NOT EXISTS workflow_definitions (
                    org_id TEXT NOT NULL DEFAULT 'local',
                    key TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    stages TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    published_at TEXT,
                    PRIMARY KEY(org_id, key, version)
                );
                CREATE TABLE IF NOT EXISTS members (
                    org_id TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    email TEXT NOT NULL,
                    role TEXT NOT NULL,
                    status TEXT NOT NULL,
                    invited_by TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(org_id, subject)
                );
                CREATE TABLE IF NOT EXISTS invitations (
                    id TEXT PRIMARY KEY,
                    org_id TEXT NOT NULL,
                    email TEXT NOT NULL,
                    role TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    accepted_at TEXT,
                    accepted_by TEXT,
                    revoked_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_invitations_org ON invitations(org_id, created_at);
                CREATE TABLE IF NOT EXISTS service_tokens (
                    id TEXT PRIMARY KEY,
                    org_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    role TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    last_used_at TEXT,
                    revoked_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_service_tokens_org ON service_tokens(org_id, created_at);
                """
            )
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(projects)").fetchall()}
            if "workflow_template" not in columns:
                conn.execute(
                    "ALTER TABLE projects ADD COLUMN workflow_template TEXT NOT NULL DEFAULT 'explainer'"
                )
            if "workflow_version" not in columns:
                conn.execute("ALTER TABLE projects ADD COLUMN workflow_version INTEGER NOT NULL DEFAULT 1")
            if "org_id" not in columns:
                conn.execute("ALTER TABLE projects ADD COLUMN org_id TEXT NOT NULL DEFAULT 'local'")
            if "render_backend" not in columns:
                conn.execute("ALTER TABLE projects ADD COLUMN render_backend TEXT NOT NULL DEFAULT 'pillow'")
            workflow_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(workflow_definitions)").fetchall()
            }
            if "org_id" not in workflow_columns:
                conn.executescript(
                    """
                    ALTER TABLE workflow_definitions RENAME TO workflow_definitions_legacy;
                    CREATE TABLE workflow_definitions (
                        org_id TEXT NOT NULL DEFAULT 'local',
                        key TEXT NOT NULL,
                        version INTEGER NOT NULL,
                        name TEXT NOT NULL,
                        description TEXT NOT NULL,
                        stages TEXT NOT NULL,
                        status TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        published_at TEXT,
                        PRIMARY KEY(org_id, key, version)
                    );
                    INSERT INTO workflow_definitions
                    (org_id, key, version, name, description, stages, status, created_at, published_at)
                    SELECT 'local', key, version, name, description, stages, status, created_at, published_at
                    FROM workflow_definitions_legacy;
                    DROP TABLE workflow_definitions_legacy;
                    """
                )
            artifact_columns = {row["name"] for row in conn.execute("PRAGMA table_info(artifacts)").fetchall()}
            if "stale" not in artifact_columns:
                conn.execute("ALTER TABLE artifacts ADD COLUMN stale INTEGER NOT NULL DEFAULT 0")
            if "generator" not in artifact_columns:
                conn.execute("ALTER TABLE artifacts ADD COLUMN generator TEXT NOT NULL DEFAULT 'local_fallback'")
            if "model" not in artifact_columns:
                conn.execute("ALTER TABLE artifacts ADD COLUMN model TEXT")
            if "prompt_version" not in artifact_columns:
                conn.execute("ALTER TABLE artifacts ADD COLUMN prompt_version TEXT NOT NULL DEFAULT 'stage-json-v1'")
            render_columns = {row["name"] for row in conn.execute("PRAGMA table_info(render_jobs)").fetchall()}
            render_migrations = {
                "attempt": "ALTER TABLE render_jobs ADD COLUMN attempt INTEGER NOT NULL DEFAULT 0",
                "max_attempts": "ALTER TABLE render_jobs ADD COLUMN max_attempts INTEGER NOT NULL DEFAULT 3",
                "worker_id": "ALTER TABLE render_jobs ADD COLUMN worker_id TEXT",
                "cancel_requested": "ALTER TABLE render_jobs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0",
                "started_at": "ALTER TABLE render_jobs ADD COLUMN started_at TEXT",
                "finished_at": "ALTER TABLE render_jobs ADD COLUMN finished_at TEXT",
                "subtitle_url": "ALTER TABLE render_jobs ADD COLUMN subtitle_url TEXT",
                "has_audio": "ALTER TABLE render_jobs ADD COLUMN has_audio INTEGER NOT NULL DEFAULT 0",
                "traceparent": "ALTER TABLE render_jobs ADD COLUMN traceparent TEXT",
            }
            for column, statement in render_migrations.items():
                if column not in render_columns:
                    conn.execute(statement)
        self._record_schema_version()

    def _init_postgres_schema(self) -> None:
        schema = self._schema_sql().replace(
            "id INTEGER PRIMARY KEY AUTOINCREMENT", "id BIGSERIAL PRIMARY KEY"
        )
        with self._connect() as conn:
            conn.executescript(schema)
        self._record_schema_version()

    def _record_schema_version(self) -> None:
        applied_at = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                )"""
            )
            for version, name in self.SCHEMA_MIGRATIONS:
                if self.is_postgres:
                    conn.execute(
                        """INSERT INTO schema_migrations (version, name, applied_at)
                        VALUES (?, ?, ?) ON CONFLICT (version) DO NOTHING""",
                        (version, name, applied_at),
                    )
                else:
                    conn.execute(
                        """INSERT OR IGNORE INTO schema_migrations (version, name, applied_at)
                        VALUES (?, ?, ?)""",
                        (version, name, applied_at),
                    )

    def migration_status(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT version, name, applied_at FROM schema_migrations ORDER BY version"
            ).fetchall()
        applied = [dict(row) for row in rows]
        current = applied[-1]["version"] if applied else 0
        return {
            "current_version": current,
            "expected_version": self.SCHEMA_VERSION,
            "up_to_date": current == self.SCHEMA_VERSION,
            "applied": applied,
        }

    @staticmethod
    def _schema_sql() -> str:
        return """
        CREATE TABLE IF NOT EXISTS projects (
            id TEXT PRIMARY KEY, org_id TEXT NOT NULL DEFAULT 'local', title TEXT NOT NULL,
            topic TEXT NOT NULL, audience TEXT NOT NULL, duration_seconds INTEGER NOT NULL,
            visual_style TEXT NOT NULL, approval_mode TEXT NOT NULL, status TEXT NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            workflow_template TEXT NOT NULL DEFAULT 'explainer', workflow_version INTEGER NOT NULL DEFAULT 1,
            render_backend TEXT NOT NULL DEFAULT 'pillow'
        );
        CREATE TABLE IF NOT EXISTS artifacts (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), stage TEXT NOT NULL,
            version INTEGER NOT NULL, content TEXT NOT NULL, content_hash TEXT NOT NULL,
            created_at TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0, stale INTEGER NOT NULL DEFAULT 0,
            generator TEXT NOT NULL DEFAULT 'local_fallback', model TEXT,
            prompt_version TEXT NOT NULL DEFAULT 'stage-json-v1', approval_actor TEXT, approval_comment TEXT,
            UNIQUE(project_id, stage, version)
        );
        CREATE TABLE IF NOT EXISTS audit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL,
            event_type TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS render_jobs (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), status TEXT NOT NULL,
            progress INTEGER NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT '', output_path TEXT,
            output_url TEXT, subtitle_url TEXT, has_audio INTEGER NOT NULL DEFAULT 0, error TEXT,
            attempt INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 3, worker_id TEXT,
            cancel_requested INTEGER NOT NULL DEFAULT 0, started_at TEXT, finished_at TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, traceparent TEXT
        );
        CREATE TABLE IF NOT EXISTS stage_messages (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), stage TEXT NOT NULL,
            role TEXT NOT NULL, content TEXT NOT NULL, artifact_version INTEGER, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_stage_messages ON stage_messages(project_id, stage, created_at);
        CREATE INDEX IF NOT EXISTS idx_render_queue ON render_jobs(status, created_at);
        CREATE TABLE IF NOT EXISTS worker_heartbeats (
            worker_id TEXT PRIMARY KEY, last_seen_at TEXT NOT NULL, state TEXT NOT NULL, current_job_id TEXT
        );
        CREATE TABLE IF NOT EXISTS assets (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), filename TEXT NOT NULL,
            storage_path TEXT NOT NULL, url TEXT NOT NULL, media_type TEXT NOT NULL, size_bytes INTEGER NOT NULL,
            checksum TEXT NOT NULL, license_type TEXT NOT NULL, source_url TEXT, attribution TEXT,
            created_by TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_assets_project ON assets(project_id, created_at);
        CREATE TABLE IF NOT EXISTS workflow_definitions (
            org_id TEXT NOT NULL DEFAULT 'local', key TEXT NOT NULL, version INTEGER NOT NULL,
            name TEXT NOT NULL, description TEXT NOT NULL, stages TEXT NOT NULL, status TEXT NOT NULL,
            created_at TEXT NOT NULL, published_at TEXT, PRIMARY KEY(org_id, key, version)
        );
        CREATE TABLE IF NOT EXISTS members (
            org_id TEXT NOT NULL, subject TEXT NOT NULL, email TEXT NOT NULL, role TEXT NOT NULL,
            status TEXT NOT NULL, invited_by TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            PRIMARY KEY(org_id, subject)
        );
        CREATE TABLE IF NOT EXISTS invitations (
            id TEXT PRIMARY KEY, org_id TEXT NOT NULL, email TEXT NOT NULL, role TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL, accepted_at TEXT, accepted_by TEXT, revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_invitations_org ON invitations(org_id, created_at);
        CREATE TABLE IF NOT EXISTS service_tokens (
            id TEXT PRIMARY KEY, org_id TEXT NOT NULL, name TEXT NOT NULL, subject TEXT NOT NULL,
            role TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, created_by TEXT NOT NULL,
            created_at TEXT NOT NULL, expires_at TEXT NOT NULL, last_used_at TEXT, revoked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_service_tokens_org ON service_tokens(org_id, created_at);
        """

    def create_project(self, project: Project) -> Project:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO projects
                (id, org_id, title, topic, audience, duration_seconds, visual_style,
                 approval_mode, status, created_at, updated_at, workflow_template, workflow_version, render_backend)
                VALUES (:id, :org_id, :title, :topic, :audience, :duration_seconds, :visual_style,
                        :approval_mode, :status, :created_at, :updated_at, :workflow_template, :workflow_version, :render_backend)""",
                project.model_dump(mode="json"),
            )
        return project

    def list_projects(self, org_id: str | None = None) -> list[Project]:
        with self._connect() as conn:
            if org_id is None:
                rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM projects WHERE org_id = ? ORDER BY updated_at DESC", (org_id,),
                ).fetchall()
        return [Project.model_validate(dict(row)) for row in rows]

    def get_project(self, project_id: str) -> Project | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return Project.model_validate(dict(row)) if row else None

    def update_project_status(self, project_id: str, status: ProjectStatus, updated_at: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE projects SET status = ?, updated_at = ? WHERE id = ?",
                (status.value, updated_at, project_id),
            )

    def next_version(self, project_id: str, stage: Stage) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS value FROM artifacts WHERE project_id = ? AND stage = ?",
                (project_id, stage.value),
            ).fetchone()
        return int(row["value"]) + 1

    def save_artifact(self, artifact: Artifact) -> Artifact:
        values = artifact.model_dump(mode="json")
        values["content"] = json.dumps(values["content"], ensure_ascii=False)
        values["approved"] = int(values["approved"])
        values["stale"] = int(values["stale"])
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO artifacts
                (id, project_id, stage, version, content, content_hash, created_at,
                 approved, stale, generator, model, prompt_version, approval_actor, approval_comment)
                VALUES (:id, :project_id, :stage, :version, :content, :content_hash,
                        :created_at, :approved, :stale, :generator, :model, :prompt_version,
                        :approval_actor, :approval_comment)""",
                values,
            )
        return artifact

    @staticmethod
    def _artifact_from_row(row: sqlite3.Row) -> Artifact:
        value = dict(row)
        value["content"] = json.loads(value["content"])
        value["approved"] = bool(value["approved"])
        value["stale"] = bool(value["stale"])
        return Artifact.model_validate(value)

    def latest_artifact(self, project_id: str, stage: Stage) -> Artifact | None:
        with self._connect() as conn:
            row = conn.execute(
                """SELECT * FROM artifacts WHERE project_id = ? AND stage = ?
                   ORDER BY version DESC LIMIT 1""",
                (project_id, stage.value),
            ).fetchone()
        return self._artifact_from_row(row) if row else None

    def list_latest_artifacts(self, project_id: str) -> list[Artifact]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT a.* FROM artifacts a JOIN (
                     SELECT stage, MAX(version) version FROM artifacts
                     WHERE project_id = ? GROUP BY stage
                   ) latest ON latest.stage = a.stage AND latest.version = a.version
                   WHERE a.project_id = ?""",
                (project_id, project_id),
            ).fetchall()
        return [self._artifact_from_row(row) for row in rows]

    def list_artifact_versions(self, project_id: str, stage: Stage) -> list[Artifact]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT * FROM artifacts WHERE project_id = ? AND stage = ?
                   ORDER BY version DESC""",
                (project_id, stage.value),
            ).fetchall()
        return [self._artifact_from_row(row) for row in rows]

    def save_message(self, message: ConversationMessage) -> ConversationMessage:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO stage_messages
                (id, project_id, stage, role, content, artifact_version, created_at)
                VALUES (:id, :project_id, :stage, :role, :content, :artifact_version, :created_at)""",
                message.model_dump(mode="json"),
            )
        return message

    def list_messages(self, project_id: str, stage: Stage) -> list[ConversationMessage]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT * FROM stage_messages WHERE project_id = ? AND stage = ?
                   ORDER BY created_at ASC""",
                (project_id, stage.value),
            ).fetchall()
        return [ConversationMessage.model_validate(dict(row)) for row in rows]

    def approve_artifact(self, artifact_id: str, actor: str, comment: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """UPDATE artifacts SET approved = 1, approval_actor = ?, approval_comment = ?
                   WHERE id = ?""",
                (actor, comment, artifact_id),
            )

    def create_asset(self, asset: Asset) -> Asset:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO assets
                (id, project_id, filename, storage_path, url, media_type, size_bytes,
                 checksum, license_type, source_url, attribution, created_by, created_at)
                VALUES (:id, :project_id, :filename, :storage_path, :url, :media_type,
                        :size_bytes, :checksum, :license_type, :source_url, :attribution,
                        :created_by, :created_at)""",
                asset.model_dump(mode="json"),
            )
        return asset

    def list_assets(self, project_id: str) -> list[Asset]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM assets WHERE project_id = ? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [Asset.model_validate(dict(row)) for row in rows]

    def get_asset(self, project_id: str, asset_id: str) -> Asset | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM assets WHERE id = ? AND project_id = ?",
                (asset_id, project_id),
            ).fetchone()
        return Asset.model_validate(dict(row)) if row else None

    def next_workflow_version(self, key: str, org_id: str = "local") -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS value FROM workflow_definitions WHERE org_id = ? AND key = ?",
                (org_id, key),
            ).fetchone()
        return int(row["value"]) + 1

    def create_workflow_definition(self, definition: WorkflowTemplateRecord) -> WorkflowTemplateRecord:
        values = definition.model_dump(mode="json")
        values["stages"] = json.dumps(values["stages"], ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO workflow_definitions
                (org_id, key, version, name, description, stages, status, created_at, published_at)
                VALUES (:org_id, :key, :version, :name, :description, :stages, :status, :created_at, :published_at)""",
                values,
            )
        return definition

    @staticmethod
    def _workflow_from_row(row: sqlite3.Row) -> WorkflowTemplateRecord:
        value = dict(row)
        value["stages"] = json.loads(value["stages"])
        return WorkflowTemplateRecord.model_validate(value)

    def get_workflow_definition(self, key: str, version: int, org_id: str = "local") -> WorkflowTemplateRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM workflow_definitions WHERE org_id = ? AND key = ? AND version = ?",
                (org_id, key, version),
            ).fetchone()
        return self._workflow_from_row(row) if row else None

    def latest_published_workflow(self, key: str, org_id: str = "local") -> WorkflowTemplateRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                """SELECT * FROM workflow_definitions WHERE org_id = ? AND key = ? AND status = 'published'
                   ORDER BY version DESC LIMIT 1""",
                (org_id, key),
            ).fetchone()
        return self._workflow_from_row(row) if row else None

    def list_latest_published_workflows(self, org_id: str = "local") -> list[WorkflowTemplateRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT w.* FROM workflow_definitions w JOIN (
                     SELECT key, MAX(version) AS version FROM workflow_definitions
                     WHERE org_id = ? AND status = 'published' GROUP BY key
                   ) latest ON latest.key = w.key AND latest.version = w.version
                   WHERE w.org_id = ? ORDER BY w.name""",
                (org_id, org_id),
            ).fetchall()
        return [self._workflow_from_row(row) for row in rows]

    def list_workflow_versions(self, key: str, org_id: str = "local") -> list[WorkflowTemplateRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM workflow_definitions WHERE org_id = ? AND key = ? ORDER BY version DESC",
                (org_id, key),
            ).fetchall()
        return [self._workflow_from_row(row) for row in rows]

    def publish_workflow_definition(self, key: str, version: int, published_at: str, org_id: str = "local") -> WorkflowTemplateRecord | None:
        with self._connect() as conn:
            cursor = conn.execute(
                """UPDATE workflow_definitions SET status = 'published', published_at = ?
                   WHERE org_id = ? AND key = ? AND version = ? AND status = 'draft'""",
                (published_at, org_id, key, version),
            )
            if cursor.rowcount != 1:
                return None
            row = conn.execute(
                "SELECT * FROM workflow_definitions WHERE org_id = ? AND key = ? AND version = ?",
                (org_id, key, version),
            ).fetchone()
        return self._workflow_from_row(row) if row else None

    def update_asset_license(
        self,
        project_id: str,
        asset_id: str,
        license_type: str,
        source_url: str | None,
        attribution: str | None,
    ) -> Asset | None:
        with self._connect() as conn:
            conn.execute(
                """UPDATE assets SET license_type = ?, source_url = ?, attribution = ?
                   WHERE id = ? AND project_id = ?""",
                (license_type, source_url, attribution, asset_id, project_id),
            )
            row = conn.execute(
                "SELECT * FROM assets WHERE id = ? AND project_id = ?",
                (asset_id, project_id),
            ).fetchone()
        return Asset.model_validate(dict(row)) if row else None

    def invalidate_downstream(self, project_id: str, stages: list[Stage]) -> None:
        if not stages:
            return
        placeholders = ",".join("?" for _ in stages)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE artifacts SET approved = 0, stale = 1, approval_actor = NULL, approval_comment = NULL "
                f"WHERE project_id = ? AND stage IN ({placeholders})",
                (project_id, *(stage.value for stage in stages)),
            )

    def audit(self, project_id: str, event_type: str, payload: dict[str, Any], created_at: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO audit_events (project_id, event_type, payload, created_at) VALUES (?, ?, ?, ?)",
                (project_id, event_type, json.dumps(payload, ensure_ascii=False), created_at),
            )

    def create_render_job(self, job: RenderJob) -> RenderJob:
        values = job.model_dump(mode="json")
        values["cancel_requested"] = int(values["cancel_requested"])
        values["has_audio"] = int(values["has_audio"])
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO render_jobs
                (id, project_id, status, progress, message, output_path, output_url,
                 subtitle_url, has_audio, error, attempt, max_attempts, worker_id, cancel_requested,
                 started_at, finished_at, created_at, updated_at, traceparent)
                VALUES (:id, :project_id, :status, :progress, :message, :output_path,
                        :output_url, :subtitle_url, :has_audio, :error, :attempt, :max_attempts, :worker_id,
                        :cancel_requested, :started_at, :finished_at, :created_at, :updated_at, :traceparent)""",
                values,
            )
        return job

    @staticmethod
    def _render_job_from_row(row: sqlite3.Row) -> RenderJob:
        value = dict(row)
        value["cancel_requested"] = bool(value["cancel_requested"])
        value["has_audio"] = bool(value["has_audio"])
        return RenderJob.model_validate(value)

    def latest_render_job(self, project_id: str) -> RenderJob | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM render_jobs WHERE project_id = ? ORDER BY created_at DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        return self._render_job_from_row(row) if row else None

    def get_render_job(self, job_id: str) -> RenderJob | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM render_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._render_job_from_row(row) if row else None

    def claim_next_render_job(self, worker_id: str, updated_at: str, max_concurrent: int = 1) -> RenderJob | None:
        if self.is_postgres:
            return self._claim_next_render_job_postgres(worker_id, updated_at, max_concurrent)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            active = conn.execute(
                "SELECT COUNT(*) AS value FROM render_jobs WHERE status IN (?, ?)",
                (RenderStatus.RENDERING.value, RenderStatus.CANCEL_REQUESTED.value),
            ).fetchone()
            if int(active["value"]) >= max_concurrent:
                return None
            row = conn.execute(
                """SELECT id FROM render_jobs
                   WHERE status = ? AND cancel_requested = 0
                   ORDER BY created_at ASC LIMIT 1""",
                (RenderStatus.QUEUED.value,),
            ).fetchone()
            if not row:
                return None
            conn.execute(
                """UPDATE render_jobs SET status = ?, worker_id = ?, attempt = attempt + 1,
                   progress = 1, message = ?, started_at = COALESCE(started_at, ?), updated_at = ?
                   WHERE id = ? AND status = ?""",
                (
                    RenderStatus.RENDERING.value, worker_id, "Worker 已领取任务",
                    updated_at, updated_at, row["id"], RenderStatus.QUEUED.value,
                ),
            )
            claimed = conn.execute("SELECT * FROM render_jobs WHERE id = ?", (row["id"],)).fetchone()
        return self._render_job_from_row(claimed) if claimed else None

    def _claim_next_render_job_postgres(
        self, worker_id: str, updated_at: str, max_concurrent: int,
    ) -> RenderJob | None:
        with self._connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('code-video-studio-render-queue'))")
            active = conn.execute(
                "SELECT COUNT(*) AS value FROM render_jobs WHERE status IN (?, ?)",
                (RenderStatus.RENDERING.value, RenderStatus.CANCEL_REQUESTED.value),
            ).fetchone()
            if int(active["value"]) >= max_concurrent:
                return None
            row = conn.execute(
                """SELECT id FROM render_jobs WHERE status = ? AND cancel_requested = 0
                   ORDER BY created_at ASC LIMIT 1 FOR UPDATE SKIP LOCKED""",
                (RenderStatus.QUEUED.value,),
            ).fetchone()
            if not row:
                return None
            conn.execute(
                """UPDATE render_jobs SET status = ?, worker_id = ?, attempt = attempt + 1,
                   progress = 1, message = ?, started_at = COALESCE(started_at, ?), updated_at = ?
                   WHERE id = ? AND status = ?""",
                (
                    RenderStatus.RENDERING.value, worker_id, "Worker 已领取任务",
                    updated_at, updated_at, row["id"], RenderStatus.QUEUED.value,
                ),
            )
            claimed = conn.execute("SELECT * FROM render_jobs WHERE id = ?", (row["id"],)).fetchone()
        return self._render_job_from_row(claimed) if claimed else None

    def request_render_cancel(self, job_id: str, updated_at: str) -> RenderJob | None:
        with self._connect() as conn:
            row = conn.execute("SELECT status FROM render_jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                return None
            if row["status"] == RenderStatus.QUEUED.value:
                conn.execute(
                    """UPDATE render_jobs SET status = ?, cancel_requested = 1, progress = 0,
                       message = ?, finished_at = ?, updated_at = ? WHERE id = ?""",
                    (RenderStatus.CANCELED.value, "任务已取消", updated_at, updated_at, job_id),
                )
            elif row["status"] in {RenderStatus.RENDERING.value, RenderStatus.CANCEL_REQUESTED.value}:
                conn.execute(
                    """UPDATE render_jobs SET status = ?, cancel_requested = 1,
                       message = ?, updated_at = ? WHERE id = ?""",
                    (RenderStatus.CANCEL_REQUESTED.value, "正在安全取消", updated_at, job_id),
                )
            result = conn.execute("SELECT * FROM render_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._render_job_from_row(result) if result else None

    def retry_render_job(self, job_id: str, updated_at: str) -> RenderJob | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM render_jobs WHERE id = ?", (job_id,)).fetchone()
            if not row or row["status"] not in {RenderStatus.FAILED.value, RenderStatus.CANCELED.value}:
                return None
            conn.execute(
                """UPDATE render_jobs SET status = ?, progress = 0, message = ?, error = NULL,
                   worker_id = NULL, cancel_requested = 0, started_at = NULL, finished_at = NULL,
                   attempt = 0, updated_at = ? WHERE id = ?""",
                (RenderStatus.QUEUED.value, "等待重试", updated_at, job_id),
            )
            result = conn.execute("SELECT * FROM render_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._render_job_from_row(result) if result else None

    def is_render_cancel_requested(self, job_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT cancel_requested FROM render_jobs WHERE id = ?", (job_id,)).fetchone()
        return bool(row and row["cancel_requested"])

    def heartbeat_worker(self, worker_id: str, last_seen_at: str, state: str, current_job_id: str | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO worker_heartbeats (worker_id, last_seen_at, state, current_job_id)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(worker_id) DO UPDATE SET last_seen_at = excluded.last_seen_at,
                   state = excluded.state, current_job_id = excluded.current_job_id""",
                (worker_id, last_seen_at, state, current_job_id),
            )

    def queue_status(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT status, COUNT(*) AS count FROM render_jobs GROUP BY status").fetchall()
            workers = conn.execute("SELECT * FROM worker_heartbeats ORDER BY last_seen_at DESC").fetchall()
        now = datetime.now(UTC)
        worker_values = []
        for row in workers:
            value = dict(row)
            try:
                age = (now - datetime.fromisoformat(value["last_seen_at"])).total_seconds()
            except (TypeError, ValueError):
                age = float("inf")
            value["online"] = value["state"] != "stopped" and age <= 10
            worker_values.append(value)
        return {
            "jobs": {row["status"]: row["count"] for row in rows},
            "workers": worker_values,
            "online_worker_count": sum(1 for worker in worker_values if worker["online"]),
        }

    def update_render_job(
        self,
        job_id: str,
        status: RenderStatus,
        progress: int,
        message: str,
        updated_at: str,
        output_path: str | None = None,
        output_url: str | None = None,
        error: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """UPDATE render_jobs SET status = ?, progress = ?, message = ?,
                   updated_at = ?, output_path = COALESCE(?, output_path),
                   output_url = COALESCE(?, output_url), error = ? WHERE id = ?""",
                (status.value, progress, message, updated_at, output_path, output_url, error, job_id),
            )

    def finish_render_job(
        self,
        job_id: str,
        status: RenderStatus,
        progress: int,
        message: str,
        updated_at: str,
        output_path: str | None = None,
        output_url: str | None = None,
        subtitle_url: str | None = None,
        has_audio: bool = False,
        error: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """UPDATE render_jobs SET status = ?, progress = ?, message = ?, updated_at = ?,
                   finished_at = ?, output_path = COALESCE(?, output_path),
                   output_url = COALESCE(?, output_url), subtitle_url = COALESCE(?, subtitle_url),
                   has_audio = ?, error = ? WHERE id = ?""",
                (
                    status.value, progress, message, updated_at, updated_at, output_path,
                    output_url, subtitle_url, int(has_audio), error, job_id,
                ),
            )

    def fail_or_requeue_render_job(self, job_id: str, message: str, updated_at: str) -> RenderJob | None:
        with self._connect() as conn:
            row = conn.execute("SELECT attempt, max_attempts FROM render_jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                return None
            retrying = int(row["attempt"]) < int(row["max_attempts"])
            status = RenderStatus.QUEUED if retrying else RenderStatus.FAILED
            job_message = f"渲染失败，等待自动重试（{row['attempt']}/{row['max_attempts']}）" if retrying else "渲染失败，已达到重试上限"
            conn.execute(
                """UPDATE render_jobs SET status = ?, progress = 0, message = ?, error = ?,
                   worker_id = NULL, updated_at = ?, finished_at = ? WHERE id = ?""",
                (status.value, job_message, message, updated_at, None if retrying else updated_at, job_id),
            )
            result = conn.execute("SELECT * FROM render_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._render_job_from_row(result) if result else None

    def create_invitation(self, invitation: dict[str, Any]) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO invitations
                (id, org_id, email, role, token_hash, created_by, created_at, expires_at)
                VALUES (:id, :org_id, :email, :role, :token_hash, :created_by, :created_at, :expires_at)""",
                invitation,
            )
        return {key: value for key, value in invitation.items() if key != "token_hash"}

    def list_invitations(self, org_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT id, org_id, email, role, created_by, created_at, expires_at,
                   accepted_at, accepted_by, revoked_at
                   FROM invitations WHERE org_id = ? ORDER BY created_at DESC""",
                (org_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def accept_invitation(
        self, token_hash: str, subject: str, email: str, accepted_at: str,
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """SELECT * FROM invitations WHERE token_hash = ? AND accepted_at IS NULL
                   AND revoked_at IS NULL AND expires_at > ?""",
                (token_hash, accepted_at),
            ).fetchone()
            if not row or str(row["email"]).casefold() != email.casefold():
                return None
            conn.execute(
                """INSERT INTO members
                (org_id, subject, email, role, status, invited_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'active', ?, ?, ?)
                ON CONFLICT(org_id, subject) DO UPDATE SET email = excluded.email,
                role = excluded.role, status = 'active', updated_at = excluded.updated_at""",
                (
                    row["org_id"], subject, email, row["role"], row["created_by"],
                    accepted_at, accepted_at,
                ),
            )
            conn.execute(
                "UPDATE invitations SET accepted_at = ?, accepted_by = ? WHERE id = ?",
                (accepted_at, subject, row["id"]),
            )
            member = conn.execute(
                "SELECT * FROM members WHERE org_id = ? AND subject = ?",
                (row["org_id"], subject),
            ).fetchone()
        return dict(member) if member else None

    def list_members(self, org_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM members WHERE org_id = ? ORDER BY created_at DESC", (org_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def upsert_member(
        self, org_id: str, subject: str, email: str, role: str, updated_at: str,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO members
                (org_id, subject, email, role, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'active', ?, ?)
                ON CONFLICT(org_id, subject) DO UPDATE SET email = excluded.email,
                role = excluded.role, status = 'active', updated_at = excluded.updated_at""",
                (org_id, subject, email, role, updated_at, updated_at),
            )
            row = conn.execute(
                "SELECT * FROM members WHERE org_id = ? AND subject = ?", (org_id, subject),
            ).fetchone()
        return dict(row)

    def create_service_token(self, token: dict[str, Any]) -> dict[str, Any]:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO service_tokens
                (id, org_id, name, subject, role, token_hash, created_by, created_at, expires_at)
                VALUES (:id, :org_id, :name, :subject, :role, :token_hash,
                        :created_by, :created_at, :expires_at)""",
                token,
            )
        return {key: value for key, value in token.items() if key != "token_hash"}

    def list_service_tokens(self, org_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT id, org_id, name, subject, role, created_by, created_at,
                   expires_at, last_used_at, revoked_at
                   FROM service_tokens WHERE org_id = ? ORDER BY created_at DESC""",
                (org_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def authenticate_service_token(self, token_hash: str, used_at: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """SELECT id, subject, org_id, role FROM service_tokens
                   WHERE token_hash = ? AND revoked_at IS NULL AND expires_at > ?""",
                (token_hash, used_at),
            ).fetchone()
            if not row:
                return None
            conn.execute("UPDATE service_tokens SET last_used_at = ? WHERE id = ?", (used_at, row["id"]))
        return dict(row)

    def revoke_service_token(self, org_id: str, token_id: str, revoked_at: str) -> bool:
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM service_tokens WHERE org_id = ? AND id = ? AND revoked_at IS NULL",
                (org_id, token_id),
            ).fetchone()
            if not existing:
                return False
            conn.execute(
                "UPDATE service_tokens SET revoked_at = ? WHERE org_id = ? AND id = ?",
                (revoked_at, org_id, token_id),
            )
        return True
