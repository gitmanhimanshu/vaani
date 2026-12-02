"""The server's view of one connected phone (one WebSocket).

Protocol (JSON messages):
  phone -> server: hello, command{text}, audio{wav_b64}, observation{action_id, result, screen},
                   confirm_reply{confirm_id, yes}, cancel
  server -> phone: status{text}, transcript{text}, action{id, name, input},
                   confirm{id, text, audio_b64}, speak{text, audio_b64}, done{success}, error{text}
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable


class PhoneError(Exception):
    pass


@dataclass
class Observation:
    result: str
    screen: dict[str, Any]


SendFn = Callable[[dict[str, Any]], Awaitable[None]]


class PhoneLink:
    def __init__(self, send: SendFn) -> None:
        self._send_raw = send
        self._lock = asyncio.Lock()
        self._pending: dict[str, asyncio.Future] = {}
        self._confirms: dict[str, asyncio.Future] = {}

    async def send(self, msg: dict[str, Any]) -> None:
        async with self._lock:
            await self._send_raw(msg)

    # ---- outgoing helpers ----
    async def status(self, text: str) -> None:
        await self.send({"type": "status", "text": text})

    async def act(self, name: str, args: dict[str, Any], timeout: float = 30.0) -> Observation:
        action_id = uuid.uuid4().hex[:12]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[action_id] = fut
        try:
            await self.send({"type": "action", "id": action_id, "name": name, "input": args})
            msg = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError as e:
            raise PhoneError(f"Phone ne '{name}' ka jawab {timeout:.0f} sec mein nahi diya.") from e
        finally:
            self._pending.pop(action_id, None)
        return Observation(result=str(msg.get("result", "")), screen=msg.get("screen") or {})

    async def confirm(self, text: str, audio_b64: str | None, timeout: float = 60.0, pc: bool = False) -> bool:
        """pc=True: the question is spoken on the PC, the phone only shows it."""
        confirm_id = uuid.uuid4().hex[:12]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._confirms[confirm_id] = fut
        try:
            msg = {"type": "confirm", "id": confirm_id, "text": text, "audio_b64": audio_b64}
            if pc:
                msg["pc"] = True
            await self.send(msg)
            msg = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            return False
        finally:
            self._confirms.pop(confirm_id, None)
        return bool(msg.get("yes"))

    # ---- incoming ----
    def on_observation(self, msg: dict[str, Any]) -> None:
        fut = self._pending.get(str(msg.get("action_id")))
        if fut and not fut.done():
            fut.set_result(msg)

    def on_confirm_reply(self, msg: dict[str, Any]) -> None:
        fut = self._confirms.get(str(msg.get("confirm_id")))
        if fut and not fut.done():
            fut.set_result(msg)

    def pending_confirm_id(self) -> str | None:
        for cid, fut in self._confirms.items():
            if not fut.done():
                return cid
        return None

    def answer_confirm(self, yes: bool) -> bool:
        """Resolve the open confirmation with a spoken answer. Returns False if none was open."""
        cid = self.pending_confirm_id()
        if cid is None:
            return False
        self._confirms[cid].set_result({"yes": yes})
        return True

    def cancel_all(self) -> None:
        for fut in list(self._pending.values()) + list(self._confirms.values()):
            if not fut.done():
                fut.cancel()
