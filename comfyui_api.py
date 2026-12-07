import asyncio
import json
import os
import random
import re
import time
import uuid
from pathlib import Path

import aiohttp

from astrbot.api import logger


LORA_MANIFEST_SUFFIX = ".lora.json"
LORA_CONTEXT_CACHE_SECONDS = 60
LORA_FILE_EXTENSIONS = {
    ".safetensors",
    ".ckpt",
    ".pt",
    ".pth",
    ".bin",
    ".pt2",
    ".pkl",
    ".sft",
}
LORA_CLEAR_DEFAULTS_TOKEN = "!clear_defaults"

# 每个工作流文件保留的备份份数上限（超出按修改时间删最旧）
WORKFLOW_BACKUP_KEEP = 20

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
    """按工作流文件分组只保留最近 keep 份备份，返回被删除的文件名列表。

    分组依据是文件名的「所属工作流」部分，大小修改备份
    （``<stem>.<时间戳>.json``）与模型切换备份
    （``<stem>.model-switch-<时间戳>-<随机>.json``）计入**同一个预算**，
    因此每个工作流在磁盘上最多留下 keep 份备份（两类合计），
    不会因为两种来源各自堆积而突破上限；给了 stem 时只处理该工作流。
    """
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
        files.sort(key=lambda item: (item.stat().st_mtime_ns, item.name), reverse=True)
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




class ComfyUI:
    def __init__(self, config: dict, data_dir: Path = None) -> None:
        """
        Initialize the ComfyUI API client.

        Args:
            config: plugin config dict
            data_dir: persistent plugin data directory
        """
        self.server_address = _normalize_server_address(config.get("server_address", "127.0.0.1:8188"))
        if self.server_address.startswith("http"):
            self.url = self.server_address
        elif "." in self.server_address and ":" not in self.server_address:
            self.url = f"https://{self.server_address}"
        else:
            self.url = f"http://{self.server_address}"

        sub_conf = config.get("sub_config", {})
        self.steps = sub_conf.get("steps", 20)
        self.neg_prompt = sub_conf.get("negative_prompt", "")
        self.width = sub_conf.get("width") or None
        self.height = sub_conf.get("height") or None

        size_conf = config.get("image_size", {}) or {}
        self.size_override_enabled = bool(size_conf.get("enabled", False))
        try:
            self.size_width = int(size_conf.get("width", 832) or 832)
        except (TypeError, ValueError):
            self.size_width = 832
        try:
            self.size_height = int(size_conf.get("height", 1216) or 1216)
        except (TypeError, ValueError):
            self.size_height = 1216
        self.size_width = max(64, (self.size_width // 8) * 8)
        self.size_height = max(64, (self.size_height // 8) * 8)
        if self.size_override_enabled:
            self.width, self.height = self.size_width, self.size_height
            logger.info(f"[ComfyUI API] size override enabled: {self.size_width}x{self.size_height}")

        wf_conf = config.get("workflow_settings", {})
        self.wf_filename = wf_conf.get("json_file", "workflow_api.json")
        self.input_id = str(wf_conf.get("input_node_id", "6"))
        self.neg_node_id = str(wf_conf.get("neg_node_id", ""))
        self.output_id = str(wf_conf.get("output_node_id", "9"))
        self.seed_id = None
        try:
            self.gen_timeout = max(30, int(wf_conf.get("timeout_seconds", 1800) or 1800))
        except (TypeError, ValueError):
            self.gen_timeout = 1800

        llm_conf = config.get("llm_settings", {}) or {}
        lora_conf = llm_conf.get("lora_control", {}) or {}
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
            if value > 4.0:  # 0~4 是小数强度范围，更大值按百分比解读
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
        except (TypeError, ValueError):
            self.max_trigger_options_per_lora = 3
        try:
            self.trigger_option_preview_length = max(
                24, int(lora_conf.get("trigger_option_preview_length", 80) or 80)
            )
        except (TypeError, ValueError):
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
        self.tag_reverse_workflow = str(
            tag_conf.get("workflow_file") or "wd_reverse_api.json"
        ).strip()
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

        self._lora_context_cache = None
        self._lora_context_cache_key = None
        self._lora_context_cache_at = 0.0
        self._lora_scan_cache = None
        self._lora_scan_cache_key = None
        self._lora_scan_cache_at = 0.0
        # 空潜空间候选类是否存在于当前 ComfyUI：按类别名缓存，避免重复探测。
        self._latent_class_cache = {}

        logger.info(
            f"[ComfyUI API] loaded | workflow_dir: {self.workflow_dir} | workflow: {self.wf_filename}"
        )
        if self.lora_scan_roots:
            logger.info(
                "[ComfyUI API] LoRA scan roots: %s",
                ", ".join(str(path) for path in self.lora_scan_roots),
            )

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
    # MiaoMiao 系把 Anima / Anime 混着命名，而工作流名只会写其中一个。
    _FAMILY_SIBLINGS = {"anime": ("anima",), "anima": ("anime",)}

    # 标记表按「产品线」组织，覆盖常见第三方生态。缺一条只会退化成 unknown，
    # 而 unknown 是「不过滤」，所以宁可少写也不要写错 —— 误判才会真的藏模型。
    _ANIME_MARKERS = re.compile(
        r"noobai|illustrious|pony|novelai|waifu|anime|(?<![a-z])ani[\s_.-]*[0-9]"
        r"|(?<![a-z])anything(?![a-z])|abyssorange|(?<![a-z])meinamix|(?<![a-z])toonyou"
        r"|counterfeit|bluepencil|(?<![a-z])aam(?![a-z])|orange[\s_.-]*mix"
    )
    _KREA2_MARKERS = re.compile(r"krea[\s_.-]*2")
    # 其余产品线：靠名字前缀或目录名就能稳定区分，不按画风细分。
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
        """取模型相对路径的第一层目录；平铺在模型根目录时返回空串。"""
        parts = [part for part in str(value or "").replace("\\", "/").split("/") if part]
        return parts[0].casefold() if len(parts) > 1 else ""

    @staticmethod
    def _model_family(value: str) -> str:
        """按工作流/模型名称中的显式标记估算家族；不替代模型元数据验证。"""
        text = str(value or "").replace("\\", "/").casefold()
        # anima 是 MiaoMiao 系的专属叫法，先认，避免被下面的 anime 规则吞掉。
        if "anima" in text:
            return "anima"
        has_anime = bool(ComfyUI._ANIME_MARKERS.search(text))
        has_krea2 = bool(ComfyUI._KREA2_MARKERS.search(text))
        if has_anime and has_krea2:
            # 「Krea2 是产品线，Anime/Anything 只是画风」：两者同时出现时按出现位置判主次，
            # 谁写在前面谁说了算。模型名里产品线总在前（Krea2-krea2Anime_v15.safetensors），
            # 工作流名两种习惯都有：Krea2-Anything2Real-V3_api.json 产品线在前，
            # Anime_Krea2_workflow.json 老习惯把画风写在前面 —— 不能一律按扩展名猜。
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
            # workflow 名称是唯一可靠的家族信号：名字看不出来时宁可不过滤，
            # 也不要拿当前 checkpoint 的名字回退，否则会把其它家族的候选整片隐藏。
            family = self._model_family(self._workflow_label(workflow_file))
            raw_loaders.append({
                "node_id": str(node_id), "class_type": node.get("class_type"),
                "title": str((node.get("_meta") or {}).get("title") or f"{model_type}加载器"),
                "model_type": model_type, "input_key": input_key,
                "current": current, "family": family or "unknown",
            })
        def _sort_key(item):
            value = item["node_id"]
            return (0, int(value)) if value.isdigit() else (1, value)
        raw_loaders.sort(key=_sort_key)
        if not raw_loaders:
            return {"error": "当前工作流没有受支持的 UNet/Checkpoint 加载器节点", "loaders": []}

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            for loader in raw_loaders:
                url = f"{self.url}/object_info/{loader['class_type']}"
                try:
                    async with session.get(url) as response:
                        if response.status != 200:
                            loader["error"] = f"ComfyUI 返回 HTTP {response.status}"
                            loader["options"] = []
                            continue
                        info = await response.json(content_type=None)
                    node_info = info.get(loader["class_type"], info) if isinstance(info, dict) else {}
                    inputs = node_info.get("input", {}) if isinstance(node_info, dict) else {}
                    fields = {}
                    for section in ("required", "optional"):
                        value = inputs.get(section, {}) if isinstance(inputs, dict) else {}
                        if isinstance(value, dict):
                            fields.update(value)
                    field_value = fields.get(loader["input_key"])
                    choices = field_value[0] if isinstance(field_value, (list, tuple)) and field_value else []
                    options = [str(value) for value in choices if isinstance(value, str)] if isinstance(choices, (list, tuple)) else []
                    current = loader["current"]
                    if current and current not in options:
                        options.insert(0, current)
                    family = loader["family"]
                    if family == "unknown":
                        # 陌生命名（别人家的工作流）：一个候选都不隐藏，只把与当前模型
                        # 同目录的排到最前面 —— 目录结构比文件名更可靠，也不会误伤。
                        accepted = None
                        filtered = list(options)
                        current_dir = self._model_top_dir(current)
                        if current_dir:
                            filtered.sort(
                                key=lambda name: 0 if self._model_top_dir(name) == current_dir else 1
                            )
                    else:
                        accepted = {family} | set(self._FAMILY_SIBLINGS.get(family, ()))
                        filtered = [name for name in options if self._model_family(name) in accepted]
                        # Keep an unclassified current selection visible as a selectable fallback.
                        if current and current not in filtered and self._model_family(current) == "unknown":
                            filtered.insert(0, current)
                    loader["options"] = filtered
                    loader["all_options_count"] = len(options)
                    loader["filtered"] = family != "unknown"
                    loader["family_group"] = sorted(accepted) if accepted else []
                    loader["unknown_count"] = sum(1 for name in options if self._model_family(name) == "unknown")
                    loader["excluded_count"] = len(options) - len(filtered)
                except Exception as exc:
                    loader["error"] = f"读取模型列表失败：{exc}"
                    loader["options"] = []
        return {"workflow": self._workflow_label(workflow_file), "loaders": raw_loaders}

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
        try:
            workflow_root = self.workflow_dir.resolve(strict=True)
            workflow_path = self.workflow_path.resolve(strict=True)
            if not workflow_path.is_relative_to(workflow_root) or workflow_path.suffix.casefold() != ".json":
                return False, "当前工作流路径不在工作流目录内，已阻止写入"
            workflow = self._load_workflow()
            node = workflow.get(str(loader_node_id))
            if not isinstance(node, dict) or not isinstance(node.get("inputs"), dict):
                return False, "加载器节点结构已变化，请重新查看模型列表"
            node["inputs"][loader["input_key"]] = model_name
            backup_dir = workflow_root / "workflow_backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns() % 1_000_000_000:09d}"
            backup = backup_dir / f"{workflow_path.stem}.model-switch-{stamp}-{uuid.uuid4().hex[:8]}.json"
            import shutil
            shutil.copy2(workflow_path, backup)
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
            self._clear_lora_caches()
            return True, f"已切换 {loader['model_type']} 节点 {loader['node_id']} 为 {model_name}；原工作流备份：{backup.name}"
        except Exception as exc:
            return False, f"保存模型选择失败：{exc}"
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink(missing_ok=True)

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
        for encoding in ("utf-8", "utf-8-sig"):
            try:
                with open(path, "r", encoding=encoding) as f:
                    return json.load(f)
            except UnicodeError:
                continue
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return json.load(f)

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
        raw_values = [
            entry.get("display_name"),
            entry.get("name"),
            entry.get("workflow_name"),
            entry.get("loader_name"),
            entry.get("model_name"),
        ] + list(entry.get("aliases", []))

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
                for item in list(base.get(field, [])) + list(incoming.get(field, []))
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
            if not any(isinstance(item, dict) and str(item.get("name", "")).strip() for item in entries):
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

    def _load_lora_manifest(self) -> dict:
        path = self._get_lora_manifest_path()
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
        civitai = metadata.get("civitai", {}) or {}
        raw_values = civitai.get("trainedWords", []) or []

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

    def _scan_lora_catalog(self) -> list:
        # 缓存 key 加入各扫描根目录的 mtime：目录内容变动时自动失效重扫
        cache_key = tuple(
            (str(path), self._safe_root_mtime(path)) for path in self.lora_scan_roots
        )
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
                if not path.is_file() or path.suffix.lower() not in LORA_FILE_EXTENSIONS:
                    continue

                resolved_path = os.path.normcase(str(path.resolve()))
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
                        metadata = self._read_json_file(metadata_path)
                    except Exception as e:
                        logger.warning(f"[ComfyUI] failed to read metadata {metadata_path.name}: {e}")
                        metadata = {}

                file_name = str(metadata.get("file_name") or path.stem).strip() or path.stem
                model_name = str(metadata.get("model_name") or "").strip()
                notes = str(metadata.get("notes") or "").strip()
                base_model = str(metadata.get("base_model") or "").strip()
                civitai = metadata.get("civitai", {}) or {}
                civitai_model = civitai.get("model", {}) or {}
                tag_values = []
                for source in (metadata.get("tags", []), civitai_model.get("tags", [])):
                    tag_values.extend(str(item).strip() for item in source if str(item).strip())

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
            else:
                unique_key = entry.get("loader_name") or entry.get("display_name")
                suffix = 1
                while unique_key in catalog:
                    suffix += 1
                    unique_key = f"{entry.get('loader_name') or entry.get('display_name')}#{suffix}"
                catalog[unique_key] = entry

            # P3a 增量维护 lookup：只登记本条 entry 的别名，避免每条全量重建 O(n^2)。
            for normalized in self._iter_lora_lookup_keys(entry):
                lookup.setdefault(normalized, matched_key or unique_key)

        return catalog

    def _apply_manifest_metadata(self, catalog: dict):
        manifest = self._load_lora_manifest()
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

            aliases = [
                str(alias).strip()
                for alias in meta.get("aliases", [])
                if str(alias).strip()
            ]
            trigger_words = [
                str(word).strip()
                for word in meta.get("trigger_words", [])
                if str(word).strip()
            ]
            prompt_hints = [
                str(word).strip()
                for word in meta.get("prompt_hints", [])
                if str(word).strip()
            ]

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
            # P3a 增量维护 lookup：合并可能引入新别名，只登记 incoming 的别名。
            for normalized in self._iter_lora_lookup_keys(incoming):
                lookup.setdefault(normalized, matched_key)

        return catalog

    def get_lora_runtime_context(self, workflow_file: str = None) -> dict:
        cache_key = (
            str(self._resolve_workflow_path(workflow_file)),
            tuple(str(path) for path in self.lora_scan_roots),
        )
        now = time.monotonic()
        if (
            self._lora_context_cache_key == cache_key
            and self._lora_context_cache is not None
            and now - self._lora_context_cache_at < LORA_CONTEXT_CACHE_SECONDS
        ):
            return self._lora_context_cache

        try:
            workflow = self._load_workflow(workflow_file)
        except Exception as e:
            logger.warning(f"[ComfyUI] failed to read workflow for LoRA context: {e}")
            return {
                "supported": False,
                "catalog": {},
                "loader_node_ids": [],
                "manifest_path": str(self._get_lora_manifest_path(workflow_file)),
            }

        extracted = self._extract_lora_catalog(workflow)
        catalog = extracted["catalog"]
        self._merge_scanned_lora_catalog(catalog)
        self._apply_manifest_metadata(catalog)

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
            "manifest_path": str(self._get_lora_manifest_path(workflow_file)),
            "scan_roots": [str(path) for path in self.lora_scan_roots],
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
            "如果当前画面确实需要特定 LoRA，请在对应的 `<pic prompt=\"...\">` 之前额外输出一个标签：",
            "`<lora picks=\"LoRA名:强度@触发词序号, 另一个LoRA名:强度:clip强度@1+2\">`",
            "",
            f"规则：最多选择 {self.max_lora_count} 个；只能从下面清单里挑；不需要时不要输出 `<lora picks>`。",
            f"如果想只在本次图片里禁用工作流默认 LoRA，请输出：`<lora picks=\"{LORA_CLEAR_DEFAULTS_TOKEN}\">`。",
            f"如果想禁用默认 LoRA 后改用别的 LoRA，请输出：`<lora picks=\"{LORA_CLEAR_DEFAULTS_TOKEN}, LoRA名:0.8@1\">`。",
            "这里的 `@1`、`@1+2` 表示使用该 LoRA 下方列出来的第 1 个或第 1+2 个触发词候选。",
            "如果某个 LoRA 没有触发词候选，就把它视为全局风格 LoRA，直接选 LoRA 本体即可。",
            "重点规则：只要你写了 `@序号`，就表示系统会自动把该编号对应的触发词注入最终 prompt。",
            "因此，`<pic prompt>` 里不要再手动复述同一组触发词，不要把角色名、发色、服装、固定特征整段再写一遍。",
            "选择了 `@序号` 后，`<pic prompt>` 只写额外画面需求，例如构图、动作、表情、镜头、环境、光照、氛围。",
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
        if manifest_path or context.get("scan_roots"):
            lines.extend(
                [
                    "",
                ]
            )
        if context.get("scan_roots"):
            lines.append("LoRA 扫描根目录：")
            for root in context.get("scan_roots", []):
                lines.append(f"- {root}")
        if manifest_path:
            lines.extend(
                [
                    f"工作流 sidecar 元数据文件：{manifest_path}",
                    "如果某个 LoRA 有额外 aliases、trigger_words、prompt_hints、description，请按这些信息理解。",
                ]
            )

        return "\n".join(lines).strip()

    def resolve_lora_selections(self, selections, workflow_file: str = None) -> list:
        if not selections:
            return []

        context = self.get_lora_runtime_context(workflow_file)
        catalog = context.get("catalog", {})
        if not context.get("supported") or not catalog:
            return []

        lookup = self._build_lora_lookup(catalog)

        resolved = []
        seen = set()
        clear_defaults = False
        for idx, item in enumerate(selections):
            if not isinstance(item, dict):
                continue

            raw_name = str(item.get("name", "")).strip()
            if not raw_name:
                continue

            normalized_name = self._normalize_lora_key(raw_name)
            if item.get("control") == "clear_defaults" or normalized_name == self._normalize_lora_key(LORA_CLEAR_DEFAULTS_TOKEN):
                clear_defaults = True
                continue

            matched_key = lookup.get(normalized_name)
            if not matched_key:
                # P2b 兜底：解析时把含冒号的名字按 rsplit(":", 2) 拆过，未命中时用原始
                # token（raw_token）及其逐级去尾冒号变体再试，兼容 "character:v2" 这类名字。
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
                self._coerce_lora_strength(
                    item.get("clip_strength"), entry.get("default_clip_strength", strength)
                ),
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
                valid_trigger_indexes.append(trigger_index)
                selected_prompt_hints.append(entry["trigger_options"][trigger_index - 1])

            if not selected_prompt_hints:
                if entry.get("prompt_hints"):
                    selected_prompt_hints = list(entry.get("prompt_hints", []))
                elif len(entry.get("trigger_options", [])) == 1:
                    selected_prompt_hints = [entry["trigger_options"][0]]

            resolved.append(
                {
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
                }
            )
            seen.add(matched_key)

            if len(resolved) >= self.max_lora_count:
                remaining = [
                    str(sel.get("name") or "").strip()
                    for sel in selections[idx + 1 :]
                    if isinstance(sel, dict)
                    and str(sel.get("name") or "").strip()
                    and sel.get("control") != "clear_defaults"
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
        """逐级去掉尾部冒号段："A:v2:0.8" -> A:v2:0.8, A:v2, A"""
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
        """在事件循环线程外预热 LoRA 上下文缓存，避免目录扫描阻塞主循环。"""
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
            if item.get("control"):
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

        clear_defaults = any(item.get("control") == "clear_defaults" for item in selections if isinstance(item, dict))
        effective_selections = [item for item in selections if isinstance(item, dict) and not item.get("control")]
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
            lora_container = inputs.get("loras", {})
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
                items.append(
                    {
                        "name": runtime_name,
                        "strength": self._format_lora_strength(selection["strength"]),
                        "active": True,
                        "expanded": False,
                        "clipStrength": self._format_lora_strength(selection["clip_strength"]),
                    }
                )
                node_applied_keys.add(selection_key)
                label = selection.get("display_name") or runtime_name
                if label not in applied:
                    applied.append(label)

            inputs["text"] = self._rebuild_lora_text(items, active_only=True)

        return applied

    def _resolve_workflow_path(self, workflow_file: str = None) -> Path:
        """解析工作流路径；workflow_file 为空时用全局当前工作流。"""
        name = str(workflow_file or "").strip()
        if not name:
            return self.workflow_path
        if "/" in name or "\\" in name or ".." in name:
            raise ValueError(f"工作流文件名非法: {name}")
        return self.workflow_dir / name

    def _load_workflow(self, workflow_file: str = None):
        path = self._resolve_workflow_path(workflow_file)
        if not path.exists():
            raise FileNotFoundError(f"工作流文件不存在: {path}")
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def _ref_node_id(value):
        if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
            return value[0]
        return None

    @staticmethod
    def _sampler_link_pairs(workflow):
        """Collect (positive_id, negative_id) link pairs from every sampler-like node."""
        pairs = []
        for _, node in workflow.items():
            if not isinstance(node, dict):
                continue
            if "KSampler" not in str(node.get("class_type", "")):
                continue
            inputs = node.get("inputs", {}) if isinstance(node.get("inputs"), dict) else {}
            pairs.append(
                (
                    ComfyUI._ref_node_id(inputs.get("positive")),
                    ComfyUI._ref_node_id(inputs.get("negative")),
                )
            )
        return pairs

    # --- editor-style workflow support ---
    _TEXT_INPUT_KEYS = ("text", "opt_text", "string", "text_positive", "positive", "prompt", "wildcard_text")

    def _has_writable_text(self, workflow, node_id):
        """放宽版文本输入判断：编辑节点（如 Easy_QwenEdit2509）的 prompt 输入也算。"""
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
        """放宽版正向候选校验：可写文本且未被任何采样器当作 negative 使用。"""
        if not self._has_writable_text(workflow, node_id):
            return False
        pairs = self._sampler_link_pairs(workflow)
        negative_ids = {neg for _, neg in pairs if neg}
        return str(node_id) not in negative_ids

    def _detect_node_ids(self, workflow):
        """Pick prompt/negative/output nodes from the graph when configured ids are stale.

        Positive 只认采样器 positive 连线指向的文本节点，且绝不采用任何采样器的
        negative 目标，避免把用户提示词写进负面提示词节点；negative 仅作为参考值
        返回，是否采用由调用方决定。
        """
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
            # 编辑类工作流：正向文本可能来自 Easy_QwenEdit / Kontext 等带 prompt 输入的
            # 编辑节点，采样器 positive 连线中间隔着 conditioning 包装节点，strict 识别
            # 找不到时放宽为“有可写文本输入且未被当 negative 使用”的节点。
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
        """True 仅当该节点是文本节点且没有被任何采样器当作 negative 使用。

        采样器存在 positive 连线时，还要求节点确实出现在 positive 目标里，
        这样即便配置误填成负面提示词节点也不会被当成正向节点写入。
        """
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

    def _ensure_node_ids(self, workflow, workflow_file: str = None):
        """Fix a stale or wrong-kind positive/output id.

        负面节点 ID 尊重用户配置：非空时永不自动改写，只有配置为空时才补一个参考值。
        """
        detected = self._detect_node_ids(workflow)
        label = self._workflow_label(workflow_file)
        changes = []

        if not self._is_positive_text_node(workflow, self.input_id):
            candidate = detected.get("input")
            if candidate and (
                self._is_positive_text_node(workflow, candidate)
                or (detected.get("input_mode") == "editor" and self._is_safe_prompt_node(workflow, candidate))
            ):
                if self.input_id and self._has_text_input(workflow, self.input_id):
                    logger.warning(
                        f"[ComfyUI] 配置的正向节点 {self.input_id} 实际是负面提示词节点，"
                        f"已改用 {candidate}，避免提示词写进负面条件"
                    )
                self.input_id = candidate
                changes.append(f"input={self.input_id}")

        if not self.neg_node_id and self._has_text_input(workflow, detected.get("neg")):
            self.neg_node_id = detected["neg"]
            logger.info(
                f"[ComfyUI] 未配置负面节点，工作流 {label} 自动识别为 {self.neg_node_id}"
            )

        if not self._is_output_node(workflow, self.output_id) and self._is_output_node(workflow, detected.get("output")):
            self.output_id = detected["output"]
            changes.append(f"output={self.output_id}")

        if changes:
            logger.warning(
                f"[ComfyUI] 配置的节点 ID 不适用于工作流 {label}，已自动识别: "
                + ", ".join(changes)
            )
        return bool(changes)

    @staticmethod
    def _normalize_tag_text(tag):
        """把 tag 归一化到可比较的形式：去括号/权重、下划线转空格、小写、压缩空白。"""
        if not isinstance(tag, str):
            return ""
        text = tag.strip().strip("()[]{} ").strip()
        text = re.sub(r":\s*[\d.]+\s*$", "", text).strip()
        text = text.replace("_", " ").lower()
        return re.sub(r"\s+", " ", text).strip()

    @classmethod
    def _split_tag_text(cls, text):
        """按未被括号包裹的逗号切分 tag 列表（保留 (tag:1.2) 这类权重语法）。"""
        if not isinstance(text, str) or not text.strip():
            return []
        return [part.strip() for part in re.split(r",(?![^()]*\))", text) if part.strip()]

    def _negative_tag_set(self, workflow):
        """工作流负面节点与配置 negative_prompt 里出现的 tag 集合。

        配置里的 neg_node_id 可能指向一个已不存在于当前工作流的节点（换工作流后很常见），
        这种情况下按采样器的 negative 连线回退取值，避免负面词过滤失效。
        """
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
            for key in ("text", "string", "negative", "text_negative", "prompt"):
                value = inputs.get(key)
                if isinstance(value, str) and value.strip():
                    tags.update(
                        self._normalize_tag_text(item)
                        for item in self._split_tag_text(value)
                    )
                    break
        tags.update(
            self._normalize_tag_text(item)
            for item in self._split_tag_text(self.neg_prompt or "")
        )
        tags.discard("")
        return tags

    def _strip_negative_tags(self, workflow, prompt):
        """把误写进正向提示词的负面 tag 去掉，保证负面词只出现在负面节点里。"""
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

    def _workflow_label(self, workflow_file: str = None) -> str:
        """日志用的工作流名：显式指定时取该文件名，否则取全局当前工作流。"""
        name = str(workflow_file or "").strip()
        if not name:
            return self.wf_filename
        try:
            return self._resolve_workflow_path(name).name
        except ValueError:
            return name

    def _inject_params(
        self,
        workflow,
        prompt,
        lora_selections=None,
        write_prompt=True,
        apply_lora_selections=False,
        workflow_file: str = None,
    ):
        """注入提示词/步数/种子，并返回本次实际使用的 (input, neg, output) 节点 ID。

        显式传入 ``workflow_file`` 时，自动识别出的节点 ID 只在本调用内生效，
        调用结束后恢复实例原值 —— 这样页面级图生图换用别的工作流不会污染
        文生图正在使用的节点配置。
        """
        isolated = bool(str(workflow_file or "").strip())
        saved = (self.input_id, self.neg_node_id, self.output_id)
        try:
            self._inject_params_impl(
                workflow,
                prompt,
                lora_selections,
                write_prompt,
                apply_lora_selections,
                workflow_file,
            )
            return (self.input_id, self.neg_node_id, self.output_id)
        finally:
            if isolated:
                self.input_id, self.neg_node_id, self.output_id = saved

    def _inject_params_impl(
        self,
        workflow,
        prompt,
        lora_selections=None,
        write_prompt=True,
        apply_lora_selections=False,
        workflow_file: str = None,
    ):
        """Inject prompt, optional LoRA selections, steps overrides, and seeds into workflow."""
        if not write_prompt:
            # 原生图生图工作流：只刷新种子与步数覆盖，绝不改写工作流自带的提示词。
            prompt = None
            lora_selections = None
        self._ensure_node_ids(workflow, workflow_file)
        prompt, removed_negative = self._strip_negative_tags(workflow, prompt)
        if removed_negative:
            logger.info(
                f"[ComfyUI] 已从正向提示词移除 {len(removed_negative)} 个与负面提示词重复的 tag: "
                + ", ".join(removed_negative)
            )
        if prompt is not None:
            node = workflow.get(self.input_id)
            if not node:
                message = (
                    f"工作流 {self._workflow_label(workflow_file)} 中没有输入节点 {self.input_id}；"
                    "请检查插件配置里的 input_node_id（正向提示词节点），或把工作流改成 API 格式"
                )
                logger.error(f"critical: {message}")
                raise ValueError(message)

            inputs = node.get("inputs", {})
            target_keys = [
                "text",
                "opt_text",
                "string",
                "text_positive",
                "positive",
                "prompt",
                "wildcard_text",
            ]
            for key in target_keys:
                if key in inputs:
                    inputs[key] = prompt
                    break

        if prompt is not None and self.neg_node_id and self.neg_prompt:
            neg_node = workflow.get(self.neg_node_id)
            if neg_node:
                n_inputs = neg_node.get("inputs", {})
                n_keys = ["text", "string", "negative", "text_negative", "prompt"]
                for n_key in n_keys:
                    if n_key in n_inputs:
                        existing_neg = str(n_inputs.get(n_key, "")).strip()
                        config_neg = self.neg_prompt.strip()

                        if existing_neg and config_neg:
                            n_inputs[n_key] = f"{existing_neg}, {config_neg}"
                        elif config_neg:
                            n_inputs[n_key] = config_neg
                        break

        if (self.lora_control_enabled or apply_lora_selections) and lora_selections:
            applied = self._apply_lora_selections(workflow, lora_selections)
            if applied:
                logger.info(f"[ComfyUI] applied LoRA selections: {', '.join(applied)}")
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

        base_seed = random.randint(1, 999999999999999)
        ks_count = 0
        offset = 0

        for _, node_data in workflow.items():
            if not isinstance(node_data, dict):
                continue
            n_inputs = node_data.get("inputs", {})
            if not isinstance(n_inputs, dict):
                continue

            changed = False

            if "seed" in n_inputs:
                n_inputs["seed"] = base_seed + offset
                offset += 1
                changed = True

            if "noise_seed" in n_inputs:
                n_inputs["noise_seed"] = base_seed + offset
                offset += 1
                changed = True

            if changed:
                ks_count += 1

        logger.info(
            f"[ComfyUI] base seed: {base_seed}, updated {ks_count} seed/noise_seed inputs"
        )

    def _load_steps_override(self, workflow_file: str = None) -> dict:
        """Load steps override sidecar for the current workflow."""
        try:
            path = self._resolve_workflow_path(workflow_file)
            stem = path.stem
            sidecar = path.parent / f"{stem}.steps.json"

            if not sidecar.exists():
                return {}

            with open(sidecar, "r", encoding="utf-8") as f:
                data = json.load(f)

            if not isinstance(data, dict):
                return {}

            result = {}
            for key, value in data.items():
                if isinstance(value, dict) and "steps" in value:
                    steps = value.get("steps")
                    if isinstance(steps, (int, float)) and steps > 0:
                        result[str(key)] = int(steps)
                elif isinstance(value, (int, float)) and value > 0:
                    result[str(key)] = int(value)

            return result

        except Exception as e:
            logger.warning(f"[ComfyUI] failed to read steps override file: {e}")
            return {}

    def _apply_steps_override(self, workflow: dict, overrides: dict):
        """
        Override steps by node id.

        Only targets steps/steps_total fields that reference the requested ParameterBreak nodes.
        """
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
        steps_keys = ("steps", "steps_total")

        for nid, node_data in workflow.items():
            if not isinstance(node_data, dict):
                continue

            n_inputs = node_data.get("inputs", {})
            if not isinstance(n_inputs, dict):
                continue

            for key in steps_keys:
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

    def _img2img_target_pixels(self, workflow):
        """图生图目标像素量：优先取 Latent/Params 类节点的 width/height 字面量。"""
        preferred = None
        fallback = None
        for node in workflow.values():
            if not isinstance(node, dict):
                continue
            ins = node.get("inputs", {})
            if not isinstance(ins, dict):
                continue
            w, h = ins.get("width"), ins.get("height")
            if not (isinstance(w, int) and isinstance(h, int) and 0 < w <= 8192 and 0 < h <= 8192):
                continue
            name = str(node.get("class_type", "")).lower()
            px = w * h
            if "latent" in name or "params" in name:
                if preferred is None or px > preferred:
                    preferred = px
            elif fallback is None or px > fallback:
                fallback = px
        return preferred or fallback

    def _prepare_img2img_input(self, image_path, workflow):
        """QQ 压缩图常低于工作流目标分辨率：Lanczos 等比放大到目标像素量。
        返回 (上传路径, 临时文件或 None)；无 PIL 或已达标时原样返回。"""
        try:
            from PIL import Image as PILImage
        except ImportError:
            return image_path, None
        try:
            with PILImage.open(image_path) as im:
                w, h = im.size
                target = self._img2img_target_pixels(workflow)
                if not target or w * h >= target * 0.9:
                    return image_path, None
                scale = (target / (w * h)) ** 0.5
                nw = max(8, round(w * scale / 8) * 8)
                nh = max(8, round(h * scale / 8) * 8)
                up = im.convert("RGB").resize((nw, nh), PILImage.LANCZOS)
                base = getattr(self, "data_dir", None)
                import tempfile
                folder = base if base else pathlib_Path(tempfile.gettempdir())
                folder.mkdir(parents=True, exist_ok=True)
                tmp = folder / f"redraw_upscale_{os.urandom(4).hex()}.png"
                up.save(tmp, format="PNG")
                logger.info(f"[ComfyUI] img2img 输入过小（{w}x{h}），已放大到 {nw}x{nh} 以匹配工作流分辨率")
                return str(tmp), tmp
        except Exception as exc:
            logger.warning(f"[ComfyUI] img2img 输入预处理失败，使用原图: {exc}")
            return image_path, None
    def _find_native_image_node(self, workflow):
        """工作流自带且唯一的 LoadImage 节点 id；没有或多个则返回 None。"""
        load_ids = [
            str(nid)
            for nid, node in workflow.items()
            if isinstance(node, dict) and str(node.get("class_type", "")) == "LoadImage"
        ]
        if len(load_ids) == 1:
            return load_ids[0]
        if len(load_ids) > 1:
            logger.info(f"[ComfyUI] 工作流含 {len(load_ids)} 个 LoadImage 节点，退回通用 img2img 改造")
        return None

    def _find_vae_node_id(self, workflow):
        """Locate the node that provides the VAE for image encoding.

        Preference order: the node referenced by a VAEDecode-family "vae" input,
        otherwise the first VAELoader. Returns a node id string or None."""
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
        if decode_vae:
            return decode_vae
        if vae_loaders:
            return vae_loaders[0]
        return None

    def _apply_img2img(self, workflow, image_name, denoise):
        """Convert a loaded text-to-image workflow into image-to-image in place.

        Adds a LoadImage + VAEEncode pair and repoints every KSampler/
        KSamplerAdvanced latent_image input at the encoded latent, lowering
        denoise so the original image survives. Returns
        (sampler_count, error_message); sampler_count 0 means not eligible."""
        sampler_ids = []
        for nid, node in workflow.items():
            if not isinstance(node, dict):
                continue
            ct = str(node.get("class_type", ""))
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            if ct in ("KSampler", "KSamplerAdvanced") and "latent_image" in inputs:
                sampler_ids.append(str(nid))
        if not sampler_ids:
            return 0, "当前工作流没有 KSampler/KSamplerAdvanced 采样节点，无法改造成图生图"
        vae_id = self._find_vae_node_id(workflow)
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
        try:
            denoise_val = max(0.0, min(1.0, float(denoise)))
        except (TypeError, ValueError):
            denoise_val = 0.55
        for sid in sampler_ids:
            node = workflow[sid]
            node["inputs"]["latent_image"] = [encode_id, 0]
            if "denoise" in node["inputs"]:
                node["inputs"]["denoise"] = denoise_val
        return len(sampler_ids), None

    async def upload_image(self, image_path):
        """Upload a local image into ComfyUI input directory.

        Returns (server_filename, error_message)."""
        try:
            with open(image_path, "rb") as fp:
                data = fp.read()
        except Exception as e:
            return None, f"读取图片失败: {e}"
        suffix = Path(image_path).suffix.lower()
        if suffix not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
            suffix = ".png"
        name = "comfybot_" + "".join(random.choice("0123456789abcdef") for _ in range(8)) + suffix
        try:
            async with aiohttp.ClientSession() as session:
                form = aiohttp.FormData()
                form.add_field("image", data, filename=name, content_type="application/octet-stream")
                form.add_field("overwrite", "true")
                async with session.post(f"{self.url}/upload/image", data=form) as resp:
                    if resp.status != 200:
                        return None, f"上传图片失败: HTTP {resp.status}"
                    res = await resp.json()
                    return res.get("name") or name, None
        except Exception as e:
            return None, f"上传图片报错: {e}"

    # 各产品线默认的空潜空间节点类名，按优先级排列；探测不到就取第一个。
    _LATENT_CLASS_TABLE = {
        "sd15": ("EmptyLatentImage",),
        "sdxl": ("EmptyLatentImage",),
        "anime": ("EmptyLatentImage", "EmptySD3LatentImage"),
        "anima": ("EmptyLatentImage", "EmptySD3LatentImage"),
        "moss": ("EmptyFlux2LatentImage", "EmptySD3LatentImage", "EmptyLatentImage"),
    }
    _LATENT_CLASS_FALLBACK = ("EmptySD3LatentImage", "EmptyLatentImage", "EmptyFlux2LatentImage")

    def _sampler_node_ids(self, workflow):
        """能挂潜空间的采样节点 id（KSampler / KSamplerAdvanced）。"""
        ids = []
        for nid, node in workflow.items():
            if not isinstance(node, dict):
                continue
            class_type = str(node.get("class_type", ""))
            inputs = node.get("inputs")
            if isinstance(inputs, dict) and class_type in ("KSampler", "KSamplerAdvanced") and "latent_image" in inputs:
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
        """0% 生成用的宽高：显式参数 → 原图尺寸 → 工作流像素量取方形 → 1024。"""
        def _align(value):
            return max(256, int(round(float(value) / 8.0)) * 8)

        if width and height:
            return _align(width), _align(height)
        if image_path:
            try:
                from PIL import Image as PILImage

                with PILImage.open(image_path) as im:
                    w, h = im.size
                    if w and h:
                        return _align(w), _align(h)
            except Exception as exc:
                logger.debug(f"[ComfyUI] 0% 力度读取原图尺寸失败，改用工作流默认值: {exc}")
        target_px = self._img2img_target_pixels(workflow)
        if target_px:
            side = _align(max(256.0, float(target_px) ** 0.5))
            return side, side
        return 1024, 1024

    async def _latent_class_available(self, session, class_type):
        """探测 ComfyUI 是否有该节点类；网络异常返回 None（按乐观处理）。"""
        cached = self._latent_class_cache.get(class_type)
        if cached is not None:
            return cached
        try:
            async with session.get(f"{self.url}/object_info/{class_type}") as resp:
                if resp.status != 200:
                    self._latent_class_cache[class_type] = False
                    return False
                data = await resp.json()
                ok = isinstance(data, dict) and bool(data.get(class_type))
                self._latent_class_cache[class_type] = ok
                return ok
        except Exception as exc:
            logger.warning(f"[ComfyUI] 探测节点类 {class_type} 失败，按可用处理: {exc}")
            return None

    # 16 通道潜空间的模型特征：qwen-image / flux / sd3 / krea 系列都用它。
    _LATENT16_MARKERS = re.compile(
        r"qwen|flux|sd3|krea|hidream|chroma|lumina|kolors|seedream|wan|hunyuan", re.I
    )
    _LATENT4_MARKERS = re.compile(r"sd15|sd1[._-]?5|sdxl|sd[._-]?xl|anything|pony|illustrious|noobai", re.I)

    def _workflow_latent_candidates(self, workflow):
        """按工作流里实际加载的 VAE / UNet 名称判断潜空间格式。

        工作流文件名常带画风词（Anything、Anime），不足以判断通道数；模型与 VAE
        的路径才是可靠线索。返回候选类名元组，判断不出时返回 None。
        """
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
            async with aiohttp.ClientSession() as session:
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
        """图生图的采样阶段：潜空间来自图像编码（VAEEncode 之类）的采样节点。

        原生图生图工作流常有两级采样——先按原图重绘、再细化；只有第一级是图生图
        语义，第二级的潜空间来自上一级或编辑模型，改它会把中间结果丢掉。
        找不到图像编码来源时退回全部采样节点。
        """
        sampler_ids = self._sampler_node_ids(workflow)
        encoders = [sid for sid in sampler_ids
                    if self._latent_source_class(workflow, sid) and "Encode" in self._latent_source_class(workflow, sid)]
        return encoders or sampler_ids

    @staticmethod
    def _latent_source_class(workflow, sampler_id):
        node = workflow.get(str(sampler_id)) or {}
        inputs = node.get("inputs") if isinstance(node, dict) else None
        link = inputs.get("latent_image") if isinstance(inputs, dict) else None
        if not (isinstance(link, list) and len(link) == 2):
            return ""
        source = workflow.get(str(link[0])) or {}
        return str(source.get("class_type") or "") if isinstance(source, dict) else ""

    def _apply_native_denoise(self, workflow, denoise):
        """原生图生图工作流：把重绘力度写进图生图采样阶段的 denoise。"""
        try:
            value = max(0.0, min(1.0, float(denoise)))
        except (TypeError, ValueError):
            return 0
        count = 0
        for sid in self._img2img_sampler_ids(workflow):
            inputs = workflow[sid].get("inputs")
            if isinstance(inputs, dict) and "denoise" in inputs:
                inputs["denoise"] = value
                count += 1
        return count

    def _inject_native_prompt(self, workflow, prompt):
        """原生图生图工作流：把用户描述写进编辑指令节点，而不是静默丢弃。

        只认同时带图像输入（image / image1 / pixels）与文本输入
        （prompt / text / text_positive）的节点，避免误改采样器或解码器。
        """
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
            if class_type in ("KSampler", "KSamplerAdvanced", "CLIPTextEncode", "VAEDecode", "VAEEncode"):
                continue
            has_image = any(key in inputs for key in ("image", "image1", "images", "pixels", "latent_image"))
            if not has_image:
                continue
            for key in ("prompt", "text", "text_positive"):
                if isinstance(inputs.get(key), str):
                    inputs[key] = text
                    logger.info(f"[ComfyUI] 原生图生图：描述写入节点 {nid}.{key}（{class_type}）")
                    return str(nid)
        return ""

    async def _ensure_txt2img_latent(self, workflow, workflow_file: str = None, width=None, height=None,
                                     image_path=None):
        """0% 力度（不重绘）时让采样器改为从空潜空间生成。

        通用工作流的采样器本来就接在空潜空间上，原样返回；原生图生图工作流
        （自带 LoadImage + VAEEncode，如 K2 图生三次元）没有空潜空间，这里补
        一个 ``Empty*Latent*`` 节点并把采样器指过去，``denoise`` 归 1.0。
        返回 (潜空间节点 id, 错误信息)。
        """
        sampler_ids = self._sampler_node_ids(workflow)
        if not sampler_ids:
            return None, "当前工作流没有 KSampler/KSamplerAdvanced 采样节点，无法按 0% 力度（不重绘）生成"
        empties = self._empty_latent_node_ids(workflow)

        def _latent_source(sid):
            link = workflow[sid]["inputs"].get("latent_image")
            if isinstance(link, list) and len(link) == 2:
                return str(link[0]), workflow.get(str(link[0])) or {}
            return "", {}

        # 只有「潜空间来自图像编码」的采样器才是图生图的采样阶段，需要改成从空
        # 潜空间起步；后续细化阶段（潜空间来自上一级采样或编辑模型的输出）保持
        # 原样，否则会把已经画好的中间结果又丢掉。
        targets = [sid for sid in sampler_ids
                   if _latent_source(sid)[0] not in empties
                   and "Encode" in str(_latent_source(sid)[1].get("class_type") or "")]
        if not targets:
            targets = [sid for sid in sampler_ids if _latent_source(sid)[0] not in empties]
        if not targets:
            # 采样器本来就接在空潜空间上，0% 与文生图等价，无需改造。
            return (empties[0] if empties else None), None

        latent_id = empties[0] if empties else None
        if latent_id is None:
            class_type = await self._pick_latent_class(workflow, workflow_file)
            w, h = self._latent_size(workflow, width, height, image_path)
            latent_id = "comfybot_empty_latent"
            while latent_id in workflow:
                latent_id += "x"
            workflow[latent_id] = {
                "class_type": class_type,
                "inputs": {"width": w, "height": h, "batch_size": 1},
            }
            logger.info(f"[ComfyUI] 0% 力度补空潜空间节点 {latent_id} ({class_type}) {w}x{h}")
        for sid in targets:
            inputs = workflow[sid]["inputs"]
            inputs["latent_image"] = [latent_id, 0]
            if "denoise" in inputs:
                inputs["denoise"] = 1.0
        return latent_id, None

    async def generate_img2img(
        self,
        prompt,
        image_path,
        denoise=0.55,
        lora_selections=None,
        return_metadata=False,
        workflow_file: str = None,
        model_override: dict = None,
        cancel_event=None,
        width: int = None,
        height: int = None,
    ):
        """Generate with an input image and optionally return model metadata.

        ``workflow_file`` 为空时沿用全局当前工作流（QQ 指令与既有调用方零改动）；
        WebUI 图生图页可以传自己的文件名，不影响文生图正在用的工作流。
        ``model_override`` 形如 {"node_id": "2", "model_name": "x.safetensors"}，
        只改本次提交用的工作流副本，不写回文件。
        ``denoise`` 支持 0.0~1.0 全区间：0 表示不重绘（跳过原图与 VAEEncode，
        按文生图用所选模型生成），1 表示完全重画（原图细节不保留）。
        """
        metadata = {"models": []}
        resolved_wf = None
        try:
            resolved_wf = self._resolve_workflow_path(workflow_file)
        except ValueError as e:
            return (None, str(e), metadata) if return_metadata else (None, str(e))
        metadata["workflow"] = resolved_wf.name

        def _result(image, error):
            return (image, error, metadata) if return_metadata else (image, error)

        try:
            workflow = self._load_workflow(workflow_file)
        except Exception as e:
            return _result(None, str(e))
        if model_override:
            try:
                self._apply_model_override(workflow, model_override)
            except ValueError as exc:
                return _result(None, str(exc))
            metadata["model_override"] = dict(model_override)

        denoise_value = 0.55
        try:
            denoise_value = float(denoise)
        except (TypeError, ValueError):
            denoise_value = 0.55
        native_image_id = self._find_native_image_node(workflow)
        effective_output_id = self.output_id
        if denoise_value <= 0:
            # 0% 力度 = 不重绘：采样器改用空潜空间从零生成。原生图生图工作流
            # （自带 LoadImage，如 K2 图生三次元）的原图仍在条件链路上，所以照旧
            # 上传并把图填进它自己的 LoadImage 节点，只是不再编码成采样潜空间。
            resolved_loras = (
                self.resolve_lora_selections(lora_selections, workflow_file) if self.lora_control_enabled else []
            )
            if native_image_id:
                up_name, err = await self.upload_image(image_path)
                if not up_name:
                    return _result(None, err)
                node_inputs = workflow[native_image_id].setdefault("inputs", {})
                node_inputs["image"] = up_name
                try:
                    _, _, effective_output_id = self._inject_params(
                        workflow, None, None, write_prompt=False, workflow_file=workflow_file
                    )
                except ValueError as exc:
                    return _result(None, str(exc))
                self._inject_native_prompt(workflow, prompt)
                logger.info(f"[ComfyUI] img2img: 原生模式 0% 力度，参考图填入 LoadImage 节点 {native_image_id}")
            else:
                if str(prompt or "").strip():
                    prompt, injected_hints = self._inject_selected_lora_prompt_hints(str(prompt or ""), resolved_loras)
                    if injected_hints:
                        logger.info(f"[ComfyUI] injected LoRA prompt hints: {', '.join(injected_hints)}")
                else:
                    # 描述留空时保留工作流自带的提示词文本。
                    prompt = None
                try:
                    _, _, effective_output_id = self._inject_params(
                        workflow, prompt, resolved_loras, workflow_file=workflow_file
                    )
                except ValueError as exc:
                    return _result(None, str(exc))
            latent_id, latent_err = await self._ensure_txt2img_latent(
                workflow, workflow_file, width=width, height=height, image_path=image_path
            )
            if latent_err:
                return _result(None, latent_err)
            self._apply_size_override(workflow, width, height)
            logger.info(f"[ComfyUI] img2img: denoise=0 不重绘，采样器改用空潜空间 {latent_id} 从零生成")
        else:
            upload_src, upscale_tmp = image_path, None
            if not native_image_id:
                upload_src, upscale_tmp = self._prepare_img2img_input(image_path, workflow)
            try:
                up_name, err = await self.upload_image(upload_src)
                if not up_name:
                    return _result(None, err)
            finally:
                if upscale_tmp:
                    try:
                        os.remove(upscale_tmp)
                    except OSError:
                        pass
            if native_image_id:
                # 原生图生图工作流（自带 LoadImage，如 K2 图生三次元）：把图片填进
                # 工作流自带的输入节点，保留其潜空间链路，但重绘力度与用户描述要生效，
                # 否则 100% 也还是工作流自带的 0.18（等于「轻微调整」而非完全重画）。
                node_inputs = workflow[native_image_id].setdefault("inputs", {})
                node_inputs["image"] = up_name
                logger.info(f"[ComfyUI] img2img: 原生模式，图片填入 LoadImage 节点 {native_image_id}")
                _, _, effective_output_id = self._inject_params(
                    workflow, None, None, write_prompt=False, workflow_file=workflow_file
                )
                self._inject_native_prompt(workflow, prompt)
                applied = self._apply_native_denoise(workflow, denoise)
                logger.info(f"[ComfyUI] img2img: 原生模式 denoise={denoise} 写入 {applied} 个采样节点")
            else:
                resolved_loras = (
                    self.resolve_lora_selections(lora_selections, workflow_file) if self.lora_control_enabled else []
                )
                if str(prompt or "").strip():
                    prompt, injected_hints = self._inject_selected_lora_prompt_hints(str(prompt or ""), resolved_loras)
                    if injected_hints:
                        logger.info(f"[ComfyUI] injected LoRA prompt hints: {', '.join(injected_hints)}")
                else:
                    # 描述留空时保留工作流自带的提示词文本。
                    prompt = None
                try:
                    _, _, effective_output_id = self._inject_params(
                        workflow, prompt, resolved_loras, workflow_file=workflow_file
                    )
                except ValueError as exc:
                    return _result(None, str(exc))

                self._apply_size_override(workflow, width, height)

                sampler_count, conv_err = self._apply_img2img(workflow, up_name, denoise)
                if conv_err:
                    return _result(None, conv_err)
                logger.info(f"[ComfyUI] img2img: uploaded={up_name} denoise={denoise} samplers={sampler_count}")

        if return_metadata:
            metadata["models"] = self._extract_generation_models(workflow)

        client_id = str(random.randint(100000, 999999))
        async with aiohttp.ClientSession() as session:
            payload = {"prompt": workflow, "client_id": client_id}
            try:
                async with session.post(f"{self.url}/prompt", json=payload) as resp:
                    if resp.status != 200:
                        return _result(None, f"连接 ComfyUI 失败: {resp.status}")
                    res_json = await resp.json()
                    prompt_id = res_json.get("prompt_id")
            except Exception as e:
                return _result(None, f"请求报错: {str(e)}")

            deadline = time.monotonic() + self.gen_timeout
            while time.monotonic() < deadline:
                await asyncio.sleep(1)
                if cancel_event is not None and cancel_event.is_set():
                    await self._abort_prompt(session, prompt_id)
                    logger.info(f"[ComfyUI] 任务已取消 prompt_id={prompt_id}")
                    return _result(None, self.CANCELED_MESSAGE)
                try:
                    async with session.get(f"{self.url}/history/{prompt_id}") as h_resp:
                        if h_resp.status != 200:
                            continue
                        history = await h_resp.json()
                except Exception:
                    continue

                if prompt_id in history:
                    entry = history.get(prompt_id) or {}
                    status = entry.get("status") or {}
                    if status.get("status_str") == "error":
                        return _result(None, f"工作流执行失败: {status.get('messages') or '未知错误'}")
                    outputs = entry.get("outputs", {})
                    img_info = None

                    if effective_output_id and effective_output_id in outputs:
                        imgs = outputs[effective_output_id].get("images", [])
                        if imgs:
                            img_info = imgs[0]

                    if not img_info:
                        for node_out in outputs.values():
                            if "images" in node_out and node_out["images"]:
                                img_info = node_out["images"][0]
                                break

                    if img_info:
                        fname = img_info["filename"]
                        sfolder = img_info["subfolder"]
                        itype = img_info["type"]
                        img_url = f"{self.url}/view?filename={fname}&subfolder={sfolder}&type={itype}"

                        async with session.get(img_url) as img_res:
                            if img_res.status == 200:
                                return _result(await img_res.read(), None)
                            return _result(None, "下载图片失败")

                    return _result(None, "工作流执行完成，但未找到输出图片")

            return _result(None, f"生成超时（已等待 {self.gen_timeout} 秒仍未完成，可在插件配置 workflow_settings.timeout_seconds 调大）")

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
        """宽高比精确命中枚举返回枚举串，否则返回「自定义」。

        ComfyUI 端部分节点校验 aspect_ratio 与 width/height 的一致性：
        写「最接近」的枚举会被判非法，所以这里只认精确匹配（a*h == b*w）。
        """
        if height:
            for a, b, label in cls._ASPECT_RATIO_LABELS:
                if width * b == height * a:
                    return label
        return "自定义"

    async def _abort_prompt(self, session, prompt_id: str) -> None:
        """取消 ComfyUI 侧的任务：先从队列删掉，再对正在执行的任务发 interrupt。"""
        if not prompt_id:
            return
        try:
            async with session.post(f"{self.url}/queue", json={"delete": [prompt_id]}) as resp:
                await resp.read()
        except Exception as exc:
            logger.debug(f"[ComfyUI] 从队列移除任务失败 {prompt_id}: {exc}")
        try:
            async with session.post(f"{self.url}/interrupt", json={}) as resp:
                await resp.read()
        except Exception as exc:
            logger.debug(f"[ComfyUI] 中断当前任务失败 {prompt_id}: {exc}")

    def _apply_size_override(self, workflow: dict, width: int = None, height: int = None) -> int:
        """把出图尺寸写入工作流的 Latent 尺寸节点。

        目标节点：class_type 含 latent/params 且 inputs 里 width/height 都是
        数字字面量（非连线）的节点，如 EmptyLatentImage / EmptySD3LatentImage。
        显式传入 width/height（如 /画 指令末尾的分辨率）时优先使用；否则在
        image_size.enabled 开启时使用配置值；两者都没有则不修改（工作流默认）。
        改写时遵守节点 inputs.multiple 的取整要求（向下取整到该倍数，缺省 8），
        并同步 inputs.aspect_ratio：宽高比精确命中枚举（如 9:16 (Portrait
        Widescreen)）则写枚举串，否则写「自定义」，否则部分自定义节点校验
        会直接报错。返回更新的节点数。
        """
        if width is not None and height is not None:
            target_w, target_h = int(width), int(height)
            source = "指令参数"
        elif getattr(self, "size_override_enabled", False):
            target_w, target_h = self.size_width, self.size_height
            source = "配置覆盖"
        else:
            return 0
        updated = 0
        for node_id, node in (workflow or {}).items():
            if not isinstance(node, dict):
                continue
            cls = str(node.get("class_type", "")).lower()
            if "latent" not in cls and "params" not in cls:
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            w, h = inputs.get("width"), inputs.get("height")
            if not isinstance(w, (int, float)) or isinstance(w, bool):
                continue
            if not isinstance(h, (int, float)) or isinstance(h, bool):
                continue
            step = inputs.get("multiple")
            if isinstance(step, (int, float)) and not isinstance(step, bool) and int(step) >= 2:
                step = int(step)
            else:
                step = 8
            new_w = max(step, (int(target_w) // step) * step)
            new_h = max(step, (int(target_h) // step) * step)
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

    async def generate(self, prompt, lora_selections=None, img_width=None, img_height=None, apply_lora_selections=False, return_metadata=False, cancel_event=None):
        """Generate an image with the current workflow.

        img_width/img_height 为指令显式分辨率，优先于 image_size 配置覆盖；
        两者都未提供且配置覆盖未开启时保持工作流默认分辨率。
        apply_lora_selections 仅允许调用方显式启用本次生成 LoRA 选择。
        return_metadata 为历史记录调用方返回本次提交的模型快照，默认保持二元组兼容。
        """
        metadata = {"models": []}

        def _result(image, error):
            return (image, error, metadata) if return_metadata else (image, error)

        client_id = str(random.randint(100000, 999999))
        try:
            workflow = self._load_workflow()
        except Exception as e:
            return _result(None, str(e))

        allow_lora_selections = self.lora_control_enabled or bool(apply_lora_selections)
        resolved_loras = self.resolve_lora_selections(lora_selections) if allow_lora_selections else []
        prompt, injected_hints = self._inject_selected_lora_prompt_hints(str(prompt or ""), resolved_loras)

        if injected_hints:
            logger.info(f"[ComfyUI] injected LoRA prompt hints: {', '.join(injected_hints)}")

        try:
            self._inject_params(
                workflow, prompt, resolved_loras, apply_lora_selections=bool(apply_lora_selections)
            )
        except ValueError as exc:
            return _result(None, str(exc))

        self._apply_size_override(workflow, img_width, img_height)
        if return_metadata:
            metadata["models"] = self._extract_generation_models(workflow)

        async with aiohttp.ClientSession() as session:
            payload = {"prompt": workflow, "client_id": client_id}
            try:
                async with session.post(f"{self.url}/prompt", json=payload) as resp:
                    if resp.status != 200:
                        return _result(None, f"连接 ComfyUI 失败: {resp.status}")
                    res_json = await resp.json()
                    prompt_id = res_json.get("prompt_id")
            except Exception as e:
                return _result(None, f"请求报错: {str(e)}")

            deadline = time.monotonic() + self.gen_timeout
            while time.monotonic() < deadline:
                await asyncio.sleep(1)
                if cancel_event is not None and cancel_event.is_set():
                    await self._abort_prompt(session, prompt_id)
                    logger.info(f"[ComfyUI] 任务已取消 prompt_id={prompt_id}")
                    return _result(None, self.CANCELED_MESSAGE)
                try:
                    async with session.get(f"{self.url}/history/{prompt_id}") as h_resp:
                        if h_resp.status != 200:
                            continue
                        history = await h_resp.json()
                except Exception:
                    continue

                if prompt_id in history:
                    entry = history[prompt_id] or {}
                    status = entry.get("status") or {}
                    if status.get("status_str") == "error":
                        return _result(None, f"工作流执行失败: {status.get('messages') or '未知错误'}")
                    outputs = entry.get("outputs", {})
                    img_info = None

                    if self.output_id and self.output_id in outputs:
                        imgs = outputs[self.output_id].get("images", [])
                        if imgs:
                            img_info = imgs[0]

                    if not img_info:
                        for node_out in outputs.values():
                            if "images" in node_out and node_out["images"]:
                                img_info = node_out["images"][0]
                                break

                    if img_info:
                        fname = img_info["filename"]
                        sfolder = img_info["subfolder"]
                        itype = img_info["type"]
                        img_url = f"{self.url}/view?filename={fname}&subfolder={sfolder}&type={itype}"

                        async with session.get(img_url) as img_res:
                            if img_res.status == 200:
                                return _result(await img_res.read(), None)
                            return _result(None, "下载图片失败")

                    return _result(None, "工作流执行完成，但未找到输出图片")

            return _result(None, f"生成超时（已等待 {self.gen_timeout} 秒仍未完成，可在插件配置 workflow_settings.timeout_seconds 调大）")

    # ------------------------------------------------------------------
    # 图片反推 tag（image -> danbooru tags）
    # ------------------------------------------------------------------
    # 取消任务时统一返回的文案，调用方据此判定「已停止」而不是失败
    CANCELED_MESSAGE = "已停止本次任务"

    TAG_REVERSE_CLASSIFIER = "DanbooruTagClassifier"
    TAG_REVERSE_TAGGER = "WD14TaggerPlus"
    # API 模式下这些节点会永久等待前端点「继续」，提交前必须剪掉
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
        """删掉 root_ids，并递归删掉所有直接或间接依赖它们的节点。"""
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
        """按工作流实际节点决定要抓取哪些输出通道，返回 (plan, error)。"""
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

    async def generate_tag_reverse(self, image_path, workflow_file=None, enable_api_query=None, timeout_seconds=None, cancel_event=None):
        """对一张本地图片跑反推工作流，返回按类别分好的 tag。

        返回 (payload, error)；payload 含 workflow/image/prompt_id/elapsed/removed_nodes/categories/tags。
        """
        wf_name = str(workflow_file or self.tag_reverse_workflow or "wd_reverse_api.json").strip()
        wf_path = self.workflow_dir / wf_name
        if not wf_path.exists():
            return (None, f"反推工作流不存在: {wf_path}")
        try:
            with open(wf_path, "r", encoding="utf-8") as f:
                workflow = json.load(f)
        except Exception as e:
            return (None, f"读取反推工作流失败: {e}")
        if not isinstance(workflow, dict) or not workflow:
            return (None, "反推工作流内容为空或不是 API 格式 JSON")

        image_node_id = self._find_first_node_id(workflow, "LoadImage")
        if not image_node_id:
            return (None, "反推工作流里没有 LoadImage 节点，无法接收图片")

        start = time.monotonic()
        server_name, up_err = await self.upload_image(str(image_path))
        if up_err or not server_name:
            return (None, up_err or "上传图片失败")
        workflow[image_node_id].setdefault("inputs", {})["image"] = server_name

        classifier_id = self._find_first_node_id(workflow, self.TAG_REVERSE_CLASSIFIER)
        if classifier_id:
            node_inputs = workflow[classifier_id].setdefault("inputs", {})
            api_query = self.tag_reverse_enable_api_query if enable_api_query is None else bool(enable_api_query)
            node_inputs["启用API查询"] = bool(api_query)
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

        limit = float(timeout_seconds or self.tag_reverse_timeout or self.gen_timeout)
        client_id = str(random.randint(100000, 999999))
        async with aiohttp.ClientSession() as session:
            payload = {"prompt": workflow, "client_id": client_id}
            try:
                async with session.post(f"{self.url}/prompt", json=payload) as resp:
                    body = await resp.text()
                    if resp.status != 200:
                        return (None, f"提交反推任务失败: HTTP {resp.status} {body[:200]}")
                    try:
                        res_json = json.loads(body)
                    except Exception:
                        return (None, f"提交反推任务失败: 返回内容无法解析 {body[:200]}")
            except Exception as e:
                return (None, f"请求报错: {e}")

            prompt_id = res_json.get("prompt_id")
            if not prompt_id:
                node_errors = res_json.get("node_errors") or {}
                if node_errors:
                    return (None, f"反推工作流校验失败: {str(node_errors)[:400]}")
                return (None, f"提交反推任务失败: 未返回 prompt_id {str(res_json)[:200]}")

            deadline = time.monotonic() + limit
            while time.monotonic() < deadline:
                await asyncio.sleep(1)
                if cancel_event is not None and cancel_event.is_set():
                    await self._abort_prompt(session, prompt_id)
                    logger.info(f"[ComfyUI] 反推任务已取消 prompt_id={prompt_id}")
                    return (None, self.CANCELED_MESSAGE)
                try:
                    async with session.get(f"{self.url}/history/{prompt_id}") as h_resp:
                        if h_resp.status != 200:
                            continue
                        history = await h_resp.json()
                except Exception:
                    continue

                if prompt_id in history:
                    entry = history[prompt_id] or {}
                    status = entry.get("status") or {}
                    if status.get("status_str") == "error":
                        return (None, f"反推执行失败: {status.get('messages') or '未知错误'}")
                    outputs = entry.get("outputs", {}) or {}
                    categories = self._parse_tagcat_outputs(outputs, parsed_plan)
                    if not any(item["tags"] for item in categories):
                        for node_out in outputs.values():
                            values = node_out.get("text") if isinstance(node_out, dict) else None
                            if isinstance(values, list) and values:
                                raw = str(values[0] or "")
                                categories = [{
                                    "key": "all",
                                    "label": "全部标签",
                                    "tags": [t.strip() for t in re.split(r",\s*", raw) if t.strip()],
                                    "text": raw.strip(),
                                }]
                                break
                    return ({
                        "workflow": wf_name,
                        "image": server_name,
                        "prompt_id": prompt_id,
                        "elapsed": round(time.monotonic() - start, 2),
                        "removed_nodes": removed,
                        "categories": categories,
                        "tags": categories[0]["tags"] if categories else [],
                    }, None)

            return (None, f"反推超时（已等待 {int(limit)} 秒仍未完成）")
