"""A nested show root added to sources.yaml re-queues the files parsed under the outer root once."""
import sqlite3

from catalog.db import get_meta
from catalog.process import reparse_moved_show_files
from catalog.settings import Root, Source


def _src(*roots):
    return Source(id="media", base_url="https://x/", max_concurrency=1, user_agent="t",
                  roots=[Root(path=p, kind="show") for p in roots], exclude=[], prefix="media:")


def _db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);"
        "CREATE TABLE file (path TEXT PRIMARY KEY, parsed INTEGER, kind TEXT, work_key TEXT);"
    )
    return conn


def test_nested_show_root_requeues_only_stale_files():
    outer, nested = "media:disk8/TV/", "media:disk8/TV/Anime/"
    conn = _db()
    conn.executemany("INSERT INTO file VALUES (?,1,'episode',?)", [
        (outer + "Anime/Naruto/e01.mkv", "s|" + outer + "Anime/"),     # whole Anime/ as one show: stale
        (outer + "Anime/AoT/S01/e01.mkv", "s|" + outer + "Anime/"),    # stale
        (outer + "Friends/S01/e01.mkv", "s|" + outer + "Friends/"),   # correct under the outer root
        (nested + "Bleach/e01.mkv", "s|" + nested + "Bleach/"),       # already correct under the nested root
    ])
    assert reparse_moved_show_files(conn, _src(outer, nested)) == 2
    assert {r[0] for r in conn.execute("SELECT path FROM file WHERE parsed=0")} == {
        outer + "Anime/Naruto/e01.mkv", outer + "Anime/AoT/S01/e01.mkv"}
    assert get_meta(conn, "show_roots_sig")
    # unchanged roots: no second pass
    conn.execute("UPDATE file SET parsed=1")
    assert reparse_moved_show_files(conn, _src(outer, nested)) == 0
