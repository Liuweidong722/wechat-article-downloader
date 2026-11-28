# -*- coding: utf-8 -*-
"""内置 MCP 服务（HTTP JSON-RPC / Streamable HTTP），把下载器的可用能力暴露给 AI 客户端

设计原则：工具只暴露 5.1.6 之后**确实能跑通**的通道
  · 单篇下载（含合集链接展开）
  · 合集解析 / 合集下载（不需要密钥）
  · 从微信记录导入（读本机浏览器记录，不需要密钥）
  · 导出表格
新版微信（4.x）拿不到 key，所以不再提供「启动密钥捕获」这类会空转的入口。
"""
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingMixIn, TCPServer

try:
    from config import VERSION
except Exception:                       # 打包环境异常时也不至于起不来
    VERSION = "5.1.7"

DEFAULT_WAIT = 600                      # 单次工具调用默认最多等 10 分钟
_POLL = 0.5                             # 轮询间隔（秒）


def _tools():
    return [
        {
            "name": "download_article",
            "description": ("下载单篇公众号文章（也接受合集链接，会自动展开后批量下）。"
                            "输出 HTML/Word/PDF 等由界面里的格式设置决定，返回文件清单。"),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "文章或合集链接；多篇用换行分隔"},
                    "out_dir": {"type": "string", "description": "可选，指定这次下载的目录"},
                    "wait": {"type": "boolean", "description": "是否等下载结束再返回，默认 true"},
                    "timeout": {"type": "integer", "description": "等待秒数，默认 600"},
                },
                "required": ["url"],
            },
        },
        {
            "name": "list_album",
            "description": "只解析合集（不下载），返回合集标题与文章篇数、前若干篇标题，用于先看清内容。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "合集链接（含 album_id）"},
                    "preview": {"type": "integer", "description": "返回多少条标题样例，默认 10"},
                },
                "required": ["url"],
            },
        },
        {
            "name": "download_album",
            "description": "解析并下载整个合集（不需要微信密钥）。",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "合集链接"},
                    "limit": {"type": "integer", "description": "可选，只下前 N 篇"},
                    "out_dir": {"type": "string", "description": "可选，指定下载目录"},
                    "wait": {"type": "boolean", "description": "是否等下载结束，默认 true"},
                    "timeout": {"type": "integer", "description": "等待秒数，默认 600"},
                },
                "required": ["url"],
            },
        },
        {
            "name": "list_wechat_history",
            "description": ("从微信记录导入：读取本机微信内置浏览器的访问记录，列出你打开过的公众号文章。"
                            "不需要密钥、不改系统设置。可按关键词过滤。"),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "可选，按标题或链接过滤"},
                    "limit": {"type": "integer", "description": "最多返回多少条，默认 50"},
                },
            },
        },
        {
            "name": "download_wechat_history",
            "description": ("把微信记录里的文章批量下载下来。不给 urls 时按 keyword/limit 筛选后下载；"
                            "给了 urls 就只下这几条。"),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "可选，按标题或链接过滤"},
                    "limit": {"type": "integer", "description": "本次最多下载多少篇，默认 10"},
                    "urls": {"type": "array", "items": {"type": "string"},
                             "description": "可选，精确指定要下的文章链接"},
                    "out_dir": {"type": "string", "description": "可选，指定下载目录"},
                    "wait": {"type": "boolean", "description": "是否等下载结束，默认 true"},
                    "timeout": {"type": "integer", "description": "等待秒数，默认 600"},
                },
            },
        },
        {
            "name": "export_article_data",
            "description": "把界面里已采集/已下载的文章清单导出成 CSV 或 XLSX 表格。",
            "inputSchema": {
                "type": "object",
                "properties": {"format": {"type": "string", "enum": ["csv", "xlsx"],
                                          "description": "默认 xlsx"}},
            },
        },
        {
            "name": "job_status",
            "description": "查询后台任务进度（wait=false 时拿到的 job_id 可以在这里轮询）。",
            "inputSchema": {
                "type": "object",
                "properties": {"job_id": {"type": "string"}},
                "required": ["job_id"],
            },
        },
    ]


TOOLS = _tools()


class _H(BaseHTTPRequestHandler):
    api = None
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    # ---------- 响应 ----------
    def _sse(self, obj, sid=""):
        body = ("event: message\ndata: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        if sid:
            self.send_header("Mcp-Session-Id", sid)
        self.end_headers()
        self.wfile.write(body)

    def _send(self, obj, code=200, sid=""):
        if getattr(self, "_want_sse", False):
            return self._sse(obj, sid)
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if sid:
            self.send_header("Mcp-Session-Id", sid)
        self.end_headers()
        self.wfile.write(body)

    def _empty(self, code=202):
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---------- 路由 ----------
    def do_GET(self):
        if "text/event-stream" in (self.headers.get("Accept") or ""):
            return self._send({"error": "不支持服务端推送流，请用 POST"}, 405)
        self._want_sse = False
        self._send({"ok": True, "server": "wechatDownloader-mcp", "version": VERSION,
                    "endpoint": "http://127.0.0.1:%d/mcp" % self.server.server_address[1],
                    "tools": [t["name"] for t in TOOLS]})

    def do_DELETE(self):
        # Streamable HTTP 的会话结束请求，本地服务不需要会话状态
        self._empty(200)

    def do_POST(self):
        self._want_sse = "text/event-stream" in (self.headers.get("Accept") or "")
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) or b"{}"
            req = json.loads(raw)
        except Exception:
            return self._send({"jsonrpc": "2.0", "id": None,
                               "error": {"code": -32700, "message": "parse error"}})
        if isinstance(req, list):                     # 批量请求
            return self._send([self._handle_one(x) or {} for x in req])
        resp = self._handle_one(req)
        if resp is None:                              # 通知类，无需响应
            return self._empty(202)
        sid = resp.pop("_sid", "")
        self._send(resp, sid=sid)
        return None

    # ---------- JSON-RPC ----------
    def _handle_one(self, req):
        if not isinstance(req, dict):
            return {"jsonrpc": "2.0", "id": None,
                    "error": {"code": -32600, "message": "invalid request"}}
        rid = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}
        if rid is None and method.startswith("notifications/"):
            return None
        try:
            if method == "initialize":
                out = {"jsonrpc": "2.0", "id": rid, "result": {
                    "protocolVersion": params.get("protocolVersion") or "2024-11-05",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "wechatDownloader", "version": VERSION},
                    "instructions": ("本机微信公众号下载器的本地服务。"
                                     "批量下载用 download_wechat_history 或 download_album，"
                                     "都不需要微信密钥。"),
                }}
                out["_sid"] = uuid.uuid4().hex
                return out
            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
            if method == "tools/call":
                name = params.get("name")
                args = params.get("arguments") or {}
                try:
                    text, is_err = self._call(name, args), False
                except Exception as e:
                    text, is_err = "调用失败：%s" % (str(e) or type(e).__name__), True
                return {"jsonrpc": "2.0", "id": rid, "result": {
                    "content": [{"type": "text", "text": text}], "isError": is_err}}
            if method == "ping":
                return {"jsonrpc": "2.0", "id": rid, "result": {}}
            if method == "resources/list":
                return {"jsonrpc": "2.0", "id": rid, "result": {"resources": []}}
            if method == "prompts/list":
                return {"jsonrpc": "2.0", "id": rid, "result": {"prompts": []}}
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32601, "message": "method not found: %s" % method}}
        except Exception as e:
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": -32603, "message": str(e)}}

    # ---------- 工具实现 ----------
    def _wait(self, jid, timeout):
        """等后台任务结束；超时返回当前进度而不是报错"""
        api = self.api
        deadline = time.time() + max(5, int(timeout or DEFAULT_WAIT))
        last = {}
        while time.time() < deadline:
            last = api.job_status(jid) or {}
            if last.get("status") in ("done", "error", "missing"):
                return last
            time.sleep(_POLL)
        return {"id": jid, "status": "running", "progress": last.get("progress", ""),
                "note": "还在下载，用 job_status 继续查（job_id=%s）" % jid}

    def _job_result(self, jid, timeout, out_dir=None):
        st = self._wait(jid, timeout)
        out = {"job_id": jid, "status": st.get("status"),
               "progress": st.get("progress", "")}
        if st.get("error"):
            out["error"] = st["error"]
        res = st.get("result")
        if isinstance(res, dict):
            num = lambda k: res.get(k) if isinstance(res.get(k), int) else 0
            out["ok_count"] = num("ok")
            out["fail_count"] = num("fail")
            out["total"] = num("total")
            if st.get("status") == "done" and (out["ok_count"] or out["fail_count"]):
                out["summary"] = "成功 %d 篇，失败 %d 篇" % (out["ok_count"], out["fail_count"])
            items = res.get("results") or res.get("items") or []
            files = []
            titles = []
            if isinstance(items, list):
                for it in items[:300]:
                    if isinstance(it, dict):
                        if it.get("title"):
                            titles.append(it["title"])
                        fl = it.get("files") or []
                        if isinstance(fl, list):
                            files.extend([f for f in fl if isinstance(f, str)])
                    elif isinstance(it, str):
                        files.append(it)
            if files:
                out["files"] = files[:300]
            if titles:
                out["titles"] = titles[:80]
            out["download_dir"] = out_dir or self.api.cfg.get("out_dir")
            if res.get("error"):
                out["error"] = res["error"]
            if res.get("last_error"):
                out["last_error"] = res["last_error"]
        elif isinstance(res, str):
            out["result"] = res[:2000]
        return out

    def _call(self, name, args):
        api = self.api
        args = args or {}

        if name in ("download_article", "download_album"):
            urls = (args.get("url") or "").strip()
            if not urls:
                raise ValueError("缺少 url")
            if name == "download_album" and args.get("limit"):
                # 合集限篇：先解析，取前 N 篇再下
                jid = (api.album_fetch({"url": urls}) or {}).get("job")
                st = self._wait(jid, args.get("timeout"))
                if st.get("status") != "done":
                    raise ValueError(st.get("error") or "合集解析未完成")
                items = (st.get("result") or {}).get("items") or []
                n = max(1, int(args["limit"]))
                items = items[:n]
                if not items:
                    raise ValueError("合集里没有解析到文章")
                r = api.start_download({"items": items, "out_dir": args.get("out_dir")})
                if not r.get("ok"):
                    raise ValueError(r.get("error") or "下载启动失败")
                out = self._job_result(r["job"], args.get("timeout"), args.get("out_dir"))
                out["album_count"] = len(items)
                return json.dumps(out, ensure_ascii=False)
            r = api.start_download({"urls": urls, "out_dir": args.get("out_dir")})
            if not r.get("ok"):
                raise ValueError(r.get("error") or "下载启动失败")
            if args.get("wait") is False:
                return json.dumps({"started": True, "job_id": r["job"],
                                   "count": r.get("count"),
                                   "hint": "用 job_status 查进度"},
                                  ensure_ascii=False)
            return json.dumps(self._job_result(r["job"], args.get("timeout"), args.get("out_dir")),
                              ensure_ascii=False)

        if name == "list_album":
            url = (args.get("url") or "").strip()
            if not url:
                raise ValueError("缺少 url")
            r = api.album_fetch({"url": url})
            st = self._wait(r.get("job"), args.get("timeout") or 180)
            if st.get("status") != "done":
                raise ValueError(st.get("error") or "合集解析失败")
            res = st.get("result") or {}
            items = res.get("items") or []
            n = max(1, min(100, int(args.get("preview") or 10)))
            return json.dumps({
                "ok": True,
                "album": res.get("title") or "",
                "count": len(items),
                "preview": [{"title": a.get("title", ""),
                             "date": a.get("date", ""),
                             "url": a.get("url", "")} for a in items[:n]],
            }, ensure_ascii=False)

        if name in ("list_wechat_history", "download_wechat_history"):
            kw = (args.get("keyword") or "").strip()
            limit = int(args.get("limit") or (50 if name == "list_wechat_history" else 10))
            scan = api.wx_history_scan({"limit": max(limit, 300), "keyword": kw})
            if not scan.get("ok"):
                raise ValueError(scan.get("error") or "读取微信记录失败")
            items = scan.get("items") or []
            if name == "list_wechat_history":
                shown = items[:limit]
                # 实时记录（图标库）只存 URL，给前几条补一下标题；微信会限流，补不到不影响
                missing = [it["url"] for it in shown if not it.get("title") and it.get("url")]
                if missing and len(shown) <= 60:
                    try:
                        got = (api.wx_history_titles(missing[:8]) or {}).get("titles") or {}
                        for it in shown:
                            if not it.get("title") and got.get(it.get("url")):
                                it["title"] = got[it["url"]]
                    except Exception:
                        pass
                return json.dumps({
                    "ok": True, "count": len(items), "sources": scan.get("dbs"),
                    "items": [{"title": it.get("title") or "(未取标题，下载时会自动识别)",
                               "time": it.get("time", ""),
                               "url": it.get("url", "")} for it in shown],
                }, ensure_ascii=False)

            urls = [u for u in (args.get("urls") or []) if isinstance(u, str) and u]
            if urls:
                picked = [it for it in items if it.get("url") in set(urls)] or \
                         [{"url": u} for u in urls]
            else:
                if not items:
                    raise ValueError("微信记录里没有匹配的文章（先在电脑版微信里打开几篇）")
                picked = items[:max(1, limit)]
            r = api.start_download({"items": picked, "out_dir": args.get("out_dir")})
            if not r.get("ok"):
                raise ValueError(r.get("error") or "下载启动失败")
            if args.get("wait") is False:
                return json.dumps({"started": True, "job_id": r["job"],
                                   "count": r.get("count"),
                                   "hint": "用 job_status 查进度"}, ensure_ascii=False)
            out = self._job_result(r["job"], args.get("timeout"), args.get("out_dir"))
            out["picked"] = len(picked)
            return json.dumps(out, ensure_ascii=False)

        if name == "export_article_data":
            res = api.export_table({"format": args.get("format") or "xlsx"})
            return json.dumps(res, ensure_ascii=False)

        if name == "job_status":
            jid = (args.get("job_id") or "").strip()
            if not jid:
                raise ValueError("缺少 job_id")
            return json.dumps(api.job_status(jid), ensure_ascii=False, default=str)

        raise ValueError("unknown tool: %s" % name)


class _Srv(ThreadingMixIn, TCPServer):
    allow_reuse_address = True
    daemon_threads = True


class McpServer:
    def __init__(self, api, port=4545):
        self.api = api
        self.port = int(port)
        self.httpd = None

    def start(self):
        handler = type("H2", (_H,), {"api": self.api})
        try:
            self.httpd = _Srv(("127.0.0.1", self.port), handler)
        except OSError as e:
            return False, "端口 %d 被占用：%s" % (self.port, e)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return True, "ok"

    def stop(self):
        if self.httpd:
            try:
                self.httpd.shutdown()
                self.httpd.server_close()
            except Exception:
                pass
            self.httpd = None
