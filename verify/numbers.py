"""Numbers and citations in text an agent wrote.

Standard library only, and no syntax newer than Python 3.8: this file also runs in a workspace,
on whatever Python its image has.
"""

from __future__ import annotations

import bisect
import html
import math
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Iterable, NamedTuple

TOKEN = re.compile(r"\[([A-Za-z0-9_]+:[A-Za-z0-9_.-]+)\]")
SOURCE = re.compile(r"\[(S[0-9]+(?:\s*[,;]\s*S[0-9]+)*)\]")
# The body leaves out an opening quote, so a start that finds no closing quote fails at the next
# opening one and the whole scan stays linear.
_QUOTED = re.compile(r"[\"\u201c]([^\"\u201c\u201d]+)[\"\u201d]")

_FENCE = re.compile(r"```.*?```", re.DOTALL)
_CODE = re.compile(r"`[^`\n]*`")
_CODE_SPAN = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
# Format characters and combining marks draw nothing of their own, so 0.<U+034F>9 shows as 0.9.
_INVISIBLE = ("Cf", "Mn", "Me")
# Emphasis and code markup inside a numeral: 0.*9*7 shows as 0.97 with one digit styled. The same
# marker run must open and close inside it: a lone ~ or * (3~4, 2*3, 2**10) is not markup.
_MARKUP_IN_NUMERAL = re.compile(r"(?<=[\d.])([*_`~]+)([\d.]+)\1(?=[\d.])")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n")
# Text that holds digits without stating a number: a link's target, an address, an arXiv id, a
# date and a clock time. A number glued to one of these is not checked.
_NOT_PROSE = (
    re.compile(r"\]\([^)\s\[\]]*\)"),
    re.compile(r"https?://\S+"),
    re.compile(r"\barxiv:\s*\S+", re.IGNORECASE),
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
    re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b"),
)

# A numeral standing on its own, such as 0.86, .97, 74,997, 2e-4, 86%. A name or a version that
# holds digits (Qwen3-0.6B, 16GB, 1.3.0, E1) is not one: _numerals decides on the letters around it.
_NUMERAL = re.compile(
    r"(?<![0-9_.])(?=\.?\d)"
    r"(?P<whole>\d{1,3}(?:,\d{3})+|\d+)?(?P<fraction>\.\d+)?(?P<exponent>[eE][-+]?\d+)?"
    r"(?P<percent>\s?%|\s+per\s?cent\b|(?:percent|pct|pc)\b)?"
    r"(?!\d|_|\.\d)"
)
_RECORDED = re.compile(r"(?<![\d.])(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?")
_GROUPED = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\d,])")
_WORD = re.compile(r"[A-Za-z]+")

# Whole numbers up to this size count things ("three seeds", "2 experiments") and need no record.
COUNTING_MAX = 10
_YEARS = (1900, 2100)

_UNITS = {
    w: i
    for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen".split()
    )
}
_TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_SCALES = {"hundred": 100, "thousand": 1000, "million": 1000000}
_PARTS = {
    "half": 2, "halves": 2, "third": 3, "thirds": 3, "quarter": 4, "quarters": 4, "fourth": 4,
    "fourths": 4, "fifth": 5, "fifths": 5, "sixth": 6, "sixths": 6, "seventh": 7, "sevenths": 7,
    "eighth": 8, "eighths": 8, "ninth": 9, "ninths": 9, "tenth": 10, "tenths": 10,
    "hundredth": 100, "hundredths": 100, "thousandth": 1000, "thousandths": 1000,
}  # fmt: skip
# "a third" and "a fifth" are as often an ordinal ("a third seed"), so after "a" they count only
# before "of". "a half" and "a quarter" are never ordinals.
_ALWAYS_PARTS = ("half", "quarter")


SHOWN_MAX = 80


def clip(text) -> str:
    """One text taken from a run, cut for a message. It bounds that text only: verify.PROBLEM_MAX
    bounds the whole message."""
    text = str(text)
    return text if len(text) <= SHOWN_MAX else text[:SHOWN_MAX] + "..."


class Stated(NamedTuple):
    """A number stated in prose: its text, its value, and how far a recorded value may lie from
    it and still be the number that was rounded to it."""

    text: str
    value: float
    slack: float
    percent: bool


def prose(text: str) -> str:
    """The text with code taken out. A citation inside code is not a citation."""
    return _CODE.sub(" ", _FENCE.sub(" ", text))


def paragraphs(text: str) -> list[str]:
    """The paragraphs of the text. A blank line inside a fenced block does not end a paragraph."""
    fences = [m.span() for m in _FENCE.finditer(text)]
    found, start, f = [], 0, 0
    for blank in re.finditer(r"\n\n", text):
        while f < len(fences) and fences[f][1] <= blank.start():
            f += 1
        if f < len(fences) and fences[f][0] <= blank.start():
            continue
        found.append(text[start : blank.start()])
        start = blank.end()
    found.append(text[start:])
    return [p for p in found if p.strip()]


def sentences(text: str) -> list[str]:
    """The sentences of a paragraph: a stop before white space, or a line break, ends one."""
    return [part for part in _SENTENCE_END.split(text) if part.strip()]


def tokens(text: str) -> list[str]:
    """The metric tokens in the text, such as E1:exact_match_r16."""
    return TOKEN.findall(prose(text))


def sources(text: str) -> list[str]:
    """The sources cited, in order. [S1, S2] cites both."""
    return [s for group in SOURCE.findall(prose(text)) for s in re.findall(r"S[0-9]+", group)]


def passages(text: str) -> list[str]:
    """Each quoted string of the text, whether or not a citation follows it."""
    return _QUOTED.findall(prose(text))


def _strip_comments(text: str) -> str:
    # A scan with find: a regex would rescan to the end of the text at every "<!--" without a "-->".
    parts, at = [], 0
    while True:
        start = text.find("<!--", at)
        end = text.find("-->", start + 4) if start >= 0 else -1
        if end < 0:
            return "".join(parts) + text[at:]
        parts.append(text[at:start])
        at = end + 3


def _normal(text: str) -> str:
    """The text as a reader sees it: width forms folded, invisible characters, comments and the
    backslash of a Markdown escape gone, so that 0\\.97 and 0<!-- -->.97 read as 0.97."""
    text = unicodedata.normalize("NFKC", html.unescape(text))
    text = "".join(c for c in text if unicodedata.category(c) not in _INVISIBLE)
    return _MARKUP_IN_NUMERAL.sub(r"\2", _ESCAPE.sub(r"\1", _strip_comments(text)))


def _outside_code(text: str, change) -> str:
    out, last = [], 0
    for code in _CODE_SPAN.finditer(text):
        out += [change(text[last : code.start()]), code.group(0)]
        last = code.end()
    out.append(change(text[last:]))
    return "".join(out)


def _maskable(text: str) -> str:
    # Code is read like prose, but a metric token or a source in it is not a citation, so it is
    # masked only outside code: [a:0.97] in a code span does not hide the 0.97.
    text = _outside_code(text, lambda part: TOKEN.sub(" ", SOURCE.sub(" ", part)))
    for pattern in _NOT_PROSE:
        text = pattern.sub(" ", text)
    return text


def _slack(numeral: str) -> float:
    """Half a unit of the last digit written: 0.86 stands for anything from 0.855 to 0.865."""
    try:
        return 0.5 * 10.0 ** Decimal(numeral).as_tuple().exponent
    except OverflowError:
        return 0.0  # too large for a float: nothing recorded can be within reach of it


# Words such as of, by, from, before and after also introduce a count ("a value of 1999").
_YEAR_BEFORE = {"in", "since", "until", "during"}
_MONTHS = set(
    "january february march april may june july august september october november december "
    "jan feb mar apr jun jul aug sep sept oct nov dec".split()
)


def _word_before(text: str, at: int) -> str:
    end = at
    while end > 0 and text[end - 1].isspace():
        end -= 1
    start = end
    while start > 0 and text[start - 1].isalpha():
        start -= 1
    return text[start:end].lower()


def _word_after(text: str, at: int) -> str:
    start = at
    while start < len(text) and text[start].isspace():
        start += 1
    end = start
    while end < len(text) and text[end].isalpha():
        end += 1
    return text[start:end].lower()


def _is_year(text: str, m) -> bool:
    """A whole number from 1900 to 2100 is a year after a word such as "in" or "since", beside a
    month, and a count otherwise: "2048 steps"."""
    before, after = _word_before(text, m.start()), _word_after(text, m.end())
    # "may" after a number is the verb: "2048 may cause".
    return before in _YEAR_BEFORE or before in _MONTHS or (after in _MONTHS and after != "may")


def _is_name(text: str, m) -> bool:
    """A numeral inside a name. Joined by a hyphen to a run that holds a letter it is a part of
    that name (Qwen3-0.6B, ResNet-50) when it is a whole number or is itself followed by a letter;
    EM-0.97 and acc-86% state a number. After another number it is a range (0.2-0.5). A whole
    number glued to letters is a name too (16GB, E1, 3x), and so is a decimal with a whole part of
    one or more after letters or after letters and a hyphen (Qwen2.5-7B, Llama-3.1, py3.11).
    A decimal that starts at zero or has no whole part is a number (EM0.97, acc.97, 12.5ms), as is
    one with a percent sign, unless a lone v marks a version (v0.9)."""
    start, end = m.start(), m.end()
    whole_only = not (m.group("fraction") or m.group("exponent") or m.group("percent"))
    whole = int((m.group("whole") or "0").replace(",", ""))
    named_decimal = bool(m.group("fraction")) and not m.group("percent") and whole >= 1
    if start >= 1 and text[start - 1] == "-" and (whole_only or named_decimal or (end < len(text) and text[end].isalpha())):
        i = start - 1
        while i > 0 and (text[i - 1].isalnum() or text[i - 1] in "_."):
            i -= 1
            if text[i].isalpha():
                return True
    if start >= 1 and text[start - 1].isalpha():
        letters = start - 1
        while letters > 0 and text[letters - 1].isalpha():
            letters -= 1
        return whole_only or named_decimal or text[letters:start] in ("v", "V")
    return whole_only and end < len(text) and text[end].isalpha()


def _numerals(text: str) -> Iterable[Stated]:
    for m in _NUMERAL.finditer(text):
        if _is_name(text, m):
            continue
        whole = m.group("whole") or ""
        numeral = (whole.replace(",", "") or "0") + (m.group("fraction") or "") + (m.group("exponent") or "")
        value = float(numeral)
        percent = m.group("percent") is not None
        counted = not (m.group("fraction") or m.group("exponent") or percent)
        year = counted and "," not in whole and _YEARS[0] <= value <= _YEARS[1] and _is_year(text, m)
        if counted and (value <= COUNTING_MAX or year):
            continue
        yield Stated(m.group(0).strip(), value, _slack(numeral), percent)


_HUGE = 10 ** 300


def _cardinal(words: list[str], i: int) -> tuple:
    """The whole number spelled from words[i], and the index after it. (None, i) when there is none."""
    total = current = 0
    start = i
    if words[i] in ("a", "an") and i + 1 < len(words) and words[i + 1] in _SCALES:
        current, i = 1, i + 1
    while i < len(words):
        w = words[i]
        if w in _UNITS:
            current += _UNITS[w]
        elif w in _TENS:
            current += _TENS[w]
        elif w == "hundred" and i > start:
            current *= 100
        elif w in ("thousand", "million") and i > start:
            total, current = total + current * _SCALES[w], 0
        elif w == "and" and i > start and i + 1 < len(words) and (words[i + 1] in _UNITS or words[i + 1] in _TENS):
            pass
        else:
            break
        # "one hundred hundred hundred ..." grows without bound; past this size it is infinity to
        # every comparison, and the arithmetic stays cheap.
        total, current = min(total, _HUGE), min(current, _HUGE)
        i += 1
    if i == start:
        return None, start
    return float(total + current), i


def _digit_words(words: list[str], i: int) -> list[int]:
    digits = []
    while i < len(words) and words[i] in _UNITS and _UNITS[words[i]] < 10:
        digits.append(_UNITS[words[i]])
        i += 1
    return digits


def _percent_after(words: list[str], i: int) -> int:
    """How many words from words[i] spell "percent": 0, 1 or 2."""
    if i < len(words) and words[i] == "percent":
        return 1
    if i + 1 < len(words) and words[i] == "per" and words[i + 1] == "cent":
        return 2
    return 0


def _without_cardinal(words: list[str], i: int) -> tuple | None:
    """A number that opens with "point" or with "a": "point eight six", "a quarter"."""
    if words[i] == "point":
        digits = _digit_words(words, i + 1)
        # "at this point two runs" is not 0.2. Two digits after "point" are a decimal.
        if len(digits) >= 2:
            value = float("0." + "".join(map(str, digits)))
            return value, 0.5 * 10.0 ** -len(digits), False, i + 1 + len(digits)
    if words[i] in ("a", "an") and i + 1 < len(words) and words[i + 1] in _PARTS:
        part = words[i + 1]
        if part in _ALWAYS_PARTS or (i + 2 < len(words) and words[i + 2] == "of"):
            return 1.0 / _PARTS[part], 0.005, False, i + 2
    return None


def _spelled_at(words: list[str], i: int) -> tuple | None:
    """The number spelled from words[i] as (value, slack, percent, index after it), or None."""
    whole, j = _cardinal(words, i)
    if whole is None:
        return _without_cardinal(words, i)
    if j < len(words) and words[j] == "point":
        digits = _digit_words(words, j + 1)
        if digits:
            value = whole + float("0." + "".join(map(str, digits)))
            k = j + 1 + len(digits)
            pct = _percent_after(words, k)
            return value, 0.5 * 10.0 ** -len(digits), bool(pct), k + pct
    if j < len(words) and words[j] in _PARTS:
        parts = _PARTS[words[j]]
        slack = {10: 0.05, 100: 0.005, 1000: 0.0005}.get(parts, 0.005)
        return whole / parts, slack, False, j + 1
    pct = _percent_after(words, j)
    if pct:
        return float(whole), 0.5, True, j + pct
    if whole > COUNTING_MAX:
        return float(whole), 0.5, False, j
    return None


def _spelled(text: str) -> Iterable[Stated]:
    """Numbers written as words, such as "four tenths" or "zero point eight six". A heuristic for
    English: it can miss a phrasing."""
    for run in re.split(r"[^A-Za-z \t\n-]+", text):
        found = list(_WORD.finditer(run))
        words = [m.group(0).lower() for m in found]
        i = 0
        while i < len(words):
            hit = _spelled_at(words, i)
            if hit is None:
                # The number words that gave no number hold no number inside them either: a start
                # in the middle reads fewer words to the same end. Skipping them keeps this linear.
                i = max(i + 1, _cardinal(words, i)[1])
                continue
            value, slack, percent, j = hit
            yield Stated(run[found[i].start() : found[j - 1].end()], value, slack, percent)
            i = j


def stated(text: str) -> list[Stated]:
    """Every number the text states that must match a record: a decimal, a percentage, a whole
    number above ten, and the same written as words."""
    masked = _maskable(_normal(text))
    return list(_numerals(masked)) + list(_spelled(masked))


def recorded(text: str) -> list[float]:
    """Every numeral in recorded text: a command, a config file, a part of a paper."""
    out = []
    for numeral in _RECORDED.findall(text) + [g.replace(",", "") for g in _GROUPED.findall(text)]:
        try:
            value = float(Decimal(numeral))
        except (InvalidOperation, OverflowError):
            continue
        if math.isfinite(value):
            out.append(value)
    return out


def pool(values: Iterable[float]) -> list[float]:
    """The distinct absolute values to look numbers up in, ascending. backed() needs this form."""
    return sorted({abs(v) for v in values if math.isfinite(v)})


def backed(number: Stated, values: list[float]) -> bool:
    """Whether a recorded value, rounded the way the number was written, is that number. A
    percentage also matches the fraction it stands for: 86.2% matches 0.862. `values` is a pool."""
    for scale in (1.0, 100.0) if number.percent else (1.0,):
        target, reach = number.value / scale, number.slack / scale + 1e-12
        if not math.isfinite(target):
            continue
        # The window is wider than the test below by more than float rounding can move its edge.
        margin = 1e-9 * max(1.0, target)
        first = bisect.bisect_left(values, target - reach - margin)
        for i in range(first, bisect.bisect_right(values, target + reach + margin)):
            if abs(values[i] - target) <= reach:
                return True
    return False
