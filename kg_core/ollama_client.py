from __future__ import annotations

import re
from typing import Any

import httpx

from kg_core.config import AppConfig, LLMInstanceConfig

_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/-]+$")


def validate_model_name(model_name: str) -> str:
    cleaned = (model_name or "").strip()
    if not cleaned or len(cleaned) > 128 or not _MODEL_NAME_RE.match(cleaned):
        raise ValueError(f"Invalid Ollama model identifier: {model_name!r}")
    return cleaned


def strip_thinking_blocks(text: str) -> str:
    cleaned = _THINK_TAG_RE.sub("", text or "")
    return cleaned.strip()


class OllamaClusterClient:
    """Routes each configured local LLM role to its dedicated Ollama HTTP server."""

    def __init__(
        self,
        config: AppConfig,
        timeout_seconds: float = 300.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.timeout_seconds = timeout_seconds
        self._transport = transport
        self._runtime_model_overrides: dict[str, str] = {}

    def get_llm_spec(self, llm_key: str) -> LLMInstanceConfig:
        if llm_key not in self.config.llms:
            raise KeyError(
                f"Unknown LLM key '{llm_key}'. Available in config.yml: {sorted(self.config.llms)}"
            )
        return self.config.llms[llm_key]

    def active_model_for(self, llm_key: str) -> str:
        spec = self.get_llm_spec(llm_key)
        return self._runtime_model_overrides.get(llm_key, spec.model)

    def set_runtime_model(self, llm_key: str, model_name: str) -> dict[str, Any]:
        spec = self.get_llm_spec(llm_key)
        validated = validate_model_name(model_name)
        self._runtime_model_overrides[llm_key] = validated
        return {
            "llm_key": llm_key,
            "service_name": spec.service_name,
            "port": spec.port,
            "active_model": validated,
        }

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=self.timeout_seconds, transport=self._transport)

    def chat(
        self,
        llm_key: str,
        messages: list[dict[str, str]],
        model_override: str | None = None,
        temperature_override: float | None = None,
    ) -> str:
        spec = self.get_llm_spec(llm_key)
        model = validate_model_name(model_override) if model_override else self.active_model_for(llm_key)
        temp = temperature_override if temperature_override is not None else spec.temperature
        url = f"{spec.base_url()}/api/chat"

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temp},
        }
        with self._client() as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()

        content = (data.get("message") or {}).get("content", "")
        return strip_thinking_blocks(content)

    def get_instance_status(self, llm_key: str) -> dict[str, Any]:
        spec = self.get_llm_spec(llm_key)
        base = spec.base_url()
        active_model = self.active_model_for(llm_key)
        try:
            with self._client() as client:
                resp = client.get(f"{base}/api/tags")
                resp.raise_for_status()
                models = [m.get("name", "") for m in resp.json().get("models", [])]
            return {
                "llm_key": llm_key,
                "role": spec.role,
                "service_name": spec.service_name,
                "endpoint": base,
                "port": spec.port,
                "gpu_id": spec.gpu_id,
                "configured_model": spec.model,
                "active_model": active_model,
                "reachable": True,
                "installed_models": models,
            }
        except Exception as exc:
            return {
                "llm_key": llm_key,
                "role": spec.role,
                "service_name": spec.service_name,
                "endpoint": base,
                "port": spec.port,
                "gpu_id": spec.gpu_id,
                "configured_model": spec.model,
                "active_model": active_model,
                "reachable": False,
                "installed_models": [],
                "error": str(exc),
            }

    def get_all_statuses(self) -> dict[str, dict[str, Any]]:
        return {key: self.get_instance_status(key) for key in self.config.llms}

    def pull_model(self, llm_key: str, model_name: str | None = None) -> dict[str, Any]:
        spec = self.get_llm_spec(llm_key)
        target_model = validate_model_name(model_name) if model_name else self.active_model_for(llm_key)
        url = f"{spec.base_url()}/api/pull"
        with self._client() as client:
            resp = client.post(url, json={"name": target_model, "stream": False})
            resp.raise_for_status()
            return {"llm_key": llm_key, "model": target_model, "result": resp.json()}
