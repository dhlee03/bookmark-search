"""Compare the three search engines on a synthetic corpus.

    python -m benchmarks.run                 # 5,000 documents
    python -m benchmarks.run --docs 20000    # see how each engine scales

The corpus is generated from a fixed seed, so the same documents and the same
queries are used on every run. Word frequencies follow Zipf's law (a few very
common words, a long tail of rare ones), because that is what real text looks
like and it is what decides how long posting lists get.

Each query is timed end to end, the way the app runs it: matching, ranking,
and building the snippets for the top results.
"""

from __future__ import annotations

import argparse
import itertools
import os
import random
import statistics
import tempfile
import time
from pathlib import Path

from bookmark_search import db
from bookmark_search.search import fts, naive
from bookmark_search.search.inverted import InvertedIndex

SEED = 42
VOCABULARY_SIZE = 20_000
WORDS_PER_DOC = (400, 1200)

# The most frequent "words" are real ones so generated titles look halfway
# sensible. The rest of the vocabulary is made-up words; the engines don't
# care whether a token is English.
COMMON_WORDS = """
the of and to in is for that with on as it by this be are from or an at not
data system code using time file can use new which one has will more when
python search index query database server client memory test build error
function value list table key user page web request result type string
network cache thread process performance design model service api version
library release update guide tutorial notes example problem solution learn
""".split()

SYLLABLES = """
ba be bi bo bu da de di do du fa fe fi fo ga ge go ka ke ki ko ku la le li lo
lu ma me mi mo mu na ne ni no nu pa pe pi po ra re ri ro ru sa se si so su ta
te ti to tu va ve vi vo za ze zi zo
""".split()

TAGS = ["python", "databases", "web", "systems", "reading-list", "tools", "papers", "career"]


def build_vocabulary(rng: random.Random) -> list[str]:
    """Return VOCABULARY_SIZE unique words, most frequent first."""
    words = list(dict.fromkeys(COMMON_WORDS))
    seen = set(words)
    while len(words) < VOCABULARY_SIZE:
        word = "".join(rng.choices(SYLLABLES, k=rng.randint(2, 4)))
        if word not in seen:
            seen.add(word)
            words.append(word)
    return words


def generate_corpus(doc_count: int, rng: random.Random, vocabulary: list[str]):
    """Yield (url, title, content, tags) tuples."""
    # Zipf: the word at rank r is used with probability proportional to 1/r.
    cumulative = list(itertools.accumulate(1 / rank for rank in range(1, len(vocabulary) + 1)))
    for number in range(doc_count):
        length = rng.randint(*WORDS_PER_DOC)
        content = " ".join(rng.choices(vocabulary, cum_weights=cumulative, k=length))
        title = " ".join(rng.choices(vocabulary, cum_weights=cumulative, k=rng.randint(4, 9)))
        tags = rng.sample(TAGS, k=rng.randint(0, 3))
        yield f"https://example.com/articles/{number}", title.capitalize(), content, tags


def load_corpus(conn, corpus) -> None:
    """Bulk insert in a single transaction; the triggers fill the FTS index."""
    conn.executemany("INSERT OR IGNORE INTO tags (name) VALUES (?)", [(t,) for t in TAGS])
    tag_ids = {row["name"]: row["id"] for row in conn.execute("SELECT id, name FROM tags")}
    for url, title, content, tags in corpus:
        cur = conn.execute(
            "INSERT INTO bookmarks (url, title, content) VALUES (?, ?, ?)",
            (url, title, content),
        )
        conn.executemany(
            "INSERT INTO bookmark_tags (bookmark_id, tag_id) VALUES (?, ?)",
            [(cur.lastrowid, tag_ids[t]) for t in tags],
        )
    conn.commit()


def pick_queries(vocabulary: list[str]) -> list[tuple[str, str]]:
    """A spread of queries, from words in nearly every doc to words in none.

    Picking by frequency rank matters: an index is at its best on rare words
    (short posting lists) and has the most work to do on common ones.
    """
    return [
        ("very common word", vocabulary[30]),
        ("common word", vocabulary[150]),
        ("mid-frequency word", vocabulary[1_000]),
        ("rare word", vocabulary[12_000]),
        ("two words", f"{vocabulary[40]} {vocabulary[600]}"),
        ("three words", f"{vocabulary[20]} {vocabulary[300]} {vocabulary[2_500]}"),
        ("no match", "zzyzxqqq"),
    ]


def time_query(run, repeats: int) -> float:
    """Median wall time in ms over `repeats` runs."""
    run()  # warm-up, so one-off costs don't land on the first sample
    samples = []
    for _ in range(repeats):
        started = time.perf_counter()
        run()
        samples.append((time.perf_counter() - started) * 1000)
    return statistics.median(samples)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--docs", type=int, default=5000, help="number of documents (default 5000)")
    parser.add_argument("--repeats", type=int, default=15, help="timed runs per query (default 15)")
    parser.add_argument("--limit", type=int, default=20, help="results requested per query")
    args = parser.parse_args()

    rng = random.Random(SEED)
    vocabulary = build_vocabulary(rng)

    # A real file rather than :memory:, so SQLite's paging is part of what is measured.
    workdir = tempfile.mkdtemp(prefix="bookmark-search-bench-")
    db_path = Path(workdir) / "bench.db"
    conn = db.connect(db_path)

    print(f"Generating and loading {args.docs:,} documents...")
    started = time.perf_counter()
    load_corpus(conn, generate_corpus(args.docs, rng, vocabulary))
    load_seconds = time.perf_counter() - started

    text_bytes = conn.execute(
        "SELECT SUM(LENGTH(title) + LENGTH(content)) FROM bookmarks"
    ).fetchone()[0]

    started = time.perf_counter()
    index = InvertedIndex.build(conn)
    index_build_seconds = time.perf_counter() - started

    engines = {
        "naive": lambda q, limit=args.limit: naive.search(conn, q, limit=limit),
        "index": lambda q, limit=args.limit: index.search(conn, q, limit=limit),
        "fts": lambda q, limit=args.limit: fts.search(conn, q, limit=limit),
    }

    print(
        f"\n{args.docs:,} documents, {text_bytes / 1e6:.1f} MB of text, "
        f"database file {os.path.getsize(db_path) / 1e6:.1f} MB"
    )
    print(f"insert + FTS5 indexing: {load_seconds:.1f} s")
    print(f"building the in-memory inverted index: {index_build_seconds:.1f} s "
          f"({len(index.postings):,} distinct words)\n")

    print("| query type | naive (ms) | inverted index (ms) | FTS5 (ms) | matching docs naive / index / fts |")
    print("|---|---:|---:|---:|---|")
    timings: dict[str, list[float]] = {name: [] for name in engines}
    for label, query in pick_queries(vocabulary):
        row = {}
        for name, run in engines.items():
            median_ms = time_query(lambda: run(query), args.repeats)
            timings[name].append(median_ms)
            # Untimed: how many documents match in total, to show how much
            # work the query involved and where the engines disagree.
            total = len(run(query, limit=args.docs))
            row[name] = (median_ms, total)
        print(
            f"| {label} | {row['naive'][0]:.1f} | {row['index'][0]:.2f} | {row['fts'][0]:.2f} | "
            f"{row['naive'][1]:,} / {row['index'][1]:,} / {row['fts'][1]:,} |"
        )

    averages = {name: statistics.mean(values) for name, values in timings.items()}
    print(
        f"| **average** | **{averages['naive']:.1f}** | **{averages['index']:.2f}** | "
        f"**{averages['fts']:.2f}** | |"
    )
    print(
        f"\nAverage query time: naive {averages['naive']:.1f} ms, "
        f"inverted index {averages['index']:.2f} ms "
        f"({averages['naive'] / averages['index']:.0f}x faster), "
        f"FTS5 {averages['fts']:.2f} ms ({averages['naive'] / averages['fts']:.0f}x faster)."
    )
    print(f"(each timed query asks for the top {args.limit} results)")

    conn.close()
    db_path.unlink()
    os.rmdir(workdir)


if __name__ == "__main__":
    main()
