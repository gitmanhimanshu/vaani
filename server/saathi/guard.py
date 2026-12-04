"""Safety rules checked before every action reaches the phone.

- Money / banking apps are blocked completely.
- Typing into password fields is blocked.
- Buttons like Send / Pay / Delete / Submit need a "yes" from the user first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .screen import element_label, find_element

# Apps the agent must never operate (matched against app name or package)
BLOCKED_APP_WORDS = [
    "bank", "upi", "wallet", "gpay", "google pay", "phonepe", "paytm", "bhim",
    "cred", "crypto", "binance", "wazirx", "coinswitch", "zerodha", "kite",
    "groww", "upstox", "angel", "demat", "trading", "mobikwik", "amazon pay",
    "com.google.android.apps.nbu.paisa", "net.one97.paytm", "com.phonepe",
]

# Words on a button that mean "this does something you can't undo"
RISKY_WORDS = [
    "send", "pay", "payment", "transfer", "delete", "remove", "uninstall",
    "submit", "purchase", "buy", "order", "place order", "post", "publish",
    "share", "call", "confirm", "proceed", "logout", "log out", "sign out",
    "reset", "erase", "format", "unsubscribe", "accept", "agree", "check in",
    "check-in", "checkin", "punch in", "punch out", "repost", "retweet",
    # Hindi
    "भेज", "भेजें", "भुगतान", "हटाएं", "डिलीट", "कॉल", "पुष्टि",
]

_ALWAYS_ALLOWED = {"back", "home", "finish", "wait", "observe"}

# Buttons under a post/reel that only open the share list (nothing is sent yet)
_SHARE_OPENERS = {"share", "send", "send post", "share post", "share reel", "send reel",
                  "share video", "share this reel", "share this post"}


_LIKE_WORDS = ["like", "unlike", "liked", "react", "reacted", "unreact"]

# In a share list: targets other than a person (other apps, story, link). Ask before tapping.
_SHARE_ELSEWHERE = ["whatsapp", "add to story", "my story", "spotlight", "snap map", "add post to your story", "your story",
                    "facebook", "messenger", "telegram", "snapchat", "threads", "sms", "messages",
                    "gmail", "email"]


def _has_button(screen: dict[str, Any] | None, word: str) -> bool:
    for e in (screen or {}).get("elements", []):
        label = f"{e.get('text') or ''} {e.get('desc') or ''}"
        if _contains_word(label, word):
            return True
    return False


def is_share_opener(label: str, screen: dict[str, Any] | None) -> bool:
    """The Share/Send icon in a post's action bar (next to Like and Comment): it only opens the
    share list. A lone "Share" on a screen without Like/Comment (e.g. posting a new photo) is not."""
    first = label.split(" / ")[0].strip().lower()
    if first.rstrip(". ") in ("send to", "send snap to"):   # Snapchat: opens the friend list
        return True
    return (first in _SHARE_OPENERS or label.strip().lower() in _SHARE_OPENERS) \
        and _has_button(screen, "like") and _has_button(screen, "comment")


@dataclass
class Decision:
    allow: bool = True
    confirm_question: str | None = None
    reason: str = ""


def _contains_word(haystack: str, word: str) -> bool:
    haystack = haystack.lower()
    word = word.lower()
    if re.search(r"[a-z]", word):
        return re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", haystack) is not None
    return word in haystack  # Devanagari: plain substring


def is_blocked_app(name_or_package: str) -> bool:
    text = (name_or_package or "").lower()
    return any(_contains_word(text, w) if " " not in w and "." not in w else w in text
               for w in BLOCKED_APP_WORDS)


def is_risky_label(label: str) -> bool:
    return any(_contains_word(label, w) for w in RISKY_WORDS)


class Guard:
    def __init__(self, language: str = "hindi") -> None:
        self.language = (language or "hindi").strip().lower()
        self.last_typed_text: str | None = None
        self.sharing = False                    # the share list of a post/reel is open
        self.last_tapped: str | None = None     # e.g. the person picked in the share list
        self.send_tapped = False                # Send was tapped (after the user's yes)
        self.liked = False                      # a Like button was tapped in this task

    def check(self, name: str, args: dict[str, Any], screen: dict[str, Any] | None) -> Decision:
        if name in _ALWAYS_ALLOWED:
            return Decision()

        if name == "open_app":
            app = str(args.get("app_name", ""))
            if is_blocked_app(app):
                return Decision(False, reason=f"'{app}' is a money/banking app; Leo never operates those.")
            return Decision()

        if name == "open_url":
            url = str(args.get("url", "")).strip()
            if not url.lower().startswith("https://"):
                return Decision(False, reason="open_url only allows https:// URLs.")
            url_low = url.lower()
            if is_blocked_app(url) or any(w in url_low for w in BLOCKED_APP_WORDS):
                return Decision(False, reason=f"'{url}' is a money/banking site; Leo never operates those.")
            return Decision()

        current_app = (screen or {}).get("app", "")
        if current_app == "com.saathi.agent":
            return Decision(False, reason="This is Leo's own settings screen. Use open_app or home instead.")
        if is_blocked_app(current_app):
            return Decision(False, reason=f"The open app ({current_app}) is a money/banking app. "
                                          "Press back or home, or finish.")

        if name in ("type_text", "paste"):
            el = find_element(screen, args.get("element_id"))
            if el and el.get("pwd"):
                return Decision(False, reason="That is a password field. Never type passwords; "
                                              "finish and ask the user to do it.")
            if name == "paste":
                self.last_typed_text = "copy kiya hua link"
                return Decision()
            text = str(args.get("text", ""))
            if not text.strip():
                return Decision(False, reason="type_text needs the text to write. To put in a copied "
                                              "link or text, use the paste tool instead.")
            self.last_typed_text = text
            return Decision()

        if name == "tap":
            # Judge by what the user sees on the button. The internal resource id is used only for
            # icon-only buttons: ids like "feed_post_card" would otherwise make every post "risky".
            el = find_element(screen, args.get("element_id")) or {}
            visible = " / ".join(p for p in ((el.get("text") or "").strip(), (el.get("desc") or "").strip()) if p)
            label = visible or element_label(screen, args.get("element_id"))
            if label and not self.sharing and is_share_opener(label, screen):
                self.sharing = True       # only opens the share list; "Send" there is confirmed
                self.last_tapped = None
                return Decision()
            if label and any(_contains_word(label, w) for w in _LIKE_WORDS):
                # Seen on a real phone: Like tapped 3 times (like, unlike, like) because the
                # screen did not show the change. One Like tap per task.
                if self.liked:
                    return Decision(False, reason="You already tapped Like in this task; tapping it again "
                                                  "would undo it. Call finish and say it is liked.")
                self.liked = True
                return Decision()
            if label and _contains_word(label, "copy link"):
                self.send_tapped = True   # copying the link was the goal; nothing is sent
                return Decision()
            if label and self.sharing and any(_contains_word(label, w) for w in _SHARE_ELSEWHERE):
                short = label.split(" / ")[0][:40]
                self.send_tapped = True   # handed to another app after the user's yes
                q = f'Should I share this to "{short}"?' if self.language == "english" else f'Kya main ise "{short}" pe share karun?'
                return Decision(True, confirm_question=q)
            if label and is_risky_label(label):
                short = label.split(" / ")[0][:40] or ("this button" if self.language == "english" else "yeh button")
                is_send = _contains_word(label, "send") or "भेज" in label
                if self.language == "english":
                    if self.sharing and is_send:
                        who = (self.last_tapped or "").split(" / ")[0][:40]
                        q = f'Should I send this to "{who}"?' if who else "Should I send this?"
                        self.send_tapped = True
                    elif self.last_typed_text and is_send:
                        q = f'Should I send the message "{self.last_typed_text[:120]}"?'
                        self.send_tapped = True
                    elif is_send:
                        q = "Should I send this?"
                        self.send_tapped = True
                    else:
                        q = f'Should I tap "{short}"?'
                elif self.sharing and is_send:
                    who = (self.last_tapped or "").split(" / ")[0][:40]
                    q = f"Ye \"{who}\" ko bhej doon?" if who else "Ye bhej doon?"
                    self.send_tapped = True   # a "no" ends the task, so this only counts after "yes"
                elif self.last_typed_text and is_send:
                    q = f"Message \"{self.last_typed_text[:120]}\" bhej doon?"
                    self.send_tapped = True
                elif is_send:
                    q = "Ye bhej doon?"
                    self.send_tapped = True
                else:
                    q = f"Kya main \"{short}\" dabaun?"
                return Decision(True, confirm_question=q)
            if label:
                self.last_tapped = label
            return Decision()

        return Decision()
