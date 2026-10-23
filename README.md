# bookmark-search: Bookmark Manager with Full-Text Search

**Save web pages, tag them, and search everything you've saved by its
content, not just its title. Search is 40x faster than a plain database
scan.**

[![CI](https://github.com/dhlee03/bookmark-search/actions/workflows/ci.yml/badge.svg)](https://github.com/dhlee03/bookmark-search/actions/workflows/ci.yml)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)
![License: MIT](https://img.shields.io/badge/license-MIT-lightgrey)

| | |
|---|---|
| **What it is** | A personal search engine for your bookmarks |
| **What I built** | Page downloader and text extractor, SQLite storage, three search engines, CLI, web UI, benchmark suite |
| **Key result** | Average search time on 5,000 documents cut from 60 ms to 1.5 ms |
| **Tech** | Python, SQLite, FTS5, BM25 ranking, inverted index |

Browser bookmarks only remember a title and a URL, so finding "that article
about database indexes" six months later means opening links one by one.
This tool downloads each page you save, keeps its text, and lets you search
across all of it. Bookmarks can be tagged and filtered by tag.

It is pure Python with no third-party dependencies. Storage is a single SQLite
file. There is a command line tool and a small local web UI.

The part I cared most about is search. The project contains three
interchangeable search engines so they can be compared on the same data:

| engine | how it works |
|---|---|
| `naive` | `LIKE '%term%'` over every row, the query you'd write first |
| `index` | an inverted index with BM25 ranking, written from scratch |
| `fts`   | SQLite's built-in FTS5 full-text extension |

## Results

On 5,000 documents (23 MB of text), average query time went from **60 ms with
naive substring search to about 1.5 ms** with either index, roughly **40x
faster**. At 20,000 documents the gap widens to about 70x, because the naive
scan grows with the amount of text while an index lookup mostly doesn't.

5,000 documents, top 20 results per query, median of 15 runs each:

| query type | naive (ms) | inverted index (ms) | FTS5 (ms) | matching docs naive / index / fts |
|---|---:|---:|---:|---|
| very common word | 58.5 | 3.36 | 3.19 | 4,476 / 4,476 / 4,476 |
| common word | 53.4 | 2.01 | 2.04 | 2,201 / 1,994 / 1,994 |
| mid-frequency word | 62.5 | 1.40 | 1.55 | 852 / 383 / 383 |
| rare word | 63.8 | 1.36 | 1.51 | 38 / 38 / 38 |
| two words | 69.1 | 1.02 | 1.29 | 482 / 482 / 482 |
| three words | 70.8 | 1.52 | 2.16 | 52 / 39 / 39 |
| no match | 45.7 | 0.00 | 0.17 | 0 / 0 / 0 |
| **average** | **60.5** | **1.53** | **1.70** | |

How it scales:

| documents | text | naive | inverted index | FTS5 |
|---:|---:|---:|---:|---:|
| 5,000 | 23 MB | 60.5 ms | 1.53 ms (40x) | 1.70 ms (36x) |
| 20,000 | 94 MB | 312.9 ms | 4.82 ms (65x) | 4.48 ms (70x) |

Measured on Windows 11, Python 3.12, SQLite 3.49, with the database on disk.
Absolute numbers moved around a fair bit between runs depending on what else
the machine was doing (naive averaged anywhere from 47 to 170 ms at 5k docs),
but the ratio stayed between 35x and 49x in every run.

Reproduce with:

```
python -m benchmarks.run
python -m benchmarks.run --docs 20000
```

The corpus is synthetic and generated from a fixed seed, with Zipf-distributed
word frequencies so that there are realistically common and rare words.

### What the numbers show

- **Naive search costs the same no matter what you ask.** It reads every
  document on every query. Even a search with zero matches takes ~46 ms,
  because proving there are no matches means scanning everything.
- **Indexed search cost depends on the query, not the corpus.** A rare word
  is about one dictionary lookup. A word that appears in 90% of documents is
  the worst case, since every one of those matches still has to be scored.
- **A hand-written index keeps up with FTS5 on query speed** at this size.
  Where FTS5 wins is everything around the query: its index is on disk and
  updated incrementally, while mine lives in memory and takes 2-5 seconds to
  rebuild for 5,000 documents every time the program starts. That is why
  `fts` is the default engine and `index` is there for comparison.
- **The engines don't return identical results, by design.** `naive` matches
  substrings, so searching `cat` finds "concatenate". The other two match
  whole words. That is where the differing counts in the last column come
  from. Naive also can't rank; it returns newest first, while the indexed
  engines sort by BM25 relevance with extra weight for title matches.

### A mistake worth mentioning

My first FTS5 query was the obvious one: select the title, `snippet()` and
`bm25()` in a single statement, `ORDER BY rank LIMIT 20`. It was only ~10x
faster than naive, and searches for common words took 50 ms, much slower than
my own index.

The cause: SQLite computes `snippet()` for *every* matching row before
sorting, and each call loads that row's full text. For a word found in 4,476
documents, that is 4,476 documents read in order to display 20.

Splitting the query in two fixed it: ask FTS5 only for the ids and scores of
the top 20, then load just those rows and cut the snippets. The same
common-word query dropped from about 50 ms to about 3 ms.

## Usage

Requires Python 3.9+ and nothing else.

```
git clone https://github.com/dhlee03/bookmark-search.git
cd bookmark-search
python -m bookmark_search --help
```

Or `pip install -e .` to get a `bookmark-search` command.

```
# Save a link. The page is downloaded and its text indexed.
python -m bookmark_search add https://sqlite.org/fts5.html --tags "databases, search"

# Search titles and page text.
python -m bookmark_search search external content tables
python -m bookmark_search search tokenizer --tag databases
python -m bookmark_search search tokeniz --engine naive      # try another engine

# Organise.
python -m bookmark_search list --tag databases
python -m bookmark_search tag 1 reference
python -m bookmark_search untag 1 search
python -m bookmark_search tags
python -m bookmark_search rm 1

# Bring in bookmarks exported from a browser (add --fetch to index the pages too).
python -m bookmark_search import bookmarks.html

# Local web UI at http://127.0.0.1:8000
python -m bookmark_search serve
```

Search output shows how long the query took and which engine ran it:

```
#2    SQLite FTS5 Extension  [databases]
      https://sqlite.org/fts5.html
      ...4.4. External Content and Contentless Tables 4.4.1. Contentless Tables...

1 result in 4.6 ms (fts)
```

The database lives at `~/.bookmark-search/bookmarks.db`. Use `--db path` or set
`BOOKMARK_SEARCH_DB` to put it somewhere else.

## How it is put together

```
bookmark_search/
    db.py            schema, FTS5 sync triggers, bookmark and tag queries
    fetch.py         download a page and extract its visible text
    importer.py      read a browser's exported bookmarks.html
    text.py          tokenizer and result snippets
    search/
        naive.py     LIKE-based baseline
        inverted.py  the hand-written inverted index + BM25
        fts.py       SQLite FTS5
    cli.py           command line interface
    web.py           single-page web UI on http.server
benchmarks/run.py    corpus generator and timing harness
tests/               unit tests
```

A few design notes:

- **FTS5 uses an "external content" table.** The index stores only tokens and
  reads text back from the `bookmarks` table, so page text isn't stored twice.
  The catch is that SQLite won't keep such an index in sync on its own; three
  triggers in `db.py` do that on insert, update and delete.
- **User input never reaches FTS5's query language directly.** `MATCH` has its
  own syntax, and input like `c++` or a stray quote is a syntax error. Queries
  are reduced to plain words and each one is quoted.
- **The inverted index starts intersecting from the rarest word.** For a
  multi-word query it walks the shortest posting list and checks the others by
  dictionary lookup, so `the zebra` costs about as much as `zebra` alone.
- **The web UI only listens on 127.0.0.1** and rejects cross-site POSTs, so
  another site open in the browser can't add or delete bookmarks.

## Tests

```
python -m unittest discover -s tests
```

## Limitations

- Text extraction is simple: it removes scripts, styles and tags and keeps the
  rest, so navigation menus end up in the index along with the article.
  Pages that render their content with JavaScript will come back mostly empty.
- No stemming: `index` won't find "indexes". FTS5 could do it with the porter
  tokenizer, but then the two indexed engines would no longer be comparable.
- The hand-written index is rebuilt in memory at startup, so `--engine index`
  from the CLI pays the build cost on every call. It is meant for the web UI
  and the benchmark.
- The benchmark corpus is synthetic. Real pages have different length and
  vocabulary distributions, so treat the numbers as indicative.

## License

MIT. See [LICENSE](LICENSE).
