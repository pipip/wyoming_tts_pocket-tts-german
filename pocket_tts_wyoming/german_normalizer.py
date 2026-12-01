"""Conservative German speech normalization for TTS.

A Python port of ``crates/pocket-tts-wyoming/src/german_normalizer.rs`` (``normalize`` and
``normalize_safe``) and ``safe_rules.rs`` from marco-taylor/pocket-tts-german-wyoming (MIT).
The behaviour follows the Rust code rule for rule and was checked against the compiled
original with a differential test.

What it does: numbers are spelled out as German words ("125" -> "einhundertfünfundzwanzig"),
including decimals with a comma, negative numbers and German thousands grouping; quantities get
their unit in singular or plural ("2,4 kW" -> "zwei Komma vier Kilowatt"); times ("18:30" ->
"achtzehn Uhr dreißig") and calendar dates with the right ordinal ("am 3.1." -> "am dritten
Januar"); and ``normalize_safe`` adds Euro/Cent amounts and the abbreviations "z. B.", "ca.",
"bzw.", "inkl.", "Nr." (after a device word), "etc." and day-month dates written with a month
name. Technical tokens (IP addresses, phone numbers, paths, URLs, ids such as
``sensor.wohnzimmer_2``) are left exactly as they are.

All positions are character offsets (the Rust code uses byte offsets; the results are the same).
"""

from __future__ import annotations

from typing import NamedTuple, Optional

# --------------------------------------------------------------------------------------------
# Cardinal numbers
# --------------------------------------------------------------------------------------------

_SMALL = ("null", "eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun",
          "zehn", "elf", "zwölf", "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn",
          "achtzehn", "neunzehn")
_TENS = ("", "", "zwanzig", "dreißig", "vierzig", "fünfzig", "sechzig", "siebzig", "achtzig",
         "neunzig")
_BIG = (
    (1_000_000_000_000_000_000, "Trillion", "Trillionen"),
    (1_000_000_000_000_000, "Billiarde", "Billiarden"),
    (1_000_000_000_000, "Billion", "Billionen"),
    (1_000_000_000, "Milliarde", "Milliarden"),
    (1_000_000, "Million", "Millionen"),
)
_U64_MAX = 2**64 - 1


def _under_thousand(n: int) -> str:
    if n < 20:
        return _SMALL[n]
    if n < 100:
        unit = n % 10
        if unit == 0:
            return _TENS[n // 10]
        return ("ein" if unit == 1 else _SMALL[unit]) + "und" + _TENS[n // 10]
    hundreds = n // 100
    return (
        ("ein" if hundreds == 1 else _SMALL[hundreds])
        + "hundert"
        + ("" if n % 100 == 0 else _under_thousand(n % 100))
    )


def cardinal(n: int) -> str:
    """The German cardinal for 0 <= n < 2**64 (long scale: Milliarde = 10^9, Billion = 10^12)."""
    if n < 1000:
        return _under_thousand(n)
    if n < 1_000_000:
        thousands = n // 1000
        return (
            ("ein" if thousands == 1 else _under_thousand(thousands))
            + "tausend"
            + ("" if n % 1000 == 0 else _under_thousand(n % 1000))
        )
    for scale, singular, plural in _BIG:
        if n >= scale:
            count = n // scale
            head = f"eine {singular}" if count == 1 else f"{cardinal(count)} {plural}"
            return head if n % scale == 0 else f"{head} {cardinal(n % scale)}"
    raise AssertionError("unreachable")


# --------------------------------------------------------------------------------------------
# Character helpers (Rust semantics)
# --------------------------------------------------------------------------------------------

# Rust's char::is_whitespace (Unicode White_Space); str.isspace() differs slightly.
_WS = frozenset(
    "\t\n\v\f\r \u0085      　"
    + "".join(chr(c) for c in range(0x2000, 0x200B))
)


def _is_ws(c: str) -> bool:
    return c in _WS


def _lstrip_ws(s: str) -> str:
    i = 0
    while i < len(s) and s[i] in _WS:
        i += 1
    return s[i:]


def _rstrip_ws(s: str) -> str:
    j = len(s)
    while j > 0 and s[j - 1] in _WS:
        j -= 1
    return s[:j]


def _strip_ws(s: str) -> str:
    return _rstrip_ws(_lstrip_ws(s))


def _split_ws(s: str) -> list[str]:
    out, cur = [], []
    for c in s:
        if c in _WS:
            if cur:
                out.append("".join(cur))
                cur = []
        else:
            cur.append(c)
    if cur:
        out.append("".join(cur))
    return out


def _split_inclusive_ws(s: str) -> list[str]:
    out, start = [], 0
    for i, c in enumerate(s):
        if c in _WS:
            out.append(s[start:i + 1])
            start = i + 1
    if start < len(s):
        out.append(s[start:])
    return out


def _is_digit(c: str) -> bool:
    return "0" <= c <= "9"


def _all_digits(s: str) -> bool:
    """Rust's ``s.bytes().all(is_ascii_digit)``: true for the empty string."""
    return all("0" <= c <= "9" for c in s)


def _count_digits(s: str, pos: int = 0) -> int:
    n = 0
    while pos + n < len(s) and _is_digit(s[pos + n]):
        n += 1
    return n


def _word_char(c: str) -> bool:
    return c.isalnum() or c == "_"


def _parse_u(s: str, bits: int) -> Optional[int]:
    """Rust's ``s.parse::<uN>().ok()`` for a string of ASCII digits."""
    if not s or not _all_digits(s):
        return None
    v = int(s)
    return v if v < 2**bits else None


# --------------------------------------------------------------------------------------------
# Units, words before a number, grouped numbers
# --------------------------------------------------------------------------------------------

# Longest spellings first; boundaries prevent units matching parts of identifiers.
_UNITS = (
    ("Grad Celsius", "Grad Celsius", "Grad Celsius"),
    ("°C", "Grad Celsius", "Grad Celsius"),
    ("Kilowattstunden", "Kilowattstunde", "Kilowattstunden"),
    ("Kilowattstunde", "Kilowattstunde", "Kilowattstunden"),
    ("Wattstunden", "Wattstunde", "Wattstunden"),
    ("Wattstunde", "Wattstunde", "Wattstunden"),
    ("Kilowatt", "Kilowatt", "Kilowatt"),
    ("Watt", "Watt", "Watt"),
    ("Meter", "Meter", "Meter"),
    ("Liter", "Liter", "Liter"),
    ("Prozent", "Prozent", "Prozent"),
    ("Grad", "Grad", "Grad"),
    ("km/h", "Kilometer pro Stunde", "Kilometer pro Stunde"),
    ("m/s", "Meter pro Sekunde", "Meter pro Sekunde"),
    ("kWh", "Kilowattstunde", "Kilowattstunden"),
    ("Wh", "Wattstunde", "Wattstunden"),
    ("kW", "Kilowatt", "Kilowatt"),
    ("mA", "Milliampere", "Milliampere"),
    ("kHz", "Kilohertz", "Kilohertz"),
    ("Hz", "Hertz", "Hertz"),
    ("hPa", "Hektopascal", "Hektopascal"),
    ("Pa", "Pascal", "Pascal"),
    ("cm", "Zentimeter", "Zentimeter"),
    ("mm", "Millimeter", "Millimeter"),
    ("km", "Kilometer", "Kilometer"),
    ("kg", "Kilogramm", "Kilogramm"),
    ("ml", "Milliliter", "Milliliter"),
    ("W", "Watt", "Watt"),
    ("V", "Volt", "Volt"),
    ("A", "Ampere", "Ampere"),
    ("m", "Meter", "Meter"),
    ("g", "Gramm", "Gramm"),
    ("l", "Liter", "Liter"),
    ("%", "Prozent", "Prozent"),
)

Unit = tuple  # (length, singular, plural)


def _unit_at(s: str) -> Optional[Unit]:
    for raw, singular, plural in _UNITS:
        if s.startswith(raw):
            nxt = s[len(raw):len(raw) + 1]
            if nxt == "" or (not nxt.isalnum() and nxt != "_"):
                return len(raw), singular, plural
    return None


def _space_len(s: str) -> int:
    return len(s) - len(_lstrip_ws(s))


def _preceding_word(s: str) -> str:
    end = len(s)
    while end > 0 and not _word_char(s[end - 1]):
        end -= 1
    start = end
    while start > 0 and _word_char(s[start - 1]):
        start -= 1
    return s[start:end].lower()


_TECHNICAL_WORDS = frozenset((
    "port", "ports", "tcp", "udp", "version", "versionen", "telefon", "telefonnummer",
    "rufnummer", "tel", "mobil", "pin", "plz", "postleitzahl", "id", "kennung",
    "artikelnummer", "verhältnis", "maßstab", "kapitel", "ergebnis", "hostname", "host", "ip",
    "adresse",
))
_PHONE_CUES = frozenset(("telefon", "telefonnummer", "rufnummer", "tel", "mobil"))


def _technical_context(s: str) -> bool:
    return _preceding_word(s) in _TECHNICAL_WORDS


def _grouped_number(s: str) -> Optional[tuple[int, Optional[str]]]:
    """Parse a complete German grouped token ("1.234,5"), never a numeric prefix. IPv4-shaped
    values take precedence over grouping."""
    if "." not in s:
        return None
    if s.startswith("-"):
        s = s[1:]
    fraction: Optional[str]
    if "," in s:
        integer, f = s.split(",", 1)
        if f and _all_digits(f):
            fraction = f
        else:
            return None
    else:
        integer, fraction = s, None
    groups = integer.split(".")
    if (
        len(groups) < 2
        or not (1 <= len(groups[0]) <= 3)
        or groups[0].startswith("0")
        or not _all_digits(groups[0])
        or not all(len(g) == 3 and _all_digits(g) for g in groups[1:])
    ):
        return None
    if len(groups) == 4 and all(_parse_u(g, 8) is not None for g in groups):
        return None
    value = 0
    for g in groups:
        value = value * 1000 + int(g)
        if value > _U64_MAX:
            return None
    return value, fraction


def _numeric_span_end(s: str, begin: int) -> int:
    end = begin
    while end < len(s) and _is_digit(s[end]):
        end += 1
    while end < len(s) and s[end] in ".," and end + 1 < len(s) and _is_digit(s[end + 1]):
        end += 1
        while end < len(s) and _is_digit(s[end]):
            end += 1
    return end


# --------------------------------------------------------------------------------------------
# Dates
# --------------------------------------------------------------------------------------------

_MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September",
           "Oktober", "November", "Dezember")
_ALIASES = ("Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez")


class _Date(NamedTuple):
    len: int
    day: int
    month: int
    year: Optional[int]

    def valid(self) -> bool:
        if self.day == 0 or not (1 <= self.month <= 12) or self.year == 0:
            return False
        # Without a year, February 29 is a possible calendar date.
        y = self.year
        leap = y is None or (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0))
        if self.month == 2:
            maximum = 29 if leap else 28
        elif self.month in (4, 6, 9, 11):
            maximum = 30
        else:
            maximum = 31
        return self.day <= maximum


def _date_at(s: str) -> Optional[_Date]:
    """Strict complete-token shape: D[D].M[M].YYYY, D[D].M[M].YY, D[D].M[M]. or YYYY-MM-DD.
    Invalid candidates are returned too so their fragments stay untouched."""
    first = _count_digits(s, 0)
    if first == 4 and s[4:5] == "-":
        if len(s) < 10 or _count_digits(s, 5) != 2 or s[7:8] != "-" or _count_digits(s, 8) != 2:
            return None
        end = 10
        day = _parse_u(s[8:10], 8)
        month = _parse_u(s[5:7], 8)
        year = _parse_u(s[:4], 16)
        if day is None or month is None or year is None:
            return None
    else:
        if not (1 <= first <= 2) or s[first:first + 1] != ".":
            return None
        m = first + 1
        m_len = _count_digits(s, m)
        if not (1 <= m_len <= 2) or s[m + m_len:m + m_len + 1] != ".":
            return None
        y = m + m_len + 1
        y_len = _count_digits(s, y)
        if y_len == 0:
            year = None
        elif y_len == 2:
            yy = _parse_u(s[y:y + 2], 16)
            if yy is None:
                return None
            year = 2000 + yy
        elif y_len == 4:
            year = _parse_u(s[y:y + 4], 16)
            if year is None:
                return None
        else:
            return None
        end = y + y_len
        day = _parse_u(s[:first], 8)
        month = _parse_u(s[m:m + m_len], 8)
        if day is None or month is None:
            return None
    after = s[end:]
    if after and (_word_char(after[0]) or after[0] in ":/\\-"):
        return None
    if after[:1] in (".", ",") and after[1:2] != "" and _is_digit(after[1]):
        return None
    return _Date(end, day, month, year)


def _ordinal_day(day: int, before: str) -> str:
    if day == 1:
        stem = "erst"
    elif day == 2:
        stem = "zweit"
    elif day == 3:
        stem = "dritt"
    elif day == 7:
        stem = "siebt"
    elif day == 8:
        stem = "acht"
    elif day < 20:
        stem = cardinal(day) + "t"
    else:
        stem = cardinal(day) + "st"
    word = _preceding_word(before)
    ending = "en" if word in ("am", "vom", "zum") else ("e" if word == "der" else "er")
    return stem + ending


def _named_date_at(s: str, extended: bool) -> Optional[_Date]:
    digits = _count_digits(s, 0)
    if not (1 <= digits <= 2):
        return None
    point = 1 if s[digits:digits + 1] == "." else 0
    rest = s[digits + point:]
    trimmed = _lstrip_ws(rest)
    if len(trimmed) == len(rest):
        return None
    start = len(s) - len(trimmed)
    name_len = 0
    while name_len < len(trimmed) and trimmed[name_len].isalpha():
        name_len += 1
    name = trimmed[:name_len]
    lower = name.lower()
    month = None
    for i, m in enumerate(_MONTHS):
        if m.lower() == lower:
            month = i
            break
    if month is None and extended and trimmed[name_len:].startswith(".") and name in _ALIASES:
        month = _ALIASES.index(name)
    if month is None:
        return None
    end = start + name_len
    if extended and not any(m.lower() == lower for m in _MONTHS) and s[end:].startswith("."):
        end += 1
    tail = s[end:]
    year_tail = _lstrip_ws(tail)
    year_digits = _count_digits(year_tail, 0)
    year: Optional[int] = None
    if len(tail) != len(year_tail) and year_digits > 0:
        if year_digits != 4:
            return None
        end = len(s) - len(year_tail) + year_digits
        year = _parse_u(year_tail[:year_digits], 16)
        if year is None:
            return None
    if s[end:end + 1] and (_word_char(s[end]) or s[end] in "/\\:-"):
        return None
    day = _parse_u(s[:digits], 8)
    if day is None:
        return None
    return _Date(end, day, month + 1, year)


# --------------------------------------------------------------------------------------------
# Protected (technical) ranges
# --------------------------------------------------------------------------------------------

_CLEAN = "\"'(),;!?."


def _protected(text: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    offset = 0
    for token in _split_inclusive_ws(text):
        raw = _strip_ws(token)
        start = offset + len(token) - len(_lstrip_ws(token))
        clean = raw.strip(_CLEAN)
        digits = sum(1 for c in clean if _is_digit(c))
        p = None
        for i, c in enumerate(clean):
            if c.isalpha() or c == "°" or c == "%":
                p = i
                break
        suffix_unit = False
        if p is not None and all(_is_digit(c) or c in ",.-" for c in clean[:p]):
            u = _unit_at(clean[p:])
            suffix_unit = u is not None and u[0] == len(clean) - p
        h, sep, m = clean.partition(":")
        is_time = bool(sep) and len(h) <= 2 and len(m) == 2 and _all_digits(h) and _all_digits(m)
        alpha_digits = digits > 0 and any(c.isalpha() or c == "_" for c in clean) and not suffix_unit
        path = ("/" in clean and not suffix_unit) or "\\" in clean
        dots = clean.count(".")
        number_body = clean[:p] if suffix_unit else clean
        grouped = _grouped_number(number_body) is not None
        date_token = raw.lstrip("\"'(")
        d = _date_at(date_token)
        date = d is not None and all(c in ".,;!?)\"'" for c in date_token[d.len:])
        phone = (
            clean.startswith("+")
            or (clean.startswith("00") and digits >= 7)
            or "-" in clean.lstrip("-")
            or (digits >= 7 and "-" in clean)
        )
        if (
            "://" in clean
            or alpha_digits
            or path
            or (dots >= 2 and not grouped and not date)
            or (dots > 0 and "," in number_body and not grouped)
            or (":" in clean and not is_time)
            or (phone and not date)
            or _technical_context(text[:start])
        ):
            ranges.append((start, start + len(raw)))
        offset += len(token)

    # A phone cue protects a complete numeric/separator run, including spaced country/area codes.
    for i, c in enumerate(text):
        if (_is_digit(c) or c == "+" or c == "(") and (i == 0 or not _is_digit(text[i - 1])):
            before = text[:i]
            cue = _technical_context(before) and _preceding_word(before) in _PHONE_CUES
            signed_phone = c == "+" or c == "("
            if cue or signed_phone:
                n = 0
                while i + n < len(text) and (
                    _is_digit(text[i + n]) or _is_ws(text[i + n]) or text[i + n] in "+-()/"
                ):
                    n += 1
                if cue or sum(1 for ch in text[i:i + n] if _is_digit(ch)) >= 7:
                    ranges.append((i, i + n))

    # Spaced domestic phone sequences (leading zero, >=7 digits, >=2 groups).
    run_start: Optional[int] = None
    for i in range(len(text) + 1):
        c = text[i] if i < len(text) else "\0"
        if _is_digit(c) or _is_ws(c) or c in "()+-":
            if run_start is None and _is_digit(c):
                run_start = i
        elif run_start is not None:
            start, run_start = run_start, None
            s = text[start:i]
            tokens = _split_ws(s)
            if (
                s.startswith("0")
                and tokens
                and 2 <= len(tokens[0]) <= 6
                and sum(1 for ch in s if _is_digit(ch)) >= 7
                and len(tokens) >= 2
                and "\n" not in s
            ):
                ranges.append((start, i))

    ranges.sort()
    merged: list[list[int]] = []
    for start, end in ranges:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(a, b) for a, b in merged]


# --------------------------------------------------------------------------------------------
# Spans
# --------------------------------------------------------------------------------------------


class _Number(NamedTuple):
    value: int
    negative: bool
    fraction: Optional[str]
    unit: Optional[Unit]


class _Span(NamedTuple):
    start: int
    end: int
    kind: str  # protected, date, time, number, ext
    payload: object = None


def _render_number(n: _Number) -> str:
    out = []
    if n.negative:
        out.append("minus ")
    one_unit = n.value == 1 and n.fraction is None and n.unit is not None
    if one_unit:
        out.append("eine" if n.unit[1] in ("Wattstunde", "Kilowattstunde") else "ein")
    else:
        out.append(cardinal(n.value))
    if n.fraction is not None:
        out.append(" Komma")
        for d in n.fraction:
            out.append(" " + _SMALL[ord(d) - ord("0")])
    if n.unit is not None:
        _, singular, plural = n.unit
        out.append(" " + (singular if n.value == 1 and n.fraction is None else plural))
    return "".join(out)


def _render(span: _Span, original: str) -> str:
    if span.kind == "protected":
        return original[span.start:span.end]
    if span.kind == "ext":
        return span.payload  # type: ignore[return-value]
    if span.kind == "date":
        date: _Date = span.payload  # type: ignore[assignment]
        out = _ordinal_day(date.day, original[:span.start]) + " " + _MONTHS[date.month - 1]
        if date.year is not None:
            out += " " + cardinal(date.year)
        return out
    if span.kind == "time":
        hour, minute = span.payload  # type: ignore[misc]
        out = ("ein" if hour == 1 else cardinal(hour)) + " Uhr"
        if minute != 0:
            out += " " + cardinal(minute)
        return out
    return _render_number(span.payload)  # type: ignore[arg-type]


def _date_span(text: str, start: int, limit: int, extended: bool) -> Optional[_Span]:
    window = text[start:limit]
    date = _named_date_at(window, extended)
    if date is None:
        date = _date_at(window)
    if date is None:
        return None
    # A protected year-like token must not turn an incomplete candidate into a yearless date.
    if (
        date.year is None
        and all(_is_ws(c) for c in text[start + date.len:limit])
        and text[limit:limit + 1] != ""
        and _is_digit(text[limit])
    ):
        return _Span(start, limit, "protected")
    if date.valid():
        return _Span(start, start + date.len, "date", date)
    return _Span(start, start + date.len, "protected")


def _time_span(text: str, start: int, limit: int) -> Optional[_Span]:
    s = text[start:limit]
    digits = _count_digits(s, 0)
    if s[digits:digits + 1] != ":":
        return None
    mins = digits + 1
    end = mins + _count_digits(s, mins)
    hour = _parse_u(s[:digits], 8)
    minute = _parse_u(s[mins:end], 8)
    nxt = s[end:end + 1]
    if (
        digits <= 2
        and end - mins == 2
        and hour is not None and hour <= 23
        and minute is not None and minute <= 59
        and (nxt == "" or (not _word_char(nxt) and nxt != ":"))
    ):
        ws = _space_len(s[end:])
        consumed = end
        if ws > 0 and s[end + ws:].startswith("Uhr"):
            after_uhr = s[end + ws + 3:end + ws + 4]
            if after_uhr == "" or not _word_char(after_uhr):
                consumed += ws + 3
        return _Span(start, start + consumed, "time", (hour, minute))
    consumed = len(s)
    for i, c in enumerate(s):
        if _is_ws(c):
            consumed = i
            break
    return _Span(start, start + consumed, "protected")


def _number_span(text: str, start: int, limit: int) -> _Span:
    s = text[start:limit]
    negative = s.startswith("-")
    begin = 1 if negative else 0
    integer_end = begin + _count_digits(s, begin)
    end = integer_end
    group_end = _numeric_span_end(s, begin)
    grouped = _grouped_number(s[begin:group_end])
    fraction: Optional[str] = None
    separator = s[end:end + 1]
    if separator in (",", ".") and separator != "" and end + 1 < len(s) and _is_digit(s[end + 1]):
        end += 1
        f = end
        while end < len(s) and _is_digit(s[end]):
            end += 1
        fraction = s[f:end]
    if grouped is not None:
        end = group_end
        fraction = grouped[1]
    ws = _space_len(s[end:])
    unit = _unit_at(s[end + ws:])
    after = s[end:end + 1]
    leading_zero = integer_end - begin > 1 and s[begin] == "0"
    unsupported = (
        (after != "" and (
            (_word_char(after) and unit is None)
            or (after in ":/\\" and unit is None)
        ))
        or (
            grouped is None
            and separator == "."
            and fraction is not None
            and (unit is None or len(fraction) >= 3)
        )
        or leading_zero
        or (
            _strip_ws(text) == text[start:start + end]
            and integer_end - begin == 5
            and (_parse_u(s[begin:integer_end], 64) or 0) <= 65535
            and _parse_u(s[begin:integer_end], 64) is not None
        )
    )
    if grouped is not None:
        value: Optional[int] = grouped[0]
    else:
        value = _parse_u(s[begin:integer_end], 64)
    if unsupported or value is None:
        return _Span(start, start + end, "protected")
    number = _Number(value, negative, fraction, unit)
    if unit is not None:
        end += ws + unit[0]
    return _Span(start, start + end, "number", number)


def _span_at(text: str, start: int, limit: int) -> Optional[_Span]:
    if start >= limit:
        return None
    c = text[start]
    if start > 0:
        prev = text[start - 1]
        if _word_char(prev) or prev in ".:/\\+-":
            return None
    if _is_digit(c):
        span = _date_span(text, start, limit, False)
        if span is not None:
            return span
        span = _time_span(text, start, limit)
        if span is not None:
            return span
    if not _is_digit(c) and not (
        c == "-" and text[start + 1:limit][:1] != "" and _is_digit(text[start + 1])
    ):
        return None
    return _number_span(text, start, limit)


# --------------------------------------------------------------------------------------------
# safe_rules.rs
# --------------------------------------------------------------------------------------------

_SAFE_BLOCKED = frozenset((
    "name", "entität", "entity", "sensorname", "label", "status", "statuscode", "code", "firma",
    "modell", "version", "id", "token",
))
_NUMBER_PREVIOUS = frozenset(("gerät", "geräte", "sensor", "lampe", "steckdose", "termin", "raum"))

# The rules normalize_safe runs, in order (safe_rules::ACCEPTED).
ACCEPTED = ("euro", "cent", "example", "approx", "respectively", "inclusive", "number", "etc",
            "month")
_ABBREVIATIONS = {
    "example": ("z. B.", "zum Beispiel"),
    "approx": ("ca.", "circa"),
    "respectively": ("bzw.", "beziehungsweise"),
    "inclusive": ("inkl.", "inklusive"),
    "number": ("Nr.", "Nummer"),
    "etc": ("etc.", "et cetera"),
}


def _safe_context(before: str) -> bool:
    stripped = _rstrip_ws(before)
    end = len(stripped)
    while end > 0 and not stripped[end - 1].isalnum():
        end -= 1
    begin = end
    while begin > 0 and stripped[begin - 1].isalnum():
        begin -= 1
    word = stripped[begin:end].lower()
    return (
        word not in _SAFE_BLOCKED
        and before.count('"') % 2 == 0
        and before.count("'") % 2 == 0
        and before.count("‘") == before.count("’")
        and before.count("„") == before.count("“")
        and before.count("«") == before.count("»")
    )


def _suffix(s: str, word: str) -> Optional[str]:
    if not s.startswith(word):
        return None
    rest = s[len(word):]
    if rest:
        c = rest[0]
        if (
            (not _is_ws(c) and c not in ".,;:!?)]}\"'“»")
            or c == "_" or c == "/" or c == "-"
            or (c == "." and rest[1:2] != "" and rest[1].isalnum())
        ):
            return None
    return rest


def _safe_at(text: str, start: int, limit: int, rule: str) -> Optional[tuple[int, str]]:
    probe = text[start:limit]
    if rule in ("euro", "cent"):
        candidate = probe[:1] != "" and _is_digit(probe[0])
    elif rule == "month":
        candidate = False
    else:
        candidate = probe.startswith(_ABBREVIATIONS[rule][0])
    if not candidate:
        return None
    if not _safe_context(text[:start]):
        return None
    s = probe
    if rule in ("euro", "cent"):
        length = 0
        while length < len(s) and (_is_digit(s[length]) or s[length] in ".,"):
            length += 1
        if length == 0:
            return None
        number = s[:length]
        space = _space_len(s[length:])
        units = s[length + space:]
        unit = None
        for u in (("€", "Euro") if rule == "euro" else ("Cent", "ct")):
            if _suffix(units, u) is not None:
                unit = u
                break
        if unit is None:
            return None
        pieces = number.split(",")
        whole = pieces[0]
        fraction = pieces[1] if len(pieces) > 1 else None
        if len(pieces) > 2 or (fraction is not None and (fraction == "" or not _all_digits(fraction))):
            return None
        groups = whole.split(".")
        if any(g == "" or not _all_digits(g) for g in groups) or (
            len(groups) > 1 and (len(groups[0]) > 3 or any(len(g) != 3 for g in groups[1:]))
        ):
            return None
        n = _parse_u(whole.replace(".", ""), 64)
        if n is None:
            return None
        if rule == "cent":
            head = "ein" if fraction is None and n == 1 else normalize(number)
            result = f"{head} Cent"
        elif fraction is not None and len(fraction) > 2:
            digits = " ".join(cardinal(int(ch)) for ch in fraction)
            result = f"{cardinal(n)} Komma {digits} Euro"
        else:
            euros = "ein" if n == 1 else cardinal(n)
            cents = int(fraction) * (10 if len(fraction) == 1 else 1) if fraction is not None else 0
            if cents == 0:
                result = f"{euros} Euro"
            else:
                cents_words = "ein" if cents == 1 else cardinal(cents)
                result = f"{cents_words} Cent" if n == 0 else f"{euros} Euro und {cents_words} Cent"
        return length + space + len(unit), result

    raw, out = _ABBREVIATIONS[rule]
    if not s.startswith(raw):
        return None
    rest = s[len(raw):]
    if rest and not _is_ws(rest[0]) and rest[0] not in ",;!?.":
        return None
    if rule == "approx":
        after = _lstrip_ws(rest).lstrip("-")
        if after == "" or not _is_digit(after[0]):
            return None
    if rule == "number":
        tokens = _split_ws(text[:start])
        if not tokens:
            return None
        previous = tokens[-1].lower()
        after = _lstrip_ws(rest)
        if previous not in _NUMBER_PREVIOUS or after == "" or not _is_digit(after[0]):
            return None
    return len(raw), out


# --------------------------------------------------------------------------------------------
# Driver
# --------------------------------------------------------------------------------------------


def _normalize_mode(text: str, rules: tuple[str, ...]) -> str:
    ranges = _protected(text)
    out: list[str] = []
    i = 0
    range_index = 0
    n = len(text)
    while i < n:
        while range_index < len(ranges) and ranges[range_index][1] <= i:
            range_index += 1
        if range_index < len(ranges) and ranges[range_index][0] <= i < ranges[range_index][1]:
            end = ranges[range_index][1]
            out.append(text[i:end])
            i = end
            continue
        # A recognizer cannot consume even part of the next protected range.
        limit = ranges[range_index][0] if range_index < len(ranges) else n
        safe_span: Optional[_Span] = None
        if rules and (i == 0 or (not _word_char(text[i - 1]) and text[i - 1] not in ".:/\\+-")):
            for rule in rules:
                if rule == "month":
                    if text[i:limit][:1] != "" and _is_digit(text[i]) and _safe_context(text[:i]):
                        safe_span = _date_span(text, i, limit, True)
                else:
                    hit = _safe_at(text, i, limit, rule)
                    if hit is not None:
                        safe_span = _Span(i, i + hit[0], "ext", hit[1])
                if safe_span is not None:
                    break
        # Structured baseline date/time always outranks all additions.
        base = _span_at(text, i, limit)
        if base is not None and base.kind in ("date", "time", "protected"):
            recognized = base
        else:
            recognized = safe_span if safe_span is not None else base
        if recognized is not None:
            out.append(_render(recognized, text))
            i = recognized.end
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def normalize(text: str) -> str:
    """The plain German normalizer: numbers, quantities, times and dates."""
    return _normalize_mode(text, ())


def normalize_safe(text: str) -> str:
    """The production profile ("safe"): ``normalize`` plus Euro/Cent amounts, a few
    abbreviations and day-month dates with a month name."""
    return _normalize_mode(text, ACCEPTED)


# --------------------------------------------------------------------------------------------
# Spell out everything that is left
# --------------------------------------------------------------------------------------------

import re as _re

_NUMBER_RUN = _re.compile(r"[0-9]+(?:[.,][0-9]+)*")


def _digits_one_by_one(run: str) -> str:
    return " ".join(_SMALL[int(d)] for d in run)


def _spell_int(run: str) -> str:
    """One run of digits: a cardinal, or digit by digit for codes (leading zero, long runs)."""
    if (len(run) > 1 and run[0] == "0") or len(run) >= 7:
        return _digits_one_by_one(run)
    return cardinal(int(run))


def _spell_match(m: "_re.Match[str]") -> str:
    token = m.group(0)
    parts = _re.split(r"[.,]", token)
    seps = _re.findall(r"[.,]", token)
    if len(parts) == 2:
        # "3,14" / "3.14": a decimal number.
        whole, frac = parts
        if len(whole) > 1 and whole[0] == "0":
            return f"{_digits_one_by_one(whole)} Komma {_digits_one_by_one(frac)}"
        return f"{_spell_int(whole)} Komma {_digits_one_by_one(frac)}"
    # "192.168.0.1", "1.2.3", "1,2,3": a dotted sequence, read part by part.
    out = [_spell_int(parts[0])]
    for sep, part in zip(seps, parts[1:]):
        out.append("Punkt" if sep == "." else "Komma")
        out.append(_spell_int(part))
    return " ".join(out)


def spell_remaining_numbers(text: str) -> str:
    """Spell out every digit the conservative normalizer left alone: IP addresses, version
    numbers, phone numbers, ids ("sensor_2"), numbers with a leading zero. Runs of seven or more
    digits and runs with a leading zero are read digit by digit, everything else as a cardinal;
    "3.14" and "3,14" read as decimals and other dotted sequences part by part."""

    def spoken(m: "_re.Match[str]") -> str:
        out = _spell_match(m)
        # "5Stück", "3b": keep the spoken number apart from the letters that follow.
        nxt = m.string[m.end():m.end() + 1]
        return out + " " if nxt != "" and nxt.isalpha() else out

    return _NUMBER_RUN.sub(spoken, text)
