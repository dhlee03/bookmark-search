"""Read the bookmarks.html file that browsers produce with "Export bookmarks".

Chrome, Firefox, Edge and Safari all write the same old Netscape format: a
pile of <A HREF="...">Title</A> entries. Firefox also adds a TAGS attribute.
"""

from __future__ import annotations

from html.parser import HTMLParser


class _BookmarkFileParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.entries: list[tuple[str, str, list[str]]] = []
        self._current = None  # (url, tags) while we are inside an <a>
        self._title_parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        attrs = dict(attrs)
        url = attrs.get("href") or ""
        if not url.startswith(("http://", "https://")):
            return  # skips javascript: bookmarklets, place: queries and so on
        tags = [t.strip() for t in (attrs.get("tags") or "").split(",") if t.strip()]
        self._current = (url, tags)
        self._title_parts = []

    def handle_data(self, data):
        if self._current:
            self._title_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._current:
            url, tags = self._current
            title = " ".join("".join(self._title_parts).split())
            self.entries.append((url, title, tags))
            self._current = None


def parse_bookmark_file(html: str) -> list[tuple[str, str, list[str]]]:
    """Return (url, title, tags) for every link in an exported bookmarks file."""
    parser = _BookmarkFileParser()
    parser.feed(html)
    parser.close()
    return parser.entries
