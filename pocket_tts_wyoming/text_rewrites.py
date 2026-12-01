"""Text normalization for TTS: a Python port of the xn-ptts preprocessor.

Ported from vendor/xn-ptts/ptts/src/preprocess{.rs,/rewrite/*.rs} in
marco-taylor/pocket-tts-german-wyoming, which vendors gradium-ai/xn-ptts
(MIT OR Apache-2.0). The behaviour follows the Rust code rule for rule, quirks included, and was
checked against the compiled Rust original with a differential test.

What it does to a text before it reaches the Pocket TTS tokenizer:

* a character pass: typographic quotes, dashes, bullets, arrows and emoji are dropped or folded;
  ``=``, ``@`` and ``+`` are spelled out in the language; ``;``, parentheses and a ``:`` next to
  whitespace become commas;
* word rewrites ("rules"), the first rule that claims a word wins:
  numbers, currency, dashed-digits, emails, urls  (on by default)
  phones, times, dates                             (opt-in)

Numbers below 1000 and years stay digits on purpose: the model reads those itself. Larger ones
get scale words ("1234" -> "ein Tausend 234").
"""

from __future__ import annotations

import os
import re
import string
import unicodedata
from functools import lru_cache
from typing import Callable, Optional

from ._rewrite_data import CODES_1, CODES_2, CODES_3, TLDS

# --------------------------------------------------------------------------------------------
# Languages
# --------------------------------------------------------------------------------------------

LANGS = ("en", "fr", "de", "es", "pt")

# at, plus, equals, colon, slash, dash, dot, underscore
_SPECIAL = {
    "en": dict(at="at", plus="plus", equals="equals", colon="colon", slash="slash",
               dash="dash", dot="dot", underscore="underscore"),
    "fr": dict(at="arobaze", plus="plus", equals="égal", colon="deux-points", slash="slash",
               dash="tiret", dot="point", underscore="underscore"),
    "de": dict(at="ät", plus="Plus", equals="Gleich", colon="Doppelpunkt", slash="Slash",
               dash="Bindestrich", dot="Punkt", underscore="Unterstrich"),
    "es": dict(at="arroba", plus="mas", equals="igual", colon="dos-puntos", slash="slash",
               dash="guion", dot="punto", underscore="guion bajo"),
    "pt": dict(at="arroba", plus="mais", equals="igual", colon="dois-pontos", slash="slash",
               dash="hifen", dot="ponto", underscore="underscore"),
}

_DECIMAL = {"en": "point", "fr": "virgule", "de": "Komma", "es": "coma", "pt": "vírgula"}


def parse_lang(value: str) -> str:
    lang = value.strip().lower()
    if lang not in LANGS:
        raise ValueError(
            f"unsupported language code: {value}; expected en, fr, de, es, pt, or none to skip "
            "normalization"
        )
    return lang


# --------------------------------------------------------------------------------------------
# Small helpers (rewrite.rs)
# --------------------------------------------------------------------------------------------

_PUNCTUATION = "!?.:,;…"
_DIGITS = "0123456789"
_ASCII_PUNCT = string.punctuation
_ASCII_ALNUM = string.ascii_letters + string.digits

# Rust's char::is_whitespace (Unicode White_Space), which differs from str.isspace().
_WHITESPACE = frozenset(
    "\t\n\v\f\r \u0085      　"
    + "".join(chr(c) for c in range(0x2000, 0x200B))
)


def _is_ws(c: str) -> bool:
    return c in _WHITESPACE


def _suffix(rest: str) -> Optional[str]:
    """The trailing punctuation a rule carries through, or None when `rest` is anything else."""
    return rest if all(c in _PUNCTUATION for c in rest) else None


def _split_suffix(word: str) -> tuple[str, str]:
    body = word.rstrip(_PUNCTUATION)
    return body, word[len(body):]


def _digits(s: str, lo: int, hi: Optional[int]) -> Optional[tuple[str, str]]:
    n = 0
    while n < len(s) and s[n] in _DIGITS:
        n += 1
    if hi is not None:
        n = min(n, hi)
    return (s[:n], s[n:]) if n >= lo else None


def _all_digits(s: str) -> bool:
    return bool(s) and all(c in _DIGITS for c in s)


def _spell_short(word: str) -> str:
    """Two-letter parts of an address spelled out: "fr" -> "F-R", "www" -> "W-W-W"."""
    if word in ("www", "WWW"):
        return "W-W-W"
    if len(word) == 2 and all(ord(c) < 128 for c in word):
        return f"{word[0].upper()}-{word[1].upper()}"
    return word


# --------------------------------------------------------------------------------------------
# numbers.rs
# --------------------------------------------------------------------------------------------

_SCALES = {
    "en": [(10**9, "billion", "billion"), (10**6, "million", "million"),
           (1000, "thousand", "thousand")],
    "fr": [(10**9, "milliard", "milliards"), (10**6, "million", "millions"),
           (1000, "mille", "mille")],
    "de": [(10**9, "Milliarde", "Milliarden"), (10**6, "Million", "Millionen"),
           (1000, "Tausend", "Tausend")],
    "es": [(10**9, "mil millones", "mil millones"), (10**6, "millón", "millones"),
           (1000, "mil", "mil")],
    "pt": [(10**9, "bilhão", "bilhões"), (10**6, "milhão", "milhões"), (1000, "mil", "mil")],
}


def _number_words(word: str, lang: str) -> Optional[tuple[str, str]]:
    """What the numbers rule reads `word` as, and the trailing punctuation it carries through."""
    if word[:1] == "0" and len(word) > 1 and word[1] in _DIGITS:
        return None
    # English groups thousands with commas and marks decimals with a dot. French does neither.
    # The other three mark decimals with a comma and may group with dots, but a dot only groups
    # when every group after the first has three digits.
    group: Optional[str]
    if lang == "en":
        group, point = ",", "."
    elif lang == "fr":
        group, point = None, ","
    else:
        integer = word.rsplit(",", 1)[0] if "," in word else word
        grouped = "." in integer and all(
            i == 0 or len(g.encode()) == 3 for i, g in enumerate(integer.split("."))
        )
        group, point = ("." if grouped else None), ","
    negative = word.startswith("-")
    rest = word[1:] if negative else word
    end = 0
    while end < len(rest) and (rest[end] in _DIGITS or rest[end] == group):
        end += 1
    integer = rest[:end]
    if group is not None:
        integer = integer.rstrip(group)
    if not integer:
        return None
    rest = rest[len(integer):]
    decimal = None
    if rest.startswith(point):
        after = rest[1:]
        n = 0
        while n < len(after) and after[n] in _DIGITS:
            n += 1
        if n > 0:
            decimal, rest = after[:n], after[n:]
    suffix = _suffix(rest)
    if suffix is None:
        return None
    digits = "".join(c for c in integer if c in _DIGITS)
    if not digits:
        return None
    value = int(digits)
    if value >= 1_000_000_000_000:
        return None
    if value < 1000 or 1900 <= value < 2100:
        words = str(value)
    else:
        parts = []
        for div, one, many in _SCALES[lang]:
            count = (value // div) % 1000
            if count == 0:
                continue
            if count == 1:
                if div == 1000 and lang in ("fr", "es", "pt"):
                    # "mille" and "mil" are numeral adjectives: no "1" in front of them.
                    parts.append(one)
                elif lang == "de" and div == 1000:
                    # A bare "1" would be read "eins": inflect the count like an article.
                    parts.append(f"ein {one}")
                elif lang == "de":
                    parts.append(f"eine {one}")
                else:
                    parts.append(f"1 {one}")
            else:
                parts.append(f"{count} {many}")
        if value % 1000 != 0:
            parts.append(str(value % 1000))
        words = " ".join(parts)
    if decimal is not None:
        words = f"{words} {_DECIMAL[lang]} {decimal}"
    if negative:
        minus = {"fr": "moins", "es": "menos", "pt": "menos"}.get(lang, "minus")
        words = f"{minus} {words}"
    return words, suffix


def _numbers(word: str, lang: str) -> Optional[str]:
    result = _number_words(word, lang)
    return None if result is None else result[0] + result[1]


# --------------------------------------------------------------------------------------------
# currency.rs
# --------------------------------------------------------------------------------------------

_CURRENCY_SYMBOLS = "$€£"


def _currency_name(symbol: str, lang: str) -> tuple[str, str]:
    """The currency's name in `lang`, singular and plural."""
    if symbol == "$":
        if lang in ("en", "fr"):
            return "dollar", "dollars"
        if lang == "de":
            return "Dollar", "Dollar"
        return "dólar", "dólares"
    if symbol == "€":
        return ("Euro", "Euro") if lang == "de" else ("euro", "euros")
    return {
        "en": ("pound", "pounds"),
        "fr": ("livre", "livres"),
        "de": ("Pfund", "Pfund"),
        "es": ("libra", "libras"),
        "pt": ("libra", "libras"),
    }[lang]


def _with_name(amount: str, name: str, lang: str) -> str:
    """`amount` followed by the currency's name, with a linking "de" after a scale noun."""
    nouns = {
        "fr": ("million", "millions", "milliard", "milliards"),
        "es": ("millón", "millones"),
        "pt": ("milhão", "milhões", "bilhão", "bilhões"),
    }.get(lang, ())
    if not any(amount.endswith(noun) for noun in nouns):
        return f"{amount} {name}"
    if lang == "fr" and name[:1] in ("a", "e", "i", "o", "u", "é"):
        return f"{amount} d'{name}"
    return f"{amount} de {name}"


def _with_cents(amount: str, symbol: str, lang: str) -> Optional[str]:
    """`amount` read as whole units and cents, when it has exactly two decimals (en and fr)."""
    if lang == "en":
        if "." not in amount:
            return None
        whole, cents = amount.rsplit(".", 1)
        groups = whole.split(",")
        if not (
            _all_digits(whole)
            or all(
                _all_digits(g) and (len(g) <= 3 if i == 0 else len(g) == 3)
                for i, g in enumerate(groups)
            )
        ):
            return None
    elif lang == "fr":
        if "," not in amount:
            return None
        whole, cents = amount.rsplit(",", 1)
        if not _all_digits(whole):
            return None
    else:
        return None
    if len(cents) != 2 or not _all_digits(cents):
        return None
    result = _number_words(whole, lang)
    if result is None:
        return None
    whole_words = result[0]
    one, many = _currency_name(symbol, lang)
    units = _with_name(whole_words, one if whole_words == "1" else many, lang)
    if cents == "00":
        return units
    # "05" is read "5". The subdivision is always plural, and English says cents even for
    # pounds.
    if cents.startswith("0"):
        cents = cents[1:]
    if lang == "fr":
        and_, cent = "et", ("centimes" if symbol == "€" else "cents")
    else:
        and_, cent = "and", "cents"
    if whole_words == "0":
        return f"{cents} {cent}"
    return f"{units} {and_} {cents} {cent}"


def _currency(word: str, lang: str) -> Optional[str]:
    body, suffix = _split_suffix(word)
    # "-$500" reads as "$-500" does.
    if body.startswith("-") and len(body) > 1 and body[1] in _CURRENCY_SYMBOLS:
        return _currency(f"{body[1]}-{body[2:]}{suffix}", lang)
    # The symbol leads or trails, never both: "$5€" is not an amount.
    if body and body[0] in _CURRENCY_SYMBOLS:
        symbol, amount = body[0], body[1:]
    elif body and body[-1] in _CURRENCY_SYMBOLS:
        symbol, amount = body[-1], body[:-1]
    else:
        return None
    spoken = _with_cents(amount, symbol, lang)
    if spoken is not None:
        return f"{spoken}{suffix}"
    result = _number_words(amount, lang)
    if result is None:
        return None
    # Always the plural, even for 1: "$1" reads "1 dollars". A quirk kept from the original.
    _, name = _currency_name(symbol, lang)
    return f"{_with_name(result[0], name, lang)}{suffix}"


# --------------------------------------------------------------------------------------------
# dashed_digits.rs
# --------------------------------------------------------------------------------------------


def _is_sep(c: str) -> bool:
    return c == "-" or c == "_"


def _looks_like_date(groups: list[tuple[str, Optional[str]]]) -> bool:
    def day_month(x: str, y: str) -> bool:
        if len(x) > 2 or len(y) > 2:
            return False
        a, b = int(x), int(y)
        return (1 <= a <= 31 and 1 <= b <= 12) or (1 <= a <= 12 and 1 <= b <= 31)

    if len(groups) != 3:
        return False
    (a, _), (b, _), (c, _) = groups
    return (len(a) == 4 and day_month(b, c)) or (len(c) in (4, 2) and day_month(a, b))


def _dashed_digits(word: str, lang: str) -> Optional[str]:
    body, suffix = _split_suffix(word)
    if not all(c in _DIGITS or _is_sep(c) for c in body):
        return None
    if sum(1 for c in body if _is_sep(c)) < 2:
        return None
    # Cut at the separators; a leading, trailing or doubled separator declines the word.
    groups: list[tuple[str, Optional[str]]] = []
    start = 0
    for i, c in enumerate(body):
        if _is_sep(c):
            if i == start:
                return None
            groups.append((body[start:i], c))
            start = i + 1
    if start == len(body):
        return None
    groups.append((body[start:], None))
    # Only a dashed sequence can be a date: the underscores of "2024_05_12" should be heard.
    if "_" not in body and _looks_like_date(groups):
        return None
    words: list[str] = []
    for group, sep in groups:
        if len(group) >= 4:
            words.extend(group)
        else:
            words.append(group)
        if sep == "_":
            words.append(_SPECIAL[lang]["underscore"])
    return " ".join(words) + suffix


# --------------------------------------------------------------------------------------------
# emails.rs / urls.rs
# --------------------------------------------------------------------------------------------


def _speak(part: str, words: list[str], spoken: Callable[[str], Optional[str]],
           spell: bool = False) -> None:
    """Push the words of `part`, each separator `spoken` has a word for replaced by that word."""
    start = 0
    for i, c in enumerate(part):
        word = spoken(c)
        if word is not None:
            if start < i:
                words.append(_spell_short(part[start:i]) if spell else part[start:i])
            words.append(word)
            start = i + 1
    if start < len(part):
        words.append(_spell_short(part[start:]) if spell else part[start:])


def _email_label(s: str) -> Optional[tuple[str, str]]:
    n = 0
    while n < len(s) and (s[n] in _ASCII_ALNUM or s[n] == "-"):
        n += 1
    return (s[:n], s[n:]) if n > 0 else None


def _emails(word: str, lang: str) -> Optional[str]:
    if "@" not in word:
        return None
    user, rest = word.split("@", 1)
    if not user or not all(c in _ASCII_ALNUM or c in "-_.+" for c in user):
        return None
    first = _email_label(rest)
    if first is None:
        return None
    label, rest = first
    labels = [label]
    while rest.startswith("."):
        nxt = _email_label(rest[1:])
        if nxt is None:
            break
        labels.append(nxt[0])
        rest = nxt[1]
    suffix = _suffix(rest)
    if suffix is None or len(labels) < 2:
        return None
    tld, domain = labels[-1], labels[:-1]
    sc = _SPECIAL[lang]
    words: list[str] = []
    _speak(user, words, {"-": sc["dash"], ".": sc["dot"], "+": sc["plus"],
                         "_": sc["underscore"]}.get)
    words.append(sc["at"])
    for i, label in enumerate(domain):
        if i > 0:
            words.append(sc["dot"])
        _speak(label, words, {"-": sc["dash"]}.get)
    words.append(sc["dot"])
    return f"{' '.join(words)} {_spell_short(tld)}{suffix}"


def _run(s: str, keep: Callable[[str], bool]) -> Optional[tuple[str, str]]:
    n = 0
    while n < len(s) and keep(s[n]):
        n += 1
    return (s[:n], s[n:]) if n > 0 else None


def _is_tld(label: str) -> bool:
    return label.upper() in TLDS


def _urls(word: str, lang: str) -> Optional[str]:
    sc = _SPECIAL[lang]
    words: list[str] = []
    if word.startswith("https://"):
        words.append("H-T-T-P-S")
        rest = word[len("https://"):]
    elif word.startswith("http://"):
        words.append("H-T-T-P")
        rest = word[len("http://"):]
    else:
        rest = word
    if words:
        words.extend([sc["colon"], sc["slash"], sc["slash"]])

    def keep(c: str) -> bool:
        return c.isalnum() or c == "-"

    first = _run(rest, keep)
    if first is None:
        return None
    label, rest = first
    labels = [label]
    while rest.startswith("."):
        nxt = _run(rest[1:], keep)
        if nxt is None:
            break
        labels.append(nxt[0])
        rest = nxt[1]
    path_run = _run(rest, lambda c: c.isalnum() or c == "-" or c == "/")
    if path_run is not None:
        path, rest = path_run
    else:
        path = None
    suffix = _suffix(rest)
    if suffix is None:
        return None
    tld = labels[-1]
    if len(labels) < 2 or not _is_tld(tld):
        return None
    capitalized = any(c.isupper() for c in tld) and any(c.islower() for c in tld)
    if capitalized and not words and labels[0].lower() != "www":
        return None

    def spoken(c: str) -> Optional[str]:
        if c == "-":
            return sc["dash"]
        if c == "/":
            return sc["slash"]
        if c in _DIGITS:
            return c
        return None

    for i, label in enumerate(labels):
        if i > 0:
            words.append(sc["dot"])
        _speak(label, words, spoken, spell=True)
    if path is not None:
        _speak(path, words, spoken, spell=True)
    return " ".join(words) + suffix


# --------------------------------------------------------------------------------------------
# times.rs / dates.rs
# --------------------------------------------------------------------------------------------


def _parse_time(word: str, separators: str) -> Optional[tuple[str, str, str, str]]:
    first = _digits(word, 1, 2)
    if first is None:
        return None
    hour, rest = first
    if not rest or rest[0] not in separators:
        return None
    separator = rest[0]
    second = _digits(rest[1:], 2, 4)
    if second is None:
        return None
    minutes, rest = second
    if len(hour) == 2 and hour.startswith("0"):
        hour = hour[1:]
    return hour, minutes, separator, rest


def _times(word: str, lang: str) -> Optional[str]:
    if lang == "en":
        parsed = _parse_time(word, ":.")
        if parsed is None:
            return None
        hour, minutes, separator, rest = parsed
        meridiem = ""
        for m in ("AM", "PM", "am", "pm"):
            if rest.startswith(m):
                meridiem, rest = m, rest[len(m):]
                break
        suffix = _suffix(rest)
        if suffix is None:
            return None
        if separator == "." and not meridiem:
            return None
        time = hour if minutes == "00" else f"{hour}-{minutes}"
        return f"{time}{suffix}" if not meridiem else f"{time} {meridiem.upper()}{suffix}"
    if lang == "fr":
        parsed = _parse_time(word, ":hH")
        if parsed is None:
            return None
        hour, minutes, _, rest = parsed
        suffix = _suffix(rest)
        return None if suffix is None else f"{hour}h{minutes}{suffix}"
    if lang == "de":
        parsed = _parse_time(word, ":.")
        if parsed is None:
            return None
        hour, minutes, _, rest = parsed
        suffix = _suffix(rest)
        if suffix is None:
            return None
        return f"{hour} Uhr{suffix}" if minutes == "00" else f"{hour} Uhr {minutes}{suffix}"
    return None


def _dates(word: str, lang: str) -> Optional[str]:
    first = _digits(word, 1, 2)
    if first is None or not first[1].startswith("/"):
        return None
    day = first[0]
    second = _digits(first[1][1:], 1, 2)
    if second is None:
        return None
    month, rest = second
    year = None
    if rest.startswith("/"):
        y = _digits(rest[1:], 2, 4)
        if y is not None:
            year, rest = y
    suffix = _suffix(rest)
    if suffix is None:
        return None
    if year is None:
        return f"{day}-{month}{suffix}"
    return f"{day}-{month} {year}{suffix}"


# --------------------------------------------------------------------------------------------
# phones.rs
# --------------------------------------------------------------------------------------------


def _group(number: str, lens: list[int], then: int, dashed: bool, lang: str) -> str:
    groups: list[str] = []
    group: list[str] = []
    for digit in number:
        group.append("zero" if (dashed and lang == "en" and digit == "0") else digit)
        if len(group) >= (lens[len(groups)] if len(groups) < len(lens) else then):
            groups.append(("-" if dashed else "").join(group))
            group = []
    if group:
        groups.append(("-" if dashed else "").join(group))
    return " ".join(groups)


def _uk(number: str, lang: str) -> str:
    zero = 1 if number.startswith("0") else 0
    if number[zero:].startswith("2"):
        return _group(number, [2 + zero, 4, 4], 4, True, lang)
    return _group(number, [3 + zero, 3, 4], 4, True, lang)


def _de_phone(number: str, lang: str) -> str:
    zero = 1 if number.startswith("0") else 0
    national = number[zero:]
    if national.startswith(("15", "16", "17")):
        return _group(number, [2 + zero, 1, 1], 2, True, lang)
    if national.startswith(("30", "40", "69")):
        return _group(number, [2 + zero], 2, True, lang)
    return _group(number, [3 + zero], 2, True, lang)


def _country_code(number: str) -> Optional[tuple[str, str]]:
    for i, codes in enumerate((CODES_1, CODES_2, CODES_3)):
        if len(number) < i + 1:
            continue
        code, rest = number[: i + 1], number[i + 1:]
        if code in codes:
            return code, rest
    return None


def _phones(word: str, lang: str) -> Optional[str]:
    international = word.startswith("+")
    rest = word[1:] if international else word
    first = _digits(rest, 1, None)
    if first is None:
        return None
    number, rest = first
    suffix = _suffix(rest)
    if suffix is None:
        return None
    if international:
        if len(number) < 6:
            return None
        cc = _country_code(number)
        if cc is None:
            return None
        code, number = cc
        if code == "1":
            spoken = _group(number, [3, 3, 4], 3, True, lang)
        elif code in ("34", "351"):
            spoken = _group(number, [3, 3, 3], 3, True, lang)
        elif code == "44":
            spoken = _uk(number, lang)
        elif code == "49":
            spoken = _de_phone(number, lang)
        else:
            # French numbers among them: in pairs, read as numbers in French and digit by digit
            # in the other languages.
            spoken = _group(number, [2 - len(number) % 2], 2, lang != "fr", lang)
        spoken = f"{_SPECIAL[lang]['plus']} {code} {spoken}"
    else:
        if not number.startswith("0"):
            return None
        if lang == "fr" and len(number) == 10:
            spoken = _group(number, [], 2, False, lang)
        elif lang == "en" and len(number) == 11:
            spoken = _uk(number, lang)
        elif lang == "de" and len(number) in (10, 11):
            spoken = _de_phone(number, lang)
        else:
            return None
    return f"{spoken}{suffix}"


# --------------------------------------------------------------------------------------------
# Rules (rewrite.rs)
# --------------------------------------------------------------------------------------------

# Every rule, in the order they are tried, and whether the default set runs it. Phone numbers,
# times and dates are left out of the defaults: "1/2" is as often a fraction as a date, and a run
# of digits as often a quantity as a phone number.
_RULES: list[tuple[str, Callable[[str, str], Optional[str]], bool]] = [
    ("numbers", _numbers, True),
    ("currency", _currency, True),
    ("dashed-digits", _dashed_digits, True),
    ("emails", _emails, True),
    ("urls", _urls, True),
    ("phones", _phones, False),
    ("times", _times, False),
    ("dates", _dates, False),
]

RULE_NAMES = tuple(name for name, _, _ in _RULES)
DEFAULT: frozenset[str] = frozenset(name for name, _, default in _RULES if default)
ALL: frozenset[str] = frozenset(RULE_NAMES)
NONE: frozenset[str] = frozenset()


def parse_rules(spec: str) -> frozenset[str]:
    """`default`, `all`, `none`, or a comma-separated list of rule names."""
    s = spec.strip().lower()
    if s == "default":
        return DEFAULT
    if s == "all":
        return ALL
    if s in ("none", "off"):
        return NONE
    chosen = set()
    for name in s.split(","):
        name = name.strip()
        if name not in RULE_NAMES:
            raise ValueError(
                f"unknown rewrite rule: {name}; expected default, all, none, or any of: "
                + ", ".join(RULE_NAMES)
            )
        chosen.add(name)
    return frozenset(chosen)


def rewrite_word(word: str, lang: str, rules: frozenset[str]) -> Optional[str]:
    """Rewrite `word` under `rules`, or None when no rule claims it."""
    for name, rule, _ in _RULES:
        if name in rules:
            result = rule(word, lang)
            if result is not None:
                return result
    return None


# --------------------------------------------------------------------------------------------
# Character pass and word loop (preprocess.rs)
# --------------------------------------------------------------------------------------------

_DOUBLE_QUOTES = frozenset("»«‹›“”„‟″‶⹂❝❞❠〝〞〟＂")
_SINGLE_QUOTES = frozenset("‘’‚‛′‵❛❜❟＇ʼʻʹ´`")


def _is_emoji(c: str) -> bool:
    o = ord(c)
    return 0x1F600 <= o <= 0x1FAFF or 0x2600 <= o <= 0x27BF or 0x1F1E6 <= o <= 0x1F1FF


class _Appender:
    """Character sink that keeps the output free of punctuation pile-ups: a `.` or `,` swallows
    any whitespace and punctuation right before it, and runs of whitespace collapse."""

    def __init__(self) -> None:
        self.buf: list[str] = []

    def _keeps(self, last: str) -> bool:
        if last in "\"'@+":
            return True
        if last == "$":
            return len(self.buf) >= 2 and self.buf[-2] in _DIGITS
        return False

    def push(self, c: str) -> None:
        if c == "." or c == ",":
            while self.buf and (
                _is_ws(self.buf[-1])
                or (self.buf[-1] in _ASCII_PUNCT and not self._keeps(self.buf[-1]))
            ):
                self.buf.pop()
        self.buf.append(c)

    def push_str(self, s: str) -> None:
        for c in s:
            self.push(c)

    def push_whitespace(self) -> None:
        if self.buf and not _is_ws(self.buf[-1]):
            self.push(" ")

    def pop_whitespace(self) -> None:
        while self.buf and _is_ws(self.buf[-1]):
            self.buf.pop()

    def push_spoken(self, word: str) -> None:
        self.push_whitespace()
        self.push_str(word)
        self.push_whitespace()

    def into_string(self) -> str:
        self.pop_whitespace()
        return "".join(self.buf)


def _spell_symbols(word: str, lang: str, rules: frozenset[str]) -> str:
    """Spell out the `@` and `+` of a word no rule claimed, then give the pieces another turn at
    the rules: "1500+20" reads "1 Tausend 500 Plus 20"."""
    if "@" not in word and "+" not in word:
        return word
    sc = _SPECIAL[lang]
    res = _Appender()
    for c in word:
        if c == "@":
            res.push_spoken(sc["at"])
        elif c == "+":
            res.push_spoken(sc["plus"])
        else:
            res.push(c)
    text = res.into_string()
    out = []
    for w in text.split(" "):
        rewritten = rewrite_word(w, lang, rules)
        out.append(w if rewritten is None else rewritten)
    return " ".join(out)


def normalize_text(text: str, lang: str, rules: frozenset[str] = DEFAULT) -> str:
    """Rewrite `text` into the character set the model was trained on, then apply `rules` word
    by word."""
    sc = _SPECIAL[lang]
    res = _Appender()
    prev: Optional[str] = None
    n = len(text)
    for i, c in enumerate(text):
        nxt = text[i + 1] if i + 1 < n else None
        if c in _DOUBLE_QUOTES:
            res.push('"')
        elif c in _SINGLE_QUOTES:
            res.push("'")
        elif c in "‐‑‒―":
            res.push("-")
        elif c in "–*—[]{}":
            res.push_whitespace()
        elif c in "•‣◦·→←↑↓➡➜":
            res.push_whitespace()
        elif c == "…":
            res.push(".")
        elif c == "=":
            res.push_spoken(sc["equals"])
        elif (
            c == ":"
            and prev is not None and not _is_ws(prev)
            and nxt is not None and not _is_ws(nxt)
        ):
            res.push(":")
        elif c in ";:()":
            res.pop_whitespace()
            res.push(",")
            res.push_whitespace()
        elif _is_emoji(c) or unicodedata.category(c) == "Cc" or _is_ws(c):
            res.push_whitespace()
        else:
            res.push(c)
        prev = c
    out = []
    for word in res.into_string().split(" "):
        rewritten = rewrite_word(word, lang, rules)
        out.append(_spell_symbols(word, lang, rules) if rewritten is None else rewritten)
    return " ".join(out)


# --------------------------------------------------------------------------------------------
# Glue for the Wyoming handler
# --------------------------------------------------------------------------------------------

_TRUE = ("1", "true", "yes", "on")



@lru_cache(maxsize=1)
def _settings() -> tuple[bool, str, frozenset[str], bool]:
    enabled = os.environ.get("POCKET_TTS_NORMALIZE", "true").strip().lower() in _TRUE
    mode = os.environ.get("POCKET_TTS_NORMALIZER", "safe").strip().lower()
    if mode not in ("safe", "plain", "rewrites"):
        raise ValueError("POCKET_TTS_NORMALIZER must be safe, plain or rewrites")
    rules = parse_rules(os.environ.get("POCKET_TTS_REWRITES", "default"))
    spell_all = os.environ.get("POCKET_TTS_SPELL_ALL", "true").strip().lower() in _TRUE
    return enabled, mode, rules, spell_all


def normalize_for_tts(text: str, language_code: str) -> str:
    """Normalize `text` for the Pocket TTS language `language_code` ("de", "en", ...).

    German (the default profile) uses the project's own German normalizer, which spells out all
    numbers, units, times, dates, euro amounts and a few abbreviations and leaves technical
    tokens alone; afterwards the character pass cleans quotes, emoji and so on. Other languages
    use the generic rewrite rules.

    Environment variables:
      POCKET_TTS_NORMALIZE   true (default) / false
      POCKET_TTS_NORMALIZER  safe (default), plain or rewrites. German only: "safe" and "plain"
                             are the German normalizer with / without euro, abbreviation and
                             month rules; "rewrites" forces the generic rules for German too.
      POCKET_TTS_REWRITES    default (default), all, none, or a list of rule names; used for
                             every language except German in safe/plain mode.
      POCKET_TTS_SPELL_ALL   true (default): in German, spell out every number that is still
                             left afterwards (IPs, versions, phone numbers, ids, "007").
    """
    enabled, mode, rules, spell_all = _settings()
    lang = language_code.strip().lower()
    if not enabled or lang not in LANGS:
        return text
    if lang == "de":
        from . import german_normalizer

        if mode == "safe":
            text = german_normalizer.normalize_safe(text)
        elif mode == "plain":
            text = german_normalizer.normalize(text)
        else:
            text = normalize_text(text, "de", rules)
        if spell_all:
            text = german_normalizer.spell_remaining_numbers(text)
        return normalize_text(text, "de", NONE)
    return normalize_text(text, lang, rules)
