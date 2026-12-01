"""YouTube Data API v3: discovery (search.list) and enrichment (channels.list)."""
import datetime as dt
import json
from zoneinfo import ZoneInfo

import requests

import config
import db
import extract
import score

API = "https://www.googleapis.com/youtube/v3"


class ApiError(Exception):
    def __init__(self, status, reason=""):
        super().__init__(f"HTTP {status} {reason}")
        self.status, self.reason = status, reason


class YT:
    def __init__(self, key):
        self.s = requests.Session()
        self.s.headers["X-Goog-Api-Key"] = key  # header, so the key never appears in a URL/log

    def get(self, path, params):
        r = self.s.get(f"{API}/{path}", params=params, timeout=30)
        if r.status_code != 200:
            reason = ""
            try:
                reason = r.json()["error"]["errors"][0]["reason"]
            except Exception:
                pass
            raise ApiError(r.status_code, reason)
        return r.json()


def pt_day():
    """Quota resets at midnight Pacific time."""
    return dt.datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")


def seed_queries(con):
    seq = 0
    for lang, kws, regions in (("ar", config.YT_KW_AR, config.REGIONS_AR),
                               ("en", config.YT_KW_EN, config.REGIONS_EN)):
        for region in regions:
            for kw in kws:
                seq += 1
                key = f"yt|{lang}|{region}|{kw}|p1"
                db.enqueue(con, key, "yt", {"q": kw, "region": region, "lang": lang, "base": key[:-3]},
                           page=1, seq=seq)
    con.commit()


def run_search(con, yt, share):
    day = pt_day()
    skey, ukey = f"yt_search:{day}", f"yt_units:{day}"
    limit = int(config.YT_SEARCH_PER_DAY * share)
    stats = {"searches": 0, "new_channels": 0, "errors": 0}
    seed_queries(con)
    while db.used(con, skey) < limit and db.used(con, ukey) + 100 <= config.YT_UNITS_PER_DAY:
        row = db.next_query(con, "yt")
        if row is None:
            break
        p = json.loads(row["params"])
        params = {"part": "snippet", "type": "channel", "q": p["q"], "maxResults": 50,
                  "relevanceLanguage": p["lang"]}
        if p.get("region"):
            params["regionCode"] = p["region"]
        if row["token"]:
            params["pageToken"] = row["token"]
        try:
            data = yt.get("search", params)
        except ApiError as e:
            if e.reason in ("quotaExceeded", "rateLimitExceeded", "dailyLimitExceeded"):
                db.set_used(con, skey, config.YT_SEARCH_PER_DAY)
                print("yt: quota exhausted, stopping search")
                break
            stats["errors"] += 1
            db.finish_query(con, row["key"], "error")
            print(f"yt: search error {e}")
            if stats["errors"] >= 5:
                break
            continue
        db.add_used(con, skey)
        db.add_used(con, ukey, 100)
        stats["searches"] += 1
        items = data.get("items", [])
        for it in items:
            cid = it.get("id", {}).get("channelId")
            if not cid:
                continue
            sn = it.get("snippet", {})
            new = db.upsert_channel(con, "yt:" + cid, "yt_search", platform="youtube", handle=cid,
                                    url=f"https://www.youtube.com/channel/{cid}",
                                    title=sn.get("channelTitle") or sn.get("title"),
                                    description=sn.get("description"), fetched_at=db.now())
            stats["new_channels"] += int(new)
        nxt = data.get("nextPageToken")
        if nxt and row["page"] < config.MAX_PAGES_YT:
            base = p["base"]
            db.enqueue(con, f"{base}|p{row['page'] + 1}", "yt", p, page=row["page"] + 1,
                       seq=row["seq"], token=nxt)
        db.finish_query(con, row["key"], "done", len(items))
        con.commit()
    return stats


def _best_lang(sn, title, desc):
    return (sn.get("defaultLanguage") or sn.get("defaultAudioLanguage") or "")[:2] or \
        score.detect_lang(title, desc)


def run_enrich(con, yt, share, stale_days=None):
    """Fill subs/country/lang/description/uploads for channels; extract contacts.
    stale_days: re-fetch rows older than N days (YouTube 30-day data rule); missing channels are deleted."""
    day = pt_day()
    ukey = f"yt_units:{day}"
    ulimit = int(config.YT_UNITS_PER_DAY * share)
    stats = {"enriched": 0, "deleted": 0, "tg_found": 0, "activity": 0}
    if stale_days:
        cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=stale_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        q = ("SELECT id FROM channels WHERE platform='youtube' AND (fetched_at IS NULL OR fetched_at<?) "
             "ORDER BY relevance DESC")
        ids = [r["id"] for r in con.execute(q, (cutoff,))]
    else:
        ids = [r["id"] for r in con.execute(
            "SELECT id FROM channels WHERE platform='youtube' AND enriched=0")]
    for i in range(0, len(ids), 50):
        if db.used(con, ukey) + 1 > ulimit:
            break
        batch = ids[i:i + 50]
        try:
            data = yt.get("channels", {"part": "snippet,statistics,contentDetails",
                                       "id": ",".join(x[3:] for x in batch), "maxResults": 50})
        except ApiError as e:
            print(f"yt: channels.list error {e}")
            break
        db.add_used(con, ukey, 1)
        got = set()
        for it in data.get("items", []):
            cid = "yt:" + it["id"]
            got.add(cid)
            sn, st = it.get("snippet", {}), it.get("statistics", {})
            title, desc = sn.get("title", ""), sn.get("description", "")
            subs = None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0) or 0)
            em, lk = extract.emails(desc), extract.links(desc)
            handles = extract.tg_handles(desc)
            for h in handles:
                if db.upsert_channel(con, "tg:" + h.lower(), "yt_desc", platform="telegram", handle=h,
                                     url=f"https://t.me/{h}",
                                     kind="bot" if h.lower().endswith("bot") else "channel"):
                    stats["tg_found"] += 1
            if handles:
                lk = lk + [f"https://t.me/{h}" for h in handles]
            cu = sn.get("customUrl")
            db.upsert_channel(
                con, cid, None, title=title, description=desc, subs=subs, country=sn.get("country"),
                lang=_best_lang(sn, title, desc),
                uploads=it.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads"),
                emails=";".join(em), links=" | ".join(lk), enriched=1, fetched_at=db.now(),
                url=f"https://www.youtube.com/{cu}" if cu else None)
            stats["enriched"] += 1
        if stale_days:  # not returned = deleted/terminated channel -> must be removed
            for cid in batch:
                if cid not in got:
                    con.execute("DELETE FROM channels WHERE id=?", (cid,))
                    stats["deleted"] += 1
        con.commit()
    score.rescore_all(con)
    # last-activity check (1 unit each) for the most relevant channels first
    rows = con.execute("SELECT id, uploads FROM channels WHERE platform='youtube' AND enriched=1 AND "
                       "last_active IS NULL AND uploads IS NOT NULL AND relevance>=10 "
                       "ORDER BY relevance DESC, subs DESC").fetchall()
    for r in rows:
        if db.used(con, ukey) + 1 > ulimit:
            break
        try:
            d = yt.get("playlistItems", {"part": "contentDetails", "playlistId": r["uploads"], "maxResults": 1})
        except ApiError:
            continue  # e.g. empty/private uploads playlist; try again on a later run
        db.add_used(con, ukey, 1)
        its = d.get("items", [])
        last = its[0]["contentDetails"].get("videoPublishedAt") if its else None
        db.upsert_channel(con, r["id"], None, last_active=last or "1970-01-01T00:00:00Z")
        stats["activity"] += 1
    con.commit()
    score.rescore_all(con)
    return stats


def purge_expired(con, max_days=29):
    """Final guard for YouTube's 30-day rule: drop YouTube rows that could not be refreshed in time."""
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=max_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cur = con.execute("DELETE FROM channels WHERE platform='youtube' AND (fetched_at IS NULL OR fetched_at<?)",
                      (cutoff,))
    con.commit()
    return cur.rowcount
