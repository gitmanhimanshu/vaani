"""Turns spoken number words in a transcript into digits.

Sarvam writes what it hears as words ("paintalis", "ek sau bees", "forty five").
This module changes them to digits ("45", "120", "45") before the text is shown
or sent to the model.

Words that are also everyday words are changed only when the meaning is clear:
  - 1 to 10 ("ek", "do", "saat", "das", "one", "five") are changed only inside a
    bigger number ("do hazaar" -> 2000) or in a row of 3 or more digits
    ("nau aath saat" -> 987). So "bhej do" and "ek message" stay as they are.
  - "saath" (60, but also "with") is treated the same way.
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------- word lists
# Roman Hindi spellings. Spelling variants are reduced by _key() (ee->i, oo->u,
# w->v, repeated letters collapsed), so only clearly different spellings are listed.
_HI_ROMAN = {
    0: "shunya sunya", 1: "ek", 2: "do", 3: "teen tin", 4: "char chaar", 5: "paanch panch",
    6: "chhah chhe chhai chhey chah chhaha", 7: "saat", 8: "aath", 9: "nau nao", 10: "das dus",
    11: "gyarah gyara gyaarah igyarah", 12: "barah baarah", 13: "terah", 14: "chaudah chauda chodah",
    15: "pandrah pandra pandhrah", 16: "solah", 17: "satrah satra sattrah", 18: "atharah athara attharah",
    19: "unnis unees", 20: "bees",
    21: "ikkis ikkees", 22: "bais baais baees", 23: "teis teees teyis", 24: "chaubis chobis",
    25: "pachis pachchis pachhis", 26: "chhabbis chabbis", 27: "sattais sataees sattaees",
    28: "atthais athais athaees", 29: "untis untees unatis", 30: "tees",
    31: "iktis ikattis ekatis", 32: "battis", 33: "taintis tetis tentis tetees", 34: "chauntis chautis chontis",
    35: "paintis pentis", 36: "chhattis chattis", 37: "saintis sentis", 38: "adtis artis adatis arthis",
    39: "untalis unchalis untaalees", 40: "chalis chaalees chalees",
    41: "iktalis ikatalis ektalis", 42: "bayalis byalis beyalis", 43: "taintalis tetalis tentalis",
    44: "chauvalis chavalis chaualis chauwalis", 45: "paintalis pentalis paintaalees",
    46: "chhiyalis chiyalis chhiyaalees", 47: "saintalis sentalis", 48: "adtalis artalis adatalis",
    49: "unchas unchaas", 50: "pachas pachaas",
    51: "ikyavan ekyavan ikyaavan", 52: "bavan baavan", 53: "tirpan tirepan", 54: "chauvan chauwan chovan",
    55: "pachpan", 56: "chhappan chhapan chappan", 57: "sattavan sattaavan", 58: "atthavan athavan",
    59: "unsath unsaath", 60: "saath sath",
    61: "iksath iksaath ekasath", 62: "basath baasath", 63: "tirsath tresath tirsaath",
    64: "chausath chaunsath chausaath", 65: "painsath pensath", 66: "chhiyasath chiyasath",
    67: "sadsath sarsath", 68: "adsath arsath adsaath", 69: "unhattar", 70: "sattar",
    71: "ikhattar ekhattar", 72: "bahattar", 73: "tihattar", 74: "chauhattar", 75: "pachhattar pachattar",
    76: "chhihattar chihattar", 77: "sathattar satattar sathhattar", 78: "athhattar athattar",
    79: "unasi unyasi unaasi", 80: "assi",
    81: "ikyasi ekyasi", 82: "bayasi", 83: "tirasi", 84: "chaurasi", 85: "pachasi", 86: "chhiyasi chiyasi",
    87: "sattasi", 88: "atthasi athasi", 89: "navasi nawasi", 90: "nabbe nabbey",
    91: "ikyanve ikyanave", 92: "banve baanave banave", 93: "tiranve tiranave", 94: "chauranve chauranave",
    95: "pachanve pachanave", 96: "chhiyanve chhiyanave", 97: "sattanve sattanave", 98: "atthanve atthanave",
    99: "ninyanve ninyanave nindyanve",
}

_HI_DEVANAGARI = {
    0: "शून्य", 1: "एक", 2: "दो", 3: "तीन", 4: "चार", 5: "पाँच पांच", 6: "छह छः छे", 7: "सात", 8: "आठ",
    9: "नौ", 10: "दस", 11: "ग्यारह", 12: "बारह", 13: "तेरह", 14: "चौदह", 15: "पंद्रह पन्द्रह", 16: "सोलह",
    17: "सत्रह", 18: "अठारह", 19: "उन्नीस", 20: "बीस", 21: "इक्कीस", 22: "बाईस", 23: "तेईस", 24: "चौबीस",
    25: "पच्चीस", 26: "छब्बीस", 27: "सत्ताईस", 28: "अट्ठाईस", 29: "उनतीस", 30: "तीस", 31: "इकतीस",
    32: "बत्तीस", 33: "तैंतीस", 34: "चौंतीस", 35: "पैंतीस", 36: "छत्तीस", 37: "सैंतीस", 38: "अड़तीस",
    39: "उनतालीस", 40: "चालीस", 41: "इकतालीस", 42: "बयालीस", 43: "तैंतालीस", 44: "चवालीस चौवालीस",
    45: "पैंतालीस", 46: "छियालीस", 47: "सैंतालीस", 48: "अड़तालीस", 49: "उनचास", 50: "पचास",
    51: "इक्यावन", 52: "बावन", 53: "तिरपन तिरेपन", 54: "चौवन", 55: "पचपन", 56: "छप्पन", 57: "सत्तावन",
    58: "अट्ठावन", 59: "उनसठ", 60: "साठ", 61: "इकसठ", 62: "बासठ", 63: "तिरसठ", 64: "चौंसठ", 65: "पैंसठ",
    66: "छियासठ", 67: "सड़सठ सरसठ", 68: "अड़सठ", 69: "उनहत्तर", 70: "सत्तर", 71: "इकहत्तर", 72: "बहत्तर",
    73: "तिहत्तर", 74: "चौहत्तर", 75: "पचहत्तर", 76: "छिहत्तर", 77: "सतहत्तर", 78: "अठहत्तर",
    79: "उनासी उन्यासी", 80: "अस्सी", 81: "इक्यासी", 82: "बयासी", 83: "तिरासी", 84: "चौरासी", 85: "पचासी",
    86: "छियासी", 87: "सत्तासी", 88: "अट्ठासी", 89: "नवासी", 90: "नब्बे", 91: "इक्यानवे", 92: "बानवे",
    93: "तिरानवे", 94: "चौरानवे", 95: "पचानवे", 96: "छियानवे", 97: "सत्तानवे", 98: "अट्ठानवे", 99: "निन्यानवे",
}

_EN = {
    0: "zero", 1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight",
    9: "nine", 10: "ten", 11: "eleven", 12: "twelve", 13: "thirteen", 14: "fourteen", 15: "fifteen",
    16: "sixteen", 17: "seventeen", 18: "eighteen", 19: "nineteen", 20: "twenty", 30: "thirty",
    40: "forty fourty", 50: "fifty", 60: "sixty", 70: "seventy", 80: "eighty", 90: "ninety",
}

_MULTIPLIERS = {
    "sau": 100, "hundred": 100, "सौ": 100,
    "hazaar": 1000, "hazar": 1000, "hajar": 1000, "hajaar": 1000, "thousand": 1000, "हज़ार": 1000, "हजार": 1000,
    "lakh": 100_000, "laakh": 100_000, "lac": 100_000, "लाख": 100_000,
    "crore": 10_000_000, "karod": 10_000_000, "karor": 10_000_000, "करोड़": 10_000_000, "करोड": 10_000_000,
}

# Values that are also everyday words, so they are never changed when they stand alone
_AMBIGUOUS_VALUES = set(range(0, 11)) | {60}


def _key(word: str) -> str:
    w = word.lower().replace("w", "v").replace("ee", "i").replace("oo", "u")
    return re.sub(r"(.)\1+", r"\1", w)


_SMALL: dict[str, int] = {}
for _table in (_HI_ROMAN, _EN):
    for _value, _words in _table.items():
        for _w in _words.split():
            _SMALL.setdefault(_key(_w), _value)
for _value, _words in _HI_DEVANAGARI.items():
    for _w in _words.split():
        _SMALL.setdefault(_w, _value)

_MULT: dict[str, int] = {}
for _w, _v in _MULTIPLIERS.items():
    _MULT[_w] = _v
    _MULT[_key(_w)] = _v

# English tens that can take a unit after them ("forty five")
_EN_TENS = {_key(w): v for v, ws in _EN.items() if v >= 20 for w in ws.split()}

_WORD = re.compile(r"[A-Za-zऀ-ॿ]+|\d+")


def _lookup(word: str) -> tuple[str, int] | None:
    """('num', value) for 0..99, ('mult', value) for sau/hazaar/lakh/crore, else None."""
    if word.isdigit():
        return ("num", int(word))
    if word in _MULT:
        return ("mult", _MULT[word])
    if word in _SMALL:
        return ("num", _SMALL[word])
    k = _key(word)
    if k in _MULT:
        return ("mult", _MULT[k])
    if k in _SMALL:
        return ("num", _SMALL[k])
    return None


def _value_of(items: list[tuple[str, int, str]]) -> int:
    """Indian/English place value: [n] crore [n] lakh [n] hazaar [n] sau [n]."""
    total, current = 0, 0
    for kind, value, _ in items:
        if kind == "num":
            current += value
        elif value == 100:
            current = (current or 1) * 100
        else:
            total += (current or 1) * value
            current = 0
    return total + current


def _convert_run(items: list[tuple[str, int, str]]) -> str | None:
    """Digits for a run of number words, or None to leave the words as they are."""
    if any(kind == "mult" for kind, _, _ in items):
        return str(_value_of(items))
    # Row of single digits, e.g. a phone number: "nau aath saat chhah"
    if len(items) >= 3 and all(v <= 9 and not w.isdigit() for _, v, w in items):
        return "".join(str(v) for _, v, _ in items)
    if len(items) == 2:
        (_, a, wa), (_, b, wb) = items
        if _key(wa) in _EN_TENS and 1 <= b <= 9:       # "forty five"
            return str(a + b)
    if len(items) == 1:
        _, v, w = items[0]
        if not w.isdigit() and v not in _AMBIGUOUS_VALUES:
            return str(v)
    return None


def _split_runs(items):
    """Split a run where two plain numbers follow each other ("bees pachis" = 20-25)."""
    runs, cur = [], []
    for it in items:
        if cur and it[0] == "num" and cur[-1][0] == "num":
            prev_word, prev_val = cur[-1][2], cur[-1][1]
            single_digits = prev_val <= 9 and it[1] <= 9
            en_tens = _key(prev_word) in _EN_TENS and 1 <= it[1] <= 9
            if not (single_digits or en_tens):
                runs.append(cur)
                cur = []
        cur.append(it)
    if cur:
        runs.append(cur)
    return runs


def words_to_digits(text: str) -> str:
    """'Rahul ko likho main paintalis minute mein aaunga' -> '... main 45 minute ...'."""
    if not text:
        return text
    tokens = list(_WORD.finditer(text))
    out: list[str] = []
    pos = 0
    i = 0
    while i < len(tokens):
        found = _lookup(tokens[i].group(0))
        if not found:
            i += 1
            continue
        # Collect neighbouring number words (only spaces/hyphens between them)
        j = i
        group = []
        while j < len(tokens):
            f = _lookup(tokens[j].group(0))
            if not f:
                # "one hundred and twenty": skip "and" between a multiplier and a number
                nxt = _lookup(tokens[j + 1].group(0)) if j + 1 < len(tokens) else None
                if (tokens[j].group(0).lower() == "and" and group and group[-1][0] == "mult"
                        and nxt and nxt[0] == "num"):
                    j += 1
                    continue
                break
            if group and text[tokens[j - 1].end():tokens[j].start()].strip(" -") != "":
                break
            group.append((f[0], f[1], tokens[j].group(0), tokens[j]))
            j += 1
        k = 0
        for run in _split_runs([(a, b, c) for a, b, c, _ in group]):
            run_tokens = [t for _, _, _, t in group[k:k + len(run)]]
            k += len(run)
            digits = _convert_run(run)
            if digits is not None:
                out.append(text[pos:run_tokens[0].start()])
                out.append(digits)
                pos = run_tokens[-1].end()
        i = j
    out.append(text[pos:])
    return "".join(out)
