# -*- coding: utf-8 -*-
"""写系统剪贴板（纯 ctypes，不依赖第三方库）

注意：64 位下必须显式声明 restype/argtypes，否则 HGLOBAL 会被截断成 32 位，
GlobalLock 返回 0，随后 memmove 直接访问违例。
"""
import ctypes

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def set_clipboard(text):
    """返回 (ok, err)"""
    data = str(text or "")
    if not data:
        return False, "没有可复制的内容"
    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        u32.OpenClipboard.argtypes = [ctypes.c_void_p]
        u32.OpenClipboard.restype = ctypes.c_bool
        u32.EmptyClipboard.restype = ctypes.c_bool
        u32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        u32.SetClipboardData.restype = ctypes.c_void_p
        u32.CloseClipboard.restype = ctypes.c_bool
        k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        k32.GlobalAlloc.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        k32.GlobalUnlock.restype = ctypes.c_bool
    except Exception as e:
        return False, "系统接口不可用：%s" % e

    if not u32.OpenClipboard(None):
        return False, "剪贴板正被其它程序占用，请稍后再试"
    try:
        u32.EmptyClipboard()
        buf = ctypes.create_unicode_buffer(data)
        size = ctypes.sizeof(buf)
        h = k32.GlobalAlloc(GMEM_MOVEABLE, size)
        if not h:
            return False, "内存分配失败"
        p = k32.GlobalLock(h)
        if not p:
            return False, "内存锁定失败"
        ctypes.memmove(p, buf, size)
        k32.GlobalUnlock(h)
        if not u32.SetClipboardData(CF_UNICODETEXT, h):
            return False, "写入剪贴板失败"
        # 所有权已交给系统，不能再 GlobalFree
        return True, ""
    except Exception as e:
        return False, str(e)
    finally:
        try:
            u32.CloseClipboard()
        except Exception:
            pass


def get_clipboard():
    try:
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        u32.GetClipboardData.argtypes = [ctypes.c_uint]
        u32.GetClipboardData.restype = ctypes.c_void_p
        k32.GlobalLock.argtypes = [ctypes.c_void_p]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        if not u32.OpenClipboard(None):
            return ""
        try:
            h = u32.GetClipboardData(CF_UNICODETEXT)
            if not h:
                return ""
            p = k32.GlobalLock(h)
            if not p:
                return ""
            try:
                return ctypes.wstring_at(p)
            finally:
                k32.GlobalUnlock(h)
        finally:
            u32.CloseClipboard()
    except Exception:
        return ""
