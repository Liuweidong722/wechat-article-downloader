# -*- coding: utf-8 -*-
"""文章落盘：HTML / MD / TXT / MHTML / PDF / DOCX

排版统一走 core.blocks 的富文本块结构，保证 Word / PDF 与微信页面接近：
标题层级、行距、粗体与颜色、居中对齐、列表、引用、表格、图片按原比例居中。
"""
import html as htmlmod
import mimetypes
import os
import re
import time
from email import encoders
from email.header import Header
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from io import BytesIO

from lxml import html as lhtml

from config import UA
from core.blocks import (image_urls, normalize_sizes, parse_blocks, plain_text)
from core.imutil import norm_url, is_svg, svg_to_png
from core.wxparse import WeChatError, pretty_time, sanitize

CJK = "PingFang SC, Microsoft YaHei, Hiragino Sans GB, Helvetica Neue, Arial, sans-serif"
COPYRIGHT = "AI科技男发布"
APP_NAME = "微信公众号下载器"
APP_VER = "5.1"


# ---------------- 资源下载 ----------------
_EXT_MAP = {".png": ".png", ".jpg": ".jpg", ".jpeg": ".jpg", ".gif": ".gif",
            ".webp": ".webp", ".bmp": ".bmp"}


def _guess_ext(url: str, content_type: str) -> str:
    ct = (content_type or "").lower()
    for k, ext in (("jpeg", ".jpg"), ("jpg", ".jpg"), ("png", ".png"), ("gif", ".gif"),
                   ("webp", ".webp"), ("bmp", ".bmp"), ("svg", ".svg"),
                   ("mp4", ".mp4"), ("mpeg", ".mp3"), ("audio", ".mp3")):
        if k in ct:
            return ext
    path = url.split("?")[0]
    m = re.search(r"\.(jpg|jpeg|png|gif|webp|bmp|svg|mp4|mp3|m4a)$", path, re.I)
    if m:
        ext = "." + m.group(1).lower()
        return ".jpg" if ext == ".jpeg" else ext
    if "wx_fmt=" in url:
        m = re.search(r"wx_fmt=(\w+)", url)
        if m:
            return ".jpg" if m.group(1) == "jpeg" else "." + m.group(1)
    return ".jpg"


def download_file(session, url, dest, referer="https://mp.weixin.qq.com/", timeout=40) -> str:
    r = session.get(url, timeout=timeout, stream=True,
                    headers={"User-Agent": UA, "Referer": referer})
    if r.status_code != 200:
        raise WeChatError("资源下载失败 HTTP %s" % r.status_code)
    ext = _guess_ext(url, r.headers.get("Content-Type", ""))
    if not dest.lower().endswith(ext):
        dest = os.path.splitext(dest)[0] + ext
    with open(dest, "wb") as f:
        for chunk in r.iter_content(65536):
            if chunk:
                f.write(chunk)
    return dest


def _save_image(data: bytes, dest_base: str) -> str:
    """按真实格式落盘；webp/gif 等 Word、PDF 不支持的格式转成 png/jpg"""
    # 微信文章里的 wx_fmt=svg 图标是矢量文本，Pillow 打不开，先单独渲染
    if is_svg(data):
        png = svg_to_png(data, dest_base)
        if png:
            return png
        path = dest_base + ".svg"
        with open(path, "wb") as f:
            f.write(data)
        return path
    try:
        from PIL import Image, ImageOps
    except Exception:
        raise WeChatError("缺少 Pillow，无法处理图片")
    try:
        im = Image.open(BytesIO(data))
        im.load()
    except Exception:
        raise WeChatError("返回内容不是有效图片")
    try:
        im = ImageOps.exif_transpose(im)
    except Exception:
        pass
    fmt = (im.format or "").upper()
    w, h = im.size
    if w > 1600 and w:
        nh = max(1, int(h * 1600.0 / w))
        try:
            im = im.resize((1600, nh), Image.LANCZOS)
        except Exception:
            pass
    if fmt == "GIF" and getattr(im, "is_animated", False):
        path = dest_base + ".gif"
        with open(path, "wb") as f:
            f.write(data)
        return path
    if fmt in ("WEBP", "AVIF", "TIFF", "BMP", "GIF"):
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            path = dest_base + ".png"
            im.save(path, "PNG", optimize=True)
        else:
            im = im.convert("RGB")
            path = dest_base + ".jpg"
            im.save(path, "JPEG", quality=90, optimize=True)
        return path
    if fmt == "JPEG":
        if im.mode != "RGB":
            im = im.convert("RGB")
        path = dest_base + ".jpg"
        im.save(path, "JPEG", quality=92, optimize=True)
        return path
    if fmt == "PNG":
        path = dest_base + ".png"
        im.save(path, "PNG", optimize=True)
        return path
    im = im.convert("RGB")
    path = dest_base + ".jpg"
    im.save(path, "JPEG", quality=90, optimize=True)
    return path


def download_image(session, url, dest_base, referer="https://mp.weixin.qq.com/", tries=3) -> str:
    """带重试的图片下载；失败抛 WeChatError"""
    url = norm_url(url)
    if not url.lower().startswith("http"):
        raise WeChatError("非网络图片，已跳过")
    err = ""
    for i in range(max(1, tries)):
        ref = referer if i % 2 == 0 else "https://mp.weixin.qq.com/"
        try:
            r = session.get(url, timeout=45, stream=True,
                            headers={"User-Agent": UA, "Referer": ref or "https://mp.weixin.qq.com/",
                                     "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"})
            if r.status_code != 200:
                raise WeChatError("HTTP %s" % r.status_code)
            data = r.content
            if len(data) < 120:
                raise WeChatError("内容异常")
            return _save_image(data, dest_base)
        except Exception as e:
            err = str(e)
            time.sleep(0.7 * (i + 1))
    raise WeChatError(err or "下载失败")


# ---------------- HTML 模板 ----------------
HTML_TPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root{{color-scheme:light}}
body{{margin:0;background:#f5f6f7;font-family:{cjk};color:#222;}}
.wrap{{max-width:720px;margin:0 auto;background:#fff;padding:36px 28px 60px;box-shadow:0 1px 4px rgba(0,0,0,.06);}}
h1.t{{font-size:24px;line-height:1.5;margin:0 0 14px;font-weight:700;}}
.meta{{font-size:13px;color:#8a8a8a;border-bottom:1px solid #eee;padding-bottom:14px;margin-bottom:22px;}}
.meta a{{color:#576b95;text-decoration:none;}}
.meta span{{margin-right:14px;}}
.content{{font-size:16px;line-height:1.85;word-break:break-word;overflow-wrap:anywhere;}}
.content p{{margin:0 0 18px;}}
.content img{{max-width:100%;height:auto;display:block;margin:10px auto;}}
.content h1,.content h2,.content h3{{margin:26px 0 14px;font-weight:700;}}
.content blockquote{{margin:16px 0;padding:10px 16px;border-left:4px solid #dfe2e5;background:#f8f8f8;color:#666;}}
.content table{{border-collapse:collapse;width:100%;font-size:14px;margin:14px 0;}}
.content td,.content th{{border:1px solid #e5e5e5;padding:8px 10px;}}
.content pre{{background:#f6f8fa;padding:12px;overflow:auto;border-radius:6px;font-size:13px;}}
.content a{{color:#576b95;}}
.content section{{max-width:100%;}}
.foot{{margin-top:36px;padding-top:16px;border-top:1px solid #eee;font-size:12px;color:#999;}}
</style></head>
<body><div class="wrap">
<h1 class="t">{title}</h1>
<div class="meta"><span>公众号：{account}</span><span>{date}</span>{author}
<br><a href="{url}" target="_blank">原文链接</a></div>
<div class="content">{content}</div>
{comments}
<div class="foot">由「{app} v{ver}」导出 · 版权归 {copyright} 所有</div>
</div></body></html>
"""


def _comments_html(comments):
    if not comments:
        return ""
    parts = ['<div style="margin-top:40px;border-top:1px solid #eee;padding-top:18px;">'
             '<div style="font-size:14px;color:#888;margin-bottom:12px;">精选留言（%d）</div>' % len(comments)]
    for c in comments:
        parts.append('<div style="padding:12px 0;border-bottom:1px solid #f2f2f2;">'
                     '<div style="font-size:13px;color:#576b95;">%s</div>'
                     '<div style="font-size:14px;line-height:1.7;margin:6px 0;">%s</div>'
                     % (htmlmod.escape(c.get("nick", "")), htmlmod.escape(c.get("content", ""))))
        for r in c.get("replies") or []:
            parts.append('<div style="margin:8px 0 0 16px;padding:8px 10px;background:#f7f7f7;border-radius:4px;">'
                         '<span style="color:#576b95;font-size:13px;">%s：</span>'
                         '<span style="font-size:13px;color:#555;">%s</span></div>'
                         % (htmlmod.escape(r.get("nick", "")), htmlmod.escape(r.get("content", ""))))
        parts.append("</div>")
    parts.append("</div>")
    return "".join(parts)


class ArticleWriter:
    """单篇文章导出"""

    def __init__(self, session, article, out_dir, cfg, log=None):
        self.session = session
        self.a = article
        self.cfg = cfg
        self.log = log or (lambda *_: None)
        self.base_name = sanitize(
            cfg.get("name_template", "{date}-{title}").format(
                date=article.date_str, title=article.title, account=article.account),
            maxlen=90)
        self.account_dir = sanitize(article.account, 40) if cfg.get("group_by_account", True) else ""
        self.root = os.path.join(out_dir, self.account_dir) if self.account_dir else out_dir
        self.img_dir = os.path.join(self.root, "images", self.base_name)
        self.assets = {}      # norm_url -> 本地绝对路径
        self.comments = []
        self.written = []
        self.blocks = parse_blocks(article.content_html or "")

    # ---------- 路径 ----------
    def _ensure(self):
        os.makedirs(self.root, exist_ok=True)
        if self.cfg.get("download_images", True):
            os.makedirs(self.img_dir, exist_ok=True)

    def local_of(self, src) -> str:
        return self.assets.get(norm_url(src)) or ""

    def _rel(self, abs_path) -> str:
        return os.path.relpath(abs_path, self.root).replace("\\", "/")

    # ---------- 资源 ----------
    def download_assets(self):
        if not self.cfg.get("download_images", True):
            return
        self._ensure()
        urls = []
        seen = set()
        for u in image_urls(self.blocks):
            n = norm_url(u)
            if n and n not in seen:
                seen.add(n)
                urls.append(n)
        if self.cfg.get("download_cover", True):
            c = norm_url(self.a.cover)
            if c and c not in seen and c.lower().startswith("http"):
                seen.add(c)
                urls.append(c)
        if not urls:
            self.log("正文没有图片")
            return
        ok, fail = 0, 0
        for i, u in enumerate(urls, 1):
            dest_base = os.path.join(self.img_dir, "%03d" % i)
            try:
                real = download_image(self.session, u, dest_base,
                                      referer=self.a.source_url or "https://mp.weixin.qq.com/")
                self.assets[u] = real
                ok += 1
            except Exception as e:
                fail += 1
                name = u.split("/")[-1][:40]
                self.log("图片 %d 失败（%s）：%s" % (i, name, e))
        self.log("图片 %d/%d 完成%s" % (ok, len(urls), ("，失败 %d" % fail) if fail else ""))

    def download_audios(self):
        if not self.a.audios:
            return
        adir = os.path.join(self.root, "audio")
        os.makedirs(adir, exist_ok=True)
        for i, (fileid, name) in enumerate(self.a.audios, 1):
            url = "https://res.wx.qq.com/voice/getvoice?mediaid=%s" % fileid
            dest = os.path.join(adir, "%s-%02d.mp3" % (self.base_name, i))
            try:
                download_file(self.session, url, dest, referer=self.a.source_url)
                self.log("音频已保存 %s" % os.path.basename(dest))
            except Exception as e:
                self.log("音频下载失败：%s" % e)

    def download_videos(self):
        if not self.a.videos:
            return
        vdir = os.path.join(self.root, "video")
        os.makedirs(vdir, exist_ok=True)
        for i, (vid, name) in enumerate(self.a.videos, 1):
            try:
                api = ("https://mp.weixin.qq.com/mp/videoplayer?action=get_mp_video_play_url"
                       "&preview=0&__biz=%s&mid=%s&idx=%s&vid=%s&uin=&key=&pass_ticket="
                       "&wxtoken=&appmsg_token=&x5=0&f=json"
                       % (self.a.biz, self.a.mid, self.a.idx, vid))
                r = self.session.get(api, timeout=25, headers={"Referer": self.a.source_url})
                data = r.json()
                urls = [u.get("url") for u in (data.get("url_info") or []) if u.get("url")]
                if not urls:
                    self.log("视频需要服务端授权，暂时无法下载：%s" % vid)
                    continue
                dest = os.path.join(vdir, "%s-%02d.mp4" % (self.base_name, i))
                download_file(self.session, urls[0], dest, referer=self.a.source_url, timeout=180)
                self.log("视频已保存 %s" % os.path.basename(dest))
            except Exception as e:
                self.log("视频下载失败：%s" % e)

    # ---------- HTML ----------
    def _localize_html(self, content_html: str) -> str:
        try:
            frag = lhtml.fragment_fromstring(content_html or "", create_parent="div")
        except Exception:
            return content_html or ""
        for img in frag.xpath(".//img"):
            raw = (img.get("data-src") or img.get("src") or img.get("data-original")
                   or img.get("data-backsrc") or "")
            local = self.local_of(raw)
            if local:
                img.set("src", self._rel(local))
                if img.get("style"):
                    st = re.sub(r"(width|height)\s*:\s*[^;\"']*!important;?", "", img.get("style"))
                    st = re.sub(r"width\s*:\s*\d+(\.\d+)?px;?", "", st)
                    img.set("style", st)
                else:
                    img.attrib.pop("style", None)
            for k in ("data-src", "data-original", "data-actualsrc", "data-lazy",
                      "data-backsrc", "data-croporisrc"):
                if k in img.attrib:
                    del img.attrib[k]
            if not img.get("alt"):
                img.set("alt", "")
        for el in frag.iter():
            st = el.get("style")
            if not st or "url(" not in st:
                continue

            def rep_bg(m):
                raw = m.group(1).strip().strip('"\'')
                local = self.local_of(raw)
                return "url(%s)" % self._rel(local) if local else m.group(0)

            try:
                el.set("style", re.sub(r"url\(([^)]+)\)", rep_bg, st))
            except Exception:
                pass
        try:
            return lhtml.tostring(frag, encoding="unicode")
        except Exception:
            return content_html or ""

    def build_html(self) -> str:
        content = self._localize_html(self.a.content_html)
        author = ('<span>作者：%s</span>' % htmlmod.escape(self.a.author)) if self.a.author else ""
        return HTML_TPL.format(
            title=htmlmod.escape(self.a.title), account=htmlmod.escape(self.a.account),
            date=pretty_time(self.a.publish_ts) or self.a.date_str, author=author,
            url=htmlmod.escape(self.a.source_url), content=content,
            comments=_comments_html(self.comments),
            app=APP_NAME, ver=APP_VER, copyright=COPYRIGHT, cjk=CJK)

    # ---------- Markdown / TXT ----------
    def _md_inline(self, runs) -> str:
        out = []
        for r in runs:
            txt = (r.get("text") or "").replace("\n", "  \n")
            if not txt:
                continue
            if r.get("b"):
                txt = "**%s**" % txt
            if r.get("i"):
                txt = "*%s*" % txt
            if r.get("mono"):
                txt = "`%s`" % txt
            link = r.get("link")
            if link:
                txt = "[%s](%s)" % (txt, link)
            out.append(txt)
        return "".join(out).strip()

    def build_md(self) -> str:
        lines = ["# %s" % self.a.title, "",
                 "> 公众号：%s  " % self.a.account,
                 "> 发布时间：%s  " % (pretty_time(self.a.publish_ts) or "-"),
                 "> 原文链接：%s" % self.a.source_url, ""]
        for b in self.blocks:
            t = b["t"]
            if t == "h":
                lines += ["#" * min(6, b.get("level", 2) + 1) + " " + self._md_inline(b["runs"]), ""]
            elif t == "p":
                lines += [self._md_inline(b["runs"]), ""]
            elif t == "img":
                local = self.local_of(b.get("src"))
                rel = self._rel(local) if local else b.get("src", "")
                if lines and lines[-1].strip() and not lines[-1].startswith("!["):
                    lines += [""]
                lines += ["![图片](%s)" % rel, ""]
            elif t == "li":
                prefix = "%d. " % b.get("index", 1) if b.get("ordered") else "- "
                lines += [prefix + self._md_inline(b["runs"])]
            elif t == "quote":
                lines += ["> " + self._md_inline(b["runs"]), ""]
            elif t == "table":
                rows = b["rows"]
                if rows:
                    head = rows[0]
                    lines.append("| " + " | ".join(head) + " |")
                    lines.append("|" + "|".join([" --- "] * len(head)) + "|")
                    for row in rows[1:]:
                        cells = (row + [""] * len(head))[:len(head)]
                        lines.append("| " + " | ".join(cells) + " |")
                    lines.append("")
            elif t == "pre":
                lines += ["```", b["text"], "```", ""]
            elif t == "hr":
                lines += ["---", ""]
        if self.comments:
            lines += ["", "## 精选留言", ""]
            for c in self.comments:
                lines.append("- **%s**：%s" % (c.get("nick", ""), c.get("content", "")))
                for r in c.get("replies") or []:
                    lines.append("  - %s：%s" % (r.get("nick", ""), r.get("content", "")))
        return "\n".join(lines).replace("\n\n\n", "\n\n")

    def build_txt(self) -> str:
        body = plain_text(self.blocks)
        head = "%s\n公众号：%s\n发布时间：%s\n原文：%s\n\n%s" % (
            self.a.title, self.a.account, pretty_time(self.a.publish_ts),
            self.a.source_url, body)
        if self.comments:
            head += "\n\n【精选留言】\n" + "\n".join(
                "- %s：%s" % (c.get("nick", ""), c.get("content", "")) for c in self.comments)
        return head

    def save_html(self, html_text=None) -> str:
        path = os.path.join(self.root, self.base_name + ".html")
        with open(path, "w", encoding="utf-8") as f:
            f.write(html_text or self.build_html())
        return path

    def save_md(self) -> str:
        path = os.path.join(self.root, self.base_name + ".md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.build_md())
        return path

    def save_txt(self) -> str:
        path = os.path.join(self.root, self.base_name + ".txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.build_txt())
        return path

    def save_mhtml(self) -> str:
        html_text = self.build_html()
        msg = MIMEMultipart("related", type="text/html")
        msg["Subject"] = Header(self.a.title, "utf-8").encode()
        msg["From"] = Header("%s <%s>" % (self.a.account, "wechat@mp.weixin.qq.com"), "utf-8").encode()
        msg["Date"] = time.strftime("%a, %d %b %Y %H:%M:%S +0800")
        msg["MIME-Version"] = "1.0"
        msg.preamble = "This is a multi-part message in MIME format."
        msg.attach(MIMEText(html_text, "html", "utf-8"))
        used = set()
        for local in self.assets.values():
            if not local or not os.path.exists(local) or local in used:
                continue
            used.add(local)
            ctype = mimetypes.guess_type(local)[0] or "image/jpeg"
            main, sub = ctype.split("/", 1)
            with open(local, "rb") as f:
                data = f.read()
            part = MIMEBase(main, sub)
            part.set_payload(data)
            encoders.encode_base64(part)
            rel = self._rel(local)
            part.add_header("Content-Location", rel)
            part.add_header("Content-ID", "<%s>" % os.path.basename(local))
            part.add_header("Content-Transfer-Encoding", "base64")
            msg.attach(part)
        path = os.path.join(self.root, self.base_name + ".mhtml")
        with open(path, "wb") as f:
            f.write(msg.as_bytes())
        return path

    # ---------- PDF ----------
    def save_pdf(self) -> str:
        from core.pdfwriter import render_pdf
        blocks = parse_blocks(self.a.content_html or "")
        normalize_sizes(blocks, base_pt=10.5, lo=8.5, hi=16)
        meta = ["公众号：%s　·　发布时间：%s" % (
            self.a.account, pretty_time(self.a.publish_ts) or self.a.date_str)]
        if self.a.author:
            meta[0] += "　·　作者：%s" % self.a.author
        meta.append("原文链接：%s" % self.a.source_url)
        path = os.path.join(self.root, self.base_name + ".pdf")
        render_pdf(path, self.a.title, meta, blocks, self.assets,
                   comments=self.comments,
                   footer="%s · %s v%s" % (self.a.account, APP_NAME, APP_VER),
                   copyright_text=COPYRIGHT)
        return path

    # ---------- DOCX ----------
    def save_docx(self) -> str:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Cm, Pt, RGBColor

        blocks = parse_blocks(self.a.content_html or "")
        normalize_sizes(blocks, base_pt=11, lo=9, hi=18)

        doc = Document()
        sec = doc.sections[0]
        sec.page_width, sec.page_height = Cm(21), Cm(29.7)
        sec.left_margin = sec.right_margin = Cm(2.4)
        sec.top_margin = Cm(2.3)
        sec.bottom_margin = Cm(2.2)
        content_cm = 21 - 2.4 * 2

        normal = doc.styles["Normal"]
        normal.font.name = "微软雅黑"
        normal.font.size = Pt(11)
        try:
            from docx.oxml.ns import qn
            normal.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
        except Exception:
            pass
        pf = normal.paragraph_format
        pf.line_spacing = 1.62
        pf.space_after = Pt(9)

        try:
            doc.core_properties.author = COPYRIGHT
            doc.core_properties.title = self.a.title
            doc.core_properties.subject = self.a.account
        except Exception:
            pass

        # 标题
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(6)
        p.paragraph_format.line_spacing = 1.25
        run = p.add_run(self.a.title)
        run.font.size = Pt(18)
        run.font.bold = True
        run.font.color.rgb = RGBColor(0x1A, 0x1A, 0x1A)
        run.font.name = "微软雅黑"

        # 元信息
        meta = doc.add_paragraph()
        meta.paragraph_format.space_after = Pt(2)
        meta.paragraph_format.line_spacing = 1.2
        r1 = meta.add_run("公众号：%s    %s" % (
            self.a.account, pretty_time(self.a.publish_ts) or self.a.date_str))
        r1.font.size = Pt(9)
        r1.font.color.rgb = RGBColor(0x8A, 0x8A, 0x8A)
        if self.a.author:
            r2 = meta.add_run("    作者：%s" % self.a.author)
            r2.font.size = Pt(9)
            r2.font.color.rgb = RGBColor(0x8A, 0x8A, 0x8A)
        src = doc.add_paragraph()
        src.paragraph_format.space_after = Pt(10)
        src.paragraph_format.line_spacing = 1.2
        _add_hyperlink(src, self.a.source_url, self.a.source_url, size=Pt(8))
        _para_bottom_border(src)

        # 正文
        for b in blocks:
            t = b["t"]
            try:
                if t == "h":
                    lvl = min(4, max(1, b.get("level", 2)))
                    hp = doc.add_paragraph(style="Heading %d" % lvl)
                    hp.paragraph_format.space_before = Pt(14 - lvl * 2)
                    hp.paragraph_format.space_after = Pt(6)
                    hp.paragraph_format.line_spacing = 1.35
                    hp.paragraph_format.keep_with_next = True
                    for r in b["runs"]:
                        _docx_run(hp, r, default_size={1: 16, 2: 14, 3: 13, 4: 12}[lvl],
                                  force_bold=True, default_color=(0x25, 0x25, 0x25))
                elif t == "p":
                    para = doc.add_paragraph()
                    para.paragraph_format.space_after = Pt(9)
                    if b.get("align") == "center":
                        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    elif b.get("align") == "right":
                        para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                    for r in b["runs"]:
                        _docx_run(para, r)
                elif t == "img":
                    local = self.local_of(b.get("src"))
                    if local and os.path.exists(local):
                        _docx_image(doc, local, content_cm)
                elif t == "li":
                    para = doc.add_paragraph()
                    para.paragraph_format.left_indent = Cm(0.85)
                    para.paragraph_format.first_line_indent = Cm(-0.45)
                    para.paragraph_format.space_after = Pt(4)
                    prefix = "%d. " % b.get("index", 1) if b.get("ordered") else "• "
                    pr = para.add_run(prefix)
                    pr.font.size = Pt(11)
                    for r in b["runs"]:
                        _docx_run(para, r)
                elif t == "quote":
                    para = doc.add_paragraph()
                    para.paragraph_format.left_indent = Cm(0.7)
                    para.paragraph_format.right_indent = Cm(0.3)
                    para.paragraph_format.space_before = Pt(4)
                    para.paragraph_format.space_after = Pt(8)
                    for r in b["runs"]:
                        _docx_run(para, r, force_color=(0x60, 0x64, 0x6A))
                    _para_left_border(para)
                elif t == "table":
                    _docx_table(doc, b.get("rows") or [], bool(b.get("head")), content_cm)
                    doc.add_paragraph().paragraph_format.space_after = Pt(2)
                elif t == "pre":
                    para = doc.add_paragraph()
                    para.paragraph_format.left_indent = Cm(0.4)
                    para.paragraph_format.line_spacing = 1.3
                    run = para.add_run(b["text"])
                    run.font.name = "Consolas"
                    run.font.size = Pt(9)
                    run.font.color.rgb = RGBColor(0x3E, 0x42, 0x48)
                elif t == "hr":
                    _para_bottom_border(doc.add_paragraph(), color="E2E2E2")
            except Exception:
                continue

        if self.comments:
            hp = doc.add_paragraph(style="Heading 1")
            hp.paragraph_format.space_before = Pt(16)
            run = hp.add_run("精选留言（%d）" % len(self.comments))
            run.font.size = Pt(14)
            run.font.bold = True
            run.font.color.rgb = RGBColor(0x2A, 0x2A, 0x2A)
            for c in self.comments:
                para = doc.add_paragraph()
                para.paragraph_format.space_after = Pt(3)
                r = para.add_run(c.get("nick", ""))
                r.font.size = Pt(9.5)
                r.font.bold = True
                r.font.color.rgb = RGBColor(0x57, 0x6B, 0x95)
                cp = doc.add_paragraph()
                cp.paragraph_format.space_after = Pt(7)
                cr = cp.add_run(c.get("content", ""))
                cr.font.size = Pt(10)
                for rep in c.get("replies") or []:
                    rp = doc.add_paragraph()
                    rp.paragraph_format.left_indent = Cm(0.6)
                    rp.paragraph_format.space_after = Pt(4)
                    rr = rp.add_run("%s：%s" % (rep.get("nick", ""), rep.get("content", "")))
                    rr.font.size = Pt(9)
                    rr.font.color.rgb = RGBColor(0x78, 0x78, 0x78)

        # 页脚
        try:
            fp = doc.sections[0].footer.paragraphs[0]
            fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            fr = fp.add_run("%s · 由「%s v%s」导出" % (COPYRIGHT, APP_NAME, APP_VER))
            fr.font.size = Pt(8)
            fr.font.color.rgb = RGBColor(0x99, 0x99, 0x99)
        except Exception:
            pass

        path = os.path.join(self.root, self.base_name + ".docx")
        doc.save(path)
        return path

    def export(self, formats) -> list:
        self._ensure()
        self.blocks = parse_blocks(self.a.content_html or "")
        out = []
        if self.cfg.get("download_images", True):
            self.download_assets()
        if self.cfg.get("download_audio"):
            self.download_audios()
        if self.cfg.get("download_video"):
            self.download_videos()
        order = ["HTML", "MD", "TXT", "MHTML", "DOCX", "PDF"]
        for fmt in order:
            if fmt not in formats or not formats.get(fmt):
                continue
            try:
                if fmt == "HTML":
                    out.append(self.save_html())
                elif fmt == "MD":
                    out.append(self.save_md())
                elif fmt == "TXT":
                    out.append(self.save_txt())
                elif fmt == "MHTML":
                    out.append(self.save_mhtml())
                elif fmt == "DOCX":
                    out.append(self.save_docx())
                elif fmt == "PDF":
                    out.append(self.save_pdf())
            except Exception as e:
                self.log("%s 导出失败：%s" % (fmt, e))
        self.written = out
        return out


# ---------------- Word 辅助 ----------------
def _docx_run(para, run, default_size=11, force_bold=False, force_color=None,
              default_color=(0x23, 0x23, 0x23)):
    from docx.shared import Pt, RGBColor
    text = run.get("text") or ""
    if not text:
        return
    parts = text.split("\n")
    for i, seg in enumerate(parts):
        if i:
            para.add_run().add_break()
        if not seg:
            continue
        r = para.add_run(seg)
        size = run.get("size") or default_size
        r.font.size = Pt(size)
        r.font.bold = bool(run.get("b")) or force_bold
        r.font.italic = bool(run.get("i"))
        if run.get("u") or run.get("link"):
            r.font.underline = True
        color = force_color or run.get("c") or default_color
        try:
            r.font.color.rgb = RGBColor(*color)
        except Exception:
            pass
        if run.get("mono"):
            r.font.name = "Consolas"
        else:
            r.font.name = "微软雅黑"


def _add_hyperlink(paragraph, url, text, size=None, color="576B95"):
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor
    from docx.oxml import OxmlElement
    part = paragraph.part
    r_id = part.relate_to(url, RT.HYPERLINK, is_external=True)
    hl = OxmlElement("w:hyperlink")
    hl.set(qn("r:id"), r_id)
    new_run = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")
    c = OxmlElement("w:color")
    c.set(qn("w:val"), color)
    rPr.append(c)
    u = OxmlElement("w:u")
    u.set(qn("w:val"), "single")
    rPr.append(u)
    if size is not None:
        sz = OxmlElement("w:sz")
        sz.set(qn("w:val"), str(int(size.pt * 2)))
        rPr.append(sz)
    new_run.append(rPr)
    t = OxmlElement("w:t")
    t.text = text
    new_run.append(t)
    hl.append(new_run)
    paragraph._p.append(hl)


def _para_bottom_border(para, color="E2E2E2", size=6):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    pPr = para._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(size))
    bottom.set(qn("w:space"), "4")
    bottom.set(qn("w:color"), color)
    borders.append(bottom)
    pPr.append(borders)


def _para_left_border(para, color="D6DAE0", size=18):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    pPr = para._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), str(size))
    left.set(qn("w:space"), "8")
    left.set(qn("w:color"), color)
    borders.append(left)
    pPr.append(borders)


def _cell_shading(cell, hexcolor):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hexcolor)
    tcPr.append(shd)


def _docx_image(doc, path, max_cm):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt
    from core.imutil import ensure_embeddable, image_size
    path = ensure_embeddable(path)
    if not path:
        return
    w, h = image_size(path)
    if not w:
        return
    cm = max_cm if w >= 560 else min(max_cm, w * 2.54 / 96.0)
    para = doc.add_paragraph()
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    para.paragraph_format.space_before = Pt(4)
    para.paragraph_format.space_after = Pt(10)
    para.paragraph_format.line_spacing = 1.0
    try:
        para.add_run().add_picture(path, width=Cm(cm))
    except Exception:
        pass


def _docx_table(doc, rows, has_head, content_cm):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt
    if not rows:
        return
    ncol = max(len(r) for r in rows)
    tb = doc.add_table(rows=len(rows), cols=ncol)
    tb.style = "Table Grid"
    try:
        tb.autofit = True
    except Exception:
        pass
    for i, row in enumerate(rows):
        for j in range(ncol):
            cell = tb.cell(i, j)
            txt = row[j] if j < len(row) else ""
            cell.text = ""
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.line_spacing = 1.2
            r = p.add_run(txt)
            r.font.size = Pt(9.5)
            r.font.name = "微软雅黑"
            if has_head and i == 0:
                r.font.bold = True
                _cell_shading(cell, "EEF2F8")
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER


# ---------------- 兼容旧接口 ----------------
_EDGE_CACHE = []


def find_edge() -> str:
    if _EDGE_CACHE:
        return _EDGE_CACHE[0]
    cands = [
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                     r"Microsoft\Edge\Application\msedge.exe"),
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                     r"Microsoft\Edge\Application\msedge.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Microsoft\Edge\Application\msedge.exe"),
    ]
    for c in cands:
        if c and os.path.exists(c):
            _EDGE_CACHE.append(c)
            return c
    _EDGE_CACHE.append("")
    return ""
