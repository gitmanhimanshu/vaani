"""Voice effects applied to the speech audio before it goes to the phone.

"jarvis": a light "AI assistant" sound. Clean band (less boom, softer top, crisp presence), a
12 ms doubling for a slight synthetic sheen, and a small clean room (a few short echoes).
"""

from __future__ import annotations

import base64
import io
import logging
import wave

import numpy as np

log = logging.getLogger("saathi.effects")


def _jarvis(a: np.ndarray, sr: int) -> np.ndarray:
    n = len(a)
    spec = np.fft.rfft(a)
    f = np.fft.rfftfreq(n, 1 / sr)
    gain = np.ones_like(f)
    gain[f < 110] = 0.2                                   # less boom
    gain *= 1 + 0.35 * np.exp(-((f - 3000) / 900) ** 2)   # crisp presence
    gain[f > 7500] *= 0.4                                 # softer top
    y = np.fft.irfft(spec * gain, n)
    d = int(0.012 * sr)                                   # doubling
    if 0 < d < n:
        dbl = np.zeros_like(y)
        dbl[d:] = y[:-d] * 0.28
        y = y + dbl
    out = y.copy()                                        # small room
    for ms, g in ((23, 0.18), (37, 0.12), (53, 0.08), (71, 0.05)):
        k = int(ms / 1000 * sr)
        if 0 < k < n:
            out[k:] += y[:-k] * g
    peak = float(np.abs(out).max()) or 1.0
    return out * (0.9 / peak)


def apply(effect: str, audio_b64: str | None) -> str | None:
    """Returns the base64 WAV with the effect, or the original audio if anything goes wrong."""
    if not audio_b64 or (effect or "none").lower() != "jarvis":
        return audio_b64
    try:
        with wave.open(io.BytesIO(base64.b64decode(audio_b64))) as w:
            sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
            raw = w.readframes(w.getnframes())
        if width != 2:
            return audio_b64
        a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
        if ch > 1:
            a = a.reshape(-1, ch).mean(axis=1)
        y = _jarvis(a, sr)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes((np.clip(y, -1, 1) * 32767).astype(np.int16).tobytes())
        return base64.b64encode(buf.getvalue()).decode()
    except Exception as e:  # never lose the voice because of the effect
        log.warning("voice effect failed: %s", e)
        return audio_b64
