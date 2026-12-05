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
