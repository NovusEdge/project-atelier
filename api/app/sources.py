"""What counts as having read a paper.

Plain functions, so the model cannot argue with them."""

import re

_ARXIV = re.compile(r"^https?://(?:www\.)?arxiv\.org/(?:abs|pdf|html)/([^?#]+?)(?:\.pdf)?/?$")
_HEADING = re.compile(r"^\s*(?:#+\s*)?(?:[0-9IVX]+\.?\s+)?([A-Z][A-Za-z ]{2,30})\s*$", re.MULTILINE)
SECTIONS = ("Abstract", "Introduction", "Method", "Results", "Limitations", "Conclusion")
_ALIASES = {
    "Methods": "Method",
    "Methodology": "Method",
    "Approach": "Method",
    "Experiments": "Results",
    "Experimental Results": "Results",
    "Evaluation": "Results",
    "Conclusions": "Conclusion",
    "Limitation": "Limitations",
}
FULL_MIN_CHARS = 8000
# arXiv abstract pages measure 1,500-3,000 characters; papers with their own section names
# (a live 52,426-character one) carry no Method or Results heading.
FULL_ANY_CHARS = 15000


def fulltext_urls(url: str) -> list[str]:
    """Candidate URLs in order. arXiv abstract links land on the pitch, not the paper."""
    m = _ARXIV.match(url)
    if not m:
        return [url]
    paper = m.group(1)
    return [f"https://arxiv.org/html/{paper}", f"https://arxiv.org/pdf/{paper}"]


def read_depth(text: str) -> tuple[list[str], str]:
    found = []
    for raw in _HEADING.findall(text):
        name = _ALIASES.get(raw.strip(), raw.strip())
        if name in SECTIONS and name not in found:
            found.append(name)
    body = "Method" in found or "Results" in found
    full = len(text) > FULL_ANY_CHARS or (body and len(text) > FULL_MIN_CHARS)
    return found, "full" if full else "abstract"


def _norm(s: str) -> str:
    return " ".join(s.split()).lower()


def quote_in(quote: str, text: str) -> bool:
    q = _norm(quote)
    return bool(q) and q in _norm(text)


SECTION_MAX_CHARS = 8000
SECTION_MIN_CHARS = 200
_MARKDOWN_HEADING = re.compile(r"^#{1,6}[ \t]+\S.*$", re.MULTILINE)
OPENING = "Title and abstract"


def _fenced(text: str) -> list[tuple[int, int]]:
    """The character ranges inside fenced code blocks. An unclosed fence runs to the end."""
    spans, opened, marker, at = [], 0, "", 0
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        if not marker and stripped.startswith(("```", "~~~")):
            marker, opened = stripped[:3], at
        elif marker and stripped.startswith(marker):
            spans.append((opened, at + len(line)))
            marker = ""
        at += len(line)
    return spans + ([(opened, len(text))] if marker else [])


def _cuts(text: str) -> list[tuple[int, str]]:
    """Where a new section starts, with its heading. An "Abstract" heading starts none: the
    abstract stays in section 0 with the title. A line inside fenced code starts none."""
    code = _fenced(text)
    found: dict[int, str] = {}
    for m in _MARKDOWN_HEADING.finditer(text):
        found[m.start()] = m.group(0).lstrip("#").strip()
    for m in _HEADING.finditer(text):
        name = m.group(1).strip()
        if _ALIASES.get(name, name) in SECTIONS:
            found.setdefault(m.start(1), name)
    return [
        (at, name)
        for at, name in sorted(found.items())
        if _ALIASES.get(name, name) != "Abstract" and not any(a <= at < b for a, b in code)
    ]


def _chunks(text: str, limit: int) -> list[str]:
    """The text in pieces of at most `limit` characters, cut between paragraphs where it can be,
    and inside a paragraph at whitespace. A run of `limit` characters with none is cut as is."""
    out, current = [], ""
    for paragraph in text.split("\n\n"):
        while len(paragraph) > limit:
            if current:
                out.append(current)
                current = ""
            gap = max((paragraph.rfind(c, 1, limit + 1) for c in " \n\t"), default=-1)
            cut = gap if gap > 0 else limit
            out.append(paragraph[:cut])
            paragraph = paragraph[cut:].lstrip() if gap > 0 else paragraph[cut:]
        if current and len(current) + 2 + len(paragraph) > limit:
            out.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    return out + ([current] if current else [])


def sections(text: str) -> list[dict]:
    """The text as the sections `atelier read` serves, each a heading and its text.

    Section 0 is the title and the abstract, so a run has read past the abstract once it has
    read any later section. A text that does not count as read in full is one section: there is
    nothing past its abstract to read.
    """
    if read_depth(text)[1] != "full":
        return [{"heading": OPENING, "text": text}]
    cuts = _cuts(text)
    starts = [0] + [at for at, _ in cuts]
    names = [OPENING] + [name for _, name in cuts]
    grouped: list[tuple[str, str]] = []
    name, body = "", ""
    for heading, start, end in zip(names, starts, starts[1:] + [len(text)], strict=True):
        name, body = name or heading, body + text[start:end]
        # A heading with almost nothing under it joins the section that follows.
        if len(body.strip()) >= SECTION_MIN_CHARS:
            grouped.append((name, body))
            name, body = "", ""
    if body.strip():
        grouped.append((name, body))
    out = []
    for heading, body in grouped:
        pieces = _chunks(body.strip("\n"), SECTION_MAX_CHARS)
        for i, piece in enumerate(pieces, 1):
            label = heading if len(pieces) == 1 else f"{heading}, part {i} of {len(pieces)}"
            out.append({"heading": label, "text": piece})
    return out
