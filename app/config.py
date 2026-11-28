# -*- coding: utf-8 -*-
"""全局配置与路径管理"""
import json
import os
import sys

APP_NAME = "微信公众号下载器"
APP_ID = "WeChatDownloader51"
VERSION = "5.1.12"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")


def app_dir() -> str:
    """程序所在目录（打包后为 exe 目录）"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def resource_dir() -> str:
    """只读资源目录（web 前端等）"""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return base
    return app_dir()


def data_dir() -> str:
    """可写数据目录：%APPDATA%\\WeChatDownloader51"""
    root = os.environ.get("APPDATA") or os.path.expanduser("~")
    p = os.path.join(root, APP_ID)
    os.makedirs(p, exist_ok=True)
    return p


def default_download_dir() -> str:
    home = os.path.expanduser("~")
    for name in ("Documents", "文档"):
        cand = os.path.join(home, name)
        if os.path.isdir(cand):
            return os.path.join(cand, "微信公众号下载")
    return os.path.join(home, "微信公众号下载")


CONFIG_FILE = os.path.join(data_dir(), "config.json")
SUBS_FILE = os.path.join(data_dir(), "subscriptions.json")
DB_FILE = os.path.join(data_dir(), "articles.db")

DEFAULT_CONFIG = {
    "out_dir": default_download_dir(),
    "theme": "dark",
    "formats": {"HTML": True, "MD": False, "TXT": False, "MHTML": False,
                "PDF": False, "DOCX": False},
    "download_images": True,
    "download_cover": True,
    "download_video": False,
    "download_audio": False,
    "download_comments": False,
    "date_prefix": False,
    "group_by_account": True,
    "name_template": "{date}-{title}",
    "threads": 2,
    "interval": 2.0,
    "retry": 2,
    "skip_downloaded": True,
    "only_original": False,
    "keyword": "",
    "start_date": "",
    "end_date": "",
    "max_pages": 0,
    "proxy_port": 18923,
    "mcp_enabled": False,
    "mcp_port": 4545,
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg["formats"] = dict(DEFAULT_CONFIG["formats"])
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            for k, v in saved.items():
                if k == "formats" and isinstance(v, dict):
                    cfg["formats"].update(v)
                else:
                    cfg[k] = v
    except Exception:
        pass
    return cfg


def save_config(cfg: dict) -> None:
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_FILE)
