from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class ApprovalMode(StrEnum):
    STEP_BY_STEP = "step_by_step"
    KEY_GATES = "key_gates"
    AUTO_PREP = "auto_prep"


class Stage(StrEnum):
    REQUIREMENTS = "requirements"
    OUTLINE = "outline"
    STORYBOARD = "storyboard"
    PRODUCTION_PLAN = "production_plan"
    ANIMATION_SPEC = "animation_spec"
    FINAL_REVIEW = "final_review"


STAGE_ORDER = list(Stage)


class ProjectStatus(StrEnum):
    DRAFT = "draft"
    PREPARING = "preparing"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    FINAL_REVIEW_READY = "final_review_ready"
    RENDER_AUTHORIZED = "render_authorized"
    RENDERING = "rendering"
    DELIVERY_READY = "delivery_ready"
    COMPLETED = "completed"


class RenderStatus(StrEnum):
    QUEUED = "queued"
    RENDERING = "rendering"
    COMPLETED = "completed"
    FAILED = "failed"


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    topic: str = Field(min_length=1, max_length=500)
    audience: str = Field(default="普通学习者", max_length=120)
    duration_seconds: int = Field(default=60, ge=15, le=600)
    visual_style: str = Field(default="简洁的深色信息图动画", max_length=200)
    approval_mode: ApprovalMode = ApprovalMode.STEP_BY_STEP


class Project(BaseModel):
    id: str
    title: str
    topic: str
    audience: str
    duration_seconds: int
    visual_style: str
    approval_mode: ApprovalMode
    status: ProjectStatus
    created_at: str
    updated_at: str


class Artifact(BaseModel):
    id: str
    project_id: str
    stage: Stage
    version: int
    content: dict[str, Any]
    content_hash: str
    created_at: str
    approved: bool = False
    approval_actor: str | None = None
    approval_comment: str | None = None


class ApprovalRequest(BaseModel):
    artifact_hash: str
    actor: str = Field(default="user", max_length=80)
    comment: str = Field(default="", max_length=500)


class RenderAuthorization(BaseModel):
    checklist_hash: str
    animation_spec_hash: str
    actor: str = Field(default="user", max_length=80)
    acknowledge_warnings: bool = False


class ValidationIssue(BaseModel):
    level: str
    code: str
    message: str
    path: str | None = None


class ValidationReport(BaseModel):
    valid: bool
    issues: list[ValidationIssue]
    stats: dict[str, Any]


class RenderJob(BaseModel):
    id: str
    project_id: str
    status: RenderStatus
    progress: int = 0
    message: str = ""
    output_path: str | None = None
    output_url: str | None = None
    error: str | None = None
    created_at: str
    updated_at: str
