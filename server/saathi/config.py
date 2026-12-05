"""Settings loaded from server/.env (or real environment variables)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

SERVER_DIR = Path(__file__).resolve().parent.parent


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() not in ("0", "false", "no", "off")


@dataclass
class Config:
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    # Open models tried in this order when the main one is rate-limited. Each model has its own
    # free-tier limit on Groq, so the next one can answer at once instead of waiting.
    groq_fallback_models: tuple[str, ...] = ("openai/gpt-oss-20b", "qwen/qwen3.8-27b")
    groq_reasoning_effort: str = "medium"   # "low" made gpt-oss-120b write broken tool calls
    # Fast Gemini fallback (Vertex Express Mode AQ.* or Google AI Studio AIza* key)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    # If a model has not answered after this many seconds, the next model is asked in parallel
    # and the first good answer wins (a failed model is skipped at once). gpt-oss-120b usually
    # answers in about 1 s, so 2 s rarely doubles a request.
    groq_fast_fallback_seconds: float = 2.0

    sarvam_api_key: str = ""
    sarvam_stt_model: str = "saaras:v4"
    sarvam_stt_mode: str = "translit"
    sarvam_stt_language: str = "hi-IN"
    sarvam_tts_model: str = "bulbul:v3"
    sarvam_tts_speaker: str = "rahul"   # male voice, matches "Leo" and the Hindi verb forms used
    sarvam_tts_language: str = "hi-IN"
    sarvam_tts_pace: float = 1.0        # 0.5 (slow) to 2.0 (fast); JARVIS style sounds best ~0.9
    # How Leo talks: "jarvis" (calm, formal, calls the user "सर") or "friend" (warm, casual)
    persona: str = "friend"
    # Spoken reply language: "english" or "hindi" (Config default stays hindi for legacy tests)
    reply_language: str = "hindi"
    # Local models (Ollama) used in GROQ_FALLBACK_MODELS as "local:<name>", e.g. local:qwen3.5:4b
    local_llm_url: str = "http://127.0.0.1:11434/v1"
    # Effect on the spoken voice: "jarvis" (light digital AI sound) or "none"
    voice_effect: str = "none"
    # The assistant's name, also the wake word ("Leo, WhatsApp kholo" / "Jarvis, WhatsApp kholo")
    assistant_name: str = "Leo"

    token: str = ""
    host: str = "0.0.0.0"
    port: int = 8765
    max_steps: int = 25
    # Hands-free mode: only act on sentences that start with "Leo"
    wake_word_required: bool = True
    # Speak a short update after every action ("WhatsApp खोल दिया"). Off = talk like a person:
    # a quick "ok" at the start, questions when needed, and the result at the end.
    speak_steps: bool = False
    # Where Jarvis's voice plays: "pc" (the PC speakers, louder and faster) or "phone"
    speak_on: str = "phone"
    # After Leo replies, the next sentence within this many seconds needs no "Leo" (conversation)
    follow_up_seconds: float = 8.0
    # After the wake word (or any command) stay awake this long: no wake word needed (0 = off)
    awake_minutes: float = 0.0
    # A quick "जी, अभी करता हूँ" before slow phone work
    say_ok_first: bool = True
    # How many earlier commands and replies Leo remembers (for "isme", "usko", "wahi wala")
    memory_turns: int = 4
    # Smart Turn: decide from the voice whether the user has finished speaking
    smart_turn: bool = True

    # How long to wait for the phone to finish one action (seconds)
    action_timeout: float = 30.0
    # How long to wait for the user to answer a confirmation (seconds)
    confirm_timeout: float = 60.0

    @property
    def groq_models(self) -> list[str]:
        out = [self.groq_model]
        if self.gemini_api_key and self.gemini_model:
            gem = self.gemini_model if self.gemini_model.startswith("gemini:") else f"gemini:{self.gemini_model}"
            if gem not in out:
                out.append(gem)
            lite = "gemini:gemini-2.5-flash-lite"
            if lite not in out:
                out.append(lite)
        out += [m for m in self.groq_fallback_models if m and m not in out]
        return out


def load_config() -> Config:
    load_dotenv(SERVER_DIR / ".env")
    return Config(
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip(),
        groq_fallback_models=tuple(
            m.strip() for m in os.getenv("GROQ_FALLBACK_MODELS", "openai/gpt-oss-20b,qwen/qwen3.8-27b").split(",")
            if m.strip()
        ),
        groq_reasoning_effort=os.getenv("GROQ_REASONING_EFFORT", "medium").strip(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash",
        groq_fast_fallback_seconds=_float("GROQ_FAST_FALLBACK_SECONDS", 2.0),
        sarvam_api_key=os.getenv("SARVAM_API_KEY", "").strip(),
        sarvam_stt_model=os.getenv("SARVAM_STT_MODEL", "saaras:v4").strip(),
        sarvam_stt_mode=os.getenv("SARVAM_STT_MODE", "translit").strip(),
        sarvam_stt_language=os.getenv("SARVAM_STT_LANGUAGE", "hi-IN").strip(),
        sarvam_tts_model=os.getenv("SARVAM_TTS_MODEL", "bulbul:v3").strip(),
        sarvam_tts_speaker=os.getenv("SARVAM_TTS_SPEAKER", "rahul").strip(),
        sarvam_tts_language=os.getenv("SARVAM_TTS_LANGUAGE", "en-IN").strip(),
        sarvam_tts_pace=_float("SARVAM_TTS_PACE", 1.0),
        persona=os.getenv("PERSONA", "friend").strip().lower(),
        reply_language=os.getenv("REPLY_LANGUAGE", "english").strip().lower(),
        local_llm_url=os.getenv("LOCAL_LLM_URL", "http://127.0.0.1:11434/v1").strip(),
        voice_effect=os.getenv("VOICE_EFFECT", "none").strip().lower(),
        assistant_name=os.getenv("ASSISTANT_NAME", "Leo").strip() or "Leo",
        token=os.getenv("SAATHI_TOKEN", "").strip(),
        host=os.getenv("HOST", "0.0.0.0").strip(),
        port=_int("PORT", 8765),
        max_steps=_int("MAX_STEPS", 25),
        wake_word_required=_bool("WAKE_WORD_REQUIRED", True),
        speak_steps=_bool("SPEAK_EACH_STEP", False),
        speak_on=os.getenv("SPEAK_ON", "phone").strip().lower(),
        follow_up_seconds=_float("FOLLOW_UP_SECONDS", 8.0),
        awake_minutes=_float("AWAKE_MINUTES", 0.0),
        say_ok_first=_bool("SAY_OK_FIRST", False),
        memory_turns=_int("MEMORY_TURNS", 4),
        smart_turn=_bool("SMART_TURN", True),
    )
