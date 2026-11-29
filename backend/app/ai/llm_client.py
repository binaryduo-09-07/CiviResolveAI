import base64
import logging
import os
import random
import time
from typing import TypeVar, Type
from pydantic import BaseModel, ValidationError

logger = logging.getLogger("civicresolve.ai")
T = TypeVar("T", bound=BaseModel)

class AIProviderError(Exception):
    def __init__(self, code: str, retryable: bool = False):
        self.code = code
        self.retryable = retryable
        super().__init__(code)

class GeminiClient:
    """Thin, centralized wrapper around the official Google Gen AI Python SDK."""
    def __init__(self):
        self.enabled = os.getenv("AI_ENABLED", "true").lower() not in {"0", "false", "no", "off"}
        self.api_key = os.getenv("GEMINI_API_KEY", "").strip()
        self.model = os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip()
        # Bound an intake request even when local configuration contains a very
        # large timeout. A retry should not leave a civic report in limbo for minutes.
        try: configured_timeout = int(os.getenv("GEMINI_TIMEOUT_MS", "10000"))
        except ValueError: configured_timeout = 10000
        self.timeout_ms = min(20000, max(1000, configured_timeout))
        try: configured_attempts = int(os.getenv("GEMINI_MAX_ATTEMPTS", "2"))
        except ValueError: configured_attempts = 2
        self.max_attempts = max(1, min(2, configured_attempts))
        self._client = None

    @property
    def available(self) -> bool:
        return self.enabled and bool(self.api_key)

    def _get_client(self):
        if not self.available:
            return None
        if self._client is None:
            try:
                from google import genai
                from google.genai import types
                self._client = genai.Client(
                    api_key=self.api_key,
                    http_options=types.HttpOptions(api_version="v1beta", timeout=self.timeout_ms),
                )
            except Exception:
                logger.warning("Gemini client initialization failed; fallback mode enabled")
                return None
        return self._client

    @staticmethod
    def _error_code(exc: Exception) -> tuple[str, bool]:
        message = str(exc).lower()
        code = getattr(exc, "status", None) or getattr(exc, "code", None) or getattr(exc, "status_code", None)
        try: status = int(code)
        except (TypeError, ValueError): status = 0
        if "resource_exhausted" in message or "quota exceeded" in message or "daily limit" in message:
            return "quota_exhausted", False
        if status == 429 or "rate limit" in message or "too many requests" in message:
            return "rate_limited", True
        if status in (408, 500, 502, 503, 504) or "timeout" in message or "temporarily unavailable" in message:
            return "provider_timeout" if status == 408 or "timeout" in message else "provider_unavailable", True
        if "json" in message or isinstance(exc, ValidationError):
            return "invalid_structured_output", False
        return "provider_error", False

    def generate_structured(self, prompt: str, schema: Type[T], image: bytes | None = None, mime_type: str | None = None, max_attempts: int | None = None) -> T:
        client = self._get_client()
        if client is None:
            raise AIProviderError("ai_disabled_or_unconfigured")
        contents: str | list[dict] = prompt
        if image:
            contents = [
                {"type": "text", "text": prompt},
                {"type": "image", "data": base64.b64encode(image).decode("ascii"), "mime_type": mime_type or "image/jpeg"},
            ]
        last_code = "provider_error"
        attempts=max(1,min(self.max_attempts,max_attempts)) if max_attempts is not None else self.max_attempts
        for attempt in range(attempts):
            try:
                interaction = client.interactions.create(
                    model=self.model,
                    input=contents,
                    response_format={"type": "text", "mime_type": "application/json", "schema": schema.model_json_schema()},
                    timeout=self.timeout_ms / 1000,
                )
                output = getattr(interaction, "output_text", None)
                if not output:
                    raise AIProviderError("empty_model_response")
                return schema.model_validate_json(output)
            except AIProviderError:
                raise
            except Exception as exc:
                last_code, retryable = self._error_code(exc)
                # Never log request bodies, provider exception messages, credentials, or citizen data.
                logger.warning("Gemini call failed (error_code=%s attempt=%s)", last_code, attempt + 1)
                if not retryable or attempt + 1 >= attempts:
                    raise AIProviderError(last_code, retryable) from None
                time.sleep(min(2.0, 0.25 * (2 ** attempt)) + random.random() * 0.1)
        raise AIProviderError(last_code)

llm_client = GeminiClient()
