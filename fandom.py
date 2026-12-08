"""Read announced banner dates from public Fandom MediaWiki APIs.

This is a low-priority banner-only fallback. Wiki pages may change template
names, so failures keep the last good snapshot instead of publishing guesses.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from calendar_core import DataError, GAME_NAMES

GAMES = {
    "hsr": {
        "wiki": "https://honkai-star-rail.fandom.com",
        "category": "Character Event Warps",
        "template": "Warp",
    },
    "zzz": {
        "wiki": "https://zenless-zone-zero.fandom.com",
        "category": "Exclusive Channel Signal Searches",
        "template": "Signal Search Infobox",
    },
}
MAX_BYTES = 5 * 1024 * 1024


def live_sources() -> list[dict]:
    return [{
        "id": f"fandom-{game}-banners",
        "name": f"Fandom Wiki · {GAME_NAMES[game]}卡池（备用）",
        "provider": "fandom",
        "game": game,
        "fallback_for": f"miyoushe-{game}",
    } for game in GAMES]


def validate_source(source: dict):
    if source.get("game") not in GAMES:
        raise DataError("Fandom 卡池源仅支持 hsr / zzz")
    if any(key in source for key in ("url", "file", "headers", "fields", "events_path", "game_map", "scope", "scope_map")):
        raise DataError("Fandom 专用源不接受自定义 URL、请求头或字段映射")


def _api_get(base: str, params: dict) -> dict:
    query = urlencode({**params, "format": "json", "formatversion": "2"})
    url = f"{base}/api.php?{query}"
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in {urlsplit(item["wiki"]).hostname for item in GAMES.values()}:
        raise DataError("Fandom 重定向到了未授权地址")
    request = Request(url, headers={"User-Agent": "GameCalendar/1.0", "Accept": "application/json"})
    with urlopen(request, timeout=12) as response:
        final = urlsplit(response.url)
        if final.scheme != "https" or final.hostname != parts.hostname:
            raise DataError("Fandom 重定向到了未授权地址")
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise DataError("Fandom 响应超过 5 MiB 限制")
    payload = json.loads(body.decode("utf-8-sig"))
    if not isinstance(payload, dict) or payload.get("error"):
        raise DataError("Fandom API 响应格式无效")
    return payload


def _template(text: str, name: str) -> dict:
    match = re.search(r"\{\{\s*" + re.escape(name) + r"\s*\n?", text, re.IGNORECASE)
    if not match:
        return {}
    start, end = match.start(), text.find("}}", match.end())
    if end < 0:
        return {}
    fields = {}
    for line in text[start + 2:end].splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            fields[key.strip().lstrip("|").strip().lower()] = value.strip()
    return fields


def _date(fields: dict, key: str) -> str | None:
    value = fields.get(key, "").strip()
    offset = "+08:00"
    match = re.fullmatch(r"(?:UTC|GMT)\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?", fields.get(key + "_offset", ""), re.IGNORECASE)
    if match:
        offset = f"{match.group(1)}{int(match.group(2)):02d}:{int(match.group(3) or 0):02d}"
    if len(value) == 10 and value[4] == "-" and value[7] == "-":
        return value + "T00:00:00" + offset
    if len(value) >= 16 and value[4] == "-" and value[7] == "-":
        return value.replace(" ", "T", 1) + offset if "+" not in value and "Z" not in value else value
    return None


def collect(source: dict) -> tuple[list[dict], dict]:
    validate_source(source)
    game, config = source["game"], GAMES[source["game"]]
    wiki = config["wiki"]
    category = _api_get(wiki, {"action": "query", "list": "categorymembers",
                               "cmtitle": f"Category:{config['category']}",
                               "cmnamespace": "0", "cmlimit": "40",
                               "cmsort": "timestamp", "cmdir": "desc"})
    members = category.get("query", {}).get("categorymembers", [])
    titles = [item.get("title", "") for item in members if isinstance(item, dict)
              and item.get("title", "").rsplit("/", 1)[-1][:4].isdigit()]
    if not titles:
        raise DataError("Fandom 未找到带日期的卡池页面")
    content = _api_get(wiki, {"action": "query", "prop": "revisions",
                              "rvprop": "content|timestamp", "rvslots": "main",
                              "titles": "|".join(titles)})
    records, skipped = [], 0
    for page in content.get("query", {}).get("pages", []):
        revisions = page.get("revisions", [])
        text = revisions[0].get("slots", {}).get("main", {}).get("content", "") if revisions else ""
        fields = _template(text, config["template"])
        start, end = _date(fields, "time_start"), _date(fields, "time_end")
        if not start or not end:
            skipped += 1
            continue
        title = str(page.get("title", "")).rsplit("/", 1)[0]
        link = fields.get("link", "")
        records.append({"id": f"{game}:{page.get('title', '')}", "game": game,
                        "title": title, "start": start, "end": end,
                        "type": "banner", "scope": "in_game",
                        "description": "Fandom 社区卡池资料；请以米游社官方公告为准。",
                        "url": link if link.startswith(("https://", "http://")) else f"{wiki}/wiki/{page.get('title', '').replace(' ', '_')}"})
    if not records:
        raise DataError("Fandom 卡池页面没有可解析的时间")
    return records, {"kind": "fandom", "state": "complete", "complete": True,
                     "pages_seen": len(titles), "parsed": len(records), "skipped": skipped,
                     "provider_note": "第三方社区 Wiki 卡池备用源；官方米游社源就绪后自动隐藏"}
