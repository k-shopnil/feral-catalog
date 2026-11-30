"""An explicit tmdb override brings an ignored work back; ignored works without one stay ignored."""
import sqlite3

from catalog import match as match_mod
from catalog.db import SCHEMA


def test_tmdb_override_revives_ignored_work(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO work(key, kind, title, status, tmdb_id, sample_path) VALUES ('s|auto|attack on titan', 'show', 'AoT', 'ignored', 1429, 'x/aot.mkv')")
    conn.execute("INSERT INTO work(key, kind, title, status, tmdb_id, sample_path) VALUES ('s|other/', 'show', 'Other', 'ignored', 5, 'y/o.mkv')")
    conn.execute("INSERT INTO work(key, kind, title, status, tmdb_id, sample_path) VALUES ('s|disk7/AoT/', 'show', 'AoT', 'manual', 1429, 'disk7/AoT/e.mkv')")
    monkeypatch.setattr(match_mod, "load_overrides", lambda: [
        {"match": "s|auto|attack on titan", "tmdb": {"kind": "tv", "id": 1429}},
        {"match": "s|disk7/AoT/", "ignore": True},
    ])
    match_mod.match_works(conn, tmdb=None)
    status = {r["key"]: r["status"] for r in conn.execute("SELECT key, status FROM work")}
    assert status == {"s|auto|attack on titan": "manual", "s|other/": "ignored", "s|disk7/AoT/": "ignored"}
