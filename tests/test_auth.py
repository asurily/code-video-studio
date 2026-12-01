import json
import importlib
import hashlib
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
import time

import jwt

from app.auth import AuthManager, Role, is_allowed, required_permission
from app.domain import ProjectCreate
from app.repository import Repository
from app.services import WorkflowService


def test_token_authentication_and_role_permissions(monkeypatch):
    monkeypatch.setenv("CVS_AUTH_MODE", "token")
    monkeypatch.setenv("CVS_AUTH_TOKENS", json.dumps({
        "review-token": {"subject": "reviewer-1", "org_id": "org-a", "role": "reviewer"},
    }))
    auth = AuthManager()

    principal = auth.authenticate("Bearer review-token")

    assert principal is not None
    assert principal.org_id == "org-a"
    assert principal.role == Role.REVIEWER
    assert is_allowed(principal, "approve") is True
    assert is_allowed(principal, "admin") is False
    assert auth.authenticate("Bearer wrong-token") is None


def test_oidc_authentication_and_claim_mapping(monkeypatch):
    now = int(time.time())
    monkeypatch.setenv("CVS_AUTH_MODE", "oidc")
    monkeypatch.setenv("CVS_OIDC_ISSUER", "https://identity.example.com")
    monkeypatch.setenv("CVS_OIDC_AUDIENCE", "code-video-studio")
    monkeypatch.setenv("CVS_OIDC_SHARED_SECRET", "test-secret-with-sufficient-length")
    monkeypatch.setenv("CVS_OIDC_ALGORITHMS", "HS256")
    token = jwt.encode({
        "iss": "https://identity.example.com",
        "aud": "code-video-studio",
        "sub": "user-42",
        "org_id": "studio-a",
        "role": "reviewer",
        "iat": now,
        "exp": now + 300,
    }, "test-secret-with-sufficient-length", algorithm="HS256")

    auth = AuthManager()
    principal = auth.authenticate(f"Bearer {token}")

    assert principal is not None
    assert principal.subject == "user-42"
    assert principal.org_id == "studio-a"
    assert principal.role == Role.REVIEWER
    assert auth.status()["authentication_required"] is True
    assert auth.authenticate("Bearer invalid") is None


def test_oidc_rejects_missing_tenant_or_invalid_role(monkeypatch):
    now = int(time.time())
    monkeypatch.setenv("CVS_AUTH_MODE", "oidc")
    monkeypatch.setenv("CVS_OIDC_ISSUER", "https://identity.example.com")
    monkeypatch.setenv("CVS_OIDC_AUDIENCE", "code-video-studio")
    monkeypatch.setenv("CVS_OIDC_SHARED_SECRET", "test-secret-with-sufficient-length")
    monkeypatch.setenv("CVS_OIDC_ALGORITHMS", "HS256")
    token = jwt.encode({
        "iss": "https://identity.example.com", "aud": "code-video-studio",
        "sub": "user-42", "role": "superuser", "iat": now, "exp": now + 300,
    }, "test-secret-with-sufficient-length", algorithm="HS256")

    assert AuthManager().authenticate(f"Bearer {token}") is None


def test_permission_mapping_protects_approval_and_template_publish():
    assert required_permission("/api/projects/p1/stages/storyboard/approve", "POST") == "approve"
    assert required_permission("/api/projects/p1/stages/storyboard/revise", "POST") == "write"
    assert required_permission("/api/workflow-templates/course/versions/1/publish", "POST") == "admin"
    assert required_permission("/api/projects/p1", "GET") == "read"
    assert required_permission("/api/admin/members", "GET") == "admin"
    assert required_permission("/api/invitations/accept", "POST") == "read"


def test_project_repository_isolates_organization_lists(tmp_path):
    repository = Repository(tmp_path / "orgs.db")
    service = WorkflowService(repository)
    first = service.create_project(ProjectCreate(title="组织 A", topic="A"), org_id="org-a")
    second = service.create_project(ProjectCreate(title="组织 B", topic="B"), org_id="org-b")

    assert [item.id for item in repository.list_projects("org-a")] == [first.id]
    assert [item.id for item in repository.list_projects("org-b")] == [second.id]
    assert {item.id for item in repository.list_projects()} == {first.id, second.id}


def test_token_mode_enforces_api_roles_and_tenant_scope(monkeypatch, tmp_path):
    monkeypatch.setenv("CVS_AUTH_MODE", "token")
    monkeypatch.setenv("CVS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CVS_RENDERS_DIR", str(tmp_path / "renders"))
    monkeypatch.setenv("CVS_ASSETS_DIR", str(tmp_path / "assets"))
    monkeypatch.setenv("CVS_AUTH_TOKENS", json.dumps({
        "viewer-a": {"subject": "viewer-a", "org_id": "org-a", "role": "viewer"},
        "editor-a": {"subject": "editor-a", "org_id": "org-a", "role": "editor"},
        "owner-a": {"subject": "owner-a", "org_id": "org-a", "role": "owner"},
        "owner-b": {"subject": "owner-b", "org_id": "org-b", "role": "owner"},
    }))
    import app.main as main_module
    main_module = importlib.reload(main_module)
    client = TestClient(main_module.app)

    assert client.get("/api/projects").status_code == 401
    assert client.post(
        "/api/projects", headers={"Authorization": "Bearer viewer-a"},
        json={"title": "无权限项目", "topic": "不能创建"},
    ).status_code == 403
    created = client.post(
        "/api/projects", headers={"Authorization": "Bearer editor-a"},
        json={"title": "组织 A 项目", "topic": "租户隔离"},
    )
    assert created.status_code == 201
    project_id = created.json()["id"]

    visible = client.get("/api/projects", headers={"Authorization": "Bearer viewer-a"})
    hidden = client.get("/api/projects", headers={"Authorization": "Bearer owner-b"})
    cross_tenant = client.get(
        f"/api/projects/{project_id}", headers={"Authorization": "Bearer owner-b"},
    )

    assert [item["id"] for item in visible.json()] == [project_id]
    assert hidden.json() == []
    assert cross_tenant.status_code == 404

    media_dir = tmp_path / "assets" / project_id
    media_dir.mkdir(parents=True)
    (media_dir / "preview.txt").write_text("tenant-a-media", encoding="utf-8")
    session = client.post("/api/auth/session", headers={"Authorization": "Bearer viewer-a"})
    assert session.status_code == 200
    members = client.get(
        "/api/admin/members", headers={"Authorization": "Bearer owner-a"},
    )
    assert members.status_code == 200
    assert members.json()[0]["subject"] == "viewer-a"
    assert client.get(f"/assets/{project_id}/preview.txt").text == "tenant-a-media"
    assert client.get(
        f"/assets/{project_id}/preview.txt", headers={"Authorization": "Bearer owner-b"},
    ).status_code == 404

    stages = [
        {"key": "requirements", "title": "需求", "approval_gate": True},
        {"key": "storyboard", "title": "分镜", "approval_gate": True},
        {"key": "animation_spec", "title": "规格", "approval_gate": True},
        {"key": "final_review", "title": "验收", "approval_gate": True},
    ]
    draft_a = client.post(
        "/api/workflow-templates/drafts", headers={"Authorization": "Bearer owner-a"},
        json={"key": "shared_flow", "name": "组织 A 流程", "stages": stages},
    )
    draft_b = client.post(
        "/api/workflow-templates/drafts", headers={"Authorization": "Bearer owner-b"},
        json={"key": "shared_flow", "name": "组织 B 流程", "stages": stages},
    )
    assert draft_a.status_code == 201 and draft_b.status_code == 201
    assert draft_a.json()["version"] == draft_b.json()["version"] == 1
    for token in ("owner-a", "owner-b"):
        response = client.post(
            "/api/workflow-templates/shared_flow/versions/1/publish",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
    templates_a = client.get(
        "/api/workflow-templates", headers={"Authorization": "Bearer owner-a"},
    ).json()
    templates_b = client.get(
        "/api/workflow-templates", headers={"Authorization": "Bearer owner-b"},
    ).json()
    assert next(item for item in templates_a if item["key"] == "shared_flow")["name"] == "组织 A 流程"
    assert next(item for item in templates_b if item["key"] == "shared_flow")["name"] == "组织 B 流程"

    created_token = client.post(
        "/api/admin/service-tokens",
        headers={"Authorization": "Bearer owner-a"},
        json={"name": "automation", "role": "viewer", "expires_days": 30},
    )
    assert created_token.status_code == 201
    token_payload = created_token.json()
    raw_token = token_payload["token"]
    assert raw_token.startswith("cvs_")
    assert "token_hash" not in token_payload
    assert client.get(
        "/api/projects", headers={"Authorization": f"Bearer {raw_token}"},
    ).status_code == 200
    assert client.post(
        "/api/projects", headers={"Authorization": f"Bearer {raw_token}"},
        json={"title": "拒绝", "topic": "只读服务令牌"},
    ).status_code == 403
    revoked = client.delete(
        f"/api/admin/service-tokens/{token_payload['id']}",
        headers={"Authorization": "Bearer owner-a"},
    )
    assert revoked.status_code == 204
    assert client.get(
        "/api/projects", headers={"Authorization": f"Bearer {raw_token}"},
    ).status_code == 401


def test_invitation_acceptance_requires_matching_email_and_is_single_use(tmp_path):
    repository = Repository(tmp_path / "identity.db")
    now = datetime.now(UTC)
    raw_token = "cvi_test-token-with-enough-entropy"
    repository.create_invitation({
        "id": "invite-1", "org_id": "org-a", "email": "member@example.com",
        "role": "editor", "token_hash": hashlib.sha256(raw_token.encode()).hexdigest(),
        "created_by": "owner-a", "created_at": now.isoformat(),
        "expires_at": (now + timedelta(hours=24)).isoformat(),
    })

    mismatch = repository.accept_invitation(
        hashlib.sha256(raw_token.encode()).hexdigest(), "user-1", "other@example.com", now.isoformat(),
    )
    accepted = repository.accept_invitation(
        hashlib.sha256(raw_token.encode()).hexdigest(), "user-1", "member@example.com", now.isoformat(),
    )
    replay = repository.accept_invitation(
        hashlib.sha256(raw_token.encode()).hexdigest(), "user-2", "member@example.com", now.isoformat(),
    )

    assert mismatch is None
    assert accepted is not None
    assert accepted["org_id"] == "org-a"
    assert accepted["role"] == "editor"
    assert replay is None
    assert repository.list_members("org-a")[0]["subject"] == "user-1"
