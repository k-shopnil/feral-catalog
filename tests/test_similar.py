"""'More like this' graph (catalog/similar.py)."""
from catalog import similar


def _t(tid, year=2015, lang="en", kind="movie", genres=(878,), kw=(), dirs=(), writers=(), cast=(), coll=None,
       rec=(), sim=(), votes=1000, bayes=7.0, tags=()):
    return {"id": tid, "kind": kind, "year": year, "original_language": lang, "genres": [{"id": g} for g in genres],
            "keywords": list(kw), "directors": list(dirs), "_writers": list(writers),
            "cast": [{"id": c} for c in cast], "collection": {"id": coll} if coll else None,
            "_rec_ids": list(rec), "_sim_ids": list(sim), "tmdb_votes": votes, "bayes_rating": bayes,
            "popularity": votes / 10, "tags": list(tags)}


def test_franchise_first_in_release_order_then_score():
    titles = {
        "m2": _t("m2", 2010, coll=1, kw=("armor",), rec=("m9",)),
        "m1": _t("m1", 2008, coll=1),
        "m3": _t("m3", 2013, coll=1),
        "m9": _t("m9", 2012, kw=("armor",)),
    }
    assert similar.compute(titles)["m2"] == ["m1", "m3", "m9"]


def test_shared_writer_beats_a_flat_tmdb_recommendation():
    titles = {
        "phm": _t("phm", 2026, kw=("space", "astronaut"), writers=("Andy Weir",), rec=("other",)),
        "martian": _t("martian", 2015, kw=("space", "astronaut"), writers=("Andy Weir",)),
        "other": _t("other", 2005, kw=("aliens",)),
    }
    assert similar.compute(titles)["phm"][0] == "martian"


def test_language_and_boundaries():
    titles = {
        "hi1": _t("hi1", lang="hi", genres=(28,), kw=("revenge", "heist"), rec=("en1",)),
        "hi2": _t("hi2", lang="hi", genres=(28,), kw=("revenge", "heist")),
        "ta1": _t("ta1", lang="ta", genres=(28,), kw=("revenge", "heist")),
        "en1": _t("en1", lang="en", genres=(28,), kw=("revenge", "heist")),
        "anim": _t("anim", lang="hi", genres=(28, 16), kw=("revenge", "heist")),
        "cam": _t("cam", lang="hi", genres=(28,), kw=("revenge", "heist"), tags=("cam_only",)),
    }
    # unrelated titles so the shared keywords are informative (idf > 0)
    titles.update({f"x{i}": _t(f"x{i}", lang="fr", genres=(35,), kw=(f"k{i}",), year=1970) for i in range(8)})
    out = similar.compute(titles)["hi1"]
    assert out[:2] == ["hi2", "ta1"]             # same language, then a related Indian language
    assert out.index("en1") > out.index("ta1")   # a one-way TMDB link doesn't lift an English title over them
    assert "cam" not in out                      # CAM-only titles are never suggested
    assert "anim" not in out[:3]                 # animation vs live action is pushed down


def test_unrelated_titles_get_no_suggestions():
    titles = {"a": _t("a", genres=(99,), kw=("bees",)), "b": _t("b", lang="ko", genres=(10749,), kw=("love",), year=1960)}
    assert similar.compute(titles) == {"a": [], "b": []}
