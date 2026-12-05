"""The agent loop: screen -> brain -> guard -> phone action -> new screen -> ... -> finish.

It also makes Leo talk like a person:
  - a quick "ok" when a command needs phone work (only if the answer is not instant),
  - no running commentary on every tap (unless SPEAK_EACH_STEP=true),
  - a natural reply or question at the end,
  - a short memory of the conversation, so "isme", "usko", "haan bhej do" make sense.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import random
import re
import time
import wave
from datetime import datetime
from collections import deque
from dataclasses import dataclass
from typing import Any

from .brain import Brain, BrainError, parse_args, system_prompt
from .config import Config
from .guard import Guard
from .phone import PhoneError, PhoneLink
from .screen import find_element, format_screen, read_text, signature
from .voice import SarvamVoice

log = logging.getLogger("saathi.agent")

SCREEN_MARK = "\n\nSCREEN"
STUCK_LIMIT = 4        # same screen this many times in a row -> give up
ACK_AFTER = 1.2        # seconds: say "ok" only if the model has not answered by then
NOT_SENT_YET = ("NOT DONE: nothing was sent yet, you never tapped Send. Typing alone sends nothing. "
                "If the message is not in the box yet, type_text it (or paste a copied link), then "
                "tap the Send button (WhatsApp: 'Send' next to the message box; share list: Send "
                "for the person). If there is no Send button, call finish with success=false and "
                "say what you see. Do not tap other apps (WhatsApp, Copy link, Add to story).")
# The user asked to send / share / reply something
_SEND_WORDS = re.compile(r"\b(bhej\w*|send|share|reply|forward|jawab\s+de\w*)\b|भेज", re.IGNORECASE)


def is_send_request(task: str) -> bool:
    return bool(_SEND_WORDS.search(task or ""))


_LIKE_TASK = re.compile(r"\blike\b|लाइक", re.IGNORECASE)
NOT_LIKED_YET = ("NOT DONE: you never tapped a Like button, so nothing was liked. Tap the Like "
                 "button of the post now (once), then finish. If it already shows liked, say so.")


def now_text() -> str:
    """The laptop's local time, e.g. "Wednesday 2 December 2026, 9:15 PM (evening)"."""
    now = datetime.now()
    h = now.hour
    part = "morning" if 5 <= h < 12 else "afternoon" if h < 17 else "evening" if h < 21 else "night"
    return f"{now:%A} {now.day} {now:%B %Y}, {now:%I:%M %p}".replace(", 0", ", ") + f" ({part})"


def add_sir_en(text: str) -> str:
    """English Jarvis lines end with "sir": "Done." -> "Done, sir.", "Which one?" -> "Which one, sir?"."""
    t = (text or "").strip()
    if not t or re.search(r"\bsir\b", t, re.IGNORECASE):
        return t
    end = t[-1] if t[-1] in ".?!" else "."
    body = t[:-1].rstrip(" ,") if t[-1] in ".?!" else t.rstrip(" ,")
    return f"{body}, sir{end}"


def add_sir(text: str) -> str:
    """JARVIS style for Leo's fixed lines: "जी, रोक दिया।" -> "जी सर, रोक दिया।"."""
    if "सर" in text:
        return text
    for start, new in (("जी ठीक है,", "ठीक है सर,"), ("जी ज़रूर,", "जी सर, ज़रूर,"), ("जी,", "जी सर,"),
                       ("माफ़ कीजिए,", "माफ़ कीजिए सर,")):
        if text.startswith(start):
            return new + text[len(start):]
    return text
NOT_SENT_SAY = "जी, ये भेज नहीं पाया। आप एक बार स्क्रीन देख लीजिए।"
NOT_SENT_SAY_EN = "I couldn't send that. Please check the screen."

ACKS = ["जी, अभी करता हूँ।", "जी, एक सेकंड।", "जी ज़रूर, करता हूँ।", "जी, देखता हूँ।"]
ACKS_EN = ["Right away.", "One moment.", "On it.", "Checking now."]
# When the user asked to read something out, say so ("I'm reading it")
READ_ACKS = ["जी, पढ़कर सुनाता हूँ।", "जी, एक सेकंड, पढ़ रहा हूँ।", "जी, देखकर बताता हूँ।"]
READ_ACKS_EN = ["Reading it now.", "One moment, checking that."]
_READ_WORDS = re.compile(
    r"\b(padh\w*|parh\w*|sunao|suna\s*do|read|kya\s+likha|kya\s+bhej\w*|last\s+message|"
    r"messages?\s+bata\w*|msg\s+bata\w*)\b|पढ़|पढ|सुनाओ|क्या लिखा",
    re.IGNORECASE)


def is_read_request(task: str) -> bool:
    return bool(_READ_WORDS.search(task or ""))
PHONE_TOOLS = {"open_app", "tap", "type_text", "scroll", "back", "home", "wait", "press_enter", "paste",
               "hotkey", "open_url"}


@dataclass
class Turn:
    user: str
    leo: str
    app: str = ""


class Conversation:
    """What was said recently, and until when a reply needs no wake word."""

    def __init__(self, max_turns: int = 4) -> None:
        self.turns: deque[Turn] = deque(maxlen=max(1, max_turns))
        self.follow_up_until = 0.0

    def add(self, user: str, leo: str, app: str = "") -> None:
        self.turns.append(Turn(user.strip()[:200], leo.strip()[:200], app))

    def context(self) -> str:
        lines = []
        for t in self.turns:
            lines.append(f"User: {t.user}")
            lines.append(f"Leo: {t.leo}" + (f"  (phone was on {t.app})" if t.app else ""))
        return "\n".join(lines)

    def in_follow_up(self) -> bool:
        return time.monotonic() < self.follow_up_until


def wav_seconds(audio_b64: str | None) -> float:
    if not audio_b64:
        return 0.0
    try:
        with wave.open(io.BytesIO(base64.b64decode(audio_b64))) as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return 0.0


class Agent:
    def __init__(self, cfg: Config, brain: Brain, voice: SarvamVoice, pc: Any = None) -> None:
        self.cfg = cfg
        self.brain = brain
        self.voice = voice
        self.pc = pc        # PcSpeaker: plays the voice on the PC instead of the phone
        self.last_spoken = ""   # Jarvis's latest line, to recognise its own echo in the mic
        self._cache: dict[str, str | None] = {}   # fixed phrases -> audio (saves Sarvam calls)

    def _on_pc(self, audio: str | None) -> bool:
        return bool(audio) and self.pc is not None and self.pc.available and self.cfg.speak_on == "pc"

    def _is_en(self) -> bool:
        return (self.cfg.reply_language or "hindi").strip().lower() == "english"

    async def say(self, phone: PhoneLink, text: str, cache: bool = False) -> float:
        """Speaks text (PC speakers or phone). Returns roughly how long it will play (seconds)."""
        if self.cfg.persona == "jarvis":
            if self._is_en():
                text = add_sir_en(text)
            else:
                text = add_sir(text)
        self.last_spoken = text
        if cache and text in self._cache:
            audio = self._cache[text]
        else:
            audio = await self.voice.synthesize(text)
            if cache and audio:
                self._cache[text] = audio
        if self._on_pc(audio):
            self.pc.play(audio)
            # The phone only shows the text ("pc": true = don't speak it there)
            await phone.send({"type": "speak", "text": text, "audio_b64": None, "pc": True})
            return max(0.0, self.pc.speaking_until - time.monotonic())
        await phone.send({"type": "speak", "text": text, "audio_b64": audio})
        return wav_seconds(audio) or len(text) * 0.07

    async def ask(self, phone: PhoneLink, question: str) -> bool:
        """Asks a yes/no question (voice on PC or phone) and waits for the answer."""
        self.last_spoken = question
        audio = await self.voice.synthesize(question)
        if self._on_pc(audio):
            self.pc.play(audio)
            return await phone.confirm(question, None, timeout=self.cfg.confirm_timeout, pc=True)
        return await phone.confirm(question, audio, timeout=self.cfg.confirm_timeout)

    async def _end(self, phone: PhoneLink, convo: Conversation | None, task: str, text: str,
                   ok: bool, app: str = "") -> bool:
        """Final reply of a turn: speak, remember, open the follow-up window."""
        seconds = await self.say(phone, text)
        await phone.send({"type": "done", "success": ok})
        if convo is not None:
            convo.add(task, text, app)
            convo.follow_up_until = time.monotonic() + seconds + self.cfg.follow_up_seconds
        return ok

    async def run(self, task: str, phone: PhoneLink, convo: Conversation | None = None,
                  device: str = "android") -> bool:
        """Runs one task to the end. Returns True on success."""
        en = self._is_en()
        guard = Guard(language=self.cfg.reply_language)
        ack_task: asyncio.Task | None = None
        app = ""
        try:
            await phone.status("Reading screen..." if en else "Screen dekh raha hoon...")
            obs = await phone.act("observe", {}, timeout=self.cfg.action_timeout)
            screen = obs.screen
            app = str(screen.get("app") or "")
            recent = convo.context() if convo else ""
            head = f"RECENT:\n{recent}\n\n" if recent else ""
            messages: list[dict[str, Any]] = [
                {"role": "system", "content": system_prompt(
                    self.cfg.persona, self.cfg.assistant_name, device, self.cfg.reply_language
                )},
                {"role": "user", "content": f"{head}TIME: {now_text()}\nTASK: {task}\n\n"
                                            f"{format_screen(screen)}"},
            ]
            sigs: list[str] = [signature(screen)]
            acked = False
            unsent_warned = False
            unliked_warned = False
            acks = (READ_ACKS_EN if is_read_request(task) else ACKS_EN) if en else (
                READ_ACKS if is_read_request(task) else ACKS
            )
            ack_task = asyncio.create_task(self._ack_later(phone, acks))

            for step in range(1, self.cfg.max_steps + 1):
                await phone.status(f"Step {step}: thinking..." if en else f"Step {step}: soch raha hoon...")
                reply = await self.brain.next(messages, on_status=phone.status)
                messages.append(reply.assistant_message)

                first = reply.tool_calls[0] if reply.tool_calls else None
                if not acked:
                    acked = True
                    if first is not None and (first.name in PHONE_TOOLS or first.name == "read_screen"):
                        # Phone work ahead: say "ok" now if the timer has not done it yet
                        if not ack_task.done():
                            ack_task.cancel()
                            asyncio.create_task(self._ack_now(phone, acks))
                    elif not ack_task.done():
                        ack_task.cancel()   # instant answer: no "ok" needed

                if first is None:
                    text = reply.content.strip() or ("Done." if en else "हो गया।")
                    return await self._end(phone, convo, task, text[:300], True, app)

                call = first
                for extra in reply.tool_calls[1:]:
                    messages.append(_tool_msg(extra.id, "SKIPPED: only one action per turn is allowed."))
                args = parse_args(call.arguments)
                log.info("step %d: %s %s", step, call.name, args)

                if call.name == "finish":
                    ok = bool(args.get("success", True))
                    wants_like = bool(_LIKE_TASK.search(task)) and "unlike" not in task.lower()
                    if ok and wants_like and not guard.liked and not unliked_warned:
                        unliked_warned = True
                        messages.append(_tool_msg(call.id, NOT_LIKED_YET))
                        continue
                    wants_send = guard.sharing or (is_send_request(task) and not is_read_request(task))
                    if ok and wants_send and not guard.send_tapped:
                        # The model says "sent" but Send was never tapped: don't let it claim that
                        if not unsent_warned:
                            unsent_warned = True
                            messages.append(_tool_msg(call.id, NOT_SENT_YET))
                            continue
                        return await self._end(phone, convo, task, NOT_SENT_SAY_EN if en else NOT_SENT_SAY, False, app)
                    fallback_say = ("Done." if ok else "I couldn't complete that.") if en else ("हो गया।" if ok else "ये नहीं हो पाया।")
                    text = str(args.get("say") or fallback_say)
                    return await self._end(phone, convo, task, text, ok, app)

                if call.name == "read_screen":
                    # Nothing to do on the phone: hand over the full text of the latest screen
                    messages.append(_tool_msg(
                        call.id, "TEXT ON SCREEN (top to bottom; in a chat the newest message is last):\n"
                                 + read_text(screen)))
                    continue

                if call.name not in PHONE_TOOLS:
                    messages.append(_tool_msg(call.id, f"ERROR: unknown tool '{call.name}'."))
                    continue

                decision = guard.check(call.name, args, screen)
                if not decision.allow:
                    log.info("blocked: %s", decision.reason)
                    messages.append(_tool_msg(call.id, f"BLOCKED: {decision.reason}"))
                    continue
                if decision.confirm_question:
                    question = decision.confirm_question
                    if self.cfg.persona == "jarvis":
                        question = ("Sir, " + question) if en else ("सर, " + question)
                    await phone.status(question)
                    yes = await self.ask(phone, question)
                    if not yes:
                        return await self._end(
                            phone, convo, task,
                            "Understood, cancelled." if en else "जी ठीक है, नहीं किया।", False, app
                        )

                await phone.status(_describe(call.name, args))
                el = find_element(screen, args.get("element_id")) or {}
                label_before = (el.get("text") or el.get("desc") or "").strip()
                obs = await phone.act(call.name, args, timeout=self.cfg.action_timeout)
                screen = obs.screen
                app = str(screen.get("app") or app)

                if self.cfg.speak_steps:
                    spoken = _spoken_update(call.name, args, label_before, obs.result)
                    if spoken:
                        await self.say(phone, spoken)

                _strip_old_screens(messages)
                messages.append(_tool_msg(call.id, f"RESULT: {obs.result}\n\n{format_screen(screen)}"))

                sigs.append(signature(screen))
                if len(sigs) >= STUCK_LIMIT and len(set(sigs[-STUCK_LIMIT:])) == 1 and call.name != "wait":
                    return await self._end(
                        phone, convo, task,
                        "I seem to be stuck here. Please check the screen." if en
                        else "यहाँ कुछ अटक गया है, आप एक बार स्क्रीन देख लीजिए।", False, app
                    )

            return await self._end(
                phone, convo, task,
                "This task took too many steps, so I stopped." if en
                else "ये काम बहुत लंबा खिंच गया, इसलिए मैंने रोक दिया।",
                False, app
            )

        except (BrainError, PhoneError) as e:
            log.warning("task failed: %s", e)
            await phone.send({"type": "error", "text": str(e)})
            return await self._end(
                phone, convo, task,
                "Sorry, something went wrong. Please say that again." if en
                else "माफ़ कीजिए, कुछ गड़बड़ हो गई। एक बार फिर बोलिए।",
                False, app
            )
        finally:
            if ack_task and not ack_task.done():
                ack_task.cancel()

    async def _ack_later(self, phone: PhoneLink, acks: list[str]) -> None:
        await asyncio.sleep(ACK_AFTER)
        await self._ack_now(phone, acks)

    async def _ack_now(self, phone: PhoneLink, acks: list[str]) -> None:
        if not self.cfg.say_ok_first:
            return
        try:
            await self.say(phone, random.choice(acks), cache=True)
        except Exception:
            pass


def _tool_msg(call_id: str, content: str) -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def _strip_old_screens(messages: list[dict[str, Any]]) -> None:
    """Keep only the newest screen in the history, to stay under Groq's tokens-per-minute limit."""
    for m in messages:
        content = m.get("content") or ""
        if m.get("role") in ("tool", "user") and SCREEN_MARK in content:
            m["content"] = content.split(SCREEN_MARK)[0] + "\n(old screen removed)"


def _spoken_update(name: str, args: dict[str, Any], label: str, result: str) -> str | None:
    """A very short Hindi sentence about the action that just happened (SPEAK_EACH_STEP=true)."""
    if result.startswith(("ERROR", "BLOCKED")):
        return "यह नहीं हो पाया, दूसरा तरीका देख रहा हूँ।"
    label = (label or "").split(" / ")[0].strip()[:40]
    if name == "open_app":
        return f"{args.get('app_name', 'ऐप')} खोल दिया।"
    if name == "tap":
        return f"{label} पर टैप किया।" if label else "टैप किया।"
    if name == "type_text":
        return f"\"{str(args.get('text', ''))[:60]}\" लिख दिया।"
    if name == "scroll":
        return "नीचे स्क्रॉल किया।" if args.get("direction") == "down" else "स्क्रॉल किया।"
    if name == "back":
        return "पीछे गया।"
    if name == "home":
        return "होम स्क्रीन पर आ गया।"
    return None  # wait: nothing to say


def _describe(name: str, args: dict[str, Any]) -> str:
    if name == "open_app":
        return f"{args.get('app_name')} khol raha hoon..."
    if name == "tap":
        return f"Tap kar raha hoon (#{args.get('element_id')})..."
    if name == "type_text":
        return "Type kar raha hoon..."
    if name == "scroll":
        return f"Scroll kar raha hoon..."
    if name == "hotkey":
        return f"Shortcut ({args.get('keys')})..."
    if name == "open_url":
        return "Website khol raha hoon..."
    return f"{name}..."
