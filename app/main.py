# -*- coding: utf-8 -*-
"""程序入口：pywebview 窗口"""
import os
import sys
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)


def _enable_dpi_awareness():
    """必须在创建任何窗口之前调用：让进程与 WebView2 的 DPI 认知一致。
    否则高缩放屏上窗口按物理像素创建、网页按 2 倍渲染，界面会被放大一倍。"""
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_AWARE
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    except Exception:
        pass


_enable_dpi_awareness()

import webview  # noqa: E402

from api import Api  # noqa: E402
from config import APP_NAME, VERSION, resource_dir  # noqa: E402


def web_dir():
    """返回前端目录。

    WebView2 会按 file:// 路径把 HTML / JS 一起缓存住，改版后仍然加载旧前端
    （表现为「界面没变化、新按钮点了没反应」）。这里把资源复制到带版本号的目录，
    路径一变缓存自然失效；同一版本内若源文件有改动也会覆盖更新。
    """
    src = None
    for cand in (os.path.join(resource_dir(), "web"), os.path.join(BASE, "web")):
        if os.path.exists(os.path.join(cand, "index.html")):
            src = cand
            break
    if not src:
        raise RuntimeError("web 资源缺失")
    try:
        import shutil
        from config import data_dir
        dst = os.path.join(data_dir(), "web", VERSION)
        os.makedirs(dst, exist_ok=True)
        for name in os.listdir(src):
            s = os.path.join(src, name)
            if not os.path.isfile(s):
                continue
            d = os.path.join(dst, name)
            try:
                stale = (not os.path.exists(d)
                         or os.path.getsize(d) != os.path.getsize(s)
                         or os.path.getmtime(d) < os.path.getmtime(s))
                if stale:
                    shutil.copy2(s, d)
            except Exception:
                pass
        if os.path.exists(os.path.join(dst, "index.html")):
            return dst
    except Exception as e:
        _diag("web_dir copy err %s" % e)
    return src


def selftest():
    """打包后自检：验证依赖与资源是否完整"""
    lines = ["WXDL_SELFTEST %s" % time.strftime("%Y-%m-%d %H:%M:%S")]
    try:
        from config import load_config
        cfg = load_config()
        lines.append("config ok out_dir=%s" % cfg.get("out_dir"))
        import requests, lxml, docx, fpdf, openpyxl  # noqa
        lines.append("deps ok requests/lxml/docx/fpdf/openpyxl")
        from core import db
        db.init()
        lines.append("db ok %s" % db.stats())
        lines.append("web ok %s" % web_dir())
        from core.pdfwriter import resolve_fonts
        lines.append("font ok %s" % (resolve_fonts()[0],))
        from core.blocks import parse_blocks
        from core.imutil import ensure_embeddable
        lines.append("blocks ok %d" % len(parse_blocks("<div><p>自检 hello</p><img src='x.png'></div>")))
        from PIL import Image  # noqa
        lines.append("pillow ok %s" % Image.__version__)
        from api import Api
        a = Api()
        lines.append("api ok version=%s" % a.state()["version"])
    except Exception as e:
        import traceback
        lines.append("FAIL %s\n%s" % (e, traceback.format_exc()))
    txt = "\n".join(lines)
    for p in (os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "selftest.log"),
              os.path.join(os.environ.get("APPDATA", "."), "WeChatDownloader51", "selftest.log")):
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(txt)
        except Exception:
            pass


def _diag(msg):
    try:
        p = os.path.join(os.environ.get("APPDATA", "."), "WeChatDownloader51", "startup.log")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


_MUTEX = None


def _activate_existing():
    """把已经存在的窗口拉到最前：还原 + 置前 + 任务栏闪一下"""
    try:
        import ctypes
        u = ctypes.windll.user32
        h = _hwnd_by_title("微信公众号下载器")
        if not h:
            return False
        u.ShowWindow(h, 9)          # SW_RESTORE
        u.SetForegroundWindow(h)
        u.FlashWindow(h, True)
        return True
    except Exception as e:
        _diag("activate err %s" % e)
        return False


def _single_instance():
    """命名互斥体：只允许一个实例。

    多个实例共用同一个 WebView2 用户数据目录，后开的那个容易白屏 / 点不动，
    用户看到的就是「双击了没反应 / 界面停住」。已经在跑时把旧窗口拉到前台即可。
    """
    global _MUTEX
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.restype = ctypes.c_void_p
        h = k32.CreateMutexW(None, False, "Local\\WeChatDownloader51_SingleInstance")
        if not h:
            return True
        if k32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
            _diag("second instance -> activate existing")
            if not _activate_existing():
                # 旧实例还没建好窗口，稍等再试一次
                time.sleep(1.2)
                _activate_existing()
            return False
        _MUTEX = h                          # 保活，进程退出由系统释放
        return True
    except Exception as e:
        _diag("mutex err %s" % e)
        return True


def _hwnd_by_title(part):
    """按标题（子串）查找顶层可见窗口句柄"""
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(h, _):
            if not u.IsWindowVisible(h):
                return True
            n = u.GetWindowTextLengthW(h)
            if n <= 0:
                return True
            b = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(h, b, n + 1)
            if part in b.value:
                found.append(h)
            return True

        u.EnumWindows(cb, 0)
        return found[0] if found else 0
    except Exception as e:
        _diag("enum win err %s" % e)
        return 0


def _force_size(title, w, h):
    """用 SetWindowPos 按物理像素设置窗口尺寸。
    WinForms 的 AutoScaleMode.Dpi 会把自己的窗口限制在“逻辑屏幕”内，
    高缩放屏上 create_window 给的尺寸会被压回半屏，这里直接用 Win32 覆写。"""
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
        for _ in range(48):
            time.sleep(0.25)
            hwnd = _hwnd_by_title(title)
            if not hwnd:
                continue
            r = wintypes.RECT()
            u.GetWindowRect(hwnd, ctypes.byref(r))
            cw, ch = r.right - r.left, r.bottom - r.top
            if abs(cw - w) <= 20 and abs(ch - h) <= 20:
                _diag("force_size ok %dx%d" % (cw, ch))
                return
            sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
            x = max(0, (sw - w) // 2)
            y = max(0, (sh - h) // 2 - 30)
            u.SetWindowPos(hwnd, 0, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE)
            _diag("force_size %dx%d (was %dx%d)" % (w, h, cw, ch))
    except Exception as e:
        _diag("force_size err %s" % e)


def dpi_scale() -> float:
    """进程为 DPI-aware 时，窗口尺寸要按系统缩放放大，否则界面会被放大成大字号"""
    try:
        import ctypes
        dpi = ctypes.windll.user32.GetDpiForSystem()
        sw = ctypes.windll.user32.GetSystemMetrics(0)
        sh = ctypes.windll.user32.GetSystemMetrics(1)
        _diag("dpi=%s screen=%sx%s" % (dpi, sw, sh))
        if dpi and 60 <= dpi <= 480:
            return max(1.0, round(dpi / 96.0, 2))
    except Exception as e:
        _diag("dpi query failed: %s" % e)
    return 1.0


def main():
    # 重复双击时不再开第二个进程：直接把已有窗口拉到前台，避免多开白屏
    if not _single_instance():
        return
    api = Api()
    api.log("界面加载中…")
    idx = os.path.join(web_dir(), "index.html")
    bg = "#f2f4f7" if api.cfg.get("theme") == "light" else "#101318"
    k = dpi_scale()
    tw, th = int(1180 * k), int(800 * k)          # 目标物理像素尺寸
    try:
        import ctypes
        sw = ctypes.windll.user32.GetSystemMetrics(0)
        sh = ctypes.windll.user32.GetSystemMetrics(1)
        if sw > 200 and sh > 200:
            tw = min(tw, int(sw * 0.96))
            th = min(th, int(sh * 0.94))
    except Exception:
        pass
    # pywebview 会自己把逻辑尺寸乘上 DPI 缩放（winforms 后端 _scale），所以这里直接给逻辑像素；
    # 注意 min_size 同样会被乘一次，给逻辑值即可，别预先乘 k —— 否则最小值被放大到接近全屏。
    w, h = 1180, 800
    api.log("窗口目标 %dx%d（缩放 %.2f）" % (tw, th, k))
    window = webview.create_window(
        "%s v%s" % (APP_NAME, VERSION),
        url=idx,
        js_api=api,
        width=w, height=h,
        min_size=(980, 660),
        background_color=bg,
        # 允许选中/复制文字（日志、链接、提示都要能复制；按钮等由 CSS 单独禁止选择）
        text_select=True,
    )
    api._window = window

    loaded_state = {"ok": False}

    def on_loaded():
        loaded_state["ok"] = True
        api.log("界面已就绪")
        # 首次显示时置前：从安装程序/资源管理器启动时偶发被其它窗口压住，
        # 用户会以为「点了没反应」，所以主动还原 + 置前一次
        threading.Thread(target=_activate_existing, daemon=True).start()
        # 开发/自检用：WXDL_AUTOJS 里的 JS 会在页面加载后执行（只在设置了环境变量时生效）
        js = os.environ.get("WXDL_AUTOJS")
        if js:
            try:
                window.evaluate_js("setTimeout(function(){%s\n}, 2400);" % js)
            except Exception as e:
                _diag("autojs err %s" % e)

    window.events.loaded += on_loaded

    def _watch_load():
        """15 秒还没加载完就别让用户对着空窗口干等，直接说清楚"""
        time.sleep(15)
        if loaded_state["ok"]:
            return
        _diag("页面 15 秒未加载完成")
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0,
                "界面加载超时（15 秒）。\n\n"
                "常见原因：Edge WebView2 运行时异常，或被安全软件拦截。\n"
                "请关闭本窗口后重新打开；仍然不行可安装“Microsoft Edge WebView2 Runtime”后重试。\n\n"
                "详细日志：%APPDATA%\\WeChatDownloader51\\startup.log",
                "微信公众号下载器", 0x30)
        except Exception:
            pass

    try:
        threading.Thread(target=_watch_load, daemon=True).start()
    except Exception:
        pass
    def on_closing():
        api.shutdown()
        return True

    window.events.closing += on_closing

    # 启动前就起线程：pywebview 的 start(func=...) 在部分版本上拿不到 JS 上下文，
    # 后台线程里 evaluate_js 会死等，所以这里纯 Win32 改窗口尺寸，不碰 JS。
    try:
        threading.Thread(target=_force_size,
                         args=("%s v%s" % (APP_NAME, VERSION), tw, th),
                         daemon=True).start()
    except Exception as e:
        _diag("force thread err %s" % e)

    # pywebview 在非 private 模式下会把内置 HTTP 服务的端口固定成 42001，
    # 导致页面 URL 永远不变，WebView2 直接用磁盘缓存里的旧 index.html
    # （现象：改了前端、升级了版本，界面还是老样子）。
    # 每次换一个空闲端口，URL 一变缓存自然失效。
    def _free_port():
        import socket
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])
        finally:
            s.close()

    webview.start(gui="edgechromium",
                  debug=bool(os.environ.get("WXDL_DEBUG")),
                  private_mode=False,
                  http_port=_free_port(),
                  storage_path=os.path.join(os.environ.get("APPDATA", "."),
                                            "WeChatDownloader51", "webview"))


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
        sys.exit(0)
    try:
        main()
    except Exception as e:
        import traceback
        err = traceback.format_exc()
        try:
            log = os.path.join(os.environ.get("APPDATA", "."), "WeChatDownloader51", "crash.log")
            os.makedirs(os.path.dirname(log), exist_ok=True)
            with open(log, "a", encoding="utf-8") as f:
                f.write("\n=== %s ===\n%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), err))
        except Exception:
            pass
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, "启动失败：\n%s" % err[-800:], "微信公众号下载器", 0x10)
        except Exception:
            print(err)
