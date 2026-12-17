"""Shared text normalisation for quiz question/answer matching."""
from __future__ import annotations

import re

# Curly/smart quotes and apostrophes seen in live IOPn quiz payloads but
# usually absent from user-pasted answers.txt dumps.
_QUOTE_MAP = str.maketrans({
    "\u2018": "'",  # '
    "\u2019": "'",  # '
    "\u201a": "'",
    "\u201b": "'",
    "\u2032": "'",
    "\u201c": '"',  # "
    "\u201d": '"',  # "
    "\u201e": '"',
    "\u201f": '"',
    "\u00ab": '"',
    "\u00bb": '"',
})


def norm_quiz_text(s: str) -> str:
    """Lowercase, collapse whitespace, normalise punctuation for fuzzy matching."""
    s = (s or "").replace("\u00a0", " ")
    s = s.translate(_QUOTE_MAP)
    # Arrows / dashes commonly differ between answers.txt and the live UI.
    s = (
        s.replace("\u2192", "->")
        .replace("\u2014", "-")
        .replace("\u2013", "-")
    )
    s = re.sub(r"\s+", " ", s.strip().lower())
    return s.rstrip(" ?.!:;,\"'")
