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
        if stage == "animation_spec":
            prompt["animation_contract"] = {
                "rules": [
                    "你是动画编译器，将已批准分镜编译为真正可绘制的对象，禁止将分镜 visual 原文放入文字卡片。",
                    "每幕必须有实际图形，文字只作简短标题、图例或公式。总时长等于项目时长。",
                    "只能使用下面定义的字段；不支持任意公式字符串、代码或自然语言绘图命令。",
                    "Pillow 的 move/scale/rotate/transform 不支持连续动画；曲线用 keyframes 做参数动画，reveal 做描线。",
                ],
                "object_types": ["text", "callout", "shape", "arrow", "axes", "function_plot", "bar_chart", "line_chart", "table"],
                "layout": "region: top/center/bottom/left/right；Pillow 可用 box:[x,y,w,h]（0到1的画布比例）覆盖布局。多条曲线放同一 box 才能叠加。避免文字与绘图区重叠。",
                "function_plot": {
                    "function": "sin/cos/linear/square/fourier（square/fourier 仅 Pillow）",
                    "frequency": "数值，默认1", "amplitude": "数值，默认1", "phase": "弧度，默认0",
                    "terms": "fourier 的奇次谐波项数，1到50，例如4代表1/3/5/7次谐波；按4/pi归一化为±1方波",
                    "color": "#RRGGBB", "show_axes": "布尔值，叠加曲线仅第一条画坐标轴",
                    "keyframes": "仅Pillow；[{at:秒,frequency:数值,amplitude:数值,phase:数值,terms:数值}]；按时间线性插值，可连续变形",
                    "reveal": "仅Pillow；{at:秒,duration:秒}；曲线从左向右描绘，带移动端点",
                },
                "shape": "shape:circle/ellipse/triangle/rounded_rectangle；fill/color 为颜色",
                "chart": "values:数值数组；table 使用 rows:二维数组",
                "timeline": "[{at:秒,action:create/write/fade_in/fade_out/highlight/indicate,target:对象id,duration:秒}]",
                "example": {"id": "wave", "type": "function_plot", "function": "fourier", "terms": 1,
                            "box": [.10, .32, .80, .40], "color": "#FFFFFF",
                            "keyframes": [{"at": 0, "terms": 1}, {"at": 8, "terms": 8}],
                            "reveal": {"at": 0, "duration": 2}},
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
