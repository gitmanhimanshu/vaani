"""Entry point for the Windows PC client: ``python -m pc_client``.

Connects to the existing Saathi server over WebSocket (/ws), streams voice
utterances from MicListener, runs Windows UI Automation actions in a worker
thread, and prints clear console status lines.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import os
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from typing import Any
from urllib.parse import urlencode, urlparse

from .actions import ActionExecutor
from .config import PcConfig, load_pc_config
from .listener import MicListener

log = logging.getLogger("pc_client")


def build_ws_url(base_url: str, token: str) -> str:
    """Attach the auth token query parameter without mutating base_url."""
    if not token:
        return base_url
    sep = "&" if "?" in base_url else "?"
    return f"{base_url}{sep}{urlencode({'token': token})}"


def build_ui_url(ws_url: str) -> str:
    """Derive the robotic HUD HTTP URL (http://host:port/ui) from ws://host:port/ws."""
    parsed = urlparse(ws_url)
    scheme = "https" if parsed.scheme == "wss" else "http"
    host = parsed.hostname or "127.0.0.1"
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    port = f":{parsed.port}" if parsed.port else ""
    return f"{scheme}://{host}{port}/ui"


def _uia_thread_context():
    if os.name != "nt":
        return nullcontext()
    try:
        import uiautomation as auto

        return auto.UIAutomationInitializerInThread()
    except Exception:
        return nullcontext()


def _run_action_sync(executor: ActionExecutor, name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    with _uia_thread_context():
        return executor.execute(name, args)


class PcClient:
    """Manages one WebSocket session and bridges MicListener <-> ActionExecutor."""

    def __init__(
        self,
        cfg: PcConfig | None = None,
        executor: ActionExecutor | None = None,
        use_mic: bool = True,
        open_ui: bool | None = None,
        printer: Any = print,
    ) -> None:
        self.cfg = cfg or load_pc_config()
        self.executor = executor or ActionExecutor(cfg=self.cfg)
        self.use_mic = use_mic
        self.open_ui = self.cfg.open_ui if open_ui is None else open_ui
        self._ui_opened = False
        self._print = printer
        self._uia_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pc-uia")
        self._listener: MicListener | None = None
        self._out_q: asyncio.Queue[dict[str, Any]] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def start_listener(self) -> None:
        if not self.use_mic or self._listener is not None:
            return

        def on_vad() -> None:
            self._enqueue_threadsafe({"type": "vad", "speaking": True})

        def on_utterance(wav_bytes: bytes, _dur: float) -> None:
            b64 = base64.b64encode(wav_bytes).decode("ascii")
            self._enqueue_threadsafe({
                "type": "audio",
                "wav_b64": b64,
                "handsfree": True,
                "wake": True,
                "during_speech": False,
            })

        listener = MicListener(cfg=self.cfg, on_speech_start=on_vad, on_utterance=on_utterance)
        if listener.start():
            self._listener = listener
        else:
            self._print("Continuing without microphone (use /ui command box to send commands).")

    def stop_listener(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None

    def close(self) -> None:
        self.stop_listener()
        self._uia_pool.shutdown(wait=False)

    def _enqueue_threadsafe(self, msg: dict[str, Any]) -> None:
        if self._loop is None or self._out_q is None:
            return
        try:
            self._loop.call_soon_threadsafe(self._put_nowait, msg)
        except RuntimeError:
            pass

    def _put_nowait(self, msg: dict[str, Any]) -> None:
        if self._out_q is None:
            return
        if self._out_q.full():
            try:
                self._out_q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        self._out_q.put_nowait(msg)

    async def handle_message(self, msg: dict[str, Any], send_json) -> None:
        """Process one JSON message from the server."""
        kind = msg.get("type")
        if kind == "action":
            action_id = msg.get("id")
            name = str(msg.get("name") or "")
            args = msg.get("input") or {}
            self._print(f"Action: {name} {args}")
            loop = asyncio.get_running_loop()
            try:
                result, screen = await loop.run_in_executor(
                    self._uia_pool, _run_action_sync, self.executor, name, args
                )
            except Exception as exc:     # never leave the server waiting for an answer
                log.warning("Action %s crashed: %s", name, exc)
                result, screen = f"ERROR: {exc}", {"app": "", "title": "", "elements": []}
            self._print(f"Result: {result}")
            await send_json({
                "type": "observation",
                "action_id": action_id,
                "result": result,
                "screen": screen,
            })
        elif kind == "speak":
            self._print(f"Jarvis: {msg.get('text', '')}")
        elif kind == "confirm":
            self._print(f"Question: {msg.get('text', '')} (answer by voice)")
        elif kind == "transcript":
            if msg.get("ignored"):
                self._print(f"Heard (ignored): {msg.get('text', '')}")
            else:
                self._print(f"Heard: {msg.get('text', '')}")
        elif kind == "status":
            self._print(f"Status: {msg.get('text', '')}")
        elif kind == "done":
            state = "ok" if msg.get("success") else "ended"
            self._print(f"Done ({state})")
        elif kind == "error":
            self._print(f"Error: {msg.get('text', '')}")
        elif kind == "stop_audio":
            self._print("Audio stopped")
        elif kind == "confirm_closed":
            self._print("Question closed")

    async def run_session(self, ws) -> None:
        """Run one connected WebSocket session until it closes."""
        self._loop = asyncio.get_running_loop()
        self._out_q = asyncio.Queue(maxsize=64)
        send_lock = asyncio.Lock()

        async def send_json(payload: dict[str, Any]) -> None:
            async with send_lock:
                await ws.send(json.dumps(payload))

        await send_json({"type": "hello", "device": "windows"})

        async def sender() -> None:
            assert self._out_q is not None
            while True:
                item = await self._out_q.get()
                await send_json(item)

        async def receiver() -> None:
            async for raw in ws:
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8", errors="replace")
                msg = json.loads(raw)
                await self.handle_message(msg, send_json)

        sender_task = asyncio.create_task(sender())
        try:
            await receiver()
        finally:
            sender_task.cancel()
            try:
                await sender_task
            except asyncio.CancelledError:
                pass
            self._out_q = None
            self._loop = None

    async def run_forever(self) -> None:
        """Connect to the server and automatically reconnect on disconnect."""
        import websockets

        self.start_listener()
        url = build_ws_url(self.cfg.server_url, self.cfg.token)
        try:
            while True:
                try:
                    self._print(f"Connecting to {self.cfg.server_url} ...")
                    async with websockets.connect(url, max_size=8 * 1024 * 1024) as ws:
                        self._print("Connected to Jarvis server.")
                        if self.open_ui and not self._ui_opened:
                            self._ui_opened = True
                            ui_url = build_ui_url(self.cfg.server_url)
                            self._print(f"Opening Robotic HUD: {ui_url}")
                            try:
                                webbrowser.open(ui_url)
                            except Exception as exc:
                                log.debug("Could not open HUD browser: %s", exc)
                        await self.run_session(ws)
                        self._print("Disconnected from server.")
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.warning("Connection error: %s", exc)
                    self._print(f"Server not reachable ({type(exc).__name__}); retrying in {self.cfg.reconnect_delay:.0f} s...")
                await asyncio.sleep(self.cfg.reconnect_delay)
        finally:
            self.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Jarvis Windows PC client")
    parser.add_argument("--no-mic", action="store_true", help="Run without microphone (use /ui commands)")
    parser.add_argument("--no-ui", action="store_true", help="Do not auto-open the robotic HUD in browser")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s: %(message)s",
    )
    client = PcClient(use_mic=not args.no_mic, open_ui=False if args.no_ui else None)
    try:
        asyncio.run(client.run_forever())
    except KeyboardInterrupt:
        print("\nStopped PC Jarvis.")
    finally:
        client.close()


if __name__ == "__main__":
    main()
