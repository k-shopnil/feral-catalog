"""Exclusive/On Demand source: the home file server, and dropping its copies once a real server has the episode."""
import importlib.util
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from catalog import build as cat_build
from catalog.autoindex import parse_listing
from catalog.settings import load_sources

spec = importlib.util.spec_from_file_location("ondemand_server", Path(__file__).parent.parent / "scripts/ondemand_server.py")
od = importlib.util.module_from_spec(spec)
spec.loader.exec_module(od)
EP = "Harry.Potter.and.the.Philosophers.Stone.S01E01.1080p.WEB-DL.x264.mkv"


@pytest.fixture
def server(tmp_path):
    sub = tmp_path / "Harry Porter (2026)"
    sub.mkdir()
    old = time.time() - 600
    for p, data in ((sub / EP, bytes(range(256)) * 8192), (tmp_path / "Farzi.S01E01.mkv", b"x"), (sub / "notes.txt", b"x"),
                    (sub / EP.replace("E01", "E02"), b"half")):
        p.write_bytes(data)
        os.utime(p, (old, old))
    os.utime(sub / EP.replace("E01", "E02"))   # changed just now = still copying
    s = od.Server(("127.0.0.1", 0), tmp_path)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}/", s
    s.shutdown()
    s.server_close()


def test_lists_only_finished_episodes(server):
    url, _ = server
    assert [e.name for e in parse_listing(httpx.get(url).text)] == ["Shows"]
    show = parse_listing(httpx.get(url + "Shows/").text)
    assert [(e.name, e.is_dir) for e in show] == [("Harry Potter (2026)", True)]
    eps = parse_listing(httpx.get(url + "Shows/" + show[0].href).text)
    assert [e.name for e in eps] == [EP]
    assert eps[0].size_bytes == 2 * 1024**2 and eps[0].mtime


def test_copy_in_the_show_folder_wins(server):
    url, s = server
    loose = s.folder / EP
    loose.write_bytes(b"loose")
    os.utime(loose, (time.time() - 600,) * 2)
    assert od.episodes(s.folder)[EP].parent.name == "Harry Porter (2026)"


def test_ranges_and_refusals(server):
    url, s = server
    f = url + "Shows/Harry%20Potter%20(2026)/" + EP
    data = bytes(range(256)) * 8192
    assert httpx.get(f).content == data
    r = httpx.get(f, headers={"Range": "bytes=1000-1999"})
    assert (r.status_code, r.content, r.headers["content-range"]) == (206, data[1000:2000], f"bytes 1000-1999/{len(data)}")
    assert httpx.get(f, headers={"Range": f"bytes={len(data) - 5}-"}).content == data[-5:]
    assert httpx.get(f, headers={"Range": "bytes=-7"}).content == data[-7:]
    assert httpx.get(f, headers={"Range": f"bytes={len(data)}-"}).status_code == 416
    assert httpx.head(f).headers["content-length"] == str(len(data))
    for bad in ("Farzi.S01E01.mkv", "..%2FFarzi.S01E01.mkv", "notes.txt", EP.replace("E01", "E02")):
        assert httpx.get(url + "Shows/Harry%20Potter%20(2026)/" + bad).status_code == 404
    s.allowed = od.ipaddress.ip_network("192.168.0.0/24")
    assert httpx.get(f).status_code == 403


def test_fallback_goes_when_a_server_has_the_episode():
    def row(path, e):
        return {"path": path, "wkind": "show", "tmdb_id": 224377, "season": 1, "episode": e}
    ours, theirs = SimpleNamespace(fallback=True), SimpleNamespace(fallback=False)
    rows = [row("od/1", 1), row("od/2", 2), row("ftp/1", 1)]
    src = {"od/1": ours, "od/2": ours, "ftp/1": theirs}
    assert [r["path"] for r in cat_build._drop_replaced_fallbacks(rows, src)] == ["od/2", "ftp/1"]


def test_config():
    last = load_sources()[-1]
    assert (last.id, last.label, last.fallback, last.trusted) == ("ondemand", "Exclusive/On Demand", True, True)
    assert not any(s.fallback or s.trusted for s in load_sources()[:-1])


def test_a_replaced_file_stays_published():
    import dataclasses
    import sqlite3

    from catalog.crawler import Crawler
    from catalog.db import SCHEMA

    def stable_after_change(trusted):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        src = dataclasses.replace(load_sources()[-1], trusted=trusted)
        root = src.roots[0]
        for size in ("1358M", "1359M"):
            page = od.listing([(EP, od._stamp(time.time() - 3 * 3600), size)])
            Crawler(conn, src).apply_listing(root.path, src.base_url, root, 1, parse_listing(page.decode()), False, set())
        r = conn.execute("SELECT stable, parsed, size_human FROM file").fetchone()
        return tuple(r)

    assert stable_after_change(True) == (1, 0, "1359M")
    assert stable_after_change(False) == (0, 0, "1359M")
