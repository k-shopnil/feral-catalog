""""More like this" graph: ranked local neighbours for every published title (ctgmovies-tv next_session_notes #13).

TMDB's own recommendations/similar lists, intersected with our catalog, were the only signal before: new or
non-English titles often got 0-2 matches or off-target ones (Jawan -> random English action films), and franchise
entries were missing (Iron Man 2 without Iron Man). Now every title is scored against candidates gathered from
inverted indexes, all in memory (no graph database: ~20k titles take seconds):

  candidates   same collection, TMDB rec / similar edges both ways, shared directors / writers, shared lead
               cast, shared keywords (idf-weighted; very common keywords skipped), and popular titles of the same
               language and main genre (so titles with junk TMDB lists, like many Indian films, still fill up)
  score        collection >> writer / director / TMDB edges (decaying with their position in TMDB's list) >
               keyword cosine > cast, plus genre overlap, era and quality, then multiplied down across language
               (milder within Indian languages), animation / documentary and movie / show boundaries

Same-collection entries come first in release order (sequels and prequels), the rest by score.
"""
from __future__ import annotations

import math
from collections import defaultdict

LIMIT = 20
COLLECTION_MAX = 8        # franchise entries placed first
SHORTLIST = 80            # candidates fully scored per title (best by the cheap partial score)
KW_MAX_DF = 400           # keywords on more titles than this ("based on novel") don't generate candidates
MIN_SCORE = 1.2           # weaker neighbours are not shown at all

W_COLLECTION = 6.0
W_REC, W_REC_REV = 2.0, 1.2   # TMDB recommendations, x position decay (1.0 at the top of TMDB's list)
W_SIM, W_SIM_REV = 0.8, 0.5   # TMDB "similar" (noisier), same decay
EDGE_DECAY_FLOOR = 0.35
W_DIRECTOR = 1.5          # per shared director, at most 2
W_WRITER = 2.0            # per shared writer / source author, at most 2
W_CAST = 0.8              # per shared top-5 cast member, at most 3
W_KEYWORD = 3.0           # x idf cosine of the keyword sets
W_GENRE = 1.0             # x genre jaccard
W_ERA = 0.4               # x exp(-|year difference| / 12)
W_QUALITY = 0.4           # x (bayes rating - 5) / 5, clipped to [-1, 1]

W_POPULAR = 0.5           # fallback candidate: popular title of the same language and main genre
POPULAR_PER_GENRE = 40
LANG_MISMATCH = 0.5       # different original language ...
LANG_RELATED = 0.8        # ... both Indian languages (Hindi / Tamil / Telugu ... remakes and dubs cross freely)
LANG_MUTUAL_EDGE = 0.85   # ... or TMDB links them in both directions
INDIAN = {"hi", "ta", "te", "ml", "kn", "bn", "mr", "pa", "gu", "ur", "or", "as"}
KIND_MISMATCH = 0.8       # movie <-> show
GENRE_ANIMATION, GENRE_DOCUMENTARY = 16, 99
BOUNDARY_MISMATCH = 0.3   # only one of the two is animation / documentary


def _features(titles: dict[str, dict]) -> dict[str, dict]:
    f = {}
    for tid, t in titles.items():
        f[tid] = {
            "kw": {k.lower() for k in t.get("keywords") or []},
            "dirs": set(t.get("directors") or []),
            "writers": set(t.get("_writers") or []),
            "cast": {c["id"] for c in (t.get("cast") or [])[:5] if c.get("id")},
            "genres": {g["id"] for g in t.get("genres") or []},
            "lang": t.get("original_language"),
            "year": t.get("year"),
            "kind": t.get("kind"),
            "coll": (t.get("collection") or {}).get("id"),
            "bayes": t.get("bayes_rating"),
            "pop": t.get("popularity") or 0,
            "rec": [x for x in t.get("_rec_ids", []) if x in titles and x != tid],
            "sim": [x for x in t.get("_sim_ids", []) if x in titles and x != tid],
        }
    return f


def compute(titles: dict[str, dict]) -> dict[str, list[str]]:
    """{title id: up to LIMIT neighbour ids}. Reads `_rec_ids` / `_sim_ids` (catalog title ids) from each title."""
    hidden = {tid for tid, t in titles.items() if "cam_only" in (t.get("tags") or [])}
    f = _features(titles)
    n = max(len(f), 1)

    kw_post: dict[str, list[str]] = defaultdict(list)
    dir_post: dict[str, list[str]] = defaultdict(list)
    writer_post: dict[str, list[str]] = defaultdict(list)
    popular: dict[tuple, list[str]] = defaultdict(list)
    cast_post: dict[int, list[str]] = defaultdict(list)
    coll_post: dict[int, list[str]] = defaultdict(list)
    rec_rev: dict[str, set[str]] = defaultdict(set)
    sim_rev: dict[str, set[str]] = defaultdict(set)
    for tid, x in f.items():
        for k in x["kw"]:
            kw_post[k].append(tid)
        for d in x["dirs"]:
            dir_post[d].append(tid)
        for w in x["writers"]:
            writer_post[w].append(tid)
        if tid not in hidden:
            for g in x["genres"]:
                popular[(x["lang"], g)].append(tid)
        for c in x["cast"]:
            cast_post[c].append(tid)
        if x["coll"]:
            coll_post[x["coll"]].append(tid)
        for i, o in enumerate(x["rec"]):
            rec_rev[o].add((tid, i))
        for i, o in enumerate(x["sim"]):
            sim_rev[o].add((tid, i))
    for key, tids in popular.items():
        popular[key] = sorted(tids, key=lambda t_: -f[t_]["pop"])[:POPULAR_PER_GENRE]
    rec_rev_ids = {k: {t_ for t_, _ in v} for k, v in rec_rev.items()}
    sim_rev_ids = {k: {t_ for t_, _ in v} for k, v in sim_rev.items()}

    def decay(pos: int) -> float:
        return max(EDGE_DECAY_FLOOR, 1.0 - pos / 20)

    idf2 = {k: math.log(n / len(v)) ** 2 for k, v in kw_post.items()}
    kw_norm = {tid: math.sqrt(sum(idf2[k] for k in x["kw"])) or 1.0 for tid, x in f.items()}

    out: dict[str, list[str]] = {}
    for tid, x in f.items():
        part: dict[str, float] = defaultdict(float)
        kw_dot: dict[str, float] = defaultdict(float)
        for k in x["kw"]:
            post = kw_post[k]
            if len(post) <= KW_MAX_DF:
                for c in post:
                    kw_dot[c] += idf2[k]
        for c, dot in kw_dot.items():
            part[c] += W_KEYWORD * dot / (kw_norm[tid] * kw_norm[c])
        dir_hits: dict[str, int] = defaultdict(int)
        for d in x["dirs"]:
            for c in dir_post[d]:
                dir_hits[c] += 1
        for c, h in dir_hits.items():
            part[c] += W_DIRECTOR * min(h, 2)
        writer_hits: dict[str, int] = defaultdict(int)
        for w in x["writers"]:
            for c in writer_post[w]:
                writer_hits[c] += 1
        for c, h in writer_hits.items():
            part[c] += W_WRITER * min(h, 2)
        # main genre = the first TMDB lists
        main = (titles[tid].get("genres") or [{}])[0].get("id")
        for c in popular.get((x["lang"], main), ()):
            part[c] += W_POPULAR
        cast_hits: dict[str, int] = defaultdict(int)
        for a in x["cast"]:
            for c in cast_post[a]:
                cast_hits[c] += 1
        for c, h in cast_hits.items():
            part[c] += W_CAST * min(h, 3)
        rec, sim = set(x["rec"]), set(x["sim"])
        for i, c in enumerate(x["rec"]):
            part[c] += W_REC * decay(i)
        for c, i in rec_rev.get(tid, ()):
            part[c] += W_REC_REV * decay(i)
        for i, c in enumerate(x["sim"]):
            part[c] += W_SIM * decay(i)
        for c, i in sim_rev.get(tid, ()):
            part[c] += W_SIM_REV * decay(i)
        linked_back = rec_rev_ids.get(tid, set()) | sim_rev_ids.get(tid, set())
        franchise = [c for c in coll_post.get(x["coll"], ()) if c != tid and c not in hidden] if x["coll"] else []
        part.pop(tid, None)
        for c in hidden:
            part.pop(c, None)
        for c in franchise:
            part.pop(c, None)

        scored = []
        for c, base in sorted(part.items(), key=lambda kv: -kv[1])[:SHORTLIST]:
            y = f[c]
            s = base
            if x["genres"] and y["genres"]:
                s += W_GENRE * len(x["genres"] & y["genres"]) / len(x["genres"] | y["genres"])
            if x["year"] and y["year"]:
                s += W_ERA * math.exp(-abs(x["year"] - y["year"]) / 12)
            if y["bayes"] is not None:
                s += W_QUALITY * max(-1.0, min(1.0, (y["bayes"] - 5) / 5))
            if x["lang"] != y["lang"]:
                if (c in rec or c in sim) and c in linked_back:
                    s *= LANG_MUTUAL_EDGE
                elif x["lang"] in INDIAN and y["lang"] in INDIAN:
                    s *= LANG_RELATED
                else:
                    s *= LANG_MISMATCH
            if x["kind"] != y["kind"]:
                s *= KIND_MISMATCH
            for g in (GENRE_ANIMATION, GENRE_DOCUMENTARY):
                if (g in x["genres"]) != (g in y["genres"]):
                    s *= BOUNDARY_MISMATCH
            if s >= MIN_SCORE:
                scored.append((s, c))
        scored.sort(key=lambda sc: (-sc[0], sc[1]))
        franchise.sort(key=lambda c: (f[c]["year"] is None, f[c]["year"] or 0, c))
        out[tid] = (franchise[:COLLECTION_MAX] + [c for _, c in scored])[:LIMIT]
    return out
