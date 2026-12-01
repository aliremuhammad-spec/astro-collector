"""Relevance, language, size and a single score per channel."""
import datetime as dt
import re

from config import RELEVANCE_TERMS

_TASHKEEL = re.compile(r"[ؐ-ًؚ-ٰٟـ]")


def norm(s):
    s = (s or "").lower()
    s = _TASHKEEL.sub("", s)
    for a in "أإآٱ":
        s = s.replace(a, "ا")
    return s.replace("ى", "ي").replace("ة", "ه")


_TERMS = sorted({norm(t) for t in RELEVANCE_TERMS})


def relevance(title, desc):
    t, d = norm(title), norm(desc)
    hits_t = sum(1 for k in _TERMS if k in t)
    hits_d = sum(1 for k in _TERMS if k in d and k not in t)
    return float(min(50, 15 * min(hits_t, 2) + 5 * min(hits_d, 4)))


def detect_lang(*texts):
    s = " ".join(x for x in texts if x)
    ar = len(re.findall(r"[؀-ۿ]", s))
    la = len(re.findall(r"[A-Za-z]", s))
    if ar + la < 8:
        return None
    if ar >= 0.3 * (ar + la):
        return "ar"
    return "en" if la >= 0.7 * (ar + la) else "other"


def size_class(subs):
    if subs is None:
        return "unknown"
    return "nano" if subs < 1000 else "small" if subs < 10000 else "mid" if subs < 100000 else "large"


def _size_points(subs):
    return {"unknown": 5, "nano": 3, "small": 12, "mid": 15, "large": 8}[size_class(subs)]


def is_active(last_active, days=90):
    if not last_active:
        return None
    try:
        d = dt.datetime.fromisoformat(last_active.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt.datetime.now(dt.timezone.utc) - d).days <= days


def score_row(r):
    rel = relevance(r["title"], r["description"])
    pts = rel
    pts += 10 if r["lang"] in ("ar", "en") else 0
    pts += _size_points(r["subs"])
    act = is_active(r["last_active"])
    pts += 15 if act else (5 if act is None else 0)
    if r["emails"]:
        pts += 10
    elif r["links"]:
        pts += 5
    return rel, round(pts, 1)


def rescore_all(con):
    rows = con.execute("SELECT * FROM channels").fetchall()
    for r in rows:
        rel, sc = score_row(r)
        lang = r["lang"] or detect_lang(r["title"], r["description"])
        con.execute("UPDATE channels SET relevance=?, score=?, lang=? WHERE id=?", (rel, sc, lang, r["id"]))
    con.commit()
    return len(rows)
