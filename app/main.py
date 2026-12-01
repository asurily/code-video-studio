from __future__ import annotations

import os
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.domain import ApprovalRequest, ProjectCreate, RenderAuthorization, Stage
from app.repository import Repository
from app.renderer import CodeCanvasRenderer
from app.services import WorkflowError, WorkflowService


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("CVS_DATA_DIR", BASE_DIR / "data"))
RENDERS_DIR = Path(os.environ.get("CVS_RENDERS_DIR", BASE_DIR / "renders"))
repository = Repository(DATA_DIR / "studio.db")
workflow = WorkflowService(repository)
renderer = CodeCanvasRenderer(repository, RENDERS_DIR)

app = FastAPI(title="Code Video Studio", version="0.1.0")
app.mount("/static", StaticFiles(directory=BASE_DIR / "app" / "static"), name="static")
app.mount("/renders", StaticFiles(directory=RENDERS_DIR), name="renders")


@app.exception_handler(WorkflowError)
async def workflow_error_handler(_, exc: WorkflowError):
    return __import__("fastapi").responses.JSONResponse(status_code=409, content={"detail": str(exc)})


@app.get("/")
def index():
    return FileResponse(BASE_DIR / "app" / "static" / "index.html")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/projects", status_code=201)
def create_project(request: ProjectCreate):
    return workflow.create_project(request)


@app.get("/api/projects")
def list_projects():
    return repository.list_projects()


@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    try:
        return workflow.get_project_bundle(project_id)
    except WorkflowError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/projects/{project_id}/stages/{stage}/generate")
def generate_stage(project_id: str, stage: Stage):
    return workflow.generate_stage(project_id, stage)


@app.post("/api/projects/{project_id}/stages/{stage}/approve")
def approve_stage(project_id: str, stage: Stage, request: ApprovalRequest):
    return workflow.approve(project_id, stage, request.artifact_hash, request.actor, request.comment)


@app.post("/api/projects/{project_id}/prepare-all")
def prepare_all(project_id: str):
    return workflow.prepare_all(project_id)


@app.get("/api/projects/{project_id}/validation")
def validation(project_id: str):
    return workflow.validation_report(project_id)


@app.post("/api/projects/{project_id}/render/authorize")
def authorize_render(project_id: str, request: RenderAuthorization):
    return workflow.authorize_render(
        project_id,
        request.checklist_hash,
        request.animation_spec_hash,
        request.actor,
        request.acknowledge_warnings,
    )


@app.post("/api/projects/{project_id}/render/start", status_code=202)
def start_render(project_id: str, background_tasks: BackgroundTasks):
    job = renderer.create_job(project_id)
    if job.status.value == "queued":
        background_tasks.add_task(renderer.run_job, job.id)
    return job


@app.get("/api/projects/{project_id}/render")
def render_status(project_id: str):
    project = repository.get_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    return repository.latest_render_job(project_id)
