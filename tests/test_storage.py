import unittest

from bookmark_search import db
from bookmark_search.fetch import FetchError, extract_text, fetch_page
from bookmark_search.importer import parse_bookmark_file


class BookmarkStorageTest(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_add_and_get(self):
        bookmark_id = db.add_bookmark(self.conn, "https://example.com", "Example", "some text")
        row = db.get_bookmark(self.conn, bookmark_id)
        self.assertEqual((row["url"], row["title"], row["content"]),
                         ("https://example.com", "Example", "some text"))

    def test_saving_the_same_url_twice_updates_instead_of_duplicating(self):
        first = db.add_bookmark(self.conn, "https://example.com", "Old title", "old", ["a"])
        second = db.add_bookmark(self.conn, "https://example.com", "New title", "new", ["b"])
        self.assertEqual(first, second)
        self.assertEqual(db.count_bookmarks(self.conn), 1)
        self.assertEqual(db.get_bookmark(self.conn, first)["title"], "New title")
        self.assertEqual(db.tags_for(self.conn, [first])[first], ["a", "b"])

    def test_resaving_without_text_keeps_the_old_text(self):
        bookmark_id = db.add_bookmark(self.conn, "https://example.com", "Example", "fetched text")
        db.add_bookmark(self.conn, "https://example.com", "Example", "")
        self.assertEqual(db.get_bookmark(self.conn, bookmark_id)["content"], "fetched text")

    def test_tags_are_normalized(self):
        self.assertEqual(db.parse_tags(" Python, SQLite  python ,"), ["python", "sqlite"])

    def test_list_can_filter_by_tag(self):
        a = db.add_bookmark(self.conn, "https://a.example", "A", tags=["python"])
        db.add_bookmark(self.conn, "https://b.example", "B", tags=["cooking"])
        rows = db.list_bookmarks(self.conn, tag="Python")
        self.assertEqual([row["id"] for row in rows], [a])

    def test_unused_tags_disappear(self):
        a = db.add_bookmark(self.conn, "https://a.example", "A", tags=["python", "tools"])
        b = db.add_bookmark(self.conn, "https://b.example", "B", tags=["python"])

        db.remove_tags(self.conn, a, ["tools"])
        self.assertEqual([(r["name"], r["n"]) for r in db.tag_counts(self.conn)], [("python", 2)])

        db.delete_bookmark(self.conn, a)
        db.delete_bookmark(self.conn, b)
        self.assertEqual(db.tag_counts(self.conn), [])

    def test_delete_reports_whether_anything_was_deleted(self):
        bookmark_id = db.add_bookmark(self.conn, "https://example.com", "Example")
        self.assertTrue(db.delete_bookmark(self.conn, bookmark_id))
        self.assertFalse(db.delete_bookmark(self.conn, bookmark_id))


class ExtractTextTest(unittest.TestCase):
    def test_keeps_visible_text_and_drops_scripts_and_styles(self):
        page = extract_text("""
            <html><head><title> My   Page </title>
            <style>body { color: red }</style></head>
            <body><h1>Heading</h1><script>var hidden = 1;</script>
            <p>First &amp; second.</p></body></html>
        """)
        self.assertEqual(page.title, "My Page")
        self.assertEqual(page.text, "Heading First & second.")

    def test_title_inside_svg_is_not_the_page_title(self):
        page = extract_text("<title>Real</title><svg><title>Icon</title></svg><p>Body</p>")
        self.assertEqual(page.title, "Real")
        self.assertEqual(page.text, "Body")

    def test_refuses_non_http_urls(self):
        with self.assertRaises(FetchError):
            fetch_page("file:///etc/passwd")


class ImportTest(unittest.TestCase):
    def test_reads_links_titles_and_tags(self):
        entries = parse_bookmark_file("""
            <!DOCTYPE NETSCAPE-Bookmark-file-1>
            <DL><p>
              <DT><H3>Folder</H3>
              <DL><p>
                <DT><A HREF="https://example.com/a" ADD_DATE="1700000000" TAGS="python,web">First link</A>
                <DT><A HREF="javascript:alert(1)">Bookmarklet</A>
                <DT><A HREF="https://example.com/b">Second &amp; last</A>
              </DL><p>
            </DL><p>
        """)
        self.assertEqual(entries, [
            ("https://example.com/a", "First link", ["python", "web"]),
            ("https://example.com/b", "Second & last", []),
        ])


if __name__ == "__main__":
    unittest.main()
