"""Telegram channel discovery through search-engine results only (never contacts t.me)."""
import json
import re
import time
from urllib.parse import urlencode

import requests

import config
import db
import extract
import score
from youtube import pt_day  # reuse day key

_TITLE_CLEAN = re.compile(r"\s*[–\-|]\s*Telegram\s*$|^Telegram:\s*(Contact|View|Join)?\s*@?", re.I)
PATH_RE = re.compile(r"^https?://(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,31})(?:/\d+)?/?(?:\?.*)?$",
                     re.I)


def handle_from_url(url):
    m = PATH_RE.match((url or "").strip())
    if not m:
        return None
    h = m.group(1)
    return h if extract.tg_handle_ok(h) else None


def clean_title(t):
    return _TITLE_CLEAN.sub("", t or "").strip()


def seed_queries(con):
    """Serper queue: real site: dorks.  Bright Data queue: it ignores site:, so use the
    '"t.me/s" <kw>' form that the smoke test showed returns t.me links."""
    seq = 0
    for tpl in config.DORK_TEMPLATES:
        for kw in config.DORK_KW:
            seq += 1
            q = tpl.format(kw=kw)
            db.enqueue(con, f"dork|{q}|p1", "dork", {"q": q}, page=1, seq=seq)
    for tpl in config.DORK_BD_TEMPLATES:
        for kw in config.DORK_BD_KW:
            seq += 1
            q = tpl.format(kw=kw)
            db.enqueue(con, f"dorkbd|{q}|p1", "dork_bd", {"q": q}, page=1, seq=seq)
    kws = config.DORK_KW  # lower priority: keyword pairs
    for i, a_ in enumerate(kws):
        for b_ in kws[i + 1:]:
            seq += 1
            q = f'site:t.me "{a_}" "{b_}"'
            db.enqueue(con, f"dork|{q}|p1", "dork", {"q": q}, page=1, seq=10000 + seq)
            q2 = f'"t.me/s" "{a_}" "{b_}"'
            db.enqueue(con, f"dorkbd|{q2}|p1", "dork_bd", {"q": q2}, page=1, seq=10000 + seq)
    con.commit()


# ---- providers ---------------------------------------------------------------
def bd_search(key, zone, q, page):
    url = "https://www.google.com/search?" + urlencode({"q": q, "start": (page - 1) * 10, "brd_json": 1})
    r = requests.post("https://api.brightdata.com/request",
                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                      json={"zone": zone, "url": url, "format": "raw"}, timeout=90)
    if r.status_code != 200:
        raise RuntimeError(f"bd http {r.status_code}")
    try:
        data = r.json()
    except ValueError:  # empty / non-JSON page = Google had no results for this query
        return []
    return [{"link": o.get("link"), "title": o.get("title"), "snippet": o.get("description")}
            for o in (data.get("organic") or [])]


def serper_search(key, q, page):
    r = requests.post("https://google.serper.dev/search", headers={"X-API-KEY": key},
                      json={"q": q, "num": 10, "page": page}, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"serper http {r.status_code}")
    return [{"link": o.get("link"), "title": o.get("title"), "snippet": o.get("snippet")}
            for o in (r.json().get("organic") or [])]


def count_tme(results):
    return sum(1 for r in results if handle_from_url(r.get("link")))


# ---- run ---------------------------------------------------------------------
def _budget(con, share):
    day, month = pt_day(), pt_day()[:7]
    return {
        "bd_day": (f"bd:{day}", int(config.BD_PER_DAY * share)),
        "bd_month": (f"bd:{month}", config.BD_PER_MONTH),
        "sp_day": (f"serper:{day}", int(config.SERPER_PER_DAY * share)),
        "sp_total": ("serper:total", config.SERPER_TOTAL),
    }


def has_budget(con, prov, share):
    b = _budget(con, share)
    if prov == "bd":
        return db.used(con, b["bd_day"][0]) < b["bd_day"][1] and db.used(con, b["bd_month"][0]) < b["bd_month"][1]
    return db.used(con, b["sp_day"][0]) < b["sp_day"][1] and db.used(con, b["sp_total"][0]) < b["sp_total"][1]


def record(con, provider, results, source):
    """Store telegram channels from SERP results. Returns (tg_results, new_channels)."""
    n_tg, n_new = 0, 0
    for r in results:
        h = handle_from_url(r.get("link"))
        if not h:
            continue
        n_tg += 1
        desc = r.get("snippet") or ""
        em, lk = extract.emails(desc), extract.links(desc)
        new = db.upsert_channel(
            con, "tg:" + h.lower(), source, platform="telegram", handle=h, url=f"https://t.me/{h}",
            kind="bot" if h.lower().endswith("bot") else "channel", title=clean_title(r.get("title")),
            description=desc, emails=";".join(em), links=" | ".join(lk))
        n_new += int(new)
    return n_tg, n_new


def run_dorks(con, bd_key, bd_zone, sp_key, share):
    seed_queries(con)
    stats = {"queries": 0, "bd": 0, "serper": 0, "tg_results": 0, "new_channels": 0, "errors": 0}
    b = _budget(con, share)
    ready = {"serper": bool(sp_key),
             "bd": bool(bd_key and bd_zone) and db.get_state(con, "bd_dead", "0") == "0"}
    queue = {"serper": "dork", "bd": "dork_bd"}
    errors = {"serper": 0, "bd": 0}
    while True:
        progressed = False
        for prov in ("serper", "bd"):  # alternate so both budgets are used evenly
            if not ready[prov] or errors[prov] >= 5 or not has_budget(con, prov, share):
                continue
            row = db.next_query(con, queue[prov])
            if row is None:
                continue
            p = json.loads(row["params"])
            try:
                res = bd_search(bd_key, bd_zone, p["q"], row["page"]) if prov == "bd" \
                    else serper_search(sp_key, p["q"], row["page"])
            except Exception as e:  # never print URLs/keys: class + short message only
                errors[prov] += 1
                stats["errors"] += 1
                msg = str(e)[:60]
                print(f"dorks: {prov} error {type(e).__name__} {msg}")
                if prov == "bd" and any(c in msg for c in ("http 401", "http 402", "http 403")):
                    db.set_state(con, "bd_dead", "1")
                    ready["bd"] = False
                    print("dorks: Bright Data disabled (auth/credits)")
                db.finish_query(con, row["key"], "error")  # empty/non-JSON answers must not be retried forever
                time.sleep(1)
                progressed = True
                continue
            day_k, tot_k = (b["bd_day"][0], b["bd_month"][0]) if prov == "bd" else (b["sp_day"][0], b["sp_total"][0])
            db.add_used(con, day_k)
            db.add_used(con, tot_k)
            stats[prov] += 1
            n_tg, n_new = record(con, prov, res, "dork_" + prov)
            stats["queries"] += 1
            stats["tg_results"] += n_tg
            stats["new_channels"] += n_new
            min_follow = 1 if prov == "bd" else 3  # bd yields fewer t.me links per page
            if n_tg >= min_follow and row["page"] < config.MAX_PAGES_DORK:
                db.enqueue(con, f"{row['key'].rsplit('|p', 1)[0]}|p{row['page'] + 1}", queue[prov], p,
                           page=row["page"] + 1, seq=row["seq"])
            db.finish_query(con, row["key"], "done", n_tg)
            con.commit()
            progressed = True
        if not progressed:
            break
    score.rescore_all(con)
    return stats
