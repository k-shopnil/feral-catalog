"""Tests for external subtitle matching in build.py (same dir, Subs/, Subs/<stem>/)."""
import json
import sqlite3

from catalog import build as cat_build


def _make_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE tmdb_title (kind TEXT, tmdb_id INTEGER, data TEXT, fetched_at INTEGER, PRIMARY KEY (kind, tmdb_id));
        CREATE TABLE tmdb_season (tmdb_id INTEGER, season INTEGER, data TEXT, fetched_at INTEGER, PRIMARY KEY (tmdb_id, season));
        CREATE TABLE work (key TEXT PRIMARY KEY, kind TEXT, title TEXT, year INTEGER, langs TEXT, root TEXT, tags TEXT, sample_path TEXT, status TEXT, tmdb_id INTEGER, score REAL, margin REAL, candidates TEXT, attempts INTEGER, last_attempt_at INTEGER, updated_at INTEGER);
        CREATE TABLE file (path TEXT PRIMARY KEY, url TEXT, dir_path TEXT, root TEXT, name TEXT, ext TEXT, role TEXT, size_human TEXT, size_bytes INTEGER, listed_mtime INTEGER, added_at INTEGER, first_seen_at INTEGER, last_seen_at INTEGER, missing_since INTEGER, obs_sig TEXT, obs_at INTEGER, stable INTEGER, parsed INTEGER, parse_json TEXT, kind TEXT, work_key TEXT, season INTEGER, episode INTEGER, episode_end INTEGER);
        """
    )
    return conn


def _add_file(conn, path, dir_path, name, role, work_key, season=None, episode=None, kind="episode"):
    url = f"https://media.example/{path}"
    conn.execute(
        "INSERT INTO file (path, url, dir_path, root, name, ext, role, size_bytes, added_at, first_seen_at, parse_json, kind, work_key, season, episode) "
        "VALUES (?, ?, ?, 'r/', ?, ?, ?, 800000000, 1000, 1000, ?, ?, ?, ?, ?)",
        (path, url, dir_path, name, name.rsplit(".", 1)[-1], role, json.dumps({"resolution": 1080}), kind, work_key, season, episode),
    )


def test_collect_subs_matches_rarbg_per_episode_and_single_movie_subs_dirs():
    conn = _make_db()
    conn.execute(
        "INSERT INTO tmdb_title VALUES ('tv', 1421, ?, 1)",
        (json.dumps({"name": "Modern Family", "genres": [], "runtime_min": 22, "seasons": [{"season_number": 1, "episode_count": 2}]}),),
    )
    conn.execute(
        "INSERT INTO tmdb_season VALUES (1421, 1, ?, 1)",
        (json.dumps({"name": "Season 1", "episodes": [{"episode_number": 1, "name": "Pilot"}, {"episode_number": 2, "name": "Ep 2"}]}),),
    )
    conn.execute(
        "INSERT INTO work VALUES ('w_tv', 'show', 'Modern Family', 2009, '[\"en\"]', 'r/', '[]', 'p', 'auto', 1421, 1.0, 1.0, '[]', 1, 1, 1)"
    )
    sdir = "disk7/Modern Family/S01/"
    e1 = "Modern.Family.S01E01.1080p.BluRay.x265-RARBG"
    e2 = "Modern.Family.S01E02.1080p.BluRay.x265-RARBG"
    _add_file(conn, sdir + e1 + ".mp4", sdir, e1 + ".mp4", "video", "w_tv", 1, 1)
    _add_file(conn, sdir + e2 + ".mp4", sdir, e2 + ".mp4", "video", "w_tv", 1, 2)
    _add_file(conn, f"{sdir}Subs/{e1}/2_English.srt", f"{sdir}Subs/{e1}/", "2_English.srt", "subtitle", "w_tv")
    _add_file(conn, f"{sdir}Subs/{e1}/3_English.srt", f"{sdir}Subs/{e1}/", "3_English.srt", "subtitle", "w_tv")
    _add_file(conn, f"{sdir}Subs/{e2}/English.srt", f"{sdir}Subs/{e2}/", "English.srt", "subtitle", "w_tv")

    conn.execute(
        "INSERT INTO tmdb_title VALUES ('movie', 438631, ?, 1)",
        (json.dumps({"name": "Dune", "genres": [], "runtime_min": 155}),),
    )
    conn.execute(
        "INSERT INTO work VALUES ('w_mv', 'movie', 'Dune', 2021, '[\"en\"]', 'r/', '[]', 'p', 'auto', 438631, 1.0, 1.0, '[]', 1, 1, 1)"
    )
    mdir = "disk8/Dune.2021/"
    _add_file(conn, mdir + "Dune.2021.mp4", mdir, "Dune.2021.mp4", "video", "w_mv", kind="movie")
    _add_file(conn, f"{mdir}Subs/3_English.srt", f"{mdir}Subs/", "3_English.srt", "subtitle", "w_mv", kind="movie")

    cat = cat_build.build(conn, None)
    by_ep = {v["episode_id"]: v["external_subs"] for v in cat["versions"].values() if v["title_id"] == "t1421"}
    assert [s["url"].rsplit("/", 1)[-1] for s in by_ep["t1421:s1e1"]] == ["2_English.srt", "3_English.srt"]
    assert all(s["lang"] == "en" and s["label"] == "English" for s in by_ep["t1421:s1e1"])
    assert [s["url"].rsplit("/", 1)[-1] for s in by_ep["t1421:s1e2"]] == ["English.srt"]
    assert by_ep["t1421:s1e2"][0]["lang"] == "en"

    mv = next(v for v in cat["versions"].values() if v["title_id"] == "m438631")
    assert len(mv["external_subs"]) == 1
    assert mv["external_subs"][0]["lang"] == "en"
