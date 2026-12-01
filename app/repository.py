from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from app.domain import Artifact, Project, ProjectStatus, RenderJob, RenderStatus, Stage


class Repository:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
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
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(project_id) REFERENCES projects(id)
                );
                """
            )

    def create_project(self, project: Project) -> Project:
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO projects VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                tuple(project.model_dump(mode="json").values()),
            )
        return project

    def list_projects(self) -> list[Project]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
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
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO artifacts
                (id, project_id, stage, version, content, content_hash, created_at,
                 approved, approval_actor, approval_comment)
                VALUES (:id, :project_id, :stage, :version, :content, :content_hash,
                        :created_at, :approved, :approval_actor, :approval_comment)""",
                values,
            )
        return artifact

    @staticmethod
    def _artifact_from_row(row: sqlite3.Row) -> Artifact:
        value = dict(row)
        value["content"] = json.loads(value["content"])
        value["approved"] = bool(value["approved"])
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

    def approve_artifact(self, artifact_id: str, actor: str, comment: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """UPDATE artifacts SET approved = 1, approval_actor = ?, approval_comment = ?
                   WHERE id = ?""",
                (actor, comment, artifact_id),
            )

    def invalidate_downstream(self, project_id: str, stages: list[Stage]) -> None:
        if not stages:
            return
        placeholders = ",".join("?" for _ in stages)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE artifacts SET approved = 0, approval_actor = NULL, approval_comment = NULL "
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
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO render_jobs
                (id, project_id, status, progress, message, output_path, output_url,
                 error, created_at, updated_at)
                VALUES (:id, :project_id, :status, :progress, :message, :output_path,
                        :output_url, :error, :created_at, :updated_at)""",
                job.model_dump(mode="json"),
            )
        return job

    def latest_render_job(self, project_id: str) -> RenderJob | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM render_jobs WHERE project_id = ? ORDER BY created_at DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        return RenderJob.model_validate(dict(row)) if row else None

    def get_render_job(self, job_id: str) -> RenderJob | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM render_jobs WHERE id = ?", (job_id,)).fetchone()
        return RenderJob.model_validate(dict(row)) if row else None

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
