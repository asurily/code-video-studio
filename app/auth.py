from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING

import jwt
from jwt import PyJWKClient

if TYPE_CHECKING:
    from app.repository import Repository


class Role(StrEnum):
    VIEWER = "viewer"
    EDITOR = "editor"
    REVIEWER = "reviewer"
    OWNER = "owner"


@dataclass(frozen=True)
class Principal:
    subject: str
    org_id: str
    role: Role
    email: str | None = None


PERMISSIONS = {
    Role.VIEWER: {"read"},
    Role.EDITOR: {"read", "write"},
    Role.REVIEWER: {"read", "write", "approve"},
    Role.OWNER: {"read", "write", "approve", "admin"},
}


class AuthManager:
    def __init__(self, repository: Repository | None = None) -> None:
        self.repository = repository
        self.mode = os.environ.get("CVS_AUTH_MODE", "disabled").strip().lower()
        if self.mode not in {"disabled", "token", "oidc"}:
            raise RuntimeError("CVS_AUTH_MODE 只能是 disabled、token 或 oidc")
        self._tokens = self._load_tokens() if self.mode == "token" else {}
        if self.mode == "token" and not self._tokens:
            raise RuntimeError("令牌模式需要配置 CVS_AUTH_TOKENS")
        self.oidc_issuer = os.environ.get("CVS_OIDC_ISSUER", "").rstrip("/")
        self.oidc_audience = os.environ.get("CVS_OIDC_AUDIENCE", "")
        self.oidc_jwks_url = os.environ.get("CVS_OIDC_JWKS_URL", "")
        self.oidc_shared_secret = os.environ.get("CVS_OIDC_SHARED_SECRET", "")
        self.oidc_algorithms = [
            value.strip() for value in os.environ.get("CVS_OIDC_ALGORITHMS", "RS256").split(",")
            if value.strip()
        ]
        self.oidc_org_claim = os.environ.get("CVS_OIDC_ORG_CLAIM", "org_id")
        self.oidc_role_claim = os.environ.get("CVS_OIDC_ROLE_CLAIM", "role")
        self.oidc_email_claim = os.environ.get("CVS_OIDC_EMAIL_CLAIM", "email")
        self._jwks_client = PyJWKClient(self.oidc_jwks_url) if self.oidc_jwks_url else None
        if self.mode == "oidc":
            if not self.oidc_issuer or not self.oidc_audience:
                raise RuntimeError("OIDC 模式需要配置 CVS_OIDC_ISSUER 与 CVS_OIDC_AUDIENCE")
            if not self._jwks_client and not self.oidc_shared_secret:
                raise RuntimeError("OIDC 模式需要配置 CVS_OIDC_JWKS_URL")

    def _load_tokens(self) -> dict[str, Principal]:
        raw = os.environ.get("CVS_AUTH_TOKENS", "{}")
        try:
            configured = json.loads(raw)
            return {
                self._digest(token): Principal(
                    subject=value["subject"], org_id=value["org_id"], role=Role(value["role"]),
                )
                for token, value in configured.items()
            }
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("CVS_AUTH_TOKENS 必须是有效的令牌映射 JSON") from exc

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def authenticate(self, authorization: str | None) -> Principal | None:
        if self.mode == "disabled":
            return Principal("local-user", "local", Role.OWNER)
        if not authorization or not authorization.startswith("Bearer "):
            return None
        token = authorization[7:].strip()
        digest = self._digest(token)
        if self.mode == "token":
            for expected, principal in self._tokens.items():
                if hmac.compare_digest(digest, expected):
                    return principal
        if self.repository:
            record = self.repository.authenticate_service_token(
                digest, datetime.now(UTC).isoformat(),
            )
            if record:
                return Principal(
                    subject=record["subject"], org_id=record["org_id"], role=Role(record["role"]),
                )
        if self.mode == "token":
            return None
        return self._authenticate_oidc(token)

    def _authenticate_oidc(self, token: str) -> Principal | None:
        try:
            key = self.oidc_shared_secret
            if self._jwks_client:
                key = self._jwks_client.get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token,
                key,
                algorithms=self.oidc_algorithms,
                audience=self.oidc_audience,
                issuer=self.oidc_issuer,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
            org_id = claims.get(self.oidc_org_claim)
            role = claims.get(self.oidc_role_claim)
            if not isinstance(org_id, str) or not org_id or not isinstance(role, str):
                return None
            email = claims.get(self.oidc_email_claim)
            return Principal(
                subject=str(claims["sub"]), org_id=org_id, role=Role(role),
                email=email if isinstance(email, str) else None,
            )
        except (jwt.PyJWTError, ValueError, TypeError):
            return None

    def status(self) -> dict:
        result = {"mode": self.mode, "authentication_required": self.mode != "disabled"}
        if self.mode == "oidc":
            result.update({"issuer": self.oidc_issuer, "audience": self.oidc_audience})
        return result


def required_permission(path: str, method: str) -> str:
    if path == "/api/auth/session":
        return "read"
    if path == "/api/invitations/accept":
        return "read"
    if method in {"GET", "HEAD", "OPTIONS"}:
        if path.startswith("/api/admin"):
            return "admin"
        return "read"
    if path.startswith("/api/admin"):
        return "admin"
    if path.startswith("/api/workflow-templates"):
        return "admin"
    if path.endswith("/approve") or path.endswith("/render/authorize"):
        return "approve"
    return "write"


def is_allowed(principal: Principal, permission: str) -> bool:
    return permission in PERMISSIONS[principal.role]
