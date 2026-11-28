# -*- coding: utf-8 -*-
"""微信公众号文章抓取与解析"""
import json
import os
import re
import time
from urllib.parse import parse_qs, unquote, urlparse

import requests
import urllib3
from lxml import etree, html as lhtml

from config import UA

urllib3.disable_warnings()

HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    s.verify = False
    return s


class WeChatError(Exception):
    pass


def normalize_url(url: str) -> str:
    url = (url or "").strip().strip('"\'')
    url = url.replace("&amp;", "&").replace("&quot;", '"')
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith("http://"):
        url = "https://" + url[7:]
    return url


def parse_params(url: str) -> dict:
    """解析文章/合集链接参数"""
    url = normalize_url(url)
    q = parse_qs(urlparse(url).query)
    def g(k):
        v = q.get(k) or [""]
        return v[0]
    info = {
        "url": url,
        "biz": g("__biz"),
        "mid": g("mid") or g("appmsgid"),
        "idx": g("idx") or g("itemidx") or "1",
        "sn": g("sn"),
        "album_id": g("album_id") or g("cur_album_id"),
        "chksm": g("chksm"),
        "key": g("key"),
        "uin": g("uin"),
        "pass_ticket": g("pass_ticket"),
        "kind": "article",
    }
    if "appmsgalbum" in url or info["album_id"]:
        info["kind"] = "album"
    elif not info["biz"] and "/s/" in url:
        info["kind"] = "short"
    return info


def _js_var(text: str, name: str):
    """提取 var name = "..." / '...' 形式变量"""
    m = re.search(r"var\s+%s\s*=\s*(['\"])(.*?)\1" % re.escape(name), text, re.S)
    if m:
        return m.group(2)
    m = re.search(r"%s\s*[:=]\s*(['\"])(.*?)\1" % re.escape(name), text, re.S)
    if m:
        return m.group(2)
    return ""


def _clean_text(s: str) -> str:
    if not s:
        return ""
    s = s.replace("\\/", "/").replace("\\x26", "&").replace("\\x3d", "=")
    s = s.replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")
    s = s.replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " ")
    return s.strip()


# ---------------- __biz / 公众号名 反解 ----------------
_BIZ_OK = re.compile(r"^[A-Za-z0-9=+/%_\-]{6,64}$")

_BIZ_PATTERNS = [
    r"__biz=([^\"'&\s<>\\]+)",
    r"var\s+biz\s*=\s*[\"']([^\"']+)[\"']",
    r"var\s+biz\s*=\s*[\"']{2}\s*\|\|\s*[\"']([^\"']+)[\"']",
    r"\"__biz\"\s*:\s*\"([^\"]+)\"",
    r"data-biz=[\"']([^\"']+)[\"']",
    r"biz\s*[:=]\s*[\"']([A-Za-z0-9=+/%_\-]{6,})[\"']",
]


def biz_from_html(text: str) -> str:
    """从文章页 HTML 里反解公众号 __biz（短链必须走这条路）"""
    if not text:
        return ""
    for pat in _BIZ_PATTERNS:
        for m in re.finditer(pat, text):
            v = unquote(_clean_text(m.group(1)))
            if _BIZ_OK.match(v) and not v.isdigit():
                return v
    return ""


def account_from_html(text: str) -> str:
    if not text:
        return ""
    for pat in (r"var\s+nickname\s*=\s*(?:htmlDecode\(\s*)?[\"']([^\"']+)[\"']",
                r"var\s+nick_name\s*=\s*[\"']([^\"']+)[\"']",
                r"nickname\s*[:=]\s*[\"']([^\"']+)[\"']",
                r'property="og:article:author"\s+content="([^"]*)"',
                r'id="js_name"[^>]*>\s*([^<]+?)\s*<'):
        m = re.search(pat, text)
        if m:
            v = _clean_text(m.group(1))
            if v:
                return v
    return ""


def album_from_html(text: str) -> str:
    if not text:
        return ""
    m = re.search(r"(?:cur_album_id|album_id)[\"']?\s*[:=]\s*[\"']?(\d{8,})", text)
    return m.group(1) if m else ""


def mid_from_html(text: str) -> str:
    if not text:
        return ""
    m = re.search(r"mid=(\d{6,})", text) or re.search(r"var\s+mid\s*=\s*\"?(\d{6,})", text)
    return m.group(1) if m else ""


def resolve_biz(session, url: str, html_text: str = ""):
    """拿到链接对应公众号的 __biz；短链会自动抓页面反解。

    返回 (biz, html_text)
    """
    url = normalize_url(url)
    p = parse_params(url)
    biz = p["biz"]
    if biz:
        return biz, html_text
    html_text = html_text or fetch_html(session, url)
    biz = biz_from_html(html_text)
    if not biz:
        raise WeChatError(
            "这条链接里没有公众号标识（__biz）。\n"
            "请改用电脑浏览器打开该文章，复制地址栏里带 __biz= 的完整链接；"
            "或直接粘贴该公众号任意一篇已发布文章的链接。")
    return biz, html_text


def resolve_account(session, url: str):
    """链接 -> {biz, name, title, album_id}，短链会自动抓页面"""
    url = normalize_url(url)
    p = parse_params(url)
    html_text = ""
    biz = p["biz"]
    if not biz:
        html_text = fetch_html(session, url)
        biz = biz_from_html(html_text)
        if not biz:
            raise WeChatError(
                "这条链接里没有公众号标识（__biz）。\n"
                "请改用电脑浏览器打开该文章，复制地址栏里带 __biz= 的完整链接；"
                "或直接粘贴该公众号任意一篇已发布文章的链接。")
    return {
        "url": url,
        "biz": biz,
        "name": account_from_html(html_text) if html_text else "",
        "album_id": p["album_id"] or (album_from_html(html_text) if html_text else ""),
        "mid": p["mid"] or (mid_from_html(html_text) if html_text else ""),
        "html": html_text,
    }


def sanitize(name: str, maxlen: int = 80) -> str:
    """Windows 文件名安全化"""
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name or "").strip()
    name = re.sub(r"\s+", " ", name)
    name = name.strip(". ")
    if len(name) > maxlen:
        name = name[:maxlen].rstrip()
    return name or "untitled"


def fmt_time(ts) -> str:
    try:
        ts = int(ts)
    except Exception:
        return ""
    if ts <= 0:
        return ""
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def pretty_time(ts) -> str:
    try:
        ts = int(ts)
    except Exception:
        return ""
    if ts <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


class Article:
    def __init__(self):
        self.title = ""
        self.account = ""
        self.author = ""
        self.publish_ts = 0
        self.cover = ""
        self.content_html = ""
        self.source_url = ""
        self.biz = ""
        self.mid = ""
        self.idx = "1"
        self.sn = ""
        self.original = False
        self.digest = ""
        self.images = []      # [(remote_url, local_name)]
        self.videos = []      # [(vid, name)]
        self.audios = []      # [(fileid, name)]
        self.comment_id = ""
        self.read_num = None
        self.like_num = None
        self.wow_num = None

    @property
    def date_str(self) -> str:
        return fmt_time(self.publish_ts) or time.strftime("%Y-%m-%d")

    def to_dict(self) -> dict:
        return {
            "title": self.title, "account": self.account, "author": self.author,
            "publish_ts": self.publish_ts, "date": self.date_str,
            "date_time": pretty_time(self.publish_ts),
            "cover": self.cover, "url": self.source_url, "biz": self.biz,
            "mid": self.mid, "idx": self.idx, "sn": self.sn,
            "original": self.original, "digest": self.digest,
            "read_num": self.read_num, "like_num": self.like_num,
            "wow_num": self.wow_num, "comment_id": self.comment_id,
        }


VERIFY_HINTS = ("环境异常", "完成验证", "secitptpage/verify", "去验证", "wappoc_appmsg_verify")


def _is_verify_page(text: str) -> bool:
    hits = sum(1 for k in VERIFY_HINTS if k in text)
    return hits >= 2 or "secitptpage/verify" in text


def fetch_html(session: requests.Session, url: str, timeout=25, retry: int = 1) -> str:
    last = ""
    for attempt in range(max(0, retry) + 1):
        try:
            r = session.get(normalize_url(url), timeout=timeout,
                            headers={"Referer": "https://mp.weixin.qq.com/"})
        except Exception as e:
            last = "网络请求失败：%s" % e
            time.sleep(1.2)
            continue
        if r.status_code != 200:
            last = "HTTP %s" % r.status_code
            time.sleep(1.2)
            continue
        r.encoding = "utf-8"
        t = r.text
        # 微信对无效链接返回的是「参数错误」错误页（响应头 LogicRet=-2），页面 200、
        # 30KB 左右、没有 js_content。以前会一路走到「未能解析到正文」，
        # 让人以为是解析 bug；这里直接给出可操作的结论。
        if 'id="js_content"' not in t and (r.headers.get("LogicRet") in ("-2", "-3")
                                           or "参数错误" in t):
            raise WeChatError("这条链接在微信那边返回「参数错误」，一般是链接不完整或已过期。"
                              "请在微信里打开文章，点右上角「…」→「复制链接」，再粘贴过来")
        if _is_verify_page(t):
            last = ("触发微信风控验证：请先用浏览器或微信打开这篇文章看一次，"
                    "等页面能正常显示后再重试；频繁请求会被临时封禁")
            time.sleep(3.5)
            continue
        if "该内容已被发布者删除" in t:
            raise WeChatError("该文章已被发布者删除")
        if "此内容因违规无法查看" in t:
            raise WeChatError("该文章因违规无法查看")
        if "该公众号已迁移" in t:
            raise WeChatError("该公众号已迁移，请使用新公众号的文章链接")
        return t
    raise WeChatError(last or "页面获取失败")


def _content_from_script(text: str) -> str:
    """从新版模板的脚本变量里取正文

    部分号（尤其新发表、走「沉浸式阅读」模板的文章）页面里没有 #js_content，
    正文以 `content_noencode: '……'` 的形式内嵌在 JS 里，纯文本、用 \\x0a 换行。
    这里把它取出来还原成 HTML 段落，否则会误报「未能解析到正文」。
    """
    import html as _h
    m = re.search(r"content_noencode\s*:\s*(['\"])(.*?)\1\s*[,}]", text, re.S)
    if not m:
        m = re.search(r"contentHtml\s*:\s*(['\"])(.*?)\1\s*[,}]", text, re.S)
    if not m:
        return ""
    raw = m.group(2)
    # 只处理 JS 字面量里真正会出现的转义；不能用 unicode_escape 整体转，
    # 否则 UTF-8 中文会被当成 latin-1 变成乱码
    raw = (raw.replace("\\r\\n", "\n").replace("\\x0a", "\n")
              .replace("\\n", "\n").replace("\\t", "\t")
              .replace("\\/", "/").replace("\\'", "'").replace('\\"', '"'))
    if "<p" in raw or "<section" in raw or "<div" in raw:
        return raw
    parts = [p.strip() for p in raw.split("\n") if p.strip()]
    if not parts:
        return ""
    return "".join("<p>%s</p>" % _h.escape(p) for p in parts)


def _extract_content(doc) -> str:
    node = doc.xpath('//*[@id="js_content"]')
    if not node:
        node = doc.xpath('//div[contains(@class,"rich_media_content")]')
    if not node:
        return ""
    el = node[0]
    # 去掉隐藏样式
    style = el.get("style") or ""
    style = re.sub(r"visibility\s*:\s*hidden;?", "", style)
    style = re.sub(r"opacity\s*:\s*0;?", "", style)
    if style.strip():
        el.set("style", style)
    else:
        el.attrib.pop("style", None)
    for bad in el.xpath(".//script|.//style"):
        bad.getparent().remove(bad)
    # data-src -> src
    for img in el.xpath(".//img"):
        src = img.get("data-src") or img.get("src") or ""
        if src:
            img.set("src", src)
        for k in ("data-src", "data-type", "data-croporisrc", "data-lazy",
                  "data-cropx1", "data-cropx2", "data-cropy1", "data-cropy2",
                  "data-backh", "data-backw"):
            img.attrib.pop(k, None)
        if not img.get("alt"):
            img.set("alt", "")
    return lhtml.tostring(el, encoding="unicode")


def fetch_article(session: requests.Session, url: str, cred: dict = None) -> Article:
    """抓取文章页；本安全版不使用任何微信登录凭证。"""
    url = normalize_url(url)
    text = fetch_html(session, url, retry=1)
    p = parse_params(url)
    a = Article()
    a.source_url = url
    a.biz = p["biz"]
    a.mid = p["mid"]
    a.idx = p["idx"] or "1"
    a.sn = p["sn"]

    title = _clean_text(_js_var(text, "msg_title"))
    if not title:
        m = re.search(r'<meta\s+property="og:title"\s+content="([^"]*)"', text)
        title = _clean_text(m.group(1)) if m else ""
    if not title:
        m = re.search(r'<h1[^>]*id="activity-name"[^>]*>(.*?)</h1>', text, re.S)
        title = _clean_text(re.sub(r"<[^>]+>", "", m.group(1))) if m else ""
    a.title = title or ("未命名文章_" + str(int(time.time())))

    acc = ""
    m = re.search(r"nick_name\s*[:=]\s*([\"'])([^\"']{2,40})\1", text)
    if m:
        acc = _clean_text(m.group(2))
    if not acc:
        m = re.search(r"var\s+nickname\s*=\s*(?:htmlDecode\()?\s*([\"'])(.*?)\1", text, re.S)
        if m and "data-miniprogram" not in m.group(2):
            acc = _clean_text(m.group(2))
    if not acc:
        acc = _clean_text(_js_var(text, "nickname"))
    if not acc:
        m = re.search(r'<meta\s+property="og:article:author"\s+content="([^"]*)"', text)
        acc = _clean_text(m.group(1)) if m else ""
    if not acc:
        m = re.search(r'id="js_name"[^>]*>(.*?)</', text, re.S)
        acc = _clean_text(re.sub(r"<[^>]+>", "", m.group(1))) if m else ""
    a.account = acc or "未知公众号"

    a.author = _clean_text(_js_var(text, "author"))
    # 新版模板没有 var ct，改成 create_time / nick_name 这一套；顺手做长度校验，
    # 否则 `ct: 1` 这种无关变量会被当成时间戳（文件名就变成 1970-01-01）
    ct = ""
    for _k in ("create_time", "ori_create_time", "ct"):
        _v = _js_var(text, _k)
        if _v and _v.isdigit() and len(_v) >= 9:
            ct = _v
            break
    if not ct:
        m = re.search(r'(?:create_time|ori_create_time|ct)\s*[:=]\s*["\']?(\d{9,11})', text)
        ct = m.group(1) if m else ""
    try:
        a.publish_ts = int(ct)
    except Exception:
        a.publish_ts = 0
    if not a.publish_ts:
        m = re.search(r'id="publish_time"[^>]*>([^<]+)<', text)
        if m:
            try:
                a.publish_ts = int(time.mktime(time.strptime(m.group(1).strip(), "%Y-%m-%d %H:%M")))
            except Exception:
                pass

    a.cover = _clean_text(_js_var(text, "msg_cdn_url")) or _clean_text(_js_var(text, "ori_head_img_url"))
    a.digest = _clean_text(_js_var(text, "msg_desc"))
    a.comment_id = _js_var(text, "comment_id")
    if not a.comment_id:
        m = re.search(r"comment_id\s*:\s*'(\d+)'", text)
        a.comment_id = m.group(1) if m else ""
    cs = _js_var(text, "copyright_stat")
    a.original = (cs == "11") or ("原创" in text[:200000] and 'copyright_stat' in text and cs not in ("", "0"))

    try:
        doc = lhtml.fromstring(text, parser=lhtml.HTMLParser(encoding="utf-8"))
    except Exception as e:
        raise WeChatError("页面解析失败: %s" % e)
    a.content_html = _extract_content(doc)
    if not a.content_html:
        # 纯文字/贴图文章兜底
        body = doc.xpath('//div[contains(@class,"rich_media_wrp")]')
        if body:
            a.content_html = lhtml.tostring(body[0], encoding="unicode")
    if not a.content_html:
        # 微信新版「沉浸式」模板：正文不在 DOM 里，而是塞在脚本变量 content_noencode 里
        a.content_html = _content_from_script(text)
    if not a.content_html or len(a.content_html) < 40:
        if _is_verify_page(text):
            raise WeChatError("触发微信风控验证：请先用微信或浏览器正常打开这篇文章，稍后重试")
        if "该内容已被发布者删除" in text:
            raise WeChatError("该文章已被发布者删除")
        raise WeChatError("未能解析到正文（可能链接失效或被风控）")

    # 短链：biz / mid 从页面反解
    if not a.biz:
        a.biz = biz_from_html(text)
    if not a.mid:
        a.mid = mid_from_html(text)

    # 收集图片
    seen = set()
    if a.content_html:
        for src in re.findall(r'<img[^>]+src="([^"]+)"', a.content_html):
            s = _clean_text(src)
            if not s or s in seen:
                continue
            if s.startswith("data:"):
                continue
            seen.add(s)
            a.images.append([s, ""])
    if a.cover and a.cover not in seen:
        seen.add(a.cover)
    # 视频/音频
    for v in re.findall(r'data-mpvid="([^"]+)"', a.content_html or ""):
        a.videos.append([v, "wxv_%s" % v])
    for f in re.findall(r'voice_encode_fileid="([^"]+)"[^>]*?(?:name="([^"]*)")?', a.content_html or ""):
        a.audios.append([f[0], f[1] or f[0]])
    return a


# ---------------- 评论 ----------------
def fetch_comments(session, biz, mid, idx, comment_id, key="", uin="", pass_ticket="", limit=100):
    """抓取文章评论（含回复）"""
    out = []
    if not comment_id:
        return out
    offset = 0
    for _ in range(30):
        api = ("https://mp.weixin.qq.com/mp/appmsg_comment?action=getcomment"
               "&__biz=%s&idx=%s&comment_id=%s&offset=%d&limit=%d&uin=%s&key=%s&pass_ticket=%s&wxtoken=&x5=0&f=json"
               % (biz, idx, comment_id, offset, limit, uin, key, pass_ticket))
        try:
            r = session.get(api, timeout=20, headers={"Referer": "https://mp.weixin.qq.com/"})
            data = r.json()
        except Exception:
            break
        if data.get("e") or data.get("ret") not in (0, None):
            break
        lst = data.get("elected_comment") or []
        if not lst:
            break
        for c in lst:
            out.append({
                "nick": c.get("nick_name", ""),
                "content": c.get("content", ""),
                "like": c.get("like_num", 0),
                "time": c.get("create_time", 0),
                "replies": [{
                    "nick": r2.get("nick_name", ""),
                    "content": r2.get("content", ""),
                    "time": r2.get("create_time", 0),
                } for r2 in (c.get("reply") or {}).get("reply_list", [])],
            })
        if not data.get("can_msg_continue"):
            break
        offset += limit
        time.sleep(0.5)
    return out
