"""Gemini text-to-speech for Voice Add.

The browser still listens (its own speech recognition). Only the spoken
read-back uses Gemini, so the assistant sounds natural. With no
GEMINI_API_KEY, or if Gemini fails, speak() returns None and the page falls
back to the browser's own voice, so Voice Add keeps working either way.
"""
import base64
import hashlib
import logging
from collections import OrderedDict

import httpx

from .config import settings

log = logging.getLogger(__name__)

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_CHARS = 600          # the page only ever says short sentences
_CACHE: "OrderedDict[str, bytes]" = OrderedDict()
_CACHE_SIZE = 200        # "Anything else?", "Saved." and so on repeat a lot


def enabled() -> bool:
    return bool(settings.gemini_api_key)


def _key(text: str) -> str:
    raw = f"{settings.gemini_tts_model}|{settings.gemini_voice}|{settings.gemini_voice_style}|{text}"
    return hashlib.sha256(raw.encode()).hexdigest()


def request_body(text: str) -> dict:
    part = {"text": text}
    if settings.gemini_voice_style:
        part["speech_metadata"] = {"style": settings.gemini_voice_style}
    return {
        "contents": [{"role": "user", "parts": [part]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"voice": settings.gemini_voice}},
        },
    }


def _post(text: str) -> dict:
    r = httpx.post(
        API.format(model=settings.gemini_tts_model),
        headers={"x-goog-api-key": settings.gemini_api_key, "Content-Type": "application/json"},
        json=request_body(text),
        timeout=20,
    )
    r.raise_for_status()
    return r.json()


def speak(text: str) -> bytes | None:
    """WAV bytes for `text`, or None when Gemini is off or fails."""
    text = " ".join((text or "").split())[:MAX_CHARS]
    if not text or not enabled():
        return None
    k = _key(text)
    if k in _CACHE:
        _CACHE.move_to_end(k)
        return _CACHE[k]
    try:
        data = _post(text)
        b64 = data["candidates"][0]["content"]["parts"][0]["inlineData"]["data"]
        audio = base64.b64decode(b64)
    except Exception as e:  # network, quota, bad key, empty answer: fall back quietly
        log.warning("Gemini voice failed, using the browser voice: %s", type(e).__name__)
        return None
    if not audio:
        return None
    _CACHE[k] = audio
    if len(_CACHE) > _CACHE_SIZE:
        _CACHE.popitem(last=False)
    return audio
