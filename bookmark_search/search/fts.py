"""Search backed by SQLite's FTS5 extension.

FTS5 maintains an on-disk inverted index (see the bookmarks_fts table and its
triggers in db.py), so there is nothing to build at startup and nothing to
keep in memory. Ranking (BM25) comes built in as well.
"""

from __future__ import annotations

from bookmark_search.db import normalize_tag
from bookmark_search.search import Result
from bookmark_search.text import make_snippet, tokenize

# Column weights for bm25(): a hit in the title counts three times as much
# as one in the body. Same idea as TITLE_WEIGHT in the hand-written index.
TITLE_WEIGHT = 3.0
CONTENT_WEIGHT = 1.0


def build_match_query(query: str) -> str:
    """Turn free text into a safe FTS5 MATCH expression.

    MATCH has its own query language, and raw user input like `c++` or an
    unbalanced quote is a syntax error in it. Reducing the input to plain
    words and quoting each one sidesteps all of that. Words next to each
    other are ANDed by FTS5.
    """
    return " ".join(f'"{word}"' for word in tokenize(query))


def search(conn, query: str, limit: int = 20, tag=None) -> list[Result]:
    match = build_match_query(query)
    if not match:
        return []

    # Step 1: ask FTS5 only for the ids and scores of the best matches.
    #
    # The first version did everything in one query, with FTS5's snippet()
    # in the select list. That was slow for common words (about 50 ms on 5k
    # documents): SQLite evaluates snippet() for every matching row before
    # it sorts, and each call loads that row's full text. Ranking first and
    # touching the text of only the rows we show is several times faster.
    #
    # bm25() is "smaller is better" (it returns negative numbers), hence the
    # ascending sort here and the sign flip further down.
    sql = f"""
        SELECT rowid, bm25(bookmarks_fts, {TITLE_WEIGHT}, {CONTENT_WEIGHT}) AS score
        FROM bookmarks_fts
        WHERE bookmarks_fts MATCH ?
    """
    params: list = [match]
    if tag:
        sql += """
          AND rowid IN (
              SELECT bt.bookmark_id
              FROM bookmark_tags bt JOIN tags t ON t.id = bt.tag_id
              WHERE t.name = ?
          )
        """
        params.append(normalize_tag(tag))
    sql += " ORDER BY score LIMIT ?"
    params.append(limit)

    ranked = conn.execute(sql, params).fetchall()
    if not ranked:
        return []

    # Step 2: load those few bookmarks by primary key and cut the snippets.
    placeholders = ",".join("?" * len(ranked))
    rows = {
        row["id"]: row
        for row in conn.execute(
            f"SELECT id, url, title, content FROM bookmarks WHERE id IN ({placeholders})",
            [row["rowid"] for row in ranked],
        )
    }

    words = tokenize(query)
    return [
        Result(
            id=row["rowid"],
            url=rows[row["rowid"]]["url"],
            title=rows[row["rowid"]]["title"],
            snippet=make_snippet(rows[row["rowid"]]["content"], words),
            score=-row["score"],
        )
        for row in ranked
    ]
