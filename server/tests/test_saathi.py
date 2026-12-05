"""Offline tests: a scripted brain + the fake WhatsApp phone, through the real WebSocket endpoint.

Run:  python -m pytest -q
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

from fastapi.testclient import TestClient  # noqa: E402

from fake_phone import FakeWhatsApp  # noqa: E402
from saathi.brain import Brain, BrainReply, ToolCall  # noqa: E402
from saathi.config import Config  # noqa: E402
from saathi.guard import Guard, is_blocked_app, is_risky_label  # noqa: E402
from saathi.main import create_app  # noqa: E402
from saathi.screen import format_screen  # noqa: E402
from saathi.voice import SarvamVoice  # noqa: E402


class ScriptedBrain(Brain):
    """Returns a fixed list of tool calls, and records what it was shown."""

    def __init__(self, steps: list[tuple[str, dict]]) -> None:
        self.steps = list(steps)
        self.seen: list[list[dict]] = []

    async def next(self, messages, on_status=None) -> BrainReply:
        self.seen.append([dict(m) for m in messages])
        name, args = self.steps.pop(0)
        call = ToolCall(id=f"c{len(self.seen)}", name=name, arguments=json.dumps(args))
        return BrainReply(
            assistant_message={"role": "assistant", "content": "", "tool_calls": [
                {"id": call.id, "type": "function", "function": {"name": name, "arguments": call.arguments}}]},
            tool_calls=[call],
        )


WHATSAPP_STEPS = [
    ("open_app", {"app_name": "WhatsApp"}),
    ("tap", {"element_id": 2}),                       # Rahul Sharma
    ("type_text", {"element_id": 2, "text": "Main 10 minute late hoon"}),
    ("tap", {"element_id": 3}),                       # Send
    ("finish", {"success": True, "say": "राहुल को मैसेज भेज दिया।"}),
]


def _cfg(**kw) -> Config:
    kw.setdefault("groq_api_key", "x")
    kw.setdefault("smart_turn", False)
    return Config(**kw)


def _run(brain: Brain, task: str, confirm_yes: bool = True, token: str = "t0k", **cfg_kw):
    cfg = _cfg(token=token, **cfg_kw)
    app = create_app(cfg, brain=brain, voice=SarvamVoice(cfg))
    phone = FakeWhatsApp()
    events: list[dict] = []
    with TestClient(app) as client:
        with client.websocket_connect(f"/ws?token={token}") as ws:
            ws.send_json({"type": "command", "text": task})
            while True:
                msg = ws.receive_json()
                events.append(msg)
                if msg["type"] == "action":
                    result = phone.act(msg["name"], msg["input"])
                    ws.send_json({"type": "observation", "action_id": msg["id"],
                                  "result": result, "screen": phone.screen()})
                elif msg["type"] == "confirm":
                    ws.send_json({"type": "confirm_reply", "confirm_id": msg["id"], "yes": confirm_yes})
                elif msg["type"] == "done":
                    break
    return phone, events


def test_whatsapp_message_is_sent_after_confirmation():
    phone, events = _run(ScriptedBrain(WHATSAPP_STEPS), "Rahul ko bolo late hoon")
    assert phone.sent == ["Main 10 minute late hoon"]
    confirms = [e for e in events if e["type"] == "confirm"]
    assert len(confirms) == 1 and "Main 10 minute late hoon" in confirms[0]["text"]
    assert events[-1] == {"type": "done", "success": True}
    assert any(e["type"] == "speak" and "राहुल" in e["text"] for e in events)


def test_talks_like_a_person_by_default():
    """Quick 'ok', then silence while working, then the result. No commentary on every tap."""
    from saathi.agent import ACKS
    _, events = _run(ScriptedBrain(WHATSAPP_STEPS), "Rahul ko bolo late hoon")
    spoken = [e["text"] for e in events if e["type"] == "speak"]
    assert spoken[0] in ACKS
    assert spoken[-1] == "राहुल को मैसेज भेज दिया।"
    assert not any("टैप किया" in t or "खोल दिया" in t for t in spoken)


def test_reading_is_acknowledged_politely():
    from saathi.agent import ACKS, READ_ACKS, is_read_request
    brain = ScriptedBrain([("read_screen", {}),
                           ("finish", {"success": True, "say": "जी, Rahul ने लिखा है: लेट हो जाऊँगा।"})])
    _, events = _run(brain, "last message batao kya likha hai")
    spoken = [e["text"] for e in events if e["type"] == "speak"]
    assert spoken[0] in READ_ACKS                    # "जी, पढ़कर सुनाता हूँ।"
    assert spoken[-1].startswith("जी, Rahul ने लिखा है")
    assert all(a.startswith("जी") for a in ACKS + READ_ACKS)
    for t in ["messages padho", "Rahul ka msg padhke sunao", "is post mein kya likha hai", "पढ़ो"]:
        assert is_read_request(t), t
    for t in ["WhatsApp kholo", "Rahul ko bolo late hoon", "gaana chalao"]:
        assert not is_read_request(t), t


def test_small_talk_gets_no_ok_first():
    brain = ScriptedBrain([("finish", {"success": True, "say": "मैं ठीक हूँ, आप बताइए?"})])
    _, events = _run(brain, "kaise ho")
    spoken = [e["text"] for e in events if e["type"] == "speak"]
    assert spoken == ["मैं ठीक हूँ, आप बताइए?"]


def test_each_step_is_spoken_when_turned_on():
    _, events = _run(ScriptedBrain(WHATSAPP_STEPS), "Rahul ko bolo late hoon", speak_steps=True)
    spoken = [e["text"] for e in events if e["type"] == "speak"]
    assert spoken[1] == "WhatsApp खोल दिया।"
    assert "Rahul Sharma पर टैप किया।" in spoken
    assert "\"Main 10 minute late hoon\" लिख दिया।" in spoken
    assert "Send पर टैप किया।" in spoken
    assert spoken[-1] == "राहुल को मैसेज भेज दिया।"


def test_declined_confirmation_sends_nothing():
    phone, events = _run(ScriptedBrain(WHATSAPP_STEPS), "Rahul ko bolo late hoon", confirm_yes=False)
    assert phone.sent == []
    assert events[-1] == {"type": "done", "success": False}


def test_banking_app_is_blocked():
    brain = ScriptedBrain([("open_app", {"app_name": "PhonePe"}),
                           ("finish", {"success": False, "say": "नहीं कर सकता।"})])
    _, events = _run(brain, "PhonePe kholo")
    assert not any(e["type"] == "action" and e["name"] == "open_app" for e in events)
    last_tool = [m for m in brain.seen[-1] if m["role"] == "tool"][-1]
    assert last_tool["content"].startswith("BLOCKED")


def test_wrong_token_is_rejected():
    cfg = _cfg(token="right")
    app = create_app(cfg, brain=ScriptedBrain([]), voice=SarvamVoice(cfg))
    with TestClient(app) as client:
        try:
            with client.websocket_connect("/ws?token=wrong") as ws:
                ws.receive_json()
            raise AssertionError("connection should have been closed")
        except Exception as e:  # starlette raises WebSocketDisconnect
            assert "4401" in repr(e) or "WebSocketDisconnect" in type(e).__name__


def test_old_screens_are_removed_from_history():
    brain = ScriptedBrain(WHATSAPP_STEPS)
    _run(brain, "Rahul ko bolo late hoon")
    last_call = brain.seen[-1]
    screens = [m for m in last_call if "SCREEN app=" in (m.get("content") or "")]
    assert len(screens) == 1  # only the newest screen is sent to the model


class FakeVoice(SarvamVoice):
    """Transcribe = decode the 'wav' bytes as text, so tests can 'speak' any sentence."""

    @property
    def enabled(self) -> bool:
        return True

    async def transcribe(self, wav_bytes: bytes) -> str:
        return wav_bytes.decode("utf-8")

    async def synthesize(self, text: str):
        return None


def _say(ws, text: str, handsfree: bool = True, wake: bool | None = None, during_speech: bool = False):
    import base64
    msg = {"type": "audio", "wav_b64": base64.b64encode(text.encode()).decode(), "handsfree": handsfree}
    if wake is not None:
        msg["wake"] = wake
    if during_speech:
        msg["during_speech"] = True
    ws.send_json(msg)


def _voice_session(brain: Brain, utterances: list[str], answers: list[str], wake: bool | None = None):
    """Speaks utterances in order; when a confirm arrives, speaks the next answer."""
    cfg = _cfg(token="t")
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    phone = FakeWhatsApp()
    events: list[dict] = []
    answers = list(answers)
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            for u in utterances:
                _say(ws, u, wake=wake)
            while True:
                msg = ws.receive_json()
                events.append(msg)
                if msg["type"] == "action":
                    result = phone.act(msg["name"], msg["input"])
                    ws.send_json({"type": "observation", "action_id": msg["id"],
                                  "result": result, "screen": phone.screen()})
                elif msg["type"] == "confirm":
                    _say(ws, answers.pop(0), wake=wake)
                elif msg["type"] == "done":
                    break
                elif msg["type"] == "transcript" and msg.get("ignored") and not answers and len(events) > 3:
                    break
    return phone, events


def test_handsfree_wake_word_and_spoken_yes():
    phone, events = _voice_session(ScriptedBrain(WHATSAPP_STEPS),
                                   ["Leo, Rahul ko bolo late hoon"], ["हाँ, भेज दो"])
    assert phone.sent == ["Main 10 minute late hoon"]
    assert any(e["type"] == "confirm_closed" for e in events)


def test_handsfree_spoken_no_sends_nothing():
    phone, _ = _voice_session(ScriptedBrain(WHATSAPP_STEPS),
                              ["leo Rahul ko bolo late hoon"], ["nahi"])
    assert phone.sent == []


def test_handsfree_without_wake_word_is_ignored():
    cfg = _cfg(token="t")
    brain = ScriptedBrain(WHATSAPP_STEPS)
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "Rahul ko bolo late hoon")
            msg = ws.receive_json()
    assert msg == {"type": "transcript", "text": "Rahul ko bolo late hoon", "ignored": True}
    assert brain.seen == []


def test_handsfree_wake_word_off_runs_every_sentence():
    phone, _ = _voice_session(ScriptedBrain(WHATSAPP_STEPS),
                              ["Rahul ko bolo late hoon"], ["haan"], wake=False)
    assert phone.sent == ["Main 10 minute late hoon"]


def test_push_to_talk_audio_needs_no_wake_word():
    cfg = _cfg(token="t")
    brain = ScriptedBrain([("finish", {"success": True, "say": "ठीक"})])
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "Settings kholo", handsfree=False)
            phone = FakeWhatsApp()
            while True:
                msg = ws.receive_json()
                if msg["type"] == "action":
                    ws.send_json({"type": "observation", "action_id": msg["id"],
                                  "result": phone.act(msg["name"], msg["input"]), "screen": phone.screen()})
                elif msg["type"] == "done":
                    break
    assert len(brain.seen) == 1


def test_voice_command_parsing():
    from saathi.voice_commands import is_stop, strip_wake, yes_no
    assert strip_wake("Leo, WhatsApp kholo") == "WhatsApp kholo"
    assert strip_wake("लियो व्हाट्सएप खोलो") == "व्हाट्सएप खोलो"
    assert strip_wake("Leo") == ""
    assert strip_wake("WhatsApp kholo") is None
    assert strip_wake("Hello Liyo, mera WhatsApp khol do.") == "mera WhatsApp khol do"
    assert strip_wake("Hey Lio Himanshu ko search karo") == "Himanshu ko search karo"
    assert strip_wake("Mera WhatsApp khol do.") is None
    # everyday Hindi that sounds close must NOT wake it
    assert strip_wake("Le lo, yeh paani le lo") is None
    assert strip_wake("Le aao bazaar se doodh") is None
    assert strip_wake("Saathi, WhatsApp kholo") is None   # old name no longer used
    assert yes_no("haan bhej do") is True
    assert yes_no("नहीं") is False
    assert yes_no("nahi") is False      # contains "ha" but must be no
    assert yes_no("kya?") is None
    assert is_stop("ruko")
    assert is_stop("बस करो")
    assert not is_stop("Rahul ko bolo ruko mat aana aaj office mein meeting hai")


def _drive(ws, phone, until_done: int = 1, then=None):
    """Answers phone actions until `until_done` 'done' messages arrived. `then(n)` runs after done n."""
    events, done = [], 0
    while done < until_done:
        msg = ws.receive_json()
        events.append(msg)
        if msg["type"] == "action":
            ws.send_json({"type": "observation", "action_id": msg["id"],
                          "result": phone.act(msg["name"], msg["input"]), "screen": phone.screen()})
        elif msg["type"] == "done":
            done += 1
            if then:
                then(done)
    return events


def _task_text(seen_call: list[dict]) -> str:
    return [m for m in seen_call if m["role"] == "user"][0]["content"]


def test_unclear_answer_is_asked_again_by_voice():
    cfg = _cfg(token="t")
    app = create_app(cfg, brain=ScriptedBrain(WHATSAPP_STEPS), voice=FakeVoice(cfg))
    phone = FakeWhatsApp()
    asked_again = False
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "Leo, Rahul ko bolo late hoon")
            while True:
                msg = ws.receive_json()
                if msg["type"] == "action":
                    ws.send_json({"type": "observation", "action_id": msg["id"],
                                  "result": phone.act(msg["name"], msg["input"]), "screen": phone.screen()})
                elif msg["type"] == "confirm":
                    _say(ws, "kya bola?")                 # neither yes nor no
                elif msg["type"] == "speak" and msg["text"] == "जी, हाँ या ना बोलिए।":
                    asked_again = True
                    _say(ws, "haan")
                elif msg["type"] == "done":
                    break
    assert asked_again
    assert phone.sent == ["Main 10 minute late hoon"]


def test_follow_up_needs_no_wake_word_and_remembers():
    """Leo asks a question; the answer (without "Leo") continues the conversation."""
    brain = ScriptedBrain([
        ("finish", {"success": False, "say": "किसे मैसेज करना है?"}),
        ("finish", {"success": True, "say": "ठीक है।"}),
    ])
    cfg = _cfg(token="t")
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "Leo, ek message bhejna hai")
            _drive(ws, FakeWhatsApp(), 2, then=lambda n: n == 1 and _say(ws, "Rahul ko"))
    assert len(brain.seen) == 2
    second = _task_text(brain.seen[1])
    assert "TASK: Rahul ko" in second
    assert "RECENT:" in second and "ek message bhejna hai" in second and "किसे मैसेज करना है?" in second


def test_after_follow_up_window_wake_word_is_needed_again():
    brain = ScriptedBrain([("finish", {"success": True, "say": "जी।"})])
    cfg = _cfg(token="t", follow_up_seconds=-100)
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "Leo, hello")
            _drive(ws, FakeWhatsApp(), 1)
            _say(ws, "Rahul ko bolo late hoon")
            msg = ws.receive_json()
            while msg["type"] != "transcript":
                msg = ws.receive_json()
    assert msg.get("ignored") is True
    assert len(brain.seen) == 1


def test_paused_mid_sentence_waits_and_joins_the_rest():
    brain = ScriptedBrain([("finish", {"success": True, "say": "ठीक है।"})])
    cfg = _cfg(token="t")
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "Leo, Rahul ko bolo ki")            # ends on "ki": not finished
            first = ws.receive_json()
            ws.send_json({"type": "vad", "speaking": True})   # user goes on speaking
            _say(ws, "main 10 minute late hoon")
            _drive(ws, FakeWhatsApp(), 1)
    assert first == {"type": "transcript", "text": "Leo, Rahul ko bolo ki ..."}
    assert "TASK: Rahul ko bolo ki main 10 minute late hoon" in _task_text(brain.seen[0])


def test_paused_sentence_runs_alone_if_nothing_follows(monkeypatch):
    import saathi.main as m
    monkeypatch.setattr(m, "TURN_WAIT", 0.2)
    brain = ScriptedBrain([("finish", {"success": True, "say": "ठीक है।"})])
    cfg = _cfg(token="t")
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "Leo, WhatsApp kholo aur")
            _drive(ws, FakeWhatsApp(), 1)
    assert "TASK: WhatsApp kholo aur" in _task_text(brain.seen[0])


def test_interrupting_leo_while_it_talks():
    """While Leo talks only clear intent counts; random words (maybe its own echo) are ignored."""
    cfg = _cfg(token="t")
    app = create_app(cfg, brain=ScriptedBrain([]), voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "WhatsApp band kar diya", during_speech=True)   # ignored
            _say(ws, "Leo ruko", during_speech=True)
            msg = ws.receive_json()
    assert msg == {"type": "stop_audio"}


def test_follow_up_said_over_leos_reply_is_taken():
    """Real case: the user starts the next command while Leo is still saying 'Instagram खुल गया'."""
    brain = ScriptedBrain([
        ("finish", {"success": True, "say": "जी, Instagram खुल गया।"}),
        ("finish", {"success": False, "say": "जी, किसको reply करना है?"}),
    ])
    cfg = _cfg(token="t")
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "Leo, mera Instagram khol do")
            events = _drive(ws, FakeWhatsApp(), 2, then=lambda n: n == 1 and _say(
                ws, "Ismein chat open kar do aur mere doston ko reply dena hai", during_speech=True))
    assert {"type": "stop_audio"} in events
    assert "TASK: Ismein chat open kar do" in _task_text(brain.seen[1])


def test_leos_own_echo_in_follow_up_is_ignored():
    from saathi.main import looks_like_echo
    assert looks_like_echo("जी Instagram खुल गया", "जी, Instagram खुल गया।")
    assert not looks_like_echo("Ismein chat open kar do aur reply karo", "जी, Instagram खुल गया।")
    brain = ScriptedBrain([("finish", {"success": True, "say": "जी, Instagram खुल गया।"})])
    cfg = _cfg(token="t")
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "Leo, mera Instagram khol do")
            _drive(ws, FakeWhatsApp(), 1)
            _say(ws, "जी Instagram खुल गया", during_speech=True)   # echo: ignored
            _say(ws, "Leo ruko", during_speech=True)                # marker: proves the echo was skipped
            msg = ws.receive_json()
    assert msg == {"type": "stop_audio"}
    assert len(brain.seen) == 1


def test_brain_switches_model_when_one_is_rate_limited():
    import asyncio
    import httpx
    import openai
    from saathi.brain import GroqBrain

    cfg = _cfg(groq_model="m1", groq_fallback_models=("m2",))
    brain = GroqBrain(cfg)
    asked: list[str] = []

    class Msg:
        content, tool_calls = "hi", None

    class Resp:
        choices = [type("C", (), {"message": Msg()})()]

    async def create(**kw):
        asked.append(kw["model"])
        if kw["model"] == "m1":
            req = httpx.Request("POST", "https://api.groq.com/x")
            raise openai.RateLimitError("limit", response=httpx.Response(429, request=req,
                                        headers={"retry-after": "30"}), body=None)
        return Resp()

    client = brain._get_client()
    client.chat.completions.create = create
    asyncio.run(brain.next([{"role": "user", "content": "x"}]))
    asyncio.run(brain.next([{"role": "user", "content": "y"}]))
    assert asked == ["m1", "m2", "m2"]      # m1 is skipped while it cools down
    assert brain.last_model == "m2"


def test_read_text_gives_full_messages_newest_last():
    from saathi.screen import read_text
    long_msg = "Kal ki meeting 10 baje hai, please time pe aa jana aur laptop bhi le aana " * 2
    screen = {"app": "com.whatsapp", "elements": [
        {"id": 1, "text": "Rahul Sharma", "click": True, "res": "conversation_contact_name"},
        {"id": 2, "text": "Theek hai", "res": "message_text"},
        {"id": 3, "text": long_msg.strip(), "res": "message_text"},
        {"id": 4, "text": "", "hint": "Message", "edit": True, "res": "entry"}]}
    text = read_text(screen)
    assert long_msg.strip() in text                       # not cut to 35 characters
    assert text.strip().splitlines()[-1].startswith("- Kal ki meeting")   # newest is last
    assert "entry" not in text                            # the typing box is not a message
    assert len(format_screen(screen)) < len(text)          # normal steps stay short


def test_read_text_tells_sent_and_received_apart():
    from saathi.screen import read_text
    screen = {"app": "com.whatsapp", "elements": [
        {"id": 1, "text": "Bhai kahan ho?", "res": "message_text", "b": "60,400,420,460"},
        {"id": 2, "text": "Bas nikal raha hoon", "res": "message_text", "b": "560,500,960,560"},
        {"id": 3, "text": "10:05 am", "res": "date", "b": "860,560,960,590"},
        {"id": 4, "text": "", "hint": "Message", "edit": True, "b": "40,2000,1040,2100"}]}
    text = read_text(screen)
    assert "- Bhai kahan ho?  (message_text, received)" in text
    assert "- Bas nikal raha hoon  (message_text, sent by you)" in text
    assert "- 10:05 am  (date)" in text            # times are not messages


def test_read_text_keeps_the_newest_when_too_long():
    from saathi import screen as sc
    elements = [{"id": i, "text": f"message number {i} " + "x" * 80, "res": "message_text"} for i in range(60)]
    text = sc.read_text({"app": "com.whatsapp", "elements": elements})
    assert "message number 59" in text and "message number 0 " not in text
    assert text.startswith("- (older text above not included")


def test_last_message_is_read_from_the_full_screen_text():
    brain = ScriptedBrain([("read_screen", {}),
                           ("finish", {"success": True, "say": "Rahul ने लिखा है: लेट हो जाऊँगा।"})])
    _, events = _run(brain, "Rahul ka last message batao")
    tool_msgs = [m for m in brain.seen[1] if m["role"] == "tool"]
    assert tool_msgs[-1]["content"].startswith("TEXT ON SCREEN")
    assert not any(e["type"] == "action" and e["name"] == "read_screen" for e in events)  # server-side only
    assert events[-1] == {"type": "done", "success": True}


def test_screen_is_short():
    screen = {"app": "com.whatsapp", "elements": [
        {"id": 1, "text": "Rahul Sharma", "click": True, "res": "com.whatsapp:id/conversations_row_contact_name"},
        {"id": 2, "text": "", "desc": "", "click": True, "res": "com.whatsapp:id/send"}]}
    text = format_screen(screen)
    assert '[1] "Rahul Sharma" tap' in text and "conversations_row" not in text
    assert '[2] "" tap id=send' in text


def test_smart_turn_model_runs():
    import numpy as np
    from saathi.turn import SmartTurn
    st = SmartTurn()
    if not st.available:
        import pytest
        pytest.skip("Smart Turn model or onnxruntime not installed")
    p = st.finished_probability(np.zeros(16000, dtype=np.float32))
    assert 0.0 <= p <= 1.0


def test_spoken_numbers_become_digits():
    from saathi.numbers import words_to_digits as w
    assert w("main paintalis minute mein aaunga") == "main 45 minute mein aaunga"
    assert w("ek sau bees rupaye") == "120 rupaye"
    assert w("do hazaar pachis likho") == "2025 likho"
    assert w("do lakh pachas hazaar") == "250000"
    assert w("mera number nau aath saat chhah paanch hai") == "mera number 98765 hai"
    assert w("write forty five minutes") == "write 45 minutes"
    assert w("one hundred and twenty") == "120"
    assert w("पैंतालीस मिनट, दो हज़ार पच्चीस") == "45 मिनट, 2025"
    # everyday words that are also small numbers must stay as they are
    for same in ["Mummy ko bhej do ek message", "main saath mein aaunga", "Amit Das ko call karo",
                 "this one is fine", "haan bhej do", "Leo 45 minute"]:
        assert w(same) == same


def test_handsfree_spoken_number_is_used_as_digits():
    cfg = _cfg(token="t")
    brain = ScriptedBrain([("finish", {"success": True, "say": "ठीक"})])
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "Leo, Rahul ko likho main paintalis minute late hoon")
            transcript = ws.receive_json()
            phone = FakeWhatsApp()
            while True:
                msg = ws.receive_json()
                if msg["type"] == "action":
                    ws.send_json({"type": "observation", "action_id": msg["id"],
                                  "result": phone.act(msg["name"], msg["input"]), "screen": phone.screen()})
                elif msg["type"] == "done":
                    break
    assert transcript["text"] == "Leo, Rahul ko likho main 45 minute late hoon"
    task = [m for m in brain.seen[0] if m["role"] == "user"][0]["content"]
    assert "45 minute" in task and "paintalis" not in task


def test_guard_rules():
    assert is_blocked_app("com.phonepe.app")
    assert is_blocked_app("Google Pay")
    assert not is_blocked_app("WhatsApp")
    assert not is_blocked_app("Settings")
    assert is_risky_label("Send")
    assert is_risky_label("भेजें")
    assert not is_risky_label("Sender info")
    g = Guard()
    screen = {"app": "com.example", "elements": [{"id": 1, "text": "", "edit": True, "pwd": True}]}
    assert not g.check("type_text", {"element_id": 1, "text": "x"}, screen).allow


def test_guard_judges_buttons_by_their_visible_name():
    g = Guard()
    screen = {"app": "com.linkedin.android", "elements": [
        {"id": 1, "text": "Ravi Kumar shared his new job", "click": True, "res": "feed_post_card"},
        {"id": 2, "text": "", "desc": "Like", "click": True, "res": "feed_like_button"},
        {"id": 3, "text": "Repost", "click": True},
        {"id": 4, "text": "", "click": True, "res": "send_button"}]}
    assert g.check("tap", {"element_id": 1}, screen).confirm_question is None    # opening a post
    assert g.check("tap", {"element_id": 2}, screen).confirm_question is None    # like: no question
    assert g.check("tap", {"element_id": 3}, screen).confirm_question            # repost is public
    assert g.check("tap", {"element_id": 4}, screen).confirm_question            # icon-only send


def test_guard_share_reel_asks_once_with_the_persons_name():
    g = Guard()
    reel = {"app": "com.instagram.android", "elements": [
        {"id": 1, "desc": "Like", "click": True}, {"id": 2, "desc": "Comment", "click": True},
        {"id": 3, "desc": "Share", "click": True}, {"id": 4, "text": "Kesariya cover by anu"}]}
    sheet = {"app": "com.instagram.android", "elements": [
        {"id": 10, "text": "", "hint": "Search", "edit": True, "click": True},
        {"id": 11, "text": "Rahul Sharma", "click": True},
        {"id": 12, "text": "Add to story", "click": True},
        {"id": 13, "text": "Send", "click": True},
        # the reel behind the sheet can still be in the tree
        {"id": 1, "desc": "Like", "click": True}, {"id": 2, "desc": "Comment", "click": True}]}
    assert g.check("tap", {"element_id": 3}, reel).confirm_question is None     # just opens the list
    assert g.check("type_text", {"element_id": 10, "text": "Rahul"}, sheet).allow
    assert g.check("tap", {"element_id": 11}, sheet).confirm_question is None   # picking a person
    assert g.check("tap", {"element_id": 13}, sheet).confirm_question == 'Ye "Rahul Sharma" ko bhej doon?'
    sheet["elements"].append({"id": 14, "text": "WhatsApp", "click": True})
    assert g.check("tap", {"element_id": 12}, sheet).confirm_question == 'Kya main ise "Add to story" pe share karun?'
    assert g.check("tap", {"element_id": 14}, sheet).confirm_question == 'Kya main ise "WhatsApp" pe share karun?'


class FakeInstagram:
    REEL = [{"id": 1, "desc": "Like", "click": True}, {"id": 2, "desc": "Comment", "click": True},
            {"id": 3, "desc": "Share", "click": True}]
    SHEET = [{"id": 11, "text": "Neha Singh", "click": True}, {"id": 13, "text": "Send", "click": True}]

    def __init__(self) -> None:
        self.elements = self.REEL
        self.sent_to: list[str] = []
        self.picked = ""

    def act(self, name, args):
        el = {e["id"]: e for e in self.elements}.get(args.get("element_id"), {})
        label = el.get("text") or el.get("desc") or ""
        if name == "tap" and label == "Share":
            self.elements = self.SHEET
        elif name == "tap" and label == "Neha Singh":
            self.picked = label
        elif name == "tap" and label == "Send":
            self.sent_to.append(self.picked)
        return "OK"

    def screen(self):
        return {"app": "com.instagram.android", "elements": self.elements}


def _run_instagram(steps, task="isko Neha ko bhej do"):
    cfg = _cfg(token="t")
    brain = ScriptedBrain(steps)
    app = create_app(cfg, brain=brain, voice=SarvamVoice(cfg))
    phone, events = FakeInstagram(), []
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            ws.send_json({"type": "command", "text": task})
            while True:
                msg = ws.receive_json()
                events.append(msg)
                if msg["type"] == "action":
                    ws.send_json({"type": "observation", "action_id": msg["id"],
                                  "result": phone.act(msg["name"], msg["input"]), "screen": phone.screen()})
                elif msg["type"] == "confirm":
                    ws.send_json({"type": "confirm_reply", "confirm_id": msg["id"], "yes": True})
                elif msg["type"] == "done":
                    break
    return phone, events, brain


def test_share_reel_sends_after_one_yes():
    phone, events, _ = _run_instagram([
        ("tap", {"element_id": 3}), ("tap", {"element_id": 11}), ("tap", {"element_id": 13}),
        ("finish", {"success": True, "say": "जी, Neha को भेज दिया।"})])
    assert phone.sent_to == ["Neha Singh"]
    assert [e["text"] for e in events if e["type"] == "confirm"] == ['Ye "Neha Singh" ko bhej doon?']


def test_share_cannot_claim_sent_without_tapping_send():
    """Seen with the real model: it picked Neha and said "sent" without tapping Send."""
    phone, events, brain = _run_instagram([
        ("tap", {"element_id": 3}), ("tap", {"element_id": 11}),
        ("finish", {"success": True, "say": "जी, Neha को भेज दिया।"}),   # lie 1: pushed back
        ("tap", {"element_id": 13}),                                       # now it really sends
        ("finish", {"success": True, "say": "जी, Neha को भेज दिया।"})])
    assert phone.sent_to == ["Neha Singh"]
    assert "NOT DONE" in brain.seen[3][-1]["content"]
    phone, events, _ = _run_instagram([
        ("tap", {"element_id": 3}), ("tap", {"element_id": 11}),
        ("finish", {"success": True, "say": "जी, भेज दिया।"}),
        ("finish", {"success": True, "say": "जी, भेज दिया।"})])          # lies again: Leo says so
    assert phone.sent_to == []
    spoken = [e["text"] for e in events if e["type"] == "speak"]
    assert spoken[-1] == "जी, ये भेज नहीं पाया। आप एक बार स्क्रीन देख लीजिए।"
    assert events[-1] == {"type": "done", "success": False}


def test_guard_allows_only_one_like_tap_per_task():
    """Real phone: LinkedIn Like was tapped 3 times (like, unlike, like) in one task."""
    g = Guard()
    feed = {"app": "com.linkedin.android", "elements": [
        {"id": 28, "desc": "React Like", "click": True}, {"id": 29, "text": "Comment", "click": True}]}
    assert g.check("tap", {"element_id": 28}, feed).allow
    second = g.check("tap", {"element_id": 28}, feed)
    assert not second.allow and "already tapped Like" in second.reason
    assert Guard().check("tap", {"element_id": 29}, feed).allow     # other buttons are unaffected


def test_cannot_claim_liked_without_tapping_like():
    """Local model: said "Like कर दिया" without tapping Like."""
    brain = ScriptedBrain([
        ("finish", {"success": True, "say": "जी सर, लाइक कर दिया।"}),   # pushed back
        ("finish", {"success": True, "say": "जी सर, लाइक कर दिया।"}),
    ])
    _run(brain, "pehli post like karo")
    assert any("NOT DONE" in (m.get("content") or "") for m in brain.seen[1])


def test_selected_state_is_shown_to_the_model():
    from saathi.screen import format_screen
    text = format_screen({"app": "x", "elements": [{"id": 1, "desc": "Like", "click": True, "selected": True}]})
    assert "selected" in text


def test_whatsapp_cannot_claim_sent_after_only_typing():
    """Real phone: "Himanshu ko hello likh ke bhej do" typed hello and said "भेज दिया" without Send."""
    steps = [
        ("open_app", {"app_name": "WhatsApp"}),
        ("tap", {"element_id": 2}),
        ("type_text", {"element_id": 2, "text": "hello"}),
        ("finish", {"success": True, "say": "जी, भेज दिया।"}),     # pushed back: Send not tapped
        ("tap", {"element_id": 3}),                                # Send (asks first)
        ("finish", {"success": True, "say": "जी, भेज दिया।"}),
    ]
    brain = ScriptedBrain(steps)
    phone, events = _run(brain, "Rahul ko hello likh ke bhej do")
    assert phone.sent == ["hello"]
    assert any("NOT DONE" in (m.get("content") or "") for m in brain.seen[4])


def test_reading_a_message_is_not_treated_as_sending():
    brain = ScriptedBrain([("finish", {"success": True, "say": "Rahul ने लिखा है: hi"})])
    _, events = _run(brain, "Rahul ne kya bheja batao")
    assert [e["text"] for e in events if e["type"] == "speak"][-1] == "Rahul ने लिखा है: hi"


def test_guard_paste_and_copy_link():
    g = Guard()
    chat = {"app": "com.whatsapp", "elements": [
        {"id": 1, "text": "", "hint": "Message", "edit": True}, {"id": 2, "desc": "Send", "click": True}]}
    empty = g.check("type_text", {"element_id": 1, "text": ""}, chat)
    assert not empty.allow and "paste" in empty.reason
    assert g.check("paste", {"element_id": 1}, chat).allow
    assert g.check("tap", {"element_id": 2}, chat).confirm_question == 'Message "copy kiya hua link" bhej doon?'
    sheet = {"app": "com.instagram.android", "elements": [{"id": 5, "text": "Copy link", "click": True}]}
    g2 = Guard()
    assert g2.check("tap", {"element_id": 5}, sheet).confirm_question is None   # copying sends nothing
    assert g2.send_tapped


def test_snapchat_send_to_asks_once_with_friend_name():
    g = Guard()
    camera = {"app": "com.snapchat.android", "elements": [{"id": 1, "desc": "Send To", "click": True}]}
    friends = {"app": "com.snapchat.android", "elements": [
        {"id": 5, "text": "My Story", "click": True}, {"id": 6, "text": "Gagan", "click": True},
        {"id": 7, "desc": "Send", "click": True}]}
    assert g.check("tap", {"element_id": 1}, camera).confirm_question is None   # opens the list
    assert g.check("tap", {"element_id": 6}, friends).confirm_question is None
    assert g.check("tap", {"element_id": 7}, friends).confirm_question == 'Ye "Gagan" ko bhej doon?'
    g2 = Guard(); g2.sharing = True
    assert g2.check("tap", {"element_id": 5}, friends).confirm_question   # My Story is public: ask


def test_jarvis_name_and_wake_word():
    from saathi.brain import system_prompt
    from saathi.voice_commands import set_wake_name, strip_wake
    try:
        set_wake_name("Jarvis")
        assert strip_wake("Jarvis, WhatsApp kholo") == "WhatsApp kholo"
        assert strip_wake("जार्विस व्हाट्सएप खोलो") == "व्हाट्सएप खोलो"
        assert strip_wake("Hey Jar vis Instagram kholo") == "Instagram kholo"   # split by speech-to-text
        assert strip_wake("Leo, WhatsApp kholo") is None                        # old name no longer wakes
        # heard from the PC mic: the name written another way must still wake it
        assert strip_wake("Hello Javis.") == ""
        assert strip_wake("Hejaalis.") == ""
        assert strip_wake("Jaarwis, who are you?") == "who are you"
        assert strip_wake("Hey Jarvees what time is it") == "what time is it"
        # ordinary words that start with j must not wake it
        assert strip_wake("Jaise hi main ghar pahuncha") is None
        assert strip_wake("James is here") is None
        assert strip_wake("Jis din tum aaoge") is None
    finally:
        set_wake_name("Leo")
    prompt = system_prompt("jarvis", "Jarvis")
    assert prompt.startswith("You are Jarvis") and "Leo" not in prompt


def test_jarvis_voice_effect_keeps_a_valid_wav():
    import base64, io, math, struct, wave
    from saathi import effects
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 20))) for i in range(22050)))
    src = base64.b64encode(buf.getvalue()).decode()
    out = effects.apply("jarvis", src)
    assert out != src
    with wave.open(io.BytesIO(base64.b64decode(out))) as w:
        assert w.getframerate() == 22050 and w.getnframes() == 22050
    assert effects.apply("none", src) == src
    assert effects.apply("jarvis", "not audio") == "not audio"      # never loses the voice


def test_task_message_has_the_time():
    brain = ScriptedBrain([("finish", {"success": True, "say": "शुभ संध्या सर।"})])
    _run(brain, "hello")
    assert "TIME: " in _task_text(brain.seen[0])


class FakePc:
    """Stands in for the PC speakers."""
    available = True

    def __init__(self, busy: bool = False) -> None:
        self.played: list[str] = []
        self.stopped = 0
        self.busy = busy
        self.speaking_until = 0.0

    def play(self, audio):
        self.played.append(audio)
        return 1.0

    def stop(self):
        self.stopped += 1

    def is_speaking(self, at=None, margin=0.4):
        return self.busy


class AudioVoice(FakeVoice):
    async def synthesize(self, text: str):
        return "UklGRg=="   # any non-empty "audio"


def test_voice_plays_on_pc_and_phone_only_shows_text():
    cfg = _cfg(token="t", speak_on="pc")
    pc = FakePc()
    brain = ScriptedBrain([("finish", {"success": True, "say": "जी सर, हो गया।"})])
    app = create_app(cfg, brain=brain, voice=AudioVoice(cfg), pc=pc)
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            ws.send_json({"type": "command", "text": "hello"})
            events = _drive(ws, FakeWhatsApp(), 1)
    speaks = [e for e in events if e["type"] == "speak"]
    assert speaks and all(e.get("pc") and e["audio_b64"] is None for e in speaks)
    assert pc.played


def test_echo_of_the_question_from_pc_is_not_a_yes():
    """PC speakers: the mic hears "... bhej doon?" (which contains "bhej") while it plays."""
    cfg = _cfg(token="t", speak_on="pc")
    pc = FakePc(busy=True)
    app = create_app(cfg, brain=ScriptedBrain(WHATSAPP_STEPS), voice=AudioVoice(cfg), pc=pc)
    phone = FakeWhatsApp()
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            ws.send_json({"type": "command", "text": "Rahul ko bolo late hoon"})
            while True:
                msg = ws.receive_json()
                if msg["type"] == "action":
                    ws.send_json({"type": "observation", "action_id": msg["id"],
                                  "result": phone.act(msg["name"], msg["input"]), "screen": phone.screen()})
                elif msg["type"] == "confirm":
                    assert msg.get("pc") is True
                    _say(ws, msg["text"])          # the question's own echo: must be ignored
                    _say(ws, "haan")               # the real answer
                elif msg["type"] == "done":
                    break
    assert phone.sent == ["Main 10 minute late hoon"]


def test_echo_check_works_across_scripts():
    """Real phone: Jarvis said Devanagari, the mic's transcript came back in Roman letters."""
    from saathi.main import looks_like_echo
    assert looks_like_echo("Sir, shaam ke saat bajkar 21 minute hain.", "सर, शाम के 7:21 बजे हैं।")
    assert looks_like_echo("Ji sir, bilkul sahi, shaam ke saat bajkar 21 minute hain.",
                           "जी सर, बिल्कुल सही, शाम के 7:21 बजे हैं।")
    assert looks_like_echo("Ji Sir, kuch aur madad chahiye?", "जी सर, कुछ और मदद चाहिए?")
    assert not looks_like_echo("Abhi main bahut thak gaya hoon, koi gaana chalao", "जी सर, कुछ और मदद चाहिए?")
    assert not looks_like_echo("haan bhej do", "सर, Message \"hello\" bhej doon?")


def test_pc_voice_echo_is_never_a_follow_up():
    """PC speakers: Jarvis's reply heard by the phone mic must not start a new task."""
    cfg = _cfg(token="t", speak_on="pc")
    brain = ScriptedBrain([("finish", {"success": True, "say": "सर, शाम के 7:21 बजे हैं।"})])
    app = create_app(cfg, brain=brain, voice=AudioVoice(cfg), pc=FakePc(busy=True))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            ws.send_json({"type": "command", "text": "abhi time kitna hua hai"})
            _drive(ws, FakeWhatsApp(), 1)
            _say(ws, "Sir, shaam ke saat bajkar 21 minute hain.")   # echo from the PC speakers
            _say(ws, "Jarvis ruko", during_speech=True)              # marker, proves the echo was skipped
            msg = ws.receive_json()
            while msg["type"] != "stop_audio":
                msg = ws.receive_json()
    assert len(brain.seen) == 1


def test_stays_awake_after_wake_word_then_sleeps():
    brain = ScriptedBrain([("finish", {"success": True, "say": "जी सर।"}),
                           ("finish", {"success": True, "say": "जी सर, खुल गया।"})])
    cfg = _cfg(token="t", awake_minutes=5, follow_up_seconds=-100)   # no short follow-up window
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as ws:
            _say(ws, "Leo, hello")
            _drive(ws, FakeWhatsApp(), 1)
            _say(ws, "WhatsApp kholo")             # no wake word: still awake
            _drive(ws, FakeWhatsApp(), 1)
            _say(ws, "so jao")                     # sleep
            msg = ws.receive_json()
            while msg["type"] != "speak":
                msg = ws.receive_json()
            _say(ws, "Instagram kholo")            # asleep again: ignored
            msg = ws.receive_json()
            while msg["type"] != "transcript":
                msg = ws.receive_json()
    assert len(brain.seen) == 2
    assert msg.get("ignored") is True


def test_no_ok_line_when_turned_off():
    import saathi.agent as ag
    brain = ScriptedBrain([("open_app", {"app_name": "WhatsApp"}),
                           ("finish", {"success": True, "say": "जी, खुल गया।"})])
    _, events = _run(brain, "WhatsApp kholo", say_ok_first=False)
    spoken = [e["text"] for e in events if e["type"] == "speak"]
    assert not any(a in spoken for a in ag.ACKS)


def test_ui_page_and_live_events():
    cfg = _cfg(token="t")
    brain = ScriptedBrain([("finish", {"success": True, "say": "जी, हो गया।"})])
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        page = client.get("/ui")
        assert page.status_code == 200 and "Leo" in page.text and "{{NAME}}" not in page.text
        with client.websocket_connect("/ui/ws") as ui:
            assert ui.receive_json()["type"] == "hello"
            with client.websocket_connect("/ws?token=t") as ws:
                ui.send_json({"type": "command", "text": "hello"})   # typed in the PC UI
                _drive(ws, FakeWhatsApp(), 1)
            kinds = set()
            for _ in range(30):
                m = ui.receive_json()
                kinds.add(m["type"])
                if m["type"] == "speak":
                    assert "audio_b64" not in m and m["text"] == "जी, हो गया।"
                    break
    assert {"phone", "transcript", "speak"} <= kinds


def test_ui_controls_the_pc_and_survives_the_phone_leaving():
    """Phone + PC connected: UI commands go to the PC; the phone leaving must not cut the UI off."""
    brain = ScriptedBrain([("finish", {"success": True, "say": "Done."})])
    cfg = _cfg(token="t")
    app = create_app(cfg, brain=brain, voice=FakeVoice(cfg))
    with TestClient(app) as client:
        with client.websocket_connect("/ws?token=t") as pc:
            pc.send_json({"type": "hello", "device": "windows"})
            pc.receive_json()                                   # status
            with client.websocket_connect("/ws?token=t") as phone:
                phone.send_json({"type": "hello", "device": "android"})
                phone.receive_json()
            with client.websocket_connect("/ui/ws") as ui:
                assert ui.receive_json()["device"] == "windows"
                ui.send_json({"type": "command", "text": "hello"})
                _drive(pc, FakeWhatsApp(), 1)                  # the PC (not the gone phone) runs it
    assert len(brain.seen) == 1


def test_english_sir_endings():
    from saathi.agent import add_sir_en
    assert add_sir_en("Done.") == "Done, sir."
    assert add_sir_en("Which contact?") == "Which contact, sir?"
    assert add_sir_en("Notepad is open, sir.") == "Notepad is open, sir."


def test_jarvis_persona_adds_sir_to_fixed_lines():
    from saathi.agent import add_sir
    from saathi.brain import system_prompt
    assert add_sir("जी, रोक दिया।") == "जी सर, रोक दिया।"
    assert add_sir("जी ठीक है, नहीं किया।") == "ठीक है सर, नहीं किया।"
    assert add_sir("जी सर, हो गया।") == "जी सर, हो गया।"
    assert '"सर"' in system_prompt("jarvis") and '"सर"' not in system_prompt("friend")


def test_guard_share_button_when_posting_still_asks():
    """A lone "Share" with no Like/Comment around it (posting a new photo) publishes: ask first."""
    g = Guard()
    composer = {"app": "com.instagram.android", "elements": [
        {"id": 1, "text": "Write a caption...", "edit": True}, {"id": 2, "text": "Share", "click": True}]}
    assert g.check("tap", {"element_id": 2}, composer).confirm_question


def test_press_enter_is_a_phone_action():
    brain = ScriptedBrain([("press_enter", {}), ("finish", {"success": True, "say": "ठीक है।"})])
    _, events = _run(brain, "search karo")
    assert any(e["type"] == "action" and e["name"] == "press_enter" for e in events)


def test_format_screen_is_compact():
    text = format_screen(FakeWhatsApp().screen())
    assert text.startswith("SCREEN app=com.android.launcher")
    assert '[1] "WhatsApp" tap' in text
