from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.domain import (
    ApprovalMode,
    Artifact,
    ConversationMessage,
    Project,
    ProjectCreate,
    ProjectStatus,
    Stage,
)
from app.dsl import validate_animation_spec
from app.model_provider import ModelProvider, ModelProviderError, provider_from_env
from app.repository import Repository
from app.stage_contracts import PROMPT_VERSION, validate_stage_content
from app.workflows import get_workflow_template


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def content_hash(content: dict[str, Any]) -> str:
    raw = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


class WorkflowError(ValueError):
    pass


class WorkflowService:
    def __init__(self, repository: Repository, provider: ModelProvider | None = None):
        self.repository = repository
        self.provider = provider or provider_from_env()

    def create_project(self, request: ProjectCreate, org_id: str = "local") -> Project:
        template = get_workflow_template(request.workflow_template, self.repository, org_id=org_id)
        if template.key != request.workflow_template:
            raise WorkflowError("指定的制作流程不存在或尚未发布")
        request.workflow_template = template.key
        timestamp = now_iso()
        project = Project(
            id=str(uuid4()),
            org_id=org_id,
            **request.model_dump(),
            workflow_version=template.version,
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
        return {
            "project": project,
            "workflow": get_workflow_template(
                project.workflow_template, self.repository, project.workflow_version, project.org_id,
            ).as_dict(),
            "model": self.provider.status(),
            "artifacts": artifacts,
            "next_stage": self.next_stage(project_id),
        }

    def _stage_order(self, project: Project) -> list[Stage]:
        template = get_workflow_template(
            project.workflow_template, self.repository, project.workflow_version, project.org_id,
        )
        return [item.key for item in template.stages]

    def next_stage(self, project_id: str) -> Stage | None:
        project = self._project(project_id)
        stage_order = self._stage_order(project)
        artifacts = {item.stage: item for item in self.repository.list_latest_artifacts(project_id)}
        for index, stage in enumerate(stage_order):
            artifact = artifacts.get(stage)
            if artifact is None or artifact.stale:
                if index == 0:
                    return stage
                previous = artifacts.get(stage_order[index - 1])
                if previous and (previous.approved or self._can_skip_approval(project, stage_order[index - 1])):
                    return stage
                return None
            if not artifact.approved and not self._can_skip_approval(project, stage):
                return None
        return None

    def generate_stage(self, project_id: str, stage: Stage) -> Artifact:
        project = self._project(project_id)
        self._assert_stage_available(project, stage)
        fallback = self._generate_content(project, stage)
        try:
            content = self.provider.generate(
                stage=stage.value,
                project_context=self._project_context(project, stage),
                fallback=fallback,
            )
        except ModelProviderError as exc:
            raise WorkflowError(str(exc)) from exc
        content = self._ensure_stage_contract(project, stage, content, fallback)
        return self._save_version(project, stage, content, "artifact.generated")

    def revise_stage(self, project_id: str, stage: Stage, feedback: str, actor: str) -> Artifact:
        project = self._project(project_id)
        current = self.repository.latest_artifact(project_id, stage)
        if not current:
            raise WorkflowError("该阶段还没有可修订的产物")
        self.repository.save_message(ConversationMessage(
            id=str(uuid4()), project_id=project_id, stage=stage, role="user",
            content=feedback, artifact_version=current.version, created_at=now_iso(),
        ))
        fallback = self._generate_content(project, stage)
        try:
            content = self.provider.generate(
                stage=stage.value,
                project_context=self._project_context(project, stage),
                fallback=fallback,
                current=current.content,
                feedback=feedback,
            )
        except ModelProviderError as exc:
            raise WorkflowError(str(exc)) from exc
        content = self._ensure_stage_contract(project, stage, content, fallback, feedback)
        artifact = self._save_version(project, stage, content, "artifact.revised")
        assistant_message = (
            f"已根据反馈生成 v{artifact.version}。"
            if self.provider.enabled
            else f"已记录反馈并生成 v{artifact.version}；当前未连接大模型，内容仅作结构化占位。"
        )
        self.repository.save_message(ConversationMessage(
            id=str(uuid4()), project_id=project_id, stage=stage, role="assistant",
            content=assistant_message, artifact_version=artifact.version, created_at=now_iso(),
        ))
        return artifact

    def _save_version(self, project: Project, stage: Stage, content: dict[str, Any], event: str) -> Artifact:
        provider_status = self.provider.status()
        artifact = Artifact(
            id=str(uuid4()),
            project_id=project.id,
            stage=stage,
            version=self.repository.next_version(project.id, stage),
            content=content,
            content_hash=content_hash(content),
            created_at=now_iso(),
            generator=provider_status["provider"],
            model=provider_status.get("model"),
            prompt_version=PROMPT_VERSION,
        )
        self.repository.save_artifact(artifact)
        stage_order = self._stage_order(project)
        downstream = stage_order[stage_order.index(stage) + 1 :]
        self.repository.invalidate_downstream(project.id, downstream)
        status = (
            ProjectStatus.FINAL_REVIEW_READY
            if stage == Stage.FINAL_REVIEW
            else ProjectStatus.PREPARING
            if self._can_skip_approval(project, stage)
            else ProjectStatus.WAITING_FOR_APPROVAL
        )
        self.repository.update_project_status(project.id, status, now_iso())
        self.repository.audit(project.id, event, {
            "stage": stage, "version": artifact.version, "hash": artifact.content_hash,
            "provider": provider_status["provider"],
            "model": provider_status.get("model"),
            "prompt_version": PROMPT_VERSION,
        }, now_iso())
        return artifact

    def approve(self, project_id: str, stage: Stage, artifact_hash: str, actor: str, comment: str) -> Artifact:
        artifact = self.repository.latest_artifact(project_id, stage)
        if not artifact:
            raise WorkflowError("该阶段还没有可审批的产物")
        if artifact.stale:
            raise WorkflowError("该阶段产物已因上游变更而过期，请重新生成")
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
        for stage in self._stage_order(project):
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
        self._validate_asset_references(project_id, spec.content)
        self._validate_backend_compatibility(self._project(project_id), spec.content)
        self.repository.update_project_status(project_id, ProjectStatus.RENDER_AUTHORIZED, now_iso())
        self.repository.audit(project_id, "render.authorized", {"actor": actor, "checklist_hash": checklist_hash, "spec_hash": spec_hash}, now_iso())
        return {"authorized": True, "status": ProjectStatus.RENDER_AUTHORIZED, "message": "正式渲染已授权；渲染 Worker 将在下一阶段接入。"}

    def _validate_asset_references(self, project_id: str, spec: dict[str, Any]) -> None:
        permitted = {"owned", "licensed", "public_domain", "cc0", "cc_by"}
        for scene in spec.get("scenes", []):
            for item in scene.get("objects", []):
                references: list[tuple[str, str]] = []
                if item.get("type") in {"image", "video", "audio"}:
                    references.append(("asset_id", str(item.get("type"))))
                if item.get("font_asset_id"):
                    references.append(("font_asset_id", "font"))
                for field, expected_type in references:
                    asset_id = item.get(field)
                    asset = self.repository.get_asset(project_id, str(asset_id)) if asset_id else None
                    if not asset:
                        raise WorkflowError(f"动画引用的素材不存在：{asset_id or '未指定'}")
                    media_category = asset.media_type.split("/", 1)[0]
                    if expected_type == "font":
                        valid_type = media_category == "font" or asset.media_type.startswith("application/font")
                    else:
                        valid_type = media_category == expected_type
                    if not valid_type:
                        raise WorkflowError(f"素材类型不匹配：{asset.filename} 不能用作 {expected_type}")
                    if asset.license_type not in permitted:
                        raise WorkflowError(f"素材尚未确认授权：{asset.filename}")
                    if asset.license_type in {"licensed", "cc_by"} and not asset.attribution:
                        raise WorkflowError(f"素材缺少署名信息：{asset.filename}")

    @staticmethod
    def _validate_backend_compatibility(project: Project, spec: dict[str, Any]) -> None:
        if project.render_backend not in {"manim", "pillow"}:
            raise WorkflowError(f"不支持的渲染后端：{project.render_backend}")
        if project.render_backend == "manim":
            for scene in spec.get("scenes", []):
                for item in scene.get("objects", []):
                    if any(key in item for key in ("box", "keyframes", "reveal")):
                        raise WorkflowError("box/keyframes/reveal 当前仅支持 Pillow 后端，请使用 region 与时间轴动作")

    def _project(self, project_id: str) -> Project:
        project = self.repository.get_project(project_id)
        if not project:
            raise WorkflowError("项目不存在")
        return project

    def _can_skip_approval(self, project: Project, stage: Stage) -> bool:
        template = get_workflow_template(
            project.workflow_template, self.repository, project.workflow_version, project.org_id,
        )
        definition = next(item for item in template.stages if item.key == stage)
        if not definition.approval_gate and stage != Stage.FINAL_REVIEW:
            return True
        if project.approval_mode == ApprovalMode.AUTO_PREP:
            return stage != Stage.FINAL_REVIEW
        if project.approval_mode == ApprovalMode.KEY_GATES:
            return stage not in {Stage.REQUIREMENTS, Stage.STORYBOARD, Stage.FINAL_REVIEW}
        return False

    def _assert_stage_available(self, project: Project, stage: Stage) -> None:
        stage_order = self._stage_order(project)
        if stage not in stage_order:
            raise WorkflowError("当前项目流程不包含该阶段")
        index = stage_order.index(stage)
        if index == 0:
            return
        previous_stage = stage_order[index - 1]
        previous = self.repository.latest_artifact(project.id, previous_stage)
        if not previous:
            raise WorkflowError(f"请先生成 {previous_stage.value}")
        if previous.stale:
            raise WorkflowError(f"请先重新生成 {previous_stage.value}")
        if not previous.approved and not self._can_skip_approval(project, previous_stage):
            raise WorkflowError(f"请先审批 {previous_stage.value}")

    def _project_context(self, project: Project, stage: Stage) -> dict[str, Any]:
        order = self._stage_order(project)
        return {
            "title": project.title,
            "topic": project.topic,
            "audience": project.audience,
            "duration_seconds": project.duration_seconds,
            "visual_style": project.visual_style,
            "workflow_template": project.workflow_template,
            "render_backend": project.render_backend,
            "upstream_artifacts": {
                item.stage.value: item.content
                for item in self.repository.list_latest_artifacts(project.id)
                if not item.stale and item.stage in order[:order.index(stage)]
            },
        }

    def _ensure_stage_contract(
        self,
        project: Project,
        stage: Stage,
        content: dict[str, Any],
        fallback: dict[str, Any],
        original_feedback: str | None = None,
    ) -> dict[str, Any]:
        if stage == Stage.PRODUCTION_PLAN:
            content = {**content, "renderer": project.render_backend}
        if stage == Stage.FINAL_REVIEW:
            content = {
                **content,
                "renderer": project.render_backend,
                "animation_spec_hash": fallback["animation_spec_hash"],
                "validation": fallback["validation"],
                "authorization_required": True,
            }
        errors = validate_stage_content(stage, content)
        if stage == Stage.ANIMATION_SPEC and self.provider.enabled:
            errors.extend(self._visual_errors(content))
        if errors and self.provider.enabled:
            repair_feedback = "修复以下结构错误并返回完整 JSON：" + "；".join(errors)
            if original_feedback:
                repair_feedback += f"。仍需满足用户原始反馈：{original_feedback}"
            try:
                content = self.provider.generate(
                    stage=stage.value,
                    project_context=self._project_context(project, stage),
                    fallback=fallback,
                    current=content,
                    feedback=repair_feedback,
                )
            except ModelProviderError as exc:
                raise WorkflowError(str(exc)) from exc
            if stage == Stage.FINAL_REVIEW:
                content = {
                    **content,
                    "renderer": project.render_backend,
                    "animation_spec_hash": fallback["animation_spec_hash"],
                    "validation": fallback["validation"],
                    "authorization_required": True,
                }
            errors = validate_stage_content(stage, content)
            if stage == Stage.ANIMATION_SPEC and self.provider.enabled:
                errors.extend(self._visual_errors(content))
        if errors:
            raise WorkflowError("阶段产物未通过结构校验：" + "；".join(errors))
        return content

    @staticmethod
    def _visual_errors(content: dict[str, Any]) -> list[str]:
        return [
            f"场景 {scene.get('scene_id', index)} 只有文字；请将分镜视觉描述编译为实际图形对象与时间轴，不要把绘图指令放进 text/callout.content"
            for index, scene in enumerate(content.get("scenes", []), 1)
            if not any(item.get("type") not in {"text", "callout", "math_formula", "audio"}
                       for item in scene.get("objects", []))
        ]

    def _generate_content(self, project: Project, stage: Stage) -> dict[str, Any]:
        # These deterministic shapes are safe fallbacks and JSON contracts for LLM output.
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
                "renderer": project.render_backend,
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
                        {"id": body_id, "type": "shape", "shape": "circle", "region": "left", "color": "#4DD0E1"},
                        {"id": f"relation_{index}", "type": "arrow", "region": "center", "direction": "right"},
                        {"id": f"result_{index}", "type": "shape", "shape": "rounded_rectangle", "region": "right", "color": "#FFB74D"},
                    ],
                    "timeline": [
                        {"at": 0, "action": "write", "target": title_id, "duration": 1.0},
                        {"at": 1.0, "action": "fade_in", "target": body_id, "duration": 1.0},
                        {"at": 2.0, "action": "create", "target": f"relation_{index}", "duration": 1.0},
                        {"at": 3.0, "action": "create", "target": f"result_{index}", "duration": 1.0},
                    ],
                    "narration": scene["narration"],
                })
            return {"schema_version": "0.1", "theme": project.visual_style, "scenes": scenes}
        if stage == Stage.FINAL_REVIEW:
            spec = self.repository.latest_artifact(project.id, Stage.ANIMATION_SPEC)
            plan = self.repository.latest_artifact(project.id, Stage.PRODUCTION_PLAN)
            assert spec
            report = validate_animation_spec(spec.content)
            return {
                "project": project.title,
                "goal": project.topic,
                "audience": project.audience,
                "duration_seconds": report.stats["duration_seconds"],
                "scene_count": report.stats["scene_count"],
                "output": {"resolution": "1920x1080", "fps": 30, "format": "mp4"},
                "renderer": project.render_backend,
                "animation_spec_hash": spec.content_hash,
                "validation": report.model_dump(),
                "authorization_required": True,
            }
        raise WorkflowError(f"不支持的阶段：{stage}")
