"""Configured JSON sources, bounded HTTP fetching and last-good disk snapshots."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from http.client import HTTPException
from datetime import datetime
from pathlib import Path
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from calendar_core import DataError, Event, SCOPE_NAMES, TYPE_NAMES, UTC, dotted, normalize_event, normalize_scope, reconcile
from miyoushe import collect, validate_source
from miyoushe_pipeline import CollectionPending, IncrementalCollector
from akasha import collect as collect_akasha, validate_source as validate_akasha
from fandom import collect as collect_fandom, validate_source as validate_fandom
from social import collect as collect_social, validate_source as validate_social
from time import time

MAX_BYTES = 5 * 1024 * 1024
MAX_EVENTS = 10000


def load_config(path: Path) -> dict:
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DataError(f"无法读取配置 {path}：{exc}") from exc
    if not isinstance(config, dict) or not isinstance(config.get("sources"), list) or not config["sources"]:
        raise DataError("配置中 sources 必须是非空数组")
    seen = set()
    for source in config["sources"]:
        if not isinstance(source, dict) or not isinstance(source.get("id"), str) or not re.fullmatch(r"[\w-]{1,64}", source["id"], re.ASCII):
            raise DataError("数据源 id 必须是 1–64 位英文字母、数字、下划线或短横线")
        if source["id"] in seen:
            raise DataError("数据源 id 不可重复")
        seen.add(source["id"])
        if source.get("provider") == "miyoushe":
            validate_source(source)
        elif source.get("provider") == "akasha":
            validate_akasha(source)
        elif source.get("provider") == "social":
            validate_social(source)
        elif source.get("provider") == "fandom":
            validate_fandom(source)
        elif source.get("provider") not in (None, "json"):
            raise DataError("provider 仅支持 json、miyoushe、akasha、fandom 或 social")
        elif bool(source.get("url")) == bool(source.get("file")):
            raise DataError(f"{source['id']} 必须且只能配置 url 或 file")
        for key in ("name", "url", "file", "events_path", "game", "scope"):
            if key in source and not isinstance(source[key], str):
                raise DataError(f"数据源 {key} 必须为字符串")
        if source.get("url"):
            parts = urlsplit(source["url"])
            if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.fragment:
                raise DataError("远程数据源须使用无内嵌凭据的 HTTPS URL")
        if not isinstance(source.get("fields", {}), dict) or not all(isinstance(v, str) for v in source.get("fields", {}).values()):
            raise DataError("fields 必须是字段名到 JSON 点路径的映射")
        for key in ("game_map", "game_names", "type_map", "scope_map", "headers"):
            if not isinstance(source.get(key, {}), dict):
                raise DataError(f"{key} 必须是 JSON 对象")
            if not all(isinstance(v, str) for v in source.get(key, {}).values()):
                raise DataError(f"{key} 的值必须为字符串")
        if "scope" in source:
            normalize_scope(source["scope"])
        for value in source.get("scope_map", {}).values():
            normalize_scope(value)
        if "end_inclusive" in source and not isinstance(source["end_inclusive"], bool):
            raise DataError("end_inclusive 必须是 JSON 布尔值")
        try:
            ZoneInfo(source.get("timezone", "Asia/Shanghai"))
        except (KeyError, ValueError, TypeError) as exc:
            raise DataError("数据源 timezone 必须是有效 IANA 时区") from exc
    ttl = config.get("cache_seconds", 900)
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 30 <= ttl <= 86400:
        raise DataError("cache_seconds 必须为 30–86400 的整数")
    base = config.get("public_base_url", "")
    if not isinstance(base, str) or not isinstance(config.get("calendar_name", ""), str):
        raise DataError("public_base_url 与 calendar_name 必须为字符串")
    if base:
        parts = urlsplit(base)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment or parts.username or parts.password:
            raise DataError("public_base_url 须为无查询参数的 HTTP(S) 地址")
    return config


class SourceStore:
    def __init__(self, config: dict, directory: Path, demo: bool = False, background_refresh: bool = False):
        self.config, self.directory, self.demo = config, directory, demo
        self.background_refresh = background_refresh and not demo
        self.refreshing = False
        self.refresh_start_lock = threading.Lock()
        self.ttl = config.get("cache_seconds", 900)
        self.lock = threading.Lock()
        self.next_refresh = 0.0
        self.entries: dict[str, dict] = {}
        self.reports: dict[str, dict] = {}
        self.cache_dir = directory / "cache"
        self.pipeline = IncrementalCollector(self.cache_dir)
        self.corrections_path = directory / "corrections.json"
        self.corrections: dict[str, dict] = {}
        if not demo:
            try:
                saved_corrections = json.loads(self.corrections_path.read_text(encoding="utf-8"))
                if isinstance(saved_corrections, dict):
                    self.corrections = {uid: value for uid, value in saved_corrections.items()
                                        if isinstance(uid, str) and isinstance(value, dict)}
            except (OSError, ValueError, TypeError):
                pass
        for source in config["sources"]:
            entry = {"events": [], "fetched_at": None, "error": None, "warnings": [], "report": {}, "available": False, "next_due": 0}
            if not demo:
                for path in self.cache_candidates(source):
                    try:
                        saved = json.loads(path.read_text(encoding="utf-8"))
                        events = [Event(**e) for e in saved["events"]]
                        if source.get("provider") == "miyoushe" and any(e.game != source["game"] for e in events):
                            continue
                        entry.update(events=events, fetched_at=saved["fetched_at"],
                                     warnings=saved.get("warnings", []), report=saved.get("report", {}),
                                     error=saved.get("error"), available=saved.get("available", bool(saved["fetched_at"])))
                        # Keep the refresh deadline for every provider.  The
                        # previous implementation restored it only for the
                        # MiYouShe pipeline, so Akasha/social sources were
                        # fetched again whenever the browser-owned process
                        # restarted.
                        due = saved.get("next_due", 0)
                        if type(due) in (int, float) and 0 <= due < 253402300799:
                            entry["next_due"] = due
                        break
                    except (OSError, ValueError, TypeError, KeyError):
                        pass
            self.entries[source["id"]] = entry
        if any(entry["next_due"] for entry in self.entries.values()):
            self.next_refresh = monotonic() + max(0, min(entry["next_due"] for entry in self.entries.values()) - time())

    def cache_path(self, source: dict) -> Path:
        # A changed URL/mapping must not accidentally inherit another source's cache.
        identity = {key: value for key, value in source.items() if key not in ("page_size", "max_pages", "detail_cache_seconds")} if source.get("provider") == "miyoushe" else source
        fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:16]
        return self.cache_dir / f"{source['id']}-{fingerprint}.json"

    def cache_candidates(self, source: dict) -> list[Path]:
        paths = [self.cache_path(source)]
        if source.get("provider") == "miyoushe":
            # Migrate the previous full-source fingerprints, including --miyoushe's
            # old one-page default. Never guess another game's/source's identity.
            legacy = {k: v for k, v in source.items() if k != "detail_cache_seconds"}
            for candidate in (legacy, {**legacy, "max_pages": 1}):
                fingerprint = hashlib.sha256(json.dumps(candidate, sort_keys=True).encode()).hexdigest()[:16]
                paths.append(self.cache_dir / f"{source['id']}-{fingerprint}.json")
        return paths

    def persist(self, source: dict):
        if self.demo:
            return
        entry = self.entries[source["id"]]
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            path = self.cache_path(source)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"events": [asdict(e) for e in entry["events"]], "fetched_at": entry["fetched_at"],
                                            "warnings": entry["warnings"], "report": entry["report"],
                                            "available": entry["available"], "error": entry["error"], "next_due": entry["next_due"]}, ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
        except OSError:
            logging.warning("无法持久化数据源 %s 缓存到 %s；仍保留内存快照", source["id"], self.cache_dir)

    def fetch(self, source: dict):
        if source.get("provider") == "miyoushe":
            records, report = collect(source, pipeline=self.pipeline)
            self.reports[source["id"]] = report
            if report.get("complete") is False:
                raise DataError("米游社尚未完成配置范围，不发布部分快照")
            now = datetime.now(UTC)
            events = [normalize_event(record, source, now) for record in records]
            prior = self.entries[source["id"]]["events"]
            parsed = {event.uid for event in events}
            seen = set(report["seen_ids"])
            # Newslists are bounded. Absence from this scan is not a cancellation.
            # If a previously parsed article is now ambiguous, do not silently
            # write its old schedule as if it had just been confirmed.
            for event in prior:
                post_id = event.url.rsplit("/", 1)[-1]
                if event.uid not in parsed and post_id in seen:
                    raise DataError("曾收录的米游社公告现无法可靠解析，保留缓存并暂停写入；请核对公告")
            events += [event for event in prior if event.uid not in parsed]
            if len(events) > MAX_EVENTS:
                raise DataError("米游社累计活动超过 10000 条，请归档缓存后重新采集")
            report["retained"] = len(events) - len(records)
            self.reports[source["id"]] = report
            warnings = [f"{len(report['review'])} 篇候选公告待核对，不会导入日历"] if report["review"] else []
            if report["limited"]:
                warnings.append("仅扫描配置范围内的近期公告，不保证完整覆盖；保留之前已采集的活动")
            return events, warnings, now.isoformat()
        if source.get("provider") == "akasha":
            records, report = collect_akasha(source)
            self.reports[source["id"]] = report
            now = datetime.now(UTC)
            events = [normalize_event(record, source, now) for record in records]
            return events, ["第三方聚合备用源；官方米游社源就绪后将优先使用官方活动"], now.isoformat()
        if source.get("provider") == "fandom":
            records, report = collect_fandom(source)
            self.reports[source["id"]] = report
            now = datetime.now(UTC)
            events = [normalize_event(record, source, now) for record in records]
            return events, ["第三方社区 Wiki 卡池备用源；官方米游社源就绪后将优先使用官方活动"], now.isoformat()
        if source.get("provider") == "social":
            records, report = collect_social(source)
            self.reports[source["id"]] = report
            return [], [report["provider_note"]], datetime.now(UTC).isoformat()
        if source.get("file"):
            with (self.directory / source["file"]).open("rb") as handle:
                raw = handle.read(MAX_BYTES + 1)
        else:
            request = Request(source["url"], headers={"User-Agent": "GameCalendar/1.0", "Accept": "application/json", **source.get("headers", {})})
            with urlopen(request, timeout=12) as response:
                if urlsplit(response.url).scheme != "https":
                    raise DataError("数据源重定向到了非 HTTPS 地址")
                raw = response.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise DataError("数据源响应超过 5 MiB 限制")
        payload = json.loads(raw.decode("utf-8-sig"))
        if "events_path" in source:
            records = dotted(payload, source["events_path"])
        elif isinstance(payload, list):
            records = payload
        else:
            records = dotted(payload, "events")
        if not isinstance(records, list):
            raise DataError("未找到活动数组，请设置 events_path；支持顶层数组或 events 数组")
        if len(records) > MAX_EVENTS:
            raise DataError("单数据源最多支持 10000 条活动")
        events, warnings, seen = [], [], set()
        now = datetime.now(UTC)
        for index, record in enumerate(records):
            try:
                event = normalize_event(record, source, now)
                if event.uid in seen:
                    raise DataError("出现重复活动 id（同一游戏内须唯一）")
                seen.add(event.uid)
                events.append(event)
            except (ValueError, TypeError, KeyError) as exc:
                warnings.append(f"第 {index + 1} 条：{exc}")
        # Never publish an incomplete snapshot: Apple might delete skipped events.
        if warnings:
            preview = "；".join(warnings[:3])
            raise DataError(f"活动校验失败（{len(warnings)} 条），保留上次数据。{preview}")
        return events, warnings, now.isoformat()

    def _view(self) -> tuple[list[Event], list[dict]]:
        statuses = []
        for source in self.config["sources"]:
            entry = self.entries[source["id"]]
            statuses.append({
                "id": source["id"], "name": source.get("name", source["id"]),
                "fetched_at": entry["fetched_at"], "count": len(entry["events"]),
                "available": entry["available"], "stale": bool(entry["error"] and entry["available"]),
                "error": entry["error"], "warnings": entry["warnings"],
                "kind": source.get("provider", "json"), "game": source.get("game") if source.get("provider") in ("miyoushe", "akasha", "fandom", "social") else None,
                "fallback_for": source.get("fallback_for"), "report": entry.get("report", {}),
                "retry_at": datetime.fromtimestamp(entry["next_due"], UTC).isoformat() if entry["error"] and entry["next_due"] else None,
            })
        status_by_id = {status["id"]: status for status in statuses}
        official_ready = {
            status["game"] for status in statuses
             if status["kind"] == "miyoushe" and status.get("game")
            and status["available"] and not status["stale"] and not status["error"]
        }
        fallback_games = {
            status.get("game") for status in statuses
             if status.get("kind") in ("akasha", "fandom") and status.get("game")
            and status.get("available") and not status.get("stale") and not status.get("error")
        }
        events = []
        seen_fallback = set()
        for source in self.config["sources"]:
            if source.get("fallback_for"):
                primary = status_by_id.get(source["fallback_for"], {})
                if primary.get("game") in official_ready:
                    continue
            elif source.get("provider") == "miyoushe" and source.get("game") in fallback_games:
                # A healthy fallback is the read-only view for this game while
                # the official source is unavailable. Avoid duplicate schedules
                # with different source-derived UIDs.
                continue
            for event in self.entries[source["id"]]["events"]:
                # Akasha and Fandom can describe the same banner; keep the
                # first configured fallback while retaining unique events.
                key = (event.game, event.title, event.start, event.end, event.category)
                if source.get("provider") in ("akasha", "fandom") and key in seen_fallback:
                    continue
                if source.get("provider") in ("akasha", "fandom"):
                    seen_fallback.add(key)
                events.append(event)
        return self._apply_corrections(events), statuses

    def _apply_corrections(self, events: list[Event]) -> list[Event]:
        corrected = []
        for event in events:
            values = self.corrections.get(event.uid)
            if not values:
                corrected.append(event)
                continue
            allowed = {key: values[key] for key in ("title", "description", "category", "scope") if key in values}
            corrected.append(replace(event, **allowed))
        return corrected

    def _persist_corrections(self):
        if self.demo:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = self.corrections_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.corrections, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.corrections_path)

    def apply_correction(self, uid: str, changes: dict) -> Event:
        if not isinstance(uid, str) or not uid.strip():
            raise DataError("uid 必须是非空字符串")
        if not isinstance(changes, dict) or not changes:
            raise DataError("至少需要提供一个可修改字段")
        allowed = {"title", "description", "category", "scope"}
        unknown = set(changes) - allowed
        if unknown:
            raise DataError("不支持修改字段：" + ", ".join(sorted(unknown)))
        validated = {}
        for key, value in changes.items():
            if key == "title":
                if not isinstance(value, str) or not value.strip() or len(value) > 200:
                    raise DataError("title 必须为 1–200 个字符的非空文本")
                validated[key] = value.strip()
            elif key == "description":
                if not isinstance(value, str) or len(value) > 5000:
                    raise DataError("description 最多 5000 个字符")
                validated[key] = value
            elif key == "category":
                if not isinstance(value, str) or value not in TYPE_NAMES:
                    raise DataError("category 不是支持的活动类型")
                validated[key] = value
            elif key == "scope":
                if not isinstance(value, str) or value not in SCOPE_NAMES:
                    raise DataError("scope 不是支持的参与场景")
                validated[key] = value
        with self.lock:
            raw_event = next((event for entry in self.entries.values() for event in entry["events"] if event.uid == uid), None)
            if raw_event is None:
                raise KeyError(uid)
            self.corrections[uid] = {**self.corrections.get(uid, {}), **validated,
                                     "updated_at": datetime.now(UTC).isoformat()}
            self._persist_corrections()
            return replace(raw_event, **validated)

    def _start_background_refresh(self):
        if self.refreshing or monotonic() < self.next_refresh:
            return
        with self.refresh_start_lock:
            if self.refreshing or monotonic() < self.next_refresh:
                return
            self.refreshing = True
            retry_at = time() + 5
            for source in self.config["sources"]:
                entry = self.entries[source["id"]]
                if entry["next_due"] <= time():
                    entry["report"] = {"kind": source.get("provider", "json"), "state": "collecting",
                                       "complete": False, "retry_at": datetime.fromtimestamp(retry_at, UTC).isoformat()}
                    if not entry["available"]:
                        entry["error"] = "正在读取数据源…"
            threading.Thread(target=self._background_worker, name="activity-source-refresh", daemon=True).start()

    def _background_worker(self):
        try:
            self._refresh_snapshot()
        finally:
            self.refreshing = False

    def snapshot(self) -> tuple[list[Event], list[dict]]:
        if self.background_refresh:
            self._start_background_refresh()
            return self._view()
        return self._refresh_snapshot()

    def _refresh_snapshot(self) -> tuple[list[Event], list[dict]]:
        with self.lock:
            if monotonic() >= self.next_refresh:
                force = self.next_refresh == 0
                due = [s for s in self.config["sources"] if force or self.entries[s["id"]]["next_due"] <= time()]
                self.pipeline.begin_batch()
                # JSON endpoints may run in parallel; MiYouShe jobs rotate fairly
                # within one shared, bounded HTTP budget, never competing for it.
                parallel_sources = [s for s in due if s.get("provider") != "miyoushe"]
                # Third-party fallbacks use their own fixed HTTPS endpoints and
                # do not share MiYouShe's rate gate. Run a small bounded pool so
                # a slow fallback cannot delay the others; keep the cap below
                # unbounded fan-out to avoid turning refreshes into a burst.
                workers = min(4, max(1, len(parallel_sources)))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    pending = {s["id"]: pool.submit(self.fetch, s) for s in parallel_sources}
                ordered = sorted((s for s in due if s.get("provider") == "miyoushe"), key=self.pipeline.priority)
                ordered += [s for s in due if s.get("provider") != "miyoushe"]
                for source in ordered:
                    entry = self.entries[source["id"]]
                    try:
                        events, warnings, fetched_at = self.fetch(source) if source.get("provider") == "miyoushe" else pending[source["id"]].result()
                        events = reconcile(events, entry["events"])
                        entry.update(events=events, warnings=warnings, fetched_at=fetched_at, error=None, available=True,
                                     report=self.reports.get(source["id"], {}), next_due=time() + self.ttl)
                        self.persist(source)
                    except CollectionPending as exc:
                        entry.update(error=str(exc), report=exc.report, next_due=exc.retry_at)
                        self.persist(source)
                    except (OSError, ValueError, TypeError, KeyError, HTTPError, URLError, HTTPException) as exc:
                        # Do not expose URLs, authorization headers, or raw response bodies.
                        error = str(exc) if isinstance(exc, DataError) else f"获取失败（{type(exc).__name__}），请检查数据源和网络"
                        report = self.reports.get(source["id"], entry.get("report", {}))
                        if report.get("complete") and report is not entry.get("report"):
                            report = {**report, "state": "validation_error", "complete": False}
                        entry.update(error=error, next_due=time() + self.ttl, report=report)
                        if isinstance(exc, HTTPError):
                            exc.close()
                        if source.get("provider") == "miyoushe":
                            self.persist(source)
                self.next_refresh = monotonic() + max(1, min(e["next_due"] for e in self.entries.values()) - time())
            return self._view()


def required_statuses(statuses: list[dict], params: dict, official_only: bool = False) -> list[dict]:
    games = {game for game in params.get("games", [""])[0].split(",") if game}
    selected = [s for s in statuses if not games or not s.get("game") or s["game"] in games]
    if official_only:
        return [s for s in selected if s.get("kind") not in ("akasha", "fandom", "social")]
    result = []
    by_game = {}
    for status in selected:
        if status.get("game"):
            by_game.setdefault(status["game"], []).append(status)
        else:
            result.append(status)
    for game, group in by_game.items():
        official = [s for s in group if s.get("kind") == "miyoushe"]
        fallback = [s for s in group if s.get("kind") in ("akasha", "fandom")]
        social = [s for s in group if s.get("kind") == "social"]
        healthy_official = [s for s in official if s["available"] and not s["stale"] and not s["error"]]
        healthy_fallback = [s for s in fallback if s["available"] and not s["stale"] and not s["error"]]
        if healthy_official:
            result.extend(healthy_official)
        elif healthy_fallback:
            result.extend(healthy_fallback)
        elif social:
            result.extend(social)
        else:
            result.extend(official or group)
    chosen = {id(status) for status in result}
    return [status for status in selected if id(status) in chosen]
