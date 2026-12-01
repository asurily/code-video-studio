from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from enum import StrEnum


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


PERMISSIONS = {
    Role.VIEWER: {"read"},
    Role.EDITOR: {"read", "write"},
    Role.REVIEWER: {"read", "write", "approve"},
    Role.OWNER: {"read", "write", "approve", "admin"},
}


class AuthManager:
    def __init__(self) -> None:
        self.mode = os.environ.get("CVS_AUTH_MODE", "disabled").strip().lower()
        if self.mode not in {"disabled", "token"}:
            raise RuntimeError("CVS_AUTH_MODE 只能是 disabled 或 token")
        self._tokens = self._load_tokens() if self.mode == "token" else {}
        if self.mode == "token" and not self._tokens:
            raise RuntimeError("令牌模式需要配置 CVS_AUTH_TOKENS")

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
        digest = self._digest(authorization[7:].strip())
        for expected, principal in self._tokens.items():
            if hmac.compare_digest(digest, expected):
                return principal
        return None

    def status(self) -> dict:
        return {"mode": self.mode, "authentication_required": self.mode == "token"}


def required_permission(path: str, method: str) -> str:
    if path == "/api/auth/session":
        return "read"
    if method in {"GET", "HEAD", "OPTIONS"}:
        return "read"
    if path.startswith("/api/workflow-templates"):
        return "admin"
    if path.endswith("/approve") or path.endswith("/render/authorize"):
        return "approve"
    return "write"


def is_allowed(principal: Principal, permission: str) -> bool:
    return permission in PERMISSIONS[principal.role]
