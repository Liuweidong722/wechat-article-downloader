# -*- coding: utf-8 -*-
"""读取微信内置浏览器（XWeb / Radium）的本地访问记录。

微信 4.x 内置浏览器是 Chromium 内核，访问过的公众号文章会写进：

* ``profiles/<profile>/History``        —— 新版微信把这份库加密了（非 SQLite）
* ``profiles/<profile>/History.wxbak``  —— 加密前的明文备份，含标题
* ``profiles/<profile>/Favicons``       —— 图标库，``icon_mapping.page_url``
                                           记录**最近访问**的页面，实时性最好

只读 History 会漏掉全部记录；只读 wxbak 只能看到很久以前的备份。
本模块把三处合并，既保证有标题，又能看到"今天刚打开"的文章。
这个渠道不需要密钥、不需要代理、不需要证书。
"""
import glob
import json
import os
import shutil
import sqlite3
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

# Chromium 的时间戳是 1601-01-01 起的微秒数
_EPOCH_DIFF = 11644473600


def _roots():
    """返回所有可能的微信内置浏览器数据根目录（新版 + 老版）"""
    out = []
    appdata = os.environ.get("APPDATA") or ""
    for base in (
        os.path.join(appdata, "Tencent", "xwechat", "radium", "web", "profiles"),
        os.path.join(appdata, "Tencent", "WeChat", "radium", "web", "profiles"),
    ):
        if os.path.isdir(base):
            out.append(base)
    return out


def history_dbs():
    """返回所有候选浏览记录库（含微信自动备份的 .wxbak）

    微信 4.x 新版会把当前 History 加密（文件头不再是 SQLite），
    同时把可读的明文历史留在同名 ``History.wxbak`` 备份里。
    只扫 History 会整份漏掉，因此这里把备份一并纳入扫描；
    空库 / 加密库会在 scan() 里自然跳过。
    """
    out = []
    seen = set()
    for base in _roots():
        for pat in ("History", "History.wxbak", "History.wxbak2"):
            for p in sorted(glob.glob(os.path.join(base, "*", pat))):
                key = os.path.normcase(p)
                if key in seen:
                    continue
                seen.add(key)
                out.append(p)
    return out


def favicon_dbs():
    """图标库：page_url 是最近访问过的页面，实时性最好"""
    out = []
    for base in _roots():
        out.extend(sorted(glob.glob(os.path.join(base, "*", "Favicons"))))
    return out


def _chromium_ts(v):
    try:
        return int(int(v) / 1000000 - _EPOCH_DIFF)
    except Exception:
        return 0


def _canon(url):
    """把同一篇文章的不同形态（短链 / 长链 / 带 click_id）归并成一个 key"""
    try:
        p = urlsplit(url)
    except Exception:
        return url
    path = p.path or ""
    q = parse_qs(p.query)
    if "/s/" in path:
        return "s:" + path.split("/s/", 1)[1].strip("/")
    if "album_id" in q and q["album_id"]:
        return "album:%s:%s" % ((q.get("__biz") or [""])[0], q["album_id"][0])
    if q.get("__biz") or q.get("mid"):
        return "a:%s:%s:%s" % ((q.get("__biz") or [""])[0], (q.get("mid") or [""])[0],
                               (q.get("idx") or ["1"])[0])
    return url.split("#")[0]


def _kind(url):
    if "appmsgalbum" in url:
        return "album"
    return "article"


def _is_article(url):
    if "mp.weixin.qq.com" not in url:
        return False
    if not url.startswith("http"):
        return False
    if "/s/" in url or "/s?" in url:
        return True
    if "appmsgalbum" in url or "/mp/profile_ext" in url:
        return True
    return False


def _copy_rows(db, sql, args=()):
    """微信占用数据库时直接读会锁库，先拷一份再查；失败返回空"""
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(suffix=".db", prefix="wxdl_ro_")
        os.close(fd)
        shutil.copy2(db, tmp)
        con = sqlite3.connect(tmp)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()
    except Exception:
        return []
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except Exception:
                pass


def _hidden_file():
    root = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(root, "WeChatDownloader51")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        return ""
    return os.path.join(d, "hist_hidden.json")


def _load_hidden():
    p = _hidden_file()
    if not p:
        return set()
    try:
        with open(p, "r", encoding="utf-8") as f:
            return {str(x) for x in (json.load(f) or [])}
    except Exception:
        return set()


def _save_hidden(s):
    p = _hidden_file()
    if not p:
        return
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(sorted(s), f, ensure_ascii=False, indent=0)
    except Exception:
        pass


def _merge(seen, url, title, ts, prof):
    """按文章归并：时间取最新，标题取最长"""
    key = _canon(url)
    old = seen.get(key)
    if old is None:
        seen[key] = {"url": url.split("#")[0], "title": title, "ts": ts,
                     "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "",
                     "kind": _kind(url), "profile": prof}
        return
    if ts > old["ts"]:
        old["ts"] = ts
        old["time"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else ""
        old["url"] = url.split("#")[0]
    if len(title or "") > len(old.get("title") or ""):
        old["title"] = title


def scan(limit=300, keyword="", only_article=True):
    """扫描全部来源，返回最近打开过的公众号链接

    返回 [{url,title,ts,time,kind,profile,source}]
    """
    limit = max(1, min(2000, int(limit or 300)))
    kw = (keyword or "").strip().lower()
    seen = {}
    hidden = _load_hidden()

    # 1) History / History.wxbak：带标题
    for db in history_dbs():
        prof = os.path.basename(os.path.dirname(db))
        rows = _copy_rows(
            db,
            "select url, title, last_visit_time from urls "
            "where url like '%mp.weixin.qq.com%' "
            "order by last_visit_time desc limit ?", (limit,))
        for url, title, tv in rows:
            url = (url or "").strip()
            if not _is_article(url) or (only_article and _kind(url) == "album" and "album_id" not in url):
                continue
            if url.split("#")[0] in hidden or _canon(url) in hidden:
                continue
            if kw and kw not in (title or "").lower() and kw not in url.lower():
                continue
            _merge(seen, url, (title or "").strip(), _chromium_ts(tv), prof)

    # 2) Favicons：实时性最好，但没有标题
    for db in favicon_dbs():
        prof = os.path.basename(os.path.dirname(db))
        rows = _copy_rows(
            db,
            "select m.page_url, max(b.last_updated) as t from icon_mapping m "
            "join favicon_bitmaps b on b.icon_id = m.icon_id "
            "where m.page_url like '%mp.weixin.qq.com%' "
            "group by m.page_url order by t desc limit ?", (max(limit, 400),))
        for url, tv in rows:
            url = (url or "").strip()
            if not _is_article(url) or (only_article and _kind(url) == "album" and "album_id" not in url):
                continue
            if url.split("#")[0] in hidden or _canon(url) in hidden:
                continue
            if kw and kw not in url.lower():
                continue
            _merge(seen, url, "", _chromium_ts(tv), prof)

    items = sorted(seen.values(), key=lambda x: -x["ts"])[:limit]
    # 合集页在图标库里同样没有标题，给个可读标签，避免全是一片「未取标题」
    for it in items:
        if not it.get("title") and it.get("kind") == "album":
            aid = ""
            try:
                aid = (parse_qs(urlsplit(it["url"]).query).get("album_id") or [""])[0]
            except Exception:
                pass
            it["title"] = "合集 #%s" % (aid or "—")
    return items


def delete(urls):
    """真正从本地微信记录里删除选中项（不是只取消勾选）

    同时清理 History / History.wxbak / Favicons。被微信独占的库会写失败，
    在 locked 里返回，提示用户先退出微信再试。
    """
    targets = {(u or "").strip() for u in (urls or []) if u}
    if not targets:
        return {"ok": False, "error": "没有要删除的记录"}
    canon = {_canon(u) for u in targets}
    # 微信常把 Favicons 独占锁住，写不进去；记一份"已删除"清单，
    # 保证删除后列表立刻干净，下次也过滤掉。能真删的仍会真删。
    hidden = _load_hidden()
    hidden |= {u.split("#")[0] for u in targets}
    _save_hidden(hidden)
    removed = 0
    locked = []

    def _hit(u):
        return u in targets or _canon(u) in canon

    # History / wxbak
    for db in history_dbs():
        try:
            con = sqlite3.connect(db, timeout=1.2)
            try:
                con.execute("pragma busy_timeout=1200")
                rows = con.execute(
                    "select rowid, url from urls where url like '%mp.weixin.qq.com%'").fetchall()
                ids = [rid for rid, u in rows if _hit(u or "")]
                if ids:
                    con.executemany("delete from urls where rowid=?", [(i,) for i in ids])
                    con.commit()
                    removed += len(ids)
            finally:
                con.close()
        except Exception:
            locked.append(os.path.basename(os.path.dirname(db)))

    # Favicons
    for db in favicon_dbs():
        try:
            con = sqlite3.connect(db, timeout=1.2)
            try:
                con.execute("pragma busy_timeout=1200")
                rows = con.execute(
                    "select id, page_url from icon_mapping "
                    "where page_url like '%mp.weixin.qq.com%'").fetchall()
                ids = [rid for rid, u in rows if _hit(u or "")]
                if ids:
                    con.executemany("delete from icon_mapping where id=?", [(i,) for i in ids])
                    con.commit()
                    removed += len(ids)
            finally:
                con.close()
        except Exception:
            locked.append(os.path.basename(os.path.dirname(db)))

    return {"ok": True, "removed": removed, "locked": sorted(set(locked)),
            "hidden": len(hidden)}


def available():
    return bool(history_dbs() or favicon_dbs())
