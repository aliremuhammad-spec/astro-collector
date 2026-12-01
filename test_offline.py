"""Offline logic test with mocked APIs:  python test_offline.py"""
import json
import os
import tempfile

import config
import db
import dorks
import exporter
import extract
import score
import youtube


class FakeYT:
    def __init__(self):
        self.calls = []

    def get(self, path, params):
        self.calls.append(path)
        if path == "search":
            n = len(self.calls)
            items = [{"id": {"channelId": f"UC{n}x{i}"}, "snippet": {"channelTitle": f"أبراج {n}-{i}", "description": "حظك اليوم"}}
                     for i in range(3)]
            return {"items": items, "nextPageToken": f"T{n}"}
        if path == "channels":
            ids = params["id"].split(",")
            return {"items": [{"id": i, "snippet": {"title": "Daily Horoscope & Tarot", "country": "US",
                                                    "description": "mail me biz@example.com t.me/astro_chan https://instagram.com/astro.me https://mysite.com/x"},
                               "statistics": {"subscriberCount": "5400"},
                               "contentDetails": {"relatedPlaylists": {"uploads": "UU" + i}}} for i in ids[:-1]]}
        if path == "playlistItems":
            return {"items": [{"contentDetails": {"videoPublishedAt": db.now()}}]}


def main():
    d = tempfile.mkdtemp()
    con = db.connect(os.path.join(d, "t.sqlite"))
    # extract
    assert extract.emails("a@b.com, X@Y.org, pic@2x.png") == ["a@b.com", "x@y.org"]
    assert extract.tg_handles("t.me/joinchat/abc https://t.me/s/Real_chan/123 t.me/+inv @x") == ["Real_chan"]
    assert dorks.handle_from_url("https://t.me/s/astro_ar/55") == "astro_ar"
    assert dorks.handle_from_url("https://t.me/+abcdef") is None
    assert dorks.handle_from_url("https://t.me/joinchat/xyz") is None
    assert score.detect_lang("أبراج اليوم حظك") == "ar" and score.detect_lang("daily horoscope reading") == "en"
    assert score.relevance("برج الحمل", "") >= 15 and score.relevance("cooking", "recipes") == 0
    # youtube search respects the per-day cap and chains pages
    yt = FakeYT()
    st = youtube.run_search(con, yt, 0.6)
    assert st["searches"] == int(config.YT_SEARCH_PER_DAY * 0.6), st
    st2 = youtube.run_search(con, yt, 0.6)          # same day, same share -> nothing more
    assert st2["searches"] == 0, st2
    st3 = youtube.run_search(con, yt, 1.0)
    assert st3["searches"] == config.YT_SEARCH_PER_DAY - st["searches"], st3
    assert con.execute("SELECT COUNT(*) FROM queries WHERE page=2").fetchone()[0] > 0
    # enrichment + contact extraction + telegram spill-over + deletion of vanished channels
    en = youtube.run_enrich(con, yt, 1.0)
    assert en["enriched"] > 0 and en["tg_found"] == 1, en
    r = con.execute("SELECT * FROM channels WHERE platform='youtube' AND enriched=1 LIMIT 1").fetchone()
    assert r["emails"] == "biz@example.com" and "instagram.com/astro.me" in r["links"] and r["subs"] == 5400
    assert r["last_active"] and r["score"] > 40, dict(r)
    # dorks: provider routing and budgets
    calls = {"bd": 0, "sp": 0}

    def fake_bd(key, zone, q, page):
        calls["bd"] += 1
        return [{"link": f"https://t.me/s/chan{calls['bd']}_{i}", "title": "قناة أبراج – Telegram",
                 "snippet": "توقعات الأبراج contact@x.com"} for i in range(4)] + \
               [{"link": "https://example.com", "title": "x", "snippet": ""},
                {"link": "https://t.me/somebot", "title": "bot", "snippet": ""}]

    def fake_sp(key, q, page):
        calls["sp"] += 1
        return [{"link": f"https://t.me/sp{calls['sp']}_{page}", "title": "t", "snippet": "s"}]

    dorks.bd_search, dorks.serper_search = fake_bd, fake_sp
    ds = dorks.run_dorks(con, "k", "zone", "k2", 1.0)
    assert calls["bd"] == config.BD_PER_DAY and calls["sp"] == config.SERPER_PER_DAY, calls
    assert db.next_query(con, "dork_bd") is not None and db.next_query(con, "dork") is not None
    assert all('site:' not in json.loads(r["params"])["q"] for r in con.execute("SELECT params FROM queries WHERE source='dork_bd'"))
    assert db.used(con, f"bd:{youtube.pt_day()[:7]}") == config.BD_PER_DAY
    bots = con.execute("SELECT COUNT(*) FROM channels WHERE kind='bot'").fetchone()[0]
    assert bots == 1, bots
    # idempotency: re-run does not repeat finished queries
    done = con.execute("SELECT COUNT(*) FROM queries WHERE status='done'").fetchone()[0]
    assert dorks.run_dorks(con, "k", "zone", "k2", 1.0)["queries"] == 0
    assert con.execute("SELECT COUNT(*) FROM queries WHERE status='done'").fetchone()[0] == done
    # export + retention
    score.rescore_all(con)
    out = exporter.export_all(con, d)
    assert out["review_queue"] > 0 and os.path.exists(os.path.join(d, "review_queue.csv"))
    import report
    rb = report.build(con, d)
    assert os.path.exists(os.path.join(d, "reports", "latest.html")) and rb["rows"] > 0, rb
    pj = json.load(open(os.path.join(d, "progress.json"), encoding="utf-8"))
    assert pj["total_channels"] == rb["rows"] and "budgets" in pj and "alerts" in pj
    html = open(os.path.join(d, "reports", "latest.html"), encoding="utf-8").read()
    assert "</script><" not in html.split("const D=")[1].split(";\nconst $")[0]
    con.execute("UPDATE channels SET fetched_at='2020-01-01T00:00:00Z' WHERE platform='youtube'")
    assert youtube.purge_expired(con) > 0
    assert con.execute("SELECT COUNT(*) FROM channels WHERE platform='youtube'").fetchone()[0] == 0
    print("ALL OFFLINE TESTS PASSED", exporter.summary(con))


if __name__ == "__main__":
    main()
