# -*- coding: utf-8 -*-
"""图片工具：统一转成 Word / PDF 都能嵌入的格式，并提供尺寸信息"""
import hashlib
import html as htmlmod
import os


def is_svg(data: bytes) -> bool:
    """判断返回内容是不是 SVG（微信 wx_fmt=svg 的图标）"""
    if not data:
        return False
    head = bytes(data[:4096]).lstrip().lower()
    if head.startswith(b"<svg"):
        return True
    if b"<svg" in head[:1200]:
        return True
    return False


def svg_to_png(data_or_path, dest_base: str) -> str:
    """SVG 转 PNG（svglib + reportlab）。失败返回空串，由调用方决定降级。"""
    try:
        from io import BytesIO
        from svglib.svglib import svg2rlg
        from reportlab.graphics import renderPM
        if isinstance(data_or_path, (bytes, bytearray)):
            raw = bytes(data_or_path)
        else:
            with open(data_or_path, "rb") as f:
                raw = f.read()
        drawing = svg2rlg(BytesIO(raw))
        if drawing is None:
            return ""
        out = dest_base + ".png"
        renderPM.drawToFile(drawing, out, fmt="PNG", dpi=192, bg=0xFFFFFF)
        return out if os.path.exists(out) and os.path.getsize(out) > 0 else ""
    except Exception:
        return ""


def norm_url(u: str) -> str:
    """统一图片地址：反转义、补协议、去 fragment，保证查找 key 一致"""
    if not u:
        return ""
    u = htmlmod.unescape(str(u)).strip().strip('"\'')
    if u.startswith("//"):
        u = "https:" + u
    if u.startswith("http://"):
        u = "https://" + u[7:]
    return u.split("#")[0].strip()

_TMP_DIR = None
_EMBED_OK = (".png", ".jpg", ".jpeg", ".gif", ".bmp")


def tmp_dir() -> str:
    global _TMP_DIR
    if _TMP_DIR:
        return _TMP_DIR
    base = os.path.join(os.environ.get("TEMP", "."), "wxdl_img")
    try:
        os.makedirs(base, exist_ok=True)
    except Exception:
        base = os.environ.get("TEMP", ".")
    _TMP_DIR = base
    return base


def image_size(path):
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size
    except Exception:
        return (0, 0)


def ensure_embeddable(path: str) -> str:
    """webp / avif / tiff / svg 等 Word、PDF 不支持的格式转 PNG（结果缓存）"""
    if not path or not os.path.exists(path):
        return ""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".bmp"):
        return path
    out = os.path.join(tmp_dir(), "conv_" + hashlib.md5(path.encode("utf-8")).hexdigest()[:16] + ".png")
    if os.path.exists(out) and os.path.getsize(out) > 0:
        return out
    if ext == ".svg":
        return svg_to_png(path, os.path.splitext(out)[0])
    try:
        from PIL import Image
        with Image.open(path) as im:
            im.load()
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGBA" if ("A" in im.getbands() or im.mode == "P") else "RGB")
            im.save(out, "PNG")
        return out
    except Exception:
        return path if ext in _EMBED_OK else ""
