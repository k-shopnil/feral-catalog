"""Featured people (actor pages): pick the catalog's top actors and publish their profiles (ctgmovies-tv
docs/ACTOR_PAGES_PLAN.md).

Selection is driven by our own catalog, not TMDB's global "popular" list, so Hindi / Tamil / Telugu / Bangla
stars rank by what the household can actually watch: a person scores by lead billing in titles we have, each title
weighted against titles of its own language (see lead_scores). Featured = at least MIN_LEADS top-3 billings, best
MAX_PEOPLE by score (no gender quota: owner decision 2026-12-04, a quota dropped major stars).

Per person, one TMDB call (details + combined credits + external ids) and the free Wikidata / Wikipedia APIs
(nationality, affiliations, a short lead-paragraph bio). Everything is cached in state.db (`person_info`) and
refetched only after PERSON_TTL, so a normal run makes no calls. Unknown fields stay null: never guessed.
"""
from __future__ import annotations

import bisect
import json
import logging
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from urllib.parse import quote

import httpx

from .tmdb import Tmdb

log = logging.getLogger("people")

MIN_LEADS = 4            # lead roles (top-3 billing) in catalog titles
MAX_PEOPLE = 500
BILLING_WEIGHT = (1.0, 0.5, 0.0)   # 1st, 2nd, 3rd billed
CANDIDATES = 560         # a little over MAX_PEOPLE: people whose TMDB lookup fails or have no catalog titles drop out
PERSON_TTL = 30 * 86400
WIKI_SCHEMA = 2          # 2 = industry/type-filtered Wikidata affiliations + explicit SPARQL grouping
TV_MIN_EPISODES = 3      # a TV credit counts only for a real role, not a guest spot
WIKI_UA = "feral-catalog/1.0 (https://github.com/k-shopnil/feral-catalog)"
UPCOMING_MAX_ORDER = 10  # an upcoming film counts only when they are billed in its top cast
_SELF = re.compile(r"^\s*(self|himself|herself|themselves)\b|archive footage", re.I)

# Wikidata properties
P_CITIZENSHIP = "P27"
P_END_TIME = "P582"
# Affiliations: companies the person founded (P112 on the company), owns (P127) or lists as owned (P1830), when
# the company is in film / entertainment (P452 industry) or is a (film) production company (P31). Ids checked
# against Wikidata labels on 2026-12-04.
SPARQL = "https://query.wikidata.org/sparql"
AFFILIATION_INDUSTRIES = ("Q1415395", "Q173799", "Q11424")   # film industry, entertainment, film
AFFILIATION_TYPES = ("Q1762059", "Q11396960")                # film production company, production company


# ---------------------------------------------------------------- selection

def lead_scores(titles: dict[str, dict]) -> tuple[dict[int, float], dict[int, int]]:
    """Star score of everyone billed in the top 3 of a published title.

    Only lead billing scores (1st 1.0, 2nd 0.5): supporting actors who appear in hundreds of films would
    otherwise outrank the stars. Each title weighs its vote-count percentile *within its original language*, so a
    Telugu blockbuster counts like a Hollywood one (TMDB has far fewer votes for Indian films). `leads` counts
    top-3 billings and gates who qualifies (MIN_LEADS)."""
    by_lang: dict[str | None, list[int]] = defaultdict(list)
    for t in titles.values():
        by_lang[t.get("original_language")].append(t.get("tmdb_votes") or 0)
    for votes in by_lang.values():
        votes.sort()
    score: dict[int, float] = defaultdict(float)
    leads: dict[int, int] = defaultdict(int)
    for t in titles.values():
        votes = by_lang[t.get("original_language")]
        weight = bisect.bisect_right(votes, t.get("tmdb_votes") or 0) / len(votes)
        for pos, c in enumerate((t.get("cast") or [])[:3]):
            pid = c.get("id")
            if not pid:
                continue
            leads[pid] += 1
            score[pid] += weight * BILLING_WEIGHT[pos]
    return score, leads


def candidates(titles: dict[str, dict]) -> list[int]:
    score, leads = lead_scores(titles)
    pool = [pid for pid, n in leads.items() if n >= MIN_LEADS]
    pool.sort(key=lambda pid: (-score[pid], pid))
    return pool[:CANDIDATES]


# ---------------------------------------------------------------- TMDB

def trim_person(d: dict, today: str | None = None) -> dict:
    """Keep what the app shows: profile fields, acting credits (as catalog ids) and the next unreleased film."""
    today = today or date.today().isoformat()
    credits = []
    upcoming = None
    for c in (d.get("combined_credits") or {}).get("cast", []):
        mt = c.get("media_type")
        if mt not in ("movie", "tv"):
            continue
        if _SELF.search(c.get("character") or ""):
            continue  # appearances as themselves / archive footage are not their films
        if mt == "tv" and (c.get("episode_count") or 0) < TV_MIN_EPISODES:
            continue
        credits.append(("m" if mt == "movie" else "t") + str(c["id"]))
        rel = c.get("release_date") or ""
        if (mt == "movie" and rel > today and (c.get("order") is None or c["order"] <= UPCOMING_MAX_ORDER)
                and (upcoming is None or rel < upcoming["release_date"])):
            upcoming = {"tmdb_id": c["id"], "name": c.get("title") or c.get("original_title"),
                        "release_date": rel, "year": int(rel[:4])}
    ext = d.get("external_ids") or {}
    return {
        "tmdb_id": d["id"],
        "name": d.get("name"),
        "gender": d.get("gender") or 0,
        "birthday": d.get("birthday") or None,
        "deathday": d.get("deathday") or None,
        "place_of_birth": d.get("place_of_birth") or None,
        "known_for": d.get("known_for_department") or None,
        "profile_path": d.get("profile_path"),
        "popularity": round(d.get("popularity") or 0, 3),
        "tmdb_bio": (d.get("biography") or "").strip()[:2000] or None,
        "imdb_id": ext.get("imdb_id") or d.get("imdb_id"),
        "wikidata_id": ext.get("wikidata_id"),
        "credits": list(dict.fromkeys(credits)),
        "upcoming": upcoming,
    }


def fetch_person(tmdb: Tmdb, pid: int) -> dict | None:
    d = tmdb.get(f"/person/{pid}", {"append_to_response": "combined_credits,external_ids", "language": "en-US"},
                 cache=False)
    return trim_person(d) if d else None


# ---------------------------------------------------------------- Wikidata / Wikipedia

def _claim_ids(entity: dict, prop: str, current_only: bool = False) -> list[str]:
    out = []
    for cl in (entity.get("claims") or {}).get(prop, []):
        if cl.get("rank") == "deprecated":
            continue
        if current_only and (cl.get("qualifiers") or {}).get(P_END_TIME):
            continue
        val = ((cl.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}
        if isinstance(val, dict) and val.get("id"):
            out.append(val["id"])
    return list(dict.fromkeys(out))


def _wd_get(http: httpx.Client, ids: list[str], props: str) -> dict:
    r = _get(http, "https://www.wikidata.org/w/api.php", {
        "action": "wbgetentities", "ids": "|".join(ids), "props": props, "languages": "en",
        "sitefilter": "enwiki", "format": "json"})
    return r.json().get("entities") or {}


def wikidata_facts(http: httpx.Client, qids: list[str]) -> dict[str, dict]:
    """{qid: {"nationality": [...], "affiliations": [...], "wiki_title": str|None}} for people's Wikidata items."""
    people: dict[str, dict] = {}
    for i in range(0, len(qids), 50):
        for qid, ent in _wd_get(http, qids[i:i + 50], "claims|sitelinks").items():
            if "missing" in ent:
                continue
            people[qid] = {
                "nationality": _claim_ids(ent, P_CITIZENSHIP, current_only=True),
                "wiki_title": ((ent.get("sitelinks") or {}).get("enwiki") or {}).get("title"),
            }
    labels: dict[str, str] = {}
    refs = sorted({q for p in people.values() for q in p["nationality"]})
    for i in range(0, len(refs), 50):
        for qid, ent in _wd_get(http, refs[i:i + 50], "labels").items():
            lab = ((ent.get("labels") or {}).get("en") or {}).get("value")
            if lab:
                labels[qid] = lab
    affiliations = wikidata_affiliations(http, list(people))
    for qid, p in people.items():
        p["nationality"] = [labels[q] for q in p["nationality"] if q in labels] or None
        p["affiliations"] = affiliations.get(qid) or None
    return people


def wikidata_affiliations(http: httpx.Client, qids: list[str]) -> dict[str, list[str]]:
    """{person qid: [company labels]} (at most 3 each) from the Wikidata Query Service."""
    out: dict[str, list[str]] = defaultdict(list)
    for i in range(0, len(qids), 50):
        values = " ".join(f"wd:{q}" for q in qids[i:i + 50])
        query = f"""SELECT ?p ?co ?coLabel WHERE {{
  VALUES ?p {{ {values} }}
  {{ ?co wdt:P112 ?p }} UNION {{ ?co wdt:P127 ?p }} UNION {{ ?p wdt:P1830 ?co }}
  {{
    {{ ?co wdt:P452 ?ind . VALUES ?ind {{ {" ".join("wd:" + q for q in AFFILIATION_INDUSTRIES)} }} }}
    UNION
    {{ ?co wdt:P31 ?type . VALUES ?type {{ {" ".join("wd:" + q for q in AFFILIATION_TYPES)} }} }}
  }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en". }}
}}"""
        r = _get(http, SPARQL, {"query": query}, accept="application/sparql-results+json")
        for b in r.json()["results"]["bindings"]:
            pid = b["p"]["value"].rsplit("/", 1)[1]
            label = b.get("coLabel", {}).get("value")
            if label and not re.fullmatch(r"Q\d+", label) and label not in out[pid] and len(out[pid]) < 3:
                out[pid].append(label)
    return out


def _get(http: httpx.Client, url: str, params: dict | None = None, accept: str | None = None) -> httpx.Response:
    """GET with retries on throttling / server errors. 2xx and 404 return; anything else raises."""
    for attempt in range(4):
        r = http.get(url, params=params, headers={"Accept": accept} if accept else None)
        if r.status_code < 300 or r.status_code == 404:
            return r
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(min(float(r.headers.get("Retry-After") or 0) or 2 ** attempt, 30))
            continue
        break
    r.raise_for_status()
    raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)


def wikipedia_summary(http: httpx.Client, title: str) -> dict | None:
    """Lead paragraph of the English Wikipedia article; None when there is none (missing, disambiguation).
    Raises on errors (throttling that outlasts the retries), so the caller can retry on a later run."""
    r = _get(http, "https://en.wikipedia.org/api/rest_v1/page/summary/" + quote(title.replace(" ", "_"), safe=""))
    if r.status_code == 404:
        return None
    d = r.json()
    if d.get("type") != "standard" or not d.get("extract"):
        return None
    return {"extract": d["extract"].strip()[:1200],
            "url": ((d.get("content_urls") or {}).get("desktop") or {}).get("page")}


def fetch_wiki(records: list[dict]) -> None:
    """Fill records' `wiki` field in place ({} when nothing was found, so the attempt is cached too).
    A record whose lookup failed gets no `wiki` (Wikidata down) or `_wiki_retry` (its Wikipedia call failed)."""
    todo = [r for r in records if r.get("wikidata_id")]
    for r in records:
        if not r.get("wikidata_id"):
            r["wiki"] = {}
    if not todo:
        return
    with httpx.Client(headers={"User-Agent": WIKI_UA}, timeout=httpx.Timeout(60.0, connect=10.0)) as http:
        try:
            facts = wikidata_facts(http, [r["wikidata_id"] for r in todo])
        except Exception as e:  # noqa: BLE001 - Wikidata down: keep TMDB data, retry next run (wiki stays unset)
            log.warning("wikidata failed: %s", e)
            return

        def job(r):
            f = facts.get(r["wikidata_id"]) or {}
            prev_wiki = r.get("wiki") if isinstance(r.get("wiki"), dict) else {}
            if prev_wiki.get("bio"):
                return r, f, {"extract": prev_wiki["bio"], "url": prev_wiki.get("url")}, False
            summary, failed = None, False
            if f.get("wiki_title"):
                try:
                    summary = wikipedia_summary(http, f["wiki_title"])
                except Exception as e:  # noqa: BLE001 - TMDB's bio for now; retried next run
                    log.debug("wikipedia %s failed: %s", f["wiki_title"], e)
                    failed = True
            return r, f, summary, failed

        failures = 0
        with ThreadPoolExecutor(max_workers=2) as pool:
            for r, f, summary, failed in pool.map(job, todo):
                r["wiki"] = {"nationality": f.get("nationality"), "affiliations": f.get("affiliations"),
                             "bio": (summary or {}).get("extract"), "url": (summary or {}).get("url")}
                if failed:
                    r["_wiki_retry"] = True
                    failures += 1
        if failures:
            log.warning("wikipedia: %d of %d lookups failed; retried next run", failures, len(todo))


# ---------------------------------------------------------------- build

def refresh(conn, tmdb: Tmdb | None, ids: list[int], workers: int = 8) -> dict[int, dict]:
    """Cached person records for `ids`, fetching missing or stale ones when `tmdb` is given.

    TMDB data is refetched after PERSON_TTL. Wikidata / Wikipedia facts are fetched with it; a record whose wiki
    lookup failed is saved with `wiki_retry` and only the wiki part is retried on the next run."""
    now = int(time.time())
    cached = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = f"SELECT tmdb_id,data,fetched_at FROM person_info WHERE tmdb_id IN ({','.join('?' * len(chunk))})"
        for row in conn.execute(q, chunk):
            cached[row["tmdb_id"]] = (json.loads(row["data"]), row["fetched_at"])
    if tmdb is None:
        return {pid: rec for pid, (rec, _) in cached.items()}
    stale = [pid for pid in ids if pid not in cached or now - cached[pid][1] > PERSON_TTL]
    retry = [
        cached[pid][0] for pid in ids
        if pid in cached and pid not in stale
        and (cached[pid][0].get("wiki_retry") or cached[pid][0].get("wiki_schema", 1) < WIKI_SCHEMA)
    ]
    if not stale and not retry:
        return {pid: rec for pid, (rec, _) in cached.items()}
    log.info("people: %d to fetch, %d wiki retries, of %d", len(stale), len(retry), len(ids))

    def job(pid):
        try:
            return pid, fetch_person(tmdb, pid)
        except Exception as e:  # noqa: BLE001 - one failed person keeps its cached copy
            log.warning("person %s failed: %s", pid, e)
            return pid, None

    fresh = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for pid, rec in pool.map(job, stale):
            if rec is not None:
                fresh.append(rec)
    todo = fresh + retry
    for rec in todo:
        rec.pop("wiki_retry", None)
        rec.pop("_wiki_retry", None)
    fetch_wiki(todo)
    fresh_ids = {rec["tmdb_id"] for rec in fresh}
    for rec in todo:
        pid = rec["tmdb_id"]
        old_wiki = cached[pid][0].get("wiki") if pid in cached else None
        if "wiki" not in rec:            # Wikidata / SPARQL failed for the whole batch
            rec["wiki"] = old_wiki
            rec["wiki_retry"] = True
        elif rec.pop("_wiki_retry", False):  # this person's Wikipedia call failed
            if old_wiki and old_wiki.get("bio"):
                rec["wiki"]["bio"], rec["wiki"]["url"] = old_wiki["bio"], old_wiki.get("url")
            rec["wiki_retry"] = True
        else:
            rec["wiki_schema"] = WIKI_SCHEMA
        at = now if pid in fresh_ids else cached[pid][1]
        conn.execute(
            "INSERT INTO person_info(tmdb_id,data,fetched_at) VALUES(?,?,?) "
            "ON CONFLICT(tmdb_id) DO UPDATE SET data=excluded.data, fetched_at=excluded.fetched_at",
            (pid, json.dumps(rec), at),
        )
        cached[pid] = (rec, at)
    conn.commit()
    return {pid: rec for pid, (rec, _) in cached.items()}


def published_person(rec: dict, rank: int, titles: dict[str, dict], billed: list[str] | None = None) -> dict:
    wiki = rec.get("wiki") or {}
    upcoming = rec.get("upcoming")
    if upcoming and upcoming["release_date"] <= date.today().isoformat():
        upcoming = None  # released since the record was cached
    bio, source = (wiki.get("bio"), "wikipedia") if wiki.get("bio") else (rec.get("tmdb_bio"), "tmdb" if rec.get("tmdb_bio") else None)
    return {
        "id": f"p{rec['tmdb_id']}",
        "tmdb_id": rec["tmdb_id"],
        "name": rec["name"],
        "rank": rank,
        "gender": rec.get("gender") or 0,
        "birthday": rec.get("birthday"),
        "deathday": rec.get("deathday"),
        "place_of_birth": rec.get("place_of_birth"),
        "nationality": wiki.get("nationality"),
        "affiliations": wiki.get("affiliations"),
        "bio": bio,
        "bio_source": source,
        "wiki_url": wiki.get("url"),
        "profile_path": rec.get("profile_path"),
        "popularity": rec.get("popularity"),
        "upcoming": {"tmdb_id": upcoming["tmdb_id"], "name": upcoming["name"], "year": upcoming["year"]} if upcoming else None,
        # TMDB's full filmography plus any catalog title that bills them (TMDB credits can lag a title's cast)
        "title_ids": [tid for tid in dict.fromkeys(rec.get("credits", []) + (billed or [])) if tid in titles],
    }


def build_people(conn, tmdb: Tmdb | None, titles: dict[str, dict]) -> dict[str, dict]:
    """Published person entities keyed by id ("p<tmdb id>"). With tmdb=None only cached records are used."""
    ranked = candidates(titles)
    if not ranked:
        return {}
    recs = refresh(conn, tmdb, ranked)
    ranked = [pid for pid in ranked if pid in recs]
    billed: dict[int, list[str]] = defaultdict(list)
    for tid, t in titles.items():
        for c in t.get("cast") or []:
            billed[c.get("id")].append(tid)
    out = {}
    for pid in ranked:
        p = published_person(recs[pid], len(out) + 1, titles, billed.get(pid))
        if p["title_ids"]:
            out[p["id"]] = p
            if len(out) == MAX_PEOPLE:
                break
    return out
