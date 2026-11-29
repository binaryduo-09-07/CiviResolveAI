"""Opt-in, generic speech/translation provider contract with manual fallback."""
import json
import os
import uuid
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

SUPPORTED_LANGUAGES = {"en": "English", "hi": "Hindi"}
for _code in os.getenv("CIVIC_ADDITIONAL_LANGUAGES", "").split(","):
    _code = _code.strip().lower()
    if _code and len(_code) <= 8 and _code.replace("-", "").isalnum():
        SUPPORTED_LANGUAGES.setdefault(_code, _code)


def _enabled() -> bool:
    return os.getenv("CIVIC_EXTERNAL_PROCESSING_ENABLED", "false").lower() in {"1", "true", "yes", "on"}


def _auth_headers(name: str) -> dict:
    token = os.getenv(name, "").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}


def _request_json(url: str, payload: dict, auth_name: str) -> dict:
    body = json.dumps(payload).encode("utf-8")
    request = Request(url, body, {"Content-Type":"application/json", **_auth_headers(auth_name)}, method="POST")
    with urlopen(request, timeout=float(os.getenv("CIVIC_PROVIDER_TIMEOUT_SECONDS", "12"))) as response:
        result=json.loads(response.read(128_000).decode("utf-8"))
    if not isinstance(result, dict):
        raise ValueError("invalid_provider_response")
    return result


def transcribe(audio: bytes, language: str) -> tuple[str | None, str, str | None]:
    """Configured provider expects JSON {audio_base64, language}; returns {text, language}."""
    if language not in SUPPORTED_LANGUAGES:
        return None, "manual_review", "unsupported_language"
    url=os.getenv("SPEECH_TO_TEXT_URL", "").strip()
    if not _enabled() or not url:
        return None, "manual_review", "provider_unavailable_or_disabled"
    import base64
    try:
        response=_request_json(url,{"audio_base64":base64.b64encode(audio).decode("ascii"),"language":language},"SPEECH_TO_TEXT_API_KEY")
        text=response.get("text")
        detected=response.get("language",language)
        if not isinstance(text,str) or not text.strip() or detected not in SUPPORTED_LANGUAGES:
            return None,"manual_review","unsupported_or_empty_provider_result"
        return text.strip()[:5000],"completed",None
    except (HTTPError,URLError,TimeoutError,ValueError,KeyError,TypeError, json.JSONDecodeError):
        return None,"manual_review","provider_request_failed"


def translate(text: str, source_language: str) -> tuple[str | None, str, str | None]:
    url=os.getenv("TRANSLATION_PROVIDER_URL", "").strip()
    if source_language not in SUPPORTED_LANGUAGES:
        return None,"manual_review","unsupported_language"
    if not text.strip():
        return None,"manual_review","source_text_unavailable"
    if not _enabled() or not url:
        return None,"manual_review","provider_unavailable_or_disabled"
    try:
        response=_request_json(url,{"text":text[:5000],"source_language":source_language,"target_language":"en"},"TRANSLATION_PROVIDER_API_KEY")
        translated=response.get("text")
        if not isinstance(translated,str) or not translated.strip():
            return None,"manual_review","empty_provider_result"
        return translated.strip()[:5000],"completed",None
    except (HTTPError,URLError,TimeoutError,ValueError,KeyError,TypeError,json.JSONDecodeError):
        return None,"manual_review","provider_request_failed"
