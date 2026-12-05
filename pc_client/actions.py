"""Windows action executor for the PC client (hands of Jarvis).

Implements: open_app, tap, type_text, paste, press_enter, scroll, back, home,
wait, hotkey, open_url, observe.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Callable

from .config import PcConfig, load_pc_config
from .safety import check_pc_action, is_blocked_pc_target, normalize_hotkey
from .screen_reader import (SPARSE_HINT_ELEMENT, ScreenReader, _get_pattern, _safe_attr,
                            enable_dpi_awareness, is_process_elevated)

log = logging.getLogger("pc_client.actions")

START_APPS_CACHE_TTL = 600.0  # 10 minutes

# Virtual-Key codes for allowed hotkeys and media controls
_VK: dict[str, int] = {
    "ctrl": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
    "tab": 0x09,
    "enter": 0x0D,
    "escape": 0x1B,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "f5": 0x74,
    "volume_mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "next_track": 0xB0,
    "prev_track": 0xB1,
    "media_stop": 0xB2,
    "play_pause": 0xB3,
}
for _ch in "abcdefghijklmnopqrstuvwxyz0123456789":
    _VK[_ch] = ord(_ch.upper())

_EXTENDED_VKS = {0x5B, 0x25, 0x26, 0x27, 0x28, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3}


@dataclass(frozen=True)
class StartApp:
    name: str
    app_id: str


def fetch_start_apps() -> list[StartApp]:
    """Query Windows Start Menu apps via PowerShell Get-StartApps."""
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"Get-StartApps failed ({proc.returncode})")
    raw = proc.stdout.strip()
    if not raw:
        return []
    data = json.loads(raw)
    if isinstance(data, dict):
        data = [data]
    apps: list[StartApp] = []
    for item in data:
        name = str(item.get("Name") or "").strip()
        app_id = str(item.get("AppID") or "").strip()
        if name and app_id:
            apps.append(StartApp(name=name, app_id=app_id))
    return apps


def match_start_app(query: str, apps: list[StartApp]) -> tuple[StartApp | None, list[str]]:
    """Match an app name like the Android client: exact, starts-with, contains, reverse-contains."""
    q = (query or "").strip().lower()
    if not q:
        return None, []
    for a in apps:
        if a.name.lower() == q or a.app_id.lower() == q:
            return a, []
    for a in apps:
        if a.name.lower().startswith(q):
            return a, []
    for a in apps:
        if q in a.name.lower():
            return a, []
    for a in apps:
        al = a.name.lower()
        if len(al) >= 3 and al in q:
            return a, []
    prefix = q[:3]
    similar = [a.name for a in apps if prefix and prefix in a.name.lower()][:5]
    return None, similar


def _launch_start_app(app_id: str) -> None:
    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])


def _get_clipboard_text() -> str | None:
    if os.name != "nt":
        return None
    CF_UNICODETEXT = 13
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not user32.OpenClipboard(0):
        return None
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return None
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _set_clipboard_text(text: str) -> bool:
    if os.name != "nt":
        return False
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    data = (text + "\0").encode("utf-16-le")
    h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
    if not h_mem:
        return False
    ptr = kernel32.GlobalLock(h_mem)
    if not ptr:
        kernel32.GlobalFree(h_mem)
        return False
    ctypes.memmove(ptr, data, len(data))
    kernel32.GlobalUnlock(h_mem)

    if not user32.OpenClipboard(0):
        kernel32.GlobalFree(h_mem)
        return False
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
            kernel32.GlobalFree(h_mem)
            return False
        return True
    finally:
        user32.CloseClipboard()


def _send_hotkey_nt(norm_hotkey: str) -> None:
    user32 = ctypes.windll.user32
    KEYEVENTF_EXTENDEDKEY = 0x0001
    KEYEVENTF_KEYUP = 0x0002

    parts = norm_hotkey.split("+")
    vks: list[int] = []
    for p in parts:
        vk = _VK.get(p)
        if vk is None:
            raise ValueError(f"Unknown key '{p}'")
        vks.append(vk)

    for vk in vks:
        flags = KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0
        user32.keybd_event(vk, 0, flags, 0)
    time.sleep(0.03)
    for vk in reversed(vks):
        flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0)
        user32.keybd_event(vk, 0, flags, 0)


def _bring_app_to_front(app_name: str, timeout: float = 2.0) -> None:
    """Wait briefly for a matching top-level window and bring it to the foreground."""
    if os.name != "nt":
        return
    try:
        import uiautomation as auto

        q = app_name.lower()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            fg = auto.GetForegroundControl()
            if fg is not None:
                fg_name = str(_safe_attr(fg, "Name", "") or "").lower()
                if q in fg_name:
                    return
            root = auto.GetRootControl()
            for win in root.GetChildren():
                w_name = str(_safe_attr(win, "Name", "") or "").lower()
                if w_name and q in w_name:
                    try:
                        hwnd = int(_safe_attr(win, "NativeWindowHandle", 0) or 0)
                        if hwnd:
                            ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                            ctypes.windll.user32.SetForegroundWindow(hwnd)
                        else:
                            win.SetFocus()
                    except Exception:
                        pass
                    return
            time.sleep(0.2)
    except Exception:
        pass


def _find_scrollable(root: Any) -> Any:
    """Find the largest visible ScrollPattern control in the window."""
    if root is None:
        return None
    best = None
    best_area = 0
    queue: list[Any] = [root]
    seen = 0
    while queue and seen < 300:
        node = queue.pop(0)
        seen += 1
        if bool(_safe_attr(node, "IsOffscreen", False)):
            continue
        sp = _get_pattern(node, "ScrollPattern")
        if sp is not None:
            rect = _safe_attr(node, "BoundingRectangle", None)
            area = 0
            if rect is not None:
                try:
                    w = int(rect.right) - int(rect.left)
                    h = int(rect.bottom) - int(rect.top)
                    area = max(0, w) * max(0, h)
                except Exception:
                    area = 1
            if area >= best_area:
                best = (node, sp)
                best_area = area
        try:
            queue.extend(node.GetChildren())
        except Exception:
            pass
    return best


class ActionExecutor:
    """Executes Windows PC actions and returns (result, updated_screen)."""

    def __init__(
        self,
        reader: ScreenReader | None = None,
        cfg: PcConfig | None = None,
        apps_fn: Callable[[], list[StartApp]] | None = None,
        launch_fn: Callable[[str], None] | None = None,
        url_fn: Callable[[str], None] | None = None,
        hotkey_fn: Callable[[str], None] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        focus_fn: Callable[[str, float], None] | None = None,
    ) -> None:
        enable_dpi_awareness()
        self.cfg = cfg or load_pc_config()
        self.reader = reader or ScreenReader(self.cfg)
        self._apps_fn = apps_fn or fetch_start_apps
        self._launch_fn = launch_fn or _launch_start_app
        self._url_fn = url_fn or (lambda u: os.startfile(u))  # type: ignore[attr-defined]
        self._hotkey_fn = hotkey_fn or _send_hotkey_nt
        self._sleep = sleep_fn or time.sleep
        self._focus_fn = focus_fn or _bring_app_to_front
        self._apps_cache: list[StartApp] = []
        self._apps_cached_at: float = 0.0

    def _get_apps(self) -> list[StartApp]:
        now = time.monotonic()
        if not self._apps_cache or (now - self._apps_cached_at) > START_APPS_CACHE_TTL:
            self._apps_cache = self._apps_fn()
            self._apps_cached_at = now
        return self._apps_cache

    def _settle_for(self, name: str) -> float:
        if name == "open_app":
            return self.cfg.settle_open_app
        if name == "type_text":
            return self.cfg.settle_type_text
        if name in ("observe", "wait"):
            return 0.0
        return self.cfg.settle_default

    def _screen(self) -> dict[str, Any]:
        """The current screen; never raises (a UI Automation error must not drop the connection)."""
        try:
            return self.reader.read_screen()
        except Exception as exc:
            log.warning("Reading the screen failed: %s", exc)
            return {"app": "", "title": "", "note": f"ERROR reading screen: {exc}",
                    "elements": [dict(SPARSE_HINT_ELEMENT)]}

    def execute(self, name: str, args: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
        args = args or {}
        if name == "observe":
            return "OK", self._screen()

        try:
            blocked = check_pc_action(name, args, self.reader.last_screen)
        except Exception as exc:
            blocked = f"BLOCKED: safety check failed ({exc})"
        if blocked:
            log.info("PC safety blocked %s: %s", name, blocked)
            return blocked, self._screen()

        ui_actions = {"tap", "type_text", "paste", "press_enter", "scroll"}
        if name in ui_actions and self.reader.last_pid and is_process_elevated(self.reader.last_pid):
            return "ERROR: this window runs as administrator", self._screen()

        try:
            result = self._dispatch(name, args)
        except Exception as exc:
            log.warning("Action %s failed: %s", name, exc)
            result = f"ERROR: {exc}"

        if result.startswith("OK"):
            settle = self._settle_for(name)
            if settle > 0:
                self._sleep(settle)

        return result, self._screen()

    def _dispatch(self, name: str, args: dict[str, Any]) -> str:
        if name == "open_app":
            return self._open_app(str(args.get("app_name") or ""))
        if name == "tap":
            return self._tap(int(args.get("element_id", -1)))
        if name == "type_text":
            return self._type_text(int(args.get("element_id", -1)), str(args.get("text") or ""))
        if name == "paste":
            return self._paste(int(args.get("element_id", -1)))
        if name == "press_enter":
            self._hotkey_fn("enter")
            return "OK"
        if name == "scroll":
            return self._scroll(str(args.get("direction") or "down").lower())
        if name == "back":
            self._hotkey_fn("alt+left")
            return "OK"
        if name == "home":
            self._hotkey_fn("win+d")
            return "OK"
        if name == "wait":
            secs = max(1, min(5, int(args.get("seconds", 1))))
            self._sleep(float(secs))
            return "OK"
        if name == "hotkey":
            norm = normalize_hotkey(str(args.get("keys") or ""))
            self._hotkey_fn(norm)
            return f"OK pressed {norm}"
        if name == "open_url":
            url = str(args.get("url") or "").strip()
            self._url_fn(url)
            return f"OK opened {url}"
        return f"ERROR: unknown action '{name}'"

    def _open_app(self, app_name: str) -> str:
        q = app_name.strip()
        if not q:
            return "ERROR: app_name is empty"
        apps = self._get_apps()
        match, similar = match_start_app(q, apps)
        if match is None:
            msg = f"ERROR: no app named '{q}'."
            if similar:
                msg += f" Similar: {', '.join(similar)}"
            return msg

        blocked_reason = is_blocked_pc_target(match.name, match.app_id)
        if blocked_reason:
            return f"BLOCKED: {blocked_reason}"

        self._launch_fn(match.app_id)
        self._focus_fn(match.name, 1.5)
        return f"OK opened {match.name}"

    def _tap(self, element_id: int) -> str:
        ref = self.reader.get_element(element_id)
        if ref is None:
            return f"ERROR: element {element_id} not found; use ids from the latest screen"
        ctrl = ref.control
        inv = _get_pattern(ctrl, "InvokePattern")
        if inv is not None and hasattr(inv, "Invoke"):
            inv.Invoke()
            return "OK"
        tog = _get_pattern(ctrl, "TogglePattern")
        if tog is not None and hasattr(tog, "Toggle"):
            tog.Toggle()
            return "OK"
        sel = _get_pattern(ctrl, "SelectionItemPattern")
        if sel is not None and hasattr(sel, "Select"):
            sel.Select()
            return "OK"

        l, t, r, b = ref.bounds
        cx, cy = (l + r) // 2, (t + b) // 2
        import uiautomation as auto

        auto.Click(cx, cy)
        return "OK (clicked)"

    def _focus_element(self, ctrl: Any, bounds: tuple[int, int, int, int], click_first: bool = False) -> None:
        if not click_first and hasattr(ctrl, "SetFocus"):
            try:
                ctrl.SetFocus()
                return
            except Exception:
                pass
        l, t, r, b = bounds
        if os.name == "nt":
            try:
                import uiautomation as auto

                auto.Click((l + r) // 2, (t + b) // 2)
                return
            except Exception:
                pass
        if hasattr(ctrl, "SetFocus"):
            try:
                ctrl.SetFocus()
            except Exception:
                pass

    def _type_text(self, element_id: int, text: str) -> str:
        ref = self.reader.get_element(element_id)
        if ref is None:
            return f"ERROR: element {element_id} not found; use ids from the latest screen"
        if ref.data.get("pwd") or bool(_safe_attr(ref.control, "IsPassword", False)):
            return "BLOCKED: password field"
        if not text:
            return "ERROR: text is empty"

        ctrl = ref.control
        self._focus_element(ctrl, ref.bounds)

        vp = _get_pattern(ctrl, "ValuePattern")
        if vp is not None and not bool(_safe_attr(vp, "IsReadOnly", False)) and hasattr(vp, "SetValue"):
            try:
                vp.SetValue(text)
                return "OK typed"
            except Exception:
                pass

        # Clipboard paste fallback (required for Hindi/Unicode and rich web/document editors like Claude)
        self._focus_element(ctrl, ref.bounds, click_first=True)
        old_clip = _get_clipboard_text()
        if not _set_clipboard_text(text):
            return "ERROR: could not copy text to clipboard"
        try:
            self._hotkey_fn("ctrl+a")
            self._sleep(0.05)
            self._hotkey_fn("ctrl+v")
            # Chrome/Electron read the clipboard a little after Ctrl+V; restoring the old
            # clipboard too soon pastes the OLD text instead of ours.
            self._sleep(0.35)
        finally:
            if old_clip is not None:
                _set_clipboard_text(old_clip)
        return "OK typed"

    def _paste(self, element_id: int) -> str:
        ref = self.reader.get_element(element_id)
        if ref is None:
            return f"ERROR: element {element_id} not found; use ids from the latest screen"
        if ref.data.get("pwd") or bool(_safe_attr(ref.control, "IsPassword", False)):
            return "BLOCKED: password field"

        ctrl = ref.control
        self._focus_element(ctrl, ref.bounds, click_first=True)
        self._hotkey_fn("ctrl+v")
        self._sleep(0.1)

        val = ""
        vp = _get_pattern(ctrl, "ValuePattern")
        if vp is not None:
            val = str(_safe_attr(vp, "Value", "") or "").strip()
        if not val:
            tp = _get_pattern(ctrl, "TextPattern")
            if tp is not None:
                try:
                    val = str(tp.DocumentRange.GetText(200) or "").strip()
                except Exception:
                    pass
        if val:
            return f"OK pasted: {val[:120]}"
        return "ERROR: nothing was pasted (clipboard empty?)"

    def _scroll(self, direction: str) -> str:
        found = _find_scrollable(self.reader.last_window)
        if found is not None:
            _, sp = found
            try:
                import uiautomation as auto

                no_chg = auto.ScrollAmount.NoAmount
                if direction == "down":
                    sp.Scroll(no_chg, auto.ScrollAmount.LargeIncrement)
                    return "OK"
                if direction == "up":
                    sp.Scroll(no_chg, auto.ScrollAmount.LargeDecrement)
                    return "OK"
                if direction == "right":
                    sp.Scroll(auto.ScrollAmount.LargeIncrement, no_chg)
                    return "OK"
                if direction == "left":
                    sp.Scroll(auto.ScrollAmount.LargeDecrement, no_chg)
                    return "OK"
            except Exception:
                pass

        import uiautomation as auto

        win = self.reader.last_window
        cx, cy = 500, 500
        if win is not None:
            rect = _safe_attr(win, "BoundingRectangle", None)
            if rect is not None:
                try:
                    cx = (int(rect.left) + int(rect.right)) // 2
                    cy = (int(rect.top) + int(rect.bottom)) // 2
                except Exception:
                    pass
        auto.MoveTo(cx, cy)
        if direction == "up":
            auto.WheelUp(4)
        else:
            auto.WheelDown(4)
        return "OK (wheel)"
