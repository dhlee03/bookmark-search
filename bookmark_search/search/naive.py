"""Baseline search: substring matching with LIKE.

This is the query most people write first. It has no index to lean on, so
SQLite has to read the full text of every bookmark for every search, and the
cost grows linearly with the amount of saved text. It is kept around as the
"before" number for the benchmark.

Two things about its behaviour differ from the other engines:
  * it matches substrings, so "cat" finds "concatenate";
  * it cannot rank, so results simply come back newest first.
"""

from __future__ import annotations

from bookmark_search.db import TAG_FILTER_SQL, normalize_tag
from bookmark_search.search import Result
from bookmark_search.text import make_snippet


def _escape_like(term: str) -> str:
    # % and _ are wildcards in LIKE. A search for "100%" should mean the
    # literal text, so they get escaped (the backslash itself goes first).
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search(conn, query: str, limit: int = 20, tag=None) -> list[Result]:
    terms = query.split()
    if not terms:
        return []

    # Every term has to appear somewhere in the title or the content.
    conditions = []
    params: list = []
    for term in terms:
        pattern = "%" + _escape_like(term) + "%"
        conditions.append(
            "(b.title LIKE ? ESCAPE '\\' OR b.content LIKE ? ESCAPE '\\')"
        )
        params += [pattern, pattern]

    if tag:
        conditions.append(TAG_FILTER_SQL)
        params.append(normalize_tag(tag))

    sql = f"""
        SELECT b.id, b.url, b.title, b.content
        FROM bookmarks b
        WHERE {" AND ".join(conditions)}
        ORDER BY b.created_at DESC, b.id DESC
        LIMIT ?
    """
    params.append(limit)

    return [
        Result(
            id=row["id"],
            url=row["url"],
            title=row["title"],
            snippet=make_snippet(row["content"], terms, whole_words=False),
            score=0.0,
        )
        for row in conn.execute(sql, params)
    ]
