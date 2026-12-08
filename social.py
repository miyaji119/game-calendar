"""Official social-account placeholders.

The account pages are authoritative references, but their HTML is not a
stable event API. Keep them visible as empty, read-only sources until a
platform-specific parser is verified; never turn page text into guessed
calendar events.
"""

from __future__ import annotations

from calendar_core import DataError, GAME_NAMES

XBYD_SOCIAL_SOURCES = (
    {
        "id": "social-xbyd-xiaohongshu",
        "name": "小红书 · 星布谷地（企业认证）",
        "provider": "social",
        "platform": "小红书",
        "game": "xbyd",
        "url": "https://xhslink.cn/o/30l6ANyp4I5",
        "official_verified": True,
        "read_only": True,
    },
    {
        "id": "social-xbyd-weibo",
        "name": "微博 · 星布谷地（企业认证）",
        "provider": "social",
        "platform": "微博",
        "game": "xbyd",
        "url": "https://weibo.com/u/7905092110",
        "official_verified": True,
        "read_only": True,
    },
)

# Bilibili's public投稿 endpoint is currently returning 412. Keep every
# account visible without treating ordinary投稿 as calendar data.
BILIBILI_SOCIAL_SOURCES = tuple({
    "id": f"social-{game}-bilibili",
    "name": f"B站 · {GAME_NAMES[game]}（官方账号待确认）",
    "provider": "social",
    "platform": "B站",
    "game": game,
    "placeholder": True,
    "read_only": True,
    **({"uid": uid, "url": f"https://space.bilibili.com/{uid}", "official_verified": True,
        "name": f"B站 · {GAME_NAMES[game]}（已核验官方账号，接口待恢复）"} if uid else {"official_verified": False}),
} for game, uid in (
    ("genshin", "401742377"), ("hsr", "1340190821"), ("zzz", "1636034895"),
    ("hi3", "27534330"), ("tot", "436175352"), ("xbyd", "3546622923377024"),
))

SOCIAL_SOURCES = XBYD_SOCIAL_SOURCES + BILIBILI_SOCIAL_SOURCES


def live_sources() -> list[dict]:
    return [dict(source) for source in SOCIAL_SOURCES]


def validate_source(source: dict):
    known = {item["id"]: item for item in SOCIAL_SOURCES}.get(source.get("id"))
    if not known or source.get("provider") != "social":
        raise DataError("社媒源必须来自已登记的官方账号列表")
    for key in ("game", "platform", "placeholder", "read_only"):
        if source.get(key) != known.get(key):
            raise DataError(f"社媒源 {key} 与已登记账号不匹配")
    if known["platform"] == "B站":
        if source.get("uid") != known.get("uid") or source.get("url") != known.get("url"):
            raise DataError("B站社媒源 UID / URL 与已核验账号不匹配")
        if source.get("official_verified") is not known.get("official_verified"):
            raise DataError("B站社媒源认证状态不匹配")
    else:
        if source.get("url") != known["url"] or source.get("official_verified") is not True:
            raise DataError("星布谷地社媒源必须使用已确认的企业认证账号")


def collect(source: dict) -> tuple[list[dict], dict]:
    """Return an honest empty placeholder; no social page is scraped here."""
    validate_source(source)
    return [], {
        "kind": "social",
        "state": "placeholder",
        "complete": True,
        "posts_seen": 0,
        "parsed": 0,
        "review": [],
        "limited": True,
        "provider_note": "社媒账号已登记；平台接口/账号核验未完成，当前为空占位，不写入活动",
    }
