from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import httpx


class SpeechProviderError(RuntimeError):
    pass


class SpeechProvider(Protocol):
    @property
    def enabled(self) -> bool: ...

    def status(self) -> dict[str, Any]: ...

    def synthesize(self, text: str, output_path: Path) -> None: ...


@dataclass
class DisabledSpeechProvider:
    @property
    def enabled(self) -> bool:
        return False

    def status(self) -> dict[str, Any]:
        return {"enabled": False, "provider": "disabled", "model": None, "voice": None}

    def synthesize(self, text: str, output_path: Path) -> None:
        raise SpeechProviderError("未配置语音合成服务")


@dataclass
class OpenAICompatibleSpeechProvider:
    base_url: str
    api_key: str
    model: str
    voice: str = "alloy"
    timeout_seconds: float = 120.0

    @property
    def enabled(self) -> bool:
        return True

    def status(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "provider": "openai_compatible_speech",
            "model": self.model,
            "voice": self.voice,
        }

    def synthesize(self, text: str, output_path: Path) -> None:
        try:
            response = httpx.post(
                self.base_url.rstrip("/") + "/audio/speech",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model": self.model,
                    "voice": self.voice,
                    "input": text,
                    "response_format": "mp3",
                },
                timeout=self.timeout_seconds,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise SpeechProviderError(f"语音合成失败：{exc}") from exc
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(response.content)


def speech_provider_from_env() -> SpeechProvider:
    base_url = os.environ.get("CVS_TTS_BASE_URL", os.environ.get("CVS_LLM_BASE_URL", "")).strip()
    api_key = os.environ.get("CVS_TTS_API_KEY", os.environ.get("CVS_LLM_API_KEY", "")).strip()
    model = os.environ.get("CVS_TTS_MODEL", "").strip()
    voice = os.environ.get("CVS_TTS_VOICE", "alloy").strip() or "alloy"
    if base_url and api_key and model:
        return OpenAICompatibleSpeechProvider(base_url, api_key, model, voice)
    return DisabledSpeechProvider()
