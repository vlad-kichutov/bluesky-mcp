from __future__ import annotations

import pytest

from bluesky_mcp.compose import (
    MAX_BYTES,
    MAX_GRAPHEMES,
    fits,
    graphemes,
    split_text,
    utf8_len,
)

FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467"  # one grapheme, five code points
FLAG = "\U0001f1fa\U0001f1e6"  # one grapheme, two regional indicators


def test_graphemes_count_what_users_see() -> None:
    assert graphemes("hello") == 5
    assert graphemes(FAMILY) == 1
    assert graphemes(FLAG) == 1
    assert graphemes("é") == 1  # e + combining accent
    assert utf8_len("Привет") == 12


def test_fits_checks_graphemes_and_bytes() -> None:
    assert fits("x" * MAX_GRAPHEMES)
    assert not fits("x" * (MAX_GRAPHEMES + 1))
    assert graphemes(FAMILY * 200) == 200
    assert utf8_len(FAMILY * 200) > MAX_BYTES
    assert not fits(FAMILY * 200)  # 200 graphemes, but over 3000 bytes


def test_short_text_is_one_part() -> None:
    assert split_text("  hi  ") == ["hi"]
    assert split_text("   ") == []


def test_split_prefers_paragraphs() -> None:
    a, b = "a" * 200, "b" * 200
    assert split_text(f"{a}\n\n{b}") == [a, b]


def test_split_packs_small_paragraphs_together() -> None:
    paras = ["p" * 90] * 4
    parts = split_text("\n\n".join(paras))
    assert parts == ["\n\n".join(paras[:3]), paras[3]]


def test_split_falls_back_to_sentences_and_words() -> None:
    sentence = "This is a sentence of words. " * 15
    parts = split_text(sentence)
    assert len(parts) == 2
    assert all(fits(p) for p in parts)
    assert parts[0].endswith(".")
    words = " ".join(["word"] * 100)  # 499 characters, no sentence end
    assert [graphemes(p) for p in split_text(words)] == [299, 199]


def test_split_cuts_a_single_huge_word() -> None:
    parts = split_text("x" * 700)
    assert [len(p) for p in parts] == [300, 300, 100]


def test_split_respects_bytes_and_keeps_graphemes_whole() -> None:
    parts = split_text(FAMILY * 300)
    assert all(fits(p) for p in parts)
    assert "".join(parts) == FAMILY * 300


@pytest.mark.parametrize("text", ["line one\n" * 60, "a b\n\nc d " * 100])
def test_split_parts_always_fit(text: str) -> None:
    assert all(fits(p) for p in split_text(text))
