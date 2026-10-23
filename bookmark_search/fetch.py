"""Download a page and reduce it to a title plus readable text.

Standard library only. This is not a full "readability" extractor: it drops
scripts, styles and markup and keeps whatever text is left. That is plenty for
search, where a bit of navigation noise costs nothing.
"""

from __future__ import annotations

import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urlsplit

# Pages bigger than this are cut off. Nobody needs 50 MB of HTML in an index.
MAX_BYTES = 2 * 1024 * 1024

USER_AGENT = "bookmark-search/0.1 (personal bookmark manager)"


class FetchError(Exception):
    """The page could not be downloaded or is not something we can index."""


@dataclass
class Page:
    title: str
    text: str


class _TextExtractor(HTMLParser):
    # Text inside these is never shown to a reader, so it must not be searchable.
    SKIPPED = {"script", "style", "noscript", "template", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self._skip_depth = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIPPED:
            self._skip_depth += 1
        elif tag == "title" and not self._skip_depth:
            self._in_title = True

    def handle_endtag(self, tag):
        if tag in self.SKIPPED:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title_parts.append(data)
        elif not self._skip_depth:
            self.text_parts.append(data)


def extract_text(html: str) -> Page:
    """Pull the <title> and the visible text out of an HTML document."""
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    # split/join collapses the newlines and indentation left over from markup.
    title = " ".join(" ".join(parser.title_parts).split())
    text = " ".join(" ".join(parser.text_parts).split())
    return Page(title=title, text=text)


def fetch_page(url: str, timeout: float = 10.0) -> Page:
    """Download url and return its title and text. Raises FetchError on failure."""
    if urlsplit(url).scheme not in ("http", "https"):
        raise FetchError("only http(s) URLs can be fetched")

    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            content_type = response.headers.get_content_type()
            charset = response.headers.get_content_charset() or "utf-8"
            body = response.read(MAX_BYTES)
    except (OSError, ValueError) as exc:  # URLError and timeouts are OSErrors
        raise FetchError(str(exc)) from exc

    if content_type not in ("text/html", "application/xhtml+xml", "text/plain"):
        raise FetchError(f"not a text page ({content_type})")

    try:
        text = body.decode(charset, errors="replace")
    except LookupError:  # server sent a charset name Python doesn't know
        text = body.decode("utf-8", errors="replace")

    if content_type == "text/plain":
        return Page(title="", text=" ".join(text.split()))
    return extract_text(text)
