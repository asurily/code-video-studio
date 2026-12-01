from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Protocol

import httpx


class ModelProviderError(RuntimeError):
    pass


class ModelProvider(Protocol):
    @property
    def enabled(self) -> bool: ...

    def status(self) -> dict[str, Any]: ...

    def generate(
        self,
        *,
        stage: str,
        project_context: dict[str, Any],
        fallback: dict[str, Any],
        current: dict[str, Any] | None = None,
        feedback: str | None = None,
    ) -> dict[str, Any]: ...


@dataclass
class LocalFallbackProvider:
    """Safe local provider used when no external model is configured."""

    @property
    def enabled(self) -> bool:
        return False

    def status(self) -> dict[str, Any]:
        return {
            "enabled": False,
            "provider": "local_fallback",
            "model": None,
            "message": "未配置大模型，当前使用确定性生成器；配置 CVS_LLM_* 后启用对话生成。",
        }

    def generate(
        self,
        *,
        stage: str,
        project_context: dict[str, Any],
        fallback: dict[str, Any],
        current: dict[str, Any] | None = None,
        feedback: str | None = None,
    ) -> dict[str, Any]:
        if feedback:
            revised = dict(current or fallback)
            notes = list(revised.get("revision_notes", []))
            notes.append(feedback)
            revised["revision_notes"] = notes
            return revised
        return fallback


@dataclass
class OpenAICompatibleProvider:
    base_url: str
    api_key: str
    model: str
    timeout_seconds: float = 60.0

    @property
    def enabled(self) -> bool:
        return True

    def status(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "provider": "openai_compatible",
            "model": self.model,
            "message": "大模型已连接，阶段生成和对话修订将使用结构化 JSON 输出。",
        }

    def generate(
        self,
        *,
        stage: str,
        project_context: dict[str, Any],
        fallback: dict[str, Any],
        current: dict[str, Any] | None = None,
        feedback: str | None = None,
    ) -> dict[str, Any]:
        task = (
            "根据用户反馈修订当前阶段产物，保留正确内容并完整返回修订后的 JSON。"
            if feedback
            else "生成当前阶段的专业制作产物，完整返回 JSON。"
        )
        prompt = {
            "task": task,
            "stage": stage,
            "project": project_context,
            "reference_shape": fallback,
            "current": current,
            "user_feedback": feedback,
        }
        url = self.base_url.rstrip("/") + "/chat/completions"
        try:
            response = httpx.post(
                url,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model": self.model,
                    "temperature": 0.35,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "你是工业级代码动画制作系统的策划代理。"
                                "只输出有效 JSON，不使用 Markdown；字段结构必须与 reference_shape 兼容。"
                                "所有时长必须可执行，内容必须具体、可视化、可验证。"
                            ),
                        },
                        {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
                    ],
                },
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            result = json.loads(content)
        except (httpx.HTTPError, KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise ModelProviderError(f"大模型调用失败：{exc}") from exc
        if not isinstance(result, dict):
            raise ModelProviderError("大模型返回的产物不是 JSON 对象")
        return result


def provider_from_env() -> ModelProvider:
    base_url = os.environ.get("CVS_LLM_BASE_URL", "").strip()
    api_key = os.environ.get("CVS_LLM_API_KEY", "").strip()
    model = os.environ.get("CVS_LLM_MODEL", "").strip()
    if base_url and api_key and model:
        return OpenAICompatibleProvider(base_url, api_key, model)
    return LocalFallbackProvider()
