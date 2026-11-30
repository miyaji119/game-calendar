"""Official social-account placeholders.

The account pages are authoritative references, but their HTML is not a
stable event API. Keep them visible as empty, read-only sources until a
platform-specific parser is verified; never turn page text into guessed
calendar events.
"""

from __future__ import annotations

from calendar_core import DataError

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


def live_sources() -> list[dict]:
    return [dict(source) for source in XBYD_SOCIAL_SOURCES]


def validate_source(source: dict):
    if source.get("game") != "xbyd" or source.get("platform") not in {"小红书", "微博"}:
        raise DataError("星布谷地社媒源必须是小红书或微博官方账号")
    if source.get("url") not in {item["url"] for item in XBYD_SOCIAL_SOURCES}:
        raise DataError("星布谷地社媒源 URL 不在已确认的官方账号列表中")
    if source.get("official_verified") is not True:
        raise DataError("星布谷地社媒源必须标记为企业认证账号")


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
        "provider_note": "已确认官方企业账号；平台页面暂未启用自动解析，当前为空占位，不写入活动",
    }
