"""Local Ollama REST client with strict Pydantic validation and bounded retries."""

from __future__ import annotations

import json
import re
from typing import Any, Callable, TypeVar

import requests
from pydantic import BaseModel, ValidationError

from config import load_settings

T = TypeVar("T", bound=BaseModel)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class LLMClientError(RuntimeError):
    """Raised when local Ollama is unreachable, times out, or returns invalid JSON."""


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


class OllamaClient:
    """Thin, transparent client for local Ollama /api/chat JSON responses."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: int | None = None,
        max_retries: int = 2,
        post_fn: Callable[..., Any] | None = None,
        get_fn: Callable[..., Any] | None = None,
    ) -> None:
        settings = load_settings()
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")
        if not self.base_url.startswith(("http://127.0.0.1", "http://localhost")):
            raise ValueError("OllamaClient only permits local Ollama URLs.")
        self.model = model or settings.ollama_model
        self.timeout_seconds = timeout_seconds or settings.ollama_timeout_seconds
        self.max_retries = max(0, min(max_retries, 4))
        self._post = post_fn or requests.post
        self._get = get_fn or requests.get

    def check_health(self) -> dict[str, Any]:
        """Verify local Ollama is reachable and the configured model is available."""
        try:
            resp = self._get(f"{self.base_url}/api/tags", timeout=5)
            resp.raise_for_status()
            data = resp.json()
        except requests.exceptions.RequestException as exc:
            return {"ok": False, "error": f"Ollama unreachable: {exc}", "model_available": False}
        except ValueError as exc:
            return {"ok": False, "error": f"Invalid /api/tags JSON: {exc}", "model_available": False}

        models = [m.get("name", "") for m in data.get("models", []) if isinstance(m, dict)]
        target_base = self.model.split(":", 1)[0]
        available = any(
            name == self.model or name.startswith(f"{target_base}:") for name in models
        )
        return {
            "ok": available,
            "model": self.model,
            "model_available": available,
            "installed_models": models,
        }

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        num_predict: int = 256,
    ) -> T:
        """Request JSON from Ollama, validate via Pydantic, and retry boundedly on schema error."""
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        last_error: str = "Unknown error"

        for attempt in range(self.max_retries + 1):
            payload = {
                "model": self.model,
                "stream": False,
                "format": "json",
                "options": {
                    "temperature": 0.0,
                    "num_predict": num_predict,
                },
                "messages": messages,
            }
            try:
                response = self._post(
                    f"{self.base_url}/api/chat",
                    json=payload,
                    timeout=self.timeout_seconds,
                )
            except requests.exceptions.Timeout as exc:
                raise LLMClientError(
                    f"Ollama request timed out after {self.timeout_seconds}s: {exc}"
                ) from exc
            except requests.exceptions.RequestException as exc:
                raise LLMClientError(f"Ollama connection failed: {exc}") from exc

            if response.status_code >= 400:
                body_preview = getattr(response, "text", "")[:300]
                raise LLMClientError(
                    f"Ollama HTTP {response.status_code}: {body_preview}"
                )

            try:
                envelope = response.json()
                raw_content = envelope["message"]["content"]
            except (ValueError, KeyError, TypeError) as exc:
                last_error = f"Malformed Ollama response envelope: {exc}"
                if attempt < self.max_retries:
                    continue
                raise LLMClientError(last_error) from exc

            cleaned = _strip_code_fences(str(raw_content))
            try:
                parsed_json = json.loads(cleaned)
                return response_model.model_validate(parsed_json)
            except (json.JSONDecodeError, ValidationError) as exc:
                last_error = f"Invalid structured output on attempt {attempt + 1}: {exc}"
                if attempt >= self.max_retries:
                    raise LLMClientError(last_error) from exc
                messages.append({"role": "assistant", "content": cleaned[:1500]})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"Your previous response did not match the required JSON schema.\n"
                            f"Validation error: {str(exc)[:500]}\n"
                            f"Return ONLY a valid JSON object matching the schema."
                        ),
                    }
                )

        raise LLMClientError(last_error)
