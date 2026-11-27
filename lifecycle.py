"""Browser-owned server lifetime; no source reads or calendar mutations."""
from __future__ import annotations

import re
import secrets
import threading
from time import monotonic


class BrowserLifetime:
    HEARTBEAT_SECONDS = 15

    def __init__(self, *, grace=10, lease=120, hidden_lease=1800, clock=monotonic):
        self.grace, self.lease, self.hidden_lease = grace, lease, hidden_lease
        self.clock = clock
        self.token = secrets.token_urlsafe(32)
        self.pages: dict[str, float] = {}
        self.closed: dict[str, float] = {}
        self.armed = False
        self.empty_since: float | None = None
        self.stopping = False
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.thread: threading.Thread | None = None

    def descriptor(self):
        return {"enabled": True, "token": self.token, "heartbeat_seconds": self.HEARTBEAT_SECONDS,
                "grace_seconds": self.grace}

    def touch(self, page: str, *, hidden=False):
        if not isinstance(page, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", page):
            raise ValueError("无效页面标识")
        if not isinstance(hidden, bool):
            raise ValueError("hidden 必须为布尔值")
        with self.lock:
            if self.stopping:
                return False
            self.closed = {key: expiry for key, expiry in self.closed.items() if expiry > self.clock()}
            if page in self.closed:
                return False  # A late in-flight heartbeat must not revive a closed tab.
            self.pages[page] = self.clock() + (self.hidden_lease if hidden else self.lease)
            self.armed = True
            self.empty_since = None
            return True

    def close(self, page: str):
        if not isinstance(page, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", page):
            raise ValueError("无效页面标识")
        with self.lock:
            self.closed[page] = self.clock() + self.lease
            if page in self.pages:
                del self.pages[page]
                if not self.pages:
                    self.empty_since = self.clock()

    def should_stop(self):
        with self.lock:
            now = self.clock()
            expired = [page for page, expiry in self.pages.items() if expiry <= now]
            if expired:
                last_expiry = max(self.pages[page] for page in expired)
                for page in expired:
                    del self.pages[page]
                if not self.pages and self.empty_since is None:
                    self.empty_since = last_expiry
            if self.armed and not self.pages and self.empty_since is not None and now - self.empty_since >= self.grace:
                self.stopping = True
            return self.stopping

    def start(self, server):
        def watch():
            while not self.done.wait(.25):
                if self.should_stop():
                    print("最后一个网页已关闭或失联，正在退出活动手账服务。", flush=True)
                    server.shutdown()
                    return

        self.thread = threading.Thread(target=watch, name="browser-lifetime", daemon=True)
        self.thread.start()

    def finish(self):
        self.done.set()
        if self.thread:
            self.thread.join(timeout=2)
