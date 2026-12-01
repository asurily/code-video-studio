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
    CANCEL_REQUESTED = "cancel_requested"
    CANCELED = "canceled"
    COMPLETED = "completed"
    FAILED = "failed"


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    topic: str = Field(min_length=1, max_length=500)
    audience: str = Field(default="普通学习者", max_length=120)
    duration_seconds: int = Field(default=60, ge=15, le=600)
    visual_style: str = Field(default="简洁的深色信息图动画", max_length=200)
    approval_mode: ApprovalMode = ApprovalMode.STEP_BY_STEP
    workflow_template: str = Field(default="explainer", max_length=80)
    render_backend: str = Field(default="pillow", pattern="^(pillow|manim)$")


class Project(BaseModel):
    id: str
    org_id: str = "local"
    title: str
    topic: str
    audience: str
    duration_seconds: int
    visual_style: str
    approval_mode: ApprovalMode
    workflow_template: str = "explainer"
    workflow_version: int = 1
    render_backend: str = "pillow"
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
    stale: bool = False
    generator: str = "local_fallback"
    model: str | None = None
    prompt_version: str = "stage-json-v1"
    approval_actor: str | None = None
    approval_comment: str | None = None


class ApprovalRequest(BaseModel):
    artifact_hash: str
    actor: str = Field(default="user", max_length=80)
    comment: str = Field(default="", max_length=500)


class RevisionRequest(BaseModel):
    feedback: str = Field(min_length=2, max_length=4000)
    actor: str = Field(default="user", max_length=80)


class ConversationMessage(BaseModel):
    id: str
    project_id: str
    stage: Stage
    role: str
    content: str
    artifact_version: int | None = None
    created_at: str


class Asset(BaseModel):
    id: str
    project_id: str
    filename: str
    storage_path: str
    url: str
    media_type: str
    size_bytes: int
    checksum: str
    license_type: str
    source_url: str | None = None
    attribution: str | None = None
    created_by: str = "user"
    created_at: str


class AssetLicenseUpdate(BaseModel):
    license_type: str = Field(pattern="^(owned|licensed|public_domain|cc0|cc_by|unknown)$")
    source_url: str | None = Field(default=None, max_length=1000)
    attribution: str | None = Field(default=None, max_length=500)


class InvitationCreate(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    role: str = Field(pattern="^(viewer|editor|reviewer|owner)$")
    expires_hours: int = Field(default=72, ge=1, le=720)


class InvitationAccept(BaseModel):
    token: str = Field(min_length=20, max_length=500)


class ServiceTokenCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    role: str = Field(pattern="^(viewer|editor|reviewer|owner)$")
    expires_days: int = Field(default=90, ge=1, le=365)


class WorkflowStageInput(BaseModel):
    key: Stage
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    approval_gate: bool = True


class WorkflowTemplateInput(BaseModel):
    key: str = Field(pattern="^[a-z][a-z0-9_]{2,39}$")
    name: str = Field(min_length=2, max_length=80)
    description: str = Field(default="", max_length=500)
    stages: list[WorkflowStageInput] = Field(min_length=2, max_length=6)


class WorkflowTemplateRecord(BaseModel):
    org_id: str = "local"
    key: str
    version: int
    name: str
    description: str
    stages: list[WorkflowStageInput]
    status: str = Field(pattern="^(draft|published)$")
    created_at: str
    published_at: str | None = None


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
    subtitle_url: str | None = None
    has_audio: bool = False
    error: str | None = None
    attempt: int = 0
    max_attempts: int = 3
    worker_id: str | None = None
    cancel_requested: bool = False
    started_at: str | None = None
    finished_at: str | None = None
    created_at: str
    updated_at: str
    traceparent: str | None = None
