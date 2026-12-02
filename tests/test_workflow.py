import asyncio
from io import BytesIO
from pathlib import Path

import pytest
from opentelemetry import trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags, TraceState
from PIL import ImageChops
from PIL import Image
from starlette.datastructures import Headers, UploadFile

from app.assets import AssetService
from app.compiler import AnimationCompiler
from app.domain import ApprovalMode, ProjectCreate, ProjectStatus, RenderStatus, Stage, WorkflowStageInput, WorkflowTemplateInput
from app.dsl import validate_animation_spec
from app.renderer import CodeCanvasRenderer
from app.repository import Repository
from app.services import WorkflowError, WorkflowService
from app.tracing import extracted_context
from app.workflows import create_workflow_draft, validate_workflow_input


class RepairingProvider:
    enabled = True

    def __init__(self):
        self.calls = 0

    def status(self):
        return {"enabled": True, "provider": "test_provider", "model": "test-model", "message": "test"}

    def generate(self, *, stage, project_context, fallback, current=None, feedback=None):
        self.calls += 1
        return {} if self.calls == 1 else fallback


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
    frame = renderer.render_spec_frame(project.id, 2, 320, 180)
    previews = renderer.create_previews(project.id)

    assert job.status == RenderStatus.QUEUED
    assert workflow.repository.latest_render_job(project.id).id == job.id
    assert frame.size == (320, 180)
    assert len(previews["previews"]) == 3
    assert all(item["url"].endswith(".png") for item in previews["previews"])


def test_project_pins_manim_backend_and_worker_routes_to_it(workflow: WorkflowService, tmp_path: Path):
    project = workflow.create_project(ProjectCreate(
        title="Manim 项目", topic="解释向量", approval_mode=ApprovalMode.AUTO_PREP,
        render_backend="manim",
    ))
    workflow.prepare_all(project.id)
    bundle = workflow.get_project_bundle(project.id)
    checklist = bundle["artifacts"]["final_review"]
    spec = bundle["artifacts"]["animation_spec"]
    workflow.approve(project.id, Stage.FINAL_REVIEW, checklist.content_hash, "tester", "approved")
    workflow.authorize_render(project.id, checklist.content_hash, spec.content_hash, "tester", True)
    renderer = CodeCanvasRenderer(workflow.repository, tmp_path / "renders")
    called = []

    def fake_render(title, animation_spec, job_dir, width, height, fps, cancel_requested):
        called.append((title, width, height, fps))
        output = job_dir / "video-only.mp4"
        output.write_bytes(b"synthetic-mp4")
        return output

    renderer.manim_backend.render = fake_render
    job = renderer.create_job(project.id)
    renderer.run_job(job.id)

    completed = workflow.repository.get_render_job(job.id)
    assert project.render_backend == "manim"
    assert called and called[0][0] == "Manim 项目"
    assert completed is not None and completed.status == RenderStatus.COMPLETED


def test_compiler_renders_different_specs_as_different_frames():
    compiler = AnimationCompiler()
    base = {
        "scenes": [{
            "scene_id": "scene_01", "duration": 4, "narration": "",
            "objects": [{"id": "title", "type": "text", "content": "第一个主题", "region": "center"}],
            "timeline": [{"at": 0, "action": "write", "target": "title", "duration": 1}],
        }],
    }
    changed = {
        "scenes": [{
            **base["scenes"][0],
            "objects": [{"id": "title", "type": "text", "content": "完全不同的第二个主题", "region": "center"}],
        }],
    }

    first = compiler.render_frame("项目", base, 2, 640, 360)
    second = compiler.render_frame("项目", changed, 2, 640, 360)

    assert ImageChops.difference(first, second).getbbox() is not None


def test_project_can_use_short_custom_workflow(workflow: WorkflowService):
    project = workflow.create_project(ProjectCreate(
        title="短视频",
        topic="解释为什么天空是蓝色",
        approval_mode=ApprovalMode.AUTO_PREP,
        workflow_template="social_short",
    ))

    result = workflow.prepare_all(project.id)

    assert result["generated"] == [
        "requirements", "storyboard", "animation_spec", "final_review",
    ]
    assert result["bundle"]["workflow"]["key"] == "social_short"
    assert "outline" not in result["bundle"]["artifacts"]


def custom_workflow_input(name: str = "快速课程流程") -> WorkflowTemplateInput:
    return WorkflowTemplateInput(
        key="rapid_course",
        name=name,
        description="需求后直接进入分镜和动画规格。",
        stages=[
            WorkflowStageInput(key=Stage.REQUIREMENTS, title="需求定义", description="确认目标", approval_gate=False),
            WorkflowStageInput(key=Stage.STORYBOARD, title="分镜脚本", description="确认画面", approval_gate=True),
            WorkflowStageInput(key=Stage.ANIMATION_SPEC, title="动画规格", description="编译 DSL", approval_gate=True),
            WorkflowStageInput(key=Stage.FINAL_REVIEW, title="最终验收", description="最终授权", approval_gate=True),
        ],
    )


def test_published_workflow_versions_are_pinned_per_project(workflow: WorkflowService):
    first = create_workflow_draft(workflow.repository, custom_workflow_input(), "2026-01-01T00:00:00+00:00")
    workflow.repository.publish_workflow_definition(first.key, first.version, "2026-01-01T00:01:00+00:00")
    old_project = workflow.create_project(ProjectCreate(
        title="第一期课程", topic="解释动量", workflow_template="rapid_course",
    ))

    second = create_workflow_draft(workflow.repository, custom_workflow_input("快速课程流程 2"), "2026-01-02T00:00:00+00:00")
    workflow.repository.publish_workflow_definition(second.key, second.version, "2026-01-02T00:01:00+00:00")
    new_project = workflow.create_project(ProjectCreate(
        title="第二期课程", topic="解释加速度", workflow_template="rapid_course",
    ))

    assert old_project.workflow_version == 1
    assert new_project.workflow_version == 2
    assert workflow.get_project_bundle(old_project.id)["workflow"]["name"] == "快速课程流程"
    assert workflow.get_project_bundle(new_project.id)["workflow"]["name"] == "快速课程流程 2"


def test_custom_stage_without_approval_gate_can_flow_forward(workflow: WorkflowService):
    draft = create_workflow_draft(workflow.repository, custom_workflow_input(), "2026-01-01T00:00:00+00:00")
    workflow.repository.publish_workflow_definition(draft.key, draft.version, "2026-01-01T00:01:00+00:00")
    project = workflow.create_project(ProjectCreate(
        title="免审批需求", topic="解释光合作用", workflow_template="rapid_course",
    ))

    workflow.generate_stage(project.id, Stage.REQUIREMENTS)
    assert workflow.next_stage(project.id) == Stage.STORYBOARD
    assert workflow.repository.get_project(project.id).status == ProjectStatus.PREPARING
    storyboard = workflow.generate_stage(project.id, Stage.STORYBOARD)
    assert storyboard.version == 1
    assert workflow.next_stage(project.id) is None


def test_workflow_definition_rejects_invalid_dependency_order():
    request = custom_workflow_input()
    request.stages[1], request.stages[2] = request.stages[2], request.stages[1]

    with pytest.raises(ValueError, match="分镜脚本必须位于动画规格之前"):
        validate_workflow_input(request)


def test_feedback_creates_new_version_and_conversation(workflow: WorkflowService):
    project = make_project(workflow)
    first = workflow.generate_stage(project.id, Stage.REQUIREMENTS)

    revised = workflow.revise_stage(
        project.id,
        Stage.REQUIREMENTS,
        "增加无障碍字幕要求，并明确使用中文旁白",
        "tester",
    )

    versions = workflow.repository.list_artifact_versions(project.id, Stage.REQUIREMENTS)
    messages = workflow.repository.list_messages(project.id, Stage.REQUIREMENTS)
    assert first.version == 1
    assert revised.version == 2
    assert versions[0].content["revision_notes"] == ["增加无障碍字幕要求，并明确使用中文旁白"]
    assert [message.role for message in messages] == ["user", "assistant"]


def test_upstream_revision_marks_downstream_artifact_stale(workflow: WorkflowService):
    project = make_project(workflow)
    requirements = workflow.generate_stage(project.id, Stage.REQUIREMENTS)
    workflow.approve(project.id, Stage.REQUIREMENTS, requirements.content_hash, "tester", "ok")
    outline = workflow.generate_stage(project.id, Stage.OUTLINE)
    workflow.approve(project.id, Stage.OUTLINE, outline.content_hash, "tester", "ok")

    workflow.revise_stage(project.id, Stage.REQUIREMENTS, "调整受众为零基础学习者", "tester")

    stale_outline = workflow.repository.latest_artifact(project.id, Stage.OUTLINE)
    assert stale_outline is not None and stale_outline.stale is True
    with pytest.raises(WorkflowError, match="已因上游变更而过期"):
        workflow.approve(project.id, Stage.OUTLINE, stale_outline.content_hash, "tester", "ok")


def test_invalid_model_output_is_repaired_and_provenance_is_saved(tmp_path: Path):
    provider = RepairingProvider()
    service = WorkflowService(Repository(tmp_path / "repair.db"), provider=provider)
    project = make_project(service)

    artifact = service.generate_stage(project.id, Stage.REQUIREMENTS)

    assert provider.calls == 2
    assert artifact.content["goal"] == "解释梯度下降"
    assert artifact.generator == "test_provider"
    assert artifact.model == "test-model"
    assert artifact.prompt_version == "stage-json-v2-visual"


def authorized_project(service: WorkflowService):
    project = make_project(service, ApprovalMode.AUTO_PREP)
    service.prepare_all(project.id)
    bundle = service.get_project_bundle(project.id)
    checklist = bundle["artifacts"]["final_review"]
    spec = bundle["artifacts"]["animation_spec"]
    service.approve(project.id, Stage.FINAL_REVIEW, checklist.content_hash, "tester", "approved")
    service.authorize_render(project.id, checklist.content_hash, spec.content_hash, "tester", True)
    return project


def test_render_queue_claim_is_persistent_and_cancelable(workflow: WorkflowService, tmp_path: Path):
    project = authorized_project(workflow)
    renderer = CodeCanvasRenderer(workflow.repository, tmp_path / "renders")
    queued = renderer.create_job(project.id)

    claimed = workflow.repository.claim_next_render_job("worker-test", "2026-01-01T00:00:00+00:00")
    assert claimed is not None
    assert claimed.id == queued.id
    assert claimed.status == RenderStatus.RENDERING
    assert claimed.worker_id == "worker-test"
    assert claimed.attempt == 1

    canceling = workflow.repository.request_render_cancel(claimed.id, "2026-01-01T00:00:01+00:00")
    assert canceling is not None
    assert canceling.status == RenderStatus.CANCEL_REQUESTED
    assert canceling.cancel_requested is True


def test_render_job_carries_request_trace_context_to_worker(workflow: WorkflowService, tmp_path: Path):
    project = authorized_project(workflow)
    renderer = CodeCanvasRenderer(workflow.repository, tmp_path / "renders")
    span_context = SpanContext(
        trace_id=0x1234567890ABCDEF1234567890ABCDEF,
        span_id=0x1234567890ABCDEF,
        is_remote=False,
        trace_flags=TraceFlags.SAMPLED,
        trace_state=TraceState(),
    )

    with trace.use_span(NonRecordingSpan(span_context)):
        job = renderer.create_job(project.id)

    worker_context = extracted_context(job.traceparent)
    worker_span = trace.get_current_span(worker_context).get_span_context()
    assert job.traceparent == "00-1234567890abcdef1234567890abcdef-1234567890abcdef-01"
    assert worker_span.trace_id == span_context.trace_id


def test_queued_render_can_cancel_and_retry(workflow: WorkflowService, tmp_path: Path):
    project = authorized_project(workflow)
    renderer = CodeCanvasRenderer(workflow.repository, tmp_path / "renders")
    queued = renderer.create_job(project.id)

    canceled = renderer.cancel_job(project.id)
    assert canceled.status == RenderStatus.CANCELED
    assert workflow.repository.get_project(project.id).status == ProjectStatus.RENDER_AUTHORIZED

    retried = renderer.retry_job(project.id)
    assert retried.id == queued.id
    assert retried.status == RenderStatus.QUEUED
    assert retried.cancel_requested is False
    assert workflow.repository.get_project(project.id).status == ProjectStatus.RENDERING


def test_render_failure_requeues_until_attempt_limit(workflow: WorkflowService, tmp_path: Path):
    project = authorized_project(workflow)
    renderer = CodeCanvasRenderer(workflow.repository, tmp_path / "renders")
    job = renderer.create_job(project.id)

    for attempt in range(1, 4):
        claimed = workflow.repository.claim_next_render_job(f"worker-{attempt}", f"2026-01-01T00:00:0{attempt}+00:00")
        assert claimed is not None
        result = workflow.repository.fail_or_requeue_render_job(claimed.id, "synthetic failure", f"2026-01-01T00:00:1{attempt}+00:00")
        assert result is not None
        expected = RenderStatus.QUEUED if attempt < 3 else RenderStatus.FAILED
        assert result.status == expected

    assert workflow.repository.get_render_job(job.id).attempt == 3


def test_renderer_generates_timed_webvtt_subtitles(workflow: WorkflowService, tmp_path: Path):
    project = make_project(workflow, ApprovalMode.AUTO_PREP)
    workflow.prepare_all(project.id)
    spec = workflow.get_project_bundle(project.id)["artifacts"]["animation_spec"].content
    renderer = CodeCanvasRenderer(workflow.repository, tmp_path / "renders")
    subtitle_path = tmp_path / "subtitles.vtt"

    renderer._write_subtitles(spec, subtitle_path)
    content = subtitle_path.read_text(encoding="utf-8")

    assert content.startswith("WEBVTT")
    assert "00:00:00.000 --> 00:00:20.000" in content
    assert "00:00:20.000 --> 00:00:40.000" in content
    assert "我们用一个直观动画理解解释梯度下降" in content


def test_completed_job_records_subtitle_and_audio_metadata(workflow: WorkflowService, tmp_path: Path):
    project = authorized_project(workflow)
    renderer = CodeCanvasRenderer(workflow.repository, tmp_path / "renders")
    job = renderer.create_job(project.id)

    workflow.repository.finish_render_job(
        job.id,
        RenderStatus.COMPLETED,
        100,
        "done",
        "2026-01-01T00:00:00+00:00",
        output_path="/tmp/final.mp4",
        output_url="/renders/final.mp4",
        subtitle_url="/renders/subtitles.vtt",
        has_audio=True,
    )
    completed = workflow.repository.get_render_job(job.id)

    assert completed is not None
    assert completed.subtitle_url == "/renders/subtitles.vtt"
    assert completed.has_audio is True


def test_asset_upload_records_hash_license_and_project_isolation(workflow: WorkflowService, tmp_path: Path):
    project = make_project(workflow)
    image_buffer = BytesIO()
    Image.new("RGB", (32, 24), "#ff6b3d").save(image_buffer, "PNG")
    image_buffer.seek(0)
    upload = UploadFile(
        image_buffer,
        filename="参考图.png",
        headers=Headers({"content-type": "image/png"}),
    )
    service = AssetService(workflow.repository, tmp_path / "assets")

    asset = asyncio.run(service.upload(
        project.id, upload, "owned", None, "原创素材", "tester",
    ))

    assert asset.project_id == project.id
    assert asset.checksum.startswith("sha256:")
    assert asset.license_type == "owned"
    assert Path(asset.storage_path).is_file()
    assert workflow.repository.get_asset(project.id, asset.id) == asset
    assert workflow.repository.get_asset("another-project", asset.id) is None

    spec = {"scenes": [{
        "scene_id": "asset_scene", "duration": 2, "narration": "",
        "objects": [{"id": "photo", "type": "image", "asset_id": asset.id, "asset_path": asset.storage_path, "region": "center"}],
        "timeline": [],
    }]}
    frame = AnimationCompiler().render_frame("素材项目", spec, 1, 320, 180)
    assert frame.getpixel((160, 90))[0] > 180


def test_unknown_asset_license_blocks_render_authorization(workflow: WorkflowService, tmp_path: Path):
    project = make_project(workflow)
    image_buffer = BytesIO()
    Image.new("RGB", (16, 16), "white").save(image_buffer, "PNG")
    image_buffer.seek(0)
    upload = UploadFile(
        image_buffer,
        filename="unknown.png",
        headers=Headers({"content-type": "image/png"}),
    )
    service = AssetService(workflow.repository, tmp_path / "assets")
    asset = asyncio.run(service.upload(project.id, upload, "unknown", None, None, "tester"))
    spec = {"scenes": [{"objects": [{"type": "image", "asset_id": asset.id}]}]}

    with pytest.raises(WorkflowError, match="尚未确认授权"):
        workflow._validate_asset_references(project.id, spec)

    workflow.repository.update_asset_license(project.id, asset.id, "owned", None, "原创")
    workflow._validate_asset_references(project.id, spec)


def test_image_dsl_requires_project_asset_id():
    report = validate_animation_spec({
        "scenes": [{
            "scene_id": "scene", "duration": 2,
            "objects": [{"id": "image", "type": "image", "content": "remote.png"}],
            "timeline": [],
        }],
    })

    assert report.valid is False
    assert any(issue.code == "missing_asset_reference" for issue in report.issues)
