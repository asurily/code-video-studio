from pathlib import Path

import pytest

from app.domain import ApprovalMode, ProjectCreate, ProjectStatus, RenderStatus, Stage
from app.renderer import CodeCanvasRenderer
from app.repository import Repository
from app.services import WorkflowError, WorkflowService


@pytest.fixture
def workflow(tmp_path: Path) -> WorkflowService:
    return WorkflowService(Repository(tmp_path / "test.db"))


def make_project(workflow: WorkflowService, mode: ApprovalMode = ApprovalMode.STEP_BY_STEP):
    return workflow.create_project(ProjectCreate(
        title="测试动画",
        topic="解释梯度下降",
        approval_mode=mode,
    ))


def test_step_by_step_requires_approval(workflow: WorkflowService):
    project = make_project(workflow)
    requirements = workflow.generate_stage(project.id, Stage.REQUIREMENTS)
    with pytest.raises(WorkflowError):
        workflow.generate_stage(project.id, Stage.OUTLINE)
    workflow.approve(project.id, Stage.REQUIREMENTS, requirements.content_hash, "tester", "ok")
    outline = workflow.generate_stage(project.id, Stage.OUTLINE)
    assert outline.version == 1


def test_auto_prepare_reaches_final_review(workflow: WorkflowService):
    project = make_project(workflow, ApprovalMode.AUTO_PREP)
    result = workflow.prepare_all(project.id)
    assert len(result["generated"]) == 6
    assert result["bundle"]["artifacts"]["final_review"].content["authorization_required"] is True


def test_hash_prevents_stale_approval(workflow: WorkflowService):
    project = make_project(workflow)
    artifact = workflow.generate_stage(project.id, Stage.REQUIREMENTS)
    with pytest.raises(WorkflowError, match="版本已变化"):
        workflow.approve(project.id, Stage.REQUIREMENTS, "sha256:stale", "tester", "")
    workflow.approve(project.id, Stage.REQUIREMENTS, artifact.content_hash, "tester", "")


def test_render_authorization_is_version_bound(workflow: WorkflowService):
    project = make_project(workflow, ApprovalMode.AUTO_PREP)
    workflow.prepare_all(project.id)
    bundle = workflow.get_project_bundle(project.id)
    checklist = bundle["artifacts"]["final_review"]
    spec = bundle["artifacts"]["animation_spec"]
    with pytest.raises(WorkflowError, match="先批准最终验收清单"):
        workflow.authorize_render(project.id, checklist.content_hash, spec.content_hash, "tester", True)
    workflow.approve(project.id, Stage.FINAL_REVIEW, checklist.content_hash, "tester", "approved")
    assert workflow.repository.get_project(project.id).status == ProjectStatus.FINAL_REVIEW_READY
    result = workflow.authorize_render(project.id, checklist.content_hash, spec.content_hash, "tester", True)
    assert result["authorized"] is True
    assert workflow.repository.get_project(project.id).status == ProjectStatus.RENDER_AUTHORIZED


def test_renderer_creates_versioned_job_and_frame(workflow: WorkflowService, tmp_path: Path):
    project = make_project(workflow, ApprovalMode.AUTO_PREP)
    workflow.prepare_all(project.id)
    bundle = workflow.get_project_bundle(project.id)
    checklist = bundle["artifacts"]["final_review"]
    spec = bundle["artifacts"]["animation_spec"]
    workflow.approve(project.id, Stage.FINAL_REVIEW, checklist.content_hash, "tester", "approved")
    workflow.authorize_render(project.id, checklist.content_hash, spec.content_hash, "tester", True)

    renderer = CodeCanvasRenderer(workflow.repository, tmp_path / "renders")
    job = renderer.create_job(project.id)
    frame = renderer._render_frame(project.title, project.topic, 2, 10, 320, 180)

    assert job.status == RenderStatus.QUEUED
    assert workflow.repository.latest_render_job(project.id).id == job.id
    assert frame.size == (320, 180)
