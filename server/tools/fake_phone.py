"""A pretend phone, to try the server + Groq without a real Android device.

It simulates a tiny WhatsApp (home screen -> chat list -> chat -> message sent).

  1) start the server:   python run_server.py
  2) in another window:  python tools/fake_phone.py "WhatsApp kholo aur Rahul ko bolo main 10 minute late hoon"
     (add --yes to answer the Send confirmation automatically)
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from saathi.config import load_config  # noqa: E402


class FakeWhatsApp:
    def __init__(self) -> None:
        self.state = "home"
        self.draft = ""
        self.sent: list[str] = []

    def screen(self) -> dict:
        if self.state == "home":
            return {"app": "com.android.launcher", "elements": [
                {"id": 0, "text": "Phone", "click": True},
                {"id": 1, "text": "WhatsApp", "click": True},
                {"id": 2, "text": "Settings", "click": True},
                {"id": 3, "text": "Camera", "click": True},
            ]}
        if self.state == "chats":
            return {"app": "com.whatsapp", "elements": [
                {"id": 0, "text": "WhatsApp"},
                {"id": 1, "desc": "Search", "click": True, "res": "menuitem_search"},
                {"id": 2, "text": "Rahul Sharma", "click": True},
                {"id": 3, "text": "Mummy", "click": True},
                {"id": 4, "text": "Office Group", "click": True},
            ]}
        els = [
            {"id": 0, "desc": "Navigate up", "click": True},
            {"id": 1, "text": "Rahul Sharma"},
        ]
        for i, m in enumerate(self.sent):
            els.append({"id": 2 + i, "text": f"{m}  ✓✓"})
        n = 2 + len(self.sent)
        els.append({"id": n, "text": self.draft, "hint": "Message", "edit": True, "res": "entry"})
        els.append({"id": n + 1, "desc": "Send" if self.draft else "Voice message", "click": True,
                    "res": "send" if self.draft else "voice_note_btn"})
        return {"app": "com.whatsapp", "elements": els}

    def act(self, name: str, args: dict) -> str:
        scr = self.screen()
        if name == "observe":
            return "OK"
        if name == "open_app":
            if "whatsapp" in str(args.get("app_name", "")).lower():
                self.state = "chats"
                return "OK opened WhatsApp"
            return f"ERROR: app '{args.get('app_name')}' not found"
        if name in ("back", "home"):
            self.state = "home" if name == "home" or self.state == "chats" else "chats"
            return "OK"
        if name == "tap":
            el = next((e for e in scr["elements"] if e["id"] == args.get("element_id")), None)
            if not el:
                return "ERROR: element not found"
            label = el.get("text") or el.get("desc") or ""
            if self.state == "home" and label == "WhatsApp":
                self.state = "chats"
            elif self.state == "chats" and label == "Rahul Sharma":
                self.state = "chat"
            elif self.state == "chat" and label == "Send":
                self.sent.append(self.draft)
                self.draft = ""
            return "OK"
        if name == "type_text":
            if self.state != "chat":
                return "ERROR: no input field"
            self.draft = str(args.get("text", ""))
            return "OK"
        return "OK"


async def main(task: str) -> None:
    cfg = load_config()
    url = f"ws://127.0.0.1:{cfg.port}/ws?token={cfg.token}"
    phone = FakeWhatsApp()
    async with websockets.connect(url, max_size=20 * 1024 * 1024) as ws:
        await ws.send(json.dumps({"type": "hello"}))
        await ws.send(json.dumps({"type": "command", "text": task}))
        async for raw in ws:
            msg = json.loads(raw)
            kind = msg.get("type")
            if kind == "action":
                result = phone.act(msg["name"], msg.get("input") or {})
                print(f"  -> {msg['name']} {msg.get('input')}  => {result}")
                await ws.send(json.dumps({"type": "observation", "action_id": msg["id"],
                                          "result": result, "screen": phone.screen()}))
            elif kind == "confirm":
                if AUTO_YES:
                    print(f"  ?? {msg['text']}  -> auto yes")
                    answer = "y"
                else:
                    answer = input(f"  ?? {msg['text']} [y/n] ").strip().lstrip("﻿").lower()
                await ws.send(json.dumps({"type": "confirm_reply", "confirm_id": msg["id"],
                                          "yes": answer.startswith(("y", "h"))}))
            elif kind == "speak":
                print(f"  SAATHI: {msg['text']}  (audio: {'yes' if msg.get('audio_b64') else 'no'})")
            elif kind in ("status", "transcript", "error"):
                print(f"  [{kind}] {msg.get('text')}")
            elif kind == "done":
                print(f"DONE success={msg.get('success')}  sent messages={phone.sent}")
                break


AUTO_YES = "--yes" in sys.argv

if __name__ == "__main__":
    words = [a for a in sys.argv[1:] if a != "--yes"]
    asyncio.run(main(" ".join(words) or "WhatsApp kholo aur Rahul ko bolo main 10 minute late hoon"))
