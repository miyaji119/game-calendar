"""Conservative collector for MiYouShe's public, official announcement channels.

No cookies, image OCR, estimated patch cycles, or cross-article date inference.
Only a single unambiguous, explicitly dated interval becomes a calendar event.
"""

from __future__ import annotations

import json
import re
import threading
import unicodedata
from datetime import datetime, timedelta
from html.parser import HTMLParser
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from calendar_core import CHINA, PROJECT_NAME, DataError, GAME_NAMES, SCOPE_NAMES, parse_time
from akasha import live_sources as akasha_sources
from fandom import live_sources as fandom_sources
from social import live_sources as social_sources

GAMES = {"genshin": (2, "ys"), "hsr": (6, "sr"), "zzz": (8, "zzz"), "hi3": (1, "bh3"), "tot": (4, "wd"), "xbyd": (10, "planet")}
NEWS_URL = "https://bbs-api-static.miyoushe.com/painter/wapi/getNewsList"
POST_URL = "https://bbs-api.miyoushe.com/post/wapi/getPostFull"
MAX_BYTES = 5 * 1024 * 1024
COLLECTION_SECONDS = 60
REQUEST_LOCK = threading.Lock()
NEXT_REQUEST = 0.0
BLOCKED_UNTIL = 0.0
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; GameCalendar/1.0)", "Accept": "application/json",
           "Referer": "https://www.miyoushe.com/", "x-rpc-client_type": "4", "x-rpc-app_version": "2.102.0"}


def live_config() -> dict:
    official = [
        {"id": f"miyoushe-{game}", "name": f"米游社 · {GAME_NAMES[game]}", "provider": "miyoushe", "game": game,
          "page_size": 15, "max_pages": 2} for game in GAMES
    ]
    # Akasha is a fast fallback for the three games it covers. Official
    # MiYouShe snapshots always win once they are ready.
    return {"calendar_name": f"{PROJECT_NAME} · 米游社", "cache_seconds": 3600, "public_base_url": "",
             "sources": official + akasha_sources() + fandom_sources() + social_sources()}


def validate_source(source: dict):
    if source.get("game") not in GAMES:
        raise DataError("米游社 game 须为 genshin / hsr / zzz / hi3 / tot / xbyd")
    for key, default, maximum in (("page_size", 10, 20), ("max_pages", 1, 5)):
        value = source.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
            raise DataError(f"米游社 {key} 须为 1–{maximum} 的整数")
    value = source.get("detail_cache_seconds", 21600)
    if type(value) is not int or not 1800 <= value <= 86400:
        raise DataError("米游社 detail_cache_seconds 须为 1800–86400 的整数")
    if "news_types" in source:
        values = source["news_types"]
        if (not isinstance(values, list) or not values or len(values) != len(set(str(v) for v in values))
                or any(type(v) is not int or v not in (1, 3) for v in values)):
            raise DataError("米游社 news_types 须为不重复的 1 / 3 整数数组")
    if any(key in source for key in ("url", "file", "headers", "fields", "events_path", "game_map", "scope", "scope_map", "end_inclusive")):
        raise DataError("米游社专用源不接受 url / file / headers / 字段映射；不使用游戏账号或 Cookie")
    if source.get("timezone", "Asia/Shanghai") != "Asia/Shanghai":
        raise DataError("米游社国服公告使用 Asia/Shanghai 时区")


class ArticleText(HTMLParser):
    BLOCKS = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        if tag in self.BLOCKS and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.hidden:
            self.hidden -= 1
        if tag in self.BLOCKS and not self.hidden:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def article_text(post: dict) -> str:
    content = post.get("content", "")
    if not isinstance(content, str):
        raise DataError("米游社公告 content 格式变化")
    if not content.strip() and post.get("structured_content"):
        try:
            structured = json.loads(post["structured_content"])
            ops = structured.get("ops", []) if isinstance(structured, dict) else structured
            if not isinstance(ops, list):
                raise ValueError()
            content = "".join(op["insert"] for op in ops if isinstance(op, dict) and isinstance(op.get("insert"), str))
        except (ValueError, TypeError, KeyError) as exc:
            raise DataError("米游社 structured_content 格式变化") from exc
    parser = ArticleText()
    parser.feed(content)
    text = unicodedata.normalize("NFKC", "".join(parser.parts))
    text = re.sub(r"[ \t\r\u200b]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


# Dates require month AND day: a patch number like 9.2 is not a date.
DATE = r"(?:(?P<{p}year>20\d{{2}})\s*(?:年|[/-])\s*)?(?P<{p}month>\d{{1,2}})\s*(?:月|[/-])\s*(?P<{p}day>\d{{1,2}})\s*日?"
CLOCK = r"(?P<{p}hour>\d{{1,2}}):(?P<{p}minute>\d{{2}})(?::(?P<{p}second>\d{{2}}))?"
LEFT = DATE.format(p="a") + r"(?:[ \n]*" + CLOCK.format(p="a") + r")?"
RIGHT = r"(?:" + DATE.format(p="b") + r"(?:[ \n]*" + CLOCK.format(p="b") + r")?|" + CLOCK.format(p="c") + r")"
RANGE = re.compile(r"(?<![\d/])" + LEFT + r"\s*(?:~|～|至|到|—|–|－|-)\s*" + RIGHT + r"(?![\d:])")
# Some XBYD notices anchor the start to the launch date but do not disclose
# the exact launch time. Keep this conservative: publish date precision only.
OPEN_RANGE = re.compile(
    r"(?<![\d/])" + DATE.format(p="o") + r"\s*公测开服后\s*(?:~|～|至|到|—|–|－|-)\s*"
    + DATE.format(p="p") + r"(?:[ \n]*" + CLOCK.format(p="p") + r")?(?![\d:])"
)
EXCLUDE = re.compile(r"封禁|已知问题|问题.*反馈|优化.*说明|意见反馈|适配说明|修复说明|问卷|获奖|开奖|中奖|名单|攻略|预下载")
INCLUDE = re.compile(r"活动|祈愿|神铸赋形|跃迁|频段|调频|补给|女神之影|思绪|复刻|返场|限时|登录|签到|凭证|维护|版本更新|更新公告|征集|创作|投稿|抽奖|转发|直播|前瞻|赛事")
BANNER_BODY = re.compile(
    r"角色(?:活动)?祈愿|武器(?:活动)?祈愿|集录祈愿|祈愿.*概率UP|"
    r"角色活动跃迁|光锥活动跃迁|独家频段|音擎调频|独家调频|"
    r"扩充补给|精准补给|女神之影|(?:SSR|MR)思绪",
    re.IGNORECASE,
)
BANNER_TITLE = re.compile(
    r"祈愿|神铸赋形|跃迁|(?:代理人|音擎|独家)调频|独家频段|补给|女神之影|SSR.*思绪|SSR【",
    re.IGNORECASE,
)
LOGIN_BODY = re.compile(r"累计登录|连续登录|每日登录|七日登录|登录[一二三四五六七八九十0-9]+天|签到|打卡")
CHALLENGE_BODY = re.compile(
    r"挑战|关卡|副本|实战模拟|双倍掉落|秘境|击败敌人|通关|完成战斗|战斗积分|区域巡防|"
    r"Bingo|翻牌|棋盘|经营|制作甜品|养成计划|试炼"
)
CONTEST_BODY = re.compile(r"征集|创作|投稿|赛事|参赛|作品提交")
GIVEAWAY_BODY = re.compile(r"抽奖|转发有礼|转发抽奖|抽取幸运|评论区留言")
LIVESTREAM_BODY = re.compile(r"直播|前瞻|观看直播|直播间")
VERSION_BODY = re.compile(r"停服更新|维护通知|更新说明|客户端更新|问题修复")


def candidate(title: str) -> bool:
    return bool(INCLUDE.search(title)) and not EXCLUDE.search(title)


def classify_article(title: str, text: str) -> tuple[str, str]:
    """Participation evidence, not the announcement host or incidental footer links."""
    # Category evidence may come from the article body, but only from strong
    # activity terms. Do not classify an article merely because a reward or a
    # footer happens to mention another activity type.
    category_text = f"{title}\n{text[:5000]}"
    if re.search(r"直播|前瞻", title) or LIVESTREAM_BODY.search(category_text):
        category = "livestream"
    elif re.search(r"征集|创作|投稿|赛事", title) or CONTEST_BODY.search(category_text):
        category = "contest"
    elif re.search(r"抽奖|转发有礼", title) or GIVEAWAY_BODY.search(category_text):
        category = "giveaway"
    elif re.search(r"维护|版本更新|更新公告", title) or VERSION_BODY.search(category_text):
        category = "version"
    elif BANNER_TITLE.search(title):
        category = "banner"
    elif BANNER_BODY.search(text):
        # Some official posts use a generic title but put the exact banner
        # name in the body. Match only distinctive banner fields, not generic
        # mentions of wishes or banner rewards.
        category = "banner"
    elif re.search(r"登录|签到|打卡", title) or LOGIN_BODY.search(category_text):
        category = "login"
    elif re.search(r"挑战|关卡|副本|实战模拟|双倍掉落", title) or CHALLENGE_BODY.search(category_text):
        category = "challenge"
    else:
        category = "event"

    segments = [title]
    # Inspect only participation sections; avoid generic account/announcement URLs.
    for section in re.finditer(r"(?:参与方式|参与流程|参与规则|参与条件|活动玩法|活动详情|活动说明)\s*[:：]?", text):
        body = text[section.end():section.end() + 500]
        body = re.split(r"活动奖励|奖励说明|注意事项|官方账号|相关链接|活动时间", body, maxsplit=1)[0]
        segments.extend(body.splitlines())
    evidence = set()
    platform = r"微博|米游社|社区|哔哩哔哩|B站|抖音|小红书|微信公众号|社交媒体"
    # A number of official announcements put the actual venue in an
    # unlabelled one-line tip (for example “快前往游戏内…”). Inspect those
    # lines for in-game evidence only; platform evidence remains restricted to
    # participation sections so footer links cannot change the scope.
    for segment in segments:
        # Conservatively ignore negated instructions, rather than invert meaning.
        if re.search(r"无需|无须|不需要|不要求|不必|请勿|禁止|不要", segment):
            continue
        if re.search(
                r"游戏内|游戏中|进入游戏|登录游戏|前往游戏|活动中心|活动界面|活动功能|活动面板|"
                r"解锁「活动」功能|商城(?:页面|内|中|[-—])|开放等级|参与等级|冒险等阶|绳网等级|"
                r"开拓等级|活动任务|纪行|关卡|副本|实战模拟|位面饰品|作战凭证|挑战|"
                r"完成主线|进入漫画世界|常时传略|菲林指南|"
                r"前往(?:「(?:[^」]*(?:活动|商城|启示|星海唤舟)[^」]*)」|(?:活动|商城|启示|星海唤舟))|"
                r"解锁「(?:[^」]*(?:活动|商城|启示|星海唤舟)[^」]*)」后参与", segment):
            evidence.add("in_game")
        if re.search(r"网页活动|H5活动|活动网页|活动页面|网页中|网页签到", segment, re.I):
            evidence.add("web")
        if re.search(r"线下|漫展|展会|到店|门店|现场参与", segment):
            evidence.add("offline")
        if re.search(platform, segment, re.I) and (
                re.search(r"转发|评论|投稿|发布|关注|抽奖|征集|签到|观看|直播|社区活动|微博活动", segment)):
            evidence.add("social")
    # Inspect unlabelled lines for in-game venue evidence only. Do not apply
    # the social/web/platform rules here: announcement footers often contain
    # account links that are not participation instructions.
    for segment in text.splitlines():
        if re.search(r"无需|无须|不需要|不要求|不必|请勿|禁止|不要", segment):
            continue
        if re.search(
                r"游戏内|游戏中|进入游戏|登录游戏|前往游戏|活动中心|活动界面|活动功能|活动面板|"
                r"解锁「活动」功能|关卡|副本|实战模拟|位面饰品|作战凭证|"
                r"前往(?:「(?:[^」]*(?:活动|商城|启示|星海唤舟)[^」]*)」|(?:活动|商城|启示|星海唤舟))",
                segment):
            evidence.add("in_game")
    # Banner/maintenance mechanics imply an in-game venue only if no conflicting
    # explicit venue exists. Merely being published on MiYouShe implies nothing.
    if not evidence and category in ("banner", "version"):
        evidence.add("in_game")
    return category, next(iter(evidence)) if len(evidence) == 1 else "unknown"


def _date(match: re.Match, prefix: str, year: int, timed: bool) -> datetime:
    values = match.groupdict()
    return datetime(int(values[prefix + "year"] or year), int(values[prefix + "month"]), int(values[prefix + "day"]),
                    int(values.get(prefix + "hour") or 0) if timed else 0,
                    int(values.get(prefix + "minute") or 0) if timed else 0,
                    int(values.get(prefix + "second") or 0) if timed else 0, tzinfo=CHINA)


def extract_interval(text: str, published: datetime) -> tuple[dict | None, str]:
    text = re.sub(r"[（(](?:星期|周|礼拜)[一二三四五六日天][）)]", "", text)
    # Other servers can have different schedules. Do not silently call them CN times.
    if re.search(r"服务器时间|伺服器時間|UTC(?!\s*\+\s*8)|欧美服|亚服|欧服|美服", text, re.I):
        return None, "公告含服务器 / 非国服时区，需核对"
    intervals = {}
    invalid = False
    matches = [(match, True) for match in OPEN_RANGE.finditer(text)]
    matches.extend((match, False) for match in RANGE.finditer(text))
    for match, launch_date_only in matches:
        if launch_date_only:
            try:
                values = match.groupdict()
                year = published.astimezone(CHINA).year
                start = _date(match, "o", year, False)
                if values["oyear"] is None:
                    candidates = [start.replace(year=y) for y in (year - 1, year, year + 1)]
                    start = min(candidates, key=lambda d: abs((d - published).total_seconds()))
                    if abs((start - published).days) > 185:
                        raise ValueError()
                end = _date(match, "p", start.year, False)
                if values["pyear"] is None and end < start and int(values["pmonth"]) < start.month:
                    end = end.replace(year=end.year + 1)
                if end < start or end - start > timedelta(days=370):
                    raise ValueError()
                end += timedelta(days=1)
                key = (start.isoformat(), end.isoformat(), False)
                intervals.setdefault(key, {"start": start.date().isoformat(), "end": end.date().isoformat(),
                                           "allDay": True, "evidence": match.group(0)})
            except (ValueError, OverflowError):
                invalid = True
            continue
        values = match.groupdict()
        a_timed, b_timed = values["ahour"] is not None, values["bhour"] is not None or values["chour"] is not None
        if a_timed != b_timed:
            invalid = True
            continue
        try:
            # A missing year is anchored to THIS article's publication date, never fetch time.
            year = published.astimezone(CHINA).year
            start = _date(match, "a", year, a_timed)
            if values["ayear"] is None:
                candidates = [start.replace(year=y) for y in (year - 1, year, year + 1)]
                start = min(candidates, key=lambda d: abs((d - published).total_seconds()))
                if abs((start - published).days) > 185:
                    raise ValueError()
            if values["bmonth"] is not None:
                end = _date(match, "b", start.year, b_timed)
                if not values["byear"] and end < start and int(values["bmonth"]) < start.month:
                    end = end.replace(year=end.year + 1)
            else:
                end = start.replace(hour=int(values["chour"]), minute=int(values["cminute"]), second=int(values["csecond"] or 0))
            if (a_timed and end <= start) or (not a_timed and end < start) or end - start > timedelta(days=370):
                raise ValueError()
            # Do not accept a regex substring from an incomplete relative range.
            tail = text[match.end():match.end() + 20].lstrip()
            if tail.startswith(("版本", "更新后", "维护后", "维护结束", "起", "之后")):
                invalid = True
                continue
            if not a_timed:
                end += timedelta(days=1)
            key = (start.isoformat(), end.isoformat(), a_timed)
            intervals.setdefault(key, {"start": start.isoformat() if a_timed else start.date().isoformat(),
                                       "end": end.isoformat() if a_timed else end.date().isoformat(),
                                       "allDay": not a_timed, "evidence": match.group(0)})
        except (ValueError, OverflowError):
            invalid = True
    if invalid:
        return None, "日期无效或起止精度不一致，需核对"
    if len(intervals) > 1:
        return None, "公告含多个不同时间段，暂不自动分配活动 / 阶段"
    if not intervals:
        return None, "未找到完整明确的起止时间（可能仅图片、版本更新后或单个时刻）"
    return next(iter(intervals.values())), ""


def parse_article(post: dict, game: str) -> tuple[dict | None, str]:
    text = article_text(post)
    text = re.sub(r"[（(](?:星期|周|礼拜)[一二三四五六日天][）)]", "", text)
    if not text:
        return None, "公告没有可解析的文字时间（可能仅图片）"
    try:
        published = parse_time(post["created_at"]).astimezone(CHINA)
    except (DataError, KeyError) as exc:
        raise DataError("米游社公告缺少有效发布时间，无法可靠确定省略年份") from exc
    interval, reason = extract_interval(text, published)
    if interval is None:
        return None, reason
    position = text.find(interval["evidence"])
    context = text[max(0, position - 100):position]
    if position < 0 or not re.search(r"(?:活动|开放|祈愿|跃迁|调频|补给|维护|投稿|征集|参与|直播)时间[\s\S]{0,30}$", context):
        return None, "时间段未紧邻明确的活动 / 开放 / 维护时间说明，暂不作为活动起止"
    title = post["subject"]
    category, scope = classify_article(title, text)
    evidence = interval.pop("evidence")
    if category == "version":
        # A version summary's unrelated sub-event is NOT a version duration.
        if not re.search(r"维护时间\s*[:：]?\s*" + re.escape(evidence), text):
            return None, "版本公告不是明确的维护起止时段，暂不生成版本日程"
        title += " · 维护（公告计划）"
    return {"id": str(post["post_id"]), "game": game, "title": title, "type": category, "scope": scope, **interval,
             "description": f"米游社官方公告 · 国服 / 北京时间\n公告时间原文：{evidence}" +
                            ("\n参与场景未能唯一确定，请核对公告参与方式。" if scope == "unknown" else f"\n参与场景：{SCOPE_NAMES[scope]}（依据公告参与方式 / 明确玩法分类）") +
                            ("\n仅提供日期精度，以全天显示；请核对公告中的实际时刻。" if interval["allDay"] else ""),
            "url": f"https://www.miyoushe.com/{GAMES[game][1]}/article/{post['post_id']}"}, ""


class RiskControl(DataError):
    def __init__(self, message: str, retry_after: int = 0):
        super().__init__(message)
        self.retry_after = retry_after


def retry_after_seconds(value: str | None) -> int:
    from email.utils import parsedate_to_datetime
    from time import time
    try:
        seconds = int(value) if value and value.isdigit() else int(parsedate_to_datetime(value).timestamp() - time())
        return max(0, seconds)
    except (ValueError, TypeError, OverflowError, AttributeError):
        return 0


def _read_json(url: str, params: dict, deadline: float) -> dict:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise DataError("米游社请求时间预算已耗尽")
    try:
        with urlopen(Request(url + "?" + urlencode(params), headers=HEADERS), timeout=min(6, remaining)) as response:
            parts = urlsplit(response.url)
            if parts.scheme != "https" or parts.hostname not in ("bbs-api-static.miyoushe.com", "bbs-api.miyoushe.com"):
                raise DataError("米游社接口发生非预期重定向")
            length = getattr(response, "headers", {}).get("Content-Length")
            expected = int(length.strip()) if isinstance(length, str) and re.fullmatch(r"[0-9]{1,12}", length.strip()) else None
            if expected is not None and expected > MAX_BYTES:
                raise DataError("米游社响应超过 5 MiB 限制")
            raw = bytearray()
            while len(raw) <= MAX_BYTES:
                if monotonic() >= deadline:
                    raise DataError("公告响应读取超过本轮时间预算")
                chunk = response.read1(min(65536, MAX_BYTES + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
            if len(raw) > MAX_BYTES:
                raise DataError("米游社响应超过 5 MiB 限制")
            if expected is not None and len(raw) != expected:
                raise DataError("米游社响应被截断，保留断点后重试")
    except HTTPError as exc:
        exc.close()
        if exc.code in (403, 429):
            raise RiskControl(f"米游社 HTTP {exc.code}，暂停请求，不绕过安全校验",
                              retry_after_seconds(exc.headers.get("Retry-After") if exc.headers else None)) from exc
        raise
    payload = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(payload, dict) or type(payload.get("retcode")) is not int or payload["retcode"] != 0:
        code = payload.get("retcode") if isinstance(payload, dict) else None
        if code == 1034:
            raise RiskControl("米游社风控（1034），需冷却后重试；不绕过安全校验")
        raise DataError("米游社接口未成功；未发布空日历")
    if not isinstance(payload.get("data"), dict):
        raise DataError("米游社 data 结构变化")
    return payload["data"]


def request_json(url: str, params: dict, deadline: float) -> dict:
    global NEXT_REQUEST, BLOCKED_UNTIL
    # All game collectors share one polite rate gate, including different types.
    with REQUEST_LOCK:
        now = monotonic()
        if now < BLOCKED_UNTIL:
            raise RiskControl("米游社风控冷却中，暂停请求；请稍后一小时再读取")
        delay = max(0, NEXT_REQUEST - now)
        if now + delay >= deadline:
            raise DataError("米游社采集达到时间预算，保留缓存；可降低 page_size / max_pages")
        if delay:
            threading.Event().wait(delay)
        NEXT_REQUEST = monotonic() + 1
        try:
            return _read_json(url, params, deadline)
        except RiskControl:
            BLOCKED_UNTIL = monotonic() + 3600
            raise


def collect(source: dict, *, pipeline=None) -> tuple[list[dict], dict]:
    if pipeline is not None:
        return pipeline.collect(source)
    validate_source(source)
    game = source["game"]
    gids, slug = GAMES[game]
    deadline = monotonic() + COLLECTION_SECONDS
    size, maximum = source.get("page_size", 10), source.get("max_pages", 1)
    types = source.get("news_types", [3, 1] if game == "tot" else [1])
    posts, scans = {}, []
    for news_type in types:
        cursor, cursors = "", set()
        for page in range(maximum):
            params = {"client_type": 4, "gids": gids, "page_size": size, "type": news_type}
            if cursor:
                params["last_id"] = cursor
            data = request_json(NEWS_URL, params, deadline)
            rows = data.get("list")
            if not isinstance(rows, list) or type(data.get("is_last")) is not bool:
                raise DataError("米游社公告列表 / 分页结构变化")
            for row in rows:
                post = row.get("post") if isinstance(row, dict) else None
                if (not isinstance(post, dict) or not re.fullmatch(r"\d{1,32}", str(post.get("post_id", "")))
                        or not isinstance(post.get("subject"), str) or not post["subject"].strip()):
                    raise DataError("米游社公告条目缺少稳定 id / 标题")
                posts[str(post["post_id"])] = post
            if data["is_last"]:
                break
            cursor = str(data.get("last_id", ""))
            if not rows or not re.fullmatch(r"\d{1,32}", cursor) or cursor in cursors:
                raise DataError("米游社分页未前进，暂停发布不完整结果")
            cursors.add(cursor)
        scans.append({"type": news_type, "pages": page + 1, "limited": not data["is_last"]})
    records, reviews = [], []
    for post_id, summary in posts.items():
        if not candidate(summary["subject"]):
            continue
        data = request_json(POST_URL, {"gids": gids, "post_id": post_id, "read": 1}, deadline)
        detail = data.get("post", {}).get("post") if isinstance(data.get("post"), dict) else None
        if (not isinstance(detail, dict) or str(detail.get("post_id")) != post_id
                or not isinstance(detail.get("subject"), str) or not detail["subject"].strip()):
            raise DataError("米游社公告详情缺失或 id 不匹配，保留上次数据")
        record, reason = parse_article(detail, game)
        if record:
            records.append(record)
        else:
            reviews.append({"post_id": post_id, "title": detail["subject"], "reason": reason,
                            "url": f"https://www.miyoushe.com/{slug}/article/{post_id}"})
    return records, {"kind": "miyoushe", "page_size": size, "scans": scans, "posts_seen": len(posts),
                     "seen_ids": list(posts), "parsed": len(records), "review": reviews,
                     "limited": any(scan["limited"] for scan in scans)}
