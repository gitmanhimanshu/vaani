"""Smart Turn: decides from the voice whether the user has finished speaking.

Model: Smart Turn v3.2 by Pipecat (open source, BSD-2-Clause), 8 MB ONNX, 23 languages
including Hindi. https://huggingface.co/pipecat-ai/smart-turn-v3

It listens to *how* a sentence ends (falling tone, a finished phrase) rather than the words,
so "WhatsApp kholo aur... " (still thinking) is "not finished" and "WhatsApp kholo." is "finished".

The model's input is the Whisper log-mel spectrogram of the last 8 seconds of audio. That is
computed here with numpy (same maths as transformers' WhisperFeatureExtractor), so the server
needs only numpy + onnxruntime.
"""

from __future__ import annotations

import io
import logging
import wave
from pathlib import Path

import numpy as np

log = logging.getLogger("saathi.turn")

MODEL_PATH = Path(__file__).resolve().parent.parent / "models" / "smart-turn-v3.2-cpu.onnx"
SR = 16000
N_FFT, HOP, N_MELS, SECONDS = 400, 160, 80, 8


def _hz_to_mel(f: np.ndarray) -> np.ndarray:
    """Slaney mel scale (linear below 1 kHz, log above), as used by Whisper."""
    f = np.asarray(f, dtype=np.float64)
    mel = 3.0 * f / 200.0
    log_part = f >= 1000.0
    mel[log_part] = 15.0 + np.log(f[log_part] / 1000.0) * (27.0 / np.log(6.4))
    return mel


def _mel_to_hz(m: np.ndarray) -> np.ndarray:
    m = np.asarray(m, dtype=np.float64)
    f = 200.0 * m / 3.0
    log_part = m >= 15.0
    f[log_part] = 1000.0 * np.exp(np.log(6.4) / 27.0 * (m[log_part] - 15.0))
    return f


def _mel_filters() -> np.ndarray:
    """(201, 80) triangular filters, slaney-normalised."""
    fft_freqs = np.linspace(0, SR // 2, N_FFT // 2 + 1)
    mel_pts = np.linspace(_hz_to_mel(np.array([0.0]))[0], _hz_to_mel(np.array([8000.0]))[0], N_MELS + 2)
    hz_pts = _mel_to_hz(mel_pts)
    diff = np.diff(hz_pts)
    slopes = hz_pts[None, :] - fft_freqs[:, None]
    down = -slopes[:, :-2] / diff[:-1]
    up = slopes[:, 2:] / diff[1:]
    fb = np.maximum(0, np.minimum(down, up))
    fb *= (2.0 / (hz_pts[2:N_MELS + 2] - hz_pts[:N_MELS]))[None, :]
    return fb


_FILTERS = _mel_filters()
_WINDOW = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(N_FFT) / N_FFT)  # periodic Hann


def features(audio: np.ndarray) -> np.ndarray:
    """16 kHz float audio -> (1, 80, 800) Whisper log-mel features of the last 8 seconds."""
    n = SR * SECONDS
    x = np.asarray(audio, dtype=np.float32)
    x = x[-n:] if len(x) > n else np.pad(x, (n - len(x), 0))           # keep the end, pad the start
    x = (x - x.mean()) / np.sqrt(x.var() + 1e-7)                        # do_normalize
    x = np.pad(x.astype(np.float64), N_FFT // 2, mode="reflect")        # center=True
    frames = np.lib.stride_tricks.sliding_window_view(x, N_FFT)[::HOP]  # 801 frames
    spec = np.abs(np.fft.rfft(frames * _WINDOW, axis=1)) ** 2
    mel = spec[:-1] @ _FILTERS                                          # drop last frame -> 800
    logm = np.log10(np.maximum(mel, 1e-10)).T
    logm = np.maximum(logm, logm.max() - 8.0)
    return ((logm + 4.0) / 4.0)[None].astype(np.float32)


def wav_to_float(wav_bytes: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(wav_bytes)) as w:
        sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        x = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if sr != SR:
        t = np.arange(0, len(x) / sr, 1 / SR)
        x = np.interp(t, np.arange(len(x)) / sr, x).astype(np.float32)
    return x


class SmartTurn:
    """Returns the probability (0..1) that the speaker has finished. None if not available."""

    def __init__(self, model_path: Path = MODEL_PATH) -> None:
        self._session = None
        try:
            import onnxruntime as ort
            so = ort.SessionOptions()
            so.inter_op_num_threads = 1
            so.intra_op_num_threads = 2
            self._session = ort.InferenceSession(str(model_path), sess_options=so,
                                                 providers=["CPUExecutionProvider"])
            log.info("Smart Turn loaded: %s", model_path.name)
        except Exception as e:  # missing file or onnxruntime: fall back to silence timing only
            log.warning("Smart Turn not available (%s); using silence timing only", e)

    @property
    def available(self) -> bool:
        return self._session is not None

    def finished_probability(self, audio: np.ndarray) -> float | None:
        if self._session is None:
            return None
        out = self._session.run(None, {"input_features": features(audio)})
        return float(np.asarray(out[0]).reshape(-1)[0])
