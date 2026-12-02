"""Checks that the Groq and Sarvam keys in server/.env work.

Run from the server folder:  python tools/check_keys.py
Writes tools/tts_test.wav if Sarvam TTS works.
"""

from __future__ import annotations

import asyncio
import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from saathi.brain import GroqBrain, SYSTEM_PROMPT  # noqa: E402
from saathi.config import load_config  # noqa: E402
from saathi.voice import SarvamVoice, VoiceError  # noqa: E402


async def main() -> int:
    cfg = load_config()
    failed = False

    print(f"[Groq] model {cfg.groq_model}")
    if not cfg.groq_api_key:
        print("  SKIP: GROQ_API_KEY is empty")
        failed = True
    else:
        try:
            reply = await GroqBrain(cfg).next([
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": "TASK: open settings\n\nSCREEN app=launcher\n[0] \"Settings\" tap"},
            ])
            if reply.tool_calls:
                c = reply.tool_calls[0]
                print(f"  OK: model called {c.name}({c.arguments})")
            else:
                print(f"  WARN: no tool call, model said: {reply.content[:120]!r}")
        except Exception as e:
            print(f"  FAIL: {e}")
            failed = True

    voice = SarvamVoice(cfg)
    print(f"[Sarvam] TTS {cfg.sarvam_tts_model}/{cfg.sarvam_tts_speaker}, STT {cfg.sarvam_stt_model}")
    if not voice.enabled:
        print("  SKIP: SARVAM_API_KEY is empty (voice will be off)")
    else:
        audio = await voice.synthesize("नमस्ते, मैं लियो हूँ। Settings खोल दूँ?")
        if not audio:
            print("  FAIL: TTS returned nothing (see warning above)")
            failed = True
        else:
            wav = base64.b64decode(audio)
            out = Path(__file__).resolve().parent / "tts_test.wav"
            out.write_bytes(wav)
            print(f"  OK: TTS wrote {out} ({len(wav)} bytes)")
            try:
                text = await voice.transcribe(wav)
                print(f"  OK: STT heard: {text!r}")
            except VoiceError as e:
                print(f"  FAIL: STT: {e}")
                failed = True
        await voice.aclose()

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
