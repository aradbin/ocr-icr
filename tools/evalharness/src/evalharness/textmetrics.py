"""Character and word error rates on Unicode grapheme clusters (BUILD_PLAN §8).

Counting grapheme clusters instead of code points means a Bangla conjunct such as ক্ষ, or a letter
with its vowel sign, counts as one character, as a reader would count it (Unicode 15.1 rules).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from functools import lru_cache

from uniseg.graphemecluster import grapheme_clusters


def graphemes(text: str) -> list[str]:
    text = unicodedata.normalize("NFC", text)
    if text.isascii() and "\r\n" not in text:
        return list(text)  # every ASCII character is its own grapheme cluster (except CR LF)
    return list(grapheme_clusters(text))


def words(text: str) -> list[str]:
    return unicodedata.normalize("NFC", text).split()


def edit_distance[T](reference: Sequence[T], hypothesis: Sequence[T]) -> int:
    """Levenshtein distance (substitutions, insertions, deletions all cost 1)."""
    if len(reference) < len(hypothesis):
        reference, hypothesis = hypothesis, reference
    previous = list(range(len(hypothesis) + 1))
    for i, r in enumerate(reference, start=1):
        current = [i]
        for j, h in enumerate(hypothesis, start=1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (r != h)))
        previous = current
    return previous[-1]


@lru_cache(maxsize=65536)
def char_errors(reference: str, hypothesis: str) -> tuple[int, int]:
    """(grapheme edit distance, reference length in graphemes)."""
    ref = graphemes(reference)
    return edit_distance(ref, graphemes(hypothesis)), len(ref)


@lru_cache(maxsize=65536)
def word_errors(reference: str, hypothesis: str) -> tuple[int, int]:
    ref = words(reference)
    return edit_distance(ref, words(hypothesis)), len(ref)
