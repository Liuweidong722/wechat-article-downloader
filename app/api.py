# -*- coding: utf-8 -*-
"""前端 JS 与 Python 的桥接层"""
import csv
import datetime
import json
import os
import subprocess
import threading
import time
import traceback
import uuid
from collections import deque

from config import VERSION, load_config, save_config, data_dir
from core import db
from core.history import fetch_album
from core.taskq import Downloader
from core.wxparse import (WeChatError, fetch_article, new_session, normalize_url,
                          parse_params, pretty_time, resolve_account)

MAX_EVENTS = 800


class Jobs:
    """统一的后台任务管理"""

    def __init__(self):
        self.items = {}
        self.lock = threading.Lock()

    def start(self, kind, fn):
        jid = uuid.uuid4().hex[:10]
        with self.lock:
            self.items[jid] = {"id": jid, "kind": kind, "status": "running",
                               "progress": "", "percent": 0, "result": None,
                               "error": "", "t0": time.time()}
        def runner():
            j = self.items[jid]
            try:
                res = fn(j)
                j["result"] = res
                j["status"] = "done"
                j["percent"] = 100
            except Exception as e:
                j["error"] = str(e) or type(e).__name__
                j["status"] = "error"
                if os.environ.get("WXDL_DEBUG"):
                    j["trace"] = traceback.format_exc()
        threading.Thread(target=runner, daemon=True).start()
        return jid

    def get(self, jid):
        with self.lock:
            j = self.items.get(jid)
            if not j:
                return {"status": "missing"}
            out = dict(j)
            out.pop("t0", None)
            return out

    def prune(self, keep=40):
        with self.lock:
            if len(self.items) <= keep:
                return
            for k in sorted(self.items, key=lambda k: self.items[k]["t0"])[:len(self.items) - keep]:
                self.items.pop(k, None)


class Api:
    def __init__(self):
        db.init()
        self.cfg = load_config()
        self.events = deque(maxlen=MAX_EVENTS)
        self.ev_id = 0
        self.jobs = Jobs()
        self.dl = Downloader(self.cfg, log=self.log, on_progress=self._on_progress)
        self.last_history = []
        self._window = None   # 私有：pywebview 枚举公开属性建 JS 代理，挂 Window 会递归爆栈导致 api 全空
        self.mcp = None
        self.log("程序已启动 v%s" % VERSION)
        self.log("默认下载目录：%s" % self.cfg.get("out_dir"))
        # 上次开过 MCP 就接着开，避免配置写着「已启用」实际端口没监听
        if self.cfg.get("mcp_enabled"):
            r = self.mcp_toggle(True)
            if not r.get("ok"):
                self.log("MCP 自启动失败：%s" % r.get("error"), "warn")

    # ---------- 基础设施 ----------
    def log(self, msg, level="info"):
        self.ev_id += 1
        self.events.append({"id": self.ev_id, "type": "log", "level": level,
                            "text": "[%s] %s" % (time.strftime("%H:%M:%S"), msg),
                            "ts": time.time()})

    def _on_progress(self, st):
        self.ev_id += 1
        self.events.append({"id": self.ev_id, "type": "progress", "data": st})

    def get_events(self, after=0):
        return [e for e in list(self.events) if e["id"] > int(after or 0)]

    def state(self):
        return {
            "version": VERSION,
            "cfg": self.cfg,
            "db": db.stats(),
            "downloading": self.dl.state["running"],
        }

    def save_config(self, patch):
        for k, v in (patch or {}).items():
            if k == "formats" and isinstance(v, dict):
                self.cfg.setdefault("formats", {}).update(v)
            else:
                self.cfg[k] = v
        save_config(self.cfg)
        self.dl.cfg = self.cfg
        return {"ok": True, "cfg": self.cfg}

    def choose_dir(self):
        try:
            import webview
            win = self._window
            res = win.create_file_dialog(webview.FOLDER_DIALOG, directory=self.cfg.get("out_dir"))
            if res:
                path = res[0] if isinstance(res, (list, tuple)) else res
                self.cfg["out_dir"] = path
                save_config(self.cfg)
                return {"ok": True, "path": path}
        except Exception as e:
            return {"ok": False, "error": str(e)}
        return {"ok": False}

    def open_path(self, path=""):
        target = path or self.cfg.get("out_dir")
        try:
            os.makedirs(target, exist_ok=True)
            os.startfile(target)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def copy_text(self, text):
        """复制到剪贴板（纯 ctypes，64 位安全）"""
        from core.clip import set_clipboard
        ok, err = set_clipboard(text)
        return {"ok": True} if ok else {"ok": False, "error": err}

    # ---------- 链接解析 ----------
    def parse_links(self, text):
        urls = []
        for part in (text or "").replace("\r", "\n").split("\n"):
            part = part.strip()
            if not part:
                continue
            for m in part.split():
                u = m.strip()
                if "mp.weixin.qq.com" in u or u.startswith("http"):
                    urls.append(normalize_url(u))
        out = []
        for u in urls:
            p = parse_params(u)
            out.append({"url": u, "kind": p["kind"], "biz": p["biz"],
                        "album_id": p["album_id"]})
        return {"ok": True, "items": out, "count": len(out)}

    def get_biz(self, url):
        url = (url or "").strip()
        if not url:
            return {"ok": False, "error": "请先粘贴公众号文章链接"}
        sess = new_session()
        try:
            info = resolve_account(sess, url)
        except Exception as e:
            p = parse_params(url)
            if p["biz"]:
                name = db.get_account_name(p["biz"])
                return {"ok": True, "biz": p["biz"], "name": name or p["biz"],
                        "album_id": p["album_id"],
                        "warning": "已从链接识别 __biz，但公众号名称获取失败：%s" % e,
}
            return {"ok": False, "error": str(e)}
        biz = info["biz"]
        name = info.get("name") or db.get_account_name(biz)
        warning = ""
        if info.get("name"):
            db.set_account_name(biz, info["name"])
        elif not name:
            try:
                a = fetch_article(sess, url)
                name = a.account
                if name and name != "未知公众号":
                    db.set_account_name(biz, name)
            except Exception as e:
                warning = "已识别 __biz，公众号名称获取失败：%s" % e
        return {"ok": True, "biz": biz, "name": name or biz,
                "album_id": info.get("album_id") or "",
                "warning": warning,
}

    # ---------- 微信浏览记录（不需要密钥的采集通道） ----------
    def wx_history_scan(self, args=None):
        from core.wxhistory import scan, available, history_dbs, favicon_dbs
        if not available():
            return {"ok": False, "error": "没有找到微信内置浏览器的访问记录：请先在电脑版微信里打开一篇文章再试"}
        args = args or {}
        try:
            items = scan(limit=int(args.get("limit") or 300),
                         keyword=args.get("keyword") or "")
        except Exception as e:
            return {"ok": False, "error": "读取微信浏览记录失败：%s" % e}
        self.log("微信浏览记录：找到 %d 篇公众号文章（历史库 %d 个、图标库 %d 个）"
                 % (len(items), len(history_dbs()), len(favicon_dbs())))
        return {"ok": True, "items": items, "count": len(items),
                "dbs": len(history_dbs()), "favicons": len(favicon_dbs())}

    def wx_history_titles(self, urls=None):
        """给没有标题的记录补标题（小批量抓页面 title，失败就保持空）

        微信对连续抓取会返回 18KB 左右的验证页，所以只补前 8 条、并发 3，
        抓不到不影响导入和下载 —— 下载时会正常解析标题。
        """
        import html as htmlmod
        import re as _re
        from concurrent.futures import ThreadPoolExecutor
        urls = [u for u in (urls or []) if isinstance(u, str) and u.startswith("http")][:8]
        if not urls:
            return {"ok": True, "titles": {}}

        def one(u):
            try:
                s = new_session()
                s.trust_env = False          # 直接连，别被系统代理拖住
                r = s.get(u, timeout=5,
                          headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                                "AppleWebKit/537.36 (KHTML, like Gecko) "
                                                "Chrome/120.0 Safari/537.36",
                                   "Referer": "https://mp.weixin.qq.com/"})
                r.encoding = "utf-8"
                txt = r.text or ""
                if "og:title" not in txt and len(txt) < 40000:
                    return u, ""
                m = _re.search(r'<meta[^>]+property=["\']og:title["\'][^>]*content=["\']([^"\']+)', txt)
                if not m:
                    m = _re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*property=["\']og:title', txt)
                if not m:
                    m = _re.search(r"<title>(.*?)</title>", txt, re.S)
                t = htmlmod.unescape(m.group(1)).strip() if m else ""
                t = _re.sub(r"\s*[-_–|]\s*微信公众平台\s*$", "", t).strip()
                return u, t
            except Exception:
                return u, ""

        with ThreadPoolExecutor(max_workers=3) as ex:
            res = dict(ex.map(one, urls))
        return {"ok": True, "titles": {k: v for k, v in res.items() if v}}

    def wx_history_delete(self, urls=None):
        """真正删除微信本地浏览记录（History / wxbak / Favicons）"""
        from core.wxhistory import delete
        if isinstance(urls, str):
            urls = [urls]
        r = delete(urls or [])
        if r.get("ok"):
            self.log("已从微信记录中删除 %d 条" % r.get("removed", 0))
            if r.get("locked"):
                self.log("有 %d 个数据库正被微信占用，未能删除；退出电脑版微信后再试一次"
                         % len(r["locked"]), "warn")
        return r

    # ---------- 历史文章 / 在线采集 ----------
    def album_fetch(self, args):
        def fn(job):
            url = (args or {}).get("url") or args.get("album_id")
            biz = (args or {}).get("biz")
            aid = (args or {}).get("album_id")
            sess = new_session()
            def on_page(p, n, total):
                job["progress"] = "第 %d 页，已取 %d 篇" % (p, n)
            res = fetch_album(sess, url or biz, aid, on_page=on_page,
                              should_stop=lambda: self.dl.stop_event.is_set())
            db.upsert_articles(res.get("title") or biz, res["items"])
            for it in res["items"]:
                it["downloaded"] = db.is_downloaded(it["biz"], it["mid"], it["idx"])
                it["date"] = pretty_time(it["publish_ts"])
            self.last_history = res["items"]
            self.log("合集采集完成：%d 篇" % len(res["items"]))
            return res
        return {"ok": True, "job": self.jobs.start("album", fn)}

    # ---------- 下载 ----------
    def download_job(self, items, out_dir=None):
        if not items:
            raise WeChatError("没有可下载的文章")
        for it in items:
            it["cred"] = {}
        return self.dl.run(items, out_dir=out_dir)

    def start_download(self, args):
        items = (args or {}).get("items") or []
        url_text = (args or {}).get("urls") or ""
        out_dir = (args or {}).get("out_dir") or self.cfg.get("out_dir")
        if url_text and not items:
            items = self.parse_links(url_text)["items"]
        if self.dl.state["running"]:
            return {"ok": False, "error": "已有任务在运行"}
        if not items:
            return {"ok": False, "error": "没有可下载的文章"}
        skip = self.cfg.get("skip_downloaded", True)
        if skip:
            keep = []
            for it in items:
                p = parse_params(it.get("url", ""))
                if p["mid"] and db.is_downloaded(p["biz"], p["mid"], p["idx"]):
                    continue
                keep.append(it)
            if len(keep) != len(items):
                self.log("跳过已下载 %d 篇" % (len(items) - len(keep)))
            items = keep
        if not items:
            return {"ok": False, "error": "全部文章均已下载过"}
        args_items = items

        def fn(job):
            def prog(st):
                job["percent"] = int(st["done"] * 100 / max(1, st["total"]))
                job["progress"] = "%d/%d · %s" % (st["done"], st["total"], st["current"])
            # 合集链接先展开成文章列表
            expanded, seen = [], set()
            for it in args_items:
                is_album = it.get("kind") == "album" or (
                    not it.get("mid") and (it.get("album_id") or "appmsgalbum" in (it.get("url") or "")))
                if is_album:
                    job["progress"] = "正在解析合集…"
                    try:
                        res = fetch_album(new_session(), it["url"],
                                          should_stop=lambda: self.dl.stop_event.is_set())
                        self.log("合集《%s》共 %d 篇" % (res.get("title") or "", len(res["items"])))
                        for a in res["items"]:
                            k = (a["mid"], a["idx"])
                            if k not in seen:
                                seen.add(k)
                                expanded.append(a)
                    except Exception as e:
                        self.log("合集解析失败：%s" % e)
                else:
                    p = parse_params(it.get("url", ""))
                    k = (p["mid"] or it.get("url"), p["idx"] or "1")
                    if k not in seen:
                        seen.add(k)
                        expanded.append(it)
            if not expanded:
                raise WeChatError("没有可下载的文章（合集为空或链接无效）")
            old = self.dl.on_progress
            self.dl.on_progress = lambda st: (old(st), prog(st))
            try:
                return self.download_job(expanded, out_dir)
            finally:
                self.dl.on_progress = old
        jid = self.jobs.start("download", fn)
        return {"ok": True, "job": jid, "count": len(items)}

    def pause_download(self):
        self.dl.pause()
        return {"ok": True, "state": dict(self.dl.state)}

    def resume_download(self):
        self.dl.resume()
        return {"ok": True, "state": dict(self.dl.state)}

    def stop_download(self):
        self.dl.stop()
        return {"ok": True, "state": dict(self.dl.state)}

    def job_status(self, jid):
        self.jobs.prune()
        return self.jobs.get(jid)

    # ---------- 数据导出 ----------
    def export_table(self, args):
        items = (args or {}).get("items") or self.last_history
        if not items:
            return {"ok": False, "error": "没有数据可导出"}
        fmt = ((args or {}).get("format") or "xlsx").lower()
        out_dir = self.cfg.get("out_dir")
        os.makedirs(out_dir, exist_ok=True)
        name = "%s_公众号文章数据_%s" % (((args or {}).get("name") or "导出"),
                                        time.strftime("%Y%m%d_%H%M%S"))
        name = "".join(ch for ch in name if ch not in '\\/:*?"<>|')
        cols = ["标题", "公众号", "发布时间", "阅读量", "点赞", "是否原创", "链接", "摘要", "已下载"]
        rows = []
        for i, it in enumerate(items, 1):
            rows.append([it.get("title", ""), it.get("account") or (args or {}).get("name") or "",
                         pretty_time(it.get("publish_ts")) or it.get("date", ""),
                         it.get("read_num"), it.get("like_num"),
                         "是" if it.get("original") else "",
                         it.get("url", ""), (it.get("digest") or "").replace("\n", " "),
                         "是" if it.get("downloaded") else ""])
        if fmt == "csv":
            path = os.path.join(out_dir, name + ".csv")
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows(rows)
        else:
            try:
                from openpyxl import Workbook
                from openpyxl.styles import Font, Alignment, PatternFill
                wb = Workbook()
                ws = wb.active
                ws.title = "文章数据"
                ws.append(cols)
                for c in ws[1]:
                    c.font = Font(bold=True, color="FFFFFF")
                    c.fill = PatternFill("solid", fgColor="4F8CFF")
                    c.alignment = Alignment(horizontal="center")
                for r in rows:
                    ws.append(r)
                widths = [60, 18, 18, 10, 8, 10, 70, 40, 10]
                for i, w_ in enumerate(widths, 1):
                    ws.column_dimensions[chr(64 + i)].width = w_
                ws.freeze_panes = "A2"
                path = os.path.join(out_dir, name + ".xlsx")
                wb.save(path)
            except Exception as e:
                return {"ok": False, "error": "生成表格失败：%s" % e}
        self.log("数据已导出：%s" % path)
        return {"ok": True, "path": path, "count": len(rows)}

    # ---------- MCP ----------
    def mcp_toggle(self, enable):
        from core.mcp import McpServer
        if enable:
            if self.mcp:
                return {"ok": True, "msg": "已启动"}
            self.mcp = McpServer(self, port=int(self.cfg.get("mcp_port", 4545)))
            ok, msg = self.mcp.start()
            if not ok:
                self.mcp = None
                return {"ok": False, "error": msg}
            self.cfg["mcp_enabled"] = True
            save_config(self.cfg)
            self.log("MCP 服务已启动：http://127.0.0.1:%d/mcp" % int(self.cfg.get("mcp_port", 4545)))
            return {"ok": True, "msg": "MCP 已启动"}
        if self.mcp:
            self.mcp.stop()
            self.mcp = None
        self.cfg["mcp_enabled"] = False
        save_config(self.cfg)
        return {"ok": True, "msg": "MCP 已停止"}

    def shutdown(self):
        if self.mcp:
            try:
                self.mcp.stop()
            except Exception:
                pass
