"""Command line interface. Run `python -m bookmark_search --help` for the commands."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from bookmark_search import __version__, db
from bookmark_search.fetch import FetchError, fetch_page
from bookmark_search.importer import parse_bookmark_file
from bookmark_search.search import ENGINES, search
from bookmark_search.text import HL_END, HL_START, strip_markers


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bookmark-search",
        description="Save links, tag them, and search their titles and page text.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="database file (default: $BOOKMARK_SEARCH_DB or ~/.bookmark-search/bookmarks.db)",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    add = commands.add_parser("add", help="save a link")
    add.add_argument("url")
    add.add_argument("-t", "--title", help="use this title instead of the page's own")
    add.add_argument("--tags", default="", help='comma or space separated, e.g. "python,sqlite"')
    add.add_argument("--no-fetch", action="store_true", help="don't download the page text")
    add.set_defaults(func=cmd_add)

    find = commands.add_parser("search", help="search titles and page text")
    find.add_argument("query", nargs="+")
    find.add_argument("-e", "--engine", choices=ENGINES, default="fts")
    find.add_argument("--tag", help="only search bookmarks with this tag")
    find.add_argument("-n", "--limit", type=int, default=10)
    find.set_defaults(func=cmd_search)

    listing = commands.add_parser("list", help="show recent bookmarks")
    listing.add_argument("--tag")
    listing.add_argument("-n", "--limit", type=int, default=20)
    listing.set_defaults(func=cmd_list)

    tag = commands.add_parser("tag", help="add tags to a bookmark")
    tag.add_argument("id", type=int)
    tag.add_argument("tags", nargs="+")
    tag.set_defaults(func=cmd_tag)

    untag = commands.add_parser("untag", help="remove tags from a bookmark")
    untag.add_argument("id", type=int)
    untag.add_argument("tags", nargs="+")
    untag.set_defaults(func=cmd_untag)

    tags = commands.add_parser("tags", help="list all tags")
    tags.set_defaults(func=cmd_tags)

    remove = commands.add_parser("rm", help="delete a bookmark")
    remove.add_argument("id", type=int)
    remove.set_defaults(func=cmd_rm)

    imp = commands.add_parser("import", help="import a browser's exported bookmarks.html")
    imp.add_argument("file", type=Path)
    imp.add_argument("--fetch", action="store_true", help="also download each page (slow)")
    imp.set_defaults(func=cmd_import)

    serve = commands.add_parser("serve", help="start the local web UI")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=cmd_serve)

    return parser


def cmd_add(conn, args) -> int:
    if not args.url.startswith(("http://", "https://")):
        print("error: the URL must start with http:// or https://", file=sys.stderr)
        return 1

    title, content = args.title or "", ""
    if not args.no_fetch:
        try:
            page = fetch_page(args.url)
            title = title or page.title
            content = page.text
        except FetchError as exc:
            # Still worth saving: the link stays findable by title and tags.
            print(f"warning: could not fetch page ({exc}); saving the link only", file=sys.stderr)

    bookmark_id = db.add_bookmark(
        conn, args.url, title or args.url, content, db.parse_tags(args.tags)
    )
    print(f"saved #{bookmark_id}: {title or args.url} ({len(content):,} chars of text)")
    return 0


def cmd_search(conn, args) -> int:
    query = " ".join(args.query)
    started = time.perf_counter()
    results = search(args.engine, conn, query, limit=args.limit, tag=args.tag)
    elapsed_ms = (time.perf_counter() - started) * 1000

    tags = db.tags_for(conn, [r.id for r in results])
    for result in results:
        _print_bookmark(result.id, result.title, result.url, tags[result.id])
        if result.snippet:
            print("      " + _highlight(result.snippet))

    plural = "" if len(results) == 1 else "s"
    print(f"\n{len(results)} result{plural} in {elapsed_ms:.1f} ms ({args.engine})")
    return 0


def cmd_list(conn, args) -> int:
    rows = db.list_bookmarks(conn, tag=args.tag, limit=args.limit)
    tags = db.tags_for(conn, [row["id"] for row in rows])
    for row in rows:
        _print_bookmark(row["id"], row["title"], row["url"], tags[row["id"]])
    if not rows:
        print("nothing saved yet")
    return 0


def cmd_tag(conn, args) -> int:
    if not db.get_bookmark(conn, args.id):
        return _not_found(args.id)
    db.add_tags(conn, args.id, db.parse_tags(" ".join(args.tags)))
    print(f"#{args.id} tags: {', '.join(db.tags_for(conn, [args.id])[args.id])}")
    return 0


def cmd_untag(conn, args) -> int:
    if not db.get_bookmark(conn, args.id):
        return _not_found(args.id)
    db.remove_tags(conn, args.id, db.parse_tags(" ".join(args.tags)))
    remaining = db.tags_for(conn, [args.id])[args.id]
    print(f"#{args.id} tags: {', '.join(remaining) or '(none)'}")
    return 0


def cmd_tags(conn, args) -> int:
    for row in db.tag_counts(conn):
        print(f"{row['n']:5d}  {row['name']}")
    return 0


def cmd_rm(conn, args) -> int:
    if not db.delete_bookmark(conn, args.id):
        return _not_found(args.id)
    print(f"deleted #{args.id}")
    return 0


def cmd_import(conn, args) -> int:
    html = args.file.read_text(encoding="utf-8", errors="replace")
    entries = parse_bookmark_file(html)
    for number, (url, title, tags) in enumerate(entries, start=1):
        content = ""
        if args.fetch:
            try:
                content = fetch_page(url).text
            except FetchError:
                pass  # dead links are common in old exports; keep the title at least
            print(f"\r{number}/{len(entries)}", end="", file=sys.stderr)
        db.add_bookmark(conn, url, title or url, content, tags)
    if args.fetch:
        print(file=sys.stderr)
    plural = "" if len(entries) == 1 else "s"
    print(f"imported {len(entries)} bookmark{plural}")
    return 0


def cmd_serve(conn, args) -> int:
    from bookmark_search.web import serve  # only needed for this command

    conn.close()  # the server opens its own connection per request
    serve(args.db, port=args.port)
    return 0


def _print_bookmark(bookmark_id, title, url, tags) -> None:
    tag_text = "  [" + ", ".join(tags) + "]" if tags else ""
    print(f"#{bookmark_id:<4} {title}{tag_text}")
    print(f"      {url}")


def _highlight(snippet: str) -> str:
    # Bold the matched words when writing to a terminal, plain text when piped.
    if sys.stdout.isatty():
        return snippet.replace(HL_START, "\033[1m").replace(HL_END, "\033[0m")
    return strip_markers(snippet)


def _not_found(bookmark_id: int) -> int:
    print(f"no bookmark with id {bookmark_id}", file=sys.stderr)
    return 1


def main(argv=None) -> int:
    # Page titles can contain anything. On consoles with a narrow code page
    # (common on Windows) printing them would otherwise crash with an
    # encoding error, so unprintable characters are replaced instead.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    args = build_parser().parse_args(argv)
    args.db = args.db or db.default_db_path()
    conn = db.connect(args.db)
    try:
        return args.func(conn, args)
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
