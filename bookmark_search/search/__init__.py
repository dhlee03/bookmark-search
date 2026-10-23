"""Three ways to answer the same question: which bookmarks match this query?

    naive  - SQL LIKE '%term%' over every row (the baseline)
    index  - a hand-written in-memory inverted index with BM25 ranking
    fts    - SQLite's built-in FTS5 extension

All three return the same Result objects so the CLI, the web UI and the
benchmark can swap one for another.
"""

from __future__ import annotations

from dataclasses import dataclass

ENGINES = ("fts", "index", "naive")


@dataclass
class Result:
    id: int
    url: str
    title: str
    snippet: str   # excerpt with HL_START/HL_END markers around the hits
    score: float   # higher is better; 0.0 for the naive engine (no ranking)


def search(engine: str, conn, query: str, limit: int = 20, tag=None, index=None):
    """Run a query through the named engine.

    The "index" engine needs an InvertedIndex. Pass one in to reuse it;
    otherwise it is built on the spot, which is slow and only makes sense for
    one-off CLI calls.
    """
    # Imported here so the modules can import Result from this package.
    from bookmark_search.search import fts, naive
    from bookmark_search.search.inverted import InvertedIndex

    if engine == "naive":
        return naive.search(conn, query, limit=limit, tag=tag)
    if engine == "fts":
        return fts.search(conn, query, limit=limit, tag=tag)
    if engine == "index":
        if index is None:
            index = InvertedIndex.build(conn)
        return index.search(conn, query, limit=limit, tag=tag)
    raise ValueError(f"unknown search engine: {engine!r}")
