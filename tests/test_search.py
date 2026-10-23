import unittest

from bookmark_search import db
from bookmark_search.search import ENGINES, search
from bookmark_search.search.fts import build_match_query
from bookmark_search.search.inverted import InvertedIndex
from bookmark_search.text import HL_END, HL_START, make_snippet, strip_markers, tokenize

DOCS = [
    ("https://a.example/sqlite", "SQLite FTS5 extension",
     "FTS5 is a virtual table module that provides full-text search."),
    ("https://a.example/python", "Python sqlite3 module",
     "The sqlite3 module lets Python programs talk to a SQLite database file."),
    ("https://a.example/bread", "Sourdough bread at home",
     "Mix flour, water and salt. Concatenate nothing; this page is about baking."),
    ("https://a.example/index", "How inverted indexes work",
     "An inverted index maps every word to the documents that contain it. "
     "Search engines use it to avoid scanning each document."),
]


def make_db():
    conn = db.connect(":memory:")
    ids = [db.add_bookmark(conn, url, title, content) for url, title, content in DOCS]
    return conn, ids


def ids_of(results):
    return {r.id for r in results}


class TokenizeTest(unittest.TestCase):
    def test_lowercases_and_splits_on_punctuation(self):
        self.assertEqual(tokenize("Hello, World! snake_case C++"),
                         ["hello", "world", "snake", "case", "c"])

    def test_keeps_non_ascii_words(self):
        self.assertEqual(tokenize("검색 엔진 café"), ["검색", "엔진", "café"])


class SnippetTest(unittest.TestCase):
    def test_marks_the_matched_word(self):
        snippet = make_snippet("The quick brown fox", ["quick"])
        self.assertEqual(snippet, f"The {HL_START}quick{HL_END} brown fox")

    def test_whole_word_mode_ignores_partial_matches(self):
        text = "Concatenate the strings, then feed the cat."
        self.assertEqual(strip_markers(make_snippet(text, ["cat"])), text)
        self.assertIn(f"{HL_START}cat{HL_END}.", make_snippet(text, ["cat"]))
        self.assertIn(f"Con{HL_START}cat{HL_END}enate",
                      make_snippet(text, ["cat"], whole_words=False))

    def test_long_text_is_cut_around_the_match(self):
        text = "filler " * 200 + "needle " + "filler " * 200
        snippet = make_snippet(text, ["needle"])
        self.assertIn("needle", snippet)
        self.assertLess(len(snippet), 200)
        self.assertTrue(snippet.startswith("...") and snippet.endswith("..."))


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.conn, self.ids = make_db()
        self.index = InvertedIndex.build(self.conn)

    def tearDown(self):
        self.conn.close()

    def run_all(self, query, **kwargs):
        return {
            engine: search(engine, self.conn, query, index=self.index, **kwargs)
            for engine in ENGINES
        }

    def test_engines_agree_on_whole_word_queries(self):
        expectations = {
            "sqlite": {self.ids[0], self.ids[1]},
            "python sqlite": {self.ids[1]},
            "inverted index": {self.ids[3]},
            "SOURDOUGH": {self.ids[2]},
            "nosuchword": set(),
        }
        for query, expected in expectations.items():
            for engine, results in self.run_all(query).items():
                self.assertEqual(ids_of(results), expected, f"{engine}: {query!r}")

    def test_only_naive_matches_inside_words(self):
        # "cat" appears only as part of "Concatenate".
        results = self.run_all("cat")
        self.assertEqual(ids_of(results["naive"]), {self.ids[2]})
        self.assertEqual(results["index"], [])
        self.assertEqual(results["fts"], [])

    def test_title_match_ranks_above_body_match(self):
        # "python" is in the title of one doc; add another with it only in the body.
        other = db.add_bookmark(
            self.conn, "https://a.example/misc", "Assorted notes",
            "Some of these notes mention python in passing, among many other things.",
        )
        self.index.add(other, "Assorted notes",
                       "Some of these notes mention python in passing, among many other things.")
        for engine in ("index", "fts"):
            results = search(engine, self.conn, "python", index=self.index)
            self.assertEqual([r.id for r in results], [self.ids[1], other], engine)

    def test_empty_and_punctuation_only_queries_return_nothing(self):
        for query in ("", "   ", "!!!", '"'):
            for engine in ("index", "fts"):
                self.assertEqual(search(engine, self.conn, query, index=self.index), [])
        self.assertEqual(search("naive", self.conn, "   "), [])

    def test_fts_survives_query_syntax_characters(self):
        # Any of these would be a syntax error if passed to MATCH untouched.
        for query in ('"unbalanced', "c++", "sqlite AND", "title:sqlite", "(fts5", "a* -b"):
            search("fts", self.conn, query)
        self.assertEqual(build_match_query('say "hi" (now)'), '"say" "hi" "now"')

    def test_naive_treats_like_wildcards_literally(self):
        db.add_bookmark(self.conn, "https://a.example/pct", "Discount", "Save 100% today")
        self.assertEqual(len(search("naive", self.conn, "100%")), 1)
        # Unescaped, "%" would match every row and "_" any single character.
        self.assertEqual(search("naive", self.conn, "%zzz"), [])
        self.assertEqual(search("naive", self.conn, "sqlit_"), [])

    def test_tag_filter(self):
        db.add_tags(self.conn, self.ids[0], ["databases"])
        for engine, results in self.run_all("sqlite", tag="databases").items():
            self.assertEqual(ids_of(results), {self.ids[0]}, engine)
        for engine, results in self.run_all("sqlite", tag="unused").items():
            self.assertEqual(results, [], engine)

    def test_limit_is_respected(self):
        for engine, results in self.run_all("sqlite", limit=1).items():
            self.assertEqual(len(results), 1, engine)

    def test_fts_index_follows_updates_and_deletes(self):
        # Re-saving a URL replaces its text: old words must stop matching.
        db.add_bookmark(self.conn, DOCS[2][0], "Rye bread", "Dark rye loaf with caraway.")
        self.assertEqual(search("fts", self.conn, "sourdough"), [])
        self.assertEqual(ids_of(search("fts", self.conn, "caraway")), {self.ids[2]})

        db.delete_bookmark(self.conn, self.ids[2])
        self.assertEqual(search("fts", self.conn, "caraway"), [])

    def test_inverted_index_add_and_remove(self):
        self.index.add(self.ids[2], "Rye bread", "Dark rye loaf with caraway.")
        self.assertEqual(self.index.match("sourdough"), [])
        self.assertEqual([doc for doc, _ in self.index.match("caraway")], [self.ids[2]])

        self.index.remove(self.ids[2])
        self.assertEqual(self.index.match("caraway"), [])
        self.assertNotIn("caraway", self.index.postings)
        self.assertEqual(len(self.index), len(DOCS) - 1)

    def test_snippets_highlight_the_query(self):
        for engine, results in self.run_all("virtual").items():
            self.assertIn(f"{HL_START}virtual{HL_END}", results[0].snippet, engine)


if __name__ == "__main__":
    unittest.main()
