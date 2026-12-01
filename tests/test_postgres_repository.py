import os
import hashlib

import pytest

from app.domain import ApprovalMode, ProjectCreate, RenderStatus, Stage
from app.renderer import CodeCanvasRenderer
from app.repository import Repository
from app.services import WorkflowService


POSTGRES_URL = os.environ.get("CVS_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="CVS_TEST_POSTGRES_URL is not configured")


def test_postgres_repository_project_artifact_and_atomic_queue(tmp_path):
    repository = Repository(POSTGRES_URL)
    with repository._connect() as conn:
        for table in (
            "service_tokens", "invitations", "members", "stage_messages", "assets", "audit_events", "render_jobs", "artifacts",
            "worker_heartbeats", "workflow_definitions", "projects",
        ):
            conn.execute(f"DELETE FROM {table}")
    service = WorkflowService(repository)
    project = service.create_project(ProjectCreate(
        title="PostgreSQL 集成", topic="验证生产数据库",
        approval_mode=ApprovalMode.AUTO_PREP,
    ), org_id="postgres-org")
    service.prepare_all(project.id)
    bundle = service.get_project_bundle(project.id)
    checklist = bundle["artifacts"]["final_review"]
    spec = bundle["artifacts"]["animation_spec"]
    service.approve(project.id, Stage.FINAL_REVIEW, checklist.content_hash, "ci", "approved")
    service.authorize_render(project.id, checklist.content_hash, spec.content_hash, "ci", True)
    renderer = CodeCanvasRenderer(repository, tmp_path / "renders")
    queued = renderer.create_job(project.id)

    claimed = repository.claim_next_render_job("postgres-worker", "2026-01-01T00:00:00+00:00")
    repository.create_service_token({
        "id": "postgres-token", "org_id": "postgres-org", "name": "CI",
        "subject": "service:postgres", "role": "viewer",
        "token_hash": hashlib.sha256(b"postgres-secret").hexdigest(),
        "created_by": "ci", "created_at": "2026-01-01T00:00:00+00:00",
        "expires_at": "2099-01-01T00:00:00+00:00",
    })
    identity = repository.authenticate_service_token(
        hashlib.sha256(b"postgres-secret").hexdigest(), "2026-01-01T00:00:00+00:00",
    )

    assert repository.list_projects("postgres-org")[0].id == project.id
    assert claimed is not None and claimed.id == queued.id
    assert claimed.status == RenderStatus.RENDERING
    assert repository.claim_next_render_job("second-worker", "2026-01-01T00:00:01+00:00") is None
    assert identity is not None and identity["org_id"] == "postgres-org"
    assert repository.migration_status()["current_version"] == Repository.SCHEMA_VERSION
