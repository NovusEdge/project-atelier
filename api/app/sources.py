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
