"""Two films with the same name and year are separate titles; dubs stay with their film."""
import json
import sqlite3

import pytest

from catalog.db import SCHEMA
from catalog.match import split_same_name_films

EN = {"id": 1, "name": "Leo", "year": 2023, "lang": "en", "score": 0.97}
TA = {"id": 2, "name": "Leo", "year": 2023, "lang": "ta", "score": 0.96}


def _db(files, cands, title="Leo", year=2023, status="auto_low"):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    key = f"m|{title.lower()}|{year}"
    conn.execute(
        "INSERT INTO work(key,kind,title,year,status,tmdb_id,candidates,tags) VALUES (?,'movie',?,?,?,?,?,'[]')",
        (key, title, year, status, cands[0]["id"], json.dumps(cands)))
    for path, langs in files.items():
        conn.execute(
            "INSERT INTO file(path,url,dir_path,root,name,ext,role,first_seen_at,last_seen_at,kind,work_key,parse_json) "
            "VALUES (?,?,'','',?,'mkv','video',1,1,'movie',?,?)", (path, path, path, key, json.dumps({"languages": langs})))
    return conn


def _film_of(conn):
    return {r[0]: r[1] for r in conn.execute("SELECT f.path, w.tmdb_id FROM file f JOIN work w ON w.key=f.work_key")}


@pytest.mark.parametrize("path,langs,film", [
    ("Leo Tamil.mkv", ["ta"], 2),
    ("Leo Hindi Tamil.mkv", ["hi", "ta"], 2),       # multi-audio: Hindi is the dub, Tamil the original
    ("Leo.mkv", ["en"], 1),
    ("Leo English Tamil.mkv", ["en", "ta"], 1),     # carries the matched film's own language
    ("Leo Hindi.mkv", ["hi"], 1),                   # no Hindi film called Leo: a dub
    ("Leo Tamil Dubbed.mkv", ["ta"], 1),
    ("Leo unknown.mkv", [], 1),
    ("disk11/Tamil Movies/Collection/Leo (2023)/Leo.mkv", [], 2),   # only the folder names the language
    ("disk6/New English Movies/Leo (2023)/Leo.mkv", [], 1),
    ("disk4/South Indian Movies/Leo (2023)/Leo.mkv", [], 1),
    ("Hindi Dubbed pack/Leo (2023) Tamil/Leo Tamil.mkv", ["ta"], 2),  # another film's folder says "Dubbed"
])
def test_file_goes_to_the_film_in_its_language(path, langs, film):
    conn = _db({path: langs}, [EN, TA])
    split_same_name_films(conn)
    assert _film_of(conn) == {path: film}


@pytest.mark.parametrize("other", [
    TA | {"name": "Leo Returns"}, TA | {"year": 2020}, TA | {"year": None},
])
def test_only_an_exact_name_near_the_year_splits(other):
    conn = _db({"Leo Tamil.mkv": ["ta"]}, [EN, other])
    assert split_same_name_films(conn) == 0


def test_hindi_english_copy_of_a_third_language_film_stays():
    conn = _db({"Hope Hindi English.mkv": ["hi", "en"]}, [
        {"id": 5, "name": "Hope", "year": 2026, "lang": "ko", "score": 0.95},
        {"id": 6, "name": "Hope", "year": 2026, "lang": "en", "score": 0.82}], title="Hope", year=2026)
    assert split_same_name_films(conn) == 0


def test_cantonese_film_is_not_split_from_a_chinese_file():
    conn = _db({"Three Chinese.mkv": ["zh"]}, [
        EN | {"id": 7, "name": "Three", "lang": "cn"}, TA | {"id": 8, "name": "Three", "lang": "zh"}], title="Three")
    assert split_same_name_films(conn) == 0


def test_override_pins_a_film_with_a_longer_name_and_later_files_join_it():
    cands = [{"id": 228355, "name": "Boss", "year": 2013, "lang": "hi", "score": 0.89},
             {"id": 578354, "name": "Boss: Born to Rule", "year": 2013, "lang": "bn", "score": 0.79}]
    pin = [{"match": "m|boss|2013|bn", "tmdb": {"kind": "movie", "id": 578354}}]
    conn = _db({"hi.mkv": ["hi"], "bn.mkv": ["bn"]}, cands, title="Boss", year=2013, status="auto")
    assert split_same_name_films(conn, pin) == 1
    assert split_same_name_films(conn, pin) == 0  # a second run changes nothing
    conn.execute("INSERT INTO file(path,url,dir_path,root,name,ext,role,first_seen_at,last_seen_at,kind,work_key,parse_json) "
                 "VALUES ('bn2.mkv','','','','bn2.mkv','mkv','video',1,1,'movie','m|boss|2013','{\"languages\": [\"bn\"]}')")
    assert split_same_name_films(conn, pin) == 1
    assert _film_of(conn) == {"hi.mkv": 228355, "bn.mkv": 578354, "bn2.mkv": 578354}
