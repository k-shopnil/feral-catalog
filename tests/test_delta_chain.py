"""TVs catch up with small deltas: the manifest's delta chain, and no per-day field in title records."""
import hashlib
from datetime import date

from catalog import build, publish


def _delta(site, a, size):
    p = site / "delta" / f"{a}-{a + 1}.ndjson.gz"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)


def test_lists_older_deltas_while_they_stay_under_the_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(publish, "SITE", tmp_path)
    # snapshot at 97 (1000 bytes); deltas 93..104 on disk
    for a in range(92, 104):
        _delta(tmp_path, a, 900 if a == 96 else 50)   # 96-97 is a big "every title changed" delta
    out = publish._listed_deltas(104, 97, 1000)
    # after the snapshot: always; before it: 96-97 (900), 95-96 (950), 94-95 (1000) fit, 93-94 would pass 1000
    assert [(d["from"], d["to"]) for d in out] == [(a, a + 1) for a in range(94, 104)]
    assert out[0]["sha256"] == hashlib.sha256(b"x" * 50).hexdigest() and out[0]["url"] == "delta/94-95.ndjson.gz"


def test_a_missing_delta_ends_the_chain(tmp_path, monkeypatch):
    monkeypatch.setattr(publish, "SITE", tmp_path)
    for a in (90, 91, 93, 94):   # 92-93 pruned
        _delta(tmp_path, a, 10)
    assert [d["to"] for d in publish._listed_deltas(95, 94, 1000)] == [94, 95]


def test_deltas_after_the_snapshot_are_listed_even_past_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(publish, "SITE", tmp_path)
    for a in range(10, 14):
        _delta(tmp_path, a, 500)
    # a fresh install takes snapshot 11 and needs 11-12, 12-13, 13-14 whatever their size; 10-11 would pass the cap
    assert [d["from"] for d in publish._listed_deltas(14, 11, 100)] == [11, 12, 13]


def test_daily_shuffle_orders_rows_but_is_not_in_title_records():
    titles = [{"id": f"m{i}"} for i in range(30)]
    ranked = build._sort(list(titles), [{"field": "daily_shuffle"}])
    today = date.today().toordinal()
    # same order as when the field was stored on each title (md5 of id + day, descending)
    expected = sorted(titles, key=lambda t: -int(hashlib.md5(f"{t['id']}{today}".encode()).hexdigest()[:6], 16))
    assert ranked == expected
    assert all("daily_shuffle" not in t for t in ranked)
    assert build.daily_shuffle("m1", 1) != build.daily_shuffle("m1", 2)


def _file(site, rel, age_s=0):
    import os
    import time
    p = site / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x")
    t = time.time() - age_s
    os.utime(p, (t, t))
    return p


DAY = 24 * 3600


def _manifest(snap_v, deltas):
    return {"snapshot": {"url": f"snapshot/{snap_v}.ndjson.gz"},
            "deltas": [{"url": f"delta/{a}-{a + 1}.ndjson.gz"} for a in deltas]}


def test_prune_keeps_only_what_tvs_can_download(tmp_path, monkeypatch):
    # live layout on 2026-12-18: 22 snapshots (97..285) and deltas both on and off the manifest's chain
    monkeypatch.setattr(publish, "SITE", tmp_path)
    snaps = [97, 98, 107, 109, 119, 264, 266, 272, 281, 285]
    for v in snaps:
        _file(tmp_path, f"snapshot/{v}.ndjson.gz", age_s=3 * DAY)
    for a in range(150, 285):
        _file(tmp_path, f"delta/{a}-{a + 1}.ndjson.gz", age_s=3 * DAY)
    removed = publish._prune(_manifest(285, range(172, 285)))
    left_snaps = sorted(p.name for p in (tmp_path / "snapshot").iterdir())
    left_deltas = sorted(int(p.name.split("-")[0]) for p in (tmp_path / "delta").iterdir())
    # newest two by version, not by name or file time ("97" sorts after "285" as text)
    assert left_snaps == ["281.ndjson.gz", "285.ndjson.gz"]
    assert left_deltas == list(range(172, 285))          # exactly the listed chain
    assert "snapshot/97.ndjson.gz" in removed and "delta/150-151.ndjson.gz" in removed
    assert len(removed) == len(snaps) - 2 + (172 - 150)


def test_prune_never_removes_the_listed_snapshot_or_chain_however_old(tmp_path, monkeypatch):
    monkeypatch.setattr(publish, "SITE", tmp_path)
    _file(tmp_path, "snapshot/10.ndjson.gz", age_s=400 * DAY)
    _file(tmp_path, "snapshot/11.ndjson.gz", age_s=400 * DAY)
    _file(tmp_path, "snapshot/12.ndjson.gz", age_s=400 * DAY)
    for a in (8, 9, 10, 11):
        _file(tmp_path, f"delta/{a}-{a + 1}.ndjson.gz", age_s=400 * DAY)
    # the manifest still points at snapshot 10 (12 is newer on disk) and lists 9..12
    publish._prune(_manifest(10, [9, 10, 11]))
    assert (tmp_path / "snapshot/10.ndjson.gz").exists()
    assert (tmp_path / "snapshot/11.ndjson.gz").exists() and (tmp_path / "snapshot/12.ndjson.gz").exists()
    assert {p.name for p in (tmp_path / "delta").iterdir()} == {f"{a}-{a + 1}.ndjson.gz" for a in (9, 10, 11)}


def test_prune_spares_unlisted_files_from_the_last_day(tmp_path, monkeypatch):
    # a TV that fetched the previous manifest a moment ago may still be downloading what it listed
    monkeypatch.setattr(publish, "SITE", tmp_path)
    for v in (1, 2, 3):
        _file(tmp_path, f"snapshot/{v}.ndjson.gz", age_s=2 * 3600 if v == 1 else 0)
    _file(tmp_path, "delta/0-1.ndjson.gz", age_s=2 * 3600)
    _file(tmp_path, "delta/1-2.ndjson.gz", age_s=2 * DAY)
    assert publish._prune(_manifest(3, [])) == ["delta/1-2.ndjson.gz"]
    assert (tmp_path / "snapshot/1.ndjson.gz").exists() and (tmp_path / "delta/0-1.ndjson.gz").exists()


def test_prune_after_listing_keeps_the_chain_intact(tmp_path, monkeypatch):
    # end to end with the real listing: pruning never breaks what _listed_deltas would list next time
    monkeypatch.setattr(publish, "SITE", tmp_path)
    for a in range(92, 104):
        _delta(tmp_path, a, 900 if a == 96 else 50)
    for d in (tmp_path / "delta").iterdir():
        import os
        os.utime(d, (0, 0))
    _file(tmp_path, "snapshot/97.ndjson.gz", age_s=3 * DAY)
    listed = publish._listed_deltas(104, 97, 1000)
    publish._prune({"snapshot": {"url": "snapshot/97.ndjson.gz"}, "deltas": listed})
    assert publish._listed_deltas(104, 97, 1000) == listed
