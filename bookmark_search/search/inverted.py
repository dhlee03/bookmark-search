"""A small inverted index, written by hand to see what FTS does under the hood.

Instead of scanning documents for a word, we keep a map going the other way:

    word -> {doc_id: how many times the word appears in that doc}

A query then only touches the entries for its own words, no matter how many
documents exist. Results are ranked with BM25, the same family of scoring
function FTS5 uses.

The index lives in memory and is rebuilt from the database on startup. That
is its main weakness next to FTS5, which keeps its index on disk.
"""

from __future__ import annotations

import heapq
import math
from collections import Counter

from bookmark_search.db import normalize_tag
from bookmark_search.search import Result
from bookmark_search.text import make_snippet, tokenize

# Standard BM25 constants. K1 controls how quickly repeated words stop adding
# to the score; B controls how much long documents are penalised.
K1 = 1.2
B = 0.75

# A word in the title says more about a page than the same word somewhere in
# the body, so title words are counted this many times.
TITLE_WEIGHT = 3


class InvertedIndex:
    def __init__(self):
        self.postings: dict[str, dict[int, int]] = {}
        self.doc_lengths: dict[int, int] = {}
        self.total_length = 0

    @classmethod
    def build(cls, conn) -> "InvertedIndex":
        """Index every bookmark currently in the database."""
        index = cls()
        for row in conn.execute("SELECT id, title, content FROM bookmarks"):
            index.add(row["id"], row["title"], row["content"])
        return index

    def __len__(self) -> int:
        return len(self.doc_lengths)

    def add(self, doc_id: int, title: str, content: str) -> None:
        if doc_id in self.doc_lengths:
            self.remove(doc_id)  # re-adding a document replaces the old version

        counts = Counter(tokenize(content))
        for word in tokenize(title):
            counts[word] += TITLE_WEIGHT

        for word, count in counts.items():
            self.postings.setdefault(word, {})[doc_id] = count

        length = sum(counts.values())
        self.doc_lengths[doc_id] = length
        self.total_length += length

    def remove(self, doc_id: int) -> None:
        length = self.doc_lengths.pop(doc_id, None)
        if length is None:
            return
        self.total_length -= length
        # Walks the whole vocabulary, which is slow, but deletes are rare and
        # the alternative is remembering every document's word list.
        emptied = []
        for word, docs in self.postings.items():
            if docs.pop(doc_id, None) is not None and not docs:
                emptied.append(word)
        for word in emptied:
            del self.postings[word]

    def match(self, query: str, limit: int = 20, allowed_ids=None) -> list[tuple[int, float]]:
        """Best-scoring (doc_id, score) pairs for documents containing all query words."""
        words = list(dict.fromkeys(tokenize(query)))  # dedupe, keep order
        if not words:
            return []

        lists = []
        for word in words:
            docs = self.postings.get(word)
            if not docs:
                return []  # a word nobody uses means no document has them all
            lists.append(docs)

        # Start from the rarest word. Its list is the shortest, and every
        # other list is then just a dictionary lookup per candidate.
        lists.sort(key=len)
        rarest, others = lists[0], lists[1:]

        doc_count = len(self.doc_lengths)
        average_length = self.total_length / doc_count
        idfs = [
            math.log(1 + (doc_count - len(docs) + 0.5) / (len(docs) + 0.5))
            for docs in lists
        ]

        scored = []
        for doc_id in rarest:
            if allowed_ids is not None and doc_id not in allowed_ids:
                continue
            if not all(doc_id in docs for docs in others):
                continue
            length_norm = K1 * (1 - B + B * self.doc_lengths[doc_id] / average_length)
            score = 0.0
            for docs, idf in zip(lists, idfs):
                tf = docs[doc_id]
                score += idf * tf * (K1 + 1) / (tf + length_norm)
            scored.append((doc_id, score))

        # Only the top few are wanted; a full sort of every match is wasted work.
        return heapq.nlargest(limit, scored, key=lambda pair: pair[1])

    def search(self, conn, query: str, limit: int = 20, tag=None) -> list[Result]:
        allowed_ids = None
        if tag:
            allowed_ids = {
                row[0]
                for row in conn.execute(
                    """SELECT bt.bookmark_id
                       FROM bookmark_tags bt JOIN tags t ON t.id = bt.tag_id
                       WHERE t.name = ?""",
                    (normalize_tag(tag),),
                )
            }

        ranked = self.match(query, limit=limit, allowed_ids=allowed_ids)
        if not ranked:
            return []

        # The index only knows ids and scores. Titles and text for the handful
        # of winners are read from the database by primary key, which is cheap.
        placeholders = ",".join("?" * len(ranked))
        rows = {
            row["id"]: row
            for row in conn.execute(
                f"SELECT id, url, title, content FROM bookmarks WHERE id IN ({placeholders})",
                [doc_id for doc_id, _ in ranked],
            )
        }

        words = tokenize(query)
        results = []
        for doc_id, score in ranked:
            row = rows.get(doc_id)
            if row is None:
                continue  # deleted from the database behind the index's back
            results.append(
                Result(
                    id=doc_id,
                    url=row["url"],
                    title=row["title"],
                    snippet=make_snippet(row["content"], words),
                    score=score,
                )
            )
        return results
