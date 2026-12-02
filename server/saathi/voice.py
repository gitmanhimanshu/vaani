"""Sarvam AI speech-to-text (Saaras) and text-to-speech (Bulbul).

Docs: https://docs.sarvam.ai/api-reference-docs/speech-to-text/transcribe
      https://docs.sarvam.ai/api-reference-docs/text-to-speech/convert
"""

from __future__ import annotations

import logging

import httpx

from . import effects
from .config import Config

log = logging.getLogger("saathi.voice")

BASE_URL = "https://api.sarvam.ai"
TTS_MAX_CHARS = 2400


class VoiceError(Exception):
    pass


def _explain(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error", {})
        msg = err.get("message") or resp.text
    except Exception:
        msg = resp.text
    if resp.status_code == 402:
        return "Sarvam credits khatam ho gaye (402)."
    if resp.status_code in (401, 403):
        return "Sarvam API key galat hai ya allowed nahi (403)."
    if resp.status_code == 429:
        return "Sarvam rate limit (429), thodi der baad try karo."
    return f"Sarvam error {resp.status_code}: {msg[:200]}"


class SarvamVoice:
    def __init__(self, cfg: Config, client: httpx.AsyncClient | None = None) -> None:
        self.cfg = cfg
        self._client = client

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.sarvam_api_key)

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=BASE_URL, timeout=45.0)
        return self._client

    def _headers(self) -> dict[str, str]:
        return {"api-subscription-key": self.cfg.sarvam_api_key}

    async def transcribe(self, wav_bytes: bytes) -> str:
        """WAV (16 kHz mono) -> text. Raises VoiceError on failure."""
        if not self.enabled:
            raise VoiceError("SARVAM_API_KEY set nahi hai, isliye voice band hai. Text command use karo.")
        data = {"model": self.cfg.sarvam_stt_model}
        if self.cfg.sarvam_stt_mode:
            data["mode"] = self.cfg.sarvam_stt_mode
        if self.cfg.sarvam_stt_language:
            data["language_code"] = self.cfg.sarvam_stt_language
        files = {"file": ("speech.wav", wav_bytes, "audio/wav")}
        resp = await self._http().post("/speech-to-text", headers=self._headers(), data=data, files=files)
        if resp.status_code != 200:
            raise VoiceError(_explain(resp))
        return (resp.json().get("transcript") or "").strip()

    async def synthesize(self, text: str) -> str | None:
        """Text -> base64 WAV. Returns None on any failure (phone then uses its own TTS)."""
        if not self.enabled or not text.strip():
            return None
        body = {
            "text": text[:TTS_MAX_CHARS],
            "model": self.cfg.sarvam_tts_model,
            "speaker": self.cfg.sarvam_tts_speaker,
            "language_code": self.cfg.sarvam_tts_language,
        }
        if abs(self.cfg.sarvam_tts_pace - 1.0) > 0.01:
            body["pace"] = max(0.5, min(2.0, self.cfg.sarvam_tts_pace))
        try:
            resp = await self._http().post("/text-to-speech", headers=self._headers(), json=body)
            if resp.status_code == 422 or (resp.status_code == 400 and "language" in resp.text.lower()):
                # Older API versions named this field target_language_code
                body["target_language_code"] = body.pop("language_code")
                resp = await self._http().post("/text-to-speech", headers=self._headers(), json=body)
            if resp.status_code != 200:
                log.warning("TTS failed: %s", _explain(resp))
                return None
            audios = resp.json().get("audios") or []
            return effects.apply(self.cfg.voice_effect, audios[0]) if audios else None
        except httpx.HTTPError as e:
            log.warning("TTS network error: %s", e)
            return None

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
