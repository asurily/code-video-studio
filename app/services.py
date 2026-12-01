from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.domain import (
    ApprovalMode,
    Artifact,
    Project,
    ProjectCreate,
    ProjectStatus,
    STAGE_ORDER,
    Stage,
)
from app.dsl import validate_animation_spec
from app.repository import Repository


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def content_hash(content: dict[str, Any]) -> str:
    raw = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


class WorkflowError(ValueError):
    pass


class WorkflowService:
    def __init__(self, repository: Repository):
        self.repository = repository

    def create_project(self, request: ProjectCreate) -> Project:
        timestamp = now_iso()
        project = Project(
            id=str(uuid4()),
            **request.model_dump(),
            status=ProjectStatus.DRAFT,
            created_at=timestamp,
            updated_at=timestamp,
        )
        self.repository.create_project(project)
        self.repository.audit(project.id, "project.created", request.model_dump(mode="json"), timestamp)
        return project

    def get_project_bundle(self, project_id: str) -> dict[str, Any]:
        project = self._project(project_id)
        artifacts = {item.stage.value: item for item in self.repository.list_latest_artifacts(project_id)}
        return {"project": project, "artifacts": artifacts, "next_stage": self.next_stage(project_id)}

    def next_stage(self, project_id: str) -> Stage | None:
        artifacts = {item.stage: item for item in self.repository.list_latest_artifacts(project_id)}
        for index, stage in enumerate(STAGE_ORDER):
            artifact = artifacts.get(stage)
            if artifact is None:
                if index == 0:
                    return stage
                previous = artifacts.get(STAGE_ORDER[index - 1])
                if previous and (previous.approved or self._can_skip_approval(self._project(project_id), STAGE_ORDER[index - 1])):
                    return stage
                return None
            if not artifact.approved and not self._can_skip_approval(self._project(project_id), stage):
                return None
        return None

    def generate_stage(self, project_id: str, stage: Stage) -> Artifact:
        project = self._project(project_id)
        self._assert_stage_available(project, stage)
        content = self._generate_content(project, stage)
        artifact = Artifact(
            id=str(uuid4()),
            project_id=project_id,
            stage=stage,
            version=self.repository.next_version(project_id, stage),
            content=content,
            content_hash=content_hash(content),
            created_at=now_iso(),
        )
        self.repository.save_artifact(artifact)
        downstream = STAGE_ORDER[STAGE_ORDER.index(stage) + 1 :]
        self.repository.invalidate_downstream(project_id, downstream)
        status = ProjectStatus.FINAL_REVIEW_READY if stage == Stage.FINAL_REVIEW else ProjectStatus.WAITING_FOR_APPROVAL
        self.repository.update_project_status(project_id, status, now_iso())
        self.repository.audit(project_id, "artifact.generated", {"stage": stage, "version": artifact.version, "hash": artifact.content_hash}, now_iso())
        return artifact

    def approve(self, project_id: str, stage: Stage, artifact_hash: str, actor: str, comment: str) -> Artifact:
        artifact = self.repository.latest_artifact(project_id, stage)
        if not artifact:
            raise WorkflowError("该阶段还没有可审批的产物")
        if artifact.content_hash != artifact_hash:
            raise WorkflowError("产物版本已变化，请刷新后重新确认")
        self.repository.approve_artifact(artifact.id, actor, comment)
        next_status = (
            ProjectStatus.FINAL_REVIEW_READY
            if stage == Stage.FINAL_REVIEW
            else ProjectStatus.PREPARING
        )
        self.repository.update_project_status(project_id, next_status, now_iso())
        self.repository.audit(project_id, "artifact.approved", {"stage": stage, "hash": artifact_hash, "actor": actor}, now_iso())
        return self.repository.latest_artifact(project_id, stage)  # type: ignore[return-value]

    def prepare_all(self, project_id: str) -> dict[str, Any]:
        project = self._project(project_id)
        if project.approval_mode != ApprovalMode.AUTO_PREP:
            raise WorkflowError("只有自动准备模式可以连续执行")
        generated: list[str] = []
        for stage in STAGE_ORDER:
            if self.repository.latest_artifact(project_id, stage) is None:
                self.generate_stage(project_id, stage)
                generated.append(stage.value)
        return {"generated": generated, "bundle": self.get_project_bundle(project_id)}

    def validation_report(self, project_id: str) -> dict[str, Any]:
        artifact = self.repository.latest_artifact(project_id, Stage.ANIMATION_SPEC)
        if not artifact:
            raise WorkflowError("尚未生成动画规格")
        report = validate_animation_spec(artifact.content)
        return report.model_dump()

    def authorize_render(self, project_id: str, checklist_hash: str, spec_hash: str, actor: str, acknowledge_warnings: bool) -> dict[str, Any]:
        checklist = self.repository.latest_artifact(project_id, Stage.FINAL_REVIEW)
        spec = self.repository.latest_artifact(project_id, Stage.ANIMATION_SPEC)
        if not checklist or not spec:
            raise WorkflowError("最终清单或动画规格尚未准备完成")
        if not checklist.approved:
            raise WorkflowError("请先批准最终验收清单，再授权正式渲染")
        if checklist.content_hash != checklist_hash or spec.content_hash != spec_hash:
            raise WorkflowError("待执行内容已变化，请重新检查后授权")
        report = validate_animation_spec(spec.content)
        if not report.valid:
            raise WorkflowError("动画规格未通过校验，不能正式渲染")
        warnings = [issue for issue in report.issues if issue.level == "warning"]
        if warnings and not acknowledge_warnings:
            raise WorkflowError("存在未确认的警告")
        self.repository.update_project_status(project_id, ProjectStatus.RENDER_AUTHORIZED, now_iso())
        self.repository.audit(project_id, "render.authorized", {"actor": actor, "checklist_hash": checklist_hash, "spec_hash": spec_hash}, now_iso())
        return {"authorized": True, "status": ProjectStatus.RENDER_AUTHORIZED, "message": "正式渲染已授权；渲染 Worker 将在下一阶段接入。"}

    def _project(self, project_id: str) -> Project:
        project = self.repository.get_project(project_id)
        if not project:
            raise WorkflowError("项目不存在")
        return project

    def _can_skip_approval(self, project: Project, stage: Stage) -> bool:
        if project.approval_mode == ApprovalMode.AUTO_PREP:
            return stage != Stage.FINAL_REVIEW
        if project.approval_mode == ApprovalMode.KEY_GATES:
            return stage not in {Stage.REQUIREMENTS, Stage.STORYBOARD, Stage.FINAL_REVIEW}
        return False

    def _assert_stage_available(self, project: Project, stage: Stage) -> None:
        index = STAGE_ORDER.index(stage)
        if index == 0:
            return
        previous = self.repository.latest_artifact(project.id, STAGE_ORDER[index - 1])
        if not previous:
            raise WorkflowError(f"请先生成 {STAGE_ORDER[index - 1].value}")
        if not previous.approved and not self._can_skip_approval(project, STAGE_ORDER[index - 1]):
            raise WorkflowError(f"请先审批 {STAGE_ORDER[index - 1].value}")

    def _generate_content(self, project: Project, stage: Stage) -> dict[str, Any]:
        # MVP uses deterministic generators. Provider adapters will replace these
        # functions without changing the workflow or versioning contracts.
        if stage == Stage.REQUIREMENTS:
            return {
                "goal": project.topic,
                "audience": project.audience,
                "duration_seconds": project.duration_seconds,
                "visual_style": project.visual_style,
                "output": {"aspect_ratio": "16:9", "resolution": "1920x1080", "fps": 30},
                "assumptions": ["以直观解释优先", "避免未经说明的专业术语"],
            }
        if stage == Stage.OUTLINE:
            return {
                "learning_objective": f"让{project.audience}理解：{project.topic}",
                "sections": [
                    {"title": "提出问题", "weight": 0.2},
                    {"title": "核心机制", "weight": 0.55},
                    {"title": "总结与回顾", "weight": 0.25},
                ],
            }
        if stage == Stage.STORYBOARD:
            unit = project.duration_seconds // 3
            return {
                "scenes": [
                    {"id": "scene_01", "duration": unit, "purpose": "建立问题", "visual": f"标题与核心问题：{project.topic}", "narration": f"我们用一个直观动画理解{project.topic}。"},
                    {"id": "scene_02", "duration": unit, "purpose": "解释机制", "visual": "左侧展示概念对象，右侧展示变化与说明", "narration": "观察对象如何一步步变化，以及变化背后的关系。"},
                    {"id": "scene_03", "duration": project.duration_seconds - unit * 2, "purpose": "总结", "visual": "关键结论依次高亮", "narration": "最后，把刚才的过程归纳为三个关键结论。"},
                ]
            }
        if stage == Stage.PRODUCTION_PLAN:
            return {
                "renderer": "manim-community",
                "voiceover": {"enabled": False, "language": "zh-CN"},
                "components": ["text", "shape", "arrow", "callout"],
                "render_profiles": {"preview": "480p15", "final": "1080p30"},
                "execution": {"network": "disabled", "timeout_seconds": 300},
            }
        if stage == Stage.ANIMATION_SPEC:
            storyboard = self.repository.latest_artifact(project.id, Stage.STORYBOARD)
            assert storyboard
            scenes = []
            for index, scene in enumerate(storyboard.content["scenes"], 1):
                title_id = f"title_{index}"
                body_id = f"body_{index}"
                scenes.append({
                    "scene_id": scene["id"],
                    "duration": scene["duration"],
                    "layout": "centered",
                    "objects": [
                        {"id": title_id, "type": "text", "content": scene["purpose"], "region": "top"},
                        {"id": body_id, "type": "callout", "content": scene["visual"], "region": "center"},
                    ],
                    "timeline": [
                        {"at": 0, "action": "write", "target": title_id, "duration": 1.0},
                        {"at": 1.0, "action": "fade_in", "target": body_id, "duration": 1.0},
                    ],
                    "narration": scene["narration"],
                })
            return {"schema_version": "0.1", "theme": project.visual_style, "scenes": scenes}
        if stage == Stage.FINAL_REVIEW:
            spec = self.repository.latest_artifact(project.id, Stage.ANIMATION_SPEC)
            plan = self.repository.latest_artifact(project.id, Stage.PRODUCTION_PLAN)
            assert spec and plan
            report = validate_animation_spec(spec.content)
            return {
                "project": project.title,
                "goal": project.topic,
                "audience": project.audience,
                "duration_seconds": report.stats["duration_seconds"],
                "scene_count": report.stats["scene_count"],
                "output": {"resolution": "1920x1080", "fps": 30, "format": "mp4"},
                "renderer": plan.content["renderer"],
                "animation_spec_hash": spec.content_hash,
                "validation": report.model_dump(),
                "authorization_required": True,
            }
        raise WorkflowError(f"不支持的阶段：{stage}")
