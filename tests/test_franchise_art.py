"""rows.json carries the owner's locked franchise artwork (config/franchise_art.yaml)."""
from catalog import build as cat_build
from catalog.settings import load_yaml


def _cat():
    return {"titles": {}, "seasons": {}, "episodes": {}, "versions": {}, "people": {}}


def test_locked_art_is_published_in_rows(monkeypatch):
    art = {"mcu": {"backdrop": "/a.jpg", "logo": "/b.png"}, "golmaal": {"logo": "none"},
           "broken": "x", "empty": {"backdrop": " "}}
    monkeypatch.setattr(cat_build, "load_yaml", lambda name, default=None: art if name == "franchise_art.yaml" else default)
    rows = cat_build.build_rows(_cat())
    assert rows["franchise_art"] == {"mcu": {"backdrop": "/a.jpg", "logo": "/b.png"}, "golmaal": {"logo": "none"}}


def test_art_change_changes_rows_version(monkeypatch):
    art = {"mcu": {"logo": "/b.png"}}
    monkeypatch.setattr(cat_build, "load_yaml", lambda name, default=None: art if name == "franchise_art.yaml" else default)
    v1 = cat_build.build_rows(_cat())["version"]
    art["mcu"]["logo"] = "/c.png"
    assert cat_build.build_rows(_cat())["version"] != v1


def test_shipped_config_is_well_formed():
    art = load_yaml("franchise_art.yaml", {})
    assert len(art) >= 50
    for fid, a in art.items():
        assert set(a) <= {"backdrop", "logo"}, fid
        for v in a.values():
            assert v == "none" or v.startswith("/") or v.startswith("https://"), (fid, v)
            assert not v.endswith(".svg"), (fid, v)


def test_owner_images_are_mirrored_into_the_site(tmp_path):
    from catalog import publish
    src, dest = tmp_path / "cfg", tmp_path / "site" / "franchise-art"
    src.mkdir()
    (src / "dc.jpg").write_bytes(b"jpg")
    (src / "notes.txt").write_text("not an image")
    assert publish._copy_franchise_art(src, dest) == 1
    assert sorted(p.name for p in dest.iterdir()) == ["dc.jpg"]
    (src / "dc.jpg").unlink()
    (src / "mcu.png").write_bytes(b"png")
    publish._copy_franchise_art(src, dest)
    assert sorted(p.name for p in dest.iterdir()) == ["mcu.png"]


def test_shipped_owner_images_are_referenced():
    from catalog.settings import CONFIG, PAGES_BASE_URL
    art = load_yaml("franchise_art.yaml", {})
    urls = {a.get("backdrop") for a in art.values()} | {a.get("logo") for a in art.values()}
    for p in (CONFIG / "franchise_art").glob("*.jpg"):
        assert PAGES_BASE_URL + "franchise-art/" + p.name in urls, p.name
