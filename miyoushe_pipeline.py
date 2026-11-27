"""Durable, bounded announcement work; never publish an unfinished scan as fresh."""
from __future__ import annotations

import hashlib
import json
import math
import threading
from contextlib import contextmanager
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from time import monotonic, time

import miyoushe as mys
from calendar_core import DataError, UTC, normalize_event

REQUEST_INTERVAL = 3
BATCH_REQUESTS = 12
BATCH_SECONDS = 75
SOURCE_REQUESTS = 4
CONTINUE_SECONDS = 60
CHECKPOINT_SECONDS = 86400


def stamp(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat()


def atomic_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


@contextmanager
def file_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as handle:
        try:
            import fcntl
        except ImportError:
            fcntl = None
        if fcntl:
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl:
                fcntl.flock(handle, fcntl.LOCK_UN)


def read_json(path: Path) -> dict:
    with path.open("rb") as handle:
        raw = handle.read(mys.MAX_BYTES + 1)
    if len(raw) > mys.MAX_BYTES:
        raise DataError("米游社管道缓存超过大小限制，请核对缓存文件")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise DataError("米游社管道缓存格式无效，请核对缓存文件")
    return data


class CollectionPending(DataError):
    def __init__(self, report: dict, retry_at: float, message: str):
        super().__init__(message)
        self.report, self.retry_at = report, retry_at


class BudgetReached(DataError):
    pass


class DurableGate:
    """Shared thread/process gate. A restart cannot clear a saved cooldown."""
    def __init__(self, directory: Path):
        self.path = directory / "rate.json"

    @contextmanager
    def locked(self):
        with mys.REQUEST_LOCK:
            with file_lock(self.path):
                yield

    def state(self) -> dict:
        try:
            saved = read_json(self.path)
        except FileNotFoundError:
            return {"next_allowed": 0, "blocked_until": 0, "strikes": 0, "last_risk": 0}
        for key in ("next_allowed", "blocked_until", "last_risk", "strikes"):
            value = saved.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise DataError("米游社限频状态损坏，暂停请求；请核对 rate.json，不要重启规避")
        return saved

    def request(self, url: str, params: dict, deadline: float) -> dict:
        with self.locked():
            saved, now = self.state(), time()
            if saved["blocked_until"] > now:
                raise RiskWait(saved["blocked_until"])
            delay = max(0, saved["next_allowed"] - now)
            if monotonic() + delay >= deadline:
                raise BudgetReached("本批请求预算用完，已保存断点")
            if delay:
                threading.Event().wait(delay)
            saved["next_allowed"] = time() + REQUEST_INTERVAL
            # Commit before requesting: even a crash cannot immediately retry.
            atomic_json(self.path, saved)
            try:
                result = mys._read_json(url, params, deadline)
            except mys.RiskControl as exc:
                now = time()
                strikes = saved["strikes"] + 1 if now - saved["last_risk"] < 86400 else 1
                saved.update(strikes=min(strikes, 24), last_risk=now,
                             blocked_until=now + max(min(3600 * 2 ** min(int(strikes) - 1, 5), 86400), exc.retry_after))
                atomic_json(self.path, saved)
                raise RiskWait(saved["blocked_until"], attempted=True) from exc
            saved["next_allowed"] = time() + REQUEST_INTERVAL
            atomic_json(self.path, saved)
            return result


class RiskWait(DataError):
    def __init__(self, until: float, attempted: bool = False):
        super().__init__("米游社风控冷却中，断点已保存；到期后读取将继续，不绕过校验")
        self.until = until
        self.attempted = attempted


class IncrementalCollector:
    def __init__(self, directory: Path):
        self.directory = directory / "miyoushe"
        self.gate = DurableGate(self.directory)
        self.begin_batch()

    def begin_batch(self):
        self.remaining = BATCH_REQUESTS
        self.deadline = monotonic() + BATCH_SECONDS

    def checkpoint_path(self, source: dict) -> Path:
        fingerprint = hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()[:16]
        return self.directory / f"{source['id']}-{fingerprint}.json"

    def priority(self, source: dict) -> float:
        try:
            return float(read_json(self.checkpoint_path(source)).get("last_request_at", 0))
        except (OSError, ValueError, TypeError):
            return 0

    def fresh_state(self, source: dict) -> dict:
        return {"version": 1, "started_at": time(), "last_request_at": 0, "complete": False, "posts": {}, "resolved": {},
                "channels": [{"type": kind, "pages": 0, "cursor": "", "cursors": [], "done": False, "is_last": False}
                             for kind in source.get("news_types", [3, 1] if source["game"] == "tot" else [1])]}

    def collect(self, source: dict) -> tuple[list[dict], dict]:
        with file_lock(self.checkpoint_path(source)):
            return self._collect(source)

    def _collect(self, source: dict) -> tuple[list[dict], dict]:
        mys.validate_source(source)
        path, game = self.checkpoint_path(source), source["game"]
        try:
            state = read_json(path)
            if (state.get("version") != 1 or not isinstance(state.get("posts"), dict)
                    or not isinstance(state.get("resolved"), dict) or not isinstance(state.get("channels"), list)):
                raise DataError("米游社断点格式无效，暂停发布")
        except FileNotFoundError:
            state = self.fresh_state(source)
        if state.get("complete") or time() - state["started_at"] > CHECKPOINT_SECONDS:
            state = self.fresh_state(source)
        used, hits = 0, 0

        def request(url, params):
            nonlocal used
            if used >= SOURCE_REQUESTS or self.remaining <= 0 or monotonic() >= self.deadline:
                raise BudgetReached("本批请求预算用完，已保存断点")
            used += 1
            self.remaining -= 1
            attempted_at = time()
            try:
                result = self.gate.request(url, params, self.deadline)
            except (RiskWait, BudgetReached) as exc:
                if isinstance(exc, BudgetReached) or not exc.attempted:
                    used -= 1
                    self.remaining += 1
                else:
                    state["last_request_at"] = attempted_at
                    atomic_json(path, state)
                raise
            except (OSError, ValueError, TypeError, KeyError, HTTPException):
                state["last_request_at"] = attempted_at
                atomic_json(path, state)
                raise
            state["last_request_at"] = attempted_at
            atomic_json(path, state)
            return result

        try:
            for channel in state["channels"]:
                while not channel["done"]:
                    params = {"client_type": 4, "gids": mys.GAMES[game][0], "page_size": source.get("page_size", 10), "type": channel["type"]}
                    if channel["cursor"]:
                        params["last_id"] = channel["cursor"]
                    data = request(mys.NEWS_URL, params)
                    rows = data.get("list")
                    if not isinstance(rows, list) or type(data.get("is_last")) is not bool or len(rows) > 20:
                        raise DataError("米游社公告列表 / 分页结构变化，断点未前进")
                    posts = {}
                    for row in rows:
                        post = row.get("post") if isinstance(row, dict) else None
                        if (not isinstance(post, dict) or not valid_id(post.get("post_id")) or
                                not isinstance(post.get("subject"), str) or not post["subject"].strip()):
                            raise DataError("米游社公告条目缺少稳定 id / 标题，断点未前进")
                        posts[str(post["post_id"])] = {key: post[key] for key in ("post_id", "subject", "created_at", "updated_at") if key in post}
                    cursor = str(data.get("last_id", ""))
                    if not data["is_last"] and (not rows or not valid_id(cursor) or cursor in channel["cursors"]):
                        raise DataError("米游社分页未前进，断点未前进")
                    state["posts"].update(posts)
                    channel.update(pages=channel["pages"] + 1, cursor=cursor, is_last=data["is_last"])
                    channel["cursors"].append(cursor)
                    channel["done"] = data["is_last"] or channel["pages"] >= source.get("max_pages", 1)
                    atomic_json(path, state)
            for post_id, summary in state["posts"].items():
                if not mys.candidate(summary["subject"]):
                    continue
                cached_path = self.directory / "details" / f"{game}-{post_id}.json"
                cached = None
                try:
                    cached = read_json(cached_path)
                except (OSError, ValueError, DataError):
                    pass  # Damaged public-body cache is a miss, not a valid empty body.
                signature = hashlib.sha256(json.dumps(summary, sort_keys=True).encode()).hexdigest()
                checked_at = cached.get("checked_at") if cached else None
                reusable = (cached and cached.get("signature") == signature and valid_detail(cached.get("post"), post_id) and
                        type(checked_at) in (float, int) and math.isfinite(checked_at) and
                        0 <= time() - checked_at < source.get("detail_cache_seconds", 21600))
                if reusable:
                    try:
                        mys.parse_article(cached["post"], game)
                    except (ValueError, TypeError, KeyError):
                        reusable = False
                if reusable:
                    detail = cached["post"]
                    hits += 1
                else:
                    data = request(mys.POST_URL, {"gids": mys.GAMES[game][0], "post_id": post_id, "read": 1})
                    detail = data.get("post", {}).get("post") if isinstance(data.get("post"), dict) else None
                    if not valid_detail(detail, post_id):
                        raise DataError("米游社公告详情缺失或 id 不匹配，保留断点")
                    detail = {key: detail[key] for key in ("post_id", "subject", "created_at", "content", "structured_content") if key in detail}
                    # Validate before committing a detail or moving the checkpoint.
                    mys.parse_article(detail, game)
                    atomic_json(cached_path, {"signature": signature, "checked_at": time(), "post": detail})
                record, reason = mys.parse_article(detail, game)
                if record:
                    normalize_event(record, source)
                state["resolved"][post_id] = {"record": record, "review": None if record else
                    {"post_id": post_id, "title": detail["subject"], "reason": reason,
                     "url": f"https://www.miyoushe.com/{mys.GAMES[game][1]}/article/{post_id}"}}
                atomic_json(path, state)
            state["complete"] = True
            atomic_json(path, state)
            return [v["record"] for v in state["resolved"].values() if v["record"]], self.report(source, state, "complete", used, hits)
        except (BudgetReached, RiskWait, OSError, ValueError, TypeError, KeyError, HTTPException) as exc:
            phase = "cooldown" if isinstance(exc, RiskWait) else "collecting" if isinstance(exc, BudgetReached) else "retry_wait"
            retry = exc.until if isinstance(exc, RiskWait) else time() + (CONTINUE_SECONDS if isinstance(exc, BudgetReached) else 300)
            report = self.report(source, state, phase, used, hits)
            report["retry_at"] = stamp(retry)
            atomic_json(path, state)
            message = str(exc) if isinstance(exc, DataError) else f"米游社读取失败（{type(exc).__name__}），断点已保存"
            raise CollectionPending(report, retry, message) from exc

    def report(self, source: dict, state: dict, phase: str, used: int, hits: int) -> dict:
        candidates = [key for key, post in state["posts"].items() if mys.candidate(post["subject"])]
        pending = [key for key in candidates if key not in state["resolved"]]
        return {"kind": "miyoushe", "state": phase, "complete": phase == "complete", "cycle_started_at": stamp(state["started_at"]),
                "page_size": source.get("page_size", 10), "scans": [{"type": c["type"], "pages": c["pages"],
                    "limited": not c["is_last"], "done": c["done"]} for c in state["channels"]],
                "posts_seen": len(state["posts"]), "seen_ids": list(state["posts"]), "candidates": len(candidates),
                "resolved": len(state["resolved"]), "parsed": sum(bool(v["record"]) for v in state["resolved"].values()),
                "review": [v["review"] for v in state["resolved"].values() if v["review"]], "pending_count": len(pending),
                "pending": [{"post_id": key, "title": state["posts"][key]["subject"],
                             "url": f"https://www.miyoushe.com/{mys.GAMES[source['game']][1]}/article/{key}"} for key in pending],
                "requests": used, "cache_hits": hits, "detail_cache_seconds": source.get("detail_cache_seconds", 21600),
                "limited": any(not c["is_last"] for c in state["channels"])}


def valid_id(value) -> bool:
    import re
    return bool(re.fullmatch(r"\d{1,32}", str(value)))


def valid_detail(value, post_id: str) -> bool:
    return (isinstance(value, dict) and str(value.get("post_id")) == post_id and
            isinstance(value.get("subject"), str) and bool(value["subject"].strip()))
