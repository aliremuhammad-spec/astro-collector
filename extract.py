"""Extract contact points from channel descriptions / search snippets (text only)."""
import re

from config import RESERVED_TG

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
TG_RE = re.compile(r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?@?([A-Za-z][A-Za-z0-9_]{3,31})(?![A-Za-z0-9_])",
                   re.I)
IG_RE = re.compile(r"instagram\.com/([A-Za-z0-9._]{2,30})", re.I)
TT_RE = re.compile(r"tiktok\.com/@([A-Za-z0-9._]{2,24})", re.I)
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
SKIP_HOSTS = ("youtube.com", "youtu.be", "t.me", "telegram.me", "instagram.com", "tiktok.com",
              "google.com", "goo.gl", "bit.ly")
IG_RESERVED = {"p", "reel", "reels", "explore", "stories", "accounts", "tv"}
BAD_MAIL_SUFFIX = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")


def tg_handle_ok(h):
    return h.lower() not in RESERVED_TG


def tg_handles(text):
    out = []
    for m in TG_RE.finditer(text or ""):
        h = m.group(1)
        if tg_handle_ok(h) and h.lower() not in [x.lower() for x in out]:
            out.append(h)
    return out


def emails(text):
    out = []
    for m in EMAIL_RE.findall(text or ""):
        e = m.lower().rstrip(".")
        if e.endswith(BAD_MAIL_SUFFIX) or e in out:
            continue
        out.append(e)
    return out


def links(text):
    """Instagram / TikTok / website URLs, normalised."""
    out = []
    for m in IG_RE.findall(text or ""):
        if m.lower() not in IG_RESERVED:
            out.append("https://instagram.com/" + m)
    for m in TT_RE.findall(text or ""):
        out.append("https://tiktok.com/@" + m)
    for u in URL_RE.findall(text or ""):
        u = u.rstrip(".,;:!؟،")
        host = re.sub(r"^https?://(www\.)?", "", u).split("/")[0].lower()
        if not any(host == h or host.endswith("." + h) for h in SKIP_HOSTS):
            out.append(u)
    seen, res = set(), []
    for x in out:
        if x.lower() not in seen:
            seen.add(x.lower())
            res.append(x)
    return res
