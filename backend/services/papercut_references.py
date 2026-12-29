"""Approved IHChina facts only. Never forward images, credentials or user URLs."""
import http.client
import re
import threading
import time
import urllib.request

# The keys below form the offline snapshot. Only reviewed terms can drive drawing.
PROFILES = {
    "yangzhou": {
        "name": "扬州剪纸", "area": "江苏省扬州市",
        "url": "https://www.ihchina.cn/project_details/20180.html",
        "terms": {"尖如麦芒": "lance", "缺如锯齿": "teeth", "线如胡须": "fine"},
        "note": "参考张永寿总结的尖、缺、线等造型特点，用细长叶纹和锯齿镂空重新组织画面。朱红为本站配色。",
    },
    "yuxian": {
        "name": "蔚县剪纸", "area": "河北省蔚县",
        "url": "https://www.ihchina.cn/project_details/20184.html",
        "terms": {"阴刻为主": "incised", "阳刻为辅": "outline", "多色点染": "dye"},
        "note": "参考以阴刻为主、阳刻为辅的技法，用分区叠色模拟多色点染。纹样与配色为数字创作。",
    },
    "ansai": {
        "name": "陕北安塞剪纸", "project": "安塞剪纸", "area": "陕西省安塞县",
        "url": "https://www.ihchina.cn/project_details/20174.html",
        "terms": {"线条粗犷明快": "ansai"},
        "note": "以大块留红和宽月牙表现粗犷明快的线条。纹样与配色为本站数字设计。",
    },
    "guangling": {
        "name": "广灵剪纸", "project": "广灵染色剪纸", "area": "山西省广灵县",
        "url": "https://www.ihchina.cn/project_details/13935.html",
        "terms": {"刀刻染色": "dye"},
        "note": "参考广灵染色剪纸的刀刻染色，以纤细轮廓分隔明亮色块。纹样与配色为本站数字设计。",
    },
    "yueqing": {
        "name": "乐清细纹刻纸", "project": "乐清细纹刻纸", "area": "浙江省乐清市",
        "url": "https://www.ihchina.cn/project_details/13929.html",
        "terms": {"细如发丝": "yueqing"},
        "note": "以密排的几何细线模拟细纹刻纸的细密效果。纹样与配色为本站数字设计。",
    },
    "zhangpu": {
        "name": "漳浦剪纸", "project": "漳浦剪纸", "area": "福建省漳浦县",
        "url": "https://www.ihchina.cn/project_details/13950",
        "terms": {"阳剪为主": "zhangpu"},
        "note": "参考阳剪为主的构图，用成排弧线表现羽毛与花瓣。纹样与配色为本站数字设计。",
    },
    "foshan": {
        "name": "佛山铜凿剪纸", "project": "广东剪纸", "area": "广东省佛山市",
        "url": "https://www.ihchina.cn/project_details/20177.html",
        "terms": {"铜凿剪纸": "dye"},
        "note": "参考广东剪纸中的佛山铜凿剪纸，以明暗珠点模拟铜箔质感。纹样与配色为本站数字设计。",
    },
}
_cache = {}
_locks = {key: threading.Lock() for key in PROFILES}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _fetch(url):
    with urllib.request.build_opener(_NoRedirect).open(url, timeout=4) as response:
        return response.read(256 * 1024).decode("utf-8")


def _extract(profile, page):
    text = re.sub(r"<!--.*?-->", "", page, flags=re.S)
    title = re.search(r"<title>(.*?)</title>", text, re.S)
    if not title or not title[1].startswith("剪纸（" + profile.get("project", profile["name"]) + "）"):
        return ()
    body = text.partition("</title>")[2].split("相关传承人")[0]
    if "申报地区或单位：" + profile["area"] not in body:
        return ()
    return tuple(tag for term, tag in profile["terms"].items() if term in body)


def lookup(key, online=True):
    profile = PROFILES[key]
    tags = tuple(profile["terms"].values())
    state = "本地审核资料"
    if online:
        with _locks[key]:
            expiry, found = _cache.get(key, (0, ()))
            if expiry <= time.monotonic():
                try:
                    found = _extract(profile, _fetch(profile["url"]))
                except (OSError, UnicodeError, http.client.HTTPException):
                    found = ()
                valid = found == tags
                _cache[key] = time.monotonic() + (86400 if valid else 300), found
                state = "官网原文已核对"
            else:
                state = "官网核对缓存"
            if found == tags:
                tags = found
            else:
                state = "官网未核实，使用本地审核资料"
    return dict(key=key, name=profile["name"], url=profile["url"],
                note=profile["note"], status=state, features=list(tags))
