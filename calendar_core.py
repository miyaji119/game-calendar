"""Normalize game events and write RFC 5545 calendars, with no third-party deps."""

from __future__ import annotations

import hashlib
import json
import re
import string
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

UTC = timezone.utc
CHINA = ZoneInfo("Asia/Shanghai")
PROJECT_NAME = "活动手账"
DEFAULT_CALENDAR_NAME = f"{PROJECT_NAME} · 游戏活动"
GAME_NAMES = {"genshin": "原神", "hsr": "崩坏：星穹铁道", "zzz": "绝区零", "hi3": "崩坏3", "tot": "未定事件簿", "xbyd": "星布谷地"}
TYPE_NAMES = {"event": "限时活动", "banner": "卡池 / 祈愿", "login": "登录 / 签到",
              "challenge": "挑战 / 关卡", "livestream": "直播 / 前瞻", "giveaway": "抽奖 / 福利",
              "contest": "创作 / 征集 / 赛事", "version": "版本 / 维护"}
SCOPE_NAMES = {"in_game": "游戏内", "social": "社媒 / 社区", "web": "网页活动", "offline": "线下活动", "unknown": "未分类"}
SCOPE_ALIASES = {**{key: key for key in SCOPE_NAMES}, "游戏内": "in_game", "ingame": "in_game",
                 "社媒": "social", "社区": "social", "社交媒体": "social", "social_media": "social",
                 "网页": "web", "网页活动": "web", "线下": "offline", "线下活动": "offline", "未分类": "unknown"}
GAME_ALIASES = {
    "原神": "genshin", "genshin impact": "genshin", "genshin": "genshin",
    "崩坏：星穹铁道": "hsr", "崩坏:星穹铁道": "hsr", "星穹铁道": "hsr",
    "honkai: star rail": "hsr", "hsr": "hsr", "绝区零": "zzz",
    "zenless zone zero": "zzz", "zzz": "zzz",
    "崩坏3": "hi3", "崩坏３": "hi3", "崩坏三": "hi3", "崩坏3rd": "hi3",
    "honkai impact 3rd": "hi3", "hi3": "hi3",
    "未定事件簿": "tot", "tears of themis": "tot", "tot": "tot",
    "星布谷地": "xbyd", "xbyd": "xbyd", "starry meadow": "xbyd",
}
ALIASES = {
    "id": ("id", "eventId"), "game": ("game", "gameId", "gameName"),
    "title": ("title", "name"), "start": ("start", "startTime", "start_time"),
    "end": ("end", "endTime", "end_time"), "type": ("type", "category"),
    "description": ("description", "content"), "url": ("url", "link"),
    "allDay": ("allDay", "all_day"), "updated": ("updated", "updatedAt"),
    "endInclusive": ("endInclusive",),
    "scope": ("scope", "participation_scope"),
}


class DataError(ValueError):
    pass


def normalize_scope(value: Any) -> str:
    if not isinstance(value, str) or value.strip().lower() not in SCOPE_ALIASES:
        raise DataError("scope 须为 in_game / social / web / offline / unknown，或配置 scope_map")
    return SCOPE_ALIASES[value.strip().lower()]


def dotted(data: Any, path: str) -> Any:
    """Resolve dot paths, including array indices (e.g. data.items.0.title)."""
    for key in path.split(".") if path else []:
        if isinstance(data, dict) and key in data:
            data = data[key]
        elif isinstance(data, list) and key.isdigit() and int(key) < len(data):
            data = data[int(key)]
        else:
            return None
    return data


def is_date(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()))


def parse_time(value: Any, tz: ZoneInfo = CHINA) -> datetime:
    try:
        if isinstance(value, bool) or value is None:
            raise ValueError("missing timestamp")
        if isinstance(value, (float, int)) or (
            isinstance(value, str) and re.fullmatch(r"\d{10}(?:\d{3})?", value.strip())
        ):
            number = float(value)
            return datetime.fromtimestamp(number / 1000 if abs(number) >= 1e11 else number, UTC)
        result = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        return result.replace(tzinfo=tz) if result.tzinfo is None else result
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        raise DataError(f"无效日期时间：{value!r}") from exc


def safe_url(value: Any) -> str:
    text = str(value or "").strip()
    try:
        parts = urlsplit(text)
        if parts.scheme in ("https", "http") and parts.hostname and not any(ord(c) < 32 for c in text):
            return text
    except ValueError:
        pass
    return ""


@dataclass(frozen=True)
class Event:
    uid: str
    game: str
    game_name: str
    title: str
    start: str
    end: str  # Exclusive, including all-day events.
    all_day: bool
    category: str
    description: str
    url: str
    source: str
    modified: str
    sequence: int = 0
    scope: str = "unknown"  # Participation venue, not where the announcement was published.

    def start_at(self) -> datetime:
        return _cached_event_time(self.start)

    def end_at(self) -> datetime:
        return _cached_event_time(self.end)

    def content(self) -> tuple:
        return tuple(v for k, v in asdict(self).items() if k not in ("modified", "sequence"))


@lru_cache(maxsize=8192)
def _cached_event_time(value: str) -> datetime:
    """Parse canonical event timestamps once per process.

    Filtering, ICS export, and shortcut generation may inspect the same event
    several times during one request or across refreshes. Event timestamps are
    immutable strings, so bounded memoization avoids repeated date parsing
    without changing Event's frozen/public shape.
    """
    return parse_time(value)


def normalize_event(record: Any, source: dict, now: datetime | None = None) -> Event:
    if not isinstance(record, dict):
        raise DataError("活动必须是 JSON 对象")
    fields = source.get("fields", {})

    def get(key: str, default: Any = None) -> Any:
        if key in fields:
            value = dotted(record, fields[key])
            return default if value is None else value
        for alias in ALIASES[key]:
            if record.get(alias) is not None:
                return record[alias]
        return default

    event_id, title = get("id"), str(get("title", "")).strip()
    raw_game = str(get("game", source.get("game", ""))).strip()
    if event_id is None or not str(event_id).strip() or not title or not raw_game:
        raise DataError("每个活动需要稳定 id、game 和 title")
    game = str(source.get("game_map", {}).get(raw_game, GAME_ALIASES.get(raw_game.lower(), raw_game)))
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", game):
        raise DataError(f"未知游戏 {raw_game!r}：请在 game_map 配置英文游戏 ID")
    tz = ZoneInfo(source.get("timezone", "Asia/Shanghai"))
    start_raw, end_raw = get("start"), get("end")
    flag = get("allDay")
    if flag is not None and not isinstance(flag, bool):
        raise DataError("allDay 必须是 JSON 布尔值")
    all_day = is_date(start_raw) if flag is None else flag
    inclusive = get("endInclusive", source.get("end_inclusive", False))
    if not isinstance(inclusive, bool):
        raise DataError("endInclusive 必须是 JSON 布尔值")
    if inclusive and not all_day:
        raise DataError("endInclusive 仅用于全天日期，不用于精确时间")
    if all_day:
        start = parse_time(start_raw, tz).astimezone(tz).date()
        end = parse_time(end_raw, tz).astimezone(tz).date() if end_raw is not None else start + timedelta(days=1)
        if inclusive and end_raw is not None:
            end += timedelta(days=1)
        start_iso, end_iso = start.isoformat(), end.isoformat()
    else:
        start = parse_time(start_raw, tz).astimezone(UTC)
        end = parse_time(end_raw, tz).astimezone(UTC) if end_raw is not None else start + timedelta(hours=1)
        start_iso, end_iso = start.isoformat(), end.isoformat()
    if end <= start:
        raise DataError("活动结束时间必须晚于开始时间")
    category = str(get("type", "event"))
    category = str(source.get("type_map", {}).get(category, category))
    raw_scope = get("scope", source.get("scope", "unknown"))
    if not isinstance(raw_scope, str):
        raise DataError("scope 必须为字符串")
    scope = normalize_scope(source.get("scope_map", {}).get(raw_scope, raw_scope))
    uid = hashlib.sha256(json.dumps([source["id"], game, str(event_id)], ensure_ascii=False).encode()).hexdigest()[:32]
    updated = get("updated")
    modified = parse_time(updated, tz) if updated is not None else (now or datetime.now(UTC))
    return Event(
        uid=f"{uid}@game-calendar.local", game=game,
        game_name=source.get("game_names", {}).get(game, GAME_NAMES.get(game, game)),
        title=title, start=start_iso, end=end_iso, all_day=all_day,
        category=category, scope=scope, description=str(get("description", "")),
        url=safe_url(get("url")), source=source["id"], modified=modified.astimezone(UTC).isoformat(),
    )


def reconcile(events: list[Event], previous: list[Event]) -> list[Event]:
    old = {event.uid: event for event in previous}
    result = []
    for event in events:
        prior = old.get(event.uid)
        if prior and event.content() == prior.content():
            event = replace(event, modified=prior.modified, sequence=prior.sequence)
        elif prior:
            event = replace(event, sequence=prior.sequence + 1)
        result.append(event)
    return result


def escape_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")


def fold_line(line: str) -> str:
    """Fold at 75 UTF-8 octets without splitting multibyte characters."""
    chunks, current, size = [], "", 0
    for char in line:
        length = len(char.encode("utf-8"))
        if size + length > 75:
            chunks.append(current)
            current, size = " ", 1
        current += char
        size += length
    chunks.append(current)
    return "\r\n".join(chunks)


def utc_stamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def validate_title_template(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > 120 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise DataError("title 最多 120 个字符，不能包含控制字符")
    try:
        for _, field, format_spec, conversion in string.Formatter().parse(value):
            if field is not None and (field not in {"title", "game", "game_name"} or format_spec or conversion):
                raise DataError("title 只支持 {title}、{game}、{game_name} 占位符")
        return value
    except (ValueError, KeyError) as exc:
        raise DataError("title 模板格式无效") from exc


def validate_calendar_name(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > 120 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise DataError("calendar_name 最多 120 个字符，不能包含控制字符")
    return value


def event_display_title(event: Event, mode: str = "full", title: str | None = None, include_game: bool = False) -> str:
    template = validate_title_template(title)
    if template is None:
        value = f"[{event.game_name}] {event.title}" if include_game else event.title
    else:
        value = template.format(title=event.title, game=event.game, game_name=event.game_name)
    return value + (" · 开始" if mode == "start" else " · 截止" if mode == "end" else "")


def make_calendar(events: list[Event], name: str = DEFAULT_CALENDAR_NAME, mode: str = "full", reminder: int = 0, title: str | None = None) -> bytes:
    if mode not in ("full", "start", "end"):
        raise DataError("mode 必须是 full、start 或 end")
    if reminder not in (0, 15, 60, 1440):
        raise DataError("reminder 支持 0、15、60、1440 分钟")
    validate_title_template(title)
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Game Calendar//ZH-CN",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH", f"X-WR-CALNAME:{escape_text(name)}",
        "X-WR-TIMEZONE:Asia/Shanghai", "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
        "X-PUBLISHED-TTL:PT1H",
    ]
    for event in sorted(events, key=lambda e: (e.start, e.uid)):
        summary = event_display_title(event, mode, title, include_game=True)
        suffix = "" if mode == "full" else f"-{mode}"
        lines += ["BEGIN:VEVENT", f"UID:{event.uid.split('@')[0]}{suffix}@game-calendar.local",
                  f"DTSTAMP:{utc_stamp(parse_time(event.modified))}",
                  f"LAST-MODIFIED:{utc_stamp(parse_time(event.modified))}", f"SEQUENCE:{event.sequence}"]
        if mode == "full" and event.all_day:
            lines += [f"DTSTART;VALUE=DATE:{event.start.replace('-', '')}", f"DTEND;VALUE=DATE:{event.end.replace('-', '')}"]
        elif mode == "full":
            lines += [f"DTSTART:{utc_stamp(event.start_at())}", f"DTEND:{utc_stamp(event.end_at())}"]
        else:
            if event.all_day:
                day = date.fromisoformat(event.start if mode == "start" else event.end)
                if mode == "end":
                    day -= timedelta(days=1)
                lines += [f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}", f"DTEND;VALUE=DATE:{(day + timedelta(days=1)).strftime('%Y%m%d')}"]
            else:
                at = event.start_at() if mode == "start" else event.end_at()
                lines += [f"DTSTART:{utc_stamp(at)}", f"DTEND:{utc_stamp(at + timedelta(minutes=15))}"]
        description = "\n".join(filter(None, [event.description,
            f"参与场景：{SCOPE_NAMES[event.scope]} · 类型：{TYPE_NAMES.get(event.category, event.category)}",
            f"数据源：{event.source}", event.url]))
        lines += [f"SUMMARY:{escape_text(summary)}", f"DESCRIPTION:{escape_text(description)}",
                  f"CATEGORIES:{escape_text(event.category)},{escape_text(event.scope)}", "TRANSP:TRANSPARENT"]
        if event.url:
            lines.append(f"URL:{event.url}")
        if reminder:
            lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"TRIGGER:-PT{reminder}M", f"DESCRIPTION:{escape_text(summary)}", "END:VALARM"]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return ("\r\n".join(fold_line(line) for line in lines) + "\r\n").encode("utf-8")


def filter_events(events: list[Event], params: dict[str, list[str]], now: datetime | None = None) -> list[Event]:
    def first(key: str, default: str = "") -> str:
        return params.get(key, [default])[0]

    games = set(filter(None, first("games").split(",")))
    categories = set(filter(None, first("types").split(",")))
    scopes = set(filter(None, first("scopes").split(",")))
    ids = set(filter(None, first("ids").split(",")))
    query = first("q").strip().casefold()
    status = first("status", "all") or "all"
    if status not in ("all", "ongoing", "upcoming", "ending_soon", "ended"):
        raise DataError("status 必须是 all、ongoing、upcoming、ending_soon 或 ended")
    current = now or datetime.now(UTC)

    def matches_status(event: Event) -> bool:
        if status == "all":
            return True
        if status == "ended":
            return event.end_at() <= current
        if status == "upcoming":
            return event.start_at() > current
        if status == "ending_soon":
            return event.start_at() <= current < event.end_at() <= current + timedelta(hours=48)
        return event.start_at() <= current < event.end_at()
    try:
        lower = datetime.combine(date.fromisoformat(first("from")), time.min, CHINA) if first("from") else None
        upper = datetime.combine(date.fromisoformat(first("to")) + timedelta(days=1), time.min, CHINA) if first("to") else None
    except ValueError as exc:
        raise DataError("日期筛选须为 YYYY-MM-DD") from exc
    if lower and upper and lower >= upper:
        raise DataError("起始日期不能晚于结束日期")
    return [event for event in events if
            (not games or event.game in games) and
            (not categories or event.category in categories) and
            (not scopes or event.scope in scopes) and
             (not ids or event.uid in ids) and
             matches_status(event) and
            (not query or query in f"{event.title} {event.description} {event.game_name}".casefold()) and
            (not lower or event.end_at() > lower) and
            (not upper or event.start_at() < upper)]
