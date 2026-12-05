"""PC-only safety checks enforced before executing any action on Windows.

Returns 'BLOCKED: <reason>' whenever an action targets a terminal, system admin
tool, sensitive credential/work folder, banking/trading URL, or disallowed hotkey.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

try:
    from saathi.guard import BLOCKED_APP_WORDS as _GUARD_BLOCKED_WORDS
except Exception:
    _GUARD_BLOCKED_WORDS = [
        "bank", "upi", "wallet", "gpay", "google pay", "phonepe", "paytm", "bhim",
        "cred", "crypto", "binance", "wazirx", "coinswitch", "zerodha", "kite",
        "groww", "upstox", "angel", "demat", "trading", "mobikwik", "amazon pay",
    ]

BLOCKED_APP_WORDS: tuple[str, ...] = tuple(_GUARD_BLOCKED_WORDS)

# Window titles: only clear banking/payment/trading names. A browser title is often a video or
# page title, and the general list's short words ("angel", "kite", "cred", "trading") would
# block songs like "Angel" or a YouTube video about kites.
TITLE_BLOCK_WORDS: tuple[str, ...] = (
    "netbanking", "net banking", "internet banking", "upi", "paytm", "phonepe", "google pay",
    "gpay", "bhim", "mobikwik", "amazon pay", "binance", "wazirx", "coinswitch", "zerodha",
    "groww", "upstox", "demat",
)

# Process names (without .exe) or app/title keywords for terminals and admin tools
BLOCKED_PC_PROCESSES: tuple[str, ...] = (
    "cmd",
    "powershell",
    "pwsh",
    "windowsterminal",
    "terminal",
    "wt",
    "conhost",
    "openconsole",
    "regedit",
    "regedt32",
    "mmc",
    "taskschd",
    "gpedit",
    "diskmgmt",
    "diskpart",
    "services",
)

BLOCKED_PC_APP_PHRASES: tuple[str, ...] = (
    "command prompt",
    "powershell",
    "windows terminal",
    "registry editor",
    "regedit",
    "task scheduler",
    "group policy",
    "disk management",
    "diskpart",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "wt.exe",
    "services.msc",
    "gpedit.msc",
    "taskschd.msc",
    "diskmgmt.msc",
)

BLOCKED_SCRIPT_EXTS = (".ps1", ".bat", ".cmd")

# Sensitive paths that must never be opened, browsed to, or typed
BLOCKED_PATHS: tuple[str, ...] = (
    r"d:\data",
    r"c:\users\admin\.aws",
    r"c:\users\admin\.ssh",
    r"d:\saathi\server\.env",
)

# Normalized canonical hotkeys permitted on Windows
ALLOWED_HOTKEYS: frozenset[str] = frozenset({
    # Window / navigation
    "alt+tab",
    "alt+left",
    "alt+right",
    "win+d",
    "win+s",
    "escape",
    "f5",
    # Browser / editor
    "ctrl+c",
    "ctrl+v",
    "ctrl+a",
    "ctrl+f",
    "ctrl+l",
    "ctrl+t",
    "ctrl+w",
    "ctrl+r",
    "ctrl+n",
    "ctrl+h",
    "ctrl+j",
    "ctrl+d",
    "ctrl+enter",
    "shift+enter",
    "ctrl+shift+t",
    "ctrl+tab",
    "ctrl+shift+tab",
    *(f"ctrl+{i}" for i in range(1, 10)),
    # Volume and media
    "volume_up",
    "volume_down",
    "volume_mute",
    "play_pause",
    "next_track",
    "prev_track",
    "media_stop",
})

_KEY_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "menu": "alt",
    "lalt": "alt",
    "ralt": "alt",
    "lwin": "win",
    "rwin": "win",
    "windows": "win",
    "super": "win",
    "esc": "escape",
    "vol_up": "volume_up",
    "volumeup": "volume_up",
    "vol_down": "volume_down",
    "volumedown": "volume_down",
    "vol_mute": "volume_mute",
    "volumemute": "volume_mute",
    "mute": "volume_mute",
    "playpause": "play_pause",
    "media_play_pause": "play_pause",
    "next": "next_track",
    "media_next": "next_track",
    "prev": "prev_track",
    "previous_track": "prev_track",
    "media_prev": "prev_track",
}

_MOD_ORDER = {"ctrl": 0, "alt": 1, "shift": 2, "win": 3}

_ALWAYS_ALLOWED = {"observe", "wait", "back", "home"}


def _contains_word(haystack: str, word: str) -> bool:
    low = (haystack or "").lower()
    w = word.lower()
    if " " not in w and "." not in w and re.search(r"[a-z]", w):
        return re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", low) is not None
    return w in low


def normalize_hotkey(keys: str) -> str:
    """Canonicalize a hotkey string like 'Ctrl + Shift + T' -> 'ctrl+shift+t'."""
    parts = [p.strip().lower().replace("-", "_") for p in re.split(r"[+\s]+", keys or "") if p.strip()]
    mapped = [_KEY_ALIASES.get(p, p) for p in parts]
    mods = sorted([k for k in mapped if k in _MOD_ORDER], key=lambda k: _MOD_ORDER[k])
    non_mods = [k for k in mapped if k not in _MOD_ORDER]
    # Deduplicate modifiers while keeping order
    seen_mods: list[str] = []
    for m in mods:
        if m not in seen_mods:
            seen_mods.append(m)
    return "+".join(seen_mods + non_mods)


def contains_blocked_path(text: str) -> str | None:
    """Return the matched blocked path if text references a restricted folder/file."""
    norm = (text or "").replace("/", "\\").lower()
    for p in BLOCKED_PATHS:
        if p in norm:
            # Make sure d:\data doesn't match d:\database, require end/backslash/quote/space
            idx = norm.find(p)
            after = norm[idx + len(p): idx + len(p) + 1]
            if not after or after in ("\\", " ", '"', "'", "\n", "\r", "\t", ",", ";"):
                return p
    return None


def contains_blocked_script(text: str) -> bool:
    low = (text or "").lower()
    return any(re.search(rf"{re.escape(ext)}(?![a-z0-9_])", low) for ext in BLOCKED_SCRIPT_EXTS)


def is_blocked_pc_target(app: str, title: str = "") -> str | None:
    """Return a reason if the app or window title is a terminal, admin tool, or banking app."""
    app_low = (app or "").strip().lower()
    title_low = (title or "").strip().lower()

    if app_low in BLOCKED_PC_PROCESSES:
        return f"'{app}' is a restricted terminal or system tool."

    for phrase in BLOCKED_PC_APP_PHRASES:
        if phrase in app_low or phrase in title_low:
            return f"'{phrase}' is a restricted terminal or system tool."

    # "Services" as an app name (e.g. open_app("Services")) or MMC snap-in
    if app_low == "services" or title_low == "services":
        return "'Services' is a restricted system tool."

    if contains_blocked_script(app_low) or contains_blocked_script(title_low):
        return "Running or editing .ps1/.bat/.cmd script files is blocked."

    path_hit = contains_blocked_path(app) or contains_blocked_path(title)
    if path_hit:
        return f"Access to restricted path '{path_hit}' is blocked."

    for word in BLOCKED_APP_WORDS:
        if _contains_word(app_low, word):
            return f"Banking/payment/trading app or site ('{word}') is blocked."
    for word in TITLE_BLOCK_WORDS:
        if _contains_word(title_low, word):
            return f"Banking/payment/trading app or site ('{word}') is blocked."

    return None


def _blocked_host_word(url: str) -> str | None:
    """A banking/payment/trading word in the site's address (not in a search query)."""
    host = (urlparse(url).hostname or "").lower()
    labels = re.split(r"[.\-]", host)
    for word in BLOCKED_APP_WORDS:
        w = word.lower().replace(" ", "")
        if not w:
            continue
        if w in labels or any(lbl.startswith(w) or lbl.endswith(w) for lbl in labels if len(lbl) > len(w)):
            return word
    return None


def check_pc_action(
    name: str,
    args: dict[str, Any],
    screen: dict[str, Any] | None = None,
) -> str | None:
    """Return 'BLOCKED: <reason>' if disallowed on PC, else None."""
    if name in _ALWAYS_ALLOWED:
        return None

    cur_app = str((screen or {}).get("app") or "")
    cur_title = str((screen or {}).get("title") or "")

    if name == "open_app":
        app_name = str(args.get("app_name") or "").strip()
        reason = is_blocked_pc_target(app_name)
        if reason:
            return f"BLOCKED: {reason}"
        return None

    if name == "open_url":
        url = str(args.get("url") or "").strip()
        if not url.lower().startswith("https://"):
            return "BLOCKED: open_url only allows https:// URLs."
        path_hit = contains_blocked_path(url)
        if path_hit:
            return f"BLOCKED: restricted path '{path_hit}'."
        if contains_blocked_script(url):
            return "BLOCKED: script URLs are not allowed."
        word = _blocked_host_word(url)
        if word:
            return f"BLOCKED: banking/payment/trading site ('{word}') is blocked."
        return None

    if name == "hotkey":
        raw_keys = str(args.get("keys") or "")
        norm = normalize_hotkey(raw_keys)
        if not norm:
            return "BLOCKED: empty hotkey."
        if "delete" in norm or norm.endswith("+del") or norm == "del":
            return "BLOCKED: delete hotkeys are blocked."
        if norm == "alt+f4" and cur_app.lower() == "explorer":
            return "BLOCKED: alt+f4 on File Explorer is blocked."
        if norm not in ALLOWED_HOTKEYS:
            return f"BLOCKED: hotkey '{raw_keys}' is not in the allowed list."
        return None

    # For interactive actions in the active window, verify the active window itself is safe
    win_reason = is_blocked_pc_target(cur_app, cur_title)
    if win_reason:
        return f"BLOCKED: {win_reason}"

    if name == "type_text":
        text = str(args.get("text") or "")
        path_hit = contains_blocked_path(text)
        if path_hit:
            return f"BLOCKED: typing restricted path '{path_hit}' is blocked."
        if contains_blocked_script(text):
            return "BLOCKED: typing script filenames (.ps1/.bat/.cmd) is blocked."

    return None
