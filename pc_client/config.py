"""Settings for the Windows PC client.

Reads SAATHI_TOKEN from D:\\Saathi\\server\\.env in memory at start-up (and never
prints or logs it). All other settings have sensible defaults and can be
overridden with environment variables (PC_MIC, PC_VAD_START, etc.).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

REPO_DIR = Path(__file__).resolve().parent.parent
SERVER_ENV_PATH = REPO_DIR / "server" / ".env"
SILERO_MODEL_PATH = REPO_DIR / "server" / "models" / "silero_vad.onnx"


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _mic_device(raw: str | None) -> int | str | None:
    if raw is None or not raw.strip():
        return None
    val = raw.strip()
    try:
        return int(val)
    except ValueError:
        return val


def load_saathi_token(env_path: Path | None = None) -> str:
    """Read only SAATHI_TOKEN from server/.env (or SAATHI_TOKEN env var)."""
    env_tok = os.getenv("SAATHI_TOKEN", "").strip()
    if env_tok:
        return env_tok
    path = env_path or SERVER_ENV_PATH
    if not path.is_file():
        return ""
    values = dotenv_values(path)
    return str(values.get("SAATHI_TOKEN") or "").strip()


@dataclass
class PcConfig:
    server_url: str = "ws://127.0.0.1:8765/ws"
    token: str = ""
    mic_device: int | str | None = None

    # Silero VAD settings (512 samples = 32 ms at 16 kHz)
    sample_rate: int = 16000
    frame_samples: int = 512
    vad_start_threshold: float = 0.5
    vad_stay_threshold: float = 0.35
    vad_start_frames: int = 2
    vad_silence_ms: int = 700
    vad_preroll_ms: int = 300
    vad_min_speech_ms: int = 400
    vad_max_utterance_ms: int = 15000

    # Screen reader settings
    max_elements: int = 150
    scan_timeout: float = 1.5
    max_depth: int = 35

    # Post-action settle times (seconds)
    settle_open_app: float = 1.4
    settle_type_text: float = 0.25
    settle_default: float = 0.5

    # Automatically open the robotic HUD (/ui) in the browser on connect
    open_ui: bool = True

    # WebSocket reconnect delay (seconds)
    reconnect_delay: float = 3.0


def load_pc_config(env_path: Path | None = None) -> PcConfig:
    """Load PC client configuration from environment and SAATHI_TOKEN."""
    return PcConfig(
        server_url=os.getenv("PC_SERVER_URL", "ws://127.0.0.1:8765/ws").strip() or "ws://127.0.0.1:8765/ws",
        token=load_saathi_token(env_path),
        mic_device=_mic_device(os.getenv("PC_MIC")),
        vad_start_threshold=_float("PC_VAD_START", 0.5),
        vad_stay_threshold=_float("PC_VAD_STAY", 0.35),
        vad_start_frames=_int("PC_VAD_START_FRAMES", 2),
        vad_silence_ms=_int("PC_VAD_SILENCE_MS", 700),
        vad_preroll_ms=_int("PC_VAD_PREROLL_MS", 300),
        vad_min_speech_ms=_int("PC_VAD_MIN_MS", 400),
        vad_max_utterance_ms=_int("PC_VAD_MAX_MS", 15000),
        max_elements=_int("PC_MAX_ELEMENTS", 150),
        scan_timeout=_float("PC_SCAN_TIMEOUT", 1.5),
        max_depth=_int("PC_MAX_DEPTH", 35),
        settle_open_app=_float("PC_SETTLE_OPEN_APP", 1.4),
        settle_type_text=_float("PC_SETTLE_TYPE", 0.25),
        settle_default=_float("PC_SETTLE_DEFAULT", 0.5),
        open_ui=_bool("PC_OPEN_UI", True),
        reconnect_delay=_float("PC_RECONNECT_DELAY", 3.0),
    )
