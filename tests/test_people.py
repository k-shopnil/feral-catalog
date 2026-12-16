"""Featured people: selection, TMDB trimming, published shape and the person_info cache."""
import json
import sqlite3

from catalog import db as cat_db
from catalog import people


def _title(tid, cast_ids, votes=1000):
    return {"id": tid, "tmdb_votes": votes, "cast": [{"id": c, "name": f"P{c}"} for c in cast_ids]}


def test_candidates_need_lead_roles_and_rank_by_weighted_billing():
    titles = {}
    # person 1: lead in 4 popular titles; person 2: lead in 4 obscure ones; person 3: 4th-billed in 10;
    # fillers (1000+) are leads once each
    for i in range(4):
        titles[f"m{i}"] = _title(f"m{i}", [1, 1000 + i, 1100 + i, 3], votes=20000)
        titles[f"m{10 + i}"] = _title(f"m{10 + i}", [2, 1200 + i, 1300 + i, 3], votes=5)
    for i in range(2):
        titles[f"m{20 + i}"] = _title(f"m{20 + i}", [1400 + i, 1500 + i, 1600 + i, 3])
    assert people.candidates(titles) == [1, 2]   # 3 is never billed top-3; fillers lead once


def test_build_people_caps_by_rank_without_gender_quota(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(cat_db.SCHEMA)
    monkeypatch.setattr(people, "fetch_wiki", lambda recs: [r.setdefault("wiki", {}) for r in recs])
    monkeypatch.setattr(people, "MAX_PEOPLE", 2)
    # 100 leads in popular titles, 101 next, 102 least; _FakeTmdb gives 101 gender 1, others gender 2
    titles = {f"m{n}": _title(f"m{n}", [100, 101, 102], votes=1000 + n) for n in range(4)}
    out = people.build_people(conn, _FakeTmdb(), titles)
    assert [(p["id"], p["rank"]) for p in out.values()] == [("p100", 1), ("p101", 2)]


def test_trim_person_filters_guest_and_self_tv_credits_and_finds_upcoming():
    d = {
        "id": 35742, "name": "Shah Rukh Khan", "gender": 2, "birthday": "1965-11-02", "biography": " Bio. ",
        "external_ids": {"wikidata_id": "Q9535", "imdb_id": "nm0451321"},
        "combined_credits": {"cast": [
            {"media_type": "movie", "id": 1, "title": "Old", "release_date": "2001-01-01"},
            {"media_type": "movie", "id": 4, "title": "Doc", "release_date": "2026-12-10", "character": "Himself"},
            {"media_type": "movie", "id": 5, "title": "Cameo", "release_date": "2026-12-11", "order": 25},
            {"media_type": "movie", "id": 6, "title": "Clips", "release_date": "2020-01-01", "character": "Raj (archive footage)"},
            {"media_type": "movie", "id": 2, "title": "King", "release_date": "2026-12-24", "order": 0},
            {"media_type": "movie", "id": 3, "title": "Later", "release_date": "2027-05-01"},
            {"media_type": "tv", "id": 10, "character": "Raju", "episode_count": 12},
            {"media_type": "tv", "id": 11, "character": "Self", "episode_count": 40},
            {"media_type": "tv", "id": 12, "character": "Guest", "episode_count": 1},
        ]},
    }
    t = people.trim_person(d, today="2026-12-04")
    # self / archive appearances dropped; a low-billed upcoming film is a credit but not "the upcoming movie"
    assert t["credits"] == ["m1", "m5", "m2", "m3", "t10"]
    assert t["upcoming"] == {"tmdb_id": 2, "name": "King", "release_date": "2026-12-24", "year": 2026}
    assert t["tmdb_bio"] == "Bio." and t["wikidata_id"] == "Q9535" and t["gender"] == 2


def test_published_person_prefers_wikipedia_and_never_invents_fields():
    titles = {"m1": {}, "m2": {}, "t10": {}}
    rec = {"tmdb_id": 5, "name": "X", "credits": ["m1", "m404"], "tmdb_bio": "tmdb bio",
           "upcoming": {"tmdb_id": 9, "name": "Done", "release_date": "2000-01-01", "year": 2000}, "wiki": {}}
    p = people.published_person(rec, 1, titles, billed=["m2", "m1"])
    assert p["title_ids"] == ["m1", "m2"]                     # union, catalog titles only, no duplicates
    assert (p["bio"], p["bio_source"]) == ("tmdb bio", "tmdb")
    assert p["upcoming"] is None                              # already released
    assert p["nationality"] is None and p["affiliations"] is None
    rec["wiki"] = {"bio": "wiki bio", "nationality": ["India"], "affiliations": None, "url": "u"}
    p = people.published_person(rec, 1, titles)
    assert (p["bio"], p["bio_source"], p["nationality"]) == ("wiki bio", "wikipedia", ["India"])
    rec["wiki"], rec["tmdb_bio"] = {}, None
    assert people.published_person(rec, 1, titles)["bio_source"] is None


class _FakeTmdb:
    def __init__(self):
        self.calls = 0

    def get(self, path, params=None, cache=True, ttl=0):
        self.calls += 1
        pid = int(path.rsplit("/", 1)[1])
        return {"id": pid, "name": f"P{pid}", "gender": 1 if pid % 2 else 2,
                "combined_credits": {"cast": [{"media_type": "movie", "id": n} for n in range(4)]}}


def test_build_people_caches_and_skips_refetch(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(cat_db.SCHEMA)
    wiki_batches = []
    monkeypatch.setattr(people, "fetch_wiki", lambda recs: wiki_batches.append(len(recs)) or [r.setdefault("wiki", {}) for r in recs])
    titles = {f"m{n}": _title(f"m{n}", [100, 101, 102]) for n in range(4)}
    tmdb = _FakeTmdb()
    out = people.build_people(conn, tmdb, titles)
    assert sorted(out) == ["p100", "p101", "p102"]
    assert out["p100"]["title_ids"] == ["m0", "m1", "m2", "m3"] and out["p100"]["rank"] >= 1
    assert tmdb.calls == 3 and wiki_batches == [3]
    # second run: everything is cached, no calls; tmdb=None works from the cache too
    assert people.build_people(conn, tmdb, titles) == out and tmdb.calls == 3
    assert people.build_people(conn, None, titles) == out
    stored = json.loads(conn.execute("SELECT data FROM person_info WHERE tmdb_id=100").fetchone()["data"])
    assert stored["wiki"] == {}


def test_failed_wiki_lookup_retries_only_the_wiki_part(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(cat_db.SCHEMA)
    titles = {f"m{n}": _title(f"m{n}", [100, 101, 102]) for n in range(4)}
    tmdb = _FakeTmdb()
    monkeypatch.setattr(people, "fetch_wiki", lambda recs: None)      # Wikidata down: no wiki set
    people.build_people(conn, tmdb, titles)
    assert tmdb.calls == 3
    seen = []

    def ok(recs):
        seen.append(sorted(r["tmdb_id"] for r in recs))
        for r in recs:
            r["wiki"] = {"bio": "b", "nationality": ["India"], "affiliations": None, "url": None}
    monkeypatch.setattr(people, "fetch_wiki", ok)
    out = people.build_people(conn, tmdb, titles)
    assert tmdb.calls == 3 and seen == [[100, 101, 102]]             # no TMDB refetch, only wiki retried
    assert out["p100"]["bio_source"] == "wikipedia"
    people.build_people(conn, tmdb, titles)
    assert seen == [[100, 101, 102]]                                 # done: nothing retried again


def test_old_wiki_schema_re_fetches_wiki_once_without_tmdb_refetch(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(cat_db.SCHEMA)
    titles = {f"m{n}": _title(f"m{n}", [100, 101, 102]) for n in range(4)}
    tmdb = _FakeTmdb()
    monkeypatch.setattr(
        people, "fetch_wiki",
        lambda recs: [r.update({"wiki": {"bio": "b", "nationality": ["India"], "affiliations": ["Kolkata Knight Riders"], "url": "u"}}) for r in recs],
    )
    people.build_people(conn, tmdb, titles)
    assert tmdb.calls == 3
    # Simulate an older cached record from before WIKI_SCHEMA existed (no wiki_schema key).
    for pid in (100, 101, 102):
        row = json.loads(conn.execute("SELECT data FROM person_info WHERE tmdb_id=?", (pid,)).fetchone()["data"])
        row.pop("wiki_schema", None)
        conn.execute("UPDATE person_info SET data=? WHERE tmdb_id=?", (json.dumps(row), pid))
    conn.commit()

    refreshed = []
    def fix_wiki(recs):
        refreshed.append(sorted(r["tmdb_id"] for r in recs))
        for r in recs:
            r["wiki"] = {"bio": r["wiki"]["bio"], "nationality": ["India"], "affiliations": ["Red Chillies Entertainment"], "url": "u"}

    monkeypatch.setattr(people, "fetch_wiki", fix_wiki)
    out = people.build_people(conn, tmdb, titles)
    assert tmdb.calls == 3                                           # no TMDB calls
    assert refreshed == [[100, 101, 102]]                            # wiki refreshed once
    assert out["p100"]["affiliations"] == ["Red Chillies Entertainment"]
    people.build_people(conn, tmdb, titles)
    assert refreshed == [[100, 101, 102]]                            # schema updated: skipped next run

