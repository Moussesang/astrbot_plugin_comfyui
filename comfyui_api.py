# -*- coding: utf-8 -*-
"""ComfyUI HTTP client, workflow graph helpers and generation API (v4.0.3).

This module keeps the legacy public surface (ComfyUI methods and their return
shapes) while adding graph-based workflow analysis, strict dimension/parameter
validation, preflight checks, targeted cancellation, remote API auth/TLS and
BOM-safe JSON handling.
"""

import asyncio
import hashlib
import json
import math
import os
import random
import re
import shutil
import tempfile
import time
import uuid
from collections import deque
from pathlib import Path
from urllib.parse import quote, urlencode

import aiohttp

from astrbot.api import logger

try:
    from .comfyui_graph import (
        WorkflowGraphAnalyzer,
        analyze_workflow as analyze_workflow_graph,
        is_link,
        _is_sampler_class,
    )
except ImportError:  # loaded as a top-level module (tests, scripts)
    from comfyui_graph import (
        WorkflowGraphAnalyzer,
        analyze_workflow as analyze_workflow_graph,
        is_link,
        _is_sampler_class,
    )

try:
    from .comfyui_ws import watch_prompt_via_ws
    from .comfyui_pool import BackendPool, parse_fallback_servers
except ImportError:
    from comfyui_ws import watch_prompt_via_ws
    from comfyui_pool import BackendPool, parse_fallback_servers


LORA_MANIFEST_SUFFIX = ".lora.json"
LORA_CONTEXT_CACHE_SECONDS = 60
LORA_FILE_EXTENSIONS = {
    ".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".pt2", ".pkl", ".sft",
}
LORA_CLEAR_DEFAULTS_TOKEN = "!clear_defaults"

# 每个工作流文件保留的备份份数上限（超出按修改时间删最旧）
WORKFLOW_BACKUP_KEEP = 20

MAX_PROMPT_LENGTH = 4000
RECENT_ERRORS_LIMIT = 30
KNOWN_PROMPT_IDS_LIMIT = 500
DEFAULT_MIN_SIDE = 64
DEFAULT_MAX_SIDE = 4096
DEFAULT_MULTIPLE = 8
DEFAULT_MAX_PIXELS = 8_388_608
ERROR_TEXT_LIMIT = 500

FALLBACK_SAMPLER_NAMES = (
    "euler", "euler_ancestral", "euler_ancestral_cfg_pp", "euler_cfg_pp", "heun", "heunpp2",
    "dpm_2", "dpm_2_ancestral", "lms", "dpm_fast", "dpm_adaptive", "dpmpp_2s_ancestral",
    "dpmpp_2s_ancestral_cfg_pp", "dpmpp_sde", "dpmpp_sde_gpu", "dpmpp_2m", "dpmpp_2m_cfg_pp",
    "dpmpp_2m_sde", "dpmpp_2m_sde_gpu", "dpmpp_3m_sde", "dpmpp_3m_sde_gpu", "ddpm", "lcm",
    "ddim", "uni_pc", "uni_pc_bh2", "gradient_estimation", "gradient_estimation_cfg_pp",
    "er_sde", "seeds_2", "seeds_3", "sa_solver", "sa_solver_pece", "ipndm", "ipndm_v",
    "deis", "ddim_cfg_pp", "ddpm_cfg_pp", "lcm_cfg_pp",
)
FALLBACK_SCHEDULERS = (
    "normal", "karras", "exponential", "sgm_uniform", "simple", "ddim_uniform", "beta",
    "linear_quadratic", "kl_optimal", "align_your_steps", "beta57", "constant", "laplace",
    "polyexponential", "pixart", "bong_tangent", "sgm_play", "cosine",
)

_BACKUP_NAME_PATTERNS = (
    re.compile(r"^(?P<stem>.+?)\.model-switch-\d{8}-\d{6}-\d{9}-[0-9a-f]{8}\.json$"),
    re.compile(r"^(?P<stem>.+?)\.(?P<stamp>\d{10})(?:-[0-9a-f]{8})?\.json$"),
)


def _workflow_backup_stem(name: str):
    """从备份文件名还原它所属的工作流文件名；不是备份文件则返回 None。"""
    for pattern in _BACKUP_NAME_PATTERNS:
        match = pattern.match(str(name or ""))
        if match:
            return match.group("stem")
    return None


def prune_workflow_backups(backup_dir, keep: int = WORKFLOW_BACKUP_KEEP, stem: str = None) -> list:
    """按工作流文件分组只保留最近 keep 份备份，返回被删除的文件名列表。"""
    directory = Path(backup_dir)
    if not directory.is_dir():
        return []
    try:
        keep = max(1, int(keep))
    except (TypeError, ValueError):
        keep = WORKFLOW_BACKUP_KEEP

    groups = {}
    for entry in directory.iterdir():
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        owner = _workflow_backup_stem(entry.name)
        if not owner:
            continue
        if stem and owner != stem:
            continue
        groups.setdefault(owner, []).append(entry)

    removed = []
    for files in groups.values():
        if len(files) <= keep:
            continue
        try:
            files.sort(key=lambda item: (item.stat().st_mtime_ns, item.name), reverse=True)
        except OSError as exc:
            logger.warning(f"[ComfyUI] 整理旧工作流备份失败: {exc}")
            continue
        for stale in files[keep:]:
            try:
                stale.unlink()
                removed.append(stale.name)
            except OSError as exc:
                logger.warning(f"[ComfyUI] 清理旧工作流备份失败 {stale.name}: {exc}")
    if removed:
        logger.info(f"[ComfyUI] 已清理 {len(removed)} 份过期工作流备份（每个工作流保留最近 {keep} 份）")
    return removed


def _normalize_server_address(server_address):
    server_address = (server_address or "").strip()
    if not server_address:
        return server_address
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", server_address):
        server_address = f"http://{server_address}"
    return server_address.rstrip("/")


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _link_src(value):
    return str(value[0]) if is_link(value) else None


def validate_dimensions(width, height, *, multiple=DEFAULT_MULTIPLE, max_side=DEFAULT_MAX_SIDE,
                        max_pixels=DEFAULT_MAX_PIXELS):
    """Validate and align generation dimensions.

    Both None -> (None, None).  Otherwise both must be ints (no bool), requested
    values within 64..max_side, then floor-aligned to a multiple (never below
    64 / multiple).  Raises ValueError with a Chinese message on any violation.
    """
    if width is None and height is None:
        return (None, None)
    if width is None or height is None:
        raise ValueError("宽度和高度需同时提供（或同时留空）")
    if isinstance(width, bool) or isinstance(height, bool) or not isinstance(width, int) or not isinstance(height, int):
        raise ValueError(f"宽高必须为整数：width={width!r}, height={height!r}")
    try:
        multiple = int(multiple)
    except (TypeError, ValueError):
        multiple = DEFAULT_MULTIPLE
    if multiple < 1:
        multiple = DEFAULT_MULTIPLE
    try:
        max_side = int(max_side)
    except (TypeError, ValueError):
        max_side = DEFAULT_MAX_SIDE
    if max_side < DEFAULT_MIN_SIDE:
        max_side = DEFAULT_MIN_SIDE
    try:
        max_pixels = int(max_pixels)
    except (TypeError, ValueError):
        max_pixels = DEFAULT_MAX_PIXELS
    if max_pixels < DEFAULT_MIN_SIDE * DEFAULT_MIN_SIDE:
        max_pixels = DEFAULT_MIN_SIDE * DEFAULT_MIN_SIDE
    if width < DEFAULT_MIN_SIDE or width > max_side or height < DEFAULT_MIN_SIDE or height > max_side:
        raise ValueError(f"宽高需在 {DEFAULT_MIN_SIDE}..{max_side} 范围内：{width}x{height}")
    floor = ((DEFAULT_MIN_SIDE + multiple - 1) // multiple) * multiple
    if floor < multiple:
        floor = multiple
    aligned_w = max(floor, (width // multiple) * multiple)
    aligned_h = max(floor, (height // multiple) * multiple)
    if aligned_w > max_side or aligned_h > max_side:
        raise ValueError(f"对齐后的宽高超出上限 {max_side}：{aligned_w}x{aligned_h}")
    if aligned_w * aligned_h > max_pixels:
        raise ValueError(f"尺寸 {aligned_w}x{aligned_h} 超出像素预算 {max_pixels}（总像素过大）")
    return aligned_w, aligned_h


def normalize_generation_params(params):
    """Validate generation params.  None/{} -> {}; invalid input raises ValueError."""
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise ValueError("生成参数格式无效：需要对象")
    if not params:
        return {}
    allowed = ("seed", "steps", "cfg", "sampler_name", "scheduler")
    unknown = sorted(str(k) for k in params.keys() if k not in allowed)
    if unknown:
        raise ValueError("不支持的生成参数: " + ", ".join(unknown))
    result = {}
    for key in allowed:
        if key not in params:
            continue
        value = params[key]
        if key == "seed":
            if value is None:
                continue
            if isinstance(value, str):
                text = value.strip()
                if text == "" or text.lower() == "random":
                    continue
                raise ValueError("seed 必须为 0..9223372036854775807 的整数，留空或 random 表示随机")
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError("seed 必须为 0..9223372036854775807 的整数，留空或 random 表示随机")
            if value < 0 or value > (2 ** 63 - 1):
                raise ValueError("seed 需在 0..9223372036854775807 范围内")
            result[key] = value
        elif key == "steps":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError("steps 必须为 1..200 的整数")
            if value < 1 or value > 200:
                raise ValueError("steps 需在 1..200 范围内")
            result[key] = value
        elif key == "cfg":
            if isinstance(value, bool) or not _is_number(value):
                raise ValueError("cfg 必须为 0..50 的有限数值")
            number = float(value)
            if not math.isfinite(number) or number < 0.0 or number > 50.0:
                raise ValueError("cfg 需为 0..50 的有限数值")
            result[key] = number
        else:
            if not isinstance(value, str):
                raise ValueError(f"{key} 必须为 1..80 个字符的字符串")
            text = value.strip()
            if not text or len(text) > 80:
                raise ValueError(f"{key} 必须为 1..80 个字符的字符串")
            result[key] = text
    return result


class ComfyUI:
    _TEXT_INPUT_KEYS = ("text", "opt_text", "string", "text_positive", "positive", "prompt", "wildcard_text")

    def __init__(self, config: dict, data_dir: Path = None) -> None:
        """Initialize the ComfyUI API client.

        Args:
            config: plugin config dict
            data_dir: persistent plugin data directory
        """
        self._config = config
        self.server_address = _normalize_server_address(config.get("server_address", "127.0.0.1:8188"))
        self.url = self.server_address

        sub_conf = config.get("sub_config", {}) or {}
        self.steps = sub_conf.get("steps", 20)
        self.neg_prompt = sub_conf.get("negative_prompt", "")
        self.width = sub_conf.get("width") or None
        self.height = sub_conf.get("height") or None

        self.max_side = DEFAULT_MAX_SIDE
        size_conf = config.get("image_size", {}) or {}
        if not isinstance(size_conf, dict):
            size_conf = {}
        try:
            self.max_pixels = int(size_conf.get("max_pixels", DEFAULT_MAX_PIXELS) or DEFAULT_MAX_PIXELS)
        except (TypeError, ValueError):
            self.max_pixels = DEFAULT_MAX_PIXELS
        if self.max_pixels < DEFAULT_MIN_SIDE * DEFAULT_MIN_SIDE:
            self.max_pixels = DEFAULT_MAX_PIXELS
        self.size_override_enabled = bool(size_conf.get("enabled", False))
        try:
            self.size_width = int(size_conf.get("width", 832) or 832)
        except (TypeError, ValueError):
            self.size_width = 832
        try:
            self.size_height = int(size_conf.get("height", 1216) or 1216)
        except (TypeError, ValueError):
            self.size_height = 1216
        if self.size_override_enabled:
            try:
                self.size_width, self.size_height = validate_dimensions(
                    self.size_width, self.size_height, multiple=DEFAULT_MULTIPLE,
                    max_side=self.max_side, max_pixels=self.max_pixels,
                )
            except ValueError as exc:
                logger.warning(f"[ComfyUI API] 配置的出图尺寸无效，已关闭尺寸覆盖: {exc}")
                self.size_override_enabled = False
                self.size_width = 832
                self.size_height = 1216
        else:
            self.size_width = max(DEFAULT_MIN_SIDE, (self.size_width // 8) * 8)
            self.size_height = max(DEFAULT_MIN_SIDE, (self.size_height // 8) * 8)
        if self.size_override_enabled:
            self.width, self.height = self.size_width, self.size_height
            logger.info(f"[ComfyUI API] size override enabled: {self.size_width}x{self.size_height}")

        wf_conf = config.get("workflow_settings", {}) or {}
        if not isinstance(wf_conf, dict):
            wf_conf = {}
        self.wf_filename = wf_conf.get("json_file", "workflow_api.json")
        self.input_id = str(wf_conf.get("input_node_id", "6"))
        self.neg_node_id = str(wf_conf.get("neg_node_id", "") or "")
        self.output_id = str(wf_conf.get("output_node_id", "9"))
        self.seed_id = None
        try:
            self.gen_timeout = max(30, int(wf_conf.get("timeout_seconds", 1800) or 1800))
        except (TypeError, ValueError):
            self.gen_timeout = 1800
        # Strict native img2img (default ON).  Missing/None values default to True.
        self.native_img2img_strict = self._coerce_native_img2img_strict(
            wf_conf.get("native_img2img_strict", True)
        )
        self.auto_free_vram_on_switch = bool(wf_conf.get("auto_free_vram_on_switch", False))

        llm_conf = config.get("llm_settings", {}) or {}
        if not isinstance(llm_conf, dict):
            llm_conf = {}
        lora_conf = llm_conf.get("lora_control", {}) or {}
        if not isinstance(lora_conf, dict):
            lora_conf = {}
        self.lora_control_enabled = bool(lora_conf.get("enabled", False))
        self.inject_lora_catalog = bool(lora_conf.get("inject_catalog_into_system_prompt", True))
        self.inject_selected_lora_hints = bool(lora_conf.get("inject_selected_prompt_hints", True))
        self.keep_workflow_defaults_when_selected = bool(
            lora_conf.get("keep_workflow_defaults_when_selected", True)
        )
        try:
            self.max_lora_count = max(1, int(lora_conf.get("max_lora_count", 4) or 4))
        except (TypeError, ValueError):
            self.max_lora_count = 4

        # schema 用 int 百分比（如 50 表示 0.5），兼容直接传小数
        def _to_ratio(value, default):
            try:
                value = float(value)
            except (TypeError, ValueError):
                return default
            if value > 4.0:
                value = value / 100.0
            return value

        self.lora_strength_min = _to_ratio(lora_conf.get("lora_strength_min"), 0.0)
        self.lora_strength_max = _to_ratio(lora_conf.get("lora_strength_max"), 1.5)
        if self.lora_strength_max < self.lora_strength_min:
            self.lora_strength_min, self.lora_strength_max = self.lora_strength_max, self.lora_strength_min
        self.lora_scan_roots = self._parse_lora_scan_roots(lora_conf.get("scan_directories", ""))
        try:
            self.max_trigger_options_per_lora = max(
                1, int(lora_conf.get("max_trigger_options_per_lora", 3) or 3)
            )
            self.trigger_option_preview_length = max(
                24, int(lora_conf.get("trigger_option_preview_length", 80) or 80)
            )
        except (TypeError, ValueError):
            self.max_trigger_options_per_lora = 3
            self.trigger_option_preview_length = 80

        if data_dir is not None:
            self.data_dir = Path(data_dir)
        else:
            self.data_dir = Path(os.path.dirname(os.path.abspath(__file__)))
            logger.warning("[ComfyUI API] data_dir missing, fallback to plugin dir")

        self.workflow_dir = self.data_dir / "workflow"
        self.workflow_path = self.workflow_dir / self.wf_filename
        try:
            self.workflow_backup_keep = max(1, int(wf_conf.get("max_backups", WORKFLOW_BACKUP_KEEP) or WORKFLOW_BACKUP_KEEP))
        except (TypeError, ValueError):
            self.workflow_backup_keep = WORKFLOW_BACKUP_KEEP

        tag_conf = config.get("tag_reverse", {}) or {}
        if not isinstance(tag_conf, dict):
            tag_conf = {}
        self.tag_reverse_workflow = str(tag_conf.get("workflow_file") or "wd_reverse_api.json").strip()
        self.tag_reverse_enable_api_query = bool(tag_conf.get("enable_api_query", False))
        self.tag_reverse_default_denoise = tag_conf.get("img2img_denoise", 55)
        try:
            self.tag_reverse_default_denoise = float(self.tag_reverse_default_denoise)
        except (TypeError, ValueError):
            self.tag_reverse_default_denoise = 55.0
        if self.tag_reverse_default_denoise > 1.0:
            self.tag_reverse_default_denoise = self.tag_reverse_default_denoise / 100.0
        self.tag_reverse_default_denoise = min(1.0, max(0.0, self.tag_reverse_default_denoise))
        try:
            self.tag_reverse_timeout = max(30, int(tag_conf.get("timeout_seconds", 600) or 600))
        except (TypeError, ValueError):
            self.tag_reverse_timeout = 600

        # remote API config (headers are never logged / echoed)
        remote_conf = config.get("remote_api", {}) or {}
        if not isinstance(remote_conf, dict):
            remote_conf = {}
        self.remote_api_key = str(remote_conf.get("api_key") or "").strip()
        self.remote_header_name = str(remote_conf.get("header_name") or "Authorization").strip() or "Authorization"
        prefix = remote_conf.get("api_key_prefix", None)
        self.remote_api_key_prefix = "Bearer " if prefix is None else str(prefix)
        self.remote_extra_headers = self._parse_extra_headers(remote_conf.get("extra_headers", ""))
        self.remote_verify_ssl = bool(remote_conf.get("verify_ssl", True))
        try:
            self.remote_request_timeout = max(1, int(remote_conf.get("request_timeout_seconds", 30) or 30))
        except (TypeError, ValueError):
            self.remote_request_timeout = 30

        self._recent_errors = deque(maxlen=RECENT_ERRORS_LIMIT)
        self._known_prompt_ids = deque(maxlen=KNOWN_PROMPT_IDS_LIMIT)

        self._lora_context_cache = None
        self._lora_context_cache_key = None
        self._lora_context_cache_at = 0.0
        self._lora_scan_cache = None
        self._lora_scan_cache_key = None
        self._lora_scan_cache_at = 0.0
        self._latent_class_cache = {}
        self.fallback_servers = parse_fallback_servers(remote_conf.get("fallback_servers", ""))
        self._backend_pool = BackendPool(self.url, self.fallback_servers)
        self._shared_session = None
        self._shared_session_sig = None

        logger.info(
            f"[ComfyUI API] loaded | workflow_dir: {self.workflow_dir} | workflow: {self.wf_filename}"
            f" | remote_headers: {', '.join(sorted(self._remote_headers().keys())) or 'none'}"
            f" | remote_api_key: {'configured' if self.remote_api_key else 'unset'}"
        )
        if self.lora_scan_roots:
            logger.info(
                "[ComfyUI API] LoRA scan roots: %s",
                ", ".join(str(path) for path in self.lora_scan_roots),
            )

    # ------------------------------------------------------------------
    # remote API / session helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_extra_headers(value):
        headers = {}
        items = []
        if isinstance(value, dict):
            items = list(value.items())
        else:
            for line in str(value or "").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if ":" not in line:
                    continue
                name, val = line.split(":", 1)
                items.append((name, val))
        for name, val in items:
            name = str(name).strip()
            val = str(val).strip()
            if not name:
                continue
            if any(ch in name for ch in "\r\n") or any(ch in val for ch in "\r\n"):
                continue
            headers[name] = val
        return headers

    def _remote_headers(self):
        headers = {}
        key = getattr(self, "remote_api_key", "") or ""
        if key:
            headers[getattr(self, "remote_header_name", "Authorization") or "Authorization"] = (
                f"{getattr(self, 'remote_api_key_prefix', 'Bearer ')}{key}"
            )
        extra = getattr(self, "remote_extra_headers", None) or {}
        if isinstance(extra, dict):
            headers.update(extra)
        return headers

    def _redact(self, text):
        out = str(text or "")
        secrets = []
        key = getattr(self, "remote_api_key", "") or ""
        if key:
            secrets.append(key)
        extra = getattr(self, "remote_extra_headers", None) or {}
        if isinstance(extra, dict):
            for val in extra.values():
                if isinstance(val, str) and val:
                    secrets.append(val)
        for secret in sorted(set(secrets), key=len, reverse=True):
            if secret and len(secret) >= 3:
                out = out.replace(secret, "***")
        out = re.sub(r"(?i)(authorization\s*[:=]\s*)[^\s,;]+", r"\1***", out)
        out = re.sub(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{4,}", r"\1 ***", out)
        return out

    def _record_error(self, message):
        text = self._redact(str(message or ""))[:ERROR_TEXT_LIMIT]
        try:
            buf = getattr(self, "_recent_errors", None)
            if buf is None:
                buf = deque(maxlen=RECENT_ERRORS_LIMIT)
                self._recent_errors = buf
            buf.append({"ts": time.time(), "message": text})
        except Exception:
            pass
        try:
            logger.warning(f"[ComfyUI] {text}")
        except Exception:
            pass
        return text

    class _SessionBorrow:
        def __init__(self, owner, timeout_total=None):
            self._owner = owner
            self._timeout_total = timeout_total
            self._session = None

        async def __aenter__(self):
            self._session = self._owner._get_shared_session()
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        def _inject_timeout(self, kwargs):
            if "timeout" not in kwargs and self._timeout_total:
                try:
                    kwargs["timeout"] = aiohttp.ClientTimeout(total=float(self._timeout_total))
                except Exception:
                    pass
            return kwargs

        def get(self, url, **kwargs):
            return self._session.get(url, **self._inject_timeout(kwargs))

        def post(self, url, **kwargs):
            return self._session.post(url, **self._inject_timeout(kwargs))

        def request(self, method, url, **kwargs):
            return self._session.request(method, url, **self._inject_timeout(kwargs))

        def ws_connect(self, url, **kwargs):
            return self._session.ws_connect(url, **kwargs)

        def __getattr__(self, name):
            return getattr(self._session, name)

    def _get_shared_session(self):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        try:
            headers = self._remote_headers()
        except Exception:
            headers = {}
        verify_ssl = bool(getattr(self, "remote_verify_ssl", True))
        sig = (id(loop), verify_ssl, tuple(sorted(headers.items())))
        sess = getattr(self, "_shared_session", None)
        if sess is not None and not getattr(sess, "closed", False) and getattr(self, "_shared_session_sig", None) == sig:
            return sess
        kwargs = {"headers": headers}
        try:
            if not verify_ssl:
                kwargs["connector"] = aiohttp.TCPConnector(ssl=False)
        except Exception:
            pass
        sess = aiohttp.ClientSession(**kwargs)
        self._shared_session = sess
        self._shared_session_sig = sig
        return sess

    async def close(self):
        sess = getattr(self, "_shared_session", None)
        self._shared_session = None
        self._shared_session_sig = None
        if sess is not None and not getattr(sess, "closed", False):
            try:
                await sess.close()
            except Exception as exc:
                logger.debug(f"[ComfyUI] 关闭共享 HTTP 会话失败: {exc}")

    def _new_client_session(self, timeout_total=None):
        total = timeout_total if timeout_total is not None else getattr(self, "remote_request_timeout", 30)
        return self._SessionBorrow(self, timeout_total=total)

    async def _active_url(self, session=None) -> str:
        pool = getattr(self, "_backend_pool", None)
        if pool is None or not getattr(pool, "has_fallbacks", False):
            return self.url
        try:
            if session is not None:
                return await pool.select_best(session)
            async with self._new_client_session(timeout_total=5) as sess:
                return await pool.select_best(sess)
        except Exception:
            return self.url

    async def free_vram(self, unload_models: bool = True, free_memory: bool = True):
        payload = {"unload_models": bool(unload_models), "free_memory": bool(free_memory)}
        try:
            async with self._new_client_session(timeout_total=15) as session:
                base_url = await self._active_url(session)
                async with session.post(f"{base_url}/free", json=payload) as resp:
                    status = getattr(resp, "status", 0)
                    await self._drain_response(resp)
                    if status == 200:
                        logger.info(f"[ComfyUI] 已请求释放显存 ({base_url}/free)")
                        return True, "已向 ComfyUI 发送显存释放请求"
                    return False, f"释放显存失败: HTTP {status}"
        except Exception as exc:
            return False, self._record_error(f"释放显存失败: {type(exc).__name__}: {exc}")

    @staticmethod
    async def _drain_response(resp):
        for name in ("read", "text"):
            fn = getattr(resp, name, None)
            if fn is None:
                continue
            try:
                await fn()
                return
            except Exception:
                continue

    @staticmethod
    async def _read_response_body(resp):
        text = ""
        fn = getattr(resp, "text", None)
        if fn is not None:
            try:
                got = await fn()
                if isinstance(got, str):
                    text = got
                elif isinstance(got, (bytes, bytearray)):
                    text = bytes(got).decode("utf-8", "ignore")
            except Exception:
                text = ""
        data = None
        if text:
            try:
                data = json.loads(text)
            except Exception:
                data = None
        if data is None:
            jf = getattr(resp, "json", None)
            if jf is not None:
                try:
                    data = await jf()
                except Exception:
                    data = None
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                pass
        return text, data

    def _auth_header_names(self):
        try:
            return sorted(self._remote_headers().keys())
        except Exception:
            return []

    def _remember_prompt_id(self, prompt_id):
        if not prompt_id:
            return
        try:
            dq = getattr(self, "_known_prompt_ids", None)
            if dq is None:
                dq = deque(maxlen=KNOWN_PROMPT_IDS_LIMIT)
                self._known_prompt_ids = dq
            dq.append(str(prompt_id))
        except Exception:
            pass

    def _is_own_prompt_id(self, prompt_id):
        try:
            return str(prompt_id) in (getattr(self, "_known_prompt_ids", None) or ())
        except Exception:
            return False

    def reload_config(self, filename: str, input_id: str = None, output_id: str = None, neg_node_id: str = None):
        """Hot-switch workflow without restarting the plugin."""
        self.wf_filename = filename
        self.workflow_path = self.workflow_dir / filename
        self._clear_lora_caches()

        if input_id:
            self.input_id = str(input_id)
        if output_id:
            self.output_id = str(output_id)
        if neg_node_id:
            self.neg_node_id = str(neg_node_id)

        exists = self.workflow_path.exists()
        status = "exists" if exists else "missing"

        logger.info(
            f"[ComfyUI] switch workflow -> {filename} [{status}] | "
            f"Input:{self.input_id} | Neg:{self.neg_node_id} | Output:{self.output_id or 'auto'}"
        )
        return exists, (
            f"已切换至 {filename}，文件状态：{status}\n"
            f"当前节点设置: Positive={self.input_id}, Negative={self.neg_node_id}, Output={self.output_id or '自动'}"
        )

    # 同一批模型的不同叫法：过滤候选时互相放行。
    _FAMILY_SIBLINGS = {"anime": ("anima",), "anima": ("anime",)}
    _ANIME_MARKERS = re.compile(
        r"noobai|illustrious|pony|novelai|waifu|anime|(?<![a-z])ani[\s_.-]*[0-9]"
        r"|(?<![a-z])anything(?![a-z])|abyssorange|(?<![a-z])meinamix|(?<![a-z])toonyou"
        r"|counterfeit|bluepencil|(?<![a-z])aam(?![a-z])|orange[\s_.-]*mix"
    )
    _KREA2_MARKERS = re.compile(r"krea[\s_.-]*2")
    _BRAND_MARKERS = (
        ("flux", re.compile(r"(?<![a-z])flux(?:[\s_.-]*1)?(?![a-z])")),
        ("sd15", re.compile(r"(?<![a-z])sd[\s_.-]*1(?:[\s_.-]*5)?(?![0-9a-z])|v1-[0-9]-pruned")),
        ("sdxl", re.compile(r"(?<![a-z])sd[\s_.-]*xl(?![a-z])|(?<![a-z])xl(?![a-z])|juggernaut")),
        ("hidream", re.compile(r"hi[\s_.-]*dream")),
        ("hunyuandit", re.compile(r"hunyuan")),
        ("kolors", re.compile(r"kolors")),
        ("lumina", re.compile(r"lumina")),
        ("chroma", re.compile(r"chroma")),
        ("qwen-image", re.compile(r"qwen")),
        ("wan", re.compile(r"(?<![a-z])wan[\s_.-]*2(?:[\s_.-]*2)?(?![0-9])")),
        ("seedream", re.compile(r"seedream|seedvr")),
    )

    @staticmethod
    def _model_top_dir(value: str) -> str:
        parts = [part for part in str(value or "").replace("\\", "/").split("/") if part]
        return parts[0].casefold() if len(parts) > 1 else ""

    @staticmethod
    def _model_family(value: str) -> str:
        text = str(value or "").replace("\\", "/").casefold()
        if "anima" in text:
            return "anima"
        has_anime = bool(ComfyUI._ANIME_MARKERS.search(text))
        has_krea2 = bool(ComfyUI._KREA2_MARKERS.search(text))
        if has_anime and has_krea2:
            if not text.endswith(".json"):
                return "krea2"
            anime_at = ComfyUI._ANIME_MARKERS.search(text)
            krea_at = ComfyUI._KREA2_MARKERS.search(text)
            if anime_at and krea_at:
                return "krea2" if krea_at.start() < anime_at.start() else "anime"
            return "anime"
        if has_anime:
            return "anime"
        if has_krea2:
            return "krea2"
        if "moss" in text:
            return "moss"
        if re.search(r"z[\s_-]*image|zimage", text):
            return "z-image"
        for brand, pattern in ComfyUI._BRAND_MARKERS:
            if pattern.search(text):
                return brand
        if re.search(r"real\s*skin|realistic|real\s*photo|photoreal", text):
            return "realism"
        return "unknown"

    @staticmethod
    def _model_loader_spec(node: dict):
        class_type = str(node.get("class_type", ""))
        if class_type in ("UNETLoader", "UNETLoaderGGUF"):
            return "unet_name", "UNet"
        if class_type in ("CheckpointLoaderSimple", "CheckpointLoader"):
            return "ckpt_name", "Checkpoint"
        return None

    @classmethod
    def _extract_generation_models(cls, workflow: dict) -> list:
        """从即将提交的 prompt workflow 提取标准 Checkpoint/UNet 加载器值。"""
        models = []
        for node_id, node in (workflow or {}).items():
            if not isinstance(node, dict):
                continue
            spec = cls._model_loader_spec(node)
            if not spec:
                continue
            input_key, model_type = spec
            inputs = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
            name = inputs.get(input_key)
            if isinstance(name, str) and name.strip():
                models.append({"node_id": str(node_id), "type": model_type, "name": name.strip()})
        return models

    async def get_model_switch_context(self, workflow_file: str = None) -> dict:
        """读取指定（缺省为当前）workflow 的加载器及 ComfyUI 公开的可选模型。"""
        try:
            workflow = self._load_workflow(workflow_file)
        except Exception as exc:
            return {"error": f"读取工作流失败：{exc}", "loaders": []}
        raw_loaders = []
        for node_id, node in workflow.items():
            if not isinstance(node, dict):
                continue
            spec = self._model_loader_spec(node)
            if not spec:
                continue
            input_key, model_type = spec
            inputs = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
            current = str(inputs.get(input_key, "") or "")
            family = self._model_family(self._workflow_label(workflow_file))
            meta = node.get("_meta") if isinstance(node.get("_meta"), dict) else {}
            raw_loaders.append({
                "node_id": str(node_id), "class_type": node.get("class_type"),
                "title": str(meta.get("title") or f"{model_type}加载器"),
                "model_type": model_type, "input_key": input_key,
                "current": current, "family": family or "unknown",
            })

        def _sort_key(item):
            value = item["node_id"]
            return (0, int(value)) if value.isdigit() else (1, value)

        raw_loaders.sort(key=_sort_key)
        if not raw_loaders:
            return {"error": "当前工作流没有受支持的 UNet/Checkpoint 加载器节点", "loaders": []}

        try:
            session_cm = self._new_client_session(timeout_total=20)
        except Exception as exc:
            for loader in raw_loaders:
                loader["error"] = f"读取模型列表失败：{exc}"
                loader["options"] = []
            return {"workflow": self._workflow_label(workflow_file), "loaders": raw_loaders}
        async with session_cm as session:
            base_url = await self._active_url(session)
            for loader in raw_loaders:
                url = f"{base_url}/object_info/{quote(str(loader['class_type']))}"
                try:
                    async with session.get(url) as response:
                        if getattr(response, "status", 0) != 200:
                            loader["error"] = f"ComfyUI 返回 HTTP {getattr(response, 'status', '?')}"
                            loader["options"] = []
                            continue
                        _, info = await self._read_response_body(response)
                    choices = self._object_info_choices(info, loader["class_type"], loader["input_key"])
                    options = list(choices)
                    current = loader["current"]
                    if current and current not in options:
                        options.insert(0, current)
                    family = loader["family"]
                    if family == "unknown":
                        accepted = None
                        filtered = list(options)
                        current_dir = self._model_top_dir(current)
                        if current_dir:
                            filtered.sort(key=lambda name: 0 if self._model_top_dir(name) == current_dir else 1)
                    else:
                        accepted = {family} | set(self._FAMILY_SIBLINGS.get(family, ()))
                        filtered = [name for name in options if self._model_family(name) in accepted]
                        if current and current not in filtered and self._model_family(current) == "unknown":
                            filtered.insert(0, current)
                    loader["options"] = filtered
                    loader["all_options_count"] = len(options)
                    loader["filtered"] = family != "unknown"
                    loader["family_group"] = sorted(accepted) if accepted else []
                    loader["unknown_count"] = sum(1 for name in options if self._model_family(name) == "unknown")
                    loader["excluded_count"] = len(options) - len(filtered)
                    loader["remote_choices"] = choices
                except Exception as exc:
                    loader["error"] = f"读取模型列表失败：{exc}"
                    loader["options"] = []
        return {"workflow": self._workflow_label(workflow_file), "loaders": raw_loaders}

    @staticmethod
    def _object_info_choices(data, class_type, field_key):
        info = data.get(class_type, data) if isinstance(data, dict) else {}
        if not isinstance(info, dict):
            info = {}
        inputs = info.get("input", {}) if isinstance(info.get("input"), dict) else {}
        fields = {}
        for section in ("required", "optional"):
            value = inputs.get(section, {}) if isinstance(inputs, dict) else {}
            if isinstance(value, dict):
                fields.update(value)
        field_value = fields.get(field_key)
        choices = field_value[0] if isinstance(field_value, (list, tuple)) and field_value else []
        if isinstance(choices, (list, tuple)):
            return [str(value) for value in choices if isinstance(value, str)]
        return []

    @classmethod
    def _apply_model_override(cls, workflow: dict, override: dict) -> None:
        """把「仅本次生成」的模型选择写进提交用的工作流副本，不改磁盘文件。"""
        node_id = str((override or {}).get("node_id") or "")
        model_name = str((override or {}).get("model_name") or "")
        node = (workflow or {}).get(node_id)
        if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
            raise ValueError(f"加载器节点 {node_id} 结构已变化，请重新选择模型")
        spec = cls._model_loader_spec(node)
        if not spec:
            raise ValueError(f"节点 {node_id} 不是受支持的 Checkpoint/UNet 加载器")
        node["inputs"][spec[0]] = model_name

    async def resolve_model_override(self, workflow_file: str = None, node_id: str = "", model_name: str = ""):
        """校验「仅本次生成」的模型选择，返回 (override, error)；都为空表示不覆盖。"""
        node_id = str(node_id or "").strip()
        model_name = str(model_name or "").strip()
        if not node_id and not model_name:
            return None, None
        if not node_id or not model_name:
            return None, "模型选择不完整：需要同时指定加载器节点与模型名"
        context = await self.get_model_switch_context(workflow_file)
        loader = next(
            (item for item in context.get("loaders", []) if item["node_id"] == node_id), None
        )
        if not loader:
            label = self._workflow_label(workflow_file)
            return None, f"工作流 {label} 里没有加载器节点 {node_id}"
        if model_name not in loader.get("options", []):
            return None, f"{model_name} 不在该加载器的兼容候选里；请重新选择"
        return {"node_id": node_id, "model_name": model_name, "input_key": loader["input_key"]}, None

    async def set_workflow_model(self, loader_node_id: str, model_name: str) -> tuple[bool, str]:
        """校验 ComfyUI 现有模型选项后，备份并更新当前 workflow 的单个加载器。"""
        context = await self.get_model_switch_context()
        loader = next((item for item in context.get("loaders", []) if item["node_id"] == str(loader_node_id)), None)
        if not loader:
            return False, "找不到指定的模型加载器节点"
        if model_name not in loader.get("options", []):
            return False, "该模型不在当前工作流的兼容候选列表中；请重新查看 /comfy_model list"
        temporary = None
        backup = None
        backed_up = False
        try:
            workflow_root = self.workflow_dir.resolve(strict=True)
            workflow_path = self.workflow_path.resolve(strict=True)
            if not workflow_path.is_relative_to(workflow_root) or workflow_path.suffix.casefold() != ".json":
                return False, "当前工作流路径不在工作流目录内，已阻止写入"
            workflow = self._load_workflow()
            node = workflow.get(str(loader_node_id))
            if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
                return False, "加载器节点结构已变化；请重新查看模型列表"
            node["inputs"][loader["input_key"]] = model_name
            backup_dir = workflow_root / "workflow_backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 1_000_000_000:09d}"
            backup = backup_dir / f"{workflow_path.stem}.model-switch-{stamp}-{uuid.uuid4().hex[:8]}.json"
            shutil.copy2(workflow_path, backup)
            backed_up = True
            prune_workflow_backups(
                backup_dir,
                getattr(self, "workflow_backup_keep", WORKFLOW_BACKUP_KEEP),
                stem=workflow_path.stem,
            )
            temporary = workflow_path.with_name(f".{workflow_path.name}.{uuid.uuid4().hex}.tmp")
            with open(temporary, "w", encoding="utf-8") as stream:
                json.dump(workflow, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            os.replace(temporary, workflow_path)
            backed_up = False
            self._clear_lora_caches()
            return True, f"已切换 {loader['model_type']} 节点 {loader['node_id']} 为 {model_name}；原工作流备份：{backup.name}"
        except Exception as exc:
            if backed_up and backup is not None:
                try:
                    shutil.copy2(backup, self.workflow_path)
                except Exception as rollback_exc:
                    logger.warning(f"[ComfyUI] 模型切换失败且回滚备份失败: {rollback_exc}")
            return False, f"保存模型选择失败：{exc}"
        finally:
            if temporary is not None and temporary.exists():
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # LoRA catalog / manifest / selection helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_lora_scan_roots(value) -> list:
        if isinstance(value, (list, tuple, set)):
            raw_items = list(value)
        else:
            raw_items = re.split(r"[\r\n]+", str(value or ""))

        roots = []
        seen = set()
        for raw in raw_items:
            path_text = str(raw or "").strip().strip('"').strip("'")
            if not path_text:
                continue
            path = Path(path_text).expanduser()
            try:
                path = path.resolve()
            except Exception:
                path = Path(os.path.abspath(str(path)))
            key = os.path.normcase(str(path))
            if key in seen:
                continue
            seen.add(key)
            roots.append(path)
        return roots

    def _clear_lora_caches(self):
        self._lora_context_cache = None
        self._lora_context_cache_key = None
        self._lora_context_cache_at = 0.0
        self._lora_scan_cache = None
        self._lora_scan_cache_key = None
        self._lora_scan_cache_at = 0.0

    @staticmethod
    def _normalize_lora_key(value) -> str:
        if value is None:
            return ""
        return re.sub(r"\s+", "", str(value).replace("\\", "/")).casefold()

    @staticmethod
    def _coerce_lora_strength(value, default: float = 1.0) -> float:
        try:
            if value in ("", None):
                return float(default)
            return float(value)
        except (TypeError, ValueError):
            return float(default)

    def _clamp_lora_strength(self, value, raw_name: str, kind: str = "strength") -> float:
        low = float(self.lora_strength_min)
        high = float(self.lora_strength_max)
        if high < low:
            low, high = high, low
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = low
        clamped = min(max(number, low), high)
        if clamped != number:
            logger.warning(
                f"[ComfyUI] LoRA {kind}强度 {number} 超出配置区间 [{low}, {high}]，已钳制: {raw_name}"
            )
        return clamped

    @staticmethod
    def _format_lora_strength(value: float) -> str:
        number = round(float(value), 4)
        text = f"{number:.4f}".rstrip("0").rstrip(".")
        return text or "0"

    @staticmethod
    def _normalize_prompt_token(value) -> str:
        if value is None:
            return ""
        return re.sub(r"\s+", " ", str(value).strip()).casefold()

    @staticmethod
    def _read_json_file(path: Path):
        """Read a JSON file, tolerating a UTF-8 BOM (utf-8-sig first)."""
        last_error = None
        for encoding in ("utf-8-sig", "utf-8"):
            try:
                with open(path, "r", encoding=encoding) as f:
                    return json.load(f)
            except (UnicodeError, json.JSONDecodeError) as exc:
                last_error = exc
                continue
            except ValueError as exc:
                last_error = exc
                continue
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                if last_error is not None:
                    raise last_error
                raise

    @staticmethod
    def _trim_preview_text(value: str, max_length: int) -> str:
        text = re.sub(r"\s+", " ", str(value or "").strip()).strip(",; ")
        if len(text) <= max_length:
            return text
        return text[: max(0, max_length - 1)].rstrip() + "…"

    @staticmethod
    def _extract_quoted_segments(value: str) -> list:
        text = str(value or "")
        segments = []
        for pattern in (r"“([^”]+)”", r'"([^"]+)"', r"'([^']+)'"):
            segments.extend(match.strip() for match in re.findall(pattern, text) if match.strip())
        return segments

    def _split_trigger_options(self, value) -> list:
        text = re.sub(r"\s+", " ", str(value or "").strip()).strip(",; ")
        if not text:
            return []
        quoted_segments = self._extract_quoted_segments(text)
        if quoted_segments:
            return quoted_segments
        return [text]

    def _expand_prompt_hint_tokens(self, values) -> list:
        expanded = []
        seen = set()
        for raw in values or []:
            pieces = re.split(r"[,;\n，；]+", str(raw or ""))
            if len(pieces) <= 1:
                pieces = [str(raw or "")]
            for piece in pieces:
                text = re.sub(r"\s+", " ", str(piece or "").strip()).strip(",; ")
                normalized = self._normalize_prompt_token(text)
                if not text or not normalized or normalized in seen:
                    continue
                seen.add(normalized)
                expanded.append(text)
        return expanded

    def _iter_lora_lookup_keys(self, entry: dict):
        if not isinstance(entry, dict):
            return
        raw_values = [
            entry.get("display_name"),
            entry.get("name"),
            entry.get("workflow_name"),
            entry.get("loader_name"),
            entry.get("model_name"),
        ] + list(entry.get("aliases", []) or [])

        seen = set()
        for raw in raw_values:
            text = str(raw or "").strip()
            if not text:
                continue
            variants = {text, text.replace("\\", "/")}
            try:
                path_like = Path(text.replace("\\", "/"))
                variants.add(path_like.name)
                variants.add(path_like.stem)
            except Exception:
                pass
            for variant in variants:
                normalized = self._normalize_lora_key(variant)
                if not normalized or normalized in seen:
                    continue
                seen.add(normalized)
                yield normalized

    def _build_lora_lookup(self, catalog: dict) -> dict:
        lookup = {}
        for key, entry in catalog.items():
            for normalized in self._iter_lora_lookup_keys(entry):
                lookup.setdefault(normalized, key)
        return lookup

    @staticmethod
    def _build_lora_entry(
        display_name: str,
        *,
        workflow_name: str = "",
        loader_name: str = "",
        default_strength=None,
        default_clip_strength=None,
        default_active: bool = False,
    ) -> dict:
        return {
            "name": display_name,
            "display_name": display_name,
            "workflow_name": workflow_name or "",
            "loader_name": loader_name or "",
            "default_strength": default_strength,
            "default_clip_strength": default_clip_strength,
            "default_active": bool(default_active),
            "aliases": [],
            "description": "",
            "trigger_words": [],
            "prompt_hints": [],
            "trigger_options": [],
            "source_nodes": [],
            "model_name": "",
            "base_model": "",
            "tags": [],
            "is_style_lora": False,
        }

    def _merge_lora_entry(self, base: dict, incoming: dict):
        if not base.get("display_name") and incoming.get("display_name"):
            base["display_name"] = incoming["display_name"]
            base["name"] = incoming["display_name"]
        if incoming.get("workflow_name") and not base.get("workflow_name"):
            base["workflow_name"] = incoming["workflow_name"]
        if incoming.get("loader_name") and not base.get("loader_name"):
            base["loader_name"] = incoming["loader_name"]
        if incoming.get("default_active"):
            base["default_active"] = True
        if incoming.get("default_strength") not in (None, ""):
            base["default_strength"] = self._coerce_lora_strength(
                incoming.get("default_strength"), base.get("default_strength", 1.0)
            )
        if incoming.get("default_clip_strength") not in (None, ""):
            base["default_clip_strength"] = self._coerce_lora_strength(
                incoming.get("default_clip_strength"), base.get("default_clip_strength", 1.0)
            )
        for field in ("aliases", "trigger_words", "prompt_hints", "trigger_options", "source_nodes", "tags"):
            merged = [
                str(item).strip()
                for item in list(base.get(field, []) or []) + list(incoming.get(field, []) or [])
                if str(item).strip()
            ]
            base[field] = list(dict.fromkeys(merged))
        if incoming.get("description") and not base.get("description"):
            base["description"] = str(incoming["description"]).strip()
        if incoming.get("model_name") and not base.get("model_name"):
            base["model_name"] = str(incoming["model_name"]).strip()
        if incoming.get("base_model") and not base.get("base_model"):
            base["base_model"] = str(incoming["base_model"]).strip()
        if incoming.get("is_style_lora"):
            base["is_style_lora"] = True
        return base

    def _get_lora_manifest_path(self, workflow_file: str = None) -> Path:
        path = self._resolve_workflow_path(workflow_file)
        return path.parent / f"{path.stem}{LORA_MANIFEST_SUFFIX}"

    def _find_lora_loader_nodes(self, workflow: dict):
        nodes = []
        if not isinstance(workflow, dict):
            return nodes
        for node_id, node_data in workflow.items():
            if not isinstance(node_data, dict):
                continue
            inputs = node_data.get("inputs", {})
            if not isinstance(inputs, dict):
                continue
            loras = inputs.get("loras")
            if not isinstance(loras, dict):
                continue
            entries = loras.get("__value__")
            if not isinstance(entries, list):
                continue
            nodes.append((str(node_id), node_data))
        return nodes

    def _extract_lora_catalog(self, workflow: dict):
        catalog = {}
        loader_node_ids = []
        for node_id, node_data in self._find_lora_loader_nodes(workflow):
            loader_node_ids.append(node_id)
            entries = node_data.get("inputs", {}).get("loras", {}).get("__value__", [])
            for item in entries:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                if not name:
                    continue
                entry = catalog.setdefault(
                    name,
                    self._build_lora_entry(
                        name,
                        workflow_name=name,
                        default_strength=self._coerce_lora_strength(item.get("strength"), 1.0),
                        default_clip_strength=self._coerce_lora_strength(
                            item.get("clipStrength"), item.get("strength") or 1.0
                        ),
                        default_active=bool(item.get("active", False)),
                    ),
                )
                if item.get("active"):
                    entry["default_active"] = True
                if node_id not in entry["source_nodes"]:
                    entry["source_nodes"].append(node_id)
        return {"catalog": catalog, "loader_node_ids": loader_node_ids}

    def _load_lora_manifest(self, workflow_file: str = None) -> dict:
        try:
            path = self._get_lora_manifest_path(workflow_file)
        except ValueError as exc:
            logger.warning(f"[ComfyUI] invalid workflow file for LoRA sidecar: {exc}")
            return {}
        if not path.exists():
            return {}
        try:
            data = self._read_json_file(path)
        except Exception as e:
            logger.warning(f"[ComfyUI] failed to load LoRA sidecar {path.name}: {e}")
            return {}
        if not isinstance(data, dict):
            return {}
        loras = data.get("loras", data)
        return loras if isinstance(loras, dict) else {}

    def _extract_metadata_trigger_options(self, metadata: dict) -> list:
        civitai = metadata.get("civitai", {}) if isinstance(metadata, dict) else {}
        if not isinstance(civitai, dict):
            civitai = {}
        raw_values = civitai.get("trainedWords", []) or []
        if isinstance(raw_values, str):
            raw_values = [raw_values]
        if not isinstance(raw_values, (list, tuple)):
            raw_values = []
        options = []
        for raw in raw_values:
            options.extend(self._split_trigger_options(raw))
        cleaned = []
        seen = set()
        for item in options:
            text = re.sub(r"\s+", " ", str(item or "").strip()).strip(",; ")
            normalized = self._normalize_prompt_token(text)
            if not text or not normalized or normalized in seen:
                continue
            seen.add(normalized)
            cleaned.append(text)
        return cleaned

    @staticmethod
    def _safe_root_mtime(path) -> float:
        try:
            return os.path.getmtime(path)
        except OSError:
            return -1.0

    @staticmethod
    def _safe_stat_key(path):
        try:
            st = os.stat(path)
            return (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return None

    def _scan_lora_catalog(self) -> list:
        cache_key = tuple((str(path), self._safe_root_mtime(path)) for path in self.lora_scan_roots)
        now = time.monotonic()
        if (
            self._lora_scan_cache_key == cache_key
            and self._lora_scan_cache is not None
            and now - self._lora_scan_cache_at < LORA_CONTEXT_CACHE_SECONDS
        ):
            return self._lora_scan_cache
        entries = []
        seen_files = set()
        for root in self.lora_scan_roots:
            if not root.exists() or not root.is_dir():
                logger.warning(f"[ComfyUI] LoRA scan root does not exist: {root}")
                continue
            for path in root.rglob("*"):
                try:
                    if not path.is_file() or path.suffix.lower() not in LORA_FILE_EXTENSIONS:
                        continue
                    resolved_path = os.path.normcase(str(path.resolve()))
                except OSError:
                    continue
                if resolved_path in seen_files:
                    continue
                seen_files.add(resolved_path)
                try:
                    loader_name = path.relative_to(root).as_posix()
                except ValueError:
                    loader_name = path.name
                metadata_path = path.with_suffix(".metadata.json")
                metadata = {}
                if metadata_path.exists():
                    try:
                        loaded = self._read_json_file(metadata_path)
                        metadata = loaded if isinstance(loaded, dict) else {}
                    except Exception as e:
                        logger.warning(f"[ComfyUI] failed to read metadata {metadata_path.name}: {e}")
                        metadata = {}
                file_name = str(metadata.get("file_name") or path.stem).strip() or path.stem
                model_name = str(metadata.get("model_name") or "").strip()
                notes = str(metadata.get("notes") or "").strip()
                base_model = str(metadata.get("base_model") or "").strip()
                civitai = metadata.get("civitai", {}) or {}
                if not isinstance(civitai, dict):
                    civitai = {}
                civitai_model = civitai.get("model", {}) or {}
                if not isinstance(civitai_model, dict):
                    civitai_model = {}
                tag_values = []
                for source in (metadata.get("tags", []), civitai_model.get("tags", [])):
                    if isinstance(source, (list, tuple)):
                        tag_values.extend(str(item).strip() for item in source if str(item).strip())
                    elif isinstance(source, str) and source.strip():
                        tag_values.append(source.strip())
                description = notes or model_name or str(civitai_model.get("name") or "").strip()
                trigger_options = self._extract_metadata_trigger_options(metadata)
                aliases = [path.stem]
                if model_name and model_name != file_name:
                    aliases.append(model_name)
                if loader_name and loader_name not in aliases:
                    aliases.append(loader_name)
                tag_text = {self._normalize_prompt_token(tag) for tag in tag_values}
                entry = self._build_lora_entry(file_name, loader_name=loader_name)
                entry["aliases"] = list(dict.fromkeys(alias for alias in aliases if alias))
                entry["description"] = description
                entry["model_name"] = model_name
                entry["base_model"] = base_model
                entry["tags"] = list(dict.fromkeys(tag_values))
                entry["trigger_options"] = trigger_options
                entry["is_style_lora"] = "style" in tag_text or self._normalize_prompt_token(model_name).endswith("/ style")
                entries.append(entry)
        self._lora_scan_cache = entries
        self._lora_scan_cache_key = cache_key
        self._lora_scan_cache_at = now
        return entries

    def _merge_scanned_lora_catalog(self, catalog: dict):
        if not self.lora_scan_roots:
            return catalog
        lookup = self._build_lora_lookup(catalog)
        for entry in self._scan_lora_catalog():
            matched_key = None
            for normalized in self._iter_lora_lookup_keys(entry):
                matched_key = lookup.get(normalized)
                if matched_key:
                    break
            if matched_key:
                self._merge_lora_entry(catalog[matched_key], entry)
                unique_key = matched_key
            else:
                unique_key = entry.get("loader_name") or entry.get("display_name")
                suffix = 1
                while unique_key in catalog:
                    suffix += 1
                    unique_key = f"{entry.get('loader_name') or entry.get('display_name')}#{suffix}"
                catalog[unique_key] = entry
            for normalized in self._iter_lora_lookup_keys(entry):
                lookup.setdefault(normalized, unique_key)
        return catalog

    def _apply_manifest_metadata(self, catalog: dict, workflow_file: str = None):
        manifest = self._load_lora_manifest(workflow_file)
        if not manifest:
            return catalog
        lookup = self._build_lora_lookup(catalog)
        for raw_name, meta in manifest.items():
            if not isinstance(meta, dict):
                continue
            name = str(raw_name).strip()
            if not name:
                continue
            matched_key = lookup.get(self._normalize_lora_key(name))
            if matched_key:
                entry = catalog[matched_key]
            else:
                entry = self._build_lora_entry(name)
                catalog[name] = entry
                matched_key = name

            aliases = [str(alias).strip() for alias in meta.get("aliases", []) if str(alias).strip()]
            trigger_words = [str(word).strip() for word in meta.get("trigger_words", []) if str(word).strip()]
            prompt_hints = [str(word).strip() for word in meta.get("prompt_hints", []) if str(word).strip()]
            incoming = self._build_lora_entry(
                entry.get("display_name") or name,
                workflow_name=entry.get("workflow_name", ""),
                loader_name=entry.get("loader_name", ""),
                default_strength=self._coerce_lora_strength(
                    meta.get("default_strength"), entry.get("default_strength", 1.0)
                ),
                default_clip_strength=self._coerce_lora_strength(
                    meta.get("default_clip_strength"), entry.get("default_clip_strength", 1.0)
                ),
                default_active=entry.get("default_active", False),
            )
            incoming["aliases"] = aliases
            incoming["description"] = str(meta.get("description") or "").strip()
            incoming["trigger_words"] = trigger_words
            incoming["prompt_hints"] = prompt_hints
            incoming["trigger_options"] = trigger_words
            self._merge_lora_entry(entry, incoming)
            for normalized in self._iter_lora_lookup_keys(incoming):
                lookup.setdefault(normalized, matched_key)
        return catalog

    def get_lora_runtime_context(self, workflow_file: str = None) -> dict:
        empty = {
            "supported": False,
            "catalog": {},
            "loader_node_ids": [],
            "manifest_path": "",
            "scan_roots": [],
            "default_active_loras": [],
        }
        try:
            wf_path = self._resolve_workflow_path(workflow_file)
        except ValueError as exc:
            logger.warning(f"[ComfyUI] invalid workflow file for LoRA context: {exc}")
            out = dict(empty)
            out["error"] = str(exc)
            return out
        try:
            manifest_path = self._get_lora_manifest_path(workflow_file)
        except Exception:
            manifest_path = wf_path.parent / f"{wf_path.stem}{LORA_MANIFEST_SUFFIX}"
        scan_root_parts = tuple(
            (str(path), self._safe_root_mtime(path)) for path in getattr(self, "lora_scan_roots", []) or []
        )
        cache_key = (
            str(wf_path),
            self._safe_stat_key(wf_path),
            str(manifest_path),
            self._safe_stat_key(manifest_path),
            scan_root_parts,
        )
        now = time.monotonic()
        cached_key = getattr(self, "_lora_context_cache_key", None)
        cached_ctx = getattr(self, "_lora_context_cache", None)
        cached_at = getattr(self, "_lora_context_cache_at", 0.0) or 0.0
        if (
            cached_key == cache_key
            and cached_ctx is not None
            and now - cached_at < LORA_CONTEXT_CACHE_SECONDS
        ):
            return cached_ctx
        try:
            workflow = self._load_workflow(workflow_file)
        except Exception as e:
            logger.warning(f"[ComfyUI] failed to read workflow for LoRA context: {e}")
            out = dict(empty)
            out["manifest_path"] = str(manifest_path)
            out["scan_roots"] = [str(path) for path in getattr(self, "lora_scan_roots", []) or []]
            return out

        try:
            extracted = self._extract_lora_catalog(workflow)
            catalog = extracted["catalog"]
            self._merge_scanned_lora_catalog(catalog)
            try:
                self._apply_manifest_metadata(catalog, workflow_file)
            except TypeError:
                # 兼容旧版/子类覆写的单参数 _apply_manifest_metadata
                self._apply_manifest_metadata(catalog)
        except Exception as processing_error:
            logger.warning(f"[ComfyUI] failed to build LoRA context: {processing_error}")
            out = dict(empty)
            out["manifest_path"] = str(manifest_path)
            out["scan_roots"] = [str(path) for path in getattr(self, "lora_scan_roots", []) or []]
            return out
        for entry in catalog.values():
            entry["default_strength"] = self._coerce_lora_strength(entry.get("default_strength"), 1.0)
            entry["default_clip_strength"] = self._coerce_lora_strength(
                entry.get("default_clip_strength"), entry["default_strength"]
            )
        sorted_items = sorted(
            catalog.items(),
            key=lambda item: (
                not bool(item[1].get("default_active")),
                self._normalize_lora_key(item[1].get("display_name") or item[0]),
            ),
        )
        sorted_catalog = {key: value for key, value in sorted_items}
        default_active_loras = [entry for entry in sorted_catalog.values() if entry.get("default_active")]
        context = {
            "supported": bool(extracted["loader_node_ids"]),
            "catalog": sorted_catalog,
            "loader_node_ids": extracted["loader_node_ids"],
            "manifest_path": str(manifest_path),
            "scan_roots": [str(path) for path in getattr(self, "lora_scan_roots", []) or []],
            "default_active_loras": default_active_loras,
        }
        self._lora_context_cache = context
        self._lora_context_cache_key = cache_key
        self._lora_context_cache_at = now
        return context

    def get_lora_prompt_appendix(self) -> str:
        if not (self.lora_control_enabled and self.inject_lora_catalog):
            return ""
        context = self.get_lora_runtime_context()
        catalog = context.get("catalog", {})
        if not context.get("supported") or not catalog:
            return ""
        default_loras = context.get("default_active_loras", [])
        lines = [
            "--------------------------------------------------",
            "【五、可选 LoRA 堆控制】",
            "--------------------------------------------------",
            "",
            "当前工作流支持 LoRA 堆联动。",
            "如果当前画面确实需要特定 LoRA，请在对应的 <pic prompt=\"...\"> 之前额外输出一个标签：",
            "<lora picks=\"LoRA名:强度@触发词序号, 另一个LoRA名:强度:clip强度@1+2\">",
            "",
            f"规则：最多选择 {self.max_lora_count} 个；只能从下面清单里挑；不需要时不要输出 <lora picks>。",
            f"如果想只在本次图片里禁用工作流默认 LoRA，请输出：<lora picks=\"{LORA_CLEAR_DEFAULTS_TOKEN}\">。",
            f"如果想禁用默认 LoRA 后改用别的 LoRA，请输出：<lora picks=\"{LORA_CLEAR_DEFAULTS_TOKEN}, LoRA名:0.8@1\">。",
            "这里的 @1、@1+2 表示使用该 LoRA 下方列出来的第 1 个或第 1+2 个触发词候选。",
            "如果某个 LoRA 没有触发词候选，就把它视为全局风格 LoRA，直接选 LoRA 本体即可。",
            "重点规则：只要你写了 @序号，就表示系统会自动把该编号对应的触发词注入最终 prompt。",
            "因此，<pic prompt> 里不要再手动复述同一组触发词，不要把角色名、发色、服装、固定特征整段再写一遍。",
            "选择了 @序号 后，<pic prompt> 只写额外画面需求，例如构图、动作、表情、镜头、环境、光照、氛围。",
            "只有在触发词没有覆盖到某个关键信息时，才额外补少量缺失 tags；不要原样照抄触发词全文。",
            "",
        ]
        if default_loras:
            lines.append("当前工作流默认启用的 LoRA：")
            for entry in default_loras:
                strength_text = self._format_lora_strength(entry.get("default_strength", 1.0))
                clip_text = self._format_lora_strength(
                    entry.get("default_clip_strength", entry.get("default_strength", 1.0))
                )
                lines.append(f"- {entry['display_name']} | default_on={strength_text}/{clip_text}")
        else:
            lines.append("当前工作流默认启用的 LoRA：无")
        lines.extend(["", "当前可用 LoRA 清单："])
        for entry in catalog.values():
            strength_text = self._format_lora_strength(entry.get("default_strength", 1.0))
            clip_strength = entry.get("default_clip_strength", entry.get("default_strength", 1.0))
            clip_text = self._format_lora_strength(clip_strength)
            default_flag = "on" if entry.get("default_active") else "off"
            alias_values = [
                alias
                for alias in entry.get("aliases", [])
                if self._normalize_lora_key(alias) != self._normalize_lora_key(entry.get("display_name"))
            ]
            alias_preview = ", ".join(alias_values[:2])
            trigger_options = entry.get("trigger_options", [])[: self.max_trigger_options_per_lora]
            trigger_preview = " ; ".join(
                f"[{idx}] {self._trim_preview_text(option, self.trigger_option_preview_length)}"
                for idx, option in enumerate(trigger_options, start=1)
            )
            details = [f"default={default_flag}:{strength_text}/{clip_text}"]
            if alias_preview:
                details.append(f"aliases={alias_preview}")
            if entry.get("model_name"):
                details.append(f"model={self._trim_preview_text(entry['model_name'], 48)}")
            if entry.get("base_model"):
                details.append(f"base={entry['base_model']}")
            if trigger_preview:
                details.append(f"triggers={trigger_preview}")
            elif entry.get("prompt_hints"):
                details.append(
                    "hints="
                    + " ; ".join(
                        self._trim_preview_text(text, self.trigger_option_preview_length)
                        for text in entry.get("prompt_hints", [])[: self.max_trigger_options_per_lora]
                    )
                )
            elif entry.get("is_style_lora"):
                details.append("triggers=无（更偏全局风格）")
            else:
                details.append("triggers=无")
            if entry.get("description"):
                details.append(f"note={self._trim_preview_text(entry['description'], 60)}")
            lines.append(f"- {entry['display_name']} | " + " | ".join(details))
        manifest_path = context.get("manifest_path")
        if context.get("scan_roots"):
            lines.append("")
            lines.append("LoRA 扫描根目录：")
            for root in context.get("scan_roots", []):
                lines.append(f"- {root}")
        if manifest_path:
            lines.extend([
                "",
                f"工作流 sidecar 元数据文件：{manifest_path}",
                "如果某个 LoRA 有额外 aliases、trigger_words、prompt_hints、description，请按这些信息理解。",
            ])
        return "\n".join(lines).strip()

    def resolve_lora_selections(self, selections, workflow_file: str = None) -> list:
        if not selections:
            return []
        try:
            context = self.get_lora_runtime_context(workflow_file)
        except Exception as exc:
            logger.warning(f"[ComfyUI] LoRA context failed: {exc}")
            return []
        catalog = context.get("catalog", {})
        if not context.get("supported"):
            return []

        lookup = self._build_lora_lookup(catalog)
        resolved = []
        seen = set()
        clear_defaults = False
        for idx, item in enumerate(selections):
            if not isinstance(item, dict):
                continue
            raw_name = str(item.get("name", "")).strip()
            normalized_name = self._normalize_lora_key(raw_name)
            if item.get("control") == "clear_defaults" or normalized_name == self._normalize_lora_key(LORA_CLEAR_DEFAULTS_TOKEN):
                clear_defaults = True
                continue
            if not raw_name:
                continue

            matched_key = lookup.get(normalized_name)
            if not matched_key:
                raw_token = str(item.get("raw_token") or "").strip()
                if raw_token:
                    for candidate in self._iter_lora_name_fallbacks(raw_token):
                        matched_key = lookup.get(self._normalize_lora_key(candidate))
                        if matched_key:
                            raw_name = candidate
                            break
            if not matched_key:
                logger.warning(f"[ComfyUI] LoRA not found in current workflow: {raw_name}")
                continue
            if matched_key in seen:
                continue

            entry = catalog[matched_key]
            strength = self._clamp_lora_strength(
                self._coerce_lora_strength(item.get("strength"), entry.get("default_strength", 1.0)),
                raw_name,
                "strength",
            )
            clip_strength = self._clamp_lora_strength(
                self._coerce_lora_strength(item.get("clip_strength"), entry.get("default_clip_strength", strength)),
                raw_name,
                "clip",
            )
            valid_trigger_indexes = []
            selected_prompt_hints = []
            for index in item.get("trigger_indexes", []) or []:
                try:
                    trigger_index = int(index)
                except (TypeError, ValueError):
                    continue
                if trigger_index < 1 or trigger_index > len(entry.get("trigger_options", [])):
                    continue
                if trigger_index in valid_trigger_indexes:
                    continue
                valid_trigger_indexes.append(trigger_index)
                selected_prompt_hints.append(entry["trigger_options"][trigger_index - 1])
            if not selected_prompt_hints:
                if entry.get("prompt_hints"):
                    selected_prompt_hints = list(entry.get("prompt_hints", []))
                elif len(entry.get("trigger_options", [])) == 1:
                    selected_prompt_hints = [entry["trigger_options"][0]]
            resolved.append({
                "name": entry.get("workflow_name") or entry.get("loader_name") or entry.get("display_name"),
                "display_name": entry.get("display_name") or raw_name,
                "workflow_name": entry.get("workflow_name") or "",
                "loader_name": entry.get("loader_name") or "",
                "requested_name": raw_name,
                "strength": strength,
                "clip_strength": clip_strength,
                "aliases": entry.get("aliases", []),
                "trigger_words": entry.get("trigger_words", []),
                "prompt_hints": entry.get("prompt_hints", []),
                "trigger_options": entry.get("trigger_options", []),
                "trigger_indexes": valid_trigger_indexes,
                "selected_prompt_hints": selected_prompt_hints,
                "description": entry.get("description", ""),
            })
            seen.add(matched_key)
            if len(resolved) >= self.max_lora_count:
                remaining = [
                    str(sel.get("name") or "").strip()
                    for sel in selections[idx + 1:]
                    if isinstance(sel, dict)
                    and str(sel.get("name") or "").strip()
                    and sel.get("control") != "clear_defaults"
                    and self._normalize_lora_key(str(sel.get("name") or "")) != self._normalize_lora_key(LORA_CLEAR_DEFAULTS_TOKEN)
                ]
                if remaining:
                    logger.warning(
                        f"[ComfyUI] LoRA 选中数量超过 max_lora_count={self.max_lora_count}，已截断丢弃: {', '.join(remaining)}"
                    )
                break

        if clear_defaults:
            resolved.insert(0, {"name": LORA_CLEAR_DEFAULTS_TOKEN, "control": "clear_defaults"})
        return resolved

    @staticmethod
    def _iter_lora_name_fallbacks(raw_token: str):
        token = str(raw_token or "").strip()
        if not token:
            return
        yield token
        while ":" in token:
            token = token.rsplit(":", 1)[0].strip()
            if not token:
                return
            yield token

    async def warm_lora_context_async(self):
        if not self.lora_control_enabled:
            return
        try:
            await asyncio.to_thread(self.get_lora_runtime_context)
        except Exception as exc:
            logger.warning(f"[ComfyUI] LoRA 上下文预热失败: {exc}")

    def _inject_selected_lora_prompt_hints(self, prompt: str, selections: list):
        if not (self.inject_selected_lora_hints and selections):
            return prompt, []
        existing_tokens = {
            self._normalize_prompt_token(token)
            for token in str(prompt or "").split(",")
            if str(token).strip()
        }
        injected = []
        for item in selections:
            if not isinstance(item, dict) or item.get("control"):
                continue
            selected_tokens = self._expand_prompt_hint_tokens(
                item.get("selected_prompt_hints", []) or item.get("prompt_hints", [])
            )
            for token in selected_tokens:
                cleaned = str(token).strip()
                normalized = self._normalize_prompt_token(cleaned)
                if not cleaned or not normalized or normalized in existing_tokens:
                    continue
                injected.append(cleaned)
                existing_tokens.add(normalized)
        if not injected:
            return prompt, []
        prefix = ", ".join(injected)
        final_prompt = f"{prefix}, {str(prompt or '').strip()}".strip(", ").strip()
        return final_prompt, injected

    @staticmethod
    def _format_lora_metadata(selections, applied):
        out = []
        if any(isinstance(s, dict) and s.get("control") == "clear_defaults" for s in (selections or [])):
            out.append(LORA_CLEAR_DEFAULTS_TOKEN)
        for name in applied or []:
            if name and name not in out:
                out.append(name)
        return out

    def _rebuild_lora_text(self, items: list, active_only: bool = True) -> str:
        tokens = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if active_only and not item.get("active", False):
                continue
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            strength = self._format_lora_strength(self._coerce_lora_strength(item.get("strength"), 1.0))
            clip_strength = self._format_lora_strength(
                self._coerce_lora_strength(item.get("clipStrength"), item.get("strength") or 1.0)
            )
            if strength == clip_strength:
                tokens.append(f"<lora:{name}:{strength}>")
            else:
                tokens.append(f"<lora:{name}:{strength}:{clip_strength}>")
        return ", ".join(tokens)

    def _apply_lora_selections(self, workflow: dict, selections: list):
        if not selections:
            return []
        loader_nodes = self._find_lora_loader_nodes(workflow)
        if not loader_nodes:
            return []
        clear_defaults = any(
            isinstance(item, dict) and item.get("control") == "clear_defaults" for item in selections
        )
        effective_selections = [
            item for item in selections if isinstance(item, dict) and not item.get("control")
        ]
        selected_lookup = {}
        for selection in effective_selections:
            for candidate in (
                selection.get("name"),
                selection.get("workflow_name"),
                selection.get("loader_name"),
                selection.get("display_name"),
                selection.get("requested_name"),
            ):
                normalized = self._normalize_lora_key(candidate)
                if normalized:
                    selected_lookup.setdefault(normalized, selection)
        applied = []
        for _, node_data in loader_nodes:
            inputs = node_data.get("inputs", {})
            if not isinstance(inputs, dict):
                continue
            lora_container = inputs.get("loras", {})
            if not isinstance(lora_container, dict):
                continue
            items = lora_container.get("__value__", [])
            if not isinstance(items, list):
                continue
            node_applied_keys = set()
            for item in items:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                if not name:
                    continue
                selection = selected_lookup.get(self._normalize_lora_key(name))
                if selection:
                    item["active"] = True
                    item["strength"] = self._format_lora_strength(selection["strength"])
                    item["clipStrength"] = self._format_lora_strength(selection["clip_strength"])
                    node_applied_keys.add(self._normalize_lora_key(selection.get("name")))
                    label = selection.get("display_name") or name
                    if label not in applied:
                        applied.append(label)
                elif clear_defaults or not self.keep_workflow_defaults_when_selected:
                    item["active"] = False
            for selection in effective_selections:
                selection_key = self._normalize_lora_key(selection.get("name"))
                if selection_key in node_applied_keys:
                    continue
                runtime_name = (
                    selection.get("loader_name")
                    or selection.get("workflow_name")
                    or selection.get("name")
                )
                if not runtime_name:
                    continue
                items.append({
                    "name": runtime_name,
                    "strength": self._format_lora_strength(selection["strength"]),
                    "active": True,
                    "expanded": False,
                    "clipStrength": self._format_lora_strength(selection["clip_strength"]),
                })
                node_applied_keys.add(selection_key)
                label = selection.get("display_name") or runtime_name
                if label not in applied:
                    applied.append(label)
            inputs["text"] = self._rebuild_lora_text(items, active_only=True)
        return applied

    # ------------------------------------------------------------------
    # workflow path safety / JSON loading
    # ------------------------------------------------------------------
    def _resolve_workflow_path(self, workflow_file: str = None) -> Path:
        """Resolve a workflow file name safely against workflow_dir.

        Rejects path separators, drive prefixes, '..', non-basename and non-.json
        names, and anything whose resolved parent is not workflow_dir.
        """
        name = str(workflow_file or "").strip()
        if not name:
            workflow_path = getattr(self, "workflow_path", None)
            workflow_dir = getattr(self, "workflow_dir", None)
            if workflow_path is None:
                filename = getattr(self, "wf_filename", None) or ""
                if not filename or workflow_dir is None:
                    raise ValueError("未配置当前工作流文件")
                workflow_path = Path(workflow_dir) / filename
            path = Path(workflow_path)
            try:
                root = Path(workflow_dir).resolve() if workflow_dir is not None else path.resolve(strict=False).parent
                if path.resolve(strict=False).parent != root:
                    raise ValueError(f"工作流路径不在工作流目录内: {path.name}")
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(f"工作流路径无法解析: {exc}")
            return path
        if "/" in name or "\\" in name or ".." in name or ":" in name:
            raise ValueError(f"工作流文件名非法: {name}")
        if Path(name).name != name:
            raise ValueError(f"工作流文件名非法: {name}")
        if not name.casefold().endswith(".json"):
            raise ValueError(f"工作流文件名必须以 .json 结尾: {name}")
        root = Path(self.workflow_dir).resolve()
        candidate = Path(self.workflow_dir) / name
        try:
            resolved = candidate.resolve(strict=False)
        except Exception as exc:
            raise ValueError(f"工作流路径无法解析: {name}: {exc}")
        if resolved.parent != root:
            raise ValueError(f"工作流路径不在工作流目录内: {name}")
        return candidate

    def _load_workflow(self, workflow_file: str = None):
        path = self._resolve_workflow_path(workflow_file)
        if not path.exists():
            raise FileNotFoundError(f"工作流文件不存在: {path}")
        data = self._read_json_file(path)
        if not isinstance(data, dict) or not data:
            raise ValueError(f"工作流内容为空或不是 API 格式 JSON: {path.name}")
        return data

    def _workflow_label(self, workflow_file: str = None) -> str:
        name = str(workflow_file or "").strip()
        if not name:
            return getattr(self, "wf_filename", "") or "workflow"
        try:
            return self._resolve_workflow_path(name).name
        except ValueError:
            return name

    def _analyze(self, workflow) -> dict:
        return WorkflowGraphAnalyzer(
            workflow,
            input_id=getattr(self, "input_id", None),
            neg_node_id=getattr(self, "neg_node_id", None),
            output_id=getattr(self, "output_id", None),
        ).analyze()

    # ------------------------------------------------------------------
    # node id helpers (legacy graph heuristics kept for compatibility)
    # ------------------------------------------------------------------
    @staticmethod
    def _ref_node_id(value):
        if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
            return value[0]
        return None

    @staticmethod
    def _sampler_link_pairs(workflow):
        pairs = []
        for _, node in workflow.items():
            if not isinstance(node, dict):
                continue
            if "KSampler" not in str(node.get("class_type", "")):
                continue
            inputs = node.get("inputs", {}) if isinstance(node.get("inputs"), dict) else {}
            pairs.append((
                ComfyUI._ref_node_id(inputs.get("positive")),
                ComfyUI._ref_node_id(inputs.get("negative")),
            ))
        return pairs

    def _has_writable_text(self, workflow, node_id):
        node = workflow.get(str(node_id)) if node_id else None
        if not isinstance(node, dict):
            return False
        ct = str(node.get("class_type", ""))
        if ct in ("KSampler", "KSamplerAdvanced", "SamplerCustom", "SamplerCustomAdvanced"):
            return False
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            return False
        return any(key in inputs for key in self._TEXT_INPUT_KEYS)

    def _is_safe_prompt_node(self, workflow, node_id):
        if not self._has_writable_text(workflow, node_id):
            return False
        pairs = self._sampler_link_pairs(workflow)
        negative_ids = {neg for _, neg in pairs if neg}
        return str(node_id) not in negative_ids

    @staticmethod
    def _has_text_input(workflow, node_id):
        node = workflow.get(str(node_id)) if node_id else None
        if not isinstance(node, dict):
            return False
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            return False
        return "TextEncode" in str(node.get("class_type", "")) and "clip" in inputs

    def _is_positive_text_node(self, workflow, node_id):
        if not self._has_text_input(workflow, node_id):
            return False
        pairs = self._sampler_link_pairs(workflow)
        negative_ids = {neg for _, neg in pairs if neg}
        positive_ids = {pos for pos, _ in pairs if pos}
        if str(node_id) in negative_ids:
            return False
        if positive_ids and str(node_id) not in positive_ids:
            return False
        return True

    @staticmethod
    def _is_output_node(workflow, node_id):
        node = workflow.get(str(node_id)) if node_id else None
        return isinstance(node, dict) and node.get("class_type") in ("SaveImage", "PreviewImage")

    def _detect_node_ids(self, workflow):
        """Legacy heuristic detector (kept for compatibility; new code uses the graph)."""
        found = {}
        pairs = self._sampler_link_pairs(workflow)
        negative_ids = {neg for _, neg in pairs if neg}
        positive_ids = [pos for pos, _ in pairs if pos]
        for pos in positive_ids:
            if pos not in negative_ids and self._has_text_input(workflow, pos) and "input" not in found:
                found["input"] = pos
        if "input" not in found:
            for nid, node in workflow.items():
                if (
                    isinstance(node, dict)
                    and str(nid) not in negative_ids
                    and self._has_text_input(workflow, nid)
                ):
                    found["input"] = str(nid)
                    break
        if "input" not in found:
            for nid, node in workflow.items():
                if (
                    isinstance(node, dict)
                    and str(nid) not in negative_ids
                    and self._has_writable_text(workflow, nid)
                ):
                    found["input"] = str(nid)
                    found["input_mode"] = "editor"
                    break
        for _, neg in pairs:
            if neg and self._has_text_input(workflow, neg):
                found["neg"] = neg
                break
        if "neg" not in found:
            for nid, node in workflow.items():
                if str(nid) != found.get("input") and self._has_text_input(workflow, nid):
                    found["neg"] = str(nid)
                    break
        for nid, node in workflow.items():
            if isinstance(node, dict) and node.get("class_type") in ("SaveImage", "PreviewImage"):
                found["output"] = str(nid)
                break
        return found

    def _ensure_node_ids(self, workflow, workflow_file: str = None):
        """Use the graph analysis to fix stale/wrong configured node ids in place."""
        # 兼容 __new__/部分初始化实例：保证三个节点 ID 属性存在
        if not hasattr(self, "input_id"):
            self.input_id = ""
        if not hasattr(self, "neg_node_id"):
            self.neg_node_id = ""
        if not hasattr(self, "output_id"):
            self.output_id = ""
        graph = self._analyze(workflow)
        label = self._workflow_label(workflow_file)
        changes = []
        old_input = getattr(self, "input_id", None)
        candidate = graph.get("positive_node_id")
        if candidate and str(candidate) != str(old_input):
            if old_input and self._has_text_input(workflow, old_input) and not self._is_safe_prompt_node(workflow, old_input):
                logger.warning(
                    f"[ComfyUI] 配置的正向节点 {old_input} 实际是负面提示词节点，"
                    f"已改用 {candidate}，避免提示词写进负面条件"
                )
            self.input_id = str(candidate)
            changes.append(f"input={self.input_id}")
        current_neg = getattr(self, "neg_node_id", None)
        if not current_neg and graph.get("negative_node_id"):
            self.neg_node_id = str(graph["negative_node_id"])
            logger.info(f"[ComfyUI] 未配置负面节点，工作流 {label} 自动识别为 {self.neg_node_id}")
            changes.append(f"neg={self.neg_node_id}")
        current_output = getattr(self, "output_id", None)
        if not self._is_output_node(workflow, current_output):
            outputs = graph.get("output_ids") or []
            if outputs and str(outputs[0]) != str(current_output):
                self.output_id = str(outputs[0])
                changes.append(f"output={self.output_id}")
        if changes:
            logger.warning(
                f"[ComfyUI] 节点 ID 已按图关系校准（工作流 {label}）: " + ", ".join(changes)
            )
        return bool(changes)

    @staticmethod
    def _normalize_tag_text(tag):
        if not isinstance(tag, str):
            return ""
        text = tag.strip().strip("()[]{} ").strip()
        text = re.sub(r":\s*[\d.]+\s*$", "", text).strip()
        text = text.replace("_", " ").lower()
        return re.sub(r"\s+", " ", text).strip()

    @classmethod
    def _split_tag_text(cls, text):
        if not isinstance(text, str) or not text.strip():
            return []
        return [part.strip() for part in re.split(r",(?![^()]*\))", text) if part.strip()]

    def _negative_tag_set(self, workflow):
        tags = set()
        candidate_ids = []
        if self.neg_node_id:
            candidate_ids.append(str(self.neg_node_id))
        detected_neg = self._detect_node_ids(workflow).get("neg")
        if detected_neg and str(detected_neg) not in candidate_ids:
            candidate_ids.append(str(detected_neg))
        for node_id in candidate_ids:
            if not node_id or str(node_id) == str(self.input_id):
                continue
            node = workflow.get(node_id)
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs") or {}
            if not isinstance(inputs, dict):
                continue
            for key in ("text", "string", "negative", "text_negative", "prompt"):
                value = inputs.get(key)
                if isinstance(value, str) and value.strip():
                    tags.update(self._normalize_tag_text(item) for item in self._split_tag_text(value))
                    break
        tags.update(self._normalize_tag_text(item) for item in self._split_tag_text(getattr(self, "neg_prompt", "") or ""))
        tags.discard("")
        return tags

    def _strip_negative_tags(self, workflow, prompt):
        if not isinstance(prompt, str) or not prompt.strip():
            return prompt, []
        negatives = self._negative_tag_set(workflow)
        if not negatives:
            return prompt, []
        kept = []
        removed = []
        for tag in self._split_tag_text(prompt):
            if self._normalize_tag_text(tag) in negatives:
                removed.append(tag)
            else:
                kept.append(tag)
        if not kept:
            return prompt, []
        return ", ".join(kept), removed

    # ------------------------------------------------------------------
    # graph-driven sampler defaults / parameter injection
    # ------------------------------------------------------------------
    def _sampler_view(self, workflow, node_id):
        node = workflow.get(str(node_id)) if isinstance(workflow, dict) else None
        if not isinstance(node, dict):
            return None
        ins = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}

        def _lit(key):
            value = ins.get(key)
            return None if is_link(value) else value

        seed = _lit("seed")
        if seed is None:
            seed = _lit("noise_seed")
        if seed is None:
            src = _link_src(ins.get("noise"))
            rn = workflow.get(src) if src else None
            if isinstance(rn, dict) and str(rn.get("class_type") or "") == "RandomNoise":
                rins = rn.get("inputs") if isinstance(rn.get("inputs"), dict) else {}
                ns = rins.get("noise_seed")
                if not is_link(ns):
                    seed = ns
        steps = _lit("steps")
        cfg = _lit("cfg")
        sn = _lit("sampler_name")
        sch = _lit("scheduler")
        try:
            steps_val = int(steps) if _is_number(steps) else None
        except (TypeError, ValueError):
            steps_val = None
        try:
            cfg_val = float(cfg) if _is_number(cfg) else None
        except (TypeError, ValueError):
            cfg_val = None
        try:
            seed_val = int(seed) if _is_number(seed) else None
        except (TypeError, ValueError):
            seed_val = None
        return {
            "node_id": str(node_id),
            "class_type": str(node.get("class_type") or ""),
            "seed": seed_val,
            "steps": steps_val,
            "cfg": cfg_val,
            "sampler_name": sn if isinstance(sn, str) else None,
            "scheduler": sch if isinstance(sch, str) else None,
            "_inputs": ins,
        }

    def _sampler_views(self, workflow, graph=None):
        if graph is None:
            graph = self._analyze(workflow)
        base_set = set(graph.get("base_sampler_ids") or [])
        views = []
        for sid in list(graph.get("base_sampler_ids") or []) + list(graph.get("secondary_sampler_ids") or []):
            view = self._sampler_view(workflow, sid)
            if view is None:
                continue
            view["stage"] = "base" if sid in base_set else "secondary"
            views.append(view)
        return views

    @staticmethod
    def _public_sampler_view(view):
        return {k: v for k, v in view.items() if not str(k).startswith("_") and k != "stage" or k == "stage"}

    def _sampler_defaults(self, workflow, graph=None, views=None):
        if graph is None:
            graph = self._analyze(workflow)
        if views is None:
            views = self._sampler_views(workflow, graph)
        base_views = [v for v in views if v.get("stage") == "base"]
        params = {"seed": None, "steps": None, "cfg": None, "sampler_name": None, "scheduler": None}
        controls = {"seed": False, "steps": False, "cfg": False, "sampler_name": False, "scheduler": False}
        for view in base_views:
            ins = view.get("_inputs") or {}
            for key in ("steps", "cfg", "sampler_name", "scheduler"):
                if key in ins and not is_link(ins[key]):
                    controls[key] = True
            if ("seed" in ins and not is_link(ins["seed"])) or ("noise_seed" in ins and not is_link(ins["noise_seed"])):
                controls["seed"] = True
        if base_views:
            first = base_views[0]
            for key in params:
                params[key] = first.get(key)
        for node in (workflow or {}).values():
            if not isinstance(node, dict) or str(node.get("class_type") or "") != "RandomNoise":
                continue
            ins = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
            if "noise_seed" in ins and not is_link(ins["noise_seed"]):
                controls["seed"] = True
                if params["seed"] is None and _is_number(ins.get("noise_seed")):
                    params["seed"] = int(ins["noise_seed"])
        return params, controls

    def _base_size(self, workflow, graph=None):
        if graph is None:
            graph = self._analyze(workflow)
        for nid in graph.get("base_latent_ids") or []:
            node = (workflow or {}).get(nid)
            if not isinstance(node, dict):
                continue
            ins = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
            w, h = ins.get("width"), ins.get("height")
            if _is_number(w) and _is_number(h):
                return {"width": int(w), "height": int(h)}
        return {"width": None, "height": None}

    def _inject_params_ex(self, workflow, prompt, lora_selections=None, write_prompt=True,
                          apply_lora_selections=False, workflow_file=None, generation_params=None,
                          negative_extra=None):
        """Inject prompt/LoRA/steps-override/seeds/params and return
        (input_id, neg_id, output_id, info, applied_loras)."""
        params = normalize_generation_params(generation_params)
        if not write_prompt:
            prompt = None
        self._ensure_node_ids(workflow, workflow_file)
        graph = self._analyze(workflow)

        if prompt is not None:
            prompt, removed_negative = self._strip_negative_tags(workflow, prompt)
            if removed_negative:
                logger.info(
                    f"[ComfyUI] 已从正向提示词移除 {len(removed_negative)} 个与负面提示词重复的 tag: "
                    + ", ".join(removed_negative)
                )
            node = workflow.get(self.input_id)
            if not isinstance(node, dict):
                message = (
                    f"工作流 {self._workflow_label(workflow_file)} 中没有输入节点 {self.input_id}；"
                    "请检查插件配置里的 input_node_id（正向提示词节点），或把工作流改成 API 格式"
                )
                logger.error(f"critical: {message}")
                raise ValueError(message)
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                raise ValueError(
                    f"工作流 {self._workflow_label(workflow_file)} 的输入节点 {self.input_id} 结构异常（inputs 不是对象）"
                )
            wrote = False
            for key in self._TEXT_INPUT_KEYS:
                if key in inputs and not is_link(inputs[key]):
                    inputs[key] = prompt
                    wrote = True
                    break
            if not wrote:
                for key in self._TEXT_INPUT_KEYS:
                    if key in inputs:
                        inputs[key] = prompt
                        wrote = True
                        break
            if not wrote:
                raise ValueError(
                    f"工作流 {self._workflow_label(workflow_file)} 的输入节点 {self.input_id} 没有可写入的文本输入"
                )
            neg_parts = []
            if str(self.neg_prompt or "").strip():
                neg_parts.append(str(self.neg_prompt).strip())
            if str(negative_extra or "").strip():
                neg_parts.append(str(negative_extra).strip())
            combined_neg = ", ".join(neg_parts)
            if self.neg_node_id and combined_neg and str(self.neg_node_id) != str(self.input_id):
                neg_node = workflow.get(self.neg_node_id)
                if isinstance(neg_node, dict):
                    n_inputs = neg_node.get("inputs")
                    if isinstance(n_inputs, dict):
                        for n_key in ("text", "string", "negative", "text_negative", "prompt"):
                            if n_key in n_inputs and not is_link(n_inputs.get(n_key)):
                                existing_neg = str(n_inputs.get(n_key, "")).strip()
                                if existing_neg:
                                    n_inputs[n_key] = f"{existing_neg}, {combined_neg}"
                                else:
                                    n_inputs[n_key] = combined_neg
                                break

        applied_loras = []
        if lora_selections and (self.lora_control_enabled or apply_lora_selections):
            applied_loras = self._apply_lora_selections(workflow, lora_selections)
            if applied_loras:
                logger.info(f"[ComfyUI] applied LoRA selections: {', '.join(applied_loras)}")
            else:
                logger.info("[ComfyUI] LoRA selections detected, but no compatible LoRA stack node was found")

        overrides = self._load_steps_override(workflow_file)
        if overrides:
            count = self._apply_steps_override(workflow, overrides)
            if count > 0:
                override_info = ", ".join([f"{k}:{v}步" for k, v in overrides.items()])
                logger.info(f"[ComfyUI] steps override applied: {override_info} (updated {count} targets)")
            else:
                logger.info("[ComfyUI] steps override configured but no matching reference was found")

        base_ids = graph.get("base_sampler_ids") or []
        base_inputs = []
        for sid in base_ids:
            node = workflow.get(sid)
            if isinstance(node, dict) and isinstance(node.get("inputs"), dict):
                base_inputs.append((sid, node["inputs"]))

        random_base = random.randint(1, 999999999999999)
        fixed_seed = params.get("seed")
        base_seed = fixed_seed if fixed_seed is not None else random_base
        offset = 0
        params_written = {}
        inherited = {}

        if params:
            if not base_ids:
                raise ValueError("工作流不含可覆写的采样器参数: " + ", ".join(params.keys()))
            unsupported = []
            for key in ("steps", "cfg", "sampler_name", "scheduler"):
                if key in params:
                    if not any(key in ins and not is_link(ins[key]) for _, ins in base_inputs):
                        unsupported.append(key)
            if "seed" in params:
                seed_ok = any(
                    ("seed" in ins and not is_link(ins["seed"])) or
                    ("noise_seed" in ins and not is_link(ins["noise_seed"]))
                    for _, ins in base_inputs
                )
                if not seed_ok:
                    seed_ok = any(
                        isinstance(nd, dict) and str(nd.get("class_type") or "") == "RandomNoise"
                        and isinstance(nd.get("inputs"), dict)
                        and "noise_seed" in nd["inputs"] and not is_link(nd["inputs"]["noise_seed"])
                        for nd in workflow.values()
                    )
                if not seed_ok:
                    unsupported.append("seed")
            if unsupported:
                raise ValueError("工作流不含可覆写的采样器参数: " + ", ".join(unsupported))
            for key in ("steps", "cfg", "sampler_name", "scheduler"):
                if key not in params:
                    continue
                for _, ins in base_inputs:
                    if key in ins and not is_link(ins[key]):
                        ins[key] = params[key]
                params_written[key] = params[key]
            targets = []
            for _, ins in base_inputs:
                if "seed" in ins and not is_link(ins["seed"]):
                    targets.append((ins, "seed"))
                if "noise_seed" in ins and not is_link(ins["noise_seed"]):
                    targets.append((ins, "noise_seed"))
            for nd in workflow.values():
                if isinstance(nd, dict) and str(nd.get("class_type") or "") == "RandomNoise":
                    ins = nd.get("inputs")
                    if isinstance(ins, dict) and "noise_seed" in ins and not is_link(ins["noise_seed"]):
                        targets.append((ins, "noise_seed"))
            for ins, key in targets:
                ins[key] = base_seed + offset
                offset += 1
            if targets:
                params_written["seed"] = base_seed
        else:
            for _, nd in workflow.items():
                if not isinstance(nd, dict):
                    continue
                ins = nd.get("inputs")
                if not isinstance(ins, dict):
                    continue
                if "seed" in ins and not is_link(ins["seed"]):
                    ins["seed"] = base_seed + offset
                    offset += 1
                if "noise_seed" in ins and not is_link(ins["noise_seed"]):
                    ins["noise_seed"] = base_seed + offset
                    offset += 1
            if offset:
                params_written["seed"] = base_seed

        logger.info(f"[ComfyUI] base seed: {base_seed}, updated {offset} seed/noise_seed inputs")
        default_view = self._sampler_view(workflow, base_ids[0]) if base_ids else None
        for key in ("seed", "steps", "cfg", "sampler_name", "scheduler"):
            if key in params_written:
                continue
            value = default_view.get(key) if default_view else None
            if value is not None:
                inherited[key] = value
        info = {"params": params_written, "inherited": inherited}
        return (self.input_id, self.neg_node_id, self.output_id, info, applied_loras)

    def _inject_params(self, workflow, prompt, lora_selections=None, write_prompt=True,
                       apply_lora_selections=False, workflow_file=None):
        """Legacy 3-tuple wrapper around _inject_params_ex."""
        input_id, neg_id, output_id, _info, _loras = self._inject_params_ex(
            workflow, prompt, lora_selections, write_prompt, apply_lora_selections,
            workflow_file=workflow_file,
        )
        return input_id, neg_id, output_id

    def _load_steps_override(self, workflow_file: str = None) -> dict:
        try:
            path = self._resolve_workflow_path(workflow_file)
            sidecar = path.parent / f"{path.stem}.steps.json"
            if not sidecar.exists():
                return {}
            data = self._read_json_file(sidecar)
            if not isinstance(data, dict):
                return {}
            result = {}
            for key, value in data.items():
                if isinstance(value, dict) and "steps" in value:
                    steps = value.get("steps")
                    if _is_number(steps) and steps > 0:
                        result[str(key)] = int(steps)
                elif _is_number(value) and value > 0:
                    result[str(key)] = int(value)
            return result
        except Exception as e:
            logger.warning(f"[ComfyUI] failed to read steps override file: {e}")
            return {}

    def _apply_steps_override(self, workflow: dict, overrides: dict):
        if not overrides:
            return 0
        pb_nodes = {}
        for nid, node_data in workflow.items():
            if isinstance(node_data, dict) and node_data.get("class_type") == "ParameterBreak":
                pb_nodes[str(nid)] = node_data
        if not pb_nodes:
            logger.debug("[ComfyUI] no ParameterBreak nodes detected")
            return 0
        valid_overrides = {}
        for pb_id, steps in overrides.items():
            if pb_id in pb_nodes:
                valid_overrides[pb_id] = steps
            else:
                logger.warning(f"[ComfyUI] override target node {pb_id} not found in current workflow")
        if not valid_overrides:
            return 0
        override_count = 0
        for nid, node_data in workflow.items():
            if not isinstance(node_data, dict):
                continue
            n_inputs = node_data.get("inputs", {})
            if not isinstance(n_inputs, dict):
                continue
            for key in ("steps", "steps_total"):
                if key not in n_inputs:
                    continue
                value = n_inputs[key]
                if isinstance(value, list) and len(value) == 2:
                    ref_node_id = str(value[0])
                    if ref_node_id in valid_overrides:
                        new_steps = valid_overrides[ref_node_id]
                        n_inputs[key] = new_steps
                        override_count += 1
                        logger.debug(f"[ComfyUI] node {nid}.{key}: [{ref_node_id}] -> {new_steps}")
        return override_count

    # ------------------------------------------------------------------
    # dimension / parameter helpers (instance level)
    # ------------------------------------------------------------------
    @staticmethod
    def normalize_generation_params(params):
        """Validate generation params (seed/steps/cfg/sampler_name/scheduler)."""
        return normalize_generation_params(params)

    def validate_dimensions(self, width, height, workflow=None, *, multiple=None):
        """Validate dimensions with this instance's limits and a workflow's latent multiple."""
        step = None
        wf = None
        if multiple is not None:
            try:
                m = int(multiple)
                if m >= 1:
                    step = m
            except (TypeError, ValueError):
                step = None
        if isinstance(workflow, dict):
            wf = workflow
        elif isinstance(workflow, str) and workflow.strip():
            try:
                wf = self._load_workflow(workflow)
            except Exception:
                wf = None
        if step is None and wf is not None:
            graph = self._analyze(wf)
            for nid in graph.get("base_latent_ids") or []:
                node = wf.get(nid)
                ins = node.get("inputs") if isinstance(node, dict) and isinstance(node.get("inputs"), dict) else {}
                m = ins.get("multiple")
                if _is_number(m) and int(m) >= 2:
                    step = int(m)
                    break
        if step is None:
            step = DEFAULT_MULTIPLE
        return validate_dimensions(
            width, height, multiple=step,
            max_side=getattr(self, "max_side", DEFAULT_MAX_SIDE),
            max_pixels=getattr(self, "max_pixels", DEFAULT_MAX_PIXELS),
        )

    def _fit_to_limits(self, width, height):
        """Scale an image-derived size down into this instance's budget (8-aligned)."""
        try:
            w, h = int(width), int(height)
        except (TypeError, ValueError):
            raise ValueError("图片尺寸无效")
        if w <= 0 or h <= 0:
            raise ValueError("图片尺寸无效")
        max_side = int(getattr(self, "max_side", DEFAULT_MAX_SIDE))
        max_pixels = int(getattr(self, "max_pixels", DEFAULT_MAX_PIXELS))
        scale = 1.0
        if max(w, h) > max_side:
            scale = min(scale, max_side / float(max(w, h)))
        if w * h * scale * scale > max_pixels:
            scale = min(scale, math.sqrt(max_pixels / float(w * h)))
        nw = max(DEFAULT_MIN_SIDE, int(w * scale) // 8 * 8)
        nh = max(DEFAULT_MIN_SIDE, int(h * scale) // 8 * 8)
        nw = min(nw, max_side)
        nh = min(nh, max_side)
        if nw % 8:
            nw = max(DEFAULT_MIN_SIDE, (nw // 8) * 8)
        if nh % 8:
            nh = max(DEFAULT_MIN_SIDE, (nh // 8) * 8)
        return validate_dimensions(nw, nh, multiple=8, max_side=max_side, max_pixels=max_pixels)

    @staticmethod
    def _image_dimensions(path):
        try:
            from PIL import Image as PILImage
            with PILImage.open(path) as im:
                w, h = im.size
            return int(w), int(h)
        except Exception:
            return (None, None)

    _ASPECT_RATIO_LABELS = (
        (1, 1, "1:1 (Square)"),
        (2, 3, "2:3 (Portrait Photo)"),
        (3, 2, "3:2 (Photo)"),
        (3, 4, "3:4 (Portrait Standard)"),
        (4, 3, "4:3 (Standard)"),
        (9, 16, "9:16 (Portrait Widescreen)"),
        (16, 9, "16:9 (Widescreen)"),
        (21, 9, "21:9 (Ultrawide)"),
    )

    @classmethod
    def _exact_aspect_ratio(cls, width: int, height: int) -> str:
        if height:
            for a, b, label in cls._ASPECT_RATIO_LABELS:
                if width * b == height * a:
                    return label
        return "自定义"

    # ------------------------------------------------------------------
    # img2img / latent helpers (graph based)
    # ------------------------------------------------------------------
    def _img2img_target_pixels(self, workflow):
        graph = self._analyze(workflow)
        best = None
        for nid in graph.get("base_latent_ids") or []:
            node = workflow.get(nid)
            if not isinstance(node, dict):
                continue
            ins = node.get("inputs") if isinstance(node.get("inputs"), dict) else {}
            w, h = ins.get("width"), ins.get("height")
            if _is_number(w) and _is_number(h) and 0 < w <= 8192 and 0 < h <= 8192:
                px = int(w) * int(h)
                if best is None or px > best:
                    best = px
        return best

    def _prepare_img2img_input(self, image_path, workflow, target_width=None, target_height=None):
        """Return (upload_path, tmp_path).  With explicit target w/h the image is
        resized to that exact size (PIL required); otherwise small images are
        upscaled towards the workflow's base latent pixel count when PIL exists."""
        explicit = bool(target_width and target_height)
        try:
            from PIL import Image as PILImage
        except ImportError:
            if explicit:
                raise ValueError("当前环境缺少 Pillow，无法按指定宽高处理图生图输入")
            return image_path, None
        try:
            with PILImage.open(image_path) as im:
                w, h = im.size
                if explicit:
                    nw, nh = int(target_width), int(target_height)
                    if (w, h) == (nw, nh):
                        return image_path, None
                else:
                    target = self._img2img_target_pixels(workflow)
                    if not target or w * h >= target * 0.9:
                        return image_path, None
                    scale = (target / float(w * h)) ** 0.5
                    nw = max(8, int(round(w * scale / 8.0)) * 8)
                    nh = max(8, int(round(h * scale / 8.0)) * 8)
                up = im.convert("RGB").resize((nw, nh), PILImage.LANCZOS)
                base = getattr(self, "data_dir", None)
                folder = Path(base) if base else Path(tempfile.gettempdir())
                folder.mkdir(parents=True, exist_ok=True)
                tmp = folder / f"redraw_upscale_{os.urandom(4).hex()}.png"
                up.save(tmp, format="PNG")
                logger.info(f"[ComfyUI] img2img 输入预处理：{w}x{h} -> {nw}x{nh}" + ("（指定宽高）" if explicit else ""))
                return str(tmp), tmp
        except ValueError:
            raise
        except Exception as exc:
            if explicit:
                raise ValueError(f"图生图输入图片处理失败：{exc}")
            logger.warning(f"[ComfyUI] img2img 输入预处理失败，使用原图: {exc}")
            return image_path, None

    def _find_native_image_node(self, workflow):
        graph = self._analyze(workflow)
        ids = graph.get("image_input_ids") or []
        if len(ids) == 1:
            return ids[0]
        if len(ids) > 1:
            logger.info(f"[ComfyUI] 工作流含 {len(ids)} 个 LoadImage 节点，退回通用 img2img 改造")
        return None

    @staticmethod
    def _coerce_native_img2img_strict(strict_val) -> bool:
        if strict_val is None:
            return True
        if isinstance(strict_val, str):
            return strict_val.strip().lower() not in ("", "0", "false", "no", "off")
        return bool(strict_val)

    def is_native_img2img_strict(self) -> bool:
        """Read the live strict-mode switch from plugin config (default ON)."""
        conf = getattr(self, "_config", None)
        if isinstance(conf, dict):
            wf_conf = conf.get("workflow_settings", {}) or {}
            if isinstance(wf_conf, dict):
                enabled = self._coerce_native_img2img_strict(
                    wf_conf.get("native_img2img_strict", True)
                )
                self.native_img2img_strict = enabled
                return enabled
        return bool(getattr(self, "native_img2img_strict", True))

    def set_native_img2img_strict(self, enabled: bool) -> bool:
        """Set the live strict-mode switch; the caller persists plugin config."""
        value = bool(enabled)
        conf = getattr(self, "_config", None)
        if isinstance(conf, dict):
            wf_conf = conf.get("workflow_settings")
            if not isinstance(wf_conf, dict):
                wf_conf = {}
                conf["workflow_settings"] = wf_conf
            wf_conf["native_img2img_strict"] = value
        self.native_img2img_strict = value
        return value

    def native_img2img_targets(self, workflow_file=None) -> dict:
        """Strict/native img2img status for entry-layer routing (never raises).

        strict=True: native means the workflow has image input nodes reachable
        through any linked input branch upstream of a base sampler (including
        conditioning/reference/model-adapter branches; text encoders and other
        samplers terminate traversal).
        strict=False: legacy rule (exactly one LoadImage-family node in the workflow).
        """
        strict = self.is_native_img2img_strict()
        try:
            workflow = self._load_workflow(workflow_file)
            graph = self._analyze(workflow)
        except Exception:
            return {"strict": strict, "native": False, "targets": [], "image_input_ids": [], "error": "读取工作流失败"}
        topo = [str(x) for x in (graph.get("native_image_input_ids") or [])]
        all_ids = [str(x) for x in (graph.get("image_input_ids") or [])]
        if strict:
            return {"strict": True, "native": bool(topo), "targets": topo, "image_input_ids": all_ids}
        targets = all_ids[:1] if len(all_ids) == 1 else []
        return {"strict": False, "native": bool(targets), "targets": targets, "image_input_ids": all_ids}

    def _find_vae_node_id(self, workflow):
        """Locate the node that provides the VAE for image encoding."""
        decode_vae = None
        vae_loaders = []
        for nid, node in workflow.items():
            if not isinstance(node, dict):
                continue
            ct = str(node.get("class_type", ""))
            if ct == "VAELoader":
                vae_loaders.append(str(nid))
            if "Decode" not in ct:
                continue
            v = (node.get("inputs") or {}).get("vae")
            if isinstance(v, list) and len(v) == 2:
                decode_vae = str(v[0])
        if decode_vae and decode_vae in workflow:
            return decode_vae
        if vae_loaders:
            return vae_loaders[0]
        return None

    def _denoise_for_advanced(self, value):
        try:
            d = float(value)
        except (TypeError, ValueError):
            d = 0.55
        if not math.isfinite(d):
            d = 0.55
        return max(0.0, min(1.0, d))

    @staticmethod
    def _is_advanced_sampler_node(node):
        """Match standard and custom wrapper classes derived from KSamplerAdvanced."""
        if not isinstance(node, dict):
            return False
        class_type = str(node.get("class_type") or "").strip().lower()
        return "ksampleradvanced" in class_type

    @staticmethod
    def _advanced_start_step(inputs, denoise_val):
        steps = inputs.get("steps")
        try:
            steps = int(steps) if _is_number(steps) and int(steps) > 0 else 20
        except (TypeError, ValueError):
            steps = 20
        if denoise_val >= 1.0:
            start = 0
        else:
            start = int(round((1.0 - denoise_val) * steps))
        return max(0, min(steps, start))

    def _apply_img2img(self, workflow, image_name, denoise):
        """Convert a base txt2img workflow into img2img in place.

        Rewires ONLY base sampler latent_image inputs to a new LoadImage+VAEEncode
        pair; secondary samplers (refiner / hires stages) keep their links.
        KSampler gets denoise; KSamplerAdvanced gets add_noise=enable and
        start_at_step=round((1-d)*steps).  Returns (count, error_message).
        """
        graph = self._analyze(workflow)
        base_ids = graph.get("base_sampler_ids") or []
        if not base_ids:
            return 0, "当前工作流没有可作为首段的 KSampler/KSamplerAdvanced 采样节点，无法改造成图生图"
        vae_id = graph.get("vae_node_id") or self._find_vae_node_id(workflow)
        if not vae_id:
            return 0, "当前工作流找不到 VAE 来源节点（VAELoader 或解码节点的 vae 输入），无法改造成图生图"
        load_id = "comfybot_img_load"
        encode_id = "comfybot_vae_encode"
        while load_id in workflow:
            load_id += "x"
        while encode_id in workflow:
            encode_id += "x"
        workflow[load_id] = {"class_type": "LoadImage", "inputs": {"image": image_name}}
        workflow[encode_id] = {
            "class_type": "VAEEncode",
            "inputs": {"pixels": [load_id, 0], "vae": [vae_id, 0]},
        }
        denoise_val = self._denoise_for_advanced(denoise)
        for sid in base_ids:
            node = workflow.get(sid)
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            inputs["latent_image"] = [encode_id, 0]
            if "denoise" in inputs and not is_link(inputs.get("denoise")):
                inputs["denoise"] = denoise_val
            elif self._is_advanced_sampler_node(node):
                inputs["add_noise"] = "enable"
                inputs["start_at_step"] = self._advanced_start_step(inputs, denoise_val)
                if "noise_seed" not in inputs:
                    inputs["noise_seed"] = random.randint(1, 999999999999999)
        return len(base_ids), None

    def _apply_native_denoise(self, workflow, denoise):
        """Native img2img workflow: write redraw strength into ONLY base samplers."""
        try:
            value = float(denoise)
        except (TypeError, ValueError):
            return 0
        if not math.isfinite(value):
            return 0
        value = max(0.0, min(1.0, value))
        graph = self._analyze(workflow)
        count = 0
        for sid in graph.get("base_sampler_ids") or []:
            node = workflow.get(sid)
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            if "denoise" in inputs and not is_link(inputs.get("denoise")):
                inputs["denoise"] = value
                count += 1
            elif self._is_advanced_sampler_node(node):
                inputs["add_noise"] = "enable"
                inputs["start_at_step"] = self._advanced_start_step(inputs, value)
                count += 1
        return count

    def _inject_native_prompt(self, workflow, prompt):
        """Write an edit instruction into a native image-to-image node."""
        text = str(prompt or "").strip()
        if not text:
            return ""
        for nid, node in workflow.items():
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            class_type = str(node.get("class_type") or "")
            if _is_sampler_class(class_type, inputs) or class_type in ("CLIPTextEncode", "VAEDecode", "VAEEncode"):
                continue
            if not any(key in inputs for key in ("image", "image1", "images", "pixels", "latent_image")):
                continue
            for key in ("prompt", "text", "text_positive"):
                if isinstance(inputs.get(key), str) or (key in inputs and not is_link(inputs.get(key))):
                    inputs[key] = text
                    logger.info(f"[ComfyUI] 原生图生图：描述写入节点 {nid}.{key}（{class_type}）")
                    return str(nid)
        return ""

    async def upload_image(self, image_path):
        """Upload a local image into ComfyUI input dir with a deterministic
        content-hash file name (comfybot_<sha256[:16]><ext>, overwrite=true).
        Returns (server_filename, error_message)."""
        try:
            with open(image_path, "rb") as fp:
                data = fp.read()
        except Exception as e:
            return None, f"读取图片失败: {e}"
        suffix = Path(image_path).suffix.lower()
        if suffix not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
            suffix = ".png"
        digest = hashlib.sha256(data).hexdigest()[:16]
        name = f"comfybot_{digest}{suffix}"
        try:
            async with self._new_client_session() as session:
                base_url = await self._active_url(session)
                form = aiohttp.FormData()
                form.add_field("image", data, filename=name, content_type="application/octet-stream")
                form.add_field("overwrite", "true")
                async with session.post(f"{base_url}/upload/image", data=form) as resp:
                    if getattr(resp, "status", 0) != 200:
                        return None, f"上传图片失败: HTTP {getattr(resp, 'status', '?')}"
                    _, res = await self._read_response_body(resp)
                    if isinstance(res, dict):
                        return res.get("name") or name, None
                    return name, None
        except Exception as e:
            return None, self._record_error(f"上传图片报错: {type(e).__name__}: {e}")

    def _sampler_node_ids(self, workflow):
        ids = []
        for nid, node in workflow.items():
            if not isinstance(node, dict):
                continue
            class_type = str(node.get("class_type", ""))
            inputs = node.get("inputs")
            if isinstance(inputs, dict) and _is_sampler_class(class_type, inputs) and "latent_image" in inputs:
                ids.append(str(nid))
        return ids

    @staticmethod
    def _empty_latent_node_ids(workflow):
        ids = []
        for nid, node in workflow.items():
            if not isinstance(node, dict):
                continue
            class_type = str(node.get("class_type") or "")
            if "Empty" in class_type and "Latent" in class_type:
                ids.append(str(nid))
        return ids

    def _latent_size(self, workflow, width=None, height=None, image_path=None):
        """Size for a freshly created empty latent (validated against limits)."""
        if width is not None or height is not None:
            return self.validate_dimensions(width, height, workflow=workflow)
        if image_path:
            try:
                from PIL import Image as PILImage

                with PILImage.open(image_path) as im:
                    w, h = im.size
                    if w and h:
                        return self._fit_to_limits(w, h)
            except Exception as exc:
                logger.debug(f"[ComfyUI] 0% 力度读取原图尺寸失败，改用工作流默认值: {exc}")
        target_px = self._img2img_target_pixels(workflow)
        max_side = int(getattr(self, "max_side", DEFAULT_MAX_SIDE))
        max_pixels = int(getattr(self, "max_pixels", DEFAULT_MAX_PIXELS))
        if target_px:
            side = int(round(max(256.0, float(target_px) ** 0.5) / 8.0) * 8)
            try:
                return validate_dimensions(side, side, multiple=8, max_side=max_side, max_pixels=max_pixels)
            except ValueError:
                pass
        try:
            return validate_dimensions(1024, 1024, multiple=8, max_side=max_side, max_pixels=max_pixels)
        except ValueError:
            return (min(512, max_side), min(512, max_side))

    async def _latent_class_available(self, session, class_type):
        cached = self._latent_class_cache.get(class_type)
        if cached is not None:
            return cached
        try:
            base_url = await self._active_url(session)
            async with session.get(f"{base_url}/object_info/{quote(str(class_type))}") as resp:
                if getattr(resp, "status", 0) != 200:
                    self._latent_class_cache[class_type] = False
                    return False
                _, data = await self._read_response_body(resp)
                ok = isinstance(data, dict) and bool(data.get(class_type))
                self._latent_class_cache[class_type] = ok
                return ok
        except Exception as exc:
            logger.warning(f"[ComfyUI] 探测节点类 {class_type} 失败，按可用处理: {exc}")
            return None

    _LATENT_CLASS_TABLE = {
        "sd15": ("EmptyLatentImage",),
        "sdxl": ("EmptyLatentImage",),
        "anime": ("EmptyLatentImage", "EmptySD3LatentImage"),
        "anima": ("EmptyLatentImage", "EmptySD3LatentImage"),
        "moss": ("EmptyFlux2LatentImage", "EmptySD3LatentImage", "EmptyLatentImage"),
    }
    _LATENT_CLASS_FALLBACK = ("EmptySD3LatentImage", "EmptyLatentImage", "EmptyFlux2LatentImage")

    _LATENT16_MARKERS = re.compile(
        r"qwen|flux|sd3|krea|hidream|chroma|lumina|kolors|seedream|wan|hunyuan", re.I
    )
    _LATENT4_MARKERS = re.compile(r"sd15|sd1[._-]?5|sdxl|sd[._-]?xl|anything|pony|illustrious|noobai", re.I)

    def _workflow_latent_candidates(self, workflow):
        clues = []
        for node in workflow.values():
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            for key in ("vae_name", "unet_name", "ckpt_name", "model_name"):
                value = inputs.get(key)
                if isinstance(value, str) and value:
                    clues.append(value)
        text = " ".join(clues)
        if not text:
            return None
        if "moss" in text.casefold() or "flux2" in text.casefold():
            return ("EmptyFlux2LatentImage", "EmptySD3LatentImage", "EmptyLatentImage")
        if self._LATENT16_MARKERS.search(text):
            return ("EmptySD3LatentImage", "EmptyFlux2LatentImage", "EmptyLatentImage")
        if self._LATENT4_MARKERS.search(text):
            return ("EmptyLatentImage", "EmptySD3LatentImage")
        return None

    async def _pick_latent_class(self, workflow=None, workflow_file: str = None):
        candidates = None
        if isinstance(workflow, dict):
            candidates = self._workflow_latent_candidates(workflow)
        if not candidates:
            family = self._model_family(self._workflow_label(workflow_file))
            candidates = self._LATENT_CLASS_TABLE.get(family) or self._LATENT_CLASS_FALLBACK
        try:
            async with self._new_client_session(timeout_total=min(getattr(self, "remote_request_timeout", 30), 10)) as session:
                for class_type in candidates:
                    ok = await self._latent_class_available(session, class_type)
                    if ok is None:
                        return class_type
                    if ok:
                        return class_type
        except Exception as exc:
            logger.warning(f"[ComfyUI] 选择空潜空间节点类失败，用默认值: {exc}")
        return candidates[0]

    def _img2img_sampler_ids(self, workflow):
        """Base (first-stage) sampler ids from the graph."""
        graph = self._analyze(workflow)
        ids = graph.get("base_sampler_ids") or []
        if ids:
            return list(ids)
        return self._sampler_node_ids(workflow)

    @staticmethod
    def _latent_source_class(workflow, sampler_id):
        node = workflow.get(str(sampler_id)) or {}
        inputs = node.get("inputs") if isinstance(node, dict) else None
        link = inputs.get("latent_image") if isinstance(inputs, dict) else None
        if not (isinstance(link, list) and len(link) == 2):
            return ""
        source = workflow.get(str(link[0])) or {}
        return str(source.get("class_type") or "") if isinstance(source, dict) else ""

    async def _ensure_txt2img_latent(self, workflow, workflow_file: str = None, width=None,
                                     height=None, image_path=None):
        """Make base sampler(s) start from an empty latent (denoise=0 branch).

        Only base samplers are rewired; secondary stages keep their links.
        Returns (latent_id, error_message).
        """
        graph = self._analyze(workflow)
        base_ids = graph.get("base_sampler_ids") or self._sampler_node_ids(workflow)
        if not base_ids:
            return None, "当前工作流没有 KSampler/KSamplerAdvanced 采样节点，无法按 0% 力度（不重绘）生成"
        empties = list(graph.get("base_latent_ids") or [])
        for eid in self._empty_latent_node_ids(workflow):
            if eid not in empties:
                empties.append(eid)

        def _latent_src(sid):
            node = workflow.get(sid)
            ins = node.get("inputs") if isinstance(node, dict) and isinstance(node.get("inputs"), dict) else {}
            link = ins.get("latent_image")
            src = _link_src(link)
            return src, (workflow.get(src) if src else None) or {}

        targets = []
        for sid in base_ids:
            src, src_node = _latent_src(sid)
            cls = str(src_node.get("class_type") or "") if isinstance(src_node, dict) else ""
            if src and ("Encode" in cls or (graph.get("encode_image_ids") and src in graph.get("encode_image_ids", []))):
                targets.append(sid)
        if not targets:
            targets = [sid for sid in base_ids if _latent_src(sid)[0] not in set(empties)]
        if not targets:
            return (empties[0] if empties else None), None

        latent_id = empties[0] if empties else None
        if latent_id is None:
            w, h = self._latent_size(workflow, width, height, image_path)
            class_type = await self._pick_latent_class(workflow, workflow_file)
            latent_id = "comfybot_empty_latent"
            while latent_id in workflow:
                latent_id += "x"
            workflow[latent_id] = {
                "class_type": class_type,
                "inputs": {"width": w, "height": h, "batch_size": 1},
            }
            logger.info(f"[ComfyUI] 0% 力度补空潜空间节点 {latent_id} ({class_type}) {w}x{h}")
        elif width is not None or height is not None:
            tw, th = self.validate_dimensions(width, height, workflow=workflow)
            node = workflow.get(latent_id)
            ins = node.get("inputs") if isinstance(node, dict) and isinstance(node.get("inputs"), dict) else None
            if ins is not None and _is_number(ins.get("width")) and _is_number(ins.get("height")):
                ins["width"], ins["height"] = tw, th
        for sid in targets:
            node = workflow.get(sid)
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            inputs["latent_image"] = [latent_id, 0]
            if "denoise" in inputs and not is_link(inputs.get("denoise")):
                inputs["denoise"] = 1.0
            elif self._is_advanced_sampler_node(node):
                inputs["add_noise"] = "enable"
                inputs["start_at_step"] = 0
        return latent_id, None

    def _apply_size_override(self, workflow: dict, width: int = None, height: int = None) -> int:
        """Write target size into graph-identified base latent source nodes only
        (never LatentUpscale / sampling-downstream nodes)."""
        graph = self._analyze(workflow)
        latent_ids = [nid for nid in (graph.get("base_latent_ids") or []) if isinstance(workflow.get(nid), dict)]
        if width is not None or height is not None:
            target_w, target_h = self.validate_dimensions(width, height, workflow=workflow)
            source = "指令参数"
        elif getattr(self, "size_override_enabled", False):
            target_w, target_h = validate_dimensions(
                self.size_width, self.size_height, multiple=DEFAULT_MULTIPLE,
                max_side=getattr(self, "max_side", DEFAULT_MAX_SIDE),
                max_pixels=getattr(self, "max_pixels", DEFAULT_MAX_PIXELS),
            )
            source = "配置覆盖"
        else:
            return 0
        updated = 0
        for node_id in latent_ids:
            node = workflow.get(node_id)
            inputs = node.get("inputs") if isinstance(node, dict) else None
            if not isinstance(inputs, dict):
                continue
            w, h = inputs.get("width"), inputs.get("height")
            if not (_is_number(w) and _is_number(h)):
                continue
            step = inputs.get("multiple")
            step = int(step) if _is_number(step) and int(step) >= 2 else DEFAULT_MULTIPLE
            new_w, new_h = validate_dimensions(
                target_w, target_h, multiple=step,
                max_side=getattr(self, "max_side", DEFAULT_MAX_SIDE),
                max_pixels=getattr(self, "max_pixels", DEFAULT_MAX_PIXELS),
            )
            new_ratio = self._exact_aspect_ratio(new_w, new_h)
            inputs["width"] = new_w
            inputs["height"] = new_h
            if new_ratio and isinstance(inputs.get("aspect_ratio"), str):
                inputs["aspect_ratio"] = new_ratio
            updated += 1
            logger.info(
                f"[ComfyUI] size override ({source}): node {node_id} ({node.get('class_type')}) "
                f"{w}x{h} -> {new_w}x{new_h}"
                + (f" aspect_ratio={inputs['aspect_ratio']}" if inputs.get("aspect_ratio") else "")
            )
        return updated

    # ------------------------------------------------------------------
    # HTTP response helpers / submit + poll
    # ------------------------------------------------------------------
    @staticmethod
    def _error_detail(data, text, limit=600):
        parts = []
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                m = err.get("message") or err.get("type") or ""
                d = err.get("details") or ""
                s = str(m).strip()
                if d and str(d).strip() != s:
                    s += f"（{d}）"
                if s:
                    parts.append(s)
            elif isinstance(err, str) and err.strip():
                parts.append(err.strip())
            ne = data.get("node_errors")
            if isinstance(ne, dict):
                for nid, info in list(ne.items())[:5]:
                    if not isinstance(info, dict):
                        continue
                    cls = info.get("class_type") or ""
                    errs = info.get("errors") or []
                    msgs = []
                    if isinstance(errs, list):
                        for e in errs[:3]:
                            if isinstance(e, dict):
                                mm = e.get("message") or e.get("type") or ""
                                dd = e.get("details") or ""
                                msgs.append(str(mm) + (f": {dd}" if dd else ""))
                            elif isinstance(e, str):
                                msgs.append(e)
                    label = f"节点 {nid}" + (f"（{cls}）" if cls else "")
                    parts.append(label + (": " + "; ".join(msgs) if msgs else ""))
        if not parts and text:
            parts.append(str(text).strip()[:200])
        return "；".join(p for p in parts if p)[:limit]

    async def _safe_abort(self, session, prompt_id):
        if not prompt_id:
            return
        try:
            await self.cancel_prompt(prompt_id, session=session)
        except Exception as exc:
            logger.debug(f"[ComfyUI] 定向取消失败 {prompt_id}: {exc}")

    async def _submit_and_poll(self, session, workflow, *, timeout, cancel_event=None,
                               output_id=None, fetch_image=True, timeout_name="生成",
                               progress_callback=None):
        """POST /prompt and monitor via /ws (with automatic /history fallback)."""
        outcome = {"ok": False, "image": None, "error": None, "prompt_id": None, "canceled": False, "entry": None}
        if cancel_event is not None and cancel_event.is_set():
            outcome["canceled"] = True
            outcome["error"] = self.CANCELED_MESSAGE
            return outcome
        base_url = await self._active_url(session)
        client_id = uuid.uuid4().hex
        payload = {"prompt": workflow, "client_id": client_id}
        try:
            async with session.post(f"{base_url}/prompt", json=payload) as resp:
                status = getattr(resp, "status", 0)
                text, data = await self._read_response_body(resp)
        except Exception as exc:
            outcome["error"] = self._record_error(f"连接 ComfyUI 失败: {type(exc).__name__}: {exc}")
            return outcome
        if status != 200:
            detail = self._error_detail(data, text)
            if status == 400:
                error = f"ComfyUI 校验失败（HTTP 400）" + (f": {detail}" if detail else "")
            else:
                error = f"ComfyUI 返回 HTTP {status}" + (f": {detail}" if detail else "")
            outcome["error"] = self._record_error(error)
            return outcome
        if not isinstance(data, dict):
            outcome["error"] = self._record_error(f"ComfyUI 提交响应无法解析: {str(text or '')[:200]}")
            return outcome
        prompt_id = data.get("prompt_id")
        if not prompt_id:
            detail = self._error_detail(data, text)
            error = "ComfyUI 未返回 prompt_id" + (f": {detail}" if detail else "")
            outcome["error"] = self._record_error(error)
            return outcome
        prompt_id = str(prompt_id)
        outcome["prompt_id"] = prompt_id
        self._remember_prompt_id(prompt_id)

        try:
            timeout_val = float(timeout)
        except (TypeError, ValueError):
            timeout_val = float(getattr(self, "gen_timeout", 1800) or 1800)
        deadline = time.monotonic() + max(0.0, timeout_val)
        last_error = None
        ws_done = False
        try:
            ws_res = await watch_prompt_via_ws(
                session, base_url, client_id, prompt_id,
                deadline=deadline, cancel_event=cancel_event,
                workflow=workflow, progress_callback=progress_callback,
            )
            ws_status = ws_res.get("status")
            if ws_status == "canceled":
                await self._safe_abort(session, prompt_id)
                outcome["canceled"] = True
                outcome["error"] = self.CANCELED_MESSAGE
                logger.info(f"[ComfyUI] 任务已取消 prompt_id={prompt_id}")
                return outcome
            if ws_status == "error":
                outcome["error"] = self._record_error(ws_res.get("error") or "工作流执行失败")
                return outcome
            if ws_status == "done":
                ws_done = True
        except Exception:
            ws_done = False

        first_poll = True
        while True:
            if cancel_event is not None and cancel_event.is_set():
                await self._safe_abort(session, prompt_id)
                outcome["canceled"] = True
                outcome["error"] = self.CANCELED_MESSAGE
                logger.info(f"[ComfyUI] 任务已取消 prompt_id={prompt_id}")
                return outcome
            if time.monotonic() >= deadline and not (ws_done and first_poll):
                break
            if first_poll and ws_done:
                first_poll = False
            else:
                first_poll = False
                await asyncio.sleep(0.3 if ws_done else 1)
            try:
                async with session.get(f"{base_url}/history/{quote(prompt_id)}") as h_resp:
                    if getattr(h_resp, "status", 200) != 200:
                        continue
                    _, h_data = await self._read_response_body(h_resp)
            except Exception as exc:
                last_error = exc
                continue
            if not isinstance(h_data, dict) or prompt_id not in h_data:
                continue
            entry = h_data.get(prompt_id) or {}
            if not isinstance(entry, dict):
                entry = {}
            entry_status = entry.get("status") or {}
            if isinstance(entry_status, dict) and entry_status.get("status_str") == "error":
                outcome["error"] = self._record_error(
                    f"工作流执行失败: {str(entry_status.get('messages') or '未知错误')[:400]}"
                )
                return outcome
            outcome["entry"] = entry
            if not fetch_image:
                outcome["ok"] = True
                return outcome
            outputs = entry.get("outputs", {}) or {}
            if not isinstance(outputs, dict):
                outputs = {}
            img_info = None
            if output_id and str(output_id) in outputs:
                node_out = outputs.get(str(output_id))
                if isinstance(node_out, dict):
                    imgs = node_out.get("images") or []
                    if isinstance(imgs, list) and imgs:
                        img_info = imgs[0]
            if not img_info:
                for node_out in outputs.values():
                    if isinstance(node_out, dict) and node_out.get("images"):
                        img_info = node_out["images"][0]
                        break
            if img_info:
                fname = img_info.get("filename", "")
                sfolder = img_info.get("subfolder", "")
                itype = img_info.get("type", "output")
                query = urlencode({"filename": fname, "subfolder": sfolder, "type": itype})
                img_url = f"{base_url}/view?{query}"
                try:
                    async with session.get(img_url) as img_res:
                        if getattr(img_res, "status", 0) == 200:
                            read_fn = getattr(img_res, "read", None)
                            if read_fn is not None:
                                try:
                                    outcome["image"] = await read_fn()
                                except Exception:
                                    _, raw = await self._read_response_body(img_res)
                                    outcome["image"] = raw if isinstance(raw, (bytes, bytearray)) else b""
                            outcome["ok"] = True
                            return outcome
                        outcome["error"] = self._record_error(
                            f"下载图片失败: HTTP {getattr(img_res, 'status', '?')}"
                        )
                        return outcome
                except Exception as exc:
                    outcome["error"] = self._record_error(f"下载图片失败: {type(exc).__name__}: {exc}")
                    return outcome
            outcome["error"] = self._record_error("工作流执行完成，但未找到输出图片")
            return outcome

        await self._safe_abort(session, prompt_id)
        if last_error is not None:
            error = f"请求报错: {type(last_error).__name__}: {last_error}（已请求取消该任务 prompt_id={prompt_id}）"
        elif timeout_name == "生成":
            error = (
                f"生成超时（已等待 {int(timeout_val)} 秒仍未完成，已请求取消该任务；"
                "可在插件配置 workflow_settings.timeout_seconds 调大）"
            )
        else:
            error = f"{timeout_name}超时（已等待 {int(timeout_val)} 秒仍未完成，已请求取消该任务）"
        outcome["error"] = self._record_error(error)
        return outcome

    def _apply_prompt_hints(self, prompt, resolved_loras):
        text = str(prompt or "")
        if not text.strip():
            return "", []
        text2, hints = self._inject_selected_lora_prompt_hints(text, resolved_loras)
        if hints:
            logger.info(f"[ComfyUI] injected LoRA prompt hints: {', '.join(hints)}")
        return text2, hints

    # ------------------------------------------------------------------
    # txt2img / img2img generation
    # ------------------------------------------------------------------
    async def generate_img2img(self, prompt, image_path, denoise=0.55, lora_selections=None,
                               return_metadata=False, workflow_file=None, model_override=None,
                               cancel_event=None, width=None, height=None,
                               apply_lora_selections=False, generation_params=None,
                               progress_callback=None):
        """Generate with an input image; returns (image, error[, metadata]).

        LoRA selections / trigger hints / width-height / generation params all
        apply consistently in native and generic (encode) branches and at both
        denoise==0 and denoise>0.  Width/height (explicit or size override) resize
        the input image for denoise>0 and rewrite base latent nodes for denoise==0.
        """
        started = time.monotonic()
        metadata = {
            "models": [], "prompt_id": None, "elapsed": 0.0, "mode": None,
            "denoise": None, "size": {"width": None, "height": None}, "loras": [], "params": {},
        }

        def _result(image, error):
            metadata["elapsed"] = round(time.monotonic() - started, 3)
            if error:
                metadata["error"] = error
            return (image, error, metadata) if return_metadata else (image, error)

        try:
            resolved_wf = self._resolve_workflow_path(workflow_file)
        except ValueError as exc:
            return _result(None, self._record_error(str(exc)))
        metadata["workflow"] = resolved_wf.name
        try:
            workflow = self._load_workflow(workflow_file)
        except Exception as exc:
            return _result(None, str(exc))
        graph = self._analyze(workflow)
        strict_mode = self.is_native_img2img_strict()
        strict_targets = [str(n) for n in (graph.get("native_image_input_ids") or [])]
        if strict_mode and strict_targets:
            # Strict native img2img: ONLY replace the uploaded image in the
            # topologically reachable native image input nodes.  Every workflow
            # prompt/denoise/seed/steps/cfg value and every link stays untouched.
            metadata["mode"] = "native_strict"
            metadata["strict"] = True
            metadata["native_image_nodes"] = list(strict_targets)
            ignored = {}
            raw_prompt = "" if prompt is None else str(prompt)
            if raw_prompt.strip():
                ignored["prompt"] = raw_prompt[:200]
            if denoise is not None:
                ignored["denoise"] = denoise
            if lora_selections:
                ignored["loras"] = True
            if generation_params:
                ignored["generation_params"] = generation_params
            if width is not None or height is not None:
                ignored["size"] = {"width": width, "height": height}
            if model_override:
                ignored["model_override"] = True
            metadata["ignored"] = ignored
            for nid in strict_targets:
                node = workflow.get(nid)
                if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
                    return _result(None, self._record_error(
                        f"严格原生图生图失败：图像输入节点 {nid} 缺少可写入的 inputs"))
                if "image" not in node["inputs"] or is_link(node["inputs"].get("image")):
                    return _result(None, self._record_error(
                        f"严格原生图生图失败：图像输入节点 {nid} 的 image 不是可写的图像文件输入，无法填入本次上传图像"))
            if not image_path:
                return _result(None, self._record_error("严格原生图生图失败：缺少本次上传的图像"))
            if cancel_event is not None and cancel_event.is_set():
                return _result(None, self.CANCELED_MESSAGE)
            up_name, err = await self.upload_image(image_path)
            if not up_name:
                return _result(None, err)
            for nid in strict_targets:
                workflow[nid]["inputs"]["image"] = up_name
            metadata["upload_name"] = up_name
            metadata["denoise"] = None
            metadata["models"] = self._extract_generation_models(workflow)
            size_now = self._base_size(workflow)
            metadata["size"] = size_now if size_now.get("width") is not None else {"width": None, "height": None}
            logger.info(
                f"[ComfyUI] img2img: native_strict 只替换图像输入节点 {strict_targets} -> {up_name}；"
                "工作流自带提示词/denoise/seed 等全部保留，忽略用户提示词/重绘力度/参数")
            if cancel_event is not None and cancel_event.is_set():
                return _result(None, self.CANCELED_MESSAGE)
            try:
                session_cm = self._new_client_session()
            except Exception as exc:
                return _result(None, self._record_error(f"连接 ComfyUI 失败: {exc}"))
            effective_output_id = getattr(self, "output_id", None) or None
            async with session_cm as session:
                outcome = await self._submit_and_poll(
                    session, workflow, timeout=getattr(self, "gen_timeout", 1800),
                    cancel_event=cancel_event, output_id=effective_output_id, fetch_image=True,
                    progress_callback=progress_callback,
                )
            if outcome.get("prompt_id"):
                metadata["prompt_id"] = outcome["prompt_id"]
            if outcome.get("ok"):
                return _result(outcome.get("image"), None)
            return _result(None, outcome.get("error") or "图生图失败")
        if model_override:
            try:
                self._apply_model_override(workflow, model_override)
            except ValueError as exc:
                return _result(None, str(exc))
            metadata["model_override"] = dict(model_override)

        try:
            denoise_value = float(denoise)
        except (TypeError, ValueError):
            return _result(None, "重绘力度必须为 0..1 的数值")
        if not math.isfinite(denoise_value):
            return _result(None, "重绘力度必须为 0..1 的有限数值")
        denoise_value = min(1.0, max(0.0, denoise_value))
        metadata["denoise"] = denoise_value

        try:
            params = normalize_generation_params(generation_params)
        except ValueError as exc:
            return _result(None, self._record_error(str(exc)))

        explicit_size = width is not None or height is not None
        target_w = target_h = None
        if explicit_size:
            try:
                target_w, target_h = self.validate_dimensions(width, height, workflow=workflow)
            except ValueError as exc:
                return _result(None, self._record_error(str(exc)))

        graph = self._analyze(workflow)
        image_ids = graph.get("image_input_ids") or []
        # Strict mode uses the topologically reachable native branch above; a
        # workflow with no reachable native image input falls back to the generic
        # encode branch instead of guessing from any single LoadImage node.
        native_image_id = image_ids[0] if (len(image_ids) == 1 and not strict_mode) else None

        if cancel_event is not None and cancel_event.is_set():
            return _result(None, self.CANCELED_MESSAGE)

        allow_lora = getattr(self, "lora_control_enabled", False) or bool(apply_lora_selections)
        try:
            resolved_loras = (
                self.resolve_lora_selections(lora_selections, workflow_file)
                if allow_lora and lora_selections else []
            )
        except Exception as exc:
            logger.warning(f"[ComfyUI] resolve LoRA selections failed: {exc}")
            resolved_loras = []

        pinfo = {"params": {}, "inherited": {}}
        applied_loras = []
        effective_output_id = getattr(self, "output_id", None) or None
        upload_name = None
        try:
            if denoise_value <= 0:
                if native_image_id:
                    metadata["mode"] = "native"
                    if cancel_event is not None and cancel_event.is_set():
                        return _result(None, self.CANCELED_MESSAGE)
                    up_name, err = await self.upload_image(image_path)
                    if not up_name:
                        return _result(None, err)
                    upload_name = up_name
                    node = workflow.get(native_image_id)
                    if isinstance(node, dict):
                        node.setdefault("inputs", {})["image"] = up_name
                    _, _, effective_output_id, pinfo, applied_loras = self._inject_params_ex(
                        workflow, None, resolved_loras, write_prompt=False,
                        apply_lora_selections=bool(apply_lora_selections),
                        workflow_file=workflow_file, generation_params=params,
                    )
                    p2, _hints = self._apply_prompt_hints(prompt, resolved_loras)
                    if p2.strip():
                        clean_prompt, _removed = self._strip_negative_tags(workflow, p2)
                        self._inject_native_prompt(workflow, clean_prompt)
                else:
                    metadata["mode"] = "txt"
                    p2, _hints = self._apply_prompt_hints(prompt, resolved_loras)
                    prompt_arg = p2 if p2.strip() else None
                    _, _, effective_output_id, pinfo, applied_loras = self._inject_params_ex(
                        workflow, prompt_arg, resolved_loras, write_prompt=True,
                        apply_lora_selections=bool(apply_lora_selections),
                        workflow_file=workflow_file, generation_params=params,
                    )
                latent_id, latent_err = await self._ensure_txt2img_latent(
                    workflow, workflow_file, width=target_w, height=target_h, image_path=image_path
                )
                if latent_err:
                    return _result(None, latent_err)
                try:
                    updated = self._apply_size_override(workflow, target_w, target_h)
                except ValueError as exc:
                    return _result(None, self._record_error(str(exc)))
                if explicit_size and updated == 0:
                    return _result(None, "当前工作流不支持自定义宽高（没有可覆写的基础潜空间节点）")
                logger.info(
                    f"[ComfyUI] img2img: denoise=0 不重绘（mode={metadata['mode']}），采样器改用空潜空间 {latent_id}"
                )
            else:
                metadata["mode"] = "native" if native_image_id else "encode"
                if explicit_size:
                    resize_target = (target_w, target_h)
                elif getattr(self, "size_override_enabled", False):
                    try:
                        resize_target = validate_dimensions(
                            self.size_width, self.size_height, multiple=DEFAULT_MULTIPLE,
                            max_side=getattr(self, "max_side", DEFAULT_MAX_SIDE),
                            max_pixels=getattr(self, "max_pixels", DEFAULT_MAX_PIXELS),
                        )
                    except ValueError as exc:
                        return _result(None, self._record_error(str(exc)))
                else:
                    resize_target = None
                if cancel_event is not None and cancel_event.is_set():
                    return _result(None, self.CANCELED_MESSAGE)
                try:
                    if resize_target:
                        upload_src, upscale_tmp = self._prepare_img2img_input(
                            image_path, workflow,
                            target_width=resize_target[0], target_height=resize_target[1],
                        )
                    else:
                        upload_src, upscale_tmp = self._prepare_img2img_input(image_path, workflow)
                except ValueError as exc:
                    return _result(None, self._record_error(str(exc)))
                src_size = self._image_dimensions(upload_src)
                try:
                    up_name, err = await self.upload_image(upload_src)
                finally:
                    if upscale_tmp:
                        try:
                            os.remove(upscale_tmp)
                        except OSError:
                            pass
                if not up_name:
                    return _result(None, err)
                upload_name = up_name
                if src_size[0] and src_size[1]:
                    metadata["size"] = {"width": src_size[0], "height": src_size[1]}
                if native_image_id:
                    node = workflow.get(native_image_id)
                    if isinstance(node, dict):
                        node.setdefault("inputs", {})["image"] = up_name
                    logger.info(f"[ComfyUI] img2img: 原生模式，图片填入 LoadImage 节点 {native_image_id}")
                    _, _, effective_output_id, pinfo, applied_loras = self._inject_params_ex(
                        workflow, None, resolved_loras, write_prompt=False,
                        apply_lora_selections=bool(apply_lora_selections),
                        workflow_file=workflow_file, generation_params=params,
                    )
                    p2, _hints = self._apply_prompt_hints(prompt, resolved_loras)
                    if p2.strip():
                        clean_prompt, _removed = self._strip_negative_tags(workflow, p2)
                        self._inject_native_prompt(workflow, clean_prompt)
                    applied = self._apply_native_denoise(workflow, denoise_value)
                    if applied <= 0:
                        return _result(None, "当前工作流没有可应用重绘力度的首段采样节点（KSampler/KSamplerAdvanced）")
                    logger.info(f"[ComfyUI] img2img: 原生模式 denoise={denoise_value} 写入 {applied} 个首段采样节点")
                else:
                    p2, _hints = self._apply_prompt_hints(prompt, resolved_loras)
                    prompt_arg = p2 if p2.strip() else None
                    _, _, effective_output_id, pinfo, applied_loras = self._inject_params_ex(
                        workflow, prompt_arg, resolved_loras, write_prompt=True,
                        apply_lora_selections=bool(apply_lora_selections),
                        workflow_file=workflow_file, generation_params=params,
                    )
                    sampler_count, conv_err = self._apply_img2img(workflow, up_name, denoise_value)
                    if conv_err:
                        return _result(None, conv_err)
                    logger.info(f"[ComfyUI] img2img: uploaded={up_name} denoise={denoise_value} samplers={sampler_count}")
        except ValueError as exc:
            return _result(None, self._record_error(str(exc)))

        metadata["upload_name"] = upload_name
        metadata["loras"] = self._format_lora_metadata(resolved_loras, applied_loras)
        metadata["params"] = dict(pinfo.get("params") or {})
        metadata["params"]["inherited"] = dict(pinfo.get("inherited") or {})
        metadata["models"] = self._extract_generation_models(workflow)
        size_now = self._base_size(workflow)
        if size_now.get("width") is not None:
            metadata["size"] = size_now
        elif metadata.get("size") is None:
            metadata["size"] = {"width": None, "height": None}

        if cancel_event is not None and cancel_event.is_set():
            return _result(None, self.CANCELED_MESSAGE)
        try:
            session_cm = self._new_client_session()
        except Exception as exc:
            return _result(None, self._record_error(f"连接 ComfyUI 失败: {exc}"))
        async with session_cm as session:
            outcome = await self._submit_and_poll(
                session, workflow, timeout=getattr(self, "gen_timeout", 1800), cancel_event=cancel_event,
                output_id=effective_output_id, fetch_image=True, progress_callback=progress_callback,
            )
        if outcome.get("prompt_id"):
            metadata["prompt_id"] = outcome["prompt_id"]
        if outcome.get("ok"):
            return _result(outcome.get("image"), None)
        return _result(None, outcome.get("error") or "图生图失败")

    async def generate(self, prompt, lora_selections=None, img_width=None, img_height=None,
                       apply_lora_selections=False, return_metadata=False, cancel_event=None,
                       generation_params=None, progress_callback=None, negative_extra=None):
        """Generate an image with the current workflow (txt2img).

        generation_params (seed/steps/cfg/sampler_name/scheduler) are validated
        and applied to BASE samplers only; secondary stages keep their values.
        """
        started = time.monotonic()
        metadata = {
            "models": [], "prompt_id": None, "elapsed": 0.0, "mode": "txt", "denoise": 1.0,
            "size": {"width": None, "height": None}, "loras": [], "params": {},
        }

        def _result(image, error):
            metadata["elapsed"] = round(time.monotonic() - started, 3)
            if error:
                metadata["error"] = error
            return (image, error, metadata) if return_metadata else (image, error)

        try:
            metadata["workflow"] = self._resolve_workflow_path().name
        except Exception:
            metadata["workflow"] = str(getattr(self, "wf_filename", "") or "")
        try:
            workflow = self._load_workflow()
        except Exception as exc:
            return _result(None, str(exc))
        if self.is_native_img2img_strict():
            graph = self._analyze(workflow)
            image_nodes = [str(x) for x in (graph.get("image_input_ids") or [])]
            if image_nodes:
                ids_text = "、".join(image_nodes)
                msg = (
                    f"当前工作流「{metadata.get('workflow') or ''}」包含原生图像输入节点（{ids_text}），"
                    "严格原生图生图模式下禁止用于文生图。请先切换到不含图像输入节点的文生图工作流，"
                    "或在插件配置 workflow_settings 中关闭 native_img2img_strict（严格原生图生图）开关后重试。"
                )
                metadata["native_image_nodes"] = image_nodes
                metadata["blocked"] = "txt2img_requires_no_native_image_input"
                return _result(None, self._record_error(msg))
        try:
            params = normalize_generation_params(generation_params)
            if img_width is not None or img_height is not None:
                img_width, img_height = self.validate_dimensions(img_width, img_height, workflow=workflow)
        except ValueError as exc:
            return _result(None, self._record_error(str(exc)))

        allow_lora = getattr(self, "lora_control_enabled", False) or bool(apply_lora_selections)
        resolved_loras = []
        if allow_lora and lora_selections:
            try:
                resolved_loras = self.resolve_lora_selections(lora_selections)
            except Exception as exc:
                logger.warning(f"[ComfyUI] resolve LoRA selections failed: {exc}")
                resolved_loras = []
        prompt_text, _hints = self._apply_prompt_hints(str(prompt or ""), resolved_loras)
        try:
            _, _, effective_output_id, pinfo, applied_loras = self._inject_params_ex(
                workflow, prompt_text, resolved_loras, write_prompt=True,
                apply_lora_selections=bool(apply_lora_selections), generation_params=params,
                negative_extra=negative_extra,
            )
            updated = self._apply_size_override(workflow, img_width, img_height)
        except ValueError as exc:
            return _result(None, self._record_error(str(exc)))
        if (img_width is not None or img_height is not None) and updated == 0:
            return _result(None, self._record_error("当前工作流不支持自定义宽高（没有可覆写的基础潜空间节点）"))

        metadata["loras"] = self._format_lora_metadata(resolved_loras, applied_loras)
        metadata["params"] = dict(pinfo.get("params") or {})
        metadata["params"]["inherited"] = dict(pinfo.get("inherited") or {})
        metadata["models"] = self._extract_generation_models(workflow)
        metadata["size"] = self._base_size(workflow)

        if cancel_event is not None and cancel_event.is_set():
            return _result(None, self.CANCELED_MESSAGE)
        try:
            session_cm = self._new_client_session()
        except Exception as exc:
            return _result(None, self._record_error(f"连接 ComfyUI 失败: {exc}"))
        async with session_cm as session:
            outcome = await self._submit_and_poll(
                session, workflow, timeout=getattr(self, "gen_timeout", 1800), cancel_event=cancel_event,
                output_id=effective_output_id, fetch_image=True, progress_callback=progress_callback,
            )
        if outcome.get("prompt_id"):
            metadata["prompt_id"] = outcome["prompt_id"]
        if outcome.get("ok"):
            return _result(outcome.get("image"), None)
        return _result(None, outcome.get("error") or "生成失败")

    # ------------------------------------------------------------------
    # tag reverse
    # ------------------------------------------------------------------
    CANCELED_MESSAGE = "已停止本次任务"
    TAG_REVERSE_CLASSIFIER = "DanbooruTagClassifier"
    TAG_REVERSE_TAGGER = "WD14TaggerPlus"
    TAG_REVERSE_PAUSE_CLASSES = ("DanbooruTextPassthrough",)
    TAG_REVERSE_CATEGORIES = (
        ("all", "全部标签", 0),
        ("quality", "质量/元标签", 1),
        ("count", "计数标签", 2),
        ("character", "角色标签", 3),
        ("series", "系列标签", 4),
        ("artist", "画师标签", 5),
        ("body", "身体特征标签", 6),
        ("clothing", "服装标签", 7),
        ("pose", "姿势标签", 8),
        ("expression", "表情标签", 9),
        ("background", "背景标签", 10),
        ("accessory", "配饰标签", 11),
        ("other", "其他标签", 12),
        ("uncategorized", "未分类标签", 13),
    )

    @staticmethod
    def _find_first_node_id(workflow, class_type):
        for node_id, node in workflow.items():
            if isinstance(node, dict) and str(node.get("class_type", "")) == str(class_type):
                return str(node_id)
        return None

    def _collect_pause_node_ids(self, workflow):
        ids = []
        for node_id, node in workflow.items():
            if not isinstance(node, dict):
                continue
            if str(node.get("class_type", "")) in self.TAG_REVERSE_PAUSE_CLASSES:
                ids.append(str(node_id))
        return ids

    @staticmethod
    def _prune_dependent_nodes(workflow, root_ids):
        removed = {str(x) for x in root_ids if str(x) in workflow}
        changed = True
        while changed:
            changed = False
            for node_id, node in list(workflow.items()):
                if node_id in removed or not isinstance(node, dict):
                    continue
                inputs = node.get("inputs")
                if not isinstance(inputs, dict):
                    continue
                for value in inputs.values():
                    ref = ComfyUI._ref_node_id(value)
                    if ref is not None and str(ref) in removed:
                        removed.add(node_id)
                        changed = True
                        break
        for node_id in removed:
            workflow.pop(node_id, None)
        return sorted(removed)

    def _tag_reverse_plan(self, workflow, classifier_id):
        if classifier_id:
            plan = [
                (f"comfybot_tagcat_{index}", key, label, index)
                for key, label, index in self.TAG_REVERSE_CATEGORIES
            ]
            return plan, None
        tagger_id = self._find_first_node_id(workflow, self.TAG_REVERSE_TAGGER)
        if not tagger_id:
            return [], "反推工作流里没有 WD14TaggerPlus 或 DanbooruTagClassifier 节点"
        return [("comfybot_tagcat_0", "all", "全部标签", 0)], None

    @staticmethod
    def _parse_tagcat_outputs(outputs, plan):
        categories = []
        for node_id, key, label in plan:
            out = outputs.get(node_id) or {}
            text = ""
            values = out.get("text") if isinstance(out, dict) else None
            if isinstance(values, list) and values:
                text = str(values[0] or "")
            elif isinstance(values, str):
                text = values
            tags = [t.strip() for t in re.split(r",\s*", text) if t.strip()]
            categories.append({"key": key, "label": label, "tags": tags, "text": text.strip()})
        return categories

    async def generate_tag_reverse(self, image_path, workflow_file=None, enable_api_query=None,
                                   timeout_seconds=None, cancel_event=None, api_query=None):
        """Reverse-tag a local image; returns (payload, error).

        payload keeps legacy keys (workflow/image/prompt_id/elapsed/removed_nodes/
        categories/tags) and adds api_query + upload_name.
        """
        wf_name = str(workflow_file or getattr(self, "tag_reverse_workflow", "") or "wd_reverse_api.json").strip()
        try:
            wf_path = self._resolve_workflow_path(wf_name)
        except ValueError as exc:
            return (None, self._record_error(str(exc)))
        if not wf_path.exists():
            return (None, f"反推工作流不存在: {wf_path}")
        try:
            workflow = self._read_json_file(wf_path)
        except Exception as e:
            return (None, f"读取反推工作流失败: {e}")
        if not isinstance(workflow, dict) or not workflow:
            return (None, "反推工作流内容为空或不是 API 格式 JSON")
        image_node_id = self._find_first_node_id(workflow, "LoadImage")
        if not image_node_id:
            return (None, "反推工作流里没有 LoadImage 节点，无法接收图片")

        if api_query is not None:
            effective_api_query = bool(api_query)
        elif enable_api_query is not None:
            effective_api_query = bool(enable_api_query)
        else:
            effective_api_query = bool(getattr(self, "tag_reverse_enable_api_query", False))

        start = time.monotonic()
        if cancel_event is not None and cancel_event.is_set():
            return (None, self.CANCELED_MESSAGE)
        server_name, up_err = await self.upload_image(str(image_path))
        if up_err or not server_name:
            return (None, up_err or "上传图片失败")
        node = workflow.get(image_node_id)
        if not isinstance(node, dict):
            return (None, "反推工作流的 LoadImage 节点结构异常")
        node.setdefault("inputs", {})["image"] = server_name

        classifier_id = self._find_first_node_id(workflow, self.TAG_REVERSE_CLASSIFIER)
        if classifier_id:
            node_inputs = workflow[classifier_id].setdefault("inputs", {})
            node_inputs["启用API查询"] = bool(effective_api_query)
            node_inputs.setdefault("使用本地数据库", True)
            node_inputs.setdefault("分类模式", "D站模式")

        removed = self._prune_dependent_nodes(workflow, self._collect_pause_node_ids(workflow))
        if removed:
            logger.info(f"[ComfyUI] 反推已剪掉暂停节点及其下游: {', '.join(removed)}")
        plan, plan_err = self._tag_reverse_plan(workflow, classifier_id)
        if plan_err:
            return (None, plan_err)
        source_id = classifier_id or self._find_first_node_id(workflow, self.TAG_REVERSE_TAGGER)
        parsed_plan = []
        for node_id, key, label, index in plan:
            workflow[node_id] = {
                "inputs": {"source": [source_id, int(index)]},
                "class_type": "PreviewAny",
                "_meta": {"title": f"TAGCAT::{label}"},
            }
            parsed_plan.append((node_id, key, label))

        try:
            limit = float(timeout_seconds) if timeout_seconds is not None else float(
                getattr(self, "tag_reverse_timeout", 600) or getattr(self, "gen_timeout", 600) or 600
            )
        except (TypeError, ValueError):
            limit = float(getattr(self, "tag_reverse_timeout", 600) or 600)
        if not math.isfinite(limit) or limit <= 0:
            limit = float(getattr(self, "tag_reverse_timeout", 600) or 600)

        if cancel_event is not None and cancel_event.is_set():
            return (None, self.CANCELED_MESSAGE)
        try:
            session_cm = self._new_client_session()
        except Exception as exc:
            return (None, self._record_error(f"连接 ComfyUI 失败: {exc}"))
        async with session_cm as session:
            outcome = await self._submit_and_poll(
                session, workflow, timeout=limit, cancel_event=cancel_event,
                fetch_image=False, timeout_name="反推",
            )
        if not outcome.get("ok"):
            return (None, outcome.get("error") or "反推失败")
        entry = outcome.get("entry") or {}
        outputs = entry.get("outputs", {}) or {}
        if not isinstance(outputs, dict):
            outputs = {}
        categories = self._parse_tagcat_outputs(outputs, parsed_plan)
        if not any(item["tags"] for item in categories):
            for node_out in outputs.values():
                values = node_out.get("text") if isinstance(node_out, dict) else None
                raw = ""
                if isinstance(values, list) and values:
                    raw = str(values[0] or "")
                elif isinstance(values, str):
                    raw = values
                if raw.strip():
                    categories = [{
                        "key": "all", "label": "全部标签",
                        "tags": [t.strip() for t in re.split(r",\s*", raw) if t.strip()],
                        "text": raw.strip(),
                    }]
                    break
        payload = {
            "workflow": wf_path.name,
            "image": server_name,
            "upload_name": server_name,
            "prompt_id": outcome.get("prompt_id"),
            "elapsed": round(time.monotonic() - start, 2),
            "removed_nodes": removed,
            "categories": categories,
            "tags": categories[0]["tags"] if categories else [],
            "api_query": bool(effective_api_query),
        }
        return (payload, None)

    # ------------------------------------------------------------------
    # queue / system status / targeted cancel
    # ------------------------------------------------------------------
    @staticmethod
    def _queue_ids(items):
        ids = []
        if not isinstance(items, (list, tuple)):
            return ids
        for item in items:
            pid = None
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                pid = item[1]
            elif isinstance(item, dict):
                pid = item.get("prompt_id")
            if pid not in (None, ""):
                ids.append(str(pid))
        return ids

    @staticmethod
    def _empty_queue(error=""):
        return {
            "online": False, "running": 0, "pending": 0, "running_ids": [], "pending_ids": [],
            "own_running": 0, "own_pending": 0, "error": error,
        }

    async def _read_queue_from_session(self, session):
        base_url = await self._active_url(session)
        async with session.get(f"{base_url}/queue") as resp:
            if getattr(resp, "status", 0) != 200:
                return None, f"读取队列失败: HTTP {getattr(resp, 'status', '?')}"
            _, data = await self._read_response_body(resp)
        if not isinstance(data, dict):
            return None, "读取队列失败: 返回内容无法解析"
        running_raw = data.get("queue_running") or []
        pending_raw = data.get("queue_pending") or []
        running_ids = self._queue_ids(running_raw)
        pending_ids = self._queue_ids(pending_raw)
        running_n = max(len(running_ids), len(running_raw) if isinstance(running_raw, list) else 0)
        pending_n = max(len(pending_ids), len(pending_raw) if isinstance(pending_raw, list) else 0)
        known = set(getattr(self, "_known_prompt_ids", None) or ())
        return {
            "online": True,
            "running": running_n,
            "pending": pending_n,
            "running_ids": running_ids,
            "pending_ids": pending_ids,
            "own_running": sum(1 for pid in running_ids if pid in known),
            "own_pending": sum(1 for pid in pending_ids if pid in known),
            "error": "",
        }, None

    async def get_remote_queue(self, session=None) -> dict:
        """GET /queue -> counts and own-task counts.  Never raises."""
        async def _run(sess):
            try:
                info, err = await self._read_queue_from_session(sess)
                if err:
                    return self._empty_queue(self._record_error(err))
                return info
            except Exception as exc:
                return self._empty_queue(self._record_error(f"读取 ComfyUI 队列失败: {type(exc).__name__}: {exc}"))

        if session is not None:
            return await _run(session)
        try:
            async with self._new_client_session(timeout_total=min(getattr(self, "remote_request_timeout", 30), 5)) as sess:
                return await _run(sess)
        except Exception as exc:
            return self._empty_queue(self._record_error(f"读取 ComfyUI 队列失败: {type(exc).__name__}: {exc}"))

    async def get_system_status(self) -> dict:
        """GET /system_stats + /queue (<=5s each).  Never raises."""
        result = {
            "online": False, "version": "",
            "system": {
                "os": None, "python_version": None, "pytorch_version": None,
                "ram_total": None, "ram_free": None, "comfyui_version": None,
            },
            "devices": [],
            "queue": self._empty_queue(),
            "recent_errors": [],
            "error": "",
        }
        timeout = min(getattr(self, "remote_request_timeout", 30), 5)
        stats_error = ""
        try:
            async with self._new_client_session(timeout_total=timeout) as session:
                base_url = await self._active_url(session)
                try:
                    async with session.get(f"{base_url}/system_stats") as resp:
                        status = getattr(resp, "status", 0)
                        if status == 200:
                            _, data = await self._read_response_body(resp)
                            if isinstance(data, dict):
                                sys_conf = data.get("system") if isinstance(data.get("system"), dict) else {}
                                system = result["system"]
                                system["os"] = sys_conf.get("os")
                                system["python_version"] = sys_conf.get("python_version")
                                system["pytorch_version"] = sys_conf.get("pytorch_version")
                                system["ram_total"] = sys_conf.get("ram_total")
                                system["ram_free"] = sys_conf.get("ram_free")
                                system["comfyui_version"] = sys_conf.get("comfyui_version")
                                result["version"] = str(sys_conf.get("comfyui_version") or "")
                                devices = []
                                raw_devices = data.get("devices") if isinstance(data.get("devices"), list) else []
                                for idx, dev in enumerate(raw_devices):
                                    if not isinstance(dev, dict):
                                        continue
                                    devices.append({
                                        "index": dev.get("index", idx),
                                        "name": dev.get("name"),
                                        "type": dev.get("type"),
                                        "vram_total": dev.get("vram_total"),
                                        "vram_free": dev.get("vram_free"),
                                    })
                                result["devices"] = devices
                                result["online"] = True
                            else:
                                stats_error = "system_stats 返回无法解析"
                        else:
                            stats_error = f"system_stats 返回 HTTP {status}"
                except Exception as exc:
                    stats_error = f"{type(exc).__name__}: {exc}"
                try:
                    queue_info = await self.get_remote_queue(session=session)
                except Exception as exc:
                    queue_info = self._empty_queue(f"{type(exc).__name__}: {exc}")
                result["queue"] = queue_info
                if queue_info.get("online"):
                    result["online"] = True
                elif not stats_error:
                    stats_error = queue_info.get("error") or "ComfyUI 未响应"
        except Exception as exc:
            stats_error = f"{type(exc).__name__}: {exc}"
            result["queue"] = self._empty_queue(str(exc))

        if not result["online"]:
            result["error"] = self._record_error(f"无法连接 ComfyUI: {stats_error or '服务未响应'}")
        elif stats_error and not result["version"]:
            result["error"] = self._redact(stats_error)
        result["recent_errors"] = list(getattr(self, "_recent_errors", None) or [])[-10:]
        return result

    async def _cancel_prompt_with_session(self, session, pid):
        try:
            base_url = await self._active_url(session)
            info, err = await self._read_queue_from_session(session)
            if err:
                self._record_error(err)
                return False
            running_ids = info.get("running_ids") or []
            pending_ids = info.get("pending_ids") or []
            # history check: already finished -> no-op
            try:
                async with session.get(f"{base_url}/history/{quote(pid)}") as h_resp:
                    if getattr(h_resp, "status", 200) == 200:
                        _, h_data = await self._read_response_body(h_resp)
                        if isinstance(h_data, dict) and pid in h_data:
                            hist = h_data.get(pid) or {}
                            st = (hist.get("status") or {}) if isinstance(hist, dict) else {}
                            status_str = st.get("status_str") if isinstance(st, dict) else ""
                            if status_str in ("success", "error") and pid not in running_ids:
                                return False
            except Exception:
                pass
            if pid in running_ids:
                async with session.post(f"{base_url}/interrupt", json={"prompt_id": pid}) as resp:
                    await self._drain_response(resp)
                    return getattr(resp, "status", 0) == 200
            if pid in pending_ids:
                async with session.post(f"{base_url}/queue", json={"delete": [pid]}) as resp:
                    await self._drain_response(resp)
                    return getattr(resp, "status", 0) == 200
            return False
        except Exception as exc:
            self._record_error(f"取消任务失败 {pid}: {type(exc).__name__}: {exc}")
            return False

    async def cancel_prompt(self, prompt_id, session=None) -> bool:
        """Targeted cancel: never sends a global (empty-body) /interrupt.

        running -> POST /interrupt {"prompt_id": pid}; pending -> POST /queue
        {"delete": [pid]}; already finished or unknown -> no-op False. Never raises.
        """
        pid = str(prompt_id or "").strip()
        if not pid:
            return False
        if session is not None:
            try:
                return await self._cancel_prompt_with_session(session, pid)
            except Exception as exc:
                self._record_error(f"取消任务失败 {pid}: {type(exc).__name__}: {exc}")
                return False
        try:
            async with self._new_client_session(timeout_total=min(getattr(self, "remote_request_timeout", 30), 10)) as sess:
                return await self._cancel_prompt_with_session(sess, pid)
        except Exception as exc:
            self._record_error(f"取消任务失败 {pid}: {type(exc).__name__}: {exc}")
            return False

    async def _abort_prompt(self, session, prompt_id: str) -> None:
        """Legacy wrapper: targeted cancel via cancel_prompt (never global interrupt)."""
        await self.cancel_prompt(prompt_id, session=session)

    # ------------------------------------------------------------------
    # generation context / capabilities
    # ------------------------------------------------------------------
    async def _fetch_sampler_options(self):
        names, scheds = [], []
        timeout = min(getattr(self, "remote_request_timeout", 30), 5)
        try:
            async with self._new_client_session(timeout_total=timeout) as session:
                base_url = await self._active_url(session)
                for cls in ("KSampler", "KSamplerAdvanced"):
                    try:
                        async with session.get(f"{base_url}/object_info/{cls}") as resp:
                            if getattr(resp, "status", 0) != 200:
                                continue
                            _, data = await self._read_response_body(resp)
                        for key, bucket in (("sampler_name", names), ("scheduler", scheds)):
                            for choice in self._object_info_choices(data, cls, key):
                                if choice not in bucket:
                                    bucket.append(choice)
                    except Exception:
                        continue
        except Exception:
            pass
        if not names:
            names = list(FALLBACK_SAMPLER_NAMES)
        if not scheds:
            scheds = list(FALLBACK_SCHEDULERS)
        return {"sampler_names": names, "schedulers": scheds}

    def _capabilities(self, workflow_file, graph):
        lora = bool((graph.get("supports") or {}).get("lora"))
        try:
            ctx = self.get_lora_runtime_context(workflow_file)
            lora = bool(ctx.get("supported"))
        except Exception:
            pass
        return {
            "lora": lora,
            "width_height": bool(graph.get("base_latent_ids")),
            "img2img": bool(graph.get("base_sampler_ids")),
        }

    async def get_generation_context(self, workflow_file=None) -> dict:
        """Workflow sampler defaults, controls, options, size and capabilities."""
        label = self._workflow_label(workflow_file)
        result = {
            "workflow": label,
            "params": {"seed": None, "steps": None, "cfg": None, "sampler_name": None, "scheduler": None},
            "controls": {"seed": False, "steps": False, "cfg": False, "sampler_name": False, "scheduler": False},
            "samplers": [],
            "options": {"sampler_names": list(FALLBACK_SAMPLER_NAMES), "schedulers": list(FALLBACK_SCHEDULERS)},
            "size": {"width": None, "height": None},
            "capabilities": {"lora": False, "width_height": False, "img2img": False},
            "graph": analyze_workflow_graph({}),
        }
        try:
            workflow = self._load_workflow(workflow_file)
        except Exception as exc:
            result["error"] = str(exc)
            return result
        graph = self._analyze(workflow)
        result["graph"] = graph
        views = self._sampler_views(workflow, graph)
        params, controls = self._sampler_defaults(workflow, graph, views)
        result["params"] = params
        result["controls"] = controls
        result["samplers"] = [self._public_sampler_view(v) for v in views]
        result["size"] = self._base_size(workflow, graph)
        result["capabilities"] = self._capabilities(workflow_file, graph)
        result["options"] = await self._fetch_sampler_options()
        return result

    def analyze_workflow(self, workflow_file: str = None, workflow_data=None,
                         input_node_id: str = None, negative_node_id: str = None,
                         output_node_id: str = None) -> dict:
        """Graph analysis for one workflow file, or for an inline dict / JSON text.

        analyze_workflow(workflow_file="x.json") / analyze_workflow(workflow_data=dict)
        returns the analyze() structure plus "workflow" (name or "inline").
        """
        inline = workflow_data is not None
        label = self._workflow_label(workflow_file) if (workflow_file or not inline) else "inline"

        def _fail(message, wf_label):
            out = analyze_workflow_graph({})
            out["workflow"] = wf_label
            out["error"] = message
            return out

        wf = None
        if inline:
            if isinstance(workflow_data, dict):
                wf = workflow_data
            elif isinstance(workflow_data, str):
                text = workflow_data.lstrip("\ufeff").strip()
                try:
                    wf = json.loads(text)
                except Exception as exc:
                    return _fail(f"工作流 JSON 解析失败: {exc}", label or "inline")
            else:
                return _fail("工作流内容不是 API 格式 JSON 对象", label or "inline")
        else:
            try:
                wf = self._load_workflow(workflow_file)
            except Exception as exc:
                return _fail(str(exc), label)
        if not isinstance(wf, dict) or not wf:
            return _fail("工作流内容为空或不是 API 格式 JSON", label or "inline")
        in_id = input_node_id if input_node_id not in (None, "") else getattr(self, "input_id", None)
        neg_id = negative_node_id if negative_node_id not in (None, "") else getattr(self, "neg_node_id", None)
        out_id = output_node_id if output_node_id not in (None, "") else getattr(self, "output_id", None)
        result = WorkflowGraphAnalyzer(
            wf, input_id=in_id, neg_node_id=neg_id, output_id=out_id
        ).analyze()
        result["workflow"] = label or "inline"
        return result

    # ------------------------------------------------------------------
    # preflight
    # ------------------------------------------------------------------
    async def preflight(self, workflow_file=None, prompt=None, lora_selections=None,
                        generation_params=None, width=None, height=None, img2img=False) -> dict:
        """Validate workflow, prompt, LoRA, size, params and ComfyUI availability.

        Never raises.  ok == not blocking; blocking is true when errors exist or
        ComfyUI is offline.
        """
        label = self._workflow_label(workflow_file)
        errors, warnings = [], []
        missing_nodes, missing_models, node_errors = [], [], []
        graph = analyze_workflow_graph({})
        size = {"width": None, "height": None}
        params_out = {"seed": None, "steps": None, "cfg": None, "sampler_name": None, "scheduler": None}
        caps = {"lora": False, "width_height": False, "img2img": False}
        workflow = None
        try:
            workflow = self._load_workflow(workflow_file)
        except Exception as exc:
            errors.append(f"读取工作流失败：{exc}")
        if workflow is not None:
            graph = self._analyze(workflow)
            caps = self._capabilities(workflow_file, graph)
            views = self._sampler_views(workflow, graph)
            base_params, _controls = self._sampler_defaults(workflow, graph, views)
            params_out.update(base_params)
            size = self._base_size(workflow, graph)
            strict_enabled = self.is_native_img2img_strict()
            native_ids = [str(x) for x in (graph.get("native_image_input_ids") or [])]
            any_image_ids = [str(x) for x in (graph.get("image_input_ids") or [])]
            strict_native_img2img = strict_enabled and bool(img2img) and bool(native_ids)
            caps["native_img2img"] = bool(native_ids)
            caps["native_img2img_strict"] = strict_enabled
            caps["native_image_nodes"] = native_ids

            text = "" if prompt is None else str(prompt).strip()
            if strict_native_img2img:
                ignored_parts = []
                if text:
                    ignored_parts.append("提示词")
                if lora_selections:
                    ignored_parts.append("LoRA 选择")
                if generation_params not in (None, {}):
                    ignored_parts.append("生成参数")
                if width is not None or height is not None:
                    ignored_parts.append("宽高")
                warning = (
                    "严格原生图生图模式：仅替换工作流图像输入节点（" + "、".join(native_ids) +
                    "）为本次上传图像，工作流自带提示词、重绘力度、seed/步数/CFG 等参数全部保留"
                )
                if ignored_parts:
                    warning += "；本次请求的" + "、".join(ignored_parts) + "会被忽略，不会写入工作流"
                warnings.append(warning)
            elif not text:
                if img2img:
                    warnings.append("提示词为空，将沿用工作流自带提示词")
                else:
                    errors.append("提示词不能为空")
            elif len(text) > MAX_PROMPT_LENGTH:
                errors.append(f"提示词过长（最多 {MAX_PROMPT_LENGTH} 字符）")
            if strict_enabled and not img2img and any_image_ids:
                errors.append(
                    "当前工作流包含原生图像输入节点（" + "、".join(any_image_ids) +
                    "），严格原生图生图模式下禁止用于文生图；请先切换到不含图像输入节点的文生图工作流，"
                    "或在插件配置 workflow_settings 中关闭 native_img2img_strict（严格原生图生图）开关后重试"
                )

            if lora_selections and not strict_native_img2img:
                try:
                    ctx = self.get_lora_runtime_context(workflow_file)
                    if not ctx.get("supported"):
                        errors.append("当前工作流不支持 LoRA 选择")
                    else:
                        resolved = self.resolve_lora_selections(lora_selections, workflow_file)
                        matched = {
                            self._normalize_lora_key(item.get("requested_name") or item.get("name"))
                            for item in resolved if isinstance(item, dict) and not item.get("control")
                        }
                        unresolved = []
                        requested_count = 0
                        for sel in lora_selections:
                            if not isinstance(sel, dict):
                                continue
                            nm = str(sel.get("name") or "").strip()
                            if not nm:
                                continue
                            if sel.get("control") == "clear_defaults" or (
                                self._normalize_lora_key(nm) == self._normalize_lora_key(LORA_CLEAR_DEFAULTS_TOKEN)
                            ):
                                continue
                            requested_count += 1
                            if self._normalize_lora_key(nm) not in matched:
                                unresolved.append(nm)
                        if unresolved:
                            errors.append("以下 LoRA 在当前工作流中不可用：" + "、".join(unresolved[:5]))
                        if requested_count > getattr(self, "max_lora_count", 4):
                            warnings.append(f"LoRA 数量超过上限，仅前 {getattr(self, 'max_lora_count', 4)} 个生效")
                except Exception as exc:
                    errors.append(f"LoRA 选择校验失败：{exc}")

            try:
                norm_params = normalize_generation_params(generation_params)
                if norm_params and not strict_native_img2img:
                    if not graph.get("base_sampler_ids"):
                        errors.append("当前工作流不含可覆写的采样器参数: " + ", ".join(norm_params.keys()))
                    else:
                        base_ids = graph.get("base_sampler_ids") or []
                        for key in norm_params:
                            if key == "seed":
                                has = any(
                                    isinstance(workflow.get(sid), dict)
                                    and isinstance(workflow[sid].get("inputs"), dict)
                                    and (
                                        ("seed" in workflow[sid]["inputs"] and not is_link(workflow[sid]["inputs"]["seed"]))
                                        or ("noise_seed" in workflow[sid]["inputs"] and not is_link(workflow[sid]["inputs"]["noise_seed"]))
                                    )
                                    for sid in base_ids
                                ) or any(
                                    isinstance(nd, dict) and str(nd.get("class_type") or "") == "RandomNoise"
                                    and isinstance(nd.get("inputs"), dict) and "noise_seed" in nd["inputs"]
                                    and not is_link(nd["inputs"]["noise_seed"])
                                    for nd in workflow.values()
                                )
                            else:
                                has = any(
                                    isinstance(workflow.get(sid), dict)
                                    and isinstance(workflow[sid].get("inputs"), dict)
                                    and key in workflow[sid]["inputs"]
                                    and not is_link(workflow[sid]["inputs"][key])
                                    for sid in base_ids
                                )
                            if not has:
                                errors.append(f"工作流不含可覆写的采样器参数: {key}")
                        params_out.update(norm_params)
            except ValueError as exc:
                if not strict_native_img2img:
                    errors.append(str(exc))

            if (width is not None or height is not None) and not strict_native_img2img:
                try:
                    w, h = self.validate_dimensions(width, height, workflow=workflow)
                    size = {"width": w, "height": h}
                    if img2img:
                        try:
                            from PIL import Image as _PILImage  # noqa: F401
                        except Exception:
                            errors.append("当前环境缺少 Pillow，无法按指定宽高执行图生图")
                    elif not graph.get("base_latent_ids"):
                        errors.append("当前工作流不支持自定义宽高（没有可覆写的基础潜空间节点）")
                    elif not (workflow.get(graph["base_latent_ids"][0]) or {}).get("inputs", {}).get("width") is not None:
                        pass
                except ValueError as exc:
                    errors.append(str(exc))

        server_online = False
        stats_error = ""
        timeout = min(getattr(self, "remote_request_timeout", 30), 5)
        try:
            async with self._new_client_session(timeout_total=timeout) as session:
                base_url = await self._active_url(session)
                try:
                    async with session.get(f"{base_url}/system_stats") as resp:
                        if getattr(resp, "status", 0) == 200:
                            server_online = True
                            await self._drain_response(resp)
                        else:
                            stats_error = f"HTTP {getattr(resp, 'status', '?')}"
                except Exception as exc:
                    stats_error = f"{type(exc).__name__}: {exc}"
                if not server_online:
                    errors.append(f"无法连接 ComfyUI：{self._redact(stats_error or '服务未响应')}")
                else:
                    all_classes = None
                    try:
                        async with session.get(f"{base_url}/object_info") as resp:
                            if getattr(resp, "status", 0) == 200:
                                _, data = await self._read_response_body(resp)
                                if isinstance(data, dict):
                                    all_classes = set(str(k) for k in data.keys())
                    except Exception as exc:
                        warnings.append(f"无法获取 ComfyUI 节点清单，跳过缺失节点检查：{exc}")
                    if all_classes is not None:
                        missing_nodes = [c for c in (graph.get("classes") or []) if c not in all_classes]
                        if missing_nodes:
                            errors.append("工作流缺少节点类：" + "、".join(missing_nodes[:10]))

                    if workflow is not None:
                        for m in graph.get("models") or []:
                            node_id = m.get("node_id")
                            node = workflow.get(node_id)
                            spec = self._model_loader_spec(node) if isinstance(node, dict) else None
                            if not spec:
                                continue
                            input_key, _mtype = spec
                            class_type = str(node.get("class_type") or "")
                            try:
                                async with session.get(f"{base_url}/object_info/{quote(class_type)}") as resp:
                                    if getattr(resp, "status", 0) != 200:
                                        warnings.append(f"无法核验模型是否存在：{m.get('name')}")
                                        continue
                                    _, info = await self._read_response_body(resp)
                                choices = self._object_info_choices(info, class_type, input_key)
                                if choices:
                                    if m.get("name") not in choices:
                                        missing_models.append(m.get("name"))
                                        errors.append(
                                            f"缺少模型文件：{m.get('type')} {m.get('name')}（节点 {node_id}）"
                                        )
                                else:
                                    warnings.append(f"无法确认模型是否存在：{m.get('name')}")
                            except Exception as exc:
                                warnings.append(f"查询模型候选失败：{m.get('name')}（{type(exc).__name__}）")
        except Exception as exc:
            server_online = False
            errors.append(f"无法连接 ComfyUI：{self._redact(f'{type(exc).__name__}: {exc}')}")

        blocking = (not server_online) or bool(errors)
        return {
            "ok": not blocking,
            "blocking": blocking,
            "errors": errors,
            "warnings": warnings,
            "missing_nodes": missing_nodes,
            "missing_models": missing_models,
            "node_errors": node_errors,
            "workflow": label,
            "graph": graph,
            "size": size,
            "params": params_out,
            "capabilities": caps,
            "server_online": server_online,
        }


def analyze_workflow(workflow, input_node_id=None, negative_node_id=None, output_node_id=None):
    """Module-level convenience for an API-format workflow dict (never raises)."""
    return analyze_workflow_graph(
        workflow,
        input_node_id=input_node_id,
        negative_node_id=negative_node_id,
        output_node_id=output_node_id,
    )
