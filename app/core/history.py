# -*- coding: utf-8 -*-
"""公众号合集 / 专辑接口（无需任何微信凭证）"""
import json
import time

from core.wxparse import WeChatError, normalize_url, parse_params, _clean_text

# ---------------- 合集 / 专辑（无需 key） ----------------
def fetch_album(session, url_or_biz, album_id=None, on_page=None, max_rounds=200, should_stop=None):
    p = parse_params(url_or_biz) if album_id is None else {"biz": url_or_biz, "album_id": album_id}
    biz, aid = p.get("biz"), p.get("album_id")
    if not (biz and aid):
        raise WeChatError("合集链接缺少 __biz 或 album_id 参数")
    items = []
    seen = set()
    begin_msgid, begin_itemidx = "", ""
    album_title = ""
    for rnd in range(max_rounds):
        if should_stop and should_stop():
            break
        api = ("https://mp.weixin.qq.com/mp/appmsgalbum?action=getalbum&__biz=%s&album_id=%s"
               "&count=10&begin_msgid=%s&begin_itemidx=%s&f=json" % (biz, aid, begin_msgid, begin_itemidx))
        r = session.get(api, timeout=25, headers={"Referer": normalize_url(url_or_biz) if url_or_biz.startswith("http") else "https://mp.weixin.qq.com/"})
        try:
            data = r.json()
        except Exception:
            raise WeChatError("合集接口返回异常，可能已被风控")
        resp = data.get("getalbum_resp") or {}
        base = data.get("base_resp") or {}
        if base.get("ret") not in (0, None):
            raise WeChatError("合集接口错误 ret=%s %s" % (base.get("ret"), base.get("errmsg", "")))
        album_title = resp.get("title") or resp.get("album_title") or album_title
        lst = resp.get("article_list") or []
        # 微信在翻页边界偶尔把 article_list 从数组变成单个对象，
        # 直接 for 会把 dict 的键当元素，报 "'str' object has no attribute 'get'"
        if isinstance(lst, dict):
            lst = [lst]
        if not isinstance(lst, list):
            break
        valid = [a for a in lst if isinstance(a, dict)]
        if not valid:
            break
        for a in valid:
            mid = str(a.get("msgid") or "")
            idx = str(a.get("itemidx") or "1")
            if (mid, idx) in seen:
                continue
            seen.add((mid, idx))
            u = a.get("url") or ""
            if u.startswith("http://"):
                u = "https://" + u[7:]
            items.append({
                "biz": biz, "mid": mid, "idx": idx,
                "title": _clean_text(a.get("title") or ""),
                "digest": _clean_text(a.get("digest") or ""),
                "url": u, "cover": a.get("cover_img_1_1") or a.get("cover") or "",
                "publish_ts": int(a.get("create_time") or a.get("update_time") or 0),
                "read_num": a.get("read_num"), "like_num": a.get("like_num"),
                "original": bool(a.get("is_original")), "sub": False,
            })
        if on_page:
            on_page(rnd + 1, len(items), resp.get("total_count"))
        if str(resp.get("continue_flag")) not in ("1", "True", "true"):
            break
        begin_msgid = valid[-1].get("msgid") or ""
        begin_itemidx = valid[-1].get("itemidx") or ""
        if not begin_msgid:
            break
        time.sleep(0.5)
    items.sort(key=lambda x: x["publish_ts"], reverse=True)
    return {"album_id": aid, "biz": biz, "title": album_title, "items": items}
