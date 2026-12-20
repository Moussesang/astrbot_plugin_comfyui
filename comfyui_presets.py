# -*- coding: utf-8 -*-
"""Style Presets & shortcut templates for astrbot_plugin_comfyui (v4.1.0)."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any


DEFAULT_STARTER_PRESETS: list[dict[str, Any]] = [
    {
        "name": "赛璐璐",
        "description": "日系平涂、清晰线稿与明快色彩",
        "positive_prefix": "cel shading, clean lineart, anime coloring, vibrant colors",
        "positive_suffix": "sharp focus, crisp lines",
    },
    {
        "name": "厚涂插画",
        "description": "立体光影与浓郁笔触质感",
        "positive_prefix": "painterly, impasto, rich texture, detailed illustration",
        "positive_suffix": "dramatic lighting, depth of field",
    },
    {
        "name": "胶片质感",
        "description": "复古电影色调与自然颗粒感",
        "positive_prefix": "cinematic lighting, film grain, analog aesthetic, warm tones",
        "positive_suffix": "soft bokeh, subtle vignette",
    },
    {
        "name": "水彩绘本",
        "description": "通透水彩晕染与柔和手绘氛围",
        "positive_prefix": "watercolor medium, soft pastel colors, hand-drawn, paper texture",
        "positive_suffix": "delicate brushwork, gentle lighting",
    },
]

_PRESET_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff]{1,40}$")
_HASH_TAG_RE = re.compile(r"(?:^|\s)#([A-Za-z0-9_\-\u4e00-\u9fff]{1,40})(?=\s|$)")


def validate_preset_name(name: Any) -> tuple[str, str]:
    text = str(name or "").strip()
    if not text:
        return "", "预设名称不能为空"
    if not _PRESET_NAME_RE.match(text):
        return "", "预设名称仅支持 1-40 位中英文、数字、下划线或连字符"
    return text, ""


def extract_preset_tag(prompt: str) -> tuple[str, str]:
    text = str(prompt or "")
    match = _HASH_TAG_RE.search(text)
    if not match:
        return "", text.strip()
    name = match.group(1)
    before = text[:match.start()].rstrip()
    after = text[match.end():].lstrip()
    cleaned = f"{before} {after}".strip() if (before and after) else (before or after)
    return name, cleaned


def apply_preset_to_prompt(prompt: str, preset: dict[str, Any]) -> str:
    parts = []
    prefix = str((preset or {}).get("positive_prefix") or "").strip().strip(",， ")
    body = str(prompt or "").strip().strip(",， ")
    suffix = str((preset or {}).get("positive_suffix") or "").strip().strip(",， ")
    if prefix:
        parts.append(prefix)
    if body:
        parts.append(body)
    if suffix:
        parts.append(suffix)
    return ", ".join(parts)


class StylePresetStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def _read_all_locked(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            return {}
        if isinstance(data, dict):
            return {str(k): v for k, v in data.items() if isinstance(v, dict)}
        return {}

    def _write_all_locked(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def ensure_default_presets(self) -> int:
        """Seed starter presets once when presets.json does not exist yet."""
        with self._lock:
            if self.path.exists():
                return 0
            now = int(time.time())
            data: dict[str, dict[str, Any]] = {}
            for item in DEFAULT_STARTER_PRESETS:
                name = item["name"]
                data[name] = {
                    "name": name,
                    "description": item.get("description", ""),
                    "workflow": "",
                    "positive_prefix": item.get("positive_prefix", ""),
                    "positive_suffix": item.get("positive_suffix", ""),
                    "negative_extra": "",
                    "width": None,
                    "height": None,
                    "loras": [],
                    "params": {},
                    "updated_at": now,
                }
            self._write_all_locked(data)
            return len(data)

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._read_all_locked().values())
        items.sort(key=lambda x: str(x.get("name") or "").casefold())
        return items

    def get(self, name: str) -> dict[str, Any] | None:
        key = str(name or "").strip()
        if not key:
            return None
        with self._lock:
            data = self._read_all_locked()
            if key in data:
                return dict(data[key])
            low = key.casefold()
            for k, v in data.items():
                if k.casefold() == low:
                    return dict(v)
        return None

    def save(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        if not isinstance(payload, dict):
            return None, "预设数据格式无效"
        name, err = validate_preset_name(payload.get("name"))
        if err:
            return None, err

        def _opt_int(val):
            if val in (None, ""):
                return None
            if isinstance(val, bool):
                raise ValueError("尺寸必须是整数")
            iv = int(val)
            if not (64 <= iv <= 4096):
                raise ValueError("尺寸必须在 64..4096 之间")
            return iv - (iv % 8)

        try:
            width = _opt_int(payload.get("width"))
            height = _opt_int(payload.get("height"))
            if (width is None) != (height is None):
                return None, "宽度和高度必须同时设置或同时留空"
        except (TypeError, ValueError) as exc:
            return None, str(exc)

        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        loras = payload.get("loras") if isinstance(payload.get("loras"), list) else []
        entry = {
            "name": name,
            "description": str(payload.get("description") or "").strip()[:200],
            "workflow": str(payload.get("workflow") or "").strip()[:128],
            "positive_prefix": str(payload.get("positive_prefix") or "").strip()[:1000],
            "positive_suffix": str(payload.get("positive_suffix") or "").strip()[:1000],
            "negative_extra": str(payload.get("negative_extra") or "").strip()[:1000],
            "width": width,
            "height": height,
            "loras": loras[:8],
            "params": {k: params[k] for k in ("seed", "steps", "cfg", "sampler_name", "scheduler") if k in params and params[k] not in (None, "")},
            "updated_at": int(time.time()),
        }
        with self._lock:
            data = self._read_all_locked()
            data[name] = entry
            self._write_all_locked(data)
        return dict(entry), ""

    def delete(self, name: str) -> tuple[bool, str]:
        key = str(name or "").strip()
        if not key:
            return False, "请指定要删除的预设名称"
        with self._lock:
            data = self._read_all_locked()
            target = key if key in data else next((k for k in data if k.casefold() == key.casefold()), None)
            if target is None:
                return False, f"预设不存在：{key}"
            data.pop(target, None)
            self._write_all_locked(data)
        return True, f"已删除预设：{target}"
