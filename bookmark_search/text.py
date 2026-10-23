"""Text helpers shared by the search engines: tokenizing and result snippets."""

from __future__ import annotations

import re

# Runs of letters/digits in any script. Underscore is excluded so that
# "snake_case" splits into two words, which is also what FTS5 does.
_WORD = re.compile(r"[^\W_]+")

# Snippets carry these markers around matched words. They are control
# characters so they can never collide with real page text; the CLI and the
# web UI each swap them for whatever highlighting suits them.
HL_START = "\x02"
HL_END = "\x03"


def tokenize(text: str) -> list[str]:
    """Lowercased words in order of appearance."""
    return _WORD.findall(text.lower())


def make_snippet(content: str, terms, width: int = 160, whole_words: bool = True) -> str:
    """Cut a short excerpt around the first matching term and mark the hits.

    whole_words=False is for the naive engine, where "cat" is allowed to match
    inside "concatenate" and the highlight should show exactly that.
    """
    terms = [t for t in terms if t]
    if not content:
        return ""
    if not terms:
        return _clip(content, 0, width)

    # Longest first, otherwise "data" would win over "database" at the same spot.
    alternatives = "|".join(re.escape(t) for t in sorted(terms, key=len, reverse=True))
    if whole_words:
        alternatives = rf"(?<![^\W_])(?:{alternatives})(?![^\W_])"
    pattern = re.compile(alternatives, re.IGNORECASE)

    match = pattern.search(content)
    if not match:
        # The hit was in the title only; just show how the page starts.
        return _clip(content, 0, width)

    # Leave some lead-in before the match so the excerpt reads naturally.
    start = max(0, match.start() - width // 3)
    excerpt = _clip(content, start, width)
    return pattern.sub(lambda m: HL_START + m.group(0) + HL_END, excerpt)


def strip_markers(snippet: str) -> str:
    return snippet.replace(HL_START, "").replace(HL_END, "")


def _clip(content: str, start: int, width: int) -> str:
    piece = content[start:start + width].strip()
    if start > 0:
        piece = "..." + piece
    if start + width < len(content):
        piece += "..."
    return piece
