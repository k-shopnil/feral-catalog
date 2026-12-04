"""Tests for catalog-driven IMAX tagging and the Experience in IMAX row."""
from catalog import build as cat_build


def test_is_imax_rules():
    imax_ids = {687163}
    excluded = {999}

    # Config list (e.g. Project Hail Mary)
    assert cat_build._is_imax("movie", 687163, {"release_date": "2026-03-15", "directors": ["Phil Lord"]},
                              [{"cam": False, "edition": None}], imax_ids, excluded)

    # Excluded ID overrides both config/keyword/edition
    assert not cat_build._is_imax("movie", 999, {"release_date": "2024-01-01", "directors": ["Christopher Nolan"],
                                                 "keywords": ["imax"]}, [{"cam": False, "edition": "IMAX"}],
                                  imax_ids | {999}, excluded)

    # Nolan 2008+ rule
    assert cat_build._is_imax("movie", 123456, {"release_date": "2026-07-17", "directors": ["Christopher Nolan"]},
                              [{"cam": False, "edition": None}], imax_ids, excluded)
    assert not cat_build._is_imax("movie", 1124, {"release_date": "2006-10-19", "directors": ["Christopher Nolan"]},
                                  [{"cam": False, "edition": None}], imax_ids, excluded)

    # Non-CAM IMAX edition vs CAM IMAX edition
    assert cat_build._is_imax("movie", 222, {"release_date": "2022-05-01", "directors": []},
                              [{"cam": False, "edition": "IMAX"}], imax_ids, excluded)
    assert not cat_build._is_imax("movie", 223, {"release_date": "2022-05-01", "directors": []},
                                  [{"cam": True, "edition": "IMAX"}], imax_ids, excluded)

    # TV shows never get the movie IMAX tag automatically even if in list
    assert not cat_build._is_imax("tv", 687163, {"release_date": "2026-03-15", "directors": ["Christopher Nolan"]},
                                  [{"cam": False, "edition": "IMAX"}], imax_ids, excluded)


def test_build_tags_imax_and_populates_row(monkeypatch):
    imax_ids, excluded = cat_build._load_imax_config()
    assert 687163 in imax_ids
    assert cat_build._is_imax("movie", 687163, {"release_date": "2026-03-15", "directors": ["Phil Lord"]}, [], imax_ids, excluded)

    monkeypatch.setattr(cat_build, "load_yaml", lambda name, default=None: (
        {
            "pages": {"home": {"scope": {}, "rows": ["imax"]}},
            "rows": [{"id": "imax", "title": "Experience in IMAX", "where": {"kind": "movie", "tags": {"contains": "imax"}},
                      "order_by": [{"field": "popularity"}], "min_items": 1}],
        } if name == "rows.yaml" else default
    ))

    cat = {
        "titles": {
            "m687163": {"id": "m687163", "kind": "movie", "genres": [], "keywords": [], "tags": ["curated_imdb_top", "imax"],
                        "popularity": 66.0},
            "m1": {"id": "m1", "kind": "movie", "genres": [], "keywords": [], "tags": [], "popularity": 99.0},
        }
    }
    rows = cat_build.build_rows(cat)
    home_rows = rows["pages"]["home"]
    assert len(home_rows) == 1
    assert home_rows[0]["id"] == "imax"
    assert home_rows[0]["title"] == "Experience in IMAX"
    assert home_rows[0]["items"] == ["m687163"]
