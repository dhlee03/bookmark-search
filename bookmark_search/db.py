"""SQLite storage: schema, connection setup and the basic bookmark/tag queries.

Everything lives in one database file. Search code is kept out of here on
purpose (see bookmark_search/search/) so the three engines are easy to compare.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookmarks (
    id         INTEGER PRIMARY KEY,
    url        TEXT NOT NULL UNIQUE,
    title      TEXT NOT NULL DEFAULT '',
    content    TEXT NOT NULL DEFAULT '',   -- extracted page text, not raw HTML
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS tags (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS bookmark_tags (
    bookmark_id INTEGER NOT NULL REFERENCES bookmarks(id) ON DELETE CASCADE,
    tag_id      INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (bookmark_id, tag_id)
);

CREATE INDEX IF NOT EXISTS idx_bookmark_tags_tag ON bookmark_tags(tag_id);

-- "External content" FTS table: the index stores only the tokens and reads
-- the actual text back from bookmarks, so page content isn't stored twice.
CREATE VIRTUAL TABLE IF NOT EXISTS bookmarks_fts USING fts5(
    title,
    content,
    content='bookmarks',
    content_rowid='id'
);

-- With external content, SQLite does not keep the index in sync for us.
-- These triggers do it. Note the odd-looking 'delete' insert: that is how
-- FTS5 is told to drop a row, and it needs the *old* values to do so.
CREATE TRIGGER IF NOT EXISTS bookmarks_ai AFTER INSERT ON bookmarks BEGIN
    INSERT INTO bookmarks_fts(rowid, title, content)
    VALUES (new.id, new.title, new.content);
END;

CREATE TRIGGER IF NOT EXISTS bookmarks_ad AFTER DELETE ON bookmarks BEGIN
    INSERT INTO bookmarks_fts(bookmarks_fts, rowid, title, content)
    VALUES ('delete', old.id, old.title, old.content);
END;

CREATE TRIGGER IF NOT EXISTS bookmarks_au AFTER UPDATE OF title, content ON bookmarks BEGIN
    INSERT INTO bookmarks_fts(bookmarks_fts, rowid, title, content)
    VALUES ('delete', old.id, old.title, old.content);
    INSERT INTO bookmarks_fts(rowid, title, content)
    VALUES (new.id, new.title, new.content);
END;
"""

# Shared by the search engines so "filter by tag" means the same thing everywhere.
TAG_FILTER_SQL = """b.id IN (
    SELECT bt.bookmark_id
    FROM bookmark_tags bt JOIN tags t ON t.id = bt.tag_id
    WHERE t.name = ?
)"""


def default_db_path() -> Path:
    """BOOKMARK_SEARCH_DB if set, otherwise ~/.bookmark-search/bookmarks.db."""
    env = os.environ.get("BOOKMARK_SEARCH_DB")
    if env:
        return Path(env)
    return Path.home() / ".bookmark-search" / "bookmarks.db"


def connect(path: str | Path, create: bool = True) -> sqlite3.Connection:
    """Open the database. With create=True the schema is applied if missing."""
    path = Path(path)
    if create and str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    # Off by default in SQLite; without it the ON DELETE CASCADEs do nothing.
    conn.execute("PRAGMA foreign_keys = ON")
    if create:
        conn.executescript(SCHEMA)
    return conn


def normalize_tag(name: str) -> str:
    return name.strip().lower()


def parse_tags(raw: str) -> list[str]:
    """Split user input like "Python, databases  sqlite" into clean tag names."""
    names = (normalize_tag(part) for part in raw.replace(",", " ").split())
    return sorted({name for name in names if name})


def add_bookmark(conn, url: str, title: str = "", content: str = "", tags=()) -> int:
    """Insert a bookmark, or refresh title/content if the URL is already saved.

    Returns the bookmark id either way. Tags are added on top of existing ones.
    """
    row = conn.execute(
        "SELECT id, content FROM bookmarks WHERE url = ?", (url,)
    ).fetchone()
    if row:
        bookmark_id = row["id"]
        # Saving a link again with no text (the site was down, or --no-fetch)
        # shouldn't throw away the text we fetched last time.
        conn.execute(
            "UPDATE bookmarks SET title = ?, content = ? WHERE id = ?",
            (title, content or row["content"], bookmark_id),
        )
    else:
        cur = conn.execute(
            "INSERT INTO bookmarks (url, title, content) VALUES (?, ?, ?)",
            (url, title, content),
        )
        bookmark_id = cur.lastrowid
    add_tags(conn, bookmark_id, tags)
    conn.commit()
    return bookmark_id


def get_bookmark(conn, bookmark_id: int):
    return conn.execute(
        "SELECT * FROM bookmarks WHERE id = ?", (bookmark_id,)
    ).fetchone()


def delete_bookmark(conn, bookmark_id: int) -> bool:
    cur = conn.execute("DELETE FROM bookmarks WHERE id = ?", (bookmark_id,))
    _drop_unused_tags(conn)
    conn.commit()
    return cur.rowcount > 0


def list_bookmarks(conn, tag: str | None = None, limit: int = 50):
    """Most recently saved first. Content is left out; listings don't need it."""
    sql = "SELECT b.id, b.url, b.title, b.created_at FROM bookmarks b"
    params: list = []
    if tag:
        sql += " WHERE " + TAG_FILTER_SQL
        params.append(normalize_tag(tag))
    sql += " ORDER BY b.created_at DESC, b.id DESC LIMIT ?"
    params.append(limit)
    return conn.execute(sql, params).fetchall()


def count_bookmarks(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0]


def add_tags(conn, bookmark_id: int, tags) -> None:
    for name in tags:
        name = normalize_tag(name)
        if not name:
            continue
        conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (name,))
        conn.execute(
            """INSERT OR IGNORE INTO bookmark_tags (bookmark_id, tag_id)
               SELECT ?, id FROM tags WHERE name = ?""",
            (bookmark_id, name),
        )
    conn.commit()


def remove_tags(conn, bookmark_id: int, tags) -> None:
    for name in tags:
        conn.execute(
            """DELETE FROM bookmark_tags
               WHERE bookmark_id = ?
                 AND tag_id = (SELECT id FROM tags WHERE name = ?)""",
            (bookmark_id, normalize_tag(name)),
        )
    _drop_unused_tags(conn)
    conn.commit()


def tags_for(conn, bookmark_ids) -> dict[int, list[str]]:
    """Tags for a batch of bookmarks in one query: {bookmark_id: [names]}."""
    ids = list(bookmark_ids)
    result: dict[int, list[str]] = {i: [] for i in ids}
    if not ids:
        return result
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"""SELECT bt.bookmark_id, t.name
            FROM bookmark_tags bt JOIN tags t ON t.id = bt.tag_id
            WHERE bt.bookmark_id IN ({placeholders})
            ORDER BY t.name""",
        ids,
    )
    for row in rows:
        result[row["bookmark_id"]].append(row["name"])
    return result


def tag_counts(conn):
    """Every tag with how many bookmarks use it, most used first."""
    return conn.execute(
        """SELECT t.name, COUNT(*) AS n
           FROM tags t JOIN bookmark_tags bt ON bt.tag_id = t.id
           GROUP BY t.id
           ORDER BY n DESC, t.name"""
    ).fetchall()


def _drop_unused_tags(conn) -> None:
    # Keeps the tag list from filling up with names nothing points at anymore.
    conn.execute(
        "DELETE FROM tags WHERE id NOT IN (SELECT tag_id FROM bookmark_tags)"
    )
