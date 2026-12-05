"""Understands short spoken replies: the wake word, yes/no answers and stop words."""

from __future__ import annotations

import re

_TOKEN = re.compile(r"[\wऀ-ॿ]+")

# Wake words by assistant name, plus the ways speech-to-text may write them.
# Leo: deliberately NOT "le lo" / "lelo" (Hindi "take it"), which sounds close but is an everyday phrase.
WAKE_SETS = {
    "leo": {
        "leo", "lio", "liyo", "leyo", "liyon", "lion", "leeo",
        "लियो", "लीओ", "लिओ", "लियों", "लीयो", "लेओ", "ल्यो",
        "ਲੀਓ", "ਲਿਓ",  # in case speech-to-text picks Punjabi script
    },
    "jarvis": {
        "jarvis", "jarvish", "jarwis", "jaarvis", "jarviss", "jervis", "jarves", "jarvees", "jarwish",
        "javis", "javish", "jaavis", "jarbis", "jarvice", "jaalis", "jarvees", "jaarvish",
        "जार्विस", "जारविस", "जर्विस", "जार्विश", "जारवीस", "जार्वीस", "जारविश", "जारवेस", "जरविस",
        "जाविस", "जावीस", "जाविश",
    },
}
# Seen from speech-to-text on the PC mic: "Hello Javis", "Hejaalis" (= "Hey Jarvis" run together)
_HEY = ("hey", "hay", "hei", "he", "hi")
WAKE_WORDS = set(WAKE_SETS["leo"])

YES_WORDS = {
    "haan", "han", "haa", "ha", "haanji", "hanji", "yes", "yeah", "yep", "ok", "okay", "theek",
    "thik", "sure", "bhejo", "bhej", "karo", "kar", "chalo", "done",
    "हाँ", "हां", "हा", "हाँजी", "हांजी", "जी", "ठीक", "ओके", "भेजो", "भेज", "करो", "कर",
}
NO_WORDS = {
    "nahi", "nahin", "nai", "na", "no", "nope", "mat", "cancel", "ruko", "rukko", "mana",
    "नहीं", "नही", "ना", "मत", "रुको", "कैंसल", "कैंसिल",
}
STOP_WORDS = {
    "ruko", "rukko", "rukjao", "stop", "cancel", "bas", "band", "chhodo",
    "रुको", "रुक", "बस", "बंद", "कैंसल", "कैंसिल", "छोड़ो", "स्टॉप",
}


# Words a sentence does not end on when the speaker has finished ("...aur", "...ki main")
UNFINISHED_ENDINGS = {
    "aur", "ki", "ke", "ka", "ko", "kii", "phir", "fir", "matlab", "jo", "lekin", "par", "ya",
    "agar", "jab", "kyunki", "jaise", "se", "mein", "main", "mai", "mujhe", "usko", "uske", "wo", "woh",
    "and", "so", "the", "to", "or", "but", "because", "like",
    "और", "कि", "के", "का", "को", "फिर", "मतलब", "जो", "लेकिन", "या", "अगर", "जब", "क्योंकि", "से", "में",
}
# Strong stop words, used while Leo itself is talking (its own echo may contain "bas" / "band")
HARD_STOP_WORDS = {"ruko", "rukko", "rukjao", "ruk", "stop", "chup", "रुको", "रुक", "स्टॉप", "चुप"}


def tokens(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN.findall(text or "")]


def ends_unfinished(text: str) -> bool:
    toks = tokens(text)
    return bool(toks) and toks[-1] in UNFINISHED_ENDINGS


def is_hard_stop(text: str) -> bool:
    toks = tokens(text)
    return 0 < len(toks) <= 4 and any(t in HARD_STOP_WORDS for t in toks)


def yes_no(text: str) -> bool | None:
    """True for yes, False for no, None if the reply is neither."""
    toks = tokens(text)
    if any(t in NO_WORDS for t in toks):
        return False
    if any(t in YES_WORDS for t in toks):
        return True
    return None


def is_stop(text: str) -> bool:
    toks = tokens(text)
    return 0 < len(toks) <= 4 and any(t in STOP_WORDS for t in toks)


def _norm(word: str) -> str:
    """Lowercase and collapse repeated letters, so saathi / sathi / saathhi compare equal."""
    return re.sub(r"(.)\1+", r"\1", word.lower())


_NORM_WAKE = {_norm(w) for w in WAKE_WORDS}
_FUZZY_NAME = ""   # set for "jarvis": close Roman spellings also wake it


def _edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _is_wake(word: str) -> bool:
    w = _norm(word)
    if w in _NORM_WAKE:
        return True
    for hey in _HEY:   # "Hejarvis", "Heyjavis": greeting and name written as one word
        if w.startswith(hey) and len(w) > len(hey) + 3 and w[len(hey):] in _NORM_WAKE:
            return True
    # "Jarvis" written another way (Javis, Jaarwis, Jarvees): starts with j, ends in s/sh, at most
    # 2 letters different. Ordinary Hindi words like "jaise", "jis", "jab" are far from it.
    if _FUZZY_NAME and w.isascii() and w.startswith("j") and w.endswith(("s", "sh")) and 4 <= len(w) <= 8:
        return _edit_distance(w, _FUZZY_NAME) <= 2
    return False


def set_wake_name(name: str) -> None:
    """Use the wake word of this assistant name ("Leo" or "Jarvis"; another name is used as is)."""
    global WAKE_WORDS, _NORM_WAKE, _FUZZY_NAME
    key = (name or "leo").strip().lower()
    WAKE_WORDS = set(WAKE_SETS.get(key, {key}))
    _NORM_WAKE = {_norm(w) for w in WAKE_WORDS}
    _FUZZY_NAME = _norm(key) if key == "jarvis" else ""


def strip_wake(text: str) -> str | None:
    """If the text starts with the wake word (within the first 3 words), return what follows it.

    Speech-to-text sometimes splits the word ("Saath hi"), so two neighbouring words are
    also tried joined together. Returns None when the wake word is not there, "" when only
    the wake word was said.
    """
    matches = list(_TOKEN.finditer(text or ""))
    for i in range(min(3, len(matches))):
        if _is_wake(matches[i].group(0)):
            return text[matches[i].end():].strip(" ,.!?।-:;")
        if i + 1 < len(matches):
            joined = _norm(matches[i].group(0) + matches[i + 1].group(0))
            if joined in _NORM_WAKE:
                return text[matches[i + 1].end():].strip(" ,.!?।-:;")
    return None
