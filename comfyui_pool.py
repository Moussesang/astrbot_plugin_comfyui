# -*- coding: utf-8 -*-
"""Multi-backend ComfyUI failover pool (v4.1.0)."""

from __future__ import annotations

import re
import time
from typing import Any


def normalize_backend_url(address: str) -> str:
    raw = str(address or "").strip()
    if not raw:
        return ""
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw):
        raw = f"https://{raw}" if ("." in raw and ":" not in raw) else f"http://{raw}"
    return raw.rstrip("/")


def parse_fallback_servers(value: Any) -> list[str]:
    raw_items = list(value) if isinstance(value, (list, tuple, set)) else re.split(r"[\r\n,;]+", str(value or ""))
    urls: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        url = normalize_backend_url(str(item or ""))
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


class BackendPool:
    def __init__(self, primary_url: str, fallback_urls: list[str] | None = None, *, cache_ttl: float = 10.0) -> None:
        self.primary_url = normalize_backend_url(primary_url)
        self.urls: list[str] = [self.primary_url] if self.primary_url else []
        for u in fallback_urls or []:
            nu = normalize_backend_url(u)
            if nu and nu not in self.urls:
                self.urls.append(nu)
        self.cache_ttl = max(1.0, float(cache_ttl))
        self._health: dict[str, dict[str, Any]] = {}
        self.active_url: str = self.primary_url

    @property
    def has_fallbacks(self) -> bool:
        return len(self.urls) > 1

    async def probe_one(self, session: Any, url: str) -> dict[str, Any]:
        now = time.monotonic()
        cached = self._health.get(url)
        if cached and (now - cached["ts"] < self.cache_ttl):
            return cached
        info = {"url": url, "online": False, "load": 999999, "ts": now, "error": ""}
        try:
            async with session.get(f"{url}/queue") as resp:
                if getattr(resp, "status", 0) == 200:
                    data = await resp.json()
                    if isinstance(data, dict):
                        info["online"] = True
                        info["load"] = len(data.get("queue_running") or []) + len(data.get("queue_pending") or [])
        except Exception as exc:
            info["error"] = f"{type(exc).__name__}: {exc}"
        self._health[url] = info
        return info

    async def select_best(self, session: Any) -> str:
        if len(self.urls) <= 1:
            return self.primary_url
        best_url, best_load = self.primary_url, 999999
        for idx, url in enumerate(self.urls):
            info = await self.probe_one(session, url)
            if not info["online"]:
                continue
            if info["load"] < best_load or (idx == 0 and info["load"] <= best_load):
                best_load = info["load"]
                best_url = url
        self.active_url = best_url
        return best_url

    def invalidate(self, url: str | None = None) -> None:
        if url is None:
            self._health.clear()
        else:
            self._health.pop(url, None)
