# -*- coding: utf-8 -*-
"""下载任务调度：批量下载、并发、暂停/停止、进度回调"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from core import db
from core.exporter import ArticleWriter
from config import UA
from core.wxparse import (WeChatError, fetch_article, fetch_comments, new_session,
                          sanitize)


class Downloader:
    def __init__(self, cfg, log=None, on_progress=None):
        self.cfg = cfg
        self.log = log or (lambda *_: None)
        self.on_progress = on_progress or (lambda *_: None)
        self.pause_event = threading.Event()
        self.pause_event.set()
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.state = {"running": False, "total": 0, "done": 0, "ok": 0, "fail": 0,
                      "current": "", "started": 0, "finished": 0, "error": "",
                      "last_error": ""}

    # ---------- 控制 ----------
    def pause(self):
        self.pause_event.clear()
        self.state["paused"] = True
        self.log("已暂停")

    def resume(self):
        self.pause_event.set()
        self.state["paused"] = False
        self.log("继续下载")

    def stop(self):
        self.stop_event.set()
        self.pause_event.set()
        self.log("正在停止…")

    def _tick(self):
        with self.lock:
            self.on_progress(dict(self.state))

    # ---------- 单篇 ----------
    def download_one(self, session, item, out_dir) -> dict:
        url = item.get("url")
        article = fetch_article(session, url, cred=item.get("cred"))
        if not article.publish_ts and item.get("publish_ts"):
            article.publish_ts = int(item["publish_ts"])
        if item.get("read_num") is not None:
            article.read_num = item.get("read_num")
        if item.get("like_num") is not None:
            article.like_num = item.get("like_num")
        writer = ArticleWriter(session, article, out_dir, self.cfg, self.log)
        if self.cfg.get("download_comments"):
            try:
                cred = item.get("cred") or {}
                writer.comments = fetch_comments(
                    session, article.biz, article.mid, article.idx, article.comment_id,
                    key=cred.get("key", ""), uin=cred.get("uin", ""),
                    pass_ticket=cred.get("pass_ticket", ""))
                if writer.comments:
                    self.log("评论 %d 条" % len(writer.comments))
            except Exception as e:
                self.log("评论获取失败：%s" % e)
        files = writer.export(self.cfg.get("formats") or {"HTML": True})
        if files:
            db.mark_downloaded(article.biz, article.mid, article.idx, files[0])
        return {"title": article.title, "files": files, "account": article.account,
                "biz": article.biz, "mid": article.mid, "idx": article.idx}

    # ---------- 批量 ----------
    def run(self, items, out_dir=None):
        """items: [{url,title,publish_ts,...}]，返回统计"""
        if self.state["running"]:
            return {"error": "任务进行中"}
        out_dir = out_dir or self.cfg.get("out_dir")
        os.makedirs(out_dir, exist_ok=True)
        self.stop_event.clear()
        self.pause_event.set()
        self.state.update({"running": True, "total": len(items), "done": 0, "ok": 0,
                           "fail": 0, "started": time.time(), "finished": 0,
                           "error": "", "last_error": "", "paused": False,
                           "results": []})
        self._tick()

        def worker(item):
            if self.stop_event.is_set():
                return
            self.pause_event.wait()
            if self.stop_event.is_set():
                return
            title = item.get("title") or item.get("url", "")
            with self.lock:
                self.state["current"] = title[:60]
            self._tick()
            session = new_session()
            # 用微信内置浏览器的 UA：不少号对普通 Chrome UA 直接回「环境异常/验证」页，
            # 表现为"未能解析到正文"，换个 UA 就能正常拿到正文
            session.headers.update({"User-Agent": UA,
                                    "Referer": "https://mp.weixin.qq.com/"})
            for attempt in range(int(self.cfg.get("retry", 2)) + 1):
                try:
                    res = self.download_one(session, item, out_dir)
                    with self.lock:
                        self.state["ok"] += 1
                        self.state["done"] += 1
                        try:
                            self.state["results"].append(
                                {"title": res.get("title") or title[:80],
                                 "files": res.get("files") or []})
                        except Exception:
                            pass
                    self.log("✔ %s" % title[:50])
                    self._tick()
                    return res
                except WeChatError as e:
                    err = str(e)
                except Exception as e:
                    err = "%s: %s" % (type(e).__name__, e)
                if attempt < int(self.cfg.get("retry", 2)):
                    time.sleep(3.0)
            with self.lock:
                self.state["fail"] += 1
                self.state["done"] += 1
                self.state["last_error"] = err
            self.log("[失败] %s —— %s" % (title[:40], err))
            self._tick()

        threads = max(1, int(self.cfg.get("threads", 2)))
        interval = float(self.cfg.get("interval", 2.0))
        try:
            with ThreadPoolExecutor(max_workers=threads) as pool:
                futures = []
                for it in items:
                    if self.stop_event.is_set():
                        break
                    futures.append(pool.submit(worker, it))
                    if interval > 0:
                        for _ in range(int(interval * 10)):
                            if self.stop_event.is_set():
                                break
                            time.sleep(0.1)
                for f in futures:
                    try:
                        f.result()
                    except Exception:
                        pass
        finally:
            with self.lock:
                self.state["running"] = False
                self.state["finished"] = time.time()
                self.state["current"] = ""
            self._tick()
            self.log("任务结束：成功 %d，失败 %d" % (self.state["ok"], self.state["fail"]))
        return dict(self.state)
