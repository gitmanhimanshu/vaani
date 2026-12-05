"""FastAPI app: the phone connects to ws://<laptop-ip>:<port>/ws?token=<SAATHI_TOKEN>.

Hands-free voice: the phone sends every sentence of human speech it hears ("audio" messages).
The server transcribes it and decides what it is:
  - an answer to an open confirmation ("haan" / "nahi"),
  - "ruko" while a task runs (cancels it),
  - a new command, if it starts with the wake word "Leo", or comes right after Leo spoke
    (follow-up, like a normal conversation), or the wake word is turned off,
  - otherwise ignored.

Natural turn-taking:
  - Smart Turn (voice) + the last word (text) tell whether the user paused mid-sentence
    ("WhatsApp kholo aur..."). Then Leo waits a moment and joins the next part.
  - Audio heard while Leo is talking ("during_speech") can interrupt it: "ruko",
    "Leo, ..." or a yes/no answer. Anything else then is ignored (it may be Leo's own echo).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import secrets
import time
from typing import Any

from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

from . import __version__
from .agent import Agent, Conversation, wav_seconds
from .pc_audio import PcSpeaker
from .brain import Brain, GroqBrain, system_prompt
from .config import Config, load_config
from .numbers import words_to_digits
from .phone import PhoneLink
from .turn import SmartTurn, wav_to_float
from .voice import SarvamVoice, VoiceError
from .voice_commands import ends_unfinished, is_hard_stop, is_stop, set_wake_name, strip_wake, yes_no

log = logging.getLogger("saathi.server")

FOLLOW_UP_SECONDS = 10      # after "Leo" alone, the next sentence is taken as the command
TURN_WAIT = 0.9             # user paused mid-sentence: wait this long for them to go on
TURN_WAIT_SPEAKING = 15.0   # ...or this long once the phone says they started speaking again
UNFINISHED_P = 0.05         # Smart Turn "finished" probability below this = clearly not finished
FOLLOW_UP_MIN_WORDS = 3     # a follow-up said over Leo's voice must be at least this long
ECHO_OVERLAP = 0.5          # this share of words also in Leo's last line = probably its own echo


STATIC_DIR = Path(__file__).parent / "static"

_SLEEP = re.compile(r"\b(so\s*jao|sleep|aaram\s*karo|chup\s*ho\s*jao|bye)\b|सो जाओ|आराम करो", re.IGNORECASE)


def is_sleep(text: str) -> bool:
    """ "so jao" / "sleep": stop listening without the wake word."""
    return len(_words(text)) <= 5 and bool(_SLEEP.search(text or ""))


def _is_local(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost", "testclient")


class EventBus:
    """Sends what happens (transcripts, replies, actions, logs) to the open PC UI pages."""

    def __init__(self) -> None:
        self._subs: set[asyncio.Queue] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def subscribe(self) -> asyncio.Queue:
        self._loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)

    def publish(self, event: dict[str, Any]) -> None:
        event = {**event, "t": time.time()}
        for q in list(self._subs):
            if not q.full():
                q.put_nowait(event)

    def publish_threadsafe(self, event: dict[str, Any]) -> None:
        if self._loop is not None and self._subs:
            try:
                self._loop.call_soon_threadsafe(self.publish, event)
            except RuntimeError:
                pass


class _BusLogHandler(logging.Handler):
    def __init__(self, bus: EventBus) -> None:
        super().__init__(logging.INFO)
        self.bus = bus

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.bus.publish_threadsafe({"type": "log", "level": record.levelname,
                                         "source": record.name.split(".")[-1],
                                         "text": record.getMessage()[:300]})
        except Exception:
            pass


def attach_log_handler(bus: EventBus) -> None:
    """Server log lines (model switches, rate limits, steps) also go to the UI."""
    root = logging.getLogger("saathi")
    for h in list(root.handlers):
        if isinstance(h, _BusLogHandler):
            root.removeHandler(h)
    root.addHandler(_BusLogHandler(bus))


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", (text or "").lower())


# Devanagari -> rough Latin consonants, so "शाम के" and "shaam ke" compare equal ("shm k")
_DEV = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "ch", "ज": "j", "झ": "jh",
    "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d",
    "ध": "dh", "न": "n", "प": "p", "फ": "f", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r",
    "ल": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s", "ह": "h", "ं": "n", "ँ": "n", "ः": "h",
    "क़": "k", "ख़": "kh", "ग़": "g", "ज़": "j", "फ़": "f", "ड़": "r", "ढ़": "rh",
}


def _skeleton(word: str) -> str:
    """A spelling-free key for a word, the same for Hindi script and Roman letters."""
    w = word.lower()
    if re.search(r"[ऀ-ॿ]", w):
        w = "".join(_DEV.get(ch, "") if "ऀ" <= ch <= "ॿ" else ch for ch in w)
    w = w.replace("ph", "f").replace("w", "v").replace("z", "j").replace("q", "k")
    w = re.sub(r"[aeiou]", "", w)
    return re.sub(r"(.)\1+", r"\1", w)


def _skel_words(text: str) -> list[str]:
    return [k for k in (_skeleton(t) for t in re.findall(r"[\wऀ-ॿ]+", text or "")) if k]


def looks_like_echo(heard: str, leo_said: str) -> bool:
    """True when what the mic heard is mostly Leo's own last sentence (in either script)."""
    heard_words = _skel_words(heard)
    said = set(_skel_words(leo_said))
    if not heard_words or not said:
        return False
    same = sum(1 for w in heard_words if w in said)
    # A real echo is a run of words; a one-word "haan" can look like "hoon" in the question
    return same >= min(2, len(said)) and same / len(heard_words) >= ECHO_OVERLAP


class Session:
    def __init__(self, phone: PhoneLink, agent: Agent, cfg: Config) -> None:
        self.phone = phone
        self.agent = agent
        self.device: str = "android"
        self.task: asyncio.Task | None = None
        self.awaiting_command_until = 0.0
        self.awake_seconds = max(0.0, cfg.awake_minutes) * 60
        self.awake_until = 0.0      # after "Jarvis": no wake word needed until then
        self.convo = Conversation(cfg.memory_turns)
        # A sentence that sounded unfinished, waiting for the rest
        self.pending: tuple[str, dict[str, Any]] | None = None
        self.pending_timer: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    @property
    def awake(self) -> bool:
        return time.monotonic() < self.awake_until

    def wake(self) -> None:
        """Stay awake for AWAKE_MINUTES more (each command starts the time again)."""
        if self.awake_seconds:
            if not self.awake:
                log.info("Awake for %.0f min", self.awake_seconds / 60)
            self.awake_until = time.monotonic() + self.awake_seconds

    def start(self, text: str) -> None:
        log.info("Task: %s", text)
        self.wake()
        self.convo.follow_up_until = 0.0
        self.task = asyncio.create_task(self.agent.run(text, self.phone, self.convo, device=self.device))

    async def cancel(self) -> None:
        if self.running:
            self.task.cancel()
            self.phone.cancel_all()
            await self.phone.send({"type": "done", "success": False})


def create_app(cfg: Config | None = None, brain: Brain | None = None,
               voice: SarvamVoice | None = None, smart_turn: SmartTurn | None = None,
               pc: Any = None) -> FastAPI:
    cfg = cfg or load_config()
    brain = brain or GroqBrain(cfg)
    voice = voice or SarvamVoice(cfg)
    turn = smart_turn if smart_turn is not None else (SmartTurn() if cfg.smart_turn else None)
    if pc is None and cfg.speak_on == "pc":
        pc = PcSpeaker()
        if not pc.available:
            log.warning("SPEAK_ON=pc works only on Windows; the phone will speak instead")
    agent = Agent(cfg, brain, voice, pc=pc)
    set_wake_name(cfg.assistant_name)
    app = FastAPI(title=f"{cfg.assistant_name} server", version=__version__)
    bus = EventBus()
    # Connected devices, oldest first: (UI command handler, session). The PC UI controls the PC
    # when it is connected, else the newest device (the phone).
    devices: list[tuple[Any, Session]] = []

    def ui_target() -> tuple[Any, Session] | None:
        for handler, sess in reversed(devices):
            if sess.device == "windows":
                return handler, sess
        return devices[-1] if devices else None
    attach_log_handler(bus)

    en_reply = (cfg.reply_language or "hindi").strip().lower() == "english"

    @app.on_event("startup")
    async def warm_up_local_model() -> None:
        warm = getattr(brain, "warmup", None)
        if warm is not None and any(m.startswith("local:") for m in cfg.groq_models):
            asyncio.create_task(warm(system_prompt(cfg.persona, cfg.assistant_name, language=cfg.reply_language)))

    def voice_on_pc() -> bool:
        return pc is not None and pc.available and cfg.speak_on == "pc"

    def pc_speaking_at(t: float) -> bool:
        return voice_on_pc() and pc.is_speaking(t)

    def stop_voice_on_pc() -> None:
        if pc is not None and pc.available:
            pc.stop()

    def for_ui(msg: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in msg.items() if k != "audio_b64"}
        if msg.get("type") == "speak":
            if msg.get("pc") and pc is not None:
                out["seconds"] = round(max(0.0, pc.speaking_until - time.monotonic()), 2)
            else:
                out["seconds"] = round(wav_seconds(msg.get("audio_b64")) or len(str(msg.get("text"))) * 0.07, 2)
        return out

    @app.get("/ui", response_class=HTMLResponse)
    async def ui_page(request: Request) -> HTMLResponse:
        if not _is_local(request.client.host if request.client else ""):
            return HTMLResponse("Only on this PC", status_code=403)
        html = (STATIC_DIR / "jarvis_ui.html").read_text(encoding="utf-8")
        return HTMLResponse(html.replace("{{NAME}}", cfg.assistant_name))

    @app.websocket("/ui/ws")
    async def ui_ws(ws: WebSocket) -> None:
        # The UI can command the phone, so it is only allowed from this PC
        if not _is_local(ws.client.host if ws.client else ""):
            await ws.close(code=4403)
            return
        await ws.accept()
        q = bus.subscribe()
        target = ui_target()
        await ws.send_json({"type": "hello", "name": cfg.assistant_name, "persona": cfg.persona,
                            "models": cfg.groq_models, "voice": cfg.sarvam_tts_speaker,
                            "speak_on": "pc" if (pc is not None and pc.available and cfg.speak_on == "pc")
                            else "phone", "phone": target is not None,
                            "device": target[1].device if target else "android"})

        async def forward() -> None:
            while True:
                await ws.send_json(await q.get())

        sender = asyncio.create_task(forward())
        try:
            while True:
                msg = await ws.receive_json()
                target = ui_target()
                handler = target[0] if target else None
                if handler is None:
                    await ws.send_json({"type": "error", "text": "Phone connected nahi hai."})
                    continue
                await handler(msg)
        except WebSocketDisconnect:
            pass
        finally:
            sender.cancel()
            bus.unsubscribe(q)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "version": __version__,
            "groq_key": bool(cfg.groq_api_key),
            "groq_model": cfg.groq_model,
            "groq_models": cfg.groq_models,
            "sarvam_key": voice.enabled,
            "smart_turn": bool(turn and turn.available),
        }

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        token = ws.query_params.get("token", "")
        if cfg.token and not secrets.compare_digest(token, cfg.token):
            await ws.close(code=4401)
            log.warning("Rejected a phone with a wrong token")
            return
        await ws.accept()

        async def send_to_phone(msg: dict[str, Any]) -> None:
            await ws.send_json(msg)
            bus.publish(for_ui(msg))

        phone = PhoneLink(send_to_phone)
        s = Session(phone, agent, cfg)
        log.info("Phone connected")
        bus.publish({"type": "phone", "connected": True, "device": s.device})

        async def stop_voice() -> None:
            stop_voice_on_pc()
            await phone.send({"type": "stop_audio"})

        async def on_ui(msg: dict[str, Any]) -> None:
            kind = msg.get("type")
            if kind == "command":
                text = str(msg.get("text") or "").strip()
                if text:
                    bus.publish({"type": "transcript", "text": text, "typed": True})
                    await on_text_command(text)
            elif kind == "confirm" and phone.pending_confirm_id():
                cid = phone.pending_confirm_id()
                phone.answer_confirm(bool(msg.get("yes")))
                await phone.send({"type": "confirm_closed", "id": cid})
            elif kind == "stop":
                await stop_voice()
                await s.cancel()

        devices.append((on_ui, s))

        async def on_text_command(text: str) -> None:
            text = text.strip()
            if not text:
                return
            if s.running:
                await phone.send({"type": "error", "text": "Pehla kaam abhi chal raha hai."})
                return
            s.start(text)

        # ------------------------------------------------------------ what a sentence means
        async def handle_sentence(text: str, msg: dict[str, Any]) -> None:
            # 1. Answer to an open confirmation
            if phone.pending_confirm_id():
                answer = yes_no(text)
                await phone.send({"type": "transcript", "text": text})
                if answer is None:
                    await phone.status('❓ Please say "Yes" or "No"' if en_reply else '❓ "Haan" ya "Nahi" boliye')
                    await agent.say(phone, "Please say yes or no." if en_reply else "जी, हाँ या ना बोलिए।", cache=True)
                    return
                cid = phone.pending_confirm_id()
                phone.answer_confirm(answer)
                await phone.send({"type": "confirm_closed", "id": cid})
                return

            # 2. A task is running: only "ruko" matters
            if s.running:
                if is_stop(text):
                    await phone.send({"type": "transcript", "text": text})
                    await s.cancel()
                    await agent.say(phone, "Stopped." if en_reply else "जी, रोक दिया।", cache=True)
                return

            # 3. New command. Hands-free audio needs the wake word ("Leo ..."), except right after
            #    Leo spoke (conversation) or when turned off. Push-to-talk audio is always a command.
            command = text
            needs_wake = bool(msg.get("handsfree")) and bool(msg.get("wake", cfg.wake_word_required))
            if needs_wake:
                now = time.monotonic()
                rest = strip_wake(text)
                if rest is None:
                    if s.awake and looks_like_echo(text, agent.last_spoken):
                        log.info("Ignored own voice: %s", text)     # Jarvis's reply came back late
                        return
                    if s.awake and is_sleep(text):
                        s.awake_until = 0.0
                        await phone.send({"type": "transcript", "text": text})
                        await agent.say(
                            phone,
                            "Understood. Call my name whenever you need me." if en_reply
                            else "जी, ज़रूरत हो तो नाम लेकर बुलाइए।",
                            cache=True,
                        )
                        return
                    if now < s.awaiting_command_until or s.convo.in_follow_up() or s.awake:
                        s.awaiting_command_until = 0.0
                    else:
                        await phone.send({"type": "transcript", "text": text, "ignored": True})
                        return
                elif rest == "":
                    s.wake()
                    s.awaiting_command_until = now + FOLLOW_UP_SECONDS
                    await phone.send({"type": "transcript", "text": text})
                    await agent.say(phone, "Yes, go ahead." if en_reply else "जी, बोलिए।", cache=True)
                    return
                else:
                    command = rest
            await phone.send({"type": "transcript", "text": text})
            s.start(command)

        # ------------------------------------------------------------ interrupting Leo
        async def handle_during_speech(text: str) -> None:
            """Heard while Leo was talking. Act only on clear intent; the rest may be echo."""
            if is_hard_stop(text):
                await stop_voice()
                await phone.send({"type": "transcript", "text": text})
                if s.running:
                    await s.cancel()
                    await agent.say(phone, "Stopped." if en_reply else "जी, रोक दिया।", cache=True)
                return
            # Leo's own voice coming back through the mic (above all from PC speakers) must never
            # count as an answer: the question "... bhej doon?" itself contains "bhej".
            echo = looks_like_echo(text, agent.last_spoken)
            if phone.pending_confirm_id() and yes_no(text) is not None and not echo:
                await stop_voice()
                await handle_sentence(text, {"handsfree": True})
                return
            rest = strip_wake(text)
            if rest and not echo:  # "Leo, ..." with a command: stop talking and do the new thing
                await stop_voice()
                if s.running:
                    await s.cancel()
                await handle_sentence(text, {"handsfree": True, "wake": True})
                return
            # The user answered while Leo was still finishing its reply (normal in conversation).
            # Inside the follow-up window, take it as the next command unless it looks like echo.
            last = s.convo.turns[-1].leo if s.convo.turns else ""
            # Not with the voice on the PC: the phone has no echo canceller for the PC speakers, and
            # Jarvis's own reply came back as a "follow-up" (seen on the phone: it talked to itself
            # in a loop). The text echo check can't help there: Leo speaks Devanagari, the mic's
            # transcript is Roman.
            if (not voice_on_pc() and not s.running and s.convo.in_follow_up() and not echo
                    and len(_words(text)) >= FOLLOW_UP_MIN_WORDS and not looks_like_echo(text, last)):
                log.info("Follow-up started while Leo was speaking: %s", text)
                await stop_voice()
                await handle_sentence(text, {"handsfree": True})
                return
            log.info("Ignored while speaking: %s", text)

        # ------------------------------------------------------------ waiting for the rest
        def unfinished(p: float | None, text: str) -> bool:
            return (p is not None and p < UNFINISHED_P) or ends_unfinished(text)

        def addressed_to_leo(text: str, msg: dict[str, Any]) -> bool:
            needs_wake = bool(msg.get("handsfree")) and bool(msg.get("wake", cfg.wake_word_required))
            if not needs_wake:
                return True
            rest = strip_wake(text)
            if rest == "":
                return False          # "Leo" alone has its own follow-up window
            return (rest is not None or s.convo.in_follow_up() or s.awake
                    or time.monotonic() < s.awaiting_command_until)

        def hold(text: str, msg: dict[str, Any], seconds: float) -> None:
            s.pending = (text, msg)
            if s.pending_timer:
                s.pending_timer.cancel()
            s.pending_timer = asyncio.create_task(flush_after(seconds))

        async def flush_after(seconds: float) -> None:
            await asyncio.sleep(seconds)
            if s.pending:
                text, msg = s.pending
                s.pending = None
                log.info("Turn: no more speech, using '%s'", text)
                await handle_sentence(text, msg)

        def take_pending() -> tuple[str, dict[str, Any]] | None:
            p = s.pending
            s.pending = None
            if s.pending_timer:
                s.pending_timer.cancel()
                s.pending_timer = None
            return p

        async def on_audio(msg: dict[str, Any]) -> None:
            arrived = time.monotonic()
            try:
                wav = base64.b64decode(msg.get("wav_b64") or "")
                # Voice on the PC: the phone can't tell that its mic heard the PC speakers.
                # The sentence started roughly (arrival - its length - the mic's end-of-speech wait).
                started = arrived - wav_seconds(msg.get("wav_b64")) - 0.6
                if not msg.get("during_speech") and pc_speaking_at(started):
                    msg = {**msg, "during_speech": True}
                p_job = None
                if turn and turn.available and msg.get("handsfree") and not msg.get("during_speech"):
                    p_job = asyncio.create_task(asyncio.to_thread(
                        lambda: turn.finished_probability(wav_to_float(wav))))
                text = await voice.transcribe(wav)
            except VoiceError as e:
                await phone.send({"type": "error", "text": str(e)})
                return
            except Exception as e:
                log.exception("STT failed")
                await phone.send({"type": "error", "text": f"Awaaz samajh nahi paya: {e}"})
                return
            # Spoken numbers come back as words ("paintalis"); show and use them as digits ("45")
            text = words_to_digits(text.strip())
            if not text:
                return

            if msg.get("during_speech"):
                await handle_during_speech(text)
                return

            earlier = take_pending()
            if earlier:
                text = f"{earlier[0]} {text}"
                msg = {**msg, **earlier[1]}
                log.info("Turn: joined with the earlier part -> '%s'", text)

            p = None
            if p_job is not None:
                try:
                    p = await p_job
                except Exception as e:
                    log.warning("Smart Turn failed: %s", e)

            idle = not s.running and not phone.pending_confirm_id()
            if idle and msg.get("handsfree") and unfinished(p, text) and addressed_to_leo(text, msg):
                log.info("Turn: sounds unfinished (p=%s), waiting: '%s'",
                         f"{p:.2f}" if p is not None else "-", text)
                await phone.send({"type": "transcript", "text": text + " ..."})
                hold(text, msg, TURN_WAIT)
                return
            await handle_sentence(text, msg)

        async def on_vad(msg: dict[str, Any]) -> None:
            # The user started speaking again while we wait for the rest of a sentence
            if msg.get("speaking") and s.pending:
                hold(*s.pending, TURN_WAIT_SPEAKING)

        try:
            while True:
                msg = await ws.receive_json()
                kind = msg.get("type")
                if kind == "observation":
                    phone.on_observation(msg)
                    bus.publish({"type": "result", "result": str(msg.get("result", ""))[:200],
                                 "app": str((msg.get("screen") or {}).get("app") or "")})
                elif kind == "confirm_reply":
                    phone.on_confirm_reply(msg)
                elif kind == "command":
                    await on_text_command(msg.get("text") or "")
                elif kind == "audio":
                    asyncio.create_task(on_audio(msg))
                elif kind == "vad":
                    bus.publish({"type": "listening"})
                    await on_vad(msg)
                elif kind == "cancel":
                    await s.cancel()
                elif kind == "hello":
                    s.device = str(msg.get("device") or "android").strip().lower() or "android"
                    bus.publish({"type": "phone", "connected": True, "device": s.device})
                    await phone.send({"type": "status",
                                      "text": f"Server se jud gaya (device: {s.device}, model: {cfg.groq_model}, "
                                              f"voice: {'Sarvam' if voice.enabled else 'off'})"})
        except WebSocketDisconnect:
            log.info("Device disconnected (%s)", s.device)
        finally:
            devices[:] = [d for d in devices if d[0] is not on_ui]
            bus.publish({"type": "phone", "connected": False, "device": s.device})
            if s.running:
                s.task.cancel()
            if s.pending_timer:
                s.pending_timer.cancel()
            phone.cancel_all()

    return app
