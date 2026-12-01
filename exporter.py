"""CSV exports: full table and the manual review queue."""
import csv
import os

import score

FIELDS = ["id", "platform", "kind", "handle", "url", "title", "subs", "size", "country", "lang",
          "last_active", "emails", "links", "relevance", "score", "sources", "first_seen", "fetched_at"]


def _rows(con, where="", limit=None):
    q = "SELECT * FROM channels " + where + " ORDER BY score DESC, subs DESC"
    if limit:
        q += f" LIMIT {int(limit)}"
    for r in con.execute(q):
        d = dict(r)
        d["size"] = score.size_class(r["subs"])
        d["title"] = (r["title"] or "").replace("\n", " ")
        yield d


def _write(path, rows):
    n = 0
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for d in rows:
            w.writerow(d)
            n += 1
    return n


def export_all(con, data_dir, review_n=300):
    os.makedirs(data_dir, exist_ok=True)
    total = _write(os.path.join(data_dir, "channels.csv"), _rows(con))
    review = _write(os.path.join(data_dir, "review_queue.csv"),
                    _rows(con, "WHERE relevance>=10 AND kind!='bot'", review_n))
    return {"channels_csv": total, "review_queue": review}


def summary(con):
    out = {}
    for plat in ("youtube", "telegram"):
        r = con.execute("SELECT COUNT(*) c, SUM(relevance>=10) rel, SUM(emails!='') em FROM channels "
                        "WHERE platform=? AND kind!='bot'", (plat,)).fetchone()
        out[plat] = {"total": r["c"], "relevant": r["rel"] or 0, "with_email": r["em"] or 0}
    return out
