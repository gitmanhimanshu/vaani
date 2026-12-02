"""Turns the phone's screen JSON into a short text list for the LLM.

Groq's free tier allows only a few thousand tokens per minute, so the
screen is kept compact: one line per element, capped in count and length.
"""

from __future__ import annotations

import hashlib
from typing import Any

MAX_ELEMENTS = 45
MAX_TEXT = 50        # tappable / input elements
MAX_PLAIN_TEXT = 35  # plain text (message previews etc.) is cut shorter


def _short_res(res: str) -> str:
    """'com.whatsapp:id/my_search_bar' -> 'my_search_bar' (the package part costs tokens)."""
    return res.split(":id/")[-1] if res else ""


def _label(e: dict[str, Any]) -> str:
    text = (e.get("text") or "").strip()
    desc = (e.get("desc") or "").strip()
    if text and desc and desc.lower() != text.lower():
        return f"{text} / {desc}"
    return text or desc


def element_label(screen: dict[str, Any] | None, element_id: Any) -> str:
    """Text + description + resource id of one element (used by the guard)."""
    if not screen:
        return ""
    for e in screen.get("elements", []):
        if e.get("id") == element_id:
            return " ".join(
                p for p in (_label(e), e.get("res") or "", e.get("hint") or "") if p
            )
    return ""


def find_element(screen: dict[str, Any] | None, element_id: Any) -> dict[str, Any] | None:
    if not screen:
        return None
    for e in screen.get("elements", []):
        if e.get("id") == element_id:
            return e
    return None


def _rank(e: dict[str, Any]) -> int:
    # Interactive elements first, then plain text
    if e.get("edit"):
        return 0
    if e.get("click"):
        return 1
    return 2


def format_screen(screen: dict[str, Any] | None) -> str:
    if not screen:
        return "SCREEN: (no data)"
    elements = list(screen.get("elements", []))
    kept = sorted(elements, key=_rank)[:MAX_ELEMENTS]
    kept.sort(key=lambda e: e.get("id", 0))

    lines = [f"SCREEN app={screen.get('app', '?')}"]
    if screen.get("note"):
        lines.append(f"NOTE: {screen['note']}")
    for e in kept:
        interactive = bool(e.get("edit") or e.get("click"))
        label = _label(e)[:MAX_TEXT if interactive else MAX_PLAIN_TEXT]
        tags = []
        if e.get("edit"):
            tags.append("input")
        elif e.get("click"):
            tags.append("tap")
        if e.get("checked") is True:
            tags.append("ON")
        elif e.get("checked") is False:
            tags.append("OFF")
        if e.get("selected"):
            tags.append("selected")
        if e.get("pwd"):
            tags.append("password")
        if e.get("src") == "ocr":
            tags.append("ocr")
        if e.get("hint") and not label:
            label = f"(hint: {e['hint'][:MAX_TEXT]})"
        # The resource id is only needed when there is no visible name (icon-only buttons)
        if e.get("res") and not label:
            tags.append(f"id={_short_res(e['res'])}")
        if not label and not tags:
            continue
        lines.append(f"[{e.get('id')}] \"{label}\" {' '.join(tags)}".rstrip())
    if len(elements) > len(kept):
        lines.append(f"(+{len(elements) - len(kept)} more elements hidden; scroll if needed)")
    return "\n".join(lines)


READ_MAX_CHARS = 2500   # how much text read_screen hands to the model at most


def _box(e: dict[str, Any]) -> tuple[int, int, int, int] | None:
    try:
        left, top, right, bottom = (int(v) for v in str(e.get("b", "")).split(","))
        return left, top, right, bottom
    except ValueError:
        return None


def _chat_side(e: dict[str, Any], res: str, width: int) -> str:
    """Chat apps put your own messages on the right and received ones on the left."""
    if width <= 0 or not any(k in res.lower() for k in ("message", "msg", "bubble", "text_body")):
        return ""
    box = _box(e)
    if not box:
        return ""
    center = (box[0] + box[2]) / 2
    return "sent by you" if center > width * 0.5 else "received"


def read_text(screen: dict[str, Any] | None) -> str:
    """All text on screen, top to bottom, not shortened (for reading messages aloud).

    Each line has the element's resource id when there is one (message_text, name_in_group,
    date...), which tells message text apart from names and times. When there is too much,
    the top is dropped: in a chat the newest messages are at the bottom.
    """
    if not screen:
        return "(no screen)"
    elements = sorted(screen.get("elements", []), key=lambda x: x.get("id", 0))
    width = max((_box(e)[2] for e in elements if _box(e)), default=0)
    lines = []
    for e in elements:
        if e.get("edit") or e.get("pwd"):
            continue  # the typing box is not a message; never read password fields
        label = _label(e)
        if not label:
            continue
        res = _short_res(e.get("res") or "")
        tags = [res] if res else []
        side = _chat_side(e, res, width)
        if side:
            tags.append(side)
        lines.append(f"- {label}" + (f"  ({', '.join(tags)})" if tags else ""))
    out: list[str] = []
    size = 0
    for line in reversed(lines):
        if size + len(line) > READ_MAX_CHARS:
            out.append("- (older text above not included; scroll up to read more)")
            break
        out.append(line)
        size += len(line) + 1
    return "\n".join(reversed(out)) or "(no text on screen)"


def signature(screen: dict[str, Any] | None) -> str:
    """Short hash of what is on screen, used to detect the agent going in circles."""
    if not screen:
        return ""
    parts = [screen.get("app", "")]
    for e in screen.get("elements", []):
        parts.append(f"{_label(e)}|{e.get('checked')}|{e.get('selected')}")
    return hashlib.sha1("\n".join(parts).encode("utf-8")).hexdigest()[:16]
