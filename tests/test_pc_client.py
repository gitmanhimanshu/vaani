"""Unit tests for pc_client (all offline with fakes; no real mic or UI needed)."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR))
sys.path.insert(0, str(REPO_DIR / "server"))

from pc_client.actions import StartApp  # noqa: E402
from pc_client.screen_reader import ScreenReader, build_screen  # noqa: E402
from saathi.screen import format_screen  # noqa: E402


class FakePattern:
    def __init__(self, **kwargs):
        for k, v in kwargs.items():
            setattr(self, k, v)


class FakeControl:
    def __init__(
        self,
        control_type: str = "PaneControl",
        name: str = "",
        bounds: tuple[int, int, int, int] = (0, 0, 100, 30),
        offscreen: bool = False,
        password: bool = False,
        automation_id: str = "",
        help_text: str = "",
        patterns: dict[str, FakePattern] | None = None,
        children: list[FakeControl] | None = None,
    ) -> None:
        self.ControlTypeName = control_type
        self.Name = name
        self.BoundingRectangle = bounds
        self.IsOffscreen = offscreen
        self.IsPassword = password
        self.AutomationId = automation_id
        self.HelpText = help_text
        self._patterns = patterns or {}
        self._children = children or []

    def GetChildren(self) -> list[FakeControl]:
        return list(self._children)

    def get_pattern(self, name: str):
        return self._patterns.get(name)


def test_screen_json_mapping_and_server_compat():
    tree = FakeControl(
        "WindowControl",
        name="YouTube - Google Chrome",
        bounds=(0, 0, 1920, 1080),
        children=[
            FakeControl("TextControl", name="Welcome plain text", bounds=(20, 20, 300, 50)),
            FakeControl("TextControl", name="Hidden offscreen", bounds=(20, 60, 200, 90), offscreen=True),
            FakeControl("ButtonControl", name="Zero size", bounds=(10, 10, 10, 40)),
            FakeControl(
                "EditControl",
                name="Search",
                bounds=(120, 80, 900, 120),
                patterns={
                    "ValuePattern": FakePattern(Value="Kesariya", IsReadOnly=False),
                    "InvokePattern": FakePattern(),
                },
            ),
            FakeControl(
                "EditControl",
                name="Password",
                bounds=(120, 140, 500, 180),
                password=True,
                patterns={"ValuePattern": FakePattern(Value="supersecret", IsReadOnly=False)},
            ),
            FakeControl(
                "CheckBoxControl",
                name="Remember me",
                bounds=(120, 200, 300, 230),
                patterns={"TogglePattern": FakePattern(ToggleState=1)},
            ),
            FakeControl(
                "ButtonControl",
                name="",
                help_text="Like",
                bounds=(400, 300, 450, 340),
                patterns={"SelectionItemPattern": FakePattern(IsSelected=True)},
            ),
            FakeControl(
                "ButtonControl",
                name="",
                automation_id="btn_menu_icon",
                bounds=(10, 10, 50, 50),
            ),
        ],
    )

    screen, node_map = build_screen(tree, app="chrome", title="YouTube - Google Chrome")
    assert screen["app"] == "chrome"
    assert screen["title"] == "YouTube - Google Chrome"

    elems = screen["elements"]
    # Interactive elements must appear before plain text ("Welcome plain text")
    assert elems[-1]["text"] == "Welcome plain text"
    assert elems[-1]["b"] == "20,20,300,50"
    assert "click" not in elems[-1]

    # Offscreen and zero-size skipped
    texts = [e.get("text", "") for e in elems]
    assert "Hidden offscreen" not in texts
    assert "Zero size" not in texts

    # Edit with value + Name -> text=value, desc=Name
    search_el = next(e for e in elems if e.get("desc") == "Search")
    assert search_el["text"] == "Kesariya"
    assert search_el["edit"] is True
    assert search_el["click"] is True
    assert search_el["b"] == "120,80,900,120"

    # Password field never leaks ValuePattern text
    pwd_el = next(e for e in elems if e.get("pwd"))
    assert pwd_el["text"] == "Password"
    assert "supersecret" not in str(pwd_el)

    # Toggle & SelectionItem
    chk = next(e for e in elems if e.get("text") == "Remember me")
    assert chk["checked"] is True
    assert chk["click"] is True

    like = next(e for e in elems if e.get("desc") == "Like")
    assert like["selected"] is True
    assert like["click"] is True

    # AutomationId included only when no Name/text
    icon = next(e for e in elems if e.get("res") == "btn_menu_icon")
    assert icon["click"] is True
    assert "res" not in search_el

    # Unique IDs and node_map matches
    ids = [e["id"] for e in elems]
    assert len(ids) == len(set(ids))
    assert set(node_map.keys()) == set(ids)

    # Server's format_screen accepts the output cleanly
    formatted = format_screen(screen)
    assert "SCREEN app=chrome" in formatted
    assert "Kesariya" in formatted


def test_screen_limits_and_sparse_hint():
    many_children = [
        FakeControl("ButtonControl", name=f"Btn {i}", bounds=(0, i * 10, 100, i * 10 + 8))
        for i in range(200)
    ]
    big = FakeControl("WindowControl", name="Big", bounds=(0, 0, 1920, 2500), children=many_children)
    screen, _ = build_screen(big, app="edge", title="Long Page", max_elements=150)
    assert len(screen["elements"]) == 150

    sparse = FakeControl(
        "WindowControl",
        name="Game",
        bounds=(0, 0, 1920, 1080),
        children=[FakeControl("ButtonControl", name="Play", bounds=(10, 10, 100, 50))],
    )
    sparse_screen, _ = build_screen(sparse, app="game", title="Game")
    assert any(e.get("id") == 0 and "keyboard shortcuts" in e.get("text", "") for e in sparse_screen["elements"])


def test_screen_reader_keeps_node_map_until_next_read():
    tree1 = FakeControl(
        "WindowControl",
        name="Notepad",
        bounds=(0, 0, 800, 600),
        children=[
            FakeControl("ButtonControl", name="File", bounds=(10, 10, 50, 30)),
            FakeControl("ButtonControl", name="Edit", bounds=(60, 10, 100, 30)),
            FakeControl("EditControl", name="Text Editor", bounds=(10, 40, 790, 590)),
        ],
    )
    reader = ScreenReader(foreground_fn=lambda: (tree1, "notepad", "Untitled - Notepad", 0))
    s1 = reader.read_screen()
    first_id = s1["elements"][0]["id"]
    ref1 = reader.get_element(first_id)
    assert ref1 is not None
    assert ref1.data["text"] == "File"
    assert reader.get_element(first_id) is ref1


# ---------------------------------------------------------------------------
# M2: actions.py + safety.py
# ---------------------------------------------------------------------------


FAKE_APPS = [
    StartApp("Notepad", "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"),
    StartApp("Google Chrome", "Chrome"),
    StartApp("Microsoft Edge", "MSEdge"),
    StartApp("Spotify", "SpotifyAB.SpotifyMusic_zpdnekdrzrea0!Spotify"),
    StartApp("Notes", "SomeNotesApp"),
    StartApp("Windows PowerShell", "Microsoft.Windows.PowerShell"),
]


def test_open_app_matching_and_not_found():
    from pc_client.actions import match_start_app

    # Exact
    m, _ = match_start_app("Notepad", FAKE_APPS)
    assert m is not None and m.name == "Notepad"

    # Starts-with
    m, _ = match_start_app("Google", FAKE_APPS)
    assert m is not None and m.name == "Google Chrome"

    # Contains
    m, _ = match_start_app("Chrome", FAKE_APPS)
    assert m is not None and m.name == "Google Chrome"

    # Reverse-contains ("Spotify Music" contains "Spotify")
    m, _ = match_start_app("Spotify Music", FAKE_APPS)
    assert m is not None and m.name == "Spotify"

    # Not found with suggestions
    m, sim = match_start_app("Notx", FAKE_APPS)
    assert m is None
    assert "Notepad" in sim and "Notes" in sim


def test_safety_blocks_terminals_paths_banking_and_bad_hotkeys():
    from pc_client.safety import check_pc_action

    # Terminals and system tools
    for bad_app in (
        "Command Prompt",
        "cmd",
        "PowerShell",
        "Windows PowerShell",
        "Windows Terminal",
        "Terminal",
        "Registry Editor",
        "regedit",
        "Task Scheduler",
        "Services",
        "Group Policy",
        "Disk Management",
        "setup.ps1",
        "run.bat",
        "script.cmd",
    ):
        res = check_pc_action("open_app", {"app_name": bad_app}, {})
        assert res and res.startswith("BLOCKED:"), f"Expected BLOCKED for {bad_app}, got {res}"

    # Restricted paths in type_text / open_url / active window
    for bad_path in (
        r"D:\Data\secret.txt",
        r"d:/data",
        r"C:\Users\Admin\.aws\credentials",
        r"C:\Users\Admin\.ssh\id_rsa",
        r"D:\Saathi\server\.env",
    ):
        res = check_pc_action("type_text", {"element_id": 1, "text": bad_path}, {"app": "notepad", "title": "Notepad"})
        assert res and res.startswith("BLOCKED:"), f"Expected BLOCKED for path {bad_path}, got {res}"

    # Banking / non-https URLs
    for bad_url in (
        "http://example.com",
        "file:///C:/Users/Admin/.ssh/id_rsa",
        "https://netbanking.hdfcbank.com",
        "https://paytm.com",
        "https://zerodha.com",
        "https://www.binance.com",
        "https://groww.in",
    ):
        res = check_pc_action("open_url", {"url": bad_url}, {})
        assert res and res.startswith("BLOCKED:"), f"Expected BLOCKED for URL {bad_url}, got {res}"

    assert check_pc_action("open_url", {"url": "https://www.youtube.com"}, {}) is None

    # Hotkeys: blocked vs allowed
    for bad_hk in ("win+r", "win+x", "ctrl+shift+esc", "ctrl+delete", "delete", "win+alt+del"):
        res = check_pc_action("hotkey", {"keys": bad_hk}, {"app": "chrome"})
        assert res and res.startswith("BLOCKED:"), f"Expected BLOCKED for hotkey {bad_hk}"

    res_exp = check_pc_action("hotkey", {"keys": "alt+f4"}, {"app": "explorer"})
    assert res_exp and res_exp.startswith("BLOCKED:")

    for good_hk in ("Ctrl+L", "ctrl+t", "alt+tab", "win+d", "win+s", "ctrl+shift+t", "volume_down", "play_pause", "F5", "escape"):
        assert check_pc_action("hotkey", {"keys": good_hk}, {"app": "chrome"}) is None, good_hk


def test_action_executor_with_fakes():
    from pc_client.actions import ActionExecutor

    invoked = []
    set_vals = []

    class FakeInvoke:
        def Invoke(self):
            invoked.append(True)

    class FakeValue:
        IsReadOnly = False

        def SetValue(self, v):
            set_vals.append(v)

    tree = FakeControl(
        "WindowControl",
        name="Untitled - Notepad",
        bounds=(0, 0, 800, 600),
        children=[
            FakeControl("ButtonControl", name="Save", bounds=(10, 10, 60, 30), patterns={"InvokePattern": FakeInvoke()}),
            FakeControl("EditControl", name="Text Editor", bounds=(10, 40, 790, 590), patterns={"ValuePattern": FakeValue()}),
            FakeControl("EditControl", name="Password", bounds=(10, 60, 200, 90), password=True),
        ],
    )
    reader = ScreenReader(foreground_fn=lambda: (tree, "notepad", "Untitled - Notepad", 0))
    reader.read_screen()

    launched: list[str] = []
    opened_urls: list[str] = []
    sent_hotkeys: list[str] = []
    ex = ActionExecutor(
        reader=reader,
        apps_fn=lambda: FAKE_APPS,
        launch_fn=launched.append,
        url_fn=opened_urls.append,
        hotkey_fn=sent_hotkeys.append,
        sleep_fn=lambda _: None,
        focus_fn=lambda _n, _t: None,
    )

    res, _ = ex.execute("open_app", {"app_name": "Notepad"})
    assert res == "OK opened Notepad"
    assert launched == ["Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"]

    res, _ = ex.execute("open_app", {"app_name": "Windows PowerShell"})
    assert res.startswith("BLOCKED:")

    res, _ = ex.execute("tap", {"element_id": 1})
    assert res == "OK" and invoked == [True]

    res, _ = ex.execute("type_text", {"element_id": 2, "text": "hello Jarvis"})
    assert res == "OK typed" and set_vals == ["hello Jarvis"]

    res, _ = ex.execute("type_text", {"element_id": 3, "text": "secret"})
    assert res.startswith("BLOCKED:")

    res, _ = ex.execute("open_url", {"url": "https://www.youtube.com/results?search_query=kesariya"})
    assert res.startswith("OK opened")
    assert opened_urls == ["https://www.youtube.com/results?search_query=kesariya"]

    res, _ = ex.execute("hotkey", {"keys": "volume_down"})
    assert res == "OK pressed volume_down"
    assert sent_hotkeys == ["volume_down"]


# ---------------------------------------------------------------------------
# M3: listener.py
# ---------------------------------------------------------------------------


def test_listener_wav_produces_one_valid_sentence():
    import io
    import wave
    import numpy as np
    from pc_client.listener import SileroVad, UtteranceSegmenter, feed_wav_through_segmenter

    sample_wav = REPO_DIR / "tests" / "data" / "sample_speech.wav"
    assert sample_wav.is_file()

    utterances = feed_wav_through_segmenter(sample_wav)
    assert len(utterances) == 1
    wav_bytes, dur = utterances[0]
    assert 0.8 <= dur <= 2.5

    # Verify valid 16 kHz 16-bit mono WAV header
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() > 0

    # Pure silence produces nothing
    vad = SileroVad()
    silence_out = []
    seg = UtteranceSegmenter(vad, on_utterance=lambda d, s: silence_out.append((d, s)))
    zero_frame = np.zeros(512, dtype=np.int16)
    for _ in range(80):
        seg.process_frame(zero_frame)
    assert silence_out == []


# ---------------------------------------------------------------------------
# M4: __main__.py protocol & config
# ---------------------------------------------------------------------------


def test_pc_client_protocol_hello_and_observation(tmp_path, monkeypatch):
    import asyncio
    import json
    from pc_client.__main__ import PcClient, build_ws_url
    from pc_client.actions import ActionExecutor
    from pc_client.config import load_saathi_token

    # Verify token loading reads SAATHI_TOKEN from .env in memory
    monkeypatch.delenv("SAATHI_TOKEN", raising=False)
    fake_env = tmp_path / ".env"
    fake_env.write_text("GROQ_API_KEY=should_not_matter\nSAATHI_TOKEN=secret_tok_123\n", encoding="utf-8")
    assert load_saathi_token(fake_env) == "secret_tok_123"
    assert build_ws_url("ws://127.0.0.1:8765/ws", "secret_tok_123") == "ws://127.0.0.1:8765/ws?token=secret_tok_123"

    tree = FakeControl(
        "WindowControl",
        name="Notepad",
        bounds=(0, 0, 800, 600),
        children=[
            FakeControl("ButtonControl", name="File", bounds=(10, 10, 50, 30)),
            FakeControl("ButtonControl", name="Edit", bounds=(60, 10, 100, 30)),
            FakeControl("EditControl", name="Text Editor", bounds=(10, 40, 790, 590)),
        ],
    )
    reader = ScreenReader(foreground_fn=lambda: (tree, "notepad", "Untitled - Notepad", 0))
    ex = ActionExecutor(
        reader=reader,
        apps_fn=lambda: FAKE_APPS,
        launch_fn=lambda _id: None,
        sleep_fn=lambda _: None,
        focus_fn=lambda _n, _t: None,
    )
    printed: list[str] = []
    client = PcClient(executor=ex, use_mic=False, printer=printed.append)

    class FakeWs:
        def __init__(self, incoming: list[dict]) -> None:
            self.incoming = [json.dumps(m) for m in incoming]
            self.sent: list[dict] = []

        async def send(self, raw: str) -> None:
            self.sent.append(json.loads(raw))

        def __aiter__(self):
            return self

        async def __anext__(self) -> str:
            if not self.incoming:
                raise StopAsyncIteration
            return self.incoming.pop(0)

    ws = FakeWs([
        {"type": "status", "text": "Connected"},
        {"type": "action", "id": "act-42", "name": "open_app", "input": {"app_name": "Notepad"}},
        {"type": "speak", "text": "Notepad खुल गया है।", "audio_b64": None, "pc": True},
        {"type": "done", "success": True},
    ])

    try:
        asyncio.run(client.run_session(ws))
    finally:
        client.close()

    assert ws.sent[0] == {"type": "hello", "device": "windows"}
    obs = ws.sent[1]
    assert obs["type"] == "observation"
    assert obs["action_id"] == "act-42"
    assert obs["result"] == "OK opened Notepad"
    assert obs["screen"]["app"] == "notepad"
    assert any("Jarvis: Notepad" in line for line in printed)


# ---------------------------------------------------------------------------
# M5: Server Windows device support
# ---------------------------------------------------------------------------


def test_server_windows_prompt_guard_and_ws_device():
    from fastapi.testclient import TestClient
    from saathi.brain import Brain, BrainReply, ToolCall, system_prompt
    from saathi.config import Config
    from saathi.guard import Guard
    from saathi.main import create_app
    from saathi.voice import SarvamVoice

    android_p = system_prompt("jarvis", "Jarvis")
    windows_p = system_prompt("jarvis", "Jarvis", "windows")

    assert "operate their Android phone" in android_p
    assert "hotkey and open_url are PC-only" in android_p
    assert "operate their Windows PC" in windows_p
    assert "Windows PC rules:" in windows_p
    assert "open_url" in windows_p and "hotkey" in windows_p
    assert "com.saathi.agent" not in windows_p
    assert "Play Store" not in windows_p
    assert "Snap Map" not in windows_p
    assert len(windows_p) <= len(android_p)

    # Guard checks open_url
    g = Guard()
    assert not g.check("open_url", {"url": "http://example.com"}, {}).allow
    assert not g.check("open_url", {"url": "https://netbanking.hdfcbank.com"}, {}).allow
    assert g.check("open_url", {"url": "https://www.youtube.com"}, {}).allow

    class CaptureBrain(Brain):
        def __init__(self):
            self.seen = []

        async def next(self, messages, on_status=None):
            self.seen.append(messages)
            call = ToolCall(id="c1", name="finish", arguments=json.dumps({"success": True, "say": "जी सर।"}))
            return BrainReply(
                assistant_message={"role": "assistant", "content": "", "tool_calls": [
                    {"id": call.id, "type": "function", "function": {"name": "finish", "arguments": call.arguments}}
                ]},
                tool_calls=[call],
            )

    import json
    cfg = Config(groq_api_key="x", smart_turn=False, token="tok")
    brain = CaptureBrain()
    app = create_app(cfg, brain=brain, voice=SarvamVoice(cfg))

    with TestClient(app) as client:
        with client.websocket_connect("/ui/ws") as ui:
            assert ui.receive_json()["type"] == "hello"
            with client.websocket_connect("/ws?token=tok") as ws:
                ws.send_json({"type": "hello", "device": "windows"})
                ws.send_json({"type": "command", "text": "hello"})
                while True:
                    msg = ws.receive_json()
                    if msg["type"] == "action":
                        ws.send_json({"type": "observation", "action_id": msg["id"],
                                      "result": "OK", "screen": {"app": "notepad", "elements": []}})
                    elif msg["type"] == "done":
                        break
            ui_events = [ui.receive_json() for _ in range(8)]

    assert "Windows PC rules:" in brain.seen[0][0]["content"]
    assert any(e.get("type") == "phone" and e.get("device") == "windows" and e.get("connected") for e in ui_events)


# ---------------------------------------------------------------------------
# M6: Offline end-to-end voice -> server -> pc_client -> dual-device checks
# ---------------------------------------------------------------------------


def test_offline_end_to_end_voice_pipeline_and_dual_devices():
    import base64
    import json
    from fastapi.testclient import TestClient
    from pc_client.__main__ import PcClient
    from pc_client.actions import ActionExecutor
    from pc_client.listener import feed_wav_through_segmenter
    from saathi.brain import Brain, BrainReply, ToolCall
    from saathi.config import Config
    from saathi.main import create_app
    from saathi.voice import SarvamVoice

    utterances = feed_wav_through_segmenter(REPO_DIR / "tests" / "data" / "sample_speech.wav")
    assert len(utterances) == 1
    wav_bytes, _ = utterances[0]

    class TranscriptVoice(SarvamVoice):
        @property
        def enabled(self) -> bool:
            return True

        async def transcribe(self, _wav: bytes) -> str:
            return "Jarvis, Notepad kholo aur PowerShell blocked check"

        async def synthesize(self, _text: str):
            return None

    class E2EBrain(Brain):
        def __init__(self):
            self.steps = [
                ("open_app", {"app_name": "Notepad"}),
                ("type_text", {"element_id": 1, "text": "aaj ki meeting 5 baje hai"}),
                ("open_app", {"app_name": "PowerShell"}),
                ("finish", {"success": True, "say": "जी सर, Notepad खोलकर लिख दिया। PowerShell बंद है।"}),
            ]
            self.prompts: list[str] = []

        async def next(self, messages, on_status=None):
            self.prompts.append(messages[0]["content"])
            name, args = self.steps.pop(0)
            call = ToolCall(id=f"s{len(self.prompts)}", name=name, arguments=json.dumps(args))
            return BrainReply(
                assistant_message={"role": "assistant", "content": "", "tool_calls": [
                    {"id": call.id, "type": "function", "function": {"name": name, "arguments": call.arguments}}
                ]},
                tool_calls=[call],
            )

    typed_values: list[str] = []

    class FakeValue:
        IsReadOnly = False
        Value = ""

        def SetValue(self, v):
            self.Value = v
            typed_values.append(v)

    desktop_tree = FakeControl(
        "WindowControl",
        name="Program Manager",
        bounds=(0, 0, 1920, 1080),
        children=[
            FakeControl("ListItemControl", name="Recycle Bin", bounds=(10, 10, 80, 80)),
            FakeControl("ListItemControl", name="Chrome", bounds=(10, 90, 80, 160)),
            FakeControl("ButtonControl", name="Start", bounds=(0, 1040, 48, 1080)),
        ],
    )
    notepad_tree = FakeControl(
        "WindowControl",
        name="Untitled - Notepad",
        bounds=(0, 0, 800, 600),
        children=[
            FakeControl("EditControl", name="Text Editor", bounds=(10, 40, 790, 590), patterns={"ValuePattern": FakeValue()}),
            FakeControl("ButtonControl", name="File", bounds=(10, 10, 50, 30)),
            FakeControl("ButtonControl", name="Edit", bounds=(60, 10, 100, 30)),
        ],
    )
    opened_notepad = [False]

    def fake_fg():
        if opened_notepad[0]:
            return notepad_tree, "notepad", "Untitled - Notepad", 0
        return desktop_tree, "explorer", "Program Manager", 0

    def fake_launch(app_id: str):
        if "Notepad" in app_id:
            opened_notepad[0] = True

    reader = ScreenReader(foreground_fn=fake_fg)
    ex = ActionExecutor(
        reader=reader,
        apps_fn=lambda: FAKE_APPS,
        launch_fn=fake_launch,
        sleep_fn=lambda _: None,
        focus_fn=lambda _n, _t: None,
    )
    pc_client = PcClient(executor=ex, use_mic=False, printer=lambda _s: None)

    cfg = Config(groq_api_key="x", smart_turn=False, token="tok", persona="jarvis", assistant_name="Jarvis")
    brain = E2EBrain()
    app = create_app(cfg, brain=brain, voice=TranscriptVoice(cfg))

    async def drive_msg(ws, msg):
        out = []

        async def send_json(payload):
            out.append(payload)

        await pc_client.handle_message(msg, send_json)
        for p in out:
            ws.send_json(p)

    import asyncio

    with TestClient(app) as client:
        # Connect Android phone first, then Windows PC simultaneously
        with client.websocket_connect("/ws?token=tok") as phone_ws:
            phone_ws.send_json({"type": "hello", "device": "android"})
            assert phone_ws.receive_json()["type"] == "status"

            with client.websocket_connect("/ws?token=tok") as pc_ws:
                pc_ws.send_json({"type": "hello", "device": "windows"})
                pc_ws.send_json({
                    "type": "audio",
                    "wav_b64": base64.b64encode(wav_bytes).decode("ascii"),
                    "handsfree": True,
                    "wake": True,
                    "during_speech": False,
                })
                events = []
                while True:
                    msg = pc_ws.receive_json()
                    events.append(msg)
                    if msg["type"] == "action":
                        asyncio.run(drive_msg(pc_ws, msg))
                    elif msg["type"] == "done":
                        break

            # Phone still responds on its own session with Android prompt
            brain.steps = [("finish", {"success": True, "say": "जी सर।"})]
            phone_ws.send_json({"type": "command", "text": "hello"})
            while True:
                pmsg = phone_ws.receive_json()
                if pmsg["type"] == "action":
                    phone_ws.send_json({"type": "observation", "action_id": pmsg["id"],
                                        "result": "OK", "screen": {"app": "com.whatsapp", "elements": []}})
                elif pmsg["type"] == "done":
                    break

    pc_client.close()
    assert typed_values == ["aaj ki meeting 5 baje hai"]
    assert any(e["type"] == "speak" and "Notepad" in e["text"] for e in events)
    assert "Windows PC rules:" in brain.prompts[0]
    assert "operate their Android phone" in brain.prompts[-1]


def test_groq_fast_fallback_to_gemini_and_english_talking():
    import asyncio
    import httpx
    from saathi.brain import GroqBrain, _to_gemini_payload, system_prompt
    from saathi.config import Config
    from saathi.guard import Guard

    # English prompt & guard
    en_prompt = system_prompt("jarvis", "Jarvis", device="windows", language="english")
    assert "Write ONLY in clear, natural, concise English" in en_prompt
    assert 'Address the user as "sir"' in en_prompt
    g = Guard(language="english")
    g.last_typed_text = "hello"
    d = g.check("tap", {"element_id": 1}, {"app": "whatsapp", "elements": [{"id": 1, "text": "Send", "click": True}]})
    assert d.confirm_question == 'Should I send the message "hello"?'

    # Gemini payload conversion (disables thinking for 2.5 models)
    payload = _to_gemini_payload([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "open notepad"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "open_app", "arguments": '{"app_name":"Notepad"}'}}
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "RESULT: OK"},
    ], "gemini-2.5-flash")
    assert payload["generationConfig"]["thinkingConfig"]["thinkingBudget"] == 0
    assert payload["contents"][1]["parts"][0]["functionCall"]["name"] == "open_app"
    assert payload["contents"][2]["parts"][0]["functionResponse"]["name"] == "open_app"

    # Fast shift from slow Groq -> Gemini (Vertex Express Mode AQ.* URL check with fake transport)
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url).split("?")[0])
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [
                {"functionCall": {"name": "finish", "args": {"success": True, "say": "Done, sir."}}}
            ]}}]
        })

    cfg = Config(
        groq_api_key="fake-groq",
        gemini_api_key="AQ.fake-test-key",
        gemini_model="gemini-2.5-flash",
        groq_fast_fallback_seconds=0.05,
    )
    assert cfg.groq_models[1] == "gemini:gemini-2.5-flash"

    brain = GroqBrain(cfg)
    brain._gemini_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    class SlowGroqCompletions:
        async def create(self, **_kw):
            await asyncio.sleep(0.5)

    class FakeGroqClient:
        class chat:
            completions = SlowGroqCompletions()

    brain._client = FakeGroqClient()  # type: ignore[assignment]
    reply = asyncio.run(brain.next([{"role": "user", "content": "hello"}]))
    assert brain.last_model == "gemini:gemini-2.5-flash"
    assert reply.tool_calls[0].name == "finish"
    assert "aiplatform.googleapis.com/v1/publishers/google/models/gemini-2.5-flash:generateContent" in seen_urls[0]


def test_chrome_tabs_claude_contenteditable_and_ui_url():
    from pc_client.__main__ import build_ui_url
    from pc_client.safety import check_pc_action

    assert build_ui_url("ws://127.0.0.1:8765/ws") == "http://127.0.0.1:8765/ui"
    assert check_pc_action("hotkey", {"keys": "ctrl+1"}, {"app": "chrome"}) is None
    assert check_pc_action("hotkey", {"keys": "ctrl+enter"}, {"app": "chrome"}) is None
    assert check_pc_action("hotkey", {"keys": "shift+enter"}, {"app": "chrome"}) is None

    # Chrome with toolbar clutter + TabItems + Claude contenteditable DocumentControl (TextEditPattern)
    toolbar_btns = [
        FakeControl("ButtonControl", name=f"Bookmark {i}", bounds=(i * 20, 40, i * 20 + 18, 60))
        for i in range(50)
    ]
    tree = FakeControl(
        "WindowControl",
        name="Claude - Google Chrome",
        bounds=(0, 0, 1920, 1080),
        children=[
            FakeControl("TabItemControl", name="Cricbuzz", bounds=(10, 5, 120, 35)),
            FakeControl("TabItemControl", name="Claude", bounds=(125, 5, 240, 35)),
            *toolbar_btns,
            FakeControl(
                "DocumentControl",
                name="Claude",
                bounds=(0, 80, 1920, 1080),
                patterns={"ValuePattern": FakePattern(Value="https://claude.ai", IsReadOnly=True)},
                children=[
                    FakeControl(
                        "DocumentControl",
                        name="Write your prompt to Claude",
                        bounds=(400, 800, 1400, 900),
                        patterns={"TextEditPattern": FakePattern()},
                    ),
                    FakeControl("ButtonControl", name="Send Message", bounds=(1410, 820, 1460, 880)),
                ],
            ),
        ],
    )

    screen, _ = build_screen(tree, app="chrome", title="Claude - Google Chrome", max_elements=60)
    elems = screen["elements"]
    # Input box (Claude prompt) must appear first (id=1), before toolbar clutter
    assert elems[0]["text"] == "Write your prompt to Claude"
    assert elems[0]["edit"] is True
    # Tabs & page buttons must appear before Bookmark toolbar clutter
    names = [e.get("text", "") for e in elems[:10]]
    assert "Cricbuzz" in names and "Claude" in names and "Send Message" in names


def test_all_models_route_on_fast_timeout():
    import asyncio
    import httpx
    from saathi.brain import GroqBrain
    from saathi.config import Config

    tried: list[str] = []

    def gem_handler(request: httpx.Request) -> httpx.Response:
        path = str(request.url).split("?")[0]
        tried.append(path.split("/models/")[-1].split(":")[0])
        if "flash-lite" in path:
            return httpx.Response(200, json={
                "candidates": [{"content": {"parts": [
                    {"functionCall": {"name": "finish", "args": {"success": True, "say": "Fast reply."}}}
                ]}}]
            })
        # First Gemini model returns 429 rate-limit -> should route immediately to flash-lite
        return httpx.Response(429, text="rate limited")

    cfg = Config(
        groq_api_key="fake-groq",
        groq_model="openai/gpt-oss-120b",
        gemini_api_key="AQ.fake-key",
        gemini_model="gemini-2.5-flash",
        groq_fallback_models=("qwen/qwen3.8-27b",),
        groq_fast_fallback_seconds=0.05,
    )
    brain = GroqBrain(cfg)
    brain._gemini_http = httpx.AsyncClient(transport=httpx.MockTransport(gem_handler))

    class SlowGroqCompletions:
        async def create(self, **kw):
            tried.append(kw["model"])
            await asyncio.sleep(0.5)

    class FakeGroqClient:
        class chat:
            completions = SlowGroqCompletions()

    brain._client = FakeGroqClient()  # type: ignore[assignment]
    reply = asyncio.run(brain.next([{"role": "user", "content": "hi"}]))
    assert tried == ["openai/gpt-oss-120b", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
    assert brain.last_model == "gemini:gemini-2.5-flash-lite"
    assert reply.tool_calls[0].name == "finish"








