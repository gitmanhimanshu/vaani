"""Microphone listener with Silero VAD for the Windows PC client.

Matches the Android phone's VoiceListener.kt behaviour:
  - 16 kHz mono int16 audio in 512-sample (32 ms) frames
  - Silero VAD via onnxruntime (adapts to v4 x/h/c or v5 input/state/sr models)
  - Start speech at prob >= 0.5 (2 consecutive frames), stay in speech >= 0.35
  - Keep ~300 ms pre-roll, end after ~700 ms silence, drop < 0.4 s, cap at 15 s
  - Outputs properly framed WAV bytes using Python's wave module
"""

from __future__ import annotations

import argparse
import io
import logging
import queue
import threading
import time
import wave
from collections import deque
from pathlib import Path
from typing import Callable

import numpy as np

from .config import PcConfig, REPO_DIR, SILERO_MODEL_PATH, load_pc_config

log = logging.getLogger("pc_client.listener")

FALLBACK_MODEL_PATH = REPO_DIR / "android" / "app" / "src" / "main" / "assets" / "silero_vad.onnx"


def pcm_to_wav(pcm: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap raw 16-bit mono PCM bytes in a WAV header."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


class SileroVad:
    """On-device Silero VAD runner carrying recurrent state between 512-sample frames."""

    def __init__(self, model_path: Path | None = None, sample_rate: int = 16000) -> None:
        path = model_path or (SILERO_MODEL_PATH if SILERO_MODEL_PATH.is_file() else FALLBACK_MODEL_PATH)
        if not path.is_file():
            raise FileNotFoundError(f"Silero VAD model not found at {path}")

        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        self._session = ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])
        self._sample_rate = sample_rate

        inputs = {inp.name: inp for inp in self._session.get_inputs()}
        self._input_names = list(inputs.keys())
        self._output_names = [out.name for out in self._session.get_outputs()]

        if {"x", "h", "c"}.issubset(inputs):
            self._mode = "v4"
            self._h_shape = tuple(d if isinstance(d, int) and d > 0 else 1 for d in inputs["h"].shape)
            self._c_shape = tuple(d if isinstance(d, int) and d > 0 else 1 for d in inputs["c"].shape)
        elif {"input", "state"}.issubset(inputs):
            self._mode = "v5"
            self._state_shape = tuple(d if isinstance(d, int) and d > 0 else 1 for d in inputs["state"].shape)
        else:
            raise ValueError(f"Unsupported Silero VAD ONNX inputs: {self._input_names}")

        self.reset()

    def reset(self) -> None:
        """Reset recurrent state at the start of a listening session."""
        if self._mode == "v4":
            self._h = np.zeros(self._h_shape, dtype=np.float32)
            self._c = np.zeros(self._c_shape, dtype=np.float32)
        else:
            self._state = np.zeros(self._state_shape, dtype=np.float32)

    def probability(self, frame_int16: np.ndarray) -> float:
        """Return speech probability [0..1] for one 512-sample int16 frame."""
        audio = np.asarray(frame_int16, dtype=np.float32) / 32768.0
        x = audio.reshape(1, -1)
        if self._mode == "v4":
            out = self._session.run(None, {"x": x, "h": self._h, "c": self._c})
            prob, self._h, self._c = out[0], out[1], out[2]
        else:
            feed: dict[str, np.ndarray] = {"input": x, "state": self._state}
            if "sr" in self._input_names:
                feed["sr"] = np.array(self._sample_rate, dtype=np.int64)
            out = self._session.run(None, feed)
            prob, self._state = out[0], out[1]
        return float(np.asarray(prob).reshape(-1)[0])


class UtteranceSegmenter:
    """Frame-by-frame VAD state machine matching VoiceListener.kt."""

    def __init__(
        self,
        vad: SileroVad,
        cfg: PcConfig | None = None,
        on_speech_start: Callable[[], None] | None = None,
        on_utterance: Callable[[bytes, float], None] | None = None,
    ) -> None:
        self.vad = vad
        self.cfg = cfg or load_pc_config()
        self.on_speech_start = on_speech_start
        self.on_utterance = on_utterance

        frame_ms = (self.cfg.frame_samples * 1000.0) / self.cfg.sample_rate
        self._preroll_frames = max(1, round(self.cfg.vad_preroll_ms / frame_ms))
        self._end_silence_frames = max(1, round(self.cfg.vad_silence_ms / frame_ms))
        self._min_speech_frames = max(1, round(self.cfg.vad_min_speech_ms / frame_ms))
        self._max_frames = max(10, round(self.cfg.vad_max_utterance_ms / frame_ms))

        self._preroll: deque[bytes] = deque(maxlen=self._preroll_frames)
        self._buf = bytearray()
        self._in_speech = False
        self._speech_run = 0
        self._speech_frames = 0
        self._silence_run = 0
        self._total_frames = 0

    def reset(self) -> None:
        self._preroll.clear()
        self._buf.clear()
        self._in_speech = False
        self._speech_run = 0
        self._speech_frames = 0
        self._silence_run = 0
        self._total_frames = 0

    def process_frame(self, frame_int16: np.ndarray) -> bytes | None:
        """Process one 512-sample int16 frame. Returns WAV bytes when an utterance finishes."""
        frame = np.asarray(frame_int16, dtype=np.int16).reshape(-1)
        if len(frame) < self.cfg.frame_samples:
            return None
        frame = frame[: self.cfg.frame_samples]
        raw = frame.tobytes()

        prob = self.vad.probability(frame)
        thresh = self.cfg.vad_stay_threshold if self._in_speech else self.cfg.vad_start_threshold
        is_speech = prob >= thresh

        if not self._in_speech:
            self._preroll.append(raw)
            self._speech_run = self._speech_run + 1 if is_speech else 0
            if self._speech_run >= self.cfg.vad_start_frames:
                self._in_speech = True
                self._buf.clear()
                for pre in self._preroll:
                    self._buf.extend(pre)
                self._preroll.clear()
                self._speech_frames = self._speech_run
                self._silence_run = 0
                self._total_frames = 0
                if self.on_speech_start:
                    self.on_speech_start()
            return None

        self._buf.extend(raw)
        self._total_frames += 1
        if is_speech:
            self._speech_frames += 1
            self._silence_run = 0
        else:
            self._silence_run += 1

        if self._silence_run >= self._end_silence_frames or self._total_frames >= self._max_frames:
            pcm = bytes(self._buf)
            enough = self._speech_frames >= self._min_speech_frames
            self.reset()
            if enough:
                wav_bytes = pcm_to_wav(pcm, self.cfg.sample_rate)
                duration = len(pcm) / (2.0 * self.cfg.sample_rate)
                if self.on_utterance:
                    self.on_utterance(wav_bytes, duration)
                return wav_bytes
        return None


def resolve_mic_device(device: int | str | None) -> int | None:
    """Resolve a numeric index or substring device name for sounddevice."""
    if device is None:
        return None
    if isinstance(device, int):
        return device
    import sounddevice as sd

    q = device.strip().lower()
    for idx, info in enumerate(sd.query_devices()):
        if info.get("max_input_channels", 0) > 0 and q in str(info.get("name", "")).lower():
            return idx
    raise RuntimeError(f"No input microphone matching '{device}' found.")


class MicListener:
    """Background microphone capture feeding UtteranceSegmenter."""

    def __init__(
        self,
        cfg: PcConfig | None = None,
        on_speech_start: Callable[[], None] | None = None,
        on_utterance: Callable[[bytes, float], None] | None = None,
        model_path: Path | None = None,
    ) -> None:
        self.cfg = cfg or load_pc_config()
        self._vad = SileroVad(model_path=model_path, sample_rate=self.cfg.sample_rate)
        self._segmenter = UtteranceSegmenter(
            self._vad,
            self.cfg,
            on_speech_start=on_speech_start,
            on_utterance=on_utterance,
        )
        self._running = False
        self._thread: threading.Thread | None = None
        self._stream = None
        self._audio_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)

    def start(self) -> bool:
        if self._running:
            return True
        try:
            import sounddevice as sd

            dev = resolve_mic_device(self.cfg.mic_device)
            self._vad.reset()
            self._segmenter.reset()

            def callback(indata, frames, _time_info, status):
                if status:
                    log.debug("Audio status: %s", status)
                if not self._running:
                    return
                try:
                    self._audio_q.put_nowait(indata[:, 0].copy())
                except queue.Full:
                    pass

            self._stream = sd.InputStream(
                samplerate=self.cfg.sample_rate,
                blocksize=self.cfg.frame_samples,
                device=dev,
                channels=1,
                dtype="int16",
                callback=callback,
            )
            self._running = True
            self._stream.start()
        except Exception as exc:
            self._running = False
            self._stream = None
            log.error("Microphone unavailable: %s", exc)
            print(f"Microphone not available: {exc}")
            return False

        self._thread = threading.Thread(target=self._worker, name="pc-listener", daemon=True)
        self._thread.start()
        return True

    def _worker(self) -> None:
        while self._running:
            try:
                frame = self._audio_q.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._segmenter.process_frame(frame)
            except Exception as exc:
                log.warning("VAD frame error: %s", exc)

    def stop(self) -> None:
        self._running = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None


def feed_wav_through_segmenter(
    wav_path: Path,
    cfg: PcConfig | None = None,
    model_path: Path | None = None,
) -> list[tuple[bytes, float]]:
    """Run an offline WAV file through SileroVad + UtteranceSegmenter (for tests)."""
    cfg = cfg or load_pc_config()
    vad = SileroVad(model_path=model_path, sample_rate=cfg.sample_rate)
    results: list[tuple[bytes, float]] = []
    seg = UtteranceSegmenter(
        vad,
        cfg,
        on_utterance=lambda data, dur: results.append((data, dur)),
    )
    with wave.open(str(wav_path), "rb") as wf:
        if wf.getframerate() != cfg.sample_rate or wf.getnchannels() != 1 or wf.getsampwidth() != 2:
            raise ValueError("WAV must be 16 kHz, mono, 16-bit PCM")
        pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)

    step = cfg.frame_samples
    for i in range(0, len(pcm) - step + 1, step):
        seg.process_frame(pcm[i : i + step])
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="PC Jarvis microphone + Silero VAD listener")
    parser.add_argument("--test", action="store_true", help="Print speech start / sentence duration live")
    parser.add_argument("--wav", type=Path, help="Test offline against a 16 kHz mono WAV file")
    args = parser.parse_args()

    if args.wav:
        utterances = feed_wav_through_segmenter(args.wav)
        for idx, (_, dur) in enumerate(utterances, 1):
            print(f"sentence {idx}: {dur:.1f} s")
        if not utterances:
            print("no speech detected")
        return

    if not args.test:
        parser.print_help()
        return

    listener = MicListener(
        on_speech_start=lambda: print("speech start", flush=True),
        on_utterance=lambda _wav, dur: print(f"sentence {dur:.1f} s", flush=True),
    )
    if not listener.start():
        return
    print("Listening... speak a sentence (Ctrl+C to stop).", flush=True)
    try:
        while True:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        listener.stop()


if __name__ == "__main__":
    main()
