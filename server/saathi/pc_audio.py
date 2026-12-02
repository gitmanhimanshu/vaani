"""Plays Jarvis's voice on the PC speakers (instead of the phone), one line after another.

Windows only (uses the built-in winsound). Keeps a rough "speaking until" time, so the server
can tell that the phone's mic heard the PC speakers (echo) rather than the user.
"""

from __future__ import annotations

import base64
import io
import logging
import queue
import sys
import threading
import time
import wave

log = logging.getLogger("saathi.pc_audio")

try:
    import winsound  # type: ignore
except ImportError:  # not Windows
    winsound = None


def wav_seconds(data: bytes) -> float:
    try:
        with wave.open(io.BytesIO(data)) as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return 0.0


class PcSpeaker:
    def __init__(self) -> None:
        self._q: queue.Queue[bytes | None] = queue.Queue()
        self._lock = threading.Lock()
        self.speaking_until = 0.0          # time.monotonic() when the queued audio should end
        self.last_started = 0.0
        self._thread: threading.Thread | None = None
        if self.available:
            self._thread = threading.Thread(target=self._run, name="pc-speaker", daemon=True)
            self._thread.start()

    @property
    def available(self) -> bool:
        return winsound is not None and sys.platform == "win32"

    def play(self, audio_b64: str) -> float:
        """Queues the audio; returns its length in seconds (0 if it can't be played)."""
        if not self.available or not audio_b64:
            return 0.0
        data = base64.b64decode(audio_b64)
        secs = wav_seconds(data)
        with self._lock:
            now = time.monotonic()
            self.speaking_until = max(now, self.speaking_until) + secs
        self._q.put(data)
        return secs

    def stop(self) -> None:
        """Stops what is playing and drops the rest of the queue (the user said "ruko")."""
        if not self.available:
            return
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass
        with self._lock:
            self.speaking_until = time.monotonic()
        try:
            winsound.PlaySound(None, 0)
        except Exception:
            pass

    def is_speaking(self, at: float | None = None, margin: float = 0.4) -> bool:
        return (at if at is not None else time.monotonic()) < self.speaking_until + margin

    def _run(self) -> None:
        while True:
            data = self._q.get()
            if data is None:
                return
            try:
                self.last_started = time.monotonic()
                winsound.PlaySound(data, winsound.SND_MEMORY)   # blocks until done (or stopped)
            except Exception as e:
                log.warning("PC audio failed: %s", e)
