"""config/title_tweaks.yaml: locked artwork for one title, and spotlight series that lead the hero."""
import time

from catalog import build as cat_build


def _title(tid, **over):
    return {"id": tid, "kind": "show" if tid.startswith("t") else "movie", "genres": [], "keywords": [], "tags": [],
            "popularity": 1.0, "card_backdrop_path": "/auto.jpg", "backdrop_path": "/auto.jpg", "logo_path": "/auto.png",
            "card_backdrop_textless": False, "last_added_at": int(time.time()) - 86400} | over


def test_shipped_config_is_valid():
    tweaks = cat_build._title_tweaks()
    assert tweaks["m1145110"] == {"backdrop": "/mjiDUz5idO9LrJC40JphKmSqjfF.jpg", "logo": "/vRBIJv1e9IimrT4ttJ8KMvAX2JR.png"}
    assert tweaks["t224377"] == {"spotlight": True}


def test_malformed_entries_are_dropped(monkeypatch):
    monkeypatch.setattr(cat_build, "load_yaml", lambda name, default=None: {
        "m1": "text", "m2": {"logo": 5, "backdrop": " "}, "m3": {"spotlight": "yes"}, "m4": {"logo": "/l.png"}})
    assert cat_build._title_tweaks() == {"m4": {"logo": "/l.png"}}


def test_tweak_changes_only_what_it_names():
    t = _title("m1", tags=["imax"])
    before = dict(t)
    cat_build._apply_tweak(t, {"logo": "/mine.png"})
    assert t == before | {"logo_path": "/mine.png"}
    cat_build._apply_tweak(t, {"backdrop": "/mine.jpg", "spotlight": True})
    assert (t["backdrop_path"], t["card_backdrop_path"], t["card_backdrop_textless"]) == ("/mine.jpg", "/mine.jpg", True)
    assert t["tags"] == ["imax", "spotlight"]


def test_spotlight_leads_hero_only_while_fresh():
    now = int(time.time())
    hero = ["m1", "m2"]
    show = _title("t9", tags=["spotlight"])
    lead = lambda t, scope={}: cat_build._with_spotlight(hero, [t], scope, now)
    assert lead(show) == ["t9", "m1", "m2"]
    assert lead(show, {"kind": "movie"}) == hero                                  # not on the Movies page
    assert lead(show | {"last_added_at": now - 8 * 86400}) == hero                # nothing new this week
    assert lead(show | {"tags": ["cam_only", "spotlight"]}) == hero
    assert lead(show | {"logo_path": None}) == hero
    assert lead(_title("t9")) == hero                                             # not a spotlight title
    assert cat_build._with_spotlight(["m1", "t9"], [show], {}, now) == ["t9", "m1"]
