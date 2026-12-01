"""SQLite storage: channels, query queue, budget counters, runs."""
import datetime as dt
import json
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels(
  id TEXT PRIMARY KEY, platform TEXT, handle TEXT, url TEXT, kind TEXT DEFAULT 'channel',
  title TEXT, description TEXT, subs INTEGER, country TEXT, lang TEXT, last_active TEXT,
  emails TEXT DEFAULT '', links TEXT DEFAULT '', uploads TEXT,
  relevance REAL DEFAULT 0, score REAL DEFAULT 0, sources TEXT DEFAULT '',
  first_seen TEXT, fetched_at TEXT, enriched INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_ch_platform ON channels(platform, enriched);
CREATE TABLE IF NOT EXISTS queries(
  key TEXT PRIMARY KEY, source TEXT, params TEXT, page INTEGER DEFAULT 1, seq INTEGER DEFAULT 0,
  status TEXT DEFAULT 'pending', token TEXT, results INTEGER DEFAULT 0, ts TEXT);
CREATE INDEX IF NOT EXISTS ix_q ON queries(source, status, page, seq);
CREATE TABLE IF NOT EXISTS budget(k TEXT PRIMARY KEY, used INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, started TEXT, finished TEXT, mode TEXT, stats TEXT);
"""

COLS = {"platform", "handle", "url", "kind", "title", "description", "subs", "country", "lang",
        "last_active", "emails", "links", "uploads", "relevance", "score", "fetched_at", "enriched"}
SET_COLS = {"emails", "links"}  # merged as sets, never overwritten


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


# ---- budget / state ---------------------------------------------------------
def used(con, k):
    r = con.execute("SELECT used FROM budget WHERE k=?", (k,)).fetchone()
    return r["used"] if r else 0


def add_used(con, k, n=1):
    con.execute("INSERT INTO budget(k,used) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET used=used+?",
                (k, n, n))
    con.commit()


def set_used(con, k, n):
    con.execute("INSERT INTO budget(k,used) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET used=?", (k, n, n))
    con.commit()


def get_state(con, k, default=None):
    r = con.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def set_state(con, k, v):
    con.execute("INSERT INTO state(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=?", (k, v, v))
    con.commit()


# ---- query queue -------------------------------------------------------------
def enqueue(con, key, source, params, page=1, seq=0, token=None):
    con.execute("INSERT OR IGNORE INTO queries(key,source,params,page,seq,token) VALUES(?,?,?,?,?,?)",
                (key, source, json.dumps(params, ensure_ascii=False), page, seq, token))


def next_query(con, source):
    return con.execute("SELECT * FROM queries WHERE source=? AND status='pending' "
                       "ORDER BY page, seq LIMIT 1", (source,)).fetchone()


def finish_query(con, key, status, results=0):
    con.execute("UPDATE queries SET status=?, results=?, ts=? WHERE key=?", (status, results, now(), key))
    con.commit()


# ---- channels ----------------------------------------------------------------
def _merge(a, b, sep):
    items = [x for x in (a or "").split(sep) if x]
    for x in (b or "").split(sep):
        if x and x not in items:
            items.append(x)
    return sep.join(items)


def upsert_channel(con, cid, source=None, **fields):
    """Insert or update. Returns True if the channel is new."""
    fields = {k: v for k, v in fields.items() if k in COLS and v is not None}
    row = con.execute("SELECT * FROM channels WHERE id=?", (cid,)).fetchone()
    if row is None:
        cols = ["id", "sources", "first_seen"] + list(fields)
        vals = [cid, source or "", now()] + list(fields.values())
        con.execute(f"INSERT INTO channels({','.join(cols)}) VALUES({','.join('?' * len(cols))})", vals)
        return True
    sets, vals = [], []
    for k, v in fields.items():
        if k == "emails":
            v = _merge(row["emails"], v, ";")
        elif k == "links":
            v = _merge(row["links"], v, " | ")
        sets.append(f"{k}=?")
        vals.append(v)
    if source:
        sets.append("sources=?")
        vals.append(_merge(row["sources"], source, ","))
    if sets:
        con.execute(f"UPDATE channels SET {','.join(sets)} WHERE id=?", vals + [cid])
    return False


def start_run(con, mode):
    cur = con.execute("INSERT INTO runs(started,mode) VALUES(?,?)", (now(), mode))
    con.commit()
    return cur.lastrowid


def end_run(con, rid, stats):
    con.execute("UPDATE runs SET finished=?, stats=? WHERE id=?", (now(), json.dumps(stats), rid))
    con.commit()
