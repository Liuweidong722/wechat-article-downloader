# -*- coding: utf-8 -*-
"""本地 SQLite：文章缓存与已下载记录"""
import os
import sqlite3
import threading
import time

from config import DB_FILE

_lock = threading.Lock()


def _conn():
    os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)
    c = sqlite3.connect(DB_FILE, timeout=15)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _lock, _conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS articles(
            biz TEXT, mid TEXT, idx TEXT, title TEXT, url TEXT, account TEXT,
            author TEXT, publish_ts INTEGER, cover TEXT, digest TEXT,
            read_num INTEGER, like_num INTEGER, original INTEGER,
            downloaded INTEGER DEFAULT 0, out_path TEXT, created INTEGER,
            PRIMARY KEY(biz, mid, idx))""")
        c.execute("""CREATE TABLE IF NOT EXISTS accounts(
            biz TEXT PRIMARY KEY, name TEXT, last_sync INTEGER)""")
        c.execute("CREATE INDEX IF NOT EXISTS i_ts ON articles(publish_ts)")


def upsert_articles(account: str, items) -> int:
    """items: [{biz,mid,idx,title,url,cover,digest,publish_ts,read_num,like_num,original}]"""
    n = 0
    now = int(time.time())
    with _lock, _conn() as c:
        for it in items:
            try:
                c.execute("""INSERT INTO articles
                    (biz,mid,idx,title,url,account,publish_ts,cover,digest,read_num,like_num,original,created)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(biz,mid,idx) DO UPDATE SET
                      title=excluded.title, url=excluded.url, account=excluded.account,
                      publish_ts=excluded.publish_ts, cover=excluded.cover, digest=excluded.digest,
                      read_num=COALESCE(excluded.read_num, articles.read_num),
                      like_num=COALESCE(excluded.like_num, articles.like_num)
                    """, (it.get("biz", ""), str(it.get("mid", "")), str(it.get("idx", 1)),
                          it.get("title", ""), it.get("url", ""), account or it.get("account", ""),
                          int(it.get("publish_ts") or 0), it.get("cover", ""), it.get("digest", ""),
                          it.get("read_num"), it.get("like_num"), 1 if it.get("original") else 0, now))
                n += 1
            except Exception:
                continue
        c.commit()
    return n


def query(biz="", keyword="", start_ts=0, end_ts=0, limit=5000, only_undownloaded=False):
    sql = "SELECT * FROM articles WHERE 1=1"
    args = []
    if biz:
        sql += " AND biz=?"
        args.append(biz)
    if start_ts:
        sql += " AND publish_ts>=?"
        args.append(start_ts)
    if end_ts:
        sql += " AND publish_ts<=?"
        args.append(end_ts)
    if keyword:
        sql += " AND (title LIKE ? OR digest LIKE ?)"
        args += ["%" + keyword + "%", "%" + keyword + "%"]
    if only_undownloaded:
        sql += " AND downloaded=0"
    sql += " ORDER BY publish_ts DESC LIMIT ?"
    args.append(limit)
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def mark_downloaded(biz, mid, idx, out_path=""):
    with _lock, _conn() as c:
        c.execute("UPDATE articles SET downloaded=1, out_path=? WHERE biz=? AND mid=? AND idx=?",
                  (out_path, biz, str(mid), str(idx)))
        c.commit()


def is_downloaded(biz, mid, idx) -> bool:
    with _lock, _conn() as c:
        r = c.execute("SELECT downloaded FROM articles WHERE biz=? AND mid=? AND idx=?",
                      (biz, str(mid), str(idx))).fetchone()
        return bool(r and r["downloaded"])


def set_account_name(biz, name):
    with _lock, _conn() as c:
        c.execute("""INSERT INTO accounts(biz,name,last_sync) VALUES(?,?,?)
                     ON CONFLICT(biz) DO UPDATE SET name=excluded.name, last_sync=excluded.last_sync""",
                  (biz, name, int(time.time())))
        c.commit()


def get_account_name(biz) -> str:
    with _lock, _conn() as c:
        r = c.execute("SELECT name FROM accounts WHERE biz=?", (biz,)).fetchone()
        return r["name"] if r else ""


def stats(biz=""):
    with _lock, _conn() as c:
        if biz:
            r = c.execute("SELECT COUNT(*) n, SUM(downloaded) d FROM articles WHERE biz=?", (biz,)).fetchone()
        else:
            r = c.execute("SELECT COUNT(*) n, SUM(downloaded) d FROM articles").fetchone()
        return {"total": r["n"] or 0, "downloaded": r["d"] or 0}
