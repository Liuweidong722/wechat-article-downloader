# -*- coding: utf-8 -*-
"""纯 Python PDF 排版（fpdf2 + 系统中文字体，自动子集化）。

支持行内样式流式排版：粗体 / 颜色 / 字号差异 / 居中，CJK 逐字断行，
图片按原比例缩放并居中，页脚带页码与版权。
"""
import os
import re

from fpdf import FPDF

FONT_CANDIDATES = [
    ("Deng.ttf", "Dengb.ttf"),
    ("msyh.ttc", "msyhbd.ttc"),
    ("simhei.ttf", "simhei.ttf"),
    ("simkai.ttf", "simkai.ttf"),
    ("simfang.ttf", "simfang.ttf"),
]

_CACHE = {}
FAMILY = "cn"

# 字体缺失、会报错的字符区间（emoji / 变体选择符 / 组合键帽等）
_BAD_RANGES = [
    (0x1F000, 0x1FAFF), (0x1F1E6, 0x1F1FF), (0x2190, 0x21FF), (0x2300, 0x23FF),
    (0x2460, 0x24FF), (0x25A0, 0x27BF), (0x2B00, 0x2BFF), (0xFE00, 0xFE0F),
    (0x20D0, 0x20FF), (0xE000, 0xF8FF),
]


def _font_dir():
    win = os.environ.get("WINDIR", r"C:\Windows")
    return os.path.join(win, "Fonts")


def _ttc_to_ttf(ttc_path, index, dest):
    try:
        from fontTools.ttLib import TTFont
        f = TTFont(ttc_path, fontNumber=index)
        f.save(dest)
        return True
    except Exception:
        return False


def resolve_fonts(cache_dir=None) -> tuple:
    """返回 (常规字体, 粗体字体)，找不到返回 (None, None)"""
    if "f" in _CACHE:
        return _CACHE["f"]
    d = _font_dir()
    cache_dir = cache_dir or os.path.join(os.environ.get("TEMP", "."), "wxdl_fonts")
    try:
        os.makedirs(cache_dir, exist_ok=True)
    except Exception:
        pass
    for reg, bold in FONT_CANDIDATES:
        rp = os.path.join(d, reg)
        bp = os.path.join(d, bold)
        if not os.path.exists(rp):
            continue
        if rp.lower().endswith(".ttc"):
            conv = os.path.join(cache_dir, os.path.splitext(reg)[0] + "_0.ttf")
            if not os.path.exists(conv) and not _ttc_to_ttf(rp, 0, conv):
                continue
            rp = conv
        if os.path.exists(bp) and bp.lower().endswith(".ttc"):
            convb = os.path.join(cache_dir, os.path.splitext(bold)[0] + "_0.ttf")
            if not os.path.exists(convb):
                _ttc_to_ttf(bp, 0, convb)
            bp = convb if os.path.exists(convb) else rp
        elif not os.path.exists(bp):
            bp = rp
        _CACHE["f"] = (rp, bp)
        return rp, bp
    _CACHE["f"] = (None, None)
    return None, None


def pdf_safe(s: str) -> str:
    """去掉字体不支持的字符，避免缺字警告与方块"""
    if not s:
        return ""
    out = []
    for ch in s:
        cp = ord(ch)
        bad = False
        for lo, hi in _BAD_RANGES:
            if lo <= cp <= hi:
                bad = True
                break
        if not bad and (cp == 9 or cp == 10 or cp >= 32):
            out.append(ch)
    txt = "".join(out)
    txt = txt.replace("\u00a0", " ").replace("\u200b", "")
    return txt


class PdfDoc(FPDF):
    def __init__(self, footer_text="", copyright_text=""):
        super().__init__(format="A4")
        self.footer_text = footer_text
        self.copyright_text = copyright_text
        self.set_auto_page_break(True, margin=18)
        self.set_margins(18, 16, 18)
        self.set_title("")

    def footer(self):
        y = self.h - 12
        self.set_draw_color(228, 228, 228)
        self.set_line_width(0.2)
        self.line(self.l_margin, y - 2, self.w - self.r_margin, y - 2)
        self.set_y(y)
        self.set_font(FAMILY, "", 7.5)
        self.set_text_color(150, 150, 150)
        left = " · ".join([x for x in (self.footer_text, self.copyright_text) if x])
        self.cell(0, 5, left, align="L")
        self.set_xy(self.l_margin, y)
        self.cell(0, 5, "第 %d 页" % self.page_no(), align="R")


def _mm_for_image(path, max_w_mm, max_h_mm):
    """返回 (宽, 高)，单位 mm；取不到尺寸返回 (None, None)"""
    from core.imutil import image_size
    w, h = image_size(path)
    if not w or not h:
        return None, None
    nat_w = w * 25.4 / 96.0
    # 微信里截图基本满宽，小图保持原始比例尺寸
    width = max_w_mm if w >= 560 or nat_w > max_w_mm else nat_w
    height = width * h / float(w)
    if height > max_h_mm:
        height = max_h_mm
        width = height * w / float(h)
    return width, height


def _asset_path(assets, src):
    """assets 的 key 是归一化地址，这里做一次兼容查找"""
    if not src or not assets:
        return ""
    from core.imutil import norm_url
    for key in (src, norm_url(src)):
        p = assets.get(key)
        if p:
            return p
    return ""


class _Renderer:
    def __init__(self, pdf: FPDF, bold_ok: bool, copyright_text=""):
        self.pdf = pdf
        self.bold_ok = bold_ok
        self.content_w = pdf.w - pdf.l_margin - pdf.r_margin
        self.copyright_text = copyright_text

    # ---------- 文字 ----------
    def _set_run_font(self, run, default_size, default_color):
        size = run.get("size") or default_size
        style = "B" if (run.get("b") and self.bold_ok) else ""
        self.pdf.set_font(FAMILY, style, size)
        self.pdf.set_text_color(*(run.get("c") or default_color))

    def _tokenize(self, runs, default_size, default_color):
        """把 run 拆成可换行的最小单元（CJK 单字 / 拉丁词 / 空格）"""
        tokens = []
        for run in runs:
            text = pdf_safe(run.get("text") or "")
            if not text:
                continue
            color = run.get("c") or default_color
            size = run.get("size") or default_size
            style = "B" if (run.get("b") and self.bold_ok) else ""
            for piece in re.findall(r"[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]|[^\s\u4e00-\u9fff]+|\s+|\n", text):
                if piece == "\n":
                    tokens.append({"br": True})
                    continue
                if piece.strip() == "":
                    spaces = len(piece)
                    self.pdf.set_font(FAMILY, style, size)
                    w = self.pdf.get_string_width(" " * spaces)
                    if w < 0.4 * spaces:      # 中文字体空格宽度为 0 时兜底
                        w = size * 0.28 * spaces
                    tokens.append({"text": " " * spaces, "style": style, "size": size,
                                   "color": color, "w": w, "space": True})
                    continue
                self.pdf.set_font(FAMILY, style, size)
                w = self.pdf.get_string_width(piece)
                tokens.append({"text": piece, "style": style, "size": size,
                               "color": color, "w": w, "space": False})
        return tokens

    def _split_long(self, tokens, avail):
        """超宽 token（长 URL 等）按字符切分，否则整段会冲出右边距被裁掉"""
        pdf = self.pdf
        out = []
        for tk in tokens:
            w = tk.get("w", 0)
            txt = tk.get("text", "")
            if (w <= avail or tk.get("br") or tk.get("space") or len(txt) < 2):
                out.append(tk)
                continue
            pdf.set_font(FAMILY, tk["style"], tk["size"])
            buf, bw = "", 0.0
            for ch in txt:
                cw = pdf.get_string_width(ch)
                if buf and bw + cw > avail:
                    t2 = dict(tk)
                    t2["text"], t2["w"] = buf, bw
                    out.append(t2)
                    buf, bw = "", 0.0
                buf += ch
                bw += cw
            if buf:
                t2 = dict(tk)
                t2["text"], t2["w"] = buf, bw
                out.append(t2)
        return out

    def paragraph(self, runs, size=10.5, line_h=7.0, align="left", color=(30, 30, 30),
                  space_after=3.4, indent=0.0, bullet="", first_indent=0.0):
        pdf = self.pdf
        tokens = self._tokenize(runs, size, color)
        if not tokens:
            return
        left = pdf.l_margin + indent
        bullet_w = 5.2 if bullet else 0.0
        start_x = left + bullet_w
        avail = self.content_w - indent - bullet_w
        if avail <= 12:
            avail = self.content_w - indent
        tokens = self._split_long(tokens, avail)

        lines, cur, cur_w = [], [], 0.0
        for tk in tokens:
            if tk.get("br"):
                lines.append(cur)
                cur, cur_w = [], 0.0
                continue
            w = tk.get("w", 0)
            if cur and cur_w + w > avail + 0.01:
                while cur and cur[-1].get("space"):
                    cur_w -= cur.pop().get("w", 0)
                lines.append(cur)
                cur, cur_w = [], 0.0
                if tk.get("space"):
                    continue
            cur.append(tk)
            cur_w += w
        if cur:
            lines.append(cur)
        if not lines:
            return

        for li, line in enumerate(lines):
            if not line:
                continue
            line_w = sum(t.get("w", 0) for t in line)
            offset = 0.0
            if align == "center":
                offset = max(0.0, (avail - line_w) / 2.0)
            elif align == "right":
                offset = max(0.0, avail - line_w)
            if pdf.get_y() + line_h > pdf.h - pdf.b_margin - 2:
                pdf.add_page()
            y = pdf.get_y()
            if li == 0 and bullet:
                pdf.set_font(FAMILY, "", size)
                pdf.set_text_color(70, 74, 80)
                pdf.set_xy(left, y)
                pdf.cell(bullet_w, line_h, bullet, align="L")
            cx = start_x + offset
            for tk in line:
                pdf.set_font(FAMILY, tk["style"], tk["size"])
                pdf.set_text_color(*tk["color"])
                pdf.set_xy(cx, y)
                tw = tk.get("w", 0)
                pdf.cell(tw + 0.15, line_h, tk["text"], border=0, align="L")
                cx += tw
            pdf.set_xy(pdf.l_margin, y + line_h)
        pdf.ln(space_after)

    # ---------- 图片 ----------
    def image(self, path):
        from core.imutil import ensure_embeddable
        path = ensure_embeddable(path)
        if not path:
            return
        pdf = self.pdf
        usable_h = pdf.h - pdf.b_margin - pdf.t_margin - 6
        max_h = usable_h if usable_h > 60 else 200
        w, h = _mm_for_image(path, self.content_w, max_h)
        if not w:
            return
        remaining = pdf.h - pdf.b_margin - pdf.get_y() - 5
        if h > remaining:
            if remaining >= 72:      # 剩余空间够用就等比缩小，避免整页留白
                w = remaining * w / h
                h = remaining
            else:
                pdf.add_page()
                if h > usable_h:
                    w, h = _mm_for_image(path, self.content_w, usable_h)
                    if not w:
                        return
        pdf.ln(1.5)
        y = pdf.get_y()
        x = pdf.l_margin + (self.content_w - w) / 2.0
        try:
            pdf.image(path, x=x, y=y, w=w, h=h)
        except Exception:
            return
        pdf.set_y(y + h + 3)


def render_pdf(out_path, title, meta_lines, blocks, assets, comments=None,
               footer="", copyright_text="", body_size=10.5):
    reg, bold = resolve_fonts()
    if not reg:
        raise RuntimeError("系统中未找到可用的中文字体")
    bold_ok = bool(bold and bold != reg)
    pdf = PdfDoc(footer, copyright_text)
    pdf.add_font(FAMILY, "", reg)
    if bold_ok:
        pdf.add_font(FAMILY, "B", bold)
    pdf.set_auto_page_break(True, margin=18)
    pdf.add_page()
    r = _Renderer(pdf, bold_ok, copyright_text)
    cw = r.content_w

    # 标题
    t_size = 17.5 if len(title) <= 30 else 15.5
    r.paragraph([{"text": title, "b": True}], size=t_size, line_h=t_size * 0.68,
                color=(26, 26, 26), space_after=2.6)
    # 元信息
    for line in meta_lines:
        if not line:
            continue
        r.paragraph([{"text": line}], size=8.6, line_h=5.0,
                    color=(138, 138, 138), space_after=0.6)
    pdf.ln(2.4)
    pdf.set_draw_color(226, 226, 226)
    pdf.set_line_width(0.25)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
    pdf.ln(5)

    for b in blocks:
        t = b.get("t")
        try:
            if t == "h":
                lvl = b.get("level", 2)
                size = {1: 15, 2: 13.5, 3: 12, 4: 11.2}.get(lvl, 11)
                pdf.ln(2.2 if pdf.get_y() > pdf.t_margin + 30 else 0.6)
                runs = [dict(x, b=True) for x in b["runs"]]
                r.paragraph(runs, size=size, line_h=size * 0.72,
                            align="left", color=(25, 25, 25), space_after=2.6)
            elif t == "p":
                align = b.get("align") or "left"
                r.paragraph(b["runs"], size=body_size, line_h=body_size * 0.64,
                            align=align if align != "justify" else "left",
                            space_after=4.0)
            elif t == "quote":
                y0 = pdf.get_y()
                pdf.set_fill_color(246, 247, 249)
                r.paragraph(b["runs"], size=body_size - 0.4, line_h=(body_size - 0.4) * 0.64,
                            color=(96, 100, 106), space_after=3.0, indent=4.0)
                if pdf.get_y() > y0:
                    pdf.set_draw_color(214, 218, 224)
                    pdf.set_line_width(0.9)
                    pdf.line(pdf.l_margin + 1.2, y0 + 0.6, pdf.l_margin + 1.2,
                             max(y0 + 0.6, pdf.get_y() - 3.2))
            elif t == "li":
                prefix = ("%d. " % b.get("index", 1)) if b.get("ordered") else "• "
                r.paragraph(b["runs"], size=body_size, line_h=body_size * 0.64,
                            space_after=1.8, indent=2.0, bullet=prefix)
            elif t == "img":
                local = _asset_path(assets, b.get("src"))
                if local and os.path.exists(local):
                    r.image(local)
            elif t == "table":
                _render_table(pdf, b.get("rows") or [], cw, bool(b.get("head")))
            elif t == "pre":
                r.paragraph([{"text": b.get("text", "")}],
                            size=8.6, line_h=5.2, color=(62, 66, 72),
                            space_after=3.2, indent=3.0)
            elif t == "hr":
                pdf.ln(1.6)
                pdf.set_draw_color(230, 230, 230)
                pdf.set_line_width(0.2)
                pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
                pdf.ln(4)
        except Exception:
            continue

    if comments:
        pdf.ln(5)
        r.paragraph([{"text": "精选留言（%d）" % len(comments), "b": True}],
                    size=12, line_h=7.2, color=(30, 30, 30), space_after=2.6)
        for c in comments:
            r.paragraph([{"text": c.get("nick", ""), "c": (87, 107, 149)}],
                        size=9.4, line_h=5.6, space_after=0.6)
            r.paragraph([{"text": c.get("content", "")}], size=9.8, line_h=5.8,
                        color=(52, 54, 58), space_after=1.4)
            for rep in c.get("replies") or []:
                r.paragraph([{"text": "%s：%s" % (rep.get("nick", ""), rep.get("content", ""))}],
                            size=9.0, line_h=5.4, color=(120, 122, 128),
                            space_after=0.8, indent=5.0)
            pdf.ln(1.2)

    pdf.output(out_path)
    return out_path


def _render_table(pdf, rows, content_w, has_head=True):
    if not rows:
        return
    from fpdf.fonts import FontFace
    pdf.ln(1.2)
    pdf.set_font(FAMILY, "", 9)
    pdf.set_text_color(45, 45, 45)
    pdf.set_draw_color(220, 222, 226)
    try:
        with pdf.table(borders_layout="ALL", line_height=5.6, text_align="LEFT",
                       first_row_as_headings=has_head,
                       headings_style=FontFace(emphasis="BOLD"),
                       width=content_w, wrapmode="CHAR") as table:
            for r in rows[:300]:
                row = table.row()
                for cell in r[:12]:
                    row.cell(pdf_safe(str(cell)))
    except Exception:
        for r in rows[:300]:
            pdf.multi_cell(content_w, 5.4, " | ".join(pdf_safe(str(c)) for c in r),
                           wrapmode="CHAR", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)
