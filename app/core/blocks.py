# -*- coding: utf-8 -*-
"""把微信公众号正文 HTML 解析为「富文本块」结构。

Word / PDF / Markdown 都基于这一份中间结构渲染，保证排版与图片不再丢失：

    {"t": "p",    "runs": [run...], "align": "left|center|right"}
    {"t": "h",    "level": 1-6, "runs": [run...], "align": ...}
    {"t": "li",   "ordered": bool, "index": n, "runs": [run...]}
    {"t": "quote","runs": [run...]}
    {"t": "img",  "src": url, "alt": str, "w": px, "ratio": float}
    {"t": "table","rows": [[cell, ...], ...], "head": bool}
    {"t": "pre",  "text": str}
    {"t": "hr"}

run = {"text": str, "b": bool, "i": bool, "u": bool, "mono": bool,
       "c": (r, g, b) | None, "size": pt | 0, "link": str}
"""
import html as htmlmod
import re

from lxml import html as lhtml

BASE_URL = "https://mp.weixin.qq.com/"

BLOCK_TAGS = {
    "p", "div", "section", "article", "header", "footer", "figure", "figcaption",
    "ul", "ol", "li", "blockquote", "table", "thead", "tbody", "tfoot", "tr", "td", "th",
    "pre", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "dl", "dt", "dd", "center",
}

SKIP_TAGS = {
    "script", "style", "noscript", "svg", "iframe", "canvas", "video", "audio",
    "mpvoice", "mpvideo", "mp-common-videosnap", "qqmusic", "mpprofile",
    "mp-miniprogram", "mpcps", "mp-style-type", "template", "input", "button",
}

_DESC_XPATH = ".//" + "|.//".join(sorted(BLOCK_TAGS | {"img"}))

_NAMED_COLORS = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000",
    "blue": "#0000ff", "gray": "#808080", "grey": "#808080", "orange": "#ffa500",
    "purple": "#800080", "silver": "#c0c0c0", "yellow": "#ffff00", "navy": "#000080",
    "maroon": "#800000", "olive": "#808000", "teal": "#008080", "lime": "#00ff00",
    "aqua": "#00ffff", "fuchsia": "#ff00ff", "brown": "#a52a2a", "pink": "#ffc0cb",
}


# ---------------- 基础工具 ----------------
def clean_text(s) -> str:
    if not s:
        return ""
    s = s.replace("\u00a0", " ").replace("\u200b", "").replace("\ufeff", "")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s


def parse_color(v):
    """CSS 颜色字符串 -> (r, g, b)；无法识别返回 None"""
    if not v:
        return None
    v = str(v).strip().lower()
    if v in ("", "inherit", "currentcolor", "transparent", "none", "initial"):
        return None
    if v in _NAMED_COLORS:
        v = _NAMED_COLORS[v]
    if v.startswith("rgb"):
        nums = re.findall(r"[\d.]+", v)
        if len(nums) >= 4 and float(nums[3]) < 0.55:
            return None
        nums = nums[:3]
        try:
            return tuple(max(0, min(255, int(round(float(x))))) for x in nums)
        except Exception:
            return None
    if v.startswith("#"):
        h = v[1:].strip()
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        if len(h) == 8:      # #rrggbbaa
            try:
                if int(h[6:8], 16) < 140:
                    return None
            except Exception:
                pass
            h = h[:6]
        if len(h) != 6:
            return None
        try:
            return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
        except Exception:
            return None
    return None


def parse_size(v) -> float:
    """CSS 字号 -> pt（超出合理范围返回 0 表示继承）"""
    m = re.match(r"\s*([\d.]+)\s*(px|pt|em|rem|%)?", str(v or ""))
    if not m:
        return 0
    try:
        val = float(m.group(1))
    except Exception:
        return 0
    unit = m.group(2) or "px"
    if unit == "pt":
        pt = val
    elif unit in ("em", "rem"):
        pt = val * 16 * 0.75
    elif unit == "%":
        pt = val / 100.0 * 16 * 0.75
    else:
        pt = val * 0.75
    return round(pt, 1) if 7 <= pt <= 40 else 0


_TAG_FMT = {
    "b": {"b": True}, "strong": {"b": True},
    "i": {"i": True}, "em": {"i": True}, "cite": {"i": True},
    "u": {"u": True}, "ins": {"u": True},
    "code": {"mono": True}, "tt": {"mono": True}, "kbd": {"mono": True},
}


def parse_style(el) -> dict:
    """解析 style 属性 + 标签语义，得到样式字典"""
    out = {}
    tag = el.tag.lower() if isinstance(el.tag, str) else ""
    out.update(_TAG_FMT.get(tag, {}))
    if tag == "a" and el.get("href"):
        href = htmlmod.unescape(el.get("href").strip())
        if href and not href.lower().startswith("javascript"):
            out["link"] = href
            out.setdefault("c", (87, 107, 149))
    if el.get("align"):
        out["align"] = el.get("align").strip().lower()
    if el.get("color"):
        c = parse_color(el.get("color"))
        if c:
            out["c"] = c
    if el.get("size"):
        sz = parse_size(el.get("size"))
        if sz:
            out["size"] = sz
    style = el.get("style")
    if not style:
        return out
    for part in style.split(";"):
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        k = k.strip().lower()
        v = v.strip()
        if not v:
            continue
        if k == "font-weight":
            vv = v.lower()
            if vv in ("bold", "bolder"):
                out["b"] = True
            elif vv.isdigit() and int(vv) >= 600:
                out["b"] = True
            elif vv in ("normal", "lighter") or (vv.isdigit() and int(vv) < 600):
                out["b"] = False
        elif k == "font-style" and ("italic" in v.lower() or "oblique" in v.lower()):
            out["i"] = True
        elif k == "text-decoration" or k == "text-decoration-line":
            if "underline" in v.lower():
                out["u"] = True
        elif k == "color":
            c = parse_color(v)
            if c:
                out["c"] = c
        elif k == "font-size":
            sz = parse_size(v)
            if sz:
                out["size"] = sz
        elif k == "text-align":
            vv = v.lower()
            if vv in ("left", "center", "right", "justify"):
                out["align"] = vv
    return out


def merge_fmt(base: dict, extra: dict) -> dict:
    r = dict(base)
    for k, v in (extra or {}).items():
        if k == "align":
            continue
        if k == "b" and v is False:
            r["b"] = False
            continue
        if v:
            r[k] = v
    return r


def _mk_run(text, fmt) -> dict:
    run = {"text": clean_text(text)}
    run.update({k: v for k, v in fmt.items() if k != "align"})
    return run


def _compress(runs) -> list:
    """合并同格式相邻 run，去掉空 run"""
    out = []
    for r in runs:
        if r.get("img"):
            if out and out[-1].get("img") == r["img"]:
                continue
            out.append({"img": r["img"]})
            continue
        t = r.get("text") or ""
        if not t:
            continue
        same = (out and not out[-1].get("img")
                and all(out[-1].get(k) == r.get(k) for k in ("b", "i", "u", "mono", "c", "size", "link")))
        if same:
            out[-1]["text"] += t
        else:
            out.append(dict(r, text=t))
    # 去掉纯空白的段首段尾
    while out and not out[-1].get("img") and not (out[-1].get("text") or "").strip():
        out.pop()
    while out and not out[0].get("img") and not (out[0].get("text") or "").strip():
        out.pop(0)
    return out


# ---------------- 解析 ----------------
def _img_src(el) -> str:
    for key in ("data-src", "src", "data-original", "data-backsrc", "data-lazy-src", "data-actualsrc"):
        v = el.get(key)
        if not v:
            continue
        v = htmlmod.unescape(v.strip())
        if not v or v.startswith("data:"):
            continue
        return v
    return ""


def _img_block(el) -> dict:
    w = 0
    for key in ("data-w", "width", "data-width"):
        raw = el.get(key) or ""
        m = re.search(r"[\d.]+", raw)
        if m:
            try:
                w = int(float(m.group(0)))
            except Exception:
                w = 0
            if w > 0:
                break
    ratio = 0.0
    raw = el.get("data-ratio") or ""
    try:
        ratio = float(raw)
    except Exception:
        ratio = 0.0
    if not (0.05 < ratio < 8):
        ratio = 0.0
    return {"t": "img", "src": _img_src(el), "alt": clean_text(el.get("alt") or ""),
            "w": w, "ratio": ratio}


def _collect_runs(el, base: dict) -> list:
    """收集元素内的行内 run（含其本身样式）"""
    fmt = merge_fmt(base, parse_style(el))
    runs = []
    if el.text:
        runs.append(_mk_run(el.text, fmt))
    for ch in el:
        if not isinstance(ch.tag, str):
            continue
        tag = ch.tag.lower()
        if tag in SKIP_TAGS:
            pass
        elif tag == "br":
            runs.append({"text": "\n"})
        elif tag == "img":
            src = _img_src(ch)
            if src:
                runs.append({"img": src})
        else:
            runs.extend(_collect_runs(ch, fmt))
        if ch.tail:
            runs.append(_mk_run(ch.tail, fmt))
    return runs


def _has_block_desc(el) -> bool:
    try:
        return bool(el.xpath(_DESC_XPATH))
    except Exception:
        return False


def _is_block(el, tag: str) -> bool:
    if tag in BLOCK_TAGS or tag == "img":
        return True
    if not isinstance(el.tag, str):
        return False
    # 含图片或含块级子元素的 span / a 等，按容器处理，避免图片被吞掉
    if el.xpath(".//img"):
        return True
    return _has_block_desc(el)


def _walk(el, base: dict, out: list, align: str = "left"):
    st = parse_style(el)
    align = st.get("align") or align
    if align not in ("left", "center", "right", "justify"):
        align = "left"
    fmt = merge_fmt(base, st)
    buf = []

    def flush():
        if not buf:
            return
        runs = _compress(buf)
        del buf[:]
        if not runs:
            return
        # 段落内混入图片时，按图片切分
        chunk = []
        for r in runs:
            if r.get("img"):
                if chunk:
                    out.append({"t": "p", "runs": _compress(chunk), "align": align})
                    chunk = []
                out.append({"t": "img", "src": r["img"], "alt": "", "w": 0, "ratio": 0})
            else:
                chunk.append(r)
        if chunk:
            out.append({"t": "p", "runs": _compress(chunk), "align": align})

    if el.text and el.text.strip():
        buf.append(_mk_run(el.text, fmt))

    for ch in el:
        if not isinstance(ch.tag, str):
            continue
        tag = ch.tag.lower()
        if tag in SKIP_TAGS:
            pass
        elif tag == "br":
            flush()
        elif tag == "img":
            flush()
            out.append(_img_block(ch))
        elif _is_block(ch, tag):
            flush()
            _process(ch, fmt, out, align)
        else:
            buf.extend(_collect_runs(ch, fmt))
        if ch.tail and ch.tail.strip():
            buf.append(_mk_run(ch.tail, fmt))
    flush()


def _process(el, base: dict, out: list, parent_align: str):
    tag = el.tag.lower()
    st = parse_style(el)
    align = st.get("align") or parent_align
    fmt = merge_fmt(base, st)

    if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
        runs = _compress(_collect_runs(el, base))
        if runs:
            out.append({"t": "h", "level": int(tag[1]), "runs": runs, "align": align})
        return
    if tag in ("ul", "ol"):
        ordered = tag == "ol"
        lis = el.xpath("./li") or el.xpath(".//li")
        for idx, li in enumerate(lis, 1):
            runs = _compress(_collect_runs(li, merge_fmt(fmt, parse_style(li))))
            if runs:
                out.append({"t": "li", "ordered": ordered, "index": idx, "runs": runs})
        return
    if tag == "li":
        runs = _compress(_collect_runs(el, base))
        if runs:
            out.append({"t": "p", "runs": runs, "align": align})
        return
    if tag == "blockquote":
        tmp = []
        _walk(el, fmt, tmp, align)
        for b in tmp:
            if b.get("t") == "p":
                b["t"] = "quote"
        out.extend(tmp)
        return
    if tag == "table":
        rows, head = [], False
        for tr in el.xpath(".//tr"):
            cells = tr.xpath("./td|./th")
            if not cells:
                continue
            if not rows and all(c.tag.lower() == "th" for c in cells):
                head = True
            row = []
            for c in cells:
                txt = clean_text(c.text_content())
                row.append(re.sub(r"\n{2,}", "\n", txt).strip())
            if any(row):
                rows.append(row)
        if rows:
            out.append({"t": "table", "rows": rows, "head": head})
        return
    if tag == "pre":
        txt = el.text_content().rstrip()
        if txt.strip():
            out.append({"t": "pre", "text": txt})
        return
    if tag == "hr":
        out.append({"t": "hr"})
        return
    if tag == "figcaption":
        runs = _compress(_collect_runs(el, merge_fmt(fmt, {"size": 9, "c": (130, 130, 130)})))
        if runs:
            out.append({"t": "p", "runs": runs, "align": "center"})
        return
    _walk(el, base if tag in ("div", "section", "article", "figure", "center") else fmt, out, align)


def dominant_size(blocks) -> float:
    """正文里出现最多的字号（用作相对缩放基准）"""
    from collections import Counter
    cnt = Counter()
    for b in blocks:
        if b.get("t") not in ("p", "li", "quote"):
            continue
        for r in b.get("runs") or []:
            sz = r.get("size") or 0
            if sz:
                cnt[round(sz, 1)] += len(r.get("text") or "")
    if not cnt:
        return 0
    return cnt.most_common(1)[0][0]


def normalize_sizes(blocks, base_pt=10.5, lo=8, hi=17):
    """把源 CSS 字号按比例映射到目标字号，保留相对大小关系"""
    dom = dominant_size(blocks)
    if not dom:
        return base_pt
    for b in blocks:
        for r in b.get("runs") or []:
            sz = r.get("size") or 0
            if not sz:
                continue
            r["size"] = round(max(lo, min(hi, base_pt * sz / dom)), 1)
    return base_pt


def parse_blocks(content_html: str) -> list:
    """正文 HTML -> 块列表"""
    if not content_html or not content_html.strip():
        return []
    try:
        root = lhtml.fragment_fromstring(content_html, create_parent="div")
    except Exception:
        try:
            root = lhtml.fromstring(content_html)
        except Exception:
            return []
    out = []
    _walk(root, {}, out, "left")
    # 清理：空段、多余分隔线、连续重复图
    cleaned = []
    for b in out:
        if b["t"] == "img" and not b.get("src"):
            continue
        if b["t"] == "p":
            txt = "".join(r.get("text") or "" for r in b["runs"] if not r.get("img")).strip()
            if not txt and not any(r.get("img") for r in b["runs"]):
                continue
        if b["t"] == "img" and cleaned and cleaned[-1]["t"] == "img" \
                and cleaned[-1]["src"] == b["src"]:
            continue
        if b["t"] == "hr" and (not cleaned or cleaned[-1]["t"] == "hr"):
            continue
        cleaned.append(b)
    return cleaned


def image_urls(blocks) -> list:
    """按出现顺序去重收集图片地址"""
    seen, out = set(), []
    for b in blocks:
        if b.get("t") != "img":
            continue
        src = b.get("src") or ""
        if not src or src in seen:
            continue
        seen.add(src)
        out.append(src)
    return out


def plain_text(blocks) -> str:
    lines = []
    for b in blocks:
        t = b["t"]
        if t in ("p", "h", "li", "quote"):
            txt = "".join(r.get("text") or "" for r in b["runs"]).strip()
            if not txt:
                continue
            if t == "li":
                txt = ("%d. " % b.get("index", 1) if b.get("ordered") else "· ") + txt
            elif t == "quote":
                txt = "> " + txt
            lines.append(txt)
        elif t == "table":
            for row in b["rows"]:
                lines.append(" | ".join(row))
        elif t == "pre":
            lines.append(b["text"])
        elif t == "hr":
            lines.append("———")
    return "\n\n".join(lines)
