"""Entry point.  python main.py [smoke|all|youtube|dorks|enrich|score|export|weekly]

Secrets come from environment variables and are never printed:
YOUTUBE_API_KEY, BRIGHTDATA_API_KEY, BRIGHTDATA_ZONE, SERPER_API_KEY, DATA_DIR
"""
import datetime as dt
import os
import sys
import traceback

import db
import dorks
import exporter
import score
import youtube


def stage(name, stats, fn):
    try:
        stats[name] = fn()
        print(f"[{name}] {stats[name]}")
    except Exception as e:  # message only: tracebacks could contain request URLs
        stats[name] = {"error": type(e).__name__}
        print(f"[{name}] FAILED {type(e).__name__}: {str(e)[:100]}")


def smoke(con, yt, env):
    ok = {}
    # YouTube: one tiny search + one enrichment call
    try:
        d = yt.get("search", {"part": "snippet", "type": "channel", "q": "astrology", "maxResults": 5})
        day = youtube.pt_day()
        db.add_used(con, f"yt_search:{day}")
        db.add_used(con, f"yt_units:{day}", 100)
        ids = [i["id"]["channelId"] for i in d.get("items", [])]
        ok["youtube"] = f"ok ({len(ids)} channels)" if ids else "FAIL (0 results)"
    except Exception as e:
        ok["youtube"] = f"FAIL ({type(e).__name__} {str(e)[:50]})"
    # Bright Data: does the site: operator work? try several query forms, print only counts/hosts
    q = 'site:t.me "astrology"'
    if env["bd_key"] and env["bd_zone"]:
        variants = [q, 'site:t.me astrology', 'inurl:t.me/s astrology', '"t.me/s" astrology channel']
        best, report = 0, []
        for v in variants:
            try:
                res = dorks.bd_search(env["bd_key"], env["bd_zone"], v, 1)
                day = youtube.pt_day()
                db.add_used(con, f"bd:{day}")
                db.add_used(con, f"bd:{day[:7]}")
                n = dorks.count_tme(res)
                hosts = sorted({(r.get("link") or "").split("/")[2] for r in res if (r.get("link") or "").count("/") >= 2})
                report.append(f"[{v}] results={len(res)} t.me={n} hosts={','.join(hosts)[:150]}")
                if n > best:
                    best = n
                    if v != q:
                        db.set_state(con, "bd_query_form", v)
            except Exception as e:
                report.append(f"[{v}] FAIL {type(e).__name__} {str(e)[:50]}")
        for line in report:
            print("SMOKE bd-variant", line)
        db.set_state(con, "bd_site_ok", "1" if best > 0 else "0")
        ok["brightdata"] = f"ok (best variant t.me={best})" if best else "site:/variants NOT honoured -> Serper will be used"
    else:
        ok["brightdata"] = "FAIL (secret/zone missing)"
    # Serper
    if env["sp_key"]:
        try:
            res = dorks.serper_search(env["sp_key"], q, 1)
            db.add_used(con, f"serper:{youtube.pt_day()}")
            db.add_used(con, "serper:total")
            ok["serper"] = f"ok ({len(res)} results, {dorks.count_tme(res)} t.me)"
        except Exception as e:
            ok["serper"] = f"FAIL ({type(e).__name__} {str(e)[:50]})"
    else:
        ok["serper"] = "FAIL (secret missing)"
    ok["db_write"] = "ok"
    for k, v in ok.items():
        print(f"SMOKE {k}: {v}")
    return ok


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    data_dir = os.environ.get("DATA_DIR", "data")
    env = {"yt_key": os.environ.get("YOUTUBE_API_KEY", ""), "bd_key": os.environ.get("BRIGHTDATA_API_KEY", ""),
           "bd_zone": os.environ.get("BRIGHTDATA_ZONE", ""), "sp_key": os.environ.get("SERPER_API_KEY", "")}
    con = db.connect(os.path.join(data_dir, "astro.sqlite"))
    rid = db.start_run(con, mode)
    yt = youtube.YT(env["yt_key"]) if env["yt_key"] else None
    # first run of the day uses 60% of each daily budget, later runs may use all of it
    share = 0.6 if dt.datetime.now(dt.timezone.utc).hour < 14 else 1.0
    stats = {"mode": mode, "share": share}
    failed = False

    if mode == "smoke":
        res = smoke(con, yt or youtube.YT("missing"), env)
        stats["smoke"] = res
        failed = any(str(v).startswith("FAIL") for v in res.values())
    else:
        if mode in ("all", "youtube") and yt:
            stage("youtube_search", stats, lambda: youtube.run_search(con, yt, share))
        if mode in ("all", "dorks"):
            stage("dorks", stats, lambda: dorks.run_dorks(con, env["bd_key"], env["bd_zone"], env["sp_key"], share))
        if mode in ("all", "enrich") and yt:
            stage("youtube_enrich", stats, lambda: youtube.run_enrich(con, yt, share))
        if mode == "weekly" and yt:  # YouTube 30-day rule: refresh stale rows, drop what cannot be refreshed
            stage("refresh", stats, lambda: youtube.run_enrich(con, yt, 1.0, stale_days=21))
            stage("purge", stats, lambda: {"purged": youtube.purge_expired(con)})
        stage("score", stats, lambda: {"rows": score.rescore_all(con)})
        stage("export", stats, lambda: exporter.export_all(con, data_dir))
        stats["summary"] = exporter.summary(con)
        print("[summary]", stats["summary"])
        failed = any(isinstance(v, dict) and "error" in v for v in stats.values())
    db.end_run(con, rid, stats)
    con.close()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        print("FATAL", type(e).__name__, str(e)[:100])
        sys.exit(1)
