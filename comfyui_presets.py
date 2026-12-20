# -*- coding: utf-8 -*-
"""Style Presets & shortcut templates for astrbot_plugin_comfyui (v4.1.1)."""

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
        "mode": "all",
        "positive_prefix": "cel shading, clean lineart, anime coloring, vibrant colors",
        "positive_suffix": "sharp focus, crisp lines",
    },
    {
        "name": "厚涂插画",
        "description": "立体光影与浓郁笔触质感",
        "mode": "all",
        "positive_prefix": "painterly, impasto, rich texture, detailed illustration",
        "positive_suffix": "dramatic lighting, depth of field",
    },
    {
        "name": "胶片质感",
        "description": "复古电影色调与自然颗粒感",
        "mode": "all",
        "positive_prefix": "cinematic lighting, film grain, analog aesthetic, warm tones",
        "positive_suffix": "soft bokeh, subtle vignette",
    },
    {
        "name": "水彩绘本",
        "description": "通透水彩晕染与柔和手绘氛围",
        "mode": "all",
        "positive_prefix": "watercolor medium, soft pastel colors, hand-drawn, paper texture",
        "positive_suffix": "delicate brushwork, gentle lighting",
    },
]

VALID_PRESET_MODES = ("all", "txt2img", "img2img")
_ALLOWED_PARAM_KEYS = ("seed", "steps", "cfg", "sampler_name", "scheduler")
_PRESET_NAME_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff]{1,40}$")
_HASH_TAG_RE = re.compile(r"(?:^|[\s,，])#([A-Za-z0-9_\-\u4e00-\u9fff]{1,40})(?=[\s,，]|$)")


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


def apply_preset_to_generation(
    prompt: str,
    preset: dict[str, Any],
    *,
    width: int | None = None,
    height: int | None = None,
    params: dict[str, Any] | None = None,
    loras: list[Any] | None = None,
) -> dict[str, Any]:
    """Unified preset application helper shared by WebUI and chat commands."""
    p = preset or {}
    merged_prompt = apply_preset_to_prompt(prompt, p)
    out_w, out_h = width, height
    if out_w is None and out_h is None and p.get("width") and p.get("height"):
        try:
            tw, th = int(p["width"]), int(p["height"])
            if 64 <= tw <= 4096 and 64 <= th <= 4096:
                out_w, out_h = tw, th
        except (TypeError, ValueError):
            pass

    preset_params = p.get("params") if isinstance(p.get("params"), dict) else {}
    merged_params = {
        k: v for k, v in preset_params.items()
        if k in _ALLOWED_PARAM_KEYS and v not in (None, "")
    }
    if isinstance(params, dict):
        for k, v in params.items():
            if k in _ALLOWED_PARAM_KEYS and v not in (None, ""):
                merged_params[k] = v

    preset_loras = list(p.get("loras")) if isinstance(p.get("loras"), list) else []
    merged_loras = list(loras) if isinstance(loras, list) and loras else preset_loras

    return {
        "prompt": merged_prompt,
        "negative_extra": str(p.get("negative_extra") or "").strip(),
        "workflow": str(p.get("workflow") or "").strip(),
        "mode": str(p.get("mode") or "all").strip().lower() if str(p.get("mode") or "all").strip().lower() in VALID_PRESET_MODES else "all",
        "denoise": p.get("denoise"),
        "width": out_w,
        "height": out_h,
        "params": merged_params,
        "loras": merged_loras,
    }


def _normalize_mode(val: Any) -> str:
    text = str(val or "all").strip().lower()
    return text if text in VALID_PRESET_MODES else "all"


def _normalize_denoise(val: Any) -> float | None:
    if val in (None, ""):
        return None
    if isinstance(val, bool):
        raise ValueError("重绘强度必须是 0..1 之间的数字")
    fv = float(val)
    if fv > 1.0 and fv <= 100.0:
        fv = fv / 100.0
    if not (0.0 <= fv <= 1.0):
        raise ValueError("重绘强度必须在 0..1（或 0..100%）之间")
    return round(fv, 4)


class StylePresetStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()

    def _read_all_raw_locked(self) -> tuple[dict[str, dict[str, Any]], bool]:
        """Return (presets_dict, is_corrupted)."""
        if not self.path.is_file():
            return {}, False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            return {}, True
        if isinstance(data, dict):
            return {str(k): v for k, v in data.items() if isinstance(v, dict)}, False
        return {}, True

    def _read_all_locked(self) -> dict[str, dict[str, Any]]:
        data, _ = self._read_all_raw_locked()
        return data

    def _write_all_locked(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _build_starter_dict(self) -> dict[str, dict[str, Any]]:
        now = int(time.time())
        data: dict[str, dict[str, Any]] = {}
        for item in DEFAULT_STARTER_PRESETS:
            name = item["name"]
            data[name] = {
                "name": name,
                "description": item.get("description", ""),
                "mode": _normalize_mode(item.get("mode", "all")),
                "denoise": None,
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
        return data

    def ensure_default_presets(self, *, force: bool = False) -> int:
        """Seed starter presets when file is missing, empty, corrupted, or force=True."""
        with self._lock:
            if force:
                existing = self._read_all_locked()
                starters = self._build_starter_dict()
                existing.update(starters)
                self._write_all_locked(existing)
                return len(starters)

            if self.path.exists():
                data, corrupted = self._read_all_raw_locked()
                if not corrupted:
                    return 0
                backup = self.path.with_name(f"{self.path.name}.corrupted.{int(time.time())}.bak")
                try:
                    os.replace(self.path, backup)
                except OSError:
                    pass
            starters = self._build_starter_dict()
            self._write_all_locked(starters)
            return len(starters)

    def list(self, *, mode: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._read_all_locked().values())
        if mode and mode in ("txt2img", "img2img"):
            items = [x for x in items if _normalize_mode(x.get("mode")) in ("all", mode)]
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

        with self._lock:
            data = self._read_all_locked()
            existing_key = name if name in data else None
            if existing_key is None:
                low = name.casefold()
                for k in data:
                    if k.casefold() == low:
                        existing_key = k
                        break
            existing = data.get(existing_key) if existing_key is not None else {}
            existing = existing if isinstance(existing, dict) else {}

            try:
                width = _opt_int(payload.get("width")) if "width" in payload else _opt_int(existing.get("width"))
                height = _opt_int(payload.get("height")) if "height" in payload else _opt_int(existing.get("height"))
                if (width is None) != (height is None):
                    return None, "宽度和高度必须同时设置或同时留空"
                denoise = _normalize_denoise(payload.get("denoise")) if "denoise" in payload else _normalize_denoise(existing.get("denoise"))
            except (TypeError, ValueError) as exc:
                return None, str(exc)

            def _keep_str(key: str, limit: int) -> str:
                if key in payload:
                    return str(payload.get(key) or "").strip()[:limit]
                return str(existing.get(key) or "").strip()[:limit]

            mode = _normalize_mode(payload.get("mode")) if "mode" in payload else _normalize_mode(existing.get("mode"))
            import math as _math
            raw_params = (payload.get("params") if isinstance(payload.get("params"), dict) else {}) if "params" in payload else (existing.get("params") if isinstance(existing.get("params"), dict) else {})
            clean_params: dict[str, Any] = {}
            for k in _ALLOWED_PARAM_KEYS:
                if k not in raw_params or raw_params[k] in (None, ""):
                    continue
                v = raw_params[k]
                if k == "seed":
                    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                        continue
                    clean_params[k] = v
                elif k == "steps":
                    if isinstance(v, bool) or not isinstance(v, int) or not (1 <= v <= 200):
                        continue
                    clean_params[k] = v
                elif k == "cfg":
                    if isinstance(v, bool) or not isinstance(v, (int, float)):
                        continue
                    fv = float(v)
                    if not _math.isfinite(fv) or not (0.0 <= fv <= 50.0):
                        continue
                    clean_params[k] = fv
                else:
                    if isinstance(v, str) and 1 <= len(v.strip()) <= 80:
                        clean_params[k] = v.strip()

            raw_loras = (payload.get("loras") if isinstance(payload.get("loras"), list) else []) if "loras" in payload else (existing.get("loras") if isinstance(existing.get("loras"), list) else [])
            clean_loras = [item for item in raw_loras if isinstance(item, dict) and str(item.get("name") or "").strip()][:8]

            entry = {
                "name": name,
                "description": _keep_str("description", 200),
                "mode": mode,
                "denoise": denoise,
                "workflow": _keep_str("workflow", 128),
                "positive_prefix": _keep_str("positive_prefix", 1000),
                "positive_suffix": _keep_str("positive_suffix", 1000),
                "negative_extra": _keep_str("negative_extra", 1000),
                "width": width,
                "height": height,
                "loras": clean_loras,
                "params": clean_params,
                "updated_at": int(time.time()),
            }
            if existing_key is not None and existing_key != name:
                data.pop(existing_key, None)
            data[name] = entry
            self._write_all_locked(data)
        return dict(entry), ""

    def import_many(self, items: list[dict[str, Any]], *, overwrite: bool = True) -> tuple[int, int, list[str]]:
        if not isinstance(items, list):
            return 0, 0, ["导入数据必须是预设数组"]
        imported = 0
        skipped = 0
        errors: list[str] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                errors.append(f"第 {idx + 1} 项不是对象")
                continue
            name, err = validate_preset_name(item.get("name"))
            if err:
                errors.append(f"第 {idx + 1} 项：{err}")
                continue
            if not overwrite and self.get(name) is not None:
                skipped += 1
                continue
            saved, save_err = self.save(item)
            if save_err or saved is None:
                errors.append(f"{name}：{save_err or '保存失败'}")
            else:
                imported += 1
        return imported, skipped, errors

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
