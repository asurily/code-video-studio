from __future__ import annotations

import os
import time
import mimetypes
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.assets import AssetService
from app.auth import AuthManager, Principal, is_allowed, required_permission
from app.domain import AssetLicenseUpdate, ApprovalRequest, InvitationAccept, InvitationCreate, ProjectCreate, RenderAuthorization, RevisionRequest, ServiceTokenCreate, Stage, WorkflowTemplateInput
from app.repository import Repository
from app.renderer import CodeCanvasRenderer
from app.observability import log_access, metrics
from app.services import WorkflowError, WorkflowService, now_iso
from app.tracing import record_error, tracer, tracing_enabled
from app.workflows import create_workflow_draft, list_workflow_templates
from app.storage import storage_from_env


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("CVS_DATA_DIR", BASE_DIR / "data"))
RENDERS_DIR = Path(os.environ.get("CVS_RENDERS_DIR", BASE_DIR / "renders"))
ASSETS_DIR = Path(os.environ.get("CVS_ASSETS_DIR", BASE_DIR / "assets"))
repository = Repository(os.environ.get("CVS_DATABASE_URL", str(DATA_DIR / "studio.db")))
workflow = WorkflowService(repository)
asset_storage = storage_from_env("assets", ASSETS_DIR)
render_storage = storage_from_env("renders", RENDERS_DIR)
renderer = CodeCanvasRenderer(
    repository, RENDERS_DIR, storage=render_storage, asset_storage=asset_storage,
)
asset_service = AssetService(repository, asset_storage)
auth = AuthManager(repository)

app = FastAPI(title="Code Video Studio", version="0.12.0")
app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")


@app.middleware("http")
async def request_security(request: Request, call_next):
    path = request.url.path
    protected = path.startswith(("/api", "/assets/", "/renders/"))
    if not protected or path == "/api/auth/status":
        return await call_next(request)
    authorization = request.headers.get("authorization")
    if not authorization and path.startswith(("/assets/", "/renders/")):
        session_token = request.cookies.get("cvs_session")
        authorization = f"Bearer {session_token}" if session_token else None
    principal = auth.authenticate(authorization)
    if principal is None:
        return JSONResponse(status_code=401, content={"detail": "需要有效的访问令牌"})
    permission = required_permission(path, request.method)
    if not is_allowed(principal, permission):
        return JSONResponse(status_code=403, content={"detail": f"角色 {principal.role} 缺少 {permission} 权限"})
    parts = path.split("/")
    project_id = None
    if len(parts) > 3 and parts[1:3] == ["api", "projects"]:
        project_id = parts[3]
    elif len(parts) > 2 and parts[1] in {"assets", "renders"}:
        project_id = parts[2]
    if project_id:
        project = repository.get_project(project_id)
        if path.startswith(("/assets/", "/renders/")) and project is None:
            return JSONResponse(status_code=404, content={"detail": "项目不存在"})
        if project is not None and project.org_id != principal.org_id:
            return JSONResponse(status_code=404, content={"detail": "项目不存在"})
    request.state.principal = principal
    return await call_next(request)


def current_principal(request: Request) -> Principal:
    return request.state.principal


@app.middleware("http")
async def request_observability(request: Request, call_next):
    request_id = request.headers.get("x-request-id") or str(uuid4())
    request.state.request_id = request_id
    started = time.perf_counter()
    metrics.begin()
    status_code = 500
    with tracer.start_as_current_span(f"HTTP {request.method}") as span:
        span.set_attribute("http.request.method", request.method)
        span.set_attribute("url.path", request.url.path)
        span.set_attribute("request.id", request_id)
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        except Exception as exc:
            record_error(span, exc)
            raise
        finally:
            elapsed = time.perf_counter() - started
            route = request.scope.get("route")
            route_path = getattr(route, "path", request.url.path)
            metrics.finish(request.method, route_path, status_code, elapsed)
            span.set_attribute("http.route", route_path)
            span.set_attribute("http.response.status_code", status_code)
            principal = getattr(request.state, "principal", None)
            if principal:
                span.set_attribute("enduser.id", principal.subject)
                span.set_attribute("tenant.id", principal.org_id)
            log_access(
                event="http.request", request_id=request_id, method=request.method,
                route=route_path, status=status_code, duration_ms=round(elapsed * 1000, 2),
            )
            if "response" in locals():
                response.headers["X-Request-ID"] = request_id


@app.exception_handler(WorkflowError)
async def workflow_error_handler(request: Request, exc: WorkflowError):
    return __import__("fastapi").responses.JSONResponse(
        status_code=409,
        content={"detail": str(exc), "request_id": getattr(request.state, "request_id", None)},
    )


@app.get("/")
def index():
    return FileResponse(BASE_DIR / "app" / "static" / "index.html")


@app.get("/assets/{project_id}/{filename}")
def legacy_asset_content(project_id: str, filename: str):
    try:
        path = asset_storage.materialize_key(f"{project_id}/{Path(filename).name}")
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="素材文件不存在") from exc
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, content_disposition_type="inline")


@app.get("/assets/{project_id}/{asset_id}/{filename:path}")
def asset_content(project_id: str, asset_id: str, filename: str):
    asset = repository.get_asset(project_id, asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="素材不存在")
    try:
        path = asset_storage.materialize_uri(asset.storage_path)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="素材文件不存在") from exc
    return FileResponse(path, media_type=asset.media_type, filename=asset.filename, content_disposition_type="inline")


@app.get("/renders/{project_id}/{slot}/{filename:path}")
def render_content(project_id: str, slot: str, filename: str):
    if slot == "previews":
        key = f"{project_id}/previews/{filename}"
    else:
        job = repository.get_render_job(slot)
        if not job or job.project_id != project_id or filename not in {"final.mp4", "subtitles.vtt"}:
            raise HTTPException(status_code=404, detail="渲染文件不存在")
        key = f"{project_id}/{slot}/{filename}"
    try:
        path = render_storage.materialize_key(key)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="渲染文件不存在") from exc
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, content_disposition_type="inline")


@app.get("/health")
def health():
    return {
        "status": "ok",
        "model": workflow.provider.status(),
        "speech": renderer.speech_provider.status(),
        "renderer": renderer.backend_status(),
        "tracing": {"enabled": tracing_enabled},
        "queue": repository.queue_status(),
        "storage": {"assets": asset_storage.backend, "renders": render_storage.backend},
    }


@app.get("/health/live")
def liveness():
    return {"status": "alive"}


@app.get("/health/ready")
def readiness():
    try:
        repository.list_projects()
        queue = repository.queue_status()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"数据库未就绪：{exc}") from exc
    return {"status": "ready", "database": "ok", "workers": queue["online_worker_count"]}


@app.get("/metrics", response_class=PlainTextResponse)
def prometheus_metrics():
    return metrics.render_prometheus(repository.queue_status())


@app.get("/api/workflow-templates")
def workflow_templates(request: Request):
    return list_workflow_templates(repository, current_principal(request).org_id)


@app.get("/api/auth/status")
def auth_status():
    return auth.status()


@app.post("/api/auth/session")
def auth_session(request: Request):
    authorization = request.headers.get("authorization", "")
    token = authorization[7:].strip() if authorization.startswith("Bearer ") else ""
    principal = current_principal(request)
    if not principal.subject.startswith("service:"):
        repository.upsert_member(
            principal.org_id, principal.subject, principal.email or principal.subject,
            principal.role.value, now_iso(),
        )
    response = JSONResponse({
        "authenticated": True,
        "subject": principal.subject,
        "org_id": principal.org_id,
        "role": principal.role,
        "email": principal.email,
    })
    if auth.mode in {"token", "oidc"}:
        response.set_cookie(
            "cvs_session", token, httponly=True, samesite="strict",
            secure=os.environ.get("CVS_COOKIE_SECURE") == "1", max_age=8 * 60 * 60,
        )
    return response


@app.get("/api/admin/members")
def admin_members(request: Request):
    return repository.list_members(current_principal(request).org_id)


@app.get("/api/admin/invitations")
def admin_invitations(request: Request):
    return repository.list_invitations(current_principal(request).org_id)


@app.post("/api/admin/invitations", status_code=201)
def create_invitation(input: InvitationCreate, request: Request):
    principal = current_principal(request)
    created = datetime.now(UTC)
    invitation_id = str(uuid4())
    raw_token = "cvi_" + secrets.token_urlsafe(32)
    record = repository.create_invitation({
        "id": invitation_id,
        "org_id": principal.org_id,
        "email": input.email.casefold(),
        "role": input.role,
        "token_hash": hashlib.sha256(raw_token.encode()).hexdigest(),
        "created_by": principal.subject,
        "created_at": created.isoformat(),
        "expires_at": (created + timedelta(hours=input.expires_hours)).isoformat(),
    })
    repository.audit(f"org:{principal.org_id}", "identity.invitation_created", {
        "invitation_id": invitation_id, "email": input.email.casefold(), "role": input.role,
        "actor": principal.subject,
    }, created.isoformat())
    return {**record, "token": raw_token}


@app.post("/api/invitations/accept")
def accept_invitation(input: InvitationAccept, request: Request):
    principal = current_principal(request)
    if not principal.email:
        raise HTTPException(status_code=409, detail="身份令牌缺少 email 声明，无法核对邀请")
    accepted_at = now_iso()
    member = repository.accept_invitation(
        hashlib.sha256(input.token.encode()).hexdigest(),
        principal.subject,
        principal.email,
        accepted_at,
    )
    if not member:
        raise HTTPException(status_code=409, detail="邀请无效、已过期、已使用或邮箱不匹配")
    repository.audit(f"org:{member['org_id']}", "identity.invitation_accepted", {
        "subject": principal.subject, "email": principal.email,
    }, accepted_at)
    return member


@app.get("/api/admin/service-tokens")
def admin_service_tokens(request: Request):
    return repository.list_service_tokens(current_principal(request).org_id)


@app.post("/api/admin/service-tokens", status_code=201)
def create_service_token(input: ServiceTokenCreate, request: Request):
    principal = current_principal(request)
    created = datetime.now(UTC)
    token_id = str(uuid4())
    raw_token = "cvs_" + secrets.token_urlsafe(40)
    record = repository.create_service_token({
        "id": token_id,
        "org_id": principal.org_id,
        "name": input.name,
        "subject": f"service:{token_id}",
        "role": input.role,
        "token_hash": hashlib.sha256(raw_token.encode()).hexdigest(),
        "created_by": principal.subject,
        "created_at": created.isoformat(),
        "expires_at": (created + timedelta(days=input.expires_days)).isoformat(),
    })
    repository.audit(f"org:{principal.org_id}", "identity.service_token_created", {
        "token_id": token_id, "name": input.name, "role": input.role,
        "actor": principal.subject,
    }, created.isoformat())
    return {**record, "token": raw_token}


@app.delete("/api/admin/service-tokens/{token_id}", status_code=204)
def revoke_service_token(token_id: str, request: Request):
    principal = current_principal(request)
    revoked_at = now_iso()
    if not repository.revoke_service_token(principal.org_id, token_id, revoked_at):
        raise HTTPException(status_code=404, detail="服务令牌不存在或已撤销")
    repository.audit(f"org:{principal.org_id}", "identity.service_token_revoked", {
        "token_id": token_id, "actor": principal.subject,
    }, revoked_at)


@app.post("/api/workflow-templates/drafts", status_code=201)
def create_workflow_template_draft(request: WorkflowTemplateInput, http_request: Request):
    try:
        return create_workflow_draft(
            repository, request, now_iso(), current_principal(http_request).org_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/workflow-templates/{key}/versions")
def workflow_template_versions(key: str, request: Request):
    return repository.list_workflow_versions(key, current_principal(request).org_id)


@app.post("/api/workflow-templates/{key}/versions/{version}/publish")
def publish_workflow_template(key: str, version: int, request: Request):
    org_id = current_principal(request).org_id
    definition = repository.get_workflow_definition(key, version, org_id)
    if not definition:
        raise HTTPException(status_code=404, detail="流程版本不存在")
    published = repository.publish_workflow_definition(key, version, now_iso(), org_id)
    if not published or published.status != "published":
        raise HTTPException(status_code=409, detail="流程版本不能发布")
    return published


@app.get("/api/model/status")
def model_status():
    return workflow.provider.status()


@app.get("/api/speech/status")
def speech_status():
    return renderer.speech_provider.status()


@app.get("/api/render-backends")
def render_backends():
    return renderer.backend_status()


@app.post("/api/projects", status_code=201)
def create_project(request: ProjectCreate, http_request: Request):
    return workflow.create_project(request, current_principal(http_request).org_id)


@app.get("/api/projects")
def list_projects(request: Request):
    return repository.list_projects(current_principal(request).org_id)


@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    try:
        return workflow.get_project_bundle(project_id)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/projects/{project_id}/assets")
def list_assets(project_id: str):
    if not repository.get_project(project_id):
        raise HTTPException(status_code=404, detail="项目不存在")
    return repository.list_assets(project_id)


@app.post("/api/projects/{project_id}/assets", status_code=201)
async def upload_asset(
    request: Request,
    project_id: str,
    file: UploadFile = File(...),
    license_type: str = Form("owned"),
    source_url: str | None = Form(None),
    attribution: str | None = Form(None),
    actor: str = Form("user"),
):
    actor = current_principal(request).subject
    return await asset_service.upload(
        project_id, file, license_type, source_url, attribution, actor,
    )


@app.patch("/api/projects/{project_id}/assets/{asset_id}")
def update_asset_license(project_id: str, asset_id: str, request: AssetLicenseUpdate):
    asset = repository.update_asset_license(
        project_id, asset_id, request.license_type, request.source_url, request.attribution,
    )
    if not asset:
        raise HTTPException(status_code=404, detail="素材不存在")
    repository.audit(project_id, "asset.license_updated", {
        "asset_id": asset_id,
        "license_type": request.license_type,
    }, now_iso())
    return asset


@app.post("/api/projects/{project_id}/stages/{stage}/generate")
def generate_stage(project_id: str, stage: Stage):
    return workflow.generate_stage(project_id, stage)


@app.post("/api/projects/{project_id}/stages/{stage}/approve")
def approve_stage(project_id: str, stage: Stage, request: ApprovalRequest, http_request: Request):
    return workflow.approve(
        project_id, stage, request.artifact_hash, current_principal(http_request).subject, request.comment,
    )


@app.post("/api/projects/{project_id}/stages/{stage}/revise")
def revise_stage(project_id: str, stage: Stage, request: RevisionRequest, http_request: Request):
    return workflow.revise_stage(
        project_id, stage, request.feedback, current_principal(http_request).subject,
    )


@app.get("/api/projects/{project_id}/stages/{stage}/versions")
def stage_versions(project_id: str, stage: Stage):
    if not repository.get_project(project_id):
        raise HTTPException(status_code=404, detail="项目不存在")
    return repository.list_artifact_versions(project_id, stage)


@app.get("/api/projects/{project_id}/stages/{stage}/messages")
def stage_messages(project_id: str, stage: Stage):
    if not repository.get_project(project_id):
        raise HTTPException(status_code=404, detail="项目不存在")
    return repository.list_messages(project_id, stage)


@app.post("/api/projects/{project_id}/prepare-all")
def prepare_all(project_id: str):
    return workflow.prepare_all(project_id)


@app.get("/api/projects/{project_id}/validation")
def validation(project_id: str):
    return workflow.validation_report(project_id)


@app.post("/api/projects/{project_id}/preview")
def generate_preview(project_id: str):
    return renderer.create_previews(project_id)


@app.post("/api/projects/{project_id}/render/authorize")
def authorize_render(project_id: str, request: RenderAuthorization, http_request: Request):
    return workflow.authorize_render(
        project_id,
        request.checklist_hash,
        request.animation_spec_hash,
        current_principal(http_request).subject,
        request.acknowledge_warnings,
    )


@app.post("/api/projects/{project_id}/render/start", status_code=202)
def start_render(project_id: str):
    return renderer.create_job(project_id)


@app.post("/api/projects/{project_id}/render/cancel")
def cancel_render(project_id: str):
    return renderer.cancel_job(project_id)


@app.post("/api/projects/{project_id}/render/retry", status_code=202)
def retry_render(project_id: str):
    return renderer.retry_job(project_id)


@app.get("/api/render-queue")
def render_queue_status():
    return repository.queue_status()


@app.get("/api/projects/{project_id}/render")
def render_status(project_id: str):
    project = repository.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    return repository.latest_render_job(project_id)
