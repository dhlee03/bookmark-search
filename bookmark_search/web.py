"""A one-page web UI on top of http.server, so there is nothing to install.

It is meant for one person on their own machine: it listens on 127.0.0.1
only and has no accounts or sessions.
"""

from __future__ import annotations

import html
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from bookmark_search import db
from bookmark_search.fetch import FetchError, fetch_page
from bookmark_search.search import ENGINES, search
from bookmark_search.search.inverted import InvertedIndex
from bookmark_search.text import HL_END, HL_START

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bookmark Search</title>
<style>
  body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 760px; margin: 2rem auto;
         padding: 0 1rem; color: #1d1d1f; }}
  h1 {{ font-size: 1.4rem; margin-bottom: 1rem; }}
  h1 a {{ color: inherit; text-decoration: none; }}
  h1 small {{ font-size: .85rem; font-weight: 400; color: #6e6e73; margin-left: .4rem; }}
  form.row {{ display: flex; gap: .5rem; margin-bottom: .6rem; }}
  input[type=text], input[type=url], input[type=search] {{ flex: 1; min-width: 0; }}
  input, select, button {{ font: inherit; padding: .4rem .6rem; border: 1px solid #c7c7cc;
                           border-radius: 6px; background: #fff; }}
  button {{ cursor: pointer; background: #f2f2f7; }}
  .tags {{ margin: 1rem 0; font-size: .9rem; }}
  .tag {{ display: inline-block; padding: 0 .5rem; margin: 0 .2rem .3rem 0; border-radius: 999px;
          background: #eef3ff; color: #2a4a9a; text-decoration: none; }}
  .tag.active {{ background: #2a4a9a; color: #fff; }}
  .status {{ color: #6e6e73; font-size: .9rem; margin: 1rem 0 .5rem; }}
  .error {{ color: #b3261e; }}
  ul {{ list-style: none; padding: 0; }}
  li {{ padding: .7rem 0; border-top: 1px solid #e5e5ea; }}
  li a.title {{ font-weight: 600; color: #1a3fb0; text-decoration: none; }}
  .url {{ color: #6e6e73; font-size: .85rem; word-break: break-all; }}
  .snippet {{ font-size: .92rem; margin: .2rem 0; }}
  mark {{ background: #fff1a8; padding: 0 .1rem; }}
  li form {{ display: inline; }}
  li button {{ font-size: .75rem; padding: .1rem .4rem; color: #b3261e; float: right; }}
</style>
</head>
<body>
<h1><a href="/">Bookmark Search</a> <small>search your saved pages</small></h1>

<form class="row" method="get" action="/">
  <input type="search" name="q" value="{query}" placeholder="Search titles and page text" autofocus>
  <select name="engine" title="Search engine">{engine_options}</select>
  {tag_field}
  <button>Search</button>
</form>

<form class="row" method="post" action="/add">
  <input type="url" name="url" placeholder="https://..." required>
  <input type="text" name="tags" placeholder="tags, comma separated">
  <button>Save link</button>
</form>

<div class="tags">{tag_links}</div>
<div class="status">{status}</div>
<ul>{items}</ul>
</body>
</html>
"""


class BookmarkSearchServer(ThreadingHTTPServer):
    """Carries the bits of state the request handlers share."""

    def __init__(self, address, db_path):
        super().__init__(address, Handler)
        self.db_path = db_path
        # The hand-written index lives in memory, so the server keeps one
        # copy warm and updates it as bookmarks come and go. Requests run on
        # separate threads, hence the lock.
        self.index_lock = threading.Lock()
        conn = db.connect(db_path)
        self.index = InvertedIndex.build(conn)
        conn.close()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path != "/":
            self.send_error(404)
            return
        params = parse_qs(url.query)
        self._render_home(
            query=params.get("q", [""])[0].strip(),
            engine=params.get("engine", ["fts"])[0],
            tag=params.get("tag", [""])[0].strip(),
            error=params.get("error", [""])[0],
        )

    def do_POST(self):
        if not self._same_origin():
            self.send_error(403, "cross-site request refused")
            return
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode("utf-8", errors="replace"))

        if self.path == "/add":
            self._add(form.get("url", [""])[0].strip(), form.get("tags", [""])[0])
        elif self.path == "/delete":
            self._delete(form.get("id", [""])[0])
        else:
            self.send_error(404)

    def _same_origin(self) -> bool:
        # Without this, any website open in the same browser could post a
        # hidden form to localhost and add or delete bookmarks. Browsers send
        # Origin on cross-site POSTs, so it only has to match our own host.
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return urlsplit(origin).netloc == self.headers.get("Host")

    def _add(self, url: str, raw_tags: str):
        if not url.startswith(("http://", "https://")):
            self._redirect(error="Please enter a full http(s) URL.")
            return
        error = ""
        title, content = url, ""
        try:
            page = fetch_page(url)
            title, content = page.title or url, page.text
        except FetchError as exc:
            error = f"Saved the link, but the page could not be fetched: {exc}"

        conn = db.connect(self.server.db_path, create=False)
        try:
            bookmark_id = db.add_bookmark(conn, url, title, content, db.parse_tags(raw_tags))
            # Index what was actually stored; for a re-saved link that can be
            # the text from an earlier, successful fetch.
            saved = db.get_bookmark(conn, bookmark_id)
        finally:
            conn.close()
        with self.server.index_lock:
            self.server.index.add(bookmark_id, saved["title"], saved["content"])
        self._redirect(error=error)

    def _delete(self, raw_id: str):
        if raw_id.isdigit():
            conn = db.connect(self.server.db_path, create=False)
            try:
                db.delete_bookmark(conn, int(raw_id))
            finally:
                conn.close()
            with self.server.index_lock:
                self.server.index.remove(int(raw_id))
        self._redirect()

    def _render_home(self, query: str, engine: str, tag: str, error: str):
        if engine not in ENGINES:
            engine = "fts"
        conn = db.connect(self.server.db_path, create=False)
        try:
            if query:
                started = time.perf_counter()
                with self.server.index_lock:
                    results = search(
                        engine, conn, query, limit=30, tag=tag or None, index=self.server.index
                    )
                elapsed_ms = (time.perf_counter() - started) * 1000
                entries = [(r.id, r.title, r.url, r.snippet) for r in results]
                status = f"{len(entries)} result(s) in {elapsed_ms:.1f} ms using {engine}"
            else:
                rows = db.list_bookmarks(conn, tag=tag or None, limit=50)
                entries = [(row["id"], row["title"], row["url"], "") for row in rows]
                status = f"{db.count_bookmarks(conn):,} bookmarks saved"
                if tag:
                    status += f", showing tag '{tag}'"
            tags = db.tags_for(conn, [entry[0] for entry in entries])
            all_tags = db.tag_counts(conn)
        finally:
            conn.close()

        esc = html.escape
        if error:
            status = f'<span class="error">{esc(error)}</span><br>' + esc(status)
        else:
            status = esc(status)

        body = PAGE.format(
            query=esc(query),
            engine_options="".join(
                f'<option{" selected" if name == engine else ""}>{name}</option>'
                for name in ENGINES
            ),
            tag_field=f'<input type="hidden" name="tag" value="{esc(tag)}">' if tag else "",
            tag_links=self._tag_links(all_tags, active=tag, query=query, engine=engine),
            status=status,
            items="".join(
                self._item(bookmark_id, title, url, snippet, tags[bookmark_id])
                for bookmark_id, title, url, snippet in entries
            ),
        )
        self._send_html(body)

    @staticmethod
    def _tag_links(all_tags, active: str, query: str, engine: str) -> str:
        links = []
        for row in all_tags:
            name = row["name"]
            # Clicking the active tag again clears the filter.
            params = {"q": query, "engine": engine}
            if name != active:
                params["tag"] = name
            css = "tag active" if name == active else "tag"
            links.append(
                f'<a class="{css}" href="/?{html.escape(urlencode(params))}">'
                f'{html.escape(name)} {row["n"]}</a>'
            )
        return "".join(links)

    @staticmethod
    def _item(bookmark_id, title, url, snippet, tags) -> str:
        esc = html.escape
        # Escape first, then turn the highlight markers into <mark>. Doing it
        # the other way round would escape our own tags.
        snippet_html = esc(snippet).replace(HL_START, "<mark>").replace(HL_END, "</mark>")
        tag_html = "".join(f'<span class="tag">{esc(t)}</span>' for t in tags)
        return (
            "<li>"
            f'<form method="post" action="/delete"><input type="hidden" name="id" value="{bookmark_id}">'
            '<button title="Delete">delete</button></form>'
            f'<a class="title" href="{esc(url)}" rel="noopener noreferrer">{esc(title)}</a>'
            f'<div class="url">{esc(url)}</div>'
            + (f'<div class="snippet">{snippet_html}</div>' if snippet else "")
            + tag_html
            + "</li>"
        )

    def _redirect(self, error: str = ""):
        # Redirect after every POST so a page refresh doesn't resubmit the form.
        self.send_response(303)
        self.send_header("Location", "/?" + urlencode({"error": error}) if error else "/")
        self.end_headers()

    def _send_html(self, body: str):
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        pass  # the default per-request logging is just noise for a personal tool


def serve(db_path, port: int = 8000) -> None:
    server = BookmarkSearchServer(("127.0.0.1", port), db_path)
    print(f"bookmark-search is running at http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
