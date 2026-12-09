"""Post text rules: grapheme counting and splitting long text into thread parts.

Bluesky limits a post to 300 graphemes and 3000 UTF-8 bytes. atproto does not
check either, so we do. A grapheme is what a user sees as one character: an
emoji with skin tone or a flag counts as one, although it is several code points.
"""

from __future__ import annotations

import regex

MAX_GRAPHEMES = 300
MAX_BYTES = 3000
MAX_PARTS = 20
"""Most posts one preview may contain (a thread)."""

_GRAPHEME = regex.compile(r"\X")

# Split levels, coarsest first, with the text used to join pieces back together.
_LEVELS: tuple[tuple[regex.Pattern[str], str], ...] = (
    (regex.compile(r"\n\s*\n"), "\n\n"),  # paragraphs
    (regex.compile(r"\n"), "\n"),  # lines
    (regex.compile(r"(?<=[.!?…])\s+"), " "),  # sentences
    (regex.compile(r"\s+"), " "),  # words
)


def graphemes(text: str) -> int:
    """Number of user-perceived characters."""
    return len(_GRAPHEME.findall(text))


def utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def fits(text: str) -> bool:
    """True if ``text`` fits in one post."""
    return utf8_len(text) <= MAX_BYTES and graphemes(text) <= MAX_GRAPHEMES


def split_text(text: str) -> list[str]:
    """Split ``text`` into posts that each fit, preferring paragraph, then line,
    sentence and word boundaries; a single over-long word is cut by graphemes."""
    text = text.strip()
    if not text:
        return []
    return _split(text, 0)


def _split(text: str, level: int) -> list[str]:
    if fits(text):
        return [text]
    if level == len(_LEVELS):
        return _hard_cut(text)
    pattern, joiner = _LEVELS[level]
    chunks = [c.strip() for c in pattern.split(text) if c.strip()]
    if len(chunks) <= 1:
        return _split(text, level + 1)
    pieces: list[str] = []
    current = ""
    for chunk in chunks:
        candidate = f"{current}{joiner}{chunk}" if current else chunk
        if fits(candidate):
            current = candidate
            continue
        if current:
            pieces.append(current)
        if fits(chunk):
            current = chunk
        else:
            pieces.extend(_split(chunk, level + 1))
            current = ""
    if current:
        pieces.append(current)
    return pieces


def _hard_cut(text: str) -> list[str]:
    pieces: list[str] = []
    current = ""
    for g in _GRAPHEME.findall(text):
        if current and not fits(current + g):
            pieces.append(current)
            current = ""
        current += g
    if current:
        pieces.append(current)
    return pieces
