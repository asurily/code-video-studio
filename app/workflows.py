from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.domain import Stage, WorkflowTemplateInput, WorkflowTemplateRecord

if TYPE_CHECKING:
    from app.repository import Repository


@dataclass(frozen=True)
class StageDefinition:
    key: Stage
    title: str
    description: str
    approval_gate: bool = True


@dataclass(frozen=True)
class WorkflowTemplate:
    key: str
    name: str
    description: str
    stages: tuple[StageDefinition, ...]
    version: int = 1

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "stages": [
                {
                    "key": stage.key.value,
                    "title": stage.title,
                    "description": stage.description,
                    "approval_gate": stage.approval_gate,
                }
                for stage in self.stages
            ],
        }


STAGES = {
    Stage.REQUIREMENTS: StageDefinition(Stage.REQUIREMENTS, "需求定义", "确认目标、受众、时长与视觉风格"),
    Stage.OUTLINE: StageDefinition(Stage.OUTLINE, "内容大纲", "组织教学目标与叙事结构"),
    Stage.STORYBOARD: StageDefinition(Stage.STORYBOARD, "分镜脚本", "定义每幕画面、旁白和节奏"),
    Stage.PRODUCTION_PLAN: StageDefinition(Stage.PRODUCTION_PLAN, "制作方案", "锁定渲染器、组件与执行策略"),
    Stage.ANIMATION_SPEC: StageDefinition(Stage.ANIMATION_SPEC, "动画规格", "生成受限、可校验的动画 DSL"),
    Stage.FINAL_REVIEW: StageDefinition(Stage.FINAL_REVIEW, "最终验收", "核对版本、校验结果和输出规格"),
}


WORKFLOW_TEMPLATES = {
    "explainer": WorkflowTemplate(
        "explainer",
        "知识讲解动画",
        "适合课程、概念解释和科普内容的完整六阶段流程。",
        tuple(STAGES[stage] for stage in Stage),
    ),
    "social_short": WorkflowTemplate(
        "social_short",
        "社交媒体短视频",
        "快速完成目标、分镜、动画规格和验收，适合 15–90 秒内容。",
        tuple(STAGES[stage] for stage in (
            Stage.REQUIREMENTS,
            Stage.STORYBOARD,
            Stage.ANIMATION_SPEC,
            Stage.FINAL_REVIEW,
        )),
    ),
    "product_demo": WorkflowTemplate(
        "product_demo",
        "产品演示视频",
        "强调叙事、分镜和制作约束的产品功能演示流程。",
        tuple(STAGES[stage] for stage in (
            Stage.REQUIREMENTS,
            Stage.OUTLINE,
            Stage.STORYBOARD,
            Stage.PRODUCTION_PLAN,
            Stage.ANIMATION_SPEC,
            Stage.FINAL_REVIEW,
        )),
    ),
}


def _from_record(record: WorkflowTemplateRecord) -> WorkflowTemplate:
    return WorkflowTemplate(
        key=record.key,
        name=record.name,
        description=record.description,
        stages=tuple(
            StageDefinition(item.key, item.title, item.description, item.approval_gate)
            for item in record.stages
        ),
        version=record.version,
    )


def get_workflow_template(
    key: str,
    repository: "Repository | None" = None,
    version: int | None = None,
    org_id: str = "local",
) -> WorkflowTemplate:
    if repository:
        record = (
            repository.get_workflow_definition(key, version, org_id)
            if version is not None
            else repository.latest_published_workflow(key, org_id)
        )
        if record and (record.status == "published" or version is not None):
            return _from_record(record)
    return WORKFLOW_TEMPLATES.get(key, WORKFLOW_TEMPLATES["explainer"])


def list_workflow_templates(repository: "Repository | None" = None, org_id: str = "local") -> list[dict]:
    templates = {key: template for key, template in WORKFLOW_TEMPLATES.items()}
    if repository:
        for record in repository.list_latest_published_workflows(org_id):
            templates[record.key] = _from_record(record)
    return [template.as_dict() for template in templates.values()]


def validate_workflow_input(request: WorkflowTemplateInput) -> None:
    keys = [stage.key for stage in request.stages]
    if len(keys) != len(set(keys)):
        raise ValueError("流程阶段不能重复")
    if keys[0] != Stage.REQUIREMENTS:
        raise ValueError("流程必须从需求定义开始")
    if keys[-1] != Stage.FINAL_REVIEW:
        raise ValueError("流程必须以最终验收结束")
    required = {Stage.STORYBOARD, Stage.ANIMATION_SPEC}
    if not required.issubset(keys):
        raise ValueError("视频流程必须包含分镜脚本和动画规格")
    if keys.index(Stage.STORYBOARD) > keys.index(Stage.ANIMATION_SPEC):
        raise ValueError("分镜脚本必须位于动画规格之前")


def create_workflow_draft(
    repository: "Repository",
    request: WorkflowTemplateInput,
    created_at: str,
    org_id: str = "local",
) -> WorkflowTemplateRecord:
    validate_workflow_input(request)
    if request.key in WORKFLOW_TEMPLATES:
        raise ValueError("内置流程不可覆盖，请使用新的流程标识")
    record = WorkflowTemplateRecord(
        **request.model_dump(),
        org_id=org_id,
        version=repository.next_workflow_version(request.key, org_id),
        status="draft",
        created_at=created_at,
    )
    return repository.create_workflow_definition(record)
