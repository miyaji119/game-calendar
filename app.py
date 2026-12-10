#!/usr/bin/env python3
"""Local web UI, iCalendar subscription server, and one-shot ICS export CLI."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import secrets
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

from calendar_core import DEFAULT_CALENDAR_NAME, PROJECT_NAME, DataError, GAME_NAMES, SCOPE_NAMES, TYPE_NAMES, UTC, filter_events, make_calendar, parse_time, validate_calendar_name, validate_title_template
from sources import SourceStore, load_config, required_statuses
from shortcuts_api import shortcut_payload
from miyoushe import live_config
from lifecycle import BrowserLifetime

ROOT = Path(__file__).resolve().parent
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css"),
          "/shortcuts-guide": ("shortcuts.html", "text/html"), "/lifecycle.js": ("lifecycle.js", "text/javascript")}
STATIC.update({f"/game-icons/{game}.jpg": (f"game-icons/{game}.jpg", "image/jpeg")
               for game in GAME_NAMES if (ROOT / "static" / "game-icons" / f"{game}.jpg").is_file()})


def calendar_options(params: dict) -> tuple[str, int]:
    mode = params.get("mode", ["full"])[0]
    try:
        reminder = int(params.get("reminder", ["0"])[0])
    except ValueError as exc:
        raise DataError("reminder 必须是分钟整数") from exc
    if mode not in ("full", "start", "end") or reminder not in (0, 15, 60, 1440):
        raise DataError("无效日历模式或提醒间隔")
    return mode, reminder


def title_option(params: dict) -> str | None:
    return validate_title_template(params.get("title", [""])[0])


def calendar_name_option(params: dict) -> str | None:
    return validate_calendar_name(params.get("calendar_name", [""])[0])


def handler_for(store: SourceStore, lifetime: BrowserLifetime | None = None):
    class Handler(BaseHTTPRequestHandler):
        def send(self, status: int, body: bytes = b"", content_type: str = "application/json", extra: dict | None = None):
            self.send_response(status)
            headers = {
                "Content-Type": content_type if content_type.startswith("image/") else f"{content_type}; charset=utf-8",
                "Content-Length": str(len(body)),
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
            }
            headers.update(extra or {})
            if status == 304:
                headers.pop("Content-Length", None)
            for key, value in headers.items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def json(self, status: int, data: dict):
            self.send(status, json.dumps(data, ensure_ascii=False).encode())

        def retry_delay(self, statuses: list[dict]) -> str:
            waits = [(parse_time(s["retry_at"]) - datetime.now(UTC)).total_seconds() for s in statuses if s.get("retry_at")]
            return str(max(1, int(min(waits)) + 1)) if waits else str(store.ttl)

        def do_HEAD(self):
            self.do_GET()

        def do_POST(self):
            path = urlsplit(self.path).path
            if path == "/api/corrections":
                try:
                    origin = self.headers.get("Origin")
                    site = self.headers.get("Sec-Fetch-Site")
                    if (origin and (urlsplit(origin).scheme not in ("http", "https") or urlsplit(origin).netloc != self.headers.get("Host"))) or (site and site not in ("same-origin", "none")):
                        return self.json(403, {"error": "仅接受同源页面请求"})
                    length = self.headers.get("Content-Length", "")
                    if not length.isascii() or not length.isdigit() or len(length) > 5 or not 0 < int(length) <= 16384 or self.headers.get("Transfer-Encoding"):
                        return self.json(413, {"error": "纠错请求大小无效"})
                    self.connection.settimeout(3)
                    raw = self.rfile.read(int(length))
                    if len(raw) != int(length):
                        raise ValueError("纠错请求不完整")
                    data = json.loads(raw)
                    if not isinstance(data, dict) or not isinstance(data.get("uid"), str):
                        raise ValueError("纠错请求格式无效")
                    event = store.apply_correction(data["uid"], {key: value for key, value in data.items() if key != "uid"})
                    return self.json(200, {"ok": True, "event": asdict(event)})
                except KeyError:
                    return self.json(404, {"error": "活动不存在或已不在当前数据源中"})
                except (DataError, ValueError, OSError) as exc:
                    return self.json(400, {"error": str(exc) if isinstance(exc, (DataError, ValueError)) else "纠错请求读取失败"})
            if path != "/api/lifecycle":
                return self.json(404, {"error": "未找到资源"})
            if lifetime is None:
                return self.json(409, {"error": "服务为常驻模式"})
            try:
                origin = self.headers.get("Origin")
                site = self.headers.get("Sec-Fetch-Site")
                if (origin and (urlsplit(origin).scheme not in ("http", "https") or urlsplit(origin).netloc != self.headers.get("Host"))) or (site and site not in ("same-origin", "none")):
                    return self.json(403, {"error": "仅接受同源页面通知"})
                length = self.headers.get("Content-Length", "")
                if not length.isascii() or not length.isdigit() or len(length) > 4 or not 0 < int(length) <= 1024 or self.headers.get("Transfer-Encoding"):
                    raise ValueError("页面通知大小无效")
                self.connection.settimeout(3)
                raw = self.rfile.read(int(length))
                if len(raw) != int(length):
                    raise ValueError("页面通知不完整")
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError("页面通知格式无效")
                token = data.get("token")
                if not isinstance(token, str) or not token.isascii() or not secrets.compare_digest(token, lifetime.token):
                    return self.json(403, {"error": "无效服务令牌"})
                if data.get("action") == "ping":
                    if not lifetime.touch(data.get("page"), hidden=data.get("hidden", False)):
                        return self.json(503, {"error": "页面已关闭或服务正在退出，请重新打开页面或启动程序"})
                elif data.get("action") == "close":
                    lifetime.close(data.get("page"))
                else:
                    raise ValueError("无效页面通知动作")
                return self.json(200, {"ok": True})
            except (ValueError, OSError) as exc:
                return self.json(400, {"error": str(exc) if isinstance(exc, ValueError) else "页面通知读取失败"})

        def do_GET(self):
            try:
                path = urlsplit(self.path).path
                params = parse_qs(urlsplit(self.path).query)
                if path in STATIC:
                    filename, kind = STATIC[path]
                    return self.send(200, (ROOT / "static" / filename).read_bytes(), kind)
                if path == "/healthz":
                    return self.json(200, {"ok": True, "demo": store.demo})
                if path == "/api/lifecycle":
                    return self.json(200, lifetime.descriptor() if lifetime else {"enabled": False})
                if path not in ("/api/events", "/api/shortcuts", "/calendar.ics"):
                    return self.json(404, {"error": "未找到资源"})
                if len(self.path) > 8192:
                    return self.json(414, {"error": "筛选参数过长"})
                mode, reminder = calendar_options(params)
                title = title_option(params)
                calendar_name = calendar_name_option(params)
                all_events, statuses = store.snapshot()
                required = required_statuses(statuses, params, official_only=path == "/api/shortcuts")
                selected = filter_events(all_events, params)
                if path == "/api/shortcuts":
                    if reminder:
                        raise DataError("快捷指令提醒需在 iPhone 的添加日程操作中设置；此接口仅接受 reminder=0")
                    # Unlike read-only subscriptions, never write stale schedules
                    # into an existing personal calendar on a failed refresh.
                    if any(not s["available"] or s["stale"] or s["error"] for s in required):
                        return self.send(503, json.dumps({"ok": False, "error": "数据源不完整或已过期，暂停写入已有日历"}, ensure_ascii=False).encode(),
                                         extra={"Retry-After": self.retry_delay(required)})
                    # Personal-calendar writes must never introduce events
                    # whose exclusive end has already passed. Historical
                    # events remain visible/exportable for review, but the
                    # upsert feed treats them as a no-op rather than adding
                    # them to an existing calendar.
                    write_events = [event for event in selected if event.end_at() > datetime.now(UTC)]
                    return self.json(200, shortcut_payload(write_events, mode, store.demo, title, calendar_name))
                if path == "/api/events":
                    games = {**GAME_NAMES, **{e.game: e.game_name for e in all_events}}
                    return self.json(200, {
                        "events": [asdict(e) for e in sorted(selected, key=lambda e: (e.start, e.uid))],
                        "games": [{"id": k, "name": v, "count": sum(e.game == k for e in all_events)} for k, v in games.items()],
                        "types": [{"id": k, "name": v} for k, v in {**TYPE_NAMES, **{e.category: TYPE_NAMES.get(e.category, e.category) for e in all_events}}.items()],
                        "scopes": [{"id": k, "name": v} for k, v in SCOPE_NAMES.items()],
                        "sources": statuses, "demo": store.demo, "cache_seconds": store.ttl,
                        "public_base_url": store.config.get("public_base_url", "").rstrip("/"),
                    })
                # A partial calendar would remove another source's existing Apple events.
                if any(not source["available"] for source in required):
                    return self.send(503, b'{"error":"Calendar source unavailable; retry later"}', extra={"Retry-After": self.retry_delay(required)})
                name = calendar_name or store.config.get("calendar_name", DEFAULT_CALENDAR_NAME)
                body = make_calendar(selected, name + (" · 示例" if store.demo else ""), mode, reminder, title)
                etag = '"' + hashlib.sha256(body).hexdigest() + '"'
                headers = {"ETag": etag, "Cache-Control": "private, max-age=60", "X-Calendar-Stale": str(any(s["stale"] for s in required)).lower()}
                if params.get("download", [""])[0] == "1":
                    headers["Content-Disposition"] = 'attachment; filename="game-events.ics"'
                else:
                    headers["Content-Disposition"] = 'inline; filename="game-events.ics"'
                if self.headers.get("If-None-Match") == etag:
                    return self.send(304, b"", "text/calendar", headers)
                return self.send(200, body, "text/calendar", headers)
            except (DataError, ValueError) as exc:
                self.json(400, {"error": str(exc)})
            except OSError:
                self.json(500, {"error": "本地文件读取失败"})

        def log_message(self, format: str, *args):
            # The UI already presents request errors; avoid one line per poll,
            # heartbeat, asset and calendar request in the terminal.
            return

    return Handler


def main():
    parser = argparse.ArgumentParser(description=f"{PROJECT_NAME}：游戏活动 → iOS 日历（米游社公告 / JSON / ICS / 快捷指令）")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--demo", action="store_true", help="使用明确标注的虚构示例活动")
    source.add_argument("--miyoushe", action="store_true", help="兼容旧命令：使用官方源与备用源")
    source.add_argument("--config", type=Path, help="使用自定义数据源配置 JSON 路径")
    parser.add_argument("--host", default="127.0.0.1", help="默认仅本机；局域网用 0.0.0.0")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--keep-running", action="store_true", help="关闭网页后仍保持服务，用于持续订阅 / iOS 自动化")
    parser.add_argument("--prefetch", action="store_true", help="不启动网页，先刷新数据并写入缓存后退出")
    parser.add_argument("--export", type=Path, help="生成 ICS 文件后退出，无需启动网页")
    parser.add_argument("--games", default="", help="导出游戏：" + ",".join(GAME_NAMES))
    parser.add_argument("--types", default="", help="导出类型：" + ",".join(TYPE_NAMES))
    parser.add_argument("--scopes", default="", help="参与场景：" + ",".join(SCOPE_NAMES))
    parser.add_argument("--mode", choices=("full", "start", "end"), default="full")
    parser.add_argument("--reminder", type=int, choices=(0, 15, 60, 1440), default=0, help="提前提醒分钟数")
    parser.add_argument("--title", default="", help="导入日历的活动标题模板，可用 {title} / {game} / {game_name}")
    args = parser.parse_args()
    if args.prefetch and args.export:
        parser.error("--prefetch 不能与 --export 同时使用")
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    try:
        if args.demo:
            config = {"sources": [{"id": "demo", "name": "虚构示例 · 非官方活动", "file": "data/events.example.json"}]}
            directory = ROOT
        elif args.miyoushe or args.config is None:
            config, directory = live_config(), ROOT
        else:
            config = load_config(args.config.resolve())
            directory = args.config.resolve().parent
        # Return the cached view immediately; source refreshes continue in a
        # daemon worker and the page follows the reported retry time.
        store = SourceStore(config, directory, demo=args.demo, background_refresh=not args.export and not args.prefetch)
        if args.prefetch:
            while True:
                events, statuses = store.snapshot()
                required = required_statuses(statuses, {"games": [""]}, official_only=True)
                pending = [s for s in required if not s["available"] or s["stale"] or s["error"]]
                done = len(required) - len(pending)
                width = 20
                filled = int(width * done / len(required)) if required else width
                bar = "█" * filled + "·" * (width - filled)
                print(f"\r预加载 [{bar}] {done}/{len(required)} 个来源 · 已发现 {len(events)} 条活动", end="", flush=True)
                if not pending:
                    print()
                    if args.demo:
                        print(f"已预加载 {len(events)} 条活动；示例模式不写入缓存。")
                    else:
                        print(f"已预加载 {len(events)} 条活动，缓存已更新：{store.cache_dir}")
                    return
                waits = [(parse_time(s["retry_at"]) - datetime.now(UTC)).total_seconds()
                         for s in pending if s.get("retry_at")]
                if not waits:
                    print()
                    raise DataError("数据源未能完成刷新：" + "；".join(s["error"] or "无可用快照" for s in pending))
                wait = max(1, int(min(waits)) + 1)
                print(f"\n数据仍在分批读取，约 {wait} 秒后继续…")
                time.sleep(wait)
        if args.export:
            events, statuses = store.snapshot()
            required = required_statuses(statuses, {"games": [args.games]}, official_only=True)
            if any(s["error"] or not s["available"] for s in required):
                raise DataError("所选数据源尚未完整，取消导出：" + "；".join(s["error"] or "无可用快照" for s in required if s["error"] or not s["available"]))
            events = filter_events(events, {"games": [args.games], "types": [args.types], "scopes": [args.scopes]})
            args.export.write_bytes(make_calendar(events, f"{PROJECT_NAME} · 示例" if args.demo else config.get("calendar_name", DEFAULT_CALENDAR_NAME), args.mode, args.reminder, args.title))
            print(f"已导出 {len(events)} 条活动：{args.export.resolve()}")
            return
        lifetime = None if args.keep_running else BrowserLifetime()
        server = ThreadingHTTPServer((args.host, args.port), handler_for(store, lifetime))
        print(f"{PROJECT_NAME}：http://{'127.0.0.1' if args.host == '0.0.0.0' else args.host}:{args.port}")
        if args.demo:
            print("示例模式：所有活动均为虚构，不是实时游戏排期。")
        elif any(s.get("provider") == "miyoushe" for s in config["sources"]):
             print("真实数据：米游社官方公告；低频分批采集，断点与风控冷却持久化；另有聚合与 Wiki 卡池备用源。进度、续采时间及待核对公告见网页。")
        if not args.demo and args.host != "127.0.0.1":
            print("注意：服务不含登录验证；公网部署请使用 HTTPS 反向代理和访问控制。")
        print("常驻模式：关闭网页不会停服，按 Ctrl+C 退出。" if lifetime is None else "随网页退出：最后一个页面关闭约 10 秒后停服；日历地址随之不可用。")
        try:
            if lifetime:
                lifetime.start(server)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            if lifetime:
                lifetime.finish()
    except (DataError, OSError, ValueError) as exc:
        parser.exit(1, f"错误：{exc}\n官方源可直接运行 python3 app.py；自定义源使用 --config；虚构体验使用 --demo。\n")


if __name__ == "__main__":
    main()
