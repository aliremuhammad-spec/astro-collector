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
    seq = 0
    for tpl in config.DORK_TEMPLATES:
        for kw in config.DORK_KW:
            seq += 1
            q = tpl.format(kw=kw)
            db.enqueue(con, f"dork|{q}|p1", "dork", {"q": q}, page=1, seq=seq)
    # lower priority: pairs of keywords
    kws = config.DORK_KW
    for i, a in enumerate(kws):
        for b in kws[i + 1:]:
            seq += 1
            q = f'site:t.me "{a}" "{b}"'
            db.enqueue(con, f"dork|{q}|p1", "dork", {"q": q}, page=1, seq=10000 + seq)
    con.commit()


# ---- providers ---------------------------------------------------------------
def bd_search(key, zone, q, page):
    url = "https://www.google.com/search?" + urlencode({"q": q, "start": (page - 1) * 10, "brd_json": 1})
    r = requests.post("https://api.brightdata.com/request",
                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                      json={"zone": zone, "url": url, "format": "raw"}, timeout=90)
    if r.status_code != 200:
        raise RuntimeError(f"bd http {r.status_code}")
    data = r.json()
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


def pick_provider(con, share, bd_ready, sp_ready):
    b = _budget(con, share)
    if bd_ready and db.used(con, b["bd_day"][0]) < b["bd_day"][1] and \
            db.used(con, b["bd_month"][0]) < b["bd_month"][1]:
        return "bd"
    if sp_ready and db.used(con, b["sp_day"][0]) < b["sp_day"][1] and \
            db.used(con, b["sp_total"][0]) < b["sp_total"][1]:
        return "serper"
    return None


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
    bd_ready = bool(bd_key and bd_zone) and db.get_state(con, "bd_site_ok", "1") == "1" and \
        db.get_state(con, "bd_dead", "0") == "0"
    sp_ready = bool(sp_key)
    b = _budget(con, share)
    while True:
        prov = pick_provider(con, share, bd_ready, sp_ready)
        if prov is None:
            break
        row = db.next_query(con, "dork")
        if row is None:
            break
        p = json.loads(row["params"])
        try:
            if prov == "bd":
                res = bd_search(bd_key, bd_zone, p["q"], row["page"])
            else:
                res = serper_search(sp_key, p["q"], row["page"])
        except Exception as e:  # never print URLs/keys, only the error class + short message
            stats["errors"] += 1
            msg = str(e)[:60]
            print(f"dorks: {prov} error {type(e).__name__} {msg}")
            if prov == "bd":
                if "http 401" in msg or "http 402" in msg or "http 403" in msg:
                    db.set_state(con, "bd_dead", "1")
                    bd_ready = False
                    print("dorks: Bright Data disabled (auth/credits) -> falling back to Serper")
            if stats["errors"] >= 8:
                break
            time.sleep(2)
            continue
        if prov == "bd":
            db.add_used(con, b["bd_day"][0])
            db.add_used(con, b["bd_month"][0])
            stats["bd"] += 1
        else:
            db.add_used(con, b["sp_day"][0])
            db.add_used(con, b["sp_total"][0])
            stats["serper"] += 1
        n_tg, n_new = record(con, prov, res, "dork_" + prov)
        stats["queries"] += 1
        stats["tg_results"] += n_tg
        stats["new_channels"] += n_new
        if n_tg >= 3 and row["page"] < config.MAX_PAGES_DORK:
            db.enqueue(con, f"dork|{p['q']}|p{row['page'] + 1}", "dork", p, page=row["page"] + 1, seq=row["seq"])
        db.finish_query(con, row["key"], "done", n_tg)
        con.commit()
    score.rescore_all(con)
    return stats
