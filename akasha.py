"""Fast, read-only activity calendar fallback from the Akasha aggregator.

This source is deliberately lower priority than the official MiYouShe source.
It is useful for a quick preview while official announcements are still being
collected, but it is never presented as an official announcement feed.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from calendar_core import CHINA, DataError, GAME_NAMES

GAMES = {"genshin": "ys", "hsr": "sr", "zzz": "zzz"}
HOST = "akasha.trrw.cn"
BASE_URL = f"https://{HOST}/api/v1/games"
MAX_BYTES = 5 * 1024 * 1024


def live_sources() -> list[dict]:
    return [{
        "id": f"akasha-{game}",
        "name": f"Akasha 聚合 · {GAME_NAMES[game]}（备用）",
        "provider": "akasha",
        "game": game,
        "fallback_for": f"miyoushe-{game}",
    } for game in GAMES]


def validate_source(source: dict):
    if source.get("game") not in GAMES:
        raise DataError("Akasha game 仅支持 genshin / hsr / zzz")
    if any(key in source for key in ("url", "file", "headers", "fields", "events_path", "game_map", "scope", "scope_map")):
        raise DataError("Akasha 专用源不接受自定义 URL、请求头或字段映射")


def _read_json(url: str) -> dict:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != HOST:
        raise DataError("Akasha 重定向到了未授权地址")
    request = Request(url, headers={"User-Agent": "GameCalendar/1.0", "Accept": "application/json"})
    with urlopen(request, timeout=6) as response:
        final = urlsplit(response.url)
        if final.scheme != "https" or final.hostname != HOST:
            raise DataError("Akasha 重定向到了未授权地址")
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise DataError("Akasha 响应超过 5 MiB 限制")
    payload = json.loads(body.decode("utf-8-sig"))
    if not isinstance(payload, dict):
        raise DataError("Akasha 响应格式无效")
    return payload


def collect(source: dict) -> tuple[list[dict], dict]:
    today = datetime.now(CHINA).date()
    query = urlencode({
        "from": (today - timedelta(days=90)).isoformat(),
        "to": (today + timedelta(days=365)).isoformat(),
        "limit": 500,
    })
    game = source["game"]
    payload = _read_json(f"{BASE_URL}/{GAMES[game]}/calendar?{query}")
    items = payload.get("items")
    if not isinstance(items, list):
        raise DataError("Akasha 响应缺少 items 数组")
    records, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or not str(item.get("id", "")).strip():
            continue
        event_id = str(item["id"]).strip()
        if event_id in seen:
            continue
        seen.add(event_id)
        title = str(item.get("title", "")).strip()
        start, end = item.get("start"), item.get("end")
        if not title or not isinstance(start, str) or not isinstance(end, str):
            continue
        kind = str(item.get("kind") or "event").lower()
        category = {"banner": "banner", "gacha": "banner", "version": "version",
                    "livestream": "livestream", "login": "login", "challenge": "challenge"}.get(kind, "event")
        labels = item.get("labels") if isinstance(item.get("labels"), list) else []
        description = "Akasha 聚合日历数据；请以米游社官方公告为准。"
        if labels:
            description += " 标签：" + "、".join(str(label) for label in labels[:8])
        records.append({
            "id": event_id,
            "game": game,
            "title": title,
            "start": start,
            "end": end,
            "all_day": bool(item.get("all_day", False)),
            "type": category,
            "scope": "unknown",
            "description": description,
            "url": item.get("url", ""),
        })
    return records, {
        "kind": "akasha", "state": "complete", "complete": True,
        "provider_note": "第三方聚合备用源，官方米游社源就绪后自动隐藏重复备用活动",
        "posts_seen": len(items), "parsed": len(records), "review": [], "limited": False,
    }
