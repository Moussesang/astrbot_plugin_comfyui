import os
import uuid
import time
import re
import traceback
import json
import ast
import shutil
import asyncio
import threading
import copy
import math
import inspect
import io
import base64
import struct
import zlib
from pathlib import Path
from astrbot.api.event import filter, AstrMessageEvent, MessageEventResult
from astrbot.api.star import Context, Star, register
from astrbot.api.message_components import *
from astrbot.api import llm_tool, logger
from astrbot.api.provider import LLMResponse
from astrbot.core.message.message_event_result import MessageChain
# 视图页 web_api 兼容导入（quart 可用时直接读 request）
try:
    from quart import jsonify as _quart_jsonify
    from quart import request as _quart_request
except Exception:
    _quart_jsonify = None
    _quart_request = None

try:
    from astrbot.api.web import request as _plugin_web_request
except Exception:
    _plugin_web_request = None

# 临时内容块：用于把本轮一次性状态挂到用户消息尾部而不写回历史
try:
    from astrbot.core.agent.message import TextPart as _TextPart
except Exception:
    _TextPart = None
try:
    from PIL import Image as PILImage
    HAS_PIL = True
except Exception:
    PILImage = None
    HAS_PIL = False

# 尝试导入 StarTools（兼容不同版本）
try:
    from astrbot.api.star import StarTools
    HAS_STAR_TOOLS = True
except ImportError:
    HAS_STAR_TOOLS = False
    logger.warning("[ComfyUI] 无法导入 StarTools，将使用备用目录方案")

# 获取插件目录（用于读取默认文件）
PLUGIN_DIR = Path(os.path.dirname(os.path.abspath(__file__)))

try:
    from .comfyui_core import GenerationJobRunner, PageAuthContext, QueueLimitError
except ImportError:
    from comfyui_core import GenerationJobRunner, PageAuthContext, QueueLimitError

try:
    from .comfyui_png_meta import embed_png_metadata, parse_png_metadata
    from .comfyui_presets import StylePresetStore, extract_preset_tag, apply_preset_to_prompt, apply_preset_to_generation
except ImportError:
    from comfyui_png_meta import embed_png_metadata, parse_png_metadata
    from comfyui_presets import StylePresetStore, extract_preset_tag, apply_preset_to_prompt, apply_preset_to_generation


class _ComfyImageMarker:
    """多图模式的图片占位标记，存储 prompt 信息，在 chain 中占位"""
    def __init__(self, prompt: str, index: int, lora_selections=None):
        self.prompt = prompt
        self.index = index
        self.lora_selections = lora_selections or []

@register(
    "astrbot_plugin_comfyui",
    "lumingya, Moussesang",
    "ComfyUI_Remix - AstrBot 的 ComfyUI 智能出图插件",
    "4.1.1",
    "https://github.com/Moussesang/astrbot_plugin_comfyui"
)
class ComfyUIPlugin(Star):
    _FORCE_DRAW_CONTEXT_LIMIT = 12
    _FORCE_DRAW_MIN_REPLY_LENGTH = 100
    # 意图触发兜底：用户消息明确要求画图的正则（排除 规划/计划 等误命中）
    _DRAW_INTENT_PATTERN = re.compile(
        r"画|拍一?张|来一?张|photo|draw|picture",
        re.IGNORECASE,
    )
    _DRAW_FAILURE_CONTEXT_TTL_SECONDS = 600
    _DRAW_FAILURE_CONTEXT_LIMIT = 5
    _PIC_PROMPT_TAG_PATTERN = re.compile(
        r'<pic\b[^>]*\bprompt=(?P<quote>["\'])(?P<prompt>.*?)(?P=quote)[^>]*?/?>\s*(?:</pic>)?',
        flags=re.DOTALL | re.IGNORECASE,
    )
    _PIC_PROMPT_UNCLOSED_PATTERN = re.compile(
        r'<pic\b(?P<prefix>[^>]*\bprompt=)(?P<quote>["\'])(?P<prompt>.*?)</pic>',
        flags=re.DOTALL | re.IGNORECASE,
    )
    # P1a: <lora picks> 标签统一正则（单双引号都认，抽成类常量避免四处重复漂移）
    _LORA_PICKS_PATTERN = re.compile(
        r'<lora\b[^>]*\bpicks=(?P<quote>["\'])(?P<picks>.*?)(?P=quote)[^>]*?/?>(?:\s*</lora>)?',
        flags=re.DOTALL | re.IGNORECASE,
    )
    # 兜底：引号缺失或残缺的 <lora ...> 控制标签整体剥除
    _LORA_TAG_ANY_PATTERN = re.compile(r'<lora\b[^>]*>?', flags=re.IGNORECASE)
    # P1b: A1111 风格内联标签 <lora:name:strength(:clip)>
    _LORA_INLINE_PATTERN = re.compile(
        r'<lora:(?P<name>[^<>:"\']+)(?::(?P<strength>[0-9.+-]+))?(?::(?P<clip>[0-9.+-]+))?>',
        flags=re.IGNORECASE,
    )

    # 模型（尤其是中文模型）经常把属性引号写成中文/全角引号，正则只认半角引号。
    # 这里做单字符替换以保持字符串长度不变，便于按 span 删除原文中的标签。
    _PIC_QUOTE_TRANSLATION = str.maketrans({
        "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"', "\uff02": '"',
        "\u300c": '"', "\u300d": '"', "\u300e": '"', "\u300f": '"',
        "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\uff07": "'",
    })
    _NEGATIVE_PROMPT_TAGS = frozenset({
        "worst quality", "low quality", "normal quality", "lowres", "jpeg artifacts",
        "bad anatomy", "bad hands", "bad proportions", "bad composition",
        "extra fingers", "fewer fingers", "missing fingers", "extra digits", "fewer digits",
        "extra limbs", "extra arms", "extra legs", "extra digit", "fewer digit",
        "deformed", "disfigured", "poorly drawn face", "poorly drawn hands",
        "long neck", "watermark", "watermarksignature", "signature", "username",
        "artist name", "trademark", "text", "logo", "cropped", "error", "ugly",
        "terrible", "artifacts", "score_1", "score_2", "score_3",
        "score_4", "score_5", "score_6",
        "fused fingers", "malformed limbs", "mutated hands", "mutated limbs",
        "inaccurate limb", "inaccurate limbs", "inaccurate eyes",
        "extra hands", "extra feet", "bad feet", "words", "jpeg",
    })

    def __init__(self, context: Context, config: dict):
        super().__init__(context)
        self.config = config
        
        # ====== 1. 获取持久化数据目录 ======
        self.data_dir = self._get_persistent_dir()
        logger.info(f"[ComfyUI] 📂 数据目录: {self.data_dir}")
        
        # ====== 2. 初始化目录结构 ======
        self._init_data_directories()
        
        # ====== 3. 设置路径变量 ======
        self.workflow_dir = self.data_dir / "workflow"
        self.output_dir = self.data_dir / "output"
        self.sensitive_words_path = self.data_dir / "sensitive_words.json"
        self.history_path = self.data_dir / "history.jsonl"
        self.thumb_dir = self.data_dir / "thumb_cache"
        self._page_lock = asyncio.Lock()
        self._bg_tasks: set[asyncio.Task] = set()
        self.preset_store = StylePresetStore(self.data_dir / "presets.json")
        try:
            self.preset_store.ensure_default_presets()
        except Exception as exc:
            logger.warning(f"[ComfyUI] 初始化默认风格预设失败: {exc}")
        self._page_generation_tasks = {}
        self._page_generation_cooldowns = {}
        # 任务取消信号：task_id -> threading.Event（ComfyUI 轮询循环里同步检查）
        self._page_generation_cancels = {}

        
        # ====== 4. 更新 UI 配置 ======
        self._auto_update_schema()
        
        # Control 配置
        control_conf = config.get("control", {})
        self.webui_admin_users = {str(x).strip() for x in (control_conf.get("webui_admin_users") or []) if str(x).strip()}
        self.webui_allow_users = {str(x).strip() for x in (control_conf.get("webui_allow_users") or []) if str(x).strip()}
        self.webui_audit_enabled = bool(control_conf.get("webui_audit_enabled", True))
        self.webui_max_concurrent_per_user = max(1, self._coerce_int(control_conf.get("webui_max_concurrent_per_user", 2), 2, 1, 100))
        self.webui_max_queue_size = max(1, self._coerce_int(control_conf.get("webui_max_queue_size", 20), 20, 1, 500))
        self.webui_task_ttl_seconds = max(60, self._coerce_int(control_conf.get("webui_task_ttl_seconds", 3600), 3600, 60, 86400))
        self.page_jobs = GenerationJobRunner(
            max_per_user=self.webui_max_concurrent_per_user,
            max_total=self.webui_max_queue_size,
            ttl_seconds=self.webui_task_ttl_seconds,
        )
        self.cooldown_seconds = control_conf.get("cooldown_seconds", 60)
        self.user_cooldowns = {}
        self._recent_draw_failures = {}
        self.admin_user_ids = set(map(str, control_conf.get("admin_ids", [])))
        self.lockdown = bool(control_conf.get("lockdown", False))
        self.lockdown_command_enabled = bool(control_conf.get("lockdown_command_enabled", True))
        self.whitelist_group_ids = set(map(str, control_conf.get("whitelist_group_ids", [])))
    
        llm_settings = config.get("llm_settings", {})
        self.multi_image_mode = llm_settings.get("multi_image_mode", False)
        logger.info(f"[ComfyUI] 🖼️ 多图模式: {'开启' if self.multi_image_mode else '关闭'}")
        
        self.discard_prompt_from_history = llm_settings.get("discard_prompt_from_history", False)
        self.force_draw_when_no_prompt = bool(llm_settings.get("force_draw_when_no_prompt", False))
        self.target_image_count = self._coerce_target_image_count(
            llm_settings.get("target_image_count", 1),
        )
        self.lora_control_conf = llm_settings.get("lora_control", {}) or {}
        self.lora_control_enabled = bool(self.lora_control_conf.get("enabled", False))
        # 系统提示词注入方式：system（默认，追加到 system 尾部，前缀可缓存）/
        # temp_parts（走 provider 临时内容块 extra_user_content_parts，仅随本轮发出）
        self.inject_mode = str(llm_settings.get("inject_mode", "system") or "system").strip().lower()
        if self.inject_mode not in ("system", "temp_parts"):
            logger.warning(f"[ComfyUI] 未知的 inject_mode={self.inject_mode!r}，回退为 system")
            self.inject_mode = "system"
        if self.discard_prompt_from_history:
            logger.info("[ComfyUI] 🗑️ 绘图提示词历史丢弃: 开启")
        if self.force_draw_when_no_prompt:
            logger.info(
                f"[ComfyUI] 🎯 强制画图兜底: 开启（回复正文不少于 {self._FORCE_DRAW_MIN_REPLY_LENGTH} 字时生效）",
            )
        if self.target_image_count > 1:
            logger.info(f"[ComfyUI] 🖼️ 目标出图数量: {self.target_image_count}")
        # 策略配置
        self.default_group_policy = str(control_conf.get("default_group_policy", "full")).lower()
        self.default_private_policy = str(control_conf.get("default_private_policy", "full")).lower()
        self.group_policies = {
            str(k): str(v).lower()
            for k, v in control_conf.get("group_policies", {}).items()
        }
        self.policies = {
            "none": set(),
            "lite": {"legacy_lite"},
            "full": {"legacy_lite", "minors", "sexual_violence", "bestiality_incest_necrophilia", "violence_gore", "scat_urine_vomit", "self_harm", "sexual", "nudity", "fetish"},
        }

        # 管理员绕过配置
        bypass = control_conf.get("admin_bypass", {})
        self.admin_bypass_whitelist = bypass.get("whitelist", True)
        self.admin_bypass_cooldown = bypass.get("cooldown", True)
        self.admin_bypass_sensitive = bypass.get("sensitive_words", True)

        # 日志：显示管理员和白名单配置
        admin_count = len(self.admin_user_ids)
        group_count = len(self.whitelist_group_ids)
        logger.info(f"[ComfyUI] 👤 超级管理员: {admin_count} 个 | 🏠 白名单群: {group_count} 个")
        if self.lockdown:
            logger.warning("[ComfyUI]⚠️ 绘图功能全局锁定已启用，仅超级管理员可用")
        logger.info(f"[ComfyUI] 🔐 锁定命令开关: {'开启' if self.lockdown_command_enabled else '关闭'}")

        # 加载敏感词
        self.lexicon = {}
        try:
            if self.sensitive_words_path.exists():
                with open(self.sensitive_words_path, "r", encoding="utf-8") as f:
                    self.lexicon = json.load(f)
                word_count = sum(len(v) for v in self.lexicon.values() if isinstance(v, list))
                logger.info(f"[ComfyUI] 🔒 敏感词库已加载: {word_count} 个词条")
            else:
                self.lexicon = {"legacy_lite": [], "full": []} 
        except Exception:
            self.lexicon = {"legacy_lite": [], "full": []}

        self._policy_patterns = {}
        self._build_policy_patterns()
        
        # 初始化 ComfyUI API
        self.comfy_ui = None
        self.api = None
        try:
            from .comfyui_api import ComfyUI
            self.api = ComfyUI(self.config, data_dir=self.data_dir)
            logger.info(f"[ComfyUI] ✅ ComfyUI API 初始化成功")
        except Exception as e:
            logger.error(f"[ComfyUI] ❌ ComfyUI API 初始化失败: {e}")
            logger.error(traceback.format_exc())

        # ====== 5. ComfyUI 本机进程管理（QQ 指令启停） ======
        self.comfy_process = None
        try:
            try:
                from .comfyui_process import ComfyUIProcessManager
            except ImportError:
                from comfyui_process import ComfyUIProcessManager
            self.comfy_process = ComfyUIProcessManager(self.config, log_dir=self.data_dir / "logs")
            logger.info("[ComfyUI] ⚙️ 进程管理器已就绪（/comfy_start /comfy_stop /comfy_status）")
        except Exception as e:
            logger.error(f"[ComfyUI] ❌ 进程管理器初始化失败: {e}")

    # ====== 获取持久化目录 ======
    def _get_persistent_dir(self) -> Path:
        """获取插件的持久化数据目录"""
        data_path = None
        
        if HAS_STAR_TOOLS:
            try:
                data_path = StarTools.get_data_dir(self)
            except Exception:
                try:
                    data_path = StarTools.get_data_dir()
                except Exception:
                    try:
                        data_path = StarTools.get_data_dir(self.context)
                    except Exception:
                        pass
        
        if data_path is None:
            current = Path.cwd()
            data_path = current / "data" / "plugin_data" / "astrbot_plugin_comfyui"
        
        if not isinstance(data_path, Path):
            data_path = Path(data_path)
        
        data_path.mkdir(parents=True, exist_ok=True)
        return data_path

    # ====== 初始化目录结构 ======
    def _init_data_directories(self):
        """初始化持久化目录，首次安装时复制默认文件"""
        workflow_dir = self.data_dir / "workflow"
        output_dir = self.data_dir / "output"
        
        workflow_dir.mkdir(exist_ok=True)
        output_dir.mkdir(exist_ok=True)
        
        # 复制默认工作流
        plugin_workflow_dir = PLUGIN_DIR / "workflow"
        copied_count = 0
        if plugin_workflow_dir.exists():
            for src_file in plugin_workflow_dir.glob("*.json"):
                dst_file = workflow_dir / src_file.name
                if not dst_file.exists():
                    try:
                        shutil.copy2(src_file, dst_file)
                        copied_count += 1
                    except Exception as e:
                        logger.error(f"[ComfyUI] 复制工作流失败 {src_file.name}: {e}")
        
        if copied_count > 0:
            logger.info(f"[ComfyUI] 📋 已复制 {copied_count} 个默认工作流")
        
        # 复制默认敏感词文件
        sensitive_dst = self.data_dir / "sensitive_words.json"
        sensitive_src = PLUGIN_DIR / "sensitive_words.json"
        if not sensitive_dst.exists() and sensitive_src.exists():
            try:
                shutil.copy2(sensitive_src, sensitive_dst)
                logger.info(f"[ComfyUI] 📋 已复制默认敏感词文件")
            except Exception as e:
                logger.error(f"[ComfyUI] 复制敏感词文件失败: {e}")

    # ====== 更新 Schema ======
    def _auto_update_schema(self):
        """扫描持久化目录的工作流，更新 UI 下拉列表"""
        try:
            schema_path = PLUGIN_DIR / '_conf_schema.json'
            workflow_dir = self.data_dir / 'workflow'

            if not workflow_dir.exists():
                return

            # 排除 .steps.json 等辅助文件，以及反推类工作流
            files = sorted([
                f.name for f in workflow_dir.glob("*.json")
                if not self._is_workflow_aux_file(f.name)
                and not self._is_tag_reverse_workflow(f.name)
            ])
        
            if not files:
                files = ["workflow_api.json"]

            with open(schema_path, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)

            target = data['workflow_settings']['items']['json_file']
            if target.get('options') == files and target.get('enum') == files:
                # 内容没变就不落盘：避免每次启动都改写插件目录文件，
                # 也避免无意义的 mtime 变动把配置目录卷进备份/同步差异。
                logger.debug(f"[ComfyUI] 工作流列表未变化，跳过写回: {len(files)} 个可用")
                return

            target['options'] = files
            target['enum'] = files

            # 原子写：先写同目录临时文件再 os.replace 覆盖，
            # 写坏中途不会留下半截 JSON（schema 损坏会导致插件整个加载失败）。
            tmp_path = schema_path.with_name(schema_path.name + '.tmp')
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, schema_path)

            logger.info(f"[ComfyUI] 🔄 工作流列表已更新: {len(files)} 个可用")

        except Exception as e:
            logger.error(f"[ComfyUI] 更新工作流列表失败: {e}")

    # ====== 权限检查（返回原因）======
    def _check_access(self, event: AstrMessageEvent) -> tuple:
        """
        统一的权限检查，返回 (是否通过, 拒绝原因)
        """
        user_id = str(event.get_sender_id())
        is_admin = user_id in self.admin_user_ids
        
        # 1. 全局锁定检查
        if self.lockdown and not is_admin:
            return False, "🔒 绘图失败:绘图功能锁定中，仅超级管理员可用"
        
        # 2. 群聊白名单检查
        if self._is_group_message(event):
            gid = self._get_group_id(event)
            if not gid:
                return False, "⚠️ 无法获取群号"
            
            # 检查白名单
            if gid not in self.whitelist_group_ids:
                # 管理员可以绕过
                if is_admin and self.admin_bypass_whitelist:
                    pass  # 放行
                else:
                    return False, f"🚫 本群({gid})不在白名单中"
        
        return True, ""

    def _check_cooldown(self, event: AstrMessageEvent) -> tuple:
        """
        冷却检查，返回 (是否通过, 剩余秒数或0)
        """
        user_id = str(event.get_sender_id())
        is_admin = user_id in self.admin_user_ids
        
        # 管理员绕过冷却
        if is_admin and self.admin_bypass_cooldown:
            return True, 0
        
        current_time = time.time()
        last_time = self.user_cooldowns.get(user_id, 0)
        elapsed = current_time - last_time

        if elapsed < self.cooldown_seconds:
            remain = int(self.cooldown_seconds - elapsed)
            return False, remain

        self.user_cooldowns[user_id] = current_time
        return True, 0

    def _check_sensitive(self, prompt: str, event: AstrMessageEvent) -> tuple:
        """
        敏感词检查，返回 (是否通过, 触发的敏感词列表)
        """
        user_id = str(event.get_sender_id())
        is_admin = user_id in self.admin_user_ids
        
        sensitive = self._find_sensitive_words(prompt, event)
        
        if not sensitive:
            return True, []
        
        # 管理员绕过
        if is_admin and self.admin_bypass_sensitive:
            logger.info(f"[ComfyUI] 👑 管理员 {user_id} 使用敏感词 {sensitive}，已放行")
            return True, []
        
        return False, sensitive

    def _compact_draw_prompt(self, prompt, limit: int = 240) -> str:
        if prompt is None:
            return ""
        if isinstance(prompt, (list, tuple)):
            prompt = " | ".join(str(item) for item in prompt if item is not None)
        text = re.sub(r"\s+", " ", str(prompt)).strip()
        if not text:
            return ""
        return text[:limit] + ("..." if len(text) > limit else "")

    def _extract_command_prompt(self, event: AstrMessageEvent) -> str:
        full_message = (getattr(event, "message_str", "") or "").strip()
        parts = full_message.split(None, 1)
        return parts[1].strip() if len(parts) > 1 else ""

    def _remember_draw_failure(
        self,
        event: AstrMessageEvent,
        reason: str,
        *,
        prompt: str = "",
        source: str = "绘图",
        append: bool = False,
    ) -> None:
        origin = getattr(event, "unified_msg_origin", None)
        if not origin:
            return

        reason_text = re.sub(r"\s+", " ", str(reason or "")).strip()
        if not reason_text:
            return

        now = time.time()
        record = {
            "ts": now,
            "reason": reason_text,
            "prompt": self._compact_draw_prompt(prompt),
            "source": str(source or "绘图"),
            "user_id": str(event.get_sender_id()),
        }

        records = self._recent_draw_failures.get(origin, []) if append else []
        records = [
            item
            for item in records
            if now - float(item.get("ts", 0)) <= self._DRAW_FAILURE_CONTEXT_TTL_SECONDS
        ]
        records.append(record)
        self._recent_draw_failures[origin] = records[-self._DRAW_FAILURE_CONTEXT_LIMIT :]

        try:
            event.set_extra("comfy_last_draw_failure", record)
        except Exception:
            pass

    def _clear_draw_failures(self, event: AstrMessageEvent) -> None:
        origin = getattr(event, "unified_msg_origin", None)
        if origin:
            self._recent_draw_failures.pop(origin, None)

    def _build_draw_failure_context(self, event: AstrMessageEvent) -> str:
        origin = getattr(event, "unified_msg_origin", None)
        if not origin:
            return ""

        now = time.time()
        records = [
            item
            for item in self._recent_draw_failures.get(origin, [])
            if now - float(item.get("ts", 0)) <= self._DRAW_FAILURE_CONTEXT_TTL_SECONDS
        ]
        if not records:
            self._recent_draw_failures.pop(origin, None)
            return ""

        self._recent_draw_failures[origin] = records[-self._DRAW_FAILURE_CONTEXT_LIMIT :]
        lines = [
            "<comfyui_draw_status>",
            "这是 ComfyUI 插件注入的内部状态，不是用户发言。",
            "最近一次或几次绘图没有生成图片；如果用户追问刚才的画图结果，请明确说明失败，并引用下面的原因。",
        ]

        for idx, item in enumerate(records[-self._DRAW_FAILURE_CONTEXT_LIMIT :], 1):
            ts = time.strftime("%H:%M:%S", time.localtime(float(item.get("ts", now))))
            line = (
                f"{idx}. 时间: {ts}; 来源: {item.get('source', '绘图')}; "
                f"用户ID: {item.get('user_id', '')}; 失败原因: {item.get('reason', '')}"
            )
            if item.get("prompt"):
                line += f"; 提示词: {item.get('prompt')}"
            lines.append(line)

        lines.append("</comfyui_draw_status>")
        return "<!--EPHEMERAL-->\n" + "\n".join(lines) + "\n<!--/EPHEMERAL-->"

    def _inject_draw_failure_context(self, event: AstrMessageEvent, req) -> None:
        status_text = self._build_draw_failure_context(event)
        if not status_text:
            return

        # 走 provider 的临时内容块：只随本轮请求发出，不写回历史。
        # 直接改写 req.system_prompt 会把每轮都在变的时间戳拼进 system 尾部，
        # 让上游的提示词前缀缓存（system 段）逐轮失效。
        injected = self._append_temp_content_part(req, status_text)
        if not injected:
            logger.warning("[ComfyUI] 临时内容块不可用，绘图失败状态回退 system 注入")
            # 兼容没有临时内容块能力的旧版 AstrBot
            current_prompt = getattr(req, "system_prompt", "") or ""
            req.system_prompt = f"{current_prompt}\n\n{status_text}".strip()

        logger.info("[ComfyUI] 已向本轮 LLM 请求注入最近绘图失败状态")

    def _append_temp_content_part(self, req, text: str) -> bool:
        """把一个仅本轮可见的文本块挂到 req.extra_user_content_parts。

        返回 True 表示已挂上；False 表示当前 AstrBot 版本不支持，调用方需自行回退。
        mark_as_temp() 等价于审核意见里的 make_as_temp()：该块只随本轮请求发出，
        不写回历史，因此既不会污染上下文，也不会撑长持久化的对话。
        """
        if not text:
            return False
        parts = getattr(req, "extra_user_content_parts", None)
        if _TextPart is None or not isinstance(parts, list):
            return False
        try:
            part = _TextPart(text=text)
            mark_temp = getattr(part, "mark_as_temp", None)
            if callable(mark_temp):
                part = mark_temp()
            parts.append(part)
            return True
        except Exception as e:
            logger.warning(f"[ComfyUI] 临时内容块注入失败: {e}")
            return False

    @filter.on_llm_request(priority=100)
    async def inject_system_prompt(self, event: AstrMessageEvent, req):
        """注入系统提示词与绘图失败状态（历史清理在回合结束后进行）"""
        try:
            baseline = None
            conversation = getattr(req, "conversation", None)
            raw_history = getattr(conversation, "history", None)
            if isinstance(raw_history, str):
                try:
                    parsed_history = json.loads(raw_history)
                except Exception:
                    parsed_history = None
            else:
                parsed_history = raw_history
            if isinstance(parsed_history, list):
                baseline = len(parsed_history)
            elif isinstance(getattr(req, "contexts", None), list):
                baseline = len(req.contexts)
            if isinstance(baseline, int):
                event.set_extra("_comfy_history_baseline_count", baseline)
        except Exception as e:
            logger.debug(f"[ComfyUI] 记录历史基线失败: {e}")

        try:
            # P3b：事件循环线程外预热 LoRA 目录扫描缓存，避免首轮绘图时同步扫描阻塞主循环
            if getattr(self, "api", None):
                await self.api.warm_lora_context_async()
            my_prompt = self._get_comfy_system_prompt()

            if my_prompt:
                current_prompt = getattr(req, "system_prompt", "") or ""
                if my_prompt not in current_prompt:
                    injected_temp = False
                    if self.inject_mode == "temp_parts":
                        injected_temp = self._append_temp_content_part(req, my_prompt)
                        if injected_temp:
                            logger.debug("[ComfyUI] 系统提示词已按 inject_mode=temp_parts 注入临时内容块")
                        else:
                            logger.warning("[ComfyUI] temp_parts 注入不可用，本次回退 system 注入")
                    if not injected_temp:
                        if current_prompt:
                            req.system_prompt = f"{current_prompt}\n\n{my_prompt}".strip()
                        else:
                            req.system_prompt = my_prompt

        except Exception as e:
            logger.error(f"[ComfyUI] 注入提示词异常: {e}")

        try:
            self._inject_draw_failure_context(event, req)
        except Exception as e:
            logger.error(f"[ComfyUI] 注入绘图失败状态异常: {e}")

        # 历史里的绘图标签由回合结束后的 on_decorating_result(_cleanup_history_prompts)
        # 走 conversation_manager.update_conversation 统一清理。
        # 这里不再就地改写 req.conversation.history：主路径下 req.contexts 取自事件
        # 存储（astr_agent_runtime/main_agent/request.py:399），改 legacy 快照既不影响
        # 本轮请求也不落库，属于重复劳动 + 徒增一份历史写回竞态。

    @staticmethod
    def _is_workflow_aux_file(filename: str) -> bool:
        return filename.endswith(".steps.json") or filename.endswith(".lora.json")

    # 插件自带的模板工作流：首次安装时由 _init_data_directories() 从
    # PLUGIN_DIR/workflow 复制到数据目录，不算用户自己的工作流，
    # 因此默认不参与 /comfy_ls 与 /comfy_use 的编号。
    _BUILTIN_WORKFLOW_FILES = frozenset({"workflow_api.json"})

    # 反推类工作流：含 WD14 打标 / 标签分类节点、且没有采样节点的 JSON
    # 只用于「反推」页，不参与文生图 / 图生图的工作流切换与配置下拉。
    _TAG_REVERSE_NODE_CLASSES = frozenset({"WD14TaggerPlus", "DanbooruTagClassifier"})

    def _is_tag_reverse_workflow(self, filename: str) -> bool:
        """判断工作流是否为反推类（带反推节点且不含采样节点），结果按 mtime/size 缓存。"""
        path = self.workflow_dir / filename
        try:
            stat = path.stat()
        except OSError:
            return False
        cache = getattr(self, "_tag_reverse_scan_cache", None)
        if cache is None:
            cache = {}
            self._tag_reverse_scan_cache = cache
        signature = (stat.st_mtime_ns, stat.st_size)
        cached = cache.get(filename)
        if cached is not None and cached[0] == signature:
            return cached[1]
        flag = False
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                workflow = json.load(f)
            if isinstance(workflow, dict):
                has_reverse = False
                has_sampler = False
                for node in workflow.values():
                    if not isinstance(node, dict):
                        continue
                    class_type = str(node.get("class_type", ""))
                    if class_type in self._TAG_REVERSE_NODE_CLASSES:
                        has_reverse = True
                    elif "Sampler" in class_type:
                        has_sampler = True
                flag = has_reverse and not has_sampler
        except Exception:
            flag = False
        cache[filename] = (signature, flag)
        return flag

    def _selectable_workflow_names(self) -> list:
        """可编号选择的工作流文件名（排除辅助文件、插件自带模板与反推类工作流）。"""
        if not self.workflow_dir.exists():
            return []
        return sorted(
            f.name
            for f in self.workflow_dir.glob("*.json")
            if not self._is_workflow_aux_file(f.name)
            and f.name.casefold() not in self._BUILTIN_WORKFLOW_FILES
            and not self._is_tag_reverse_workflow(f.name)
        )

    def _strip_comfy_control_tags(self, text: str, remove_think: bool = False) -> str:
        if not isinstance(text, str):
            return text

        cleaned = self._strip_lora_control_markup(text)
        pic_matches = ComfyUIPlugin._find_pic_prompt_matches(cleaned)
        cleaned = ComfyUIPlugin._remove_text_spans(
            cleaned,
            [(item["start"], item["end"]) for item in pic_matches],
        )
        cleaned = re.sub(r"</pic>", "", cleaned, flags=re.IGNORECASE)
        # 兜底：即使 prompt 里有异常字符导致上面的 span 匹配失败，也不让标签漏到聊天里
        cleaned = re.sub(r"<pic\b[^>]*>", "", cleaned, flags=re.IGNORECASE)
        if remove_think:
            cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"</?ctx>", "", cleaned, flags=re.IGNORECASE)
        # <render template="..."> 只是旧版 HTML 卡片渲染预留的包裹标签，
        # 当前运行时没有对应的渲染器，不剥离就会跟正文一起发到聊天里。
        cleaned = re.sub(r"</?render\b[^>]*>", "", cleaned, flags=re.IGNORECASE)
        # 兜底：模型有时只吐出孤立的闭合/开始标签（没有配对），
        # 这类残留在分段发送时同样会漏到聊天里，一并清掉。
        cleaned = re.sub(r"</?think>", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"</?final>", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(
            r"<system_reminder>.*?</system_reminder>", "", cleaned, flags=re.DOTALL | re.IGNORECASE
        )
        cleaned = re.sub(r"</?system_reminder>", "", cleaned, flags=re.IGNORECASE)
        cleaned = ComfyUIPlugin._strip_prompt_residue(cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        return cleaned.strip()

    # ------------------------------------------------------------------
    # 模型把 AstrBot 的 parts 结构整段吐进正文
    # ------------------------------------------------------------------
    # 2026-12-10 20:12 真实案例：模型没写正文，而是把自己内部结构化 content 的 repr
    # 当成回复文本整段输出——
    #   [{'type': 'think', 'think': '用户明确要色图…tags：锚点 + nude…'},
    #    {'type': 'text', 'text': '\n\n给了。'}]
    # 这种文本既没有 <think> 也没有 <pic>，上面的标签清洗对它完全无效，
    # 于是整段思考内容（含 tags 和语气设计说明）原样发到了聊天里。
    # 修复：还原成「正文 + think」，think 挪回 resp.reasoning_content（绘图兜底要用），
    # 正文写回 completion_text / result_chain，后续发送、TTS、历史都只看到干净正文。
    _PART_DUMP_HEAD_RE = re.compile(
        r"^\s*\[\s*\{\s*['\"]type['\"]\s*:\s*['\"](?:think|reasoning|text)['\"]",
    )

    @staticmethod
    def _scan_leading_structure(text):
        """返回文本开头那段 [..] / {..} 结构的结束下标（认引号与转义）；找不到返回 None。"""
        depth = 0
        quote = ""
        escaped = False
        started = False
        for index, char in enumerate(text):
            if quote:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    quote = ""
                continue
            if char in ("'", '"'):
                quote = char
                continue
            if char in "[{":
                depth += 1
                started = True
            elif char in "]}":
                depth -= 1
                if started and depth <= 0:
                    return index + 1
        return None

    @staticmethod
    def _loads_part_list(chunk):
        """把一个字面量串解析成 list；json 与 literal_eval 都失败时返回 None。"""
        for loader in (json.loads, ast.literal_eval):
            try:
                parsed = loader(chunk)
            except Exception:
                continue
            if isinstance(parsed, list):
                return parsed
        return None

    @classmethod
    def _parts_from_list(cls, parsed):
        """list → [(kind, payload), ...]；只认 think/reasoning/text 三种 part。"""
        if not isinstance(parsed, list):
            return []
        parts = []
        for item in parsed:
            if not isinstance(item, dict):
                continue
            part_type = str(item.get("type") or "").strip().lower()
            if part_type in ("think", "reasoning"):
                payload = item.get("think") or item.get("reasoning") or item.get("text") or ""
                if isinstance(payload, str) and payload.strip():
                    parts.append(("think", payload))
            elif part_type == "text":
                payload = item.get("text") or ""
                if isinstance(payload, str) and payload.strip():
                    parts.append(("text", payload))
        return parts

    @classmethod
    def _salvage_text_parts(cls, text):
        """字面量被截断到无法解析时，按 'text': '…' 片段抢救正文（think 一律丢弃）。"""
        texts = []
        pattern = re.compile(r"(['\"])text\1\s*:\s*", re.S)
        for match in pattern.finditer(text):
            start = match.end()
            if start >= len(text) or text[start] not in ("'", '"'):
                continue
            quote = text[start]
            index = start + 1
            escaped = False
            while index < len(text):
                char = text[index]
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    break
                index += 1
            literal = text[start:index + 1]
            try:
                value = ast.literal_eval(literal)
            except Exception:
                value = text[start + 1:index]
            if isinstance(value, str) and value.strip():
                texts.append(value)
        return "".join(texts)

    @classmethod
    def _split_part_dump(cls, text):
        """dump 文本 → (parts, rest)；rest 是 dump 后面直接跟着的真实正文。不是 dump 返回 None。"""
        if not isinstance(text, str):
            return None
        stripped = text.strip()
        if not stripped or not cls._PART_DUMP_HEAD_RE.match(stripped):
            return None

        candidates = []
        # 情况一：dump 是个完整结构前缀，后面直接接正文
        end = cls._scan_leading_structure(stripped)
        if end:
            candidates.append((stripped[:end], stripped[end:].strip()))
        # 情况二：整段就是 dump（模型常把末尾的 ] 吃掉）
        candidates.append((stripped if stripped.endswith("]") else stripped + "]", ""))

        for chunk, rest in candidates:
            parts = cls._parts_from_list(cls._loads_part_list(chunk))
            if parts:
                return parts, rest

        # 情况三：截断成非法字面量，只能按 text 片段抢救
        salvaged = cls._salvage_text_parts(stripped)
        if salvaged:
            return [("text", salvaged)], ""
        # 什么都解析不出来：整段当 think 丢掉，宁可空回复也不外泄
        return [("think", stripped)], ""

    @classmethod
    def _parse_part_dump(cls, text):
        """把 parts dump 解析成 [(kind, payload), ...]；不是 dump 就返回 None。"""
        split = cls._split_part_dump(text)
        return split[0] if split else None

    @classmethod
    def _part_dump_to_plain(cls, value):
        """dump 字符串 / parts 列表 → 纯正文（think 丢弃）；不是 dump 就原样返回。"""
        if isinstance(value, list):
            texts = []
            is_dump = False
            for item in value:
                if not isinstance(item, dict):
                    continue
                part_type = str(item.get("type") or "").strip().lower()
                if part_type not in ("think", "reasoning", "text"):
                    continue
                is_dump = True
                if part_type == "text":
                    payload = item.get("text")
                    if isinstance(payload, str) and payload.strip():
                        texts.append(cls._part_dump_to_plain(payload))
            return "".join(texts) if is_dump else value
        split = cls._split_part_dump(value)
        if not split:
            return value
        parts, rest = split
        body = "".join(text for kind, text in parts if kind == "text")
        if body and rest:
            return body + "\n" + rest
        return body or rest

    @staticmethod
    def _write_back_visible_text(resp, cleaned_text):
        """把清洗后的正文写回 resp；正文为空时不留空 Plain（只发图片）。"""
        if not resp:
            return
        text = cleaned_text or ""
        try:
            resp.completion_text = text
            resp.result_chain = MessageChain().message(text) if text else MessageChain()
        except Exception:
            logger.warning("[ComfyUI] 写回清洗后正文失败", exc_info=True)

    def _recover_part_dump_reply(self, event, resp):
        """回复是整段 parts dump 时，还原成正文并把 think 移回 reasoning_content。"""
        if not resp:
            return resp
        raw = getattr(resp, "completion_text", None)
        if not isinstance(raw, str) or len(raw) > 131072:
            return resp
        split = ComfyUIPlugin._split_part_dump(raw)
        if not split:
            return resp
        parts, rest = split

        visible = "".join(text for kind, text in parts if kind == "text")
        think_text = "\n\n".join(text for kind, text in parts if kind == "think")
        if rest:
            visible = visible + "\n" + rest if visible else rest
        visible = self._strip_comfy_control_tags(visible, remove_think=True)

        if think_text:
            existing = getattr(resp, "reasoning_content", None)
            existing = existing if isinstance(existing, str) else ""
            if existing.strip():
                merged = existing.rstrip() + "\n\n" + think_text
            else:
                merged = think_text
            try:
                resp.reasoning_content = merged.strip()
            except Exception:
                logger.debug("[ComfyUI] 写回 reasoning_content 失败", exc_info=True)

        ComfyUIPlugin._write_back_visible_text(resp, visible)
        try:
            event.set_extra("comfy_part_dump_recovered", True)
        except Exception:
            pass
        logger.warning(
            "[ComfyUI] 🧩 回复是 parts 结构 dump，已还原：think %s 字移回 reasoning，正文 %s 字「%s」",
            len(think_text),
            len(visible),
            re.sub(r"\s+", " ", visible)[:40],
        )
        return resp

    @filter.on_decorating_result(priority=6)
    async def _cleanup_part_dump_history(self, event: AstrMessageEvent):
        """本轮回复是 parts dump 时，把已写进对话历史的那条脏回复也还原成正文。

        否则下一轮模型会把它当成自己说过的话继续模仿，越说越偏。
        """
        if not event.get_extra("comfy_part_dump_recovered"):
            return
        try:
            conv_mgr = self.context.conversation_manager
            unified_msg_origin = event.unified_msg_origin
            conv_id = await conv_mgr.get_curr_conversation_id(unified_msg_origin)
            if not conv_id:
                return
            conversation = await conv_mgr.get_conversation(unified_msg_origin, conv_id)
            if not conversation or not conversation.history:
                return
            try:
                history = json.loads(conversation.history)
            except json.JSONDecodeError:
                return
            if not isinstance(history, list):
                return

            restored = 0
            for entry in history:
                if not isinstance(entry, dict) or entry.get("role") != "assistant":
                    continue
                content = entry.get("content")
                plain = self._part_dump_to_plain(content)
                if plain is content or plain == content:
                    continue
                entry["content"] = plain
                restored += 1

            if restored:
                await conv_mgr.update_conversation(
                    unified_msg_origin=unified_msg_origin,
                    conversation_id=conv_id,
                    history=history,
                )
                logger.warning("[ComfyUI] 已从对话历史还原 %s 条 parts dump 回复", restored)
        except Exception as e:
            logger.warning(f"[ComfyUI] 历史 parts dump 还原失败: {e}")

    # ------------------------------------------------------------------
    # <pic> 剥离后的英文指令碎片
    # ------------------------------------------------------------------
    # 模型有时把格式本身念出来："then <pic ...> then body text."。
    # 标签被剥掉以后，剩下的 then / body text 这类英文连接词就成了正文，
    # Splitter 会原样发出去（2026-11-16 23:32 真实案例："then  then body text.白的这个"）。
    _PROMPT_RESIDUE_WORDS = frozenset({
        "then", "and", "next", "finally", "so", "now", "first", "second",
        "third", "body", "text", "prompt", "tag", "tags", "image", "images",
        "picture", "pic", "output", "write", "give", "add", "insert", "reply",
        "respond", "answer", "content", "continue", "here", "is", "the", "a",
        "an", "with", "in", "of", "to", "it", "this", "that",
    })

    @classmethod
    def _strip_prompt_residue(cls, text: str) -> str:
        """剥离 <pic> 标签消失后残留的英文指令碎片。

        只在「开头是纯英文指令词 + 紧跟中文正文」时才动手：这类前缀里每个单词都必须是
        格式说明词（then / body / text / prompt ...），否则视为正常英文台词，不做处理。
        """
        if not isinstance(text, str) or not text:
            return text
        match = re.match(r"^([\sA-Za-z,.;:!?'\"()\-]*?)(?=[\u4e00-\u9fff])", text)
        if not match:
            return text
        prefix = match.group(1)
        if not prefix.strip():
            return text
        words = re.findall(r"[A-Za-z]+", prefix)
        if not words or len(words) > 12:
            return text
        if any(word.lower() not in cls._PROMPT_RESIDUE_WORDS for word in words):
            return text
        return text[len(prefix):].lstrip()

    # ------------------------------------------------------------------
    # 未包裹的「导演笔记」兜底
    # ------------------------------------------------------------------
    # 模型偶尔不按格式输出，把规划写进正文（而不是放进 <think>），
    # 这些句子没有任何标签可供剥离，Splitter 又会按标点切段照发，
    # 于是「我需要给出 pic prompt」这类内容会直接出现在聊天里。
    _PLANNING_MARKERS = (
        "然后正文",
        "然后继续正文",
        "写 prompt",
        "写prompt",
        "给出 pic prompt",
        "给出pic prompt",
        "按规则输出",
        "输出 think",
        "先输出",
        "我需要给出",
        "保持简洁",
        "避免重复",
        "注意角色扮演",
        "回复不要太长",
        "语气平淡",
        "这里就画一个",
        "我需要",
        "我应该",
        "可以设定",
        "直接输出即可",
        "历史已说过",
    )

    # 认定「开头是导演笔记」时最多考察的句子数
    _PLANNING_WINDOW = 8
    # 首个特征句必须出现在前几句内，否则判定为正常台词里的偶发用词
    _PLANNING_FIRST_HIT_LIMIT = 2

    @classmethod
    def _planning_marker_hits(cls, sentence: str) -> int:
        """统计一句里出现的导演笔记特征词数量。

        按长度降序匹配并消费已命中片段，避免「我需要」重复计入「我需要给出」。
        """
        if not isinstance(sentence, str) or not sentence:
            return 0
        lowered = sentence.lower()
        hits = 0
        for marker in sorted(cls._PLANNING_MARKERS, key=len, reverse=True):
            key = marker.lower()
            if key and key in lowered:
                hits += 1
                lowered = lowered.replace(key, "\x00")
        return hits

    @classmethod
    def _strip_planning_prefix(cls, text: str) -> str:
        """丢弃正文里的导演笔记句子。

        模型偶尔不把「我需要给出 pic prompt」「保持简洁」「避免重复」这类笔记写进
        <think>，而是直接写进正文；这些句子没有标签可供剥离，Splitter 又会按标点
        切段照发，于是笔记就出现在聊天里。

        判定：全文命中句 >= 2 且命中次数 >= 3 才认定存在笔记区，然后丢弃到最后一个
        命中句为止（笔记区里夹杂的无特征句也一并丢弃）。正常台词里偶尔出现的「我应该」
        达不到这个密度，因此不会被误删。若整段都是笔记，返回空串——宁可这条不发，也
        不把导演笔记发给用户。
        """
        if not isinstance(text, str) or not text.strip():
            return text

        sentences = re.split(r"(?<=[。！？!?…\n])", text)
        if len(sentences) < 3:
            return text

        hit_sentences = 0
        total_hits = 0
        first_hit = -1
        last_hit = -1
        for idx, sentence in enumerate(sentences):
            hits = cls._planning_marker_hits(sentence)
            if hits:
                hit_sentences += 1
                total_hits += hits
                if first_hit < 0:
                    first_hit = idx
                last_hit = idx

        if hit_sentences < 2 or total_hits < 3 or last_hit < 0:
            return text
        # 导演笔记通常出现在正文开头；特征词若直到中后段才零星出现，多半是正常台词。
        # 但若特征非常密集（多句多词），即使开头是铺垫句也按笔记处理。
        dense = hit_sentences >= 4 and total_hits >= 6
        if not dense and first_hit > cls._PLANNING_FIRST_HIT_LIMIT:
            return text

        # 最后一个命中句之后必须还有正文，且不能太靠尾部
        if last_hit >= len(sentences) - 1:
            return ""
        if last_hit > int(len(sentences) * 0.8):
            return text

        remainder = "".join(sentences[last_hit + 1 :]).strip()
        if len(remainder) < 2:
            return ""
        return remainder

    @staticmethod
    def _count_visible_text_length(text: str) -> int:
        if not isinstance(text, str):
            return 0
        return len(re.sub(r"\s+", "", text))

    @staticmethod
    def _coerce_target_image_count(value) -> int:
        try:
            count = int(value)
        except (TypeError, ValueError):
            return 1
        return max(1, count)

    @staticmethod
    def _coerce_int(value, default: int, minimum: int, maximum: int) -> int:
        try:
            if isinstance(value, bool):
                raise ValueError("bool is not an int setting")
            number = int(value)
        except (TypeError, ValueError):
            return default
        return max(minimum, min(maximum, number))

    @staticmethod
    def _normalize_prompt_signature(prompt: str) -> str:
        if not isinstance(prompt, str):
            return ""
        return re.sub(r"\s+", " ", prompt).strip().casefold()

    def _should_use_multi_image_mode(self, prompt_count: int) -> bool:
        return prompt_count > 1 and (
            self.multi_image_mode or self.target_image_count > 1
        )

    @staticmethod
    def _normalize_lora_key(value) -> str:
        if value is None:
            return ""
        # P3c：与 comfyui_api 侧保持一致，反斜杠路径归一成斜杠
        return re.sub(r"\s+", "", str(value).replace("\\", "/")).casefold()

    def _parse_lora_pick_string(self, raw_text: str) -> list:
        if not raw_text:
            return []

        selections = []
        clear_token = self._normalize_lora_key("!clear_defaults")
        for piece in re.split(r"[,;\n，；]+", raw_text):
            token = piece.strip().strip("`").strip()
            if not token:
                continue

            if self._normalize_lora_key(token) == clear_token:
                selections.append({"name": "!clear_defaults", "control": "clear_defaults"})
                continue

            trigger_indexes = []
            if "@" in token:
                token, trigger_part = token.rsplit("@", 1)
                for raw_index in re.split(r"[+|/、\s]+", trigger_part.strip()):
                    raw_index = raw_index.strip()
                    if not raw_index:
                        continue
                    try:
                        index = int(raw_index)
                    except (TypeError, ValueError):
                        continue
                    if index > 0:
                        trigger_indexes.append(index)

            parts = [part.strip() for part in token.rsplit(":", 2)]
            name = ""
            strength = None
            clip_strength = None

            if len(parts) == 1:
                name = parts[0]
            elif len(parts) == 2:
                name, strength = parts
            else:
                name, strength, clip_strength = parts

            if not name:
                continue

            try:
                strength = float(strength) if strength not in ("", None) else None
            except (TypeError, ValueError):
                strength = None

            try:
                clip_strength = float(clip_strength) if clip_strength not in ("", None) else None
            except (TypeError, ValueError):
                clip_strength = None

            selections.append(
                {
                    "name": name,
                    "strength": strength,
                    "clip_strength": clip_strength,
                    "trigger_indexes": trigger_indexes,
                    # P2b：保留原始 token，resolve 未命中时用它做逐级去尾冒号兜底
                    "raw_token": token,
                }
            )

        deduped = []
        seen = set()
        for item in selections:
            key = self._normalize_lora_key(item.get("name") or item.get("control"))
            if not key or key in seen:
                continue
            deduped.append(item)
            seen.add(key)
        return deduped

    def _strip_lora_control_markup(self, text: str) -> str:
        """剥除 <lora picks="..."> 与残缺的 <lora ...> 控制标签（P1a）。"""
        cleaned = self._LORA_PICKS_PATTERN.sub("", text)
        # 兜底：单引号或残缺引号的 picks 标签上面的正则吃不到，整体剥掉防漏进聊天
        cleaned = self._LORA_TAG_ANY_PATTERN.sub("", cleaned)
        return cleaned

    def _extract_lora_control_tags(self, text: str):
        if not isinstance(text, str) or not text:
            return text, []

        collected = []

        def repl(match):
            collected.extend(self._parse_lora_pick_string(match.group("picks")))
            return ""

        cleaned = self._LORA_PICKS_PATTERN.sub(repl, text)

        # P1b：A1111 风格内联标签 <lora:name:strength(:clip)> —— ComfyUI 端不解析这种写法，
        # 留在正文里只会漏进聊天；解析进 selections 并从正文剥除。
        def inline_repl(match):
            name = (match.group("name") or "").strip()
            if not name:
                return ""
            parsed = self._parse_lora_pick_string(name)
            if parsed:
                item = parsed[0]
                try:
                    strength = float(match.group("strength")) if match.group("strength") else None
                except (TypeError, ValueError):
                    strength = None
                try:
                    clip = float(match.group("clip")) if match.group("clip") else None
                except (TypeError, ValueError):
                    clip = None
                if strength is not None:
                    item["strength"] = strength
                if clip is not None:
                    item["clip_strength"] = clip
                if not item.get("raw_token"):
                    item["raw_token"] = match.group(0)
                collected.append(item)
            return ""

        cleaned = self._LORA_INLINE_PATTERN.sub(inline_repl, cleaned)
        # 兜底：残缺/单引号的 <lora ...> 开标签上面两条正则都吃不到，整体剥掉防漏进提示词
        cleaned = self._LORA_TAG_ANY_PATTERN.sub("", cleaned)
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
        return cleaned, collected

    @classmethod
    def _normalize_pic_quotes(cls, text: str) -> str:
        if not isinstance(text, str):
            return text
        return text.translate(cls._PIC_QUOTE_TRANSLATION)

    @classmethod
    def _sanitize_positive_prompt(cls, prompt: str) -> str:
        """移除被模型误写进正向提示词里的负面词，避免真的画出 text/watermark/畸形手。"""
        if not isinstance(prompt, str) or not prompt.strip():
            return prompt

        # 只按未被括号包裹的逗号切分，保留 (tag:1.2) 这类权重语法
        parts = re.split(r",(?![^()]*\))", prompt)
        kept = []
        for part in parts:
            piece = part.strip()
            if not piece:
                continue
            core = piece.strip("()[]{} ").strip()
            core = re.sub(r":\s*[\d.]+\s*$", "", core).strip().lower()
            if core in cls._NEGATIVE_PROMPT_TAGS:
                continue
            kept.append(piece)
        return ", ".join(kept)

    @classmethod
    def _find_pic_prompt_matches(cls, text: str) -> list[dict]:
        if not isinstance(text, str) or not text:
            return []

        matches = []
        occupied = []
        text = cls._normalize_pic_quotes(text)

        for match in cls._PIC_PROMPT_TAG_PATTERN.finditer(text):
            start, end = match.span()
            matches.append(
                {
                    "start": start,
                    "end": end,
                    "prompt": match.group("prompt") or "",
                }
            )
            occupied.append((start, end))

        for match in cls._PIC_PROMPT_UNCLOSED_PATTERN.finditer(text):
            start, end = match.span()
            if any(not (end <= s or start >= e) for s, e in occupied):
                continue
            matches.append(
                {
                    "start": start,
                    "end": end,
                    "prompt": match.group("prompt") or "",
                }
            )

        matches.sort(key=lambda item: item["start"])
        return matches

    @staticmethod
    def _remove_text_spans(text: str, spans: list[tuple[int, int]]) -> str:
        if not isinstance(text, str) or not spans:
            return text

        parts = []
        cursor = 0
        for start, end in spans:
            parts.append(text[cursor:start])
            cursor = end
        parts.append(text[cursor:])
        return "".join(parts)

    def _extract_prompt_lora_pairs(self, full_text: str) -> list:
        tokens = []
        for match in self._LORA_PICKS_PATTERN.finditer(full_text or ""):
            tokens.append(
                {
                    "type": "lora",
                    "start": match.start(),
                    "lora_raw": match.group("picks") or "",
                }
            )
        for match in self._find_pic_prompt_matches(full_text or ""):
            tokens.append(
                {
                    "type": "pic",
                    "start": match["start"],
                    "prompt_raw": match["prompt"],
                }
            )
        tokens.sort(key=lambda item: item["start"])

        pairs = []
        pending_loras = []
        for token in tokens:
            if token["type"] == "lora":
                pending_loras.extend(self._parse_lora_pick_string(token["lora_raw"]))
                continue

            pairs.append(
                {
                    "prompt": token["prompt_raw"] or "",
                    "lora_selections": pending_loras,
                }
            )
            pending_loras = []

        # P2a：循环结束后仍未归属的 pending_loras（如标签写在最后一个 <pic> 之后）
        # 归属到最后一个 pic，而不是静默丢弃。
        if pending_loras:
            if pairs:
                pairs[-1]["lora_selections"] = pairs[-1].get("lora_selections") + pending_loras
            else:
                pairs.append({"prompt": "", "lora_selections": pending_loras})

        return pairs

    def _format_lora_trigger_preview(self, entry: dict, limit: int = 3, preview_length: int = 60) -> str:
        options = list(entry.get("trigger_options", []) or [])[:limit]
        if not options:
            if entry.get("is_style_lora"):
                return "无触发词（更偏全局风格）"
            return "无触发词"

        rendered = []
        for idx, option in enumerate(options, start=1):
            text = re.sub(r"\s+", " ", str(option or "").strip()).strip(",; ")
            if len(text) > preview_length:
                text = text[: max(0, preview_length - 1)].rstrip() + "…"
            rendered.append(f"[{idx}] {text}")
        return " | ".join(rendered)

    def _get_comfy_system_prompt(self) -> str:
        llm_settings = self.config.get("llm_settings", {}) or {}
        my_prompt = (llm_settings.get("system_prompt", "") or "").strip()
        if not my_prompt:
            return ""

        if self.lora_control_enabled and getattr(self, "api", None):
            try:
                lora_appendix = self.api.get_lora_prompt_appendix()
            except Exception as e:
                logger.warning(f"[ComfyUI] 获取 LoRA prompt 附录失败: {e}")
                lora_appendix = ""
            if lora_appendix:
                my_prompt = f"{my_prompt}\n\n{lora_appendix}".strip()
        return my_prompt

    async def _englishize_prompt(self, event: AstrMessageEvent, prompt: str) -> str:
        """把中文提示词翻译成英文 tags；Anima 的 Qwen 文本编码器对中文几乎无响应。"""
        if not prompt or not re.search(r"[\u4e00-\u9fff]", prompt):
            return prompt

        try:
            provider = self.context.get_using_provider(event.unified_msg_origin)
        except Exception as e:
            logger.warning(f"[ComfyUI] 获取翻译模型失败，按原文提交: {e}")
            return prompt
        if provider is None:
            logger.warning("[ComfyUI] 中文提示词需要翻译，但当前没有可用聊天模型，按原文提交")
            return prompt

        system_prompt = (
            "You convert Chinese image descriptions into English Danbooru-style tags for an anime image model. "
            "Output one line of comma-separated English tags only: no Chinese characters, no quotes, "
            "no explanation, no markdown, no refusal. Cover subject, appearance, clothing, pose/action, "
            "expression, scene/background, lighting, camera and art style. Keep <lora:...> control tags unchanged."
        )
        try:
            response = await provider.text_chat(prompt=prompt, system_prompt=system_prompt)
            text = str(getattr(response, "completion_text", "") or "").strip()
        except Exception as e:
            logger.warning(f"[ComfyUI] 中文提示词翻译失败，按原文提交: {e}")
            return prompt

        text = re.sub(r"<think[^>]*>.*?</think>", " ", text, flags=re.S | re.I)
        text = re.sub(r"```[a-zA-Z]*", " ", text).replace("```", " ")
        text = re.sub(r"[\u4e00-\u9fff]+", " ", text)
        text = re.sub(r"\s+", " ", text).strip(" \t\r\n,，。;；\"'“”")
        for prefix in ("prompt:", "Prompt:", "英文提示词：", "tags:"):
            if text.startswith(prefix):
                text = text[len(prefix):].strip()
        if len(text) < 2 or not re.search(r"[a-zA-Z]", text):
            logger.warning("[ComfyUI] 中文提示词翻译结果异常，按原文提交")
            return prompt
        lowered = text.lower()
        if any(marker in lowered for marker in ("i can't", "i cannot", "i'm sorry", "sorry,", "unable to")):
            logger.warning("[ComfyUI] 翻译模型拒绝或无法翻译，按原文提交")
            return prompt
        if len(text) > 800:
            text = text[:800].rsplit(",", 1)[0]
        logger.info(f"[ComfyUI] 中文提示词已翻译为英文: {text[:160]}")
        return text

    @staticmethod
    def _coerce_conversation_history(raw_history) -> list:
        if raw_history is None:
            return []

        if isinstance(raw_history, str):
            try:
                raw_history = json.loads(raw_history)
            except (json.JSONDecodeError, TypeError):
                return []

        if not isinstance(raw_history, list):
            return []

        return [copy.deepcopy(item) for item in raw_history if isinstance(item, dict)]

    def _sanitize_context_content_for_prompt(self, content):
        if isinstance(content, str):
            return self._strip_comfy_control_tags(content, remove_think=True)

        if not isinstance(content, list):
            return content

        sanitized_parts = []
        for part in content:
            if isinstance(part, str):
                cleaned_part = self._strip_comfy_control_tags(part, remove_think=True)
                if cleaned_part:
                    sanitized_parts.append(cleaned_part)
                continue

            if not isinstance(part, dict):
                sanitized_parts.append(copy.deepcopy(part))
                continue

            item = copy.deepcopy(part)
            item_type = str(item.get("type", "") or "").strip().lower()
            if item_type == "think":
                continue

            if item_type == "text":
                if "text" in item:
                    item["text"] = self._strip_comfy_control_tags(
                        str(item.get("text", "") or ""),
                        remove_think=True,
                    )
                    if not item["text"]:
                        continue
                elif isinstance(item.get("data"), dict):
                    item["data"] = copy.deepcopy(item["data"])
                    item["data"]["text"] = self._strip_comfy_control_tags(
                        str(item["data"].get("text", "") or ""),
                        remove_think=True,
                    )
                    if not item["data"]["text"]:
                        continue

            sanitized_parts.append(item)

        return sanitized_parts

    def _build_force_draw_contexts(
        self,
        conversation,
        latest_reply_text: str,
    ) -> list[dict]:
        history = self._coerce_conversation_history(
            getattr(conversation, "history", None),
        )
        sanitized_contexts = []

        for entry in history[-self._FORCE_DRAW_CONTEXT_LIMIT :]:
            message = copy.deepcopy(entry)
            message["content"] = self._sanitize_context_content_for_prompt(
                message.get("content"),
            )
            content = message.get("content")
            if content in ("", None, []):
                if not message.get("tool_calls") and not message.get("tool_call_id"):
                    continue
            sanitized_contexts.append(message)

        latest_reply_text = self._strip_comfy_control_tags(
            latest_reply_text,
            remove_think=True,
        )
        if latest_reply_text:
            should_append = True
            if sanitized_contexts:
                last_message = sanitized_contexts[-1]
                if (
                    last_message.get("role") == "assistant"
                    and isinstance(last_message.get("content"), str)
                    and last_message.get("content", "").strip() == latest_reply_text
                ):
                    should_append = False
            if should_append:
                sanitized_contexts.append(
                    {"role": "assistant", "content": latest_reply_text},
                )

        return sanitized_contexts[-self._FORCE_DRAW_CONTEXT_LIMIT :]

    def _extract_usable_prompt_entries(self, full_text: str) -> list[dict]:
        prompt_entries = self._extract_prompt_lora_pairs(full_text)
        if not prompt_entries:
            return []

        placeholder_patterns = [
            r"^\.{2,}$",
            r"^…+$",
            r"^[.。]+$",
            r"^[xX]{2,}$",
            r"^[-_=]{2,}$",
            r"^\[.*?\]$",
            r"^\{.*?\}$",
        ]

        cleaned_entries = []
        for entry in prompt_entries:
            prompt_text = entry.get("prompt", "")
            prompt_text = re.sub(r"^提示词是\s*[:：]?\s*", "", prompt_text).strip()
            prompt_text = prompt_text.strip('`"\'""''').strip()
            prompt_text, inline_loras = self._extract_lora_control_tags(prompt_text)
            if not prompt_text:
                continue
            if len(prompt_text) < 3:
                logger.debug(f"[ComfyUI] 跳过过短提示词: '{prompt_text}'")
                continue
            if any(re.match(pattern, prompt_text) for pattern in placeholder_patterns):
                logger.debug(f"[ComfyUI] 跳过占位符提示词: '{prompt_text}'")
                continue

            lora_selections = []
            seen_loras = set()
            for item in (entry.get("lora_selections") or []) + inline_loras:
                key = self._normalize_lora_key(item.get("name"))
                if not key or key in seen_loras:
                    continue
                lora_selections.append(item)
                seen_loras.add(key)

            cleaned_entries.append(
                {
                    "prompt": prompt_text,
                    "lora_selections": lora_selections,
                }
            )

        return cleaned_entries

    def _user_requests_draw(self, event: AstrMessageEvent) -> bool:
        """判断当前用户消息是否明确要求画图（意图触发兜底用）。"""
        try:
            text = (event.message_str or event.get_plain_text() or "").strip()
        except Exception:
            return False
        if not text or len(text) > 100:
            return False
        return bool(self._DRAW_INTENT_PATTERN.search(text))

    _REASONING_TAG_LINE = re.compile(
        r"\b(?:prompt|tags|提示词)\b\s*[:：]\s*([^\n]+)",
        re.IGNORECASE,
    )

    @staticmethod
    def _looks_like_tag_line(line: str) -> bool:
        """英文 SD tags 行：至少 2 个半角逗号、长度足够、几乎全 ASCII。"""
        line = line.strip()
        if len(line) < 10 or line.count(",") < 2:
            return False
        non_ascii = sum(1 for ch in line if ord(ch) > 127)
        return non_ascii <= 2

    def _extract_tags_from_reasoning(self, reasoning_text: str | None) -> list[str]:
        """从模型 think / reasoning 内容里提取已规划好的 SD tags（免二次 LLM 调用）。"""
        if not reasoning_text:
            return []
        labeled: list[str] = []
        # 只认带标注的行（prompt:/tags:/提示词:）。不再回退到"任何含逗号的
        # 英文行都算 tags"的无标注启发式：DeepSeek 思考里的普通句子
        # （如 "That fits: flat, direct, action."）会被误当成 SD 提示词
        # （2026-11-27 12:55 事故）。拿不到标注行就返回空，走后续兜底补画。
        for m in self._REASONING_TAG_LINE.finditer(reasoning_text):
            line = m.group(1).strip().strip('`"\'')
            if self._looks_like_tag_line(line):
                labeled.append(line)
        chosen = labeled
        # 去重保序；多个候选时取最后一个（通常是模型最终敲定的画面）
        seen: set[str] = set()
        uniq: list[str] = []
        for line in chosen:
            key = re.sub(r"\s+", "", line).lower()
            if key not in seen:
                seen.add(key)
                uniq.append(line)
        return uniq

    def _enforce_self_draw_anchor(self, event: AstrMessageEvent, entries: list[dict]) -> list[dict]:
        """用户要求画「你自己」时，把人设 tags 强制注入 prompt（配置 llm_settings.self_draw_anchor）。"""
        llm_settings = self.config.get("llm_settings", {}) or {}
        anchor = llm_settings.get("self_draw_anchor") or {}
        if not anchor.get("enabled", False) or not entries:
            return entries
        message_text = (getattr(event, "message_str", "") or "")
        keywords = anchor.get("trigger_keywords") or []
        if not keywords or not any(k in message_text for k in keywords):
            return entries
        prepend_tags = [t for t in (anchor.get("prepend_tags") or []) if t]
        ensure_tags = [t for t in (anchor.get("ensure_tags") or []) if t]
        patched: list[dict] = []
        for item in entries:
            prompt = item.get("prompt") or ""
            prompt_norm = re.sub(r"[\s_]+", " ", prompt.lower())
            missing_ensure = [t for t in ensure_tags if t.lower() not in prompt_norm]
            existing = {t.strip().lower() for t in prompt.split(",") if t.strip()}
            to_prepend = [t for t in prepend_tags if t.lower() not in existing]
            if to_prepend or missing_ensure:
                prompt = ", ".join(to_prepend + [prompt] + missing_ensure) if prompt else ", ".join(to_prepend + missing_ensure)
                logger.info(f"[ComfyUI] 🧷 人设锚点已注入: +{', '.join(to_prepend + missing_ensure)}")
            new_item = dict(item)
            new_item["prompt"] = prompt
            patched.append(new_item)
        return patched

    async def _generate_force_draw_prompt_entries(
        self,
        event: AstrMessageEvent,
        latest_reply_text: str,
        current_entries: list[dict] | None = None,
        force: bool = False,
    ) -> list[dict]:
        if not (self.force_draw_when_no_prompt or force):
            return []

        allowed, reason = self._check_access(event)
        if not allowed:
            logger.info("[ComfyUI] 强制补画权限校验未通过: %s", reason)
            return []
        if not getattr(self, "api", None):
            logger.info("[ComfyUI] 强制补画跳过：ComfyUI 服务未连接")
            return []

        current_entries = list(current_entries or [])
        current_count = len(current_entries)
        missing_count = max(0, self.target_image_count - current_count)
        needs_fill_when_no_prompt = current_count == 0 and missing_count > 0
        needs_fill_to_target_count = missing_count > 0 and self.target_image_count > 1
        if not needs_fill_when_no_prompt and not needs_fill_to_target_count:
            return []

        latest_reply_text = self._strip_comfy_control_tags(
            latest_reply_text,
            remove_think=True,
        )
        reply_length = self._count_visible_text_length(latest_reply_text)
        if reply_length < self._FORCE_DRAW_MIN_REPLY_LENGTH and not force:
            logger.info(
                "[ComfyUI] 跳过强制画图兜底：当前回复长度为 %s，小于阈值 %s",
                reply_length,
                self._FORCE_DRAW_MIN_REPLY_LENGTH,
            )
            return []

        provider = self.context.get_using_provider(event.unified_msg_origin)
        if provider is None:
            logger.warning("[ComfyUI] 强制画图兜底失败：当前没有可用的聊天模型")
            return []

        conversation = None
        try:
            conversation_id = await self.context.conversation_manager.get_curr_conversation_id(
                event.unified_msg_origin,
            )
            if conversation_id:
                conversation = await self.context.conversation_manager.get_conversation(
                    event.unified_msg_origin,
                    conversation_id,
                )
        except Exception as e:
            logger.warning(f"[ComfyUI] 读取当前会话上下文失败，继续使用空上下文补提示词: {e}")

        contexts = self._build_force_draw_contexts(conversation, latest_reply_text)
        base_system_prompt = self._get_comfy_system_prompt()
        latest_reply_excerpt = re.sub(r"\s+", " ", latest_reply_text).strip()
        if len(latest_reply_excerpt) > 1200:
            latest_reply_excerpt = latest_reply_excerpt[:1199].rstrip() + "…"
        seen_prompts = {
            self._normalize_prompt_signature(item.get("prompt", ""))
            for item in current_entries
            if item.get("prompt")
        }
        supplemented_entries = []
        max_rounds = 2
        remaining_count = missing_count

        for round_idx in range(max_rounds):
            if remaining_count <= 0:
                break

            existing_entries = current_entries + supplemented_entries
            existing_prompt_summary = ""
            if existing_entries:
                rendered_existing = []
                for item in existing_entries[:8]:
                    prompt_text = re.sub(r"\s+", " ", str(item.get("prompt", "") or "")).strip()
                    if not prompt_text:
                        continue
                    if len(prompt_text) > 180:
                        prompt_text = prompt_text[:179].rstrip() + "…"
                    rendered_existing.append(f"- {prompt_text}")
                if rendered_existing:
                    existing_prompt_summary = (
                        "\n当前已经有以下图片提示词，补图时不要重复或近似重复这些画面：\n"
                        + "\n".join(rendered_existing)
                    )

            if current_count == 0 and len(supplemented_entries) == 0:
                shortage_text = (
                    "上一轮回复没有产出可用的 <pic prompt=\"...\">。"
                    if self.target_image_count == 1
                    else f"上一轮回复没有产出可用的 <pic prompt=\"...\">，目标出图数量为 {self.target_image_count}。"
                )
            else:
                shortage_text = (
                    f"当前已经提取到 {current_count + len(supplemented_entries)} 个可用的 <pic prompt=\"...\">，"
                    f"但目标出图数量是 {self.target_image_count}，还差 {remaining_count} 个。"
                )

            output_rule = (
                f"1. 只输出 {remaining_count} 个 <pic prompt=\"...\">，不要输出 <think>、解释、正文、代码块或 Markdown；"
            )
            count_rule = (
                f"3. 必须补足 {remaining_count} 张图，每个 <pic prompt=\"...\"> 对应一张不同的图，不要少于或多于该数量；"
            )
            user_request = (getattr(event, "message_str", "") or "").strip()
            if len(user_request) > 300:
                user_request = user_request[:299].rstrip() + "…"
            fallback_prompt = (
                f"用户本轮提出的画图请求：\n{user_request or '（未捕获到用户原文，以下一条回复内容为准）'}\n\n"
                "下面是角色的最近一条回复内容：\n"
                f"{latest_reply_excerpt}\n\n"
                f"请以用户的画图请求为第一优先，忠实用 tags 还原它要求的动作与画面；角色最近回复只用于场景、视角与角色状态参考，补齐剩余 {remaining_count} 张图。"
                "只返回对应数量的 <pic prompt=\"...\"> 标签，可按换行分隔，注意人物一致性"
            )

            force_draw_instruction = (
                "你现在处于补图提示词模式。"
                f"{shortage_text}"
                f"{existing_prompt_summary}\n"
                "硬性要求：\n"
                f"{output_rule}\n"
                "2. prompt 必须是适合 ComfyUI / Stable Diffusion / Danbooru 的英文 tags，半角逗号分隔；\n"
                f"{count_rule}\n"
                "4. 只能基于最近的一条回复内容来补图，不要参考更早的整体会话上下文；\n"
                "5. 如果信息不足，就提炼最近一条回复里最值得定格的不同瞬间；\n"
                "6. 不要输出占位符，不要留空，不要重复已有画面。"
            )
            system_prompt = (
                f"{base_system_prompt}\n\n{force_draw_instruction}".strip()
                if base_system_prompt
                else force_draw_instruction
            )

            try:
                response = await provider.text_chat(
                    prompt=fallback_prompt,
                    contexts=contexts,
                    system_prompt=system_prompt,
                )
            except Exception as e:
                logger.error(f"[ComfyUI] 强制画图补提示词请求失败: {e}")
                logger.error(traceback.format_exc())
                break

            fallback_text = str(getattr(response, "completion_text", "") or "").strip()
            if not fallback_text:
                logger.warning("[ComfyUI] 强制画图补提示词返回空内容")
                break

            round_entries = self._extract_usable_prompt_entries(fallback_text)
            if not round_entries:
                logger.warning(
                    "[ComfyUI] 强制画图补提示词后仍未提取到可用 prompt: %s",
                    fallback_text[:160],
                )
                break

            added_this_round = 0
            for entry in round_entries:
                prompt_signature = self._normalize_prompt_signature(entry.get("prompt", ""))
                if not prompt_signature or prompt_signature in seen_prompts:
                    continue
                supplemented_entries.append(entry)
                seen_prompts.add(prompt_signature)
                added_this_round += 1
                if len(supplemented_entries) >= missing_count:
                    break

            if added_this_round <= 0:
                logger.warning("[ComfyUI] 强制画图补提示词返回的内容与已有 prompt 重复，停止补图")
                break

            remaining_count = max(0, missing_count - len(supplemented_entries))

        if supplemented_entries:
            logger.info(
                "[ComfyUI] 🎯 强制画图补提示词成功，共补出 %s 张图",
                len(supplemented_entries),
            )
        return supplemented_entries

    async def initialize(self):
        llm_settings = self.config.get("llm_settings", {}) or {}
        if bool(llm_settings.get("enable_txt2img_tool", False)):
            self.context.activate_llm_tool("comfyui_txt2img")
            logger.info("[ComfyUI] 🎨 插件初始化完成，LLM 工具已激活")
        else:
            try:
                ok = await self.context.deactivate_llm_tool_async("comfyui_txt2img")
            except Exception as exc:
                logger.warning(f"[ComfyUI] 停用 LLM 工具异常: {exc}")
                ok = False
            if ok:
                logger.info("[ComfyUI] 🎨 插件初始化完成，LLM 工具 comfyui_txt2img 已按配置停用（画图走 think→<pic> 路线，保留文字回复）")
            else:
                logger.warning("[ComfyUI] 未找到可停用的 LLM 工具 comfyui_txt2img，请检查工具注册")
        self._register_page_apis()

    def _spawn_task(self, coro):
        """Create a background asyncio.Task with strong reference tracking."""
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def terminate(self):
        """Plugin lifecycle cleanup: cancel background tasks and close shared HTTP pool."""
        tasks = [t for t in list(getattr(self, "_bg_tasks", set())) if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._bg_tasks.clear()
        api = getattr(self, "api", None)
        if api is not None and callable(getattr(api, "close", None)):
            try:
                await api.close()
            except Exception as exc:
                logger.debug(f"[ComfyUI] 关闭 API 客户端异常: {exc}")


    # ====== 视图页 Web API（ComfyUI 画图） ======
    def _register_page_apis(self):
        """注册 ComfyUI 画图视图页所需的 web_api 路由"""
        context = getattr(self, "context", None)
        register = getattr(context, "register_web_api", None)
        if not callable(register):
            logger.warning("[ComfyUI] 视图页 web_api 注册失败：context 不支持 register_web_api")
            return
        routes = (
            ("page/status", self.page_status, ["GET"], "ComfyUI 页面状态"),
            ("page/set-strict-mode", self.page_set_strict_mode, ["POST"], "ComfyUI 设置严格原生图生图模式"),
            ("page/comfy-process-status", self.page_comfy_process_status, ["GET"], "ComfyUI 本机进程状态"),
            ("page/comfy-process-start", self.page_comfy_process_start, ["POST"], "ComfyUI 启动本机进程"),
            ("page/comfy-process-stop", self.page_comfy_process_stop, ["POST"], "ComfyUI 停止本机进程"),
            ("page/history", self.page_history, ["GET"], "ComfyUI 出图历史"),
            ("page/thumb", self.page_thumb, ["GET"], "ComfyUI 图片缩略图"),
            ("page/image", self.page_image, ["GET"], "ComfyUI 原图"),
            ("page/workflows", self.page_workflows, ["GET"], "ComfyUI 工作流列表"),
            ("page/switch-workflow", self.page_switch_workflow, ["POST"], "ComfyUI 切换工作流"),
            ("page/models", self.page_models, ["GET"], "ComfyUI 工作流模型候选"),
            ("page/set-model", self.page_set_model, ["POST"], "ComfyUI 切换并保存工作流模型"),
            ("page/loras", self.page_loras, ["GET"], "ComfyUI 工作流 LoRA 候选"),
            ("page/generate", self.page_generate, ["POST"], "ComfyUI 生成单张图片"),
            ("page/generation-status", self.page_generation_status, ["GET"], "ComfyUI 读取单次生成状态"),
            ("page/workflow-size", self.page_workflow_size, ["GET"], "ComfyUI 工作流分辨率"),
            ("page/set-workflow-size", self.page_set_workflow_size, ["POST"], "ComfyUI 修改工作流分辨率"),
            ("page/delete", self.page_delete, ["POST"], "ComfyUI 删除出图记录"),
            ("page/tag-reverse", self.page_tag_reverse, ["POST"], "ComfyUI 图片反推 tag"),
            ("page/img2img", self.page_img2img, ["POST"], "ComfyUI WebUI 图生图"),
            ("page/tag-reverse-info", self.page_tag_reverse_info, ["GET"], "ComfyUI 反推工作流信息"),
            ("page/cancel", self.page_cancel, ["POST"], "ComfyUI 停止正在执行的任务"),
            ("page/preflight", self.page_preflight, ["POST"], "ComfyUI 生成前预检"),
            ("page/generation-defaults", self.page_generation_defaults, ["GET"], "ComfyUI 默认生成参数"),
            ("page/queue", self.page_queue, ["GET"], "ComfyUI 任务队列状态"),
            ("page/workflow-upload", self.page_workflow_upload, ["POST"], "ComfyUI 上传工作流"),
            ("page/workflow-rename", self.page_workflow_rename, ["POST"], "ComfyUI 重命名工作流"),
            ("page/workflow-delete", self.page_workflow_delete, ["POST"], "ComfyUI 删除工作流"),
            ("page/workflow-validate", self.page_workflow_validate, ["POST"], "ComfyUI 校验工作流"),
            ("page/favorite", self.page_favorite, ["POST"], "ComfyUI 收藏图片"),
            ("page/export-metadata", self.page_export_metadata, ["POST"], "ComfyUI 导出图片元数据"),
            ("page/audit", self.page_audit, ["GET"], "ComfyUI WebUI 审计日志"),
            ("page/free-vram", self.page_free_vram, ["POST"], "ComfyUI 释放显存"),
            ("page/parse-png-metadata", self.page_parse_png_metadata, ["POST"], "ComfyUI 读取 PNG 元数据"),
            ("page/presets", self.page_presets, ["GET"], "ComfyUI 风格预设列表"),
            ("page/preset-save", self.page_preset_save, ["POST"], "ComfyUI 保存风格预设"),
            ("page/preset-delete", self.page_preset_delete, ["POST"], "ComfyUI 删除风格预设"),
            ("page/preset-reset", self.page_preset_reset, ["POST"], "ComfyUI 恢复默认风格预设"),
            ("page/preset-import", self.page_preset_import, ["POST"], "ComfyUI 导入风格预设"),
            ("page/preset-export", self.page_preset_export, ["GET"], "ComfyUI 导出风格预设"),
        )
        plugin_name = getattr(self, "plugin_name", None) or "astrbot_plugin_comfyui"
        for endpoint, handler, methods, description in routes:
            route_path = f"/{plugin_name}/{endpoint}"
            try:
                register(route_path, handler, methods, description)
            except TypeError:
                register(route_path, handler, methods)
        logger.info(f"[ComfyUI] 🖥️ 视图页 web_api 已注册（{len(routes)} 个路由）")

    async def _page_params(self) -> dict:
        params = {}
        if _quart_request is not None:
            try:
                params = {str(k): v for k, v in _quart_request.args.items(multi=False)}
            except Exception:
                params = dict(_quart_request.args)
        return params

    async def _page_body(self) -> dict:
        if _quart_request is None:
            return {}
        try:
            data = await _quart_request.get_json(silent=True)
        except Exception:
            data = None
        return data if isinstance(data, dict) else {}

    async def _page_require(self, *, admin_only: bool = False, action: str = "") -> "tuple[PageAuthContext, bool, str]":
        """Build a Dashboard auth context and enforce check_use.

        Dashboard usernames are resolved only from webui_admin_users /
        webui_allow_users; QQ admin_ids is never consulted here.
        """
        auth = PageAuthContext.from_config(getattr(self, "config", {}) or {}, self._plugin_page_identity())
        ok, message = auth.check_use(admin_only=admin_only)
        if not ok and admin_only and action:
            await self._page_audit(auth, action, False, message)
        return auth, ok, message

    async def _page_audit(self, auth, action: str, ok: bool, detail: str = "") -> None:
        if not bool(getattr(self, "webui_audit_enabled", True)):
            return
        try:
            record = {
                "ts": int(time.time()),
                "identity": str(getattr(auth, "identity", "") or ""),
                "action": str(action or "")[:80],
                "ok": bool(ok),
                "detail": " ".join(str(detail or "").split())[:200],
            }
            audit_dir = Path(self.data_dir) / "audit"
            audit_path = audit_dir / "audit.jsonl"
            line = json.dumps(record, ensure_ascii=False) + "\n"

            def _write_and_rotate():
                audit_dir.mkdir(parents=True, exist_ok=True)
                with open(audit_path, "a", encoding="utf-8") as stream:
                    stream.write(line)
                try:
                    if audit_path.stat().st_size > 2 * 1024 * 1024:
                        with open(audit_path, "r", encoding="utf-8", errors="ignore") as rf:
                            tail = rf.readlines()[-2000:]
                        tmp = audit_path.with_name(audit_path.name + ".tmp")
                        with open(tmp, "w", encoding="utf-8") as wf:
                            wf.writelines(tail)
                        os.replace(tmp, audit_path)
                except OSError:
                    pass

            async with self._page_lock:
                await asyncio.to_thread(_write_and_rotate)
        except Exception as exc:
            logger.warning(f"[ComfyUI] 写入审计日志失败: {exc}")

    def _page_audit_tail(self, limit: int = 200) -> list:
        path = Path(self.data_dir) / "audit" / "audit.jsonl"
        if not path.is_file():
            return []
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as stream:
                lines = stream.readlines()[-max(1, int(limit)):]
        except Exception:
            return []
        items = []
        for line in lines:
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if isinstance(obj, dict):
                items.append({
                    "ts": obj.get("ts"),
                    "identity": str(obj.get("identity") or ""),
                    "action": str(obj.get("action") or ""),
                    "ok": bool(obj.get("ok")),
                    "detail": str(obj.get("detail") or "")[:200],
                })
        return items

    @staticmethod
    def _page_public_snapshot(snapshot: dict, *, include_owner: bool = True) -> dict:
        data = dict(snapshot or {})
        if "task_id" not in data and "id" in data:
            data["task_id"] = data.get("id")
        if not include_owner:
            data.pop("owner", None)
        return data

    def _qq_job_owner(self, event) -> str:
        sender = ""
        if event is not None:
            try:
                sender = str(event.get_sender_id() or "").strip()
            except Exception:
                sender = ""
        return f"qq:{sender}" if sender else "qq:unknown"

    def _qq_job_start(self, event, kind: str, **fields):
        runner = getattr(self, "page_jobs", None)
        if runner is None:
            return None
        try:
            snapshot = runner.create(
                self._qq_job_owner(event), kind, exempt_limits=True, **fields
            )
            task_id = str((snapshot or {}).get("id") or "")
            if not task_id:
                return None
            runner.mark_running(task_id)
            return task_id
        except Exception as exc:
            logger.warning(
                f"[ComfyUI] 记录 QQ 队列任务失败（不影响正常出图）: {type(exc).__name__}: {exc}"
            )
            return None

    def _qq_job_cancel_event(self, task_id):
        runner = getattr(self, "page_jobs", None)
        if not task_id or runner is None:
            return None
        try:
            return runner.cancel_event(task_id)
        except Exception:
            return None

    @staticmethod
    def _qq_job_meta_fields(meta) -> dict:
        meta = meta if isinstance(meta, dict) else {}
        fields = {}
        workflow = str(meta.get("workflow") or "").strip()
        if workflow:
            fields["workflow"] = workflow
        size = meta.get("size")
        width = height = None
        if isinstance(size, dict):
            width, height = size.get("width"), size.get("height")
        elif isinstance(size, (list, tuple)) and len(size) == 2:
            width, height = size[0], size[1]
        if width is None:
            width = meta.get("width")
        if height is None:
            height = meta.get("height")
        try:
            if width is not None:
                fields["width"] = int(width)
            if height is not None:
                fields["height"] = int(height)
        except (TypeError, ValueError):
            pass
        params = meta.get("params")
        if isinstance(params, dict):
            record_params = {
                key: params.get(key)
                for key in ("seed", "steps", "cfg", "sampler_name", "scheduler")
                if params.get(key) not in (None, "")
            }
            if record_params:
                fields["params"] = record_params
        for key in ("loras", "models"):
            value = meta.get(key)
            if isinstance(value, list) and value:
                fields[key] = list(value)
        return fields

    def _qq_job_finish(
        self, task_id, *, ok: bool, error: str = "", message: str = "生成完成", **fields
    ) -> None:
        if not task_id:
            return
        runner = getattr(self, "page_jobs", None)
        if runner is None:
            return
        try:
            if ok:
                runner.finish(task_id, "completed", message=message, **fields)
            elif runner.is_canceled(task_id):
                runner.finish(task_id, "canceled", message="已停止本次任务")
            else:
                runner.finish(task_id, "failed", message=(error or "生成失败")[:300])
        except Exception as exc:
            logger.warning(
                f"[ComfyUI] 更新 QQ 队列任务失败 task={task_id}: {type(exc).__name__}: {exc}"
            )

    async def _page_call_api(self, api, name: str, *args, **kwargs):
        """Call a ComfyUI method that may be sync or async without blocking."""
        fn = getattr(api, name, None)
        if not callable(fn):
            raise AttributeError(f"ComfyUI 引擎缺少接口: {name}")
        result = await asyncio.to_thread(lambda: fn(*args, **kwargs))
        if inspect.isawaitable(result):
            result = await result
        return result

    async def _page_api_preflight(self, api, workflow_file, prompt, selections, params, width, height, img2img):
        result = await self._page_call_api(
            api, "preflight", workflow_file or None, prompt=prompt,
            lora_selections=selections, generation_params=params, width=width,
            height=height, img2img=bool(img2img),
        )
        if not isinstance(result, dict):
            raise ValueError("预检返回格式无效")
        return result

    async def _page_analyze_workflow(self, api, workflow: dict, workflow_file: str = "") -> dict:
        """Analyze a workflow dict, preferring the engine graph analyzer."""
        analyzer = getattr(api, "analyze_workflow", None)
        if callable(analyzer):
            try:
                try:
                    result = analyzer(workflow_file or None, workflow_data=workflow)
                except TypeError:
                    if workflow_file:
                        result = analyzer(workflow_file)
                    else:
                        result = None
                if inspect.isawaitable(result):
                    result = await result
                if isinstance(result, dict) and result:
                    return result
            except Exception as exc:
                logger.warning(f"[ComfyUI] 工作流分析失败，使用本地摘要: {exc}")
        nodes = [node for node in (workflow or {}).values() if isinstance(node, dict) and str(node.get("class_type", "")).strip()]
        stages = sum(1 for node in nodes if "sampler" in str(node.get("class_type", "")).lower())
        return {
            "node_count": len(nodes),
            "stage_count": stages,
            "warnings": [],
            "summary": f"{len(nodes)} 个节点 · {stages} 个采样阶段",
        }

    @staticmethod
    def _page_local_analysis(workflow: dict) -> dict:
        nodes = [node for node in (workflow or {}).values() if isinstance(node, dict) and str(node.get("class_type", "")).strip()]
        stages = sum(1 for node in nodes if "sampler" in str(node.get("class_type", "")).lower())
        return {
            "node_count": len(nodes),
            "stage_count": stages,
            "warnings": [],
            "summary": f"{len(nodes)} 个节点 · {stages} 个采样阶段",
        }

    def _page_workflow_dir(self, api=None) -> Path:
        base = getattr(api, "workflow_dir", None) if api is not None else None
        return Path(base) if base else Path(self.workflow_dir)

    def _page_workflow_dir_checked(self, api=None) -> Path:
        root = self._page_workflow_dir(api).resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    # ====== 工作流文件名 / 安全解析 ======
    _PAGE_WORKFLOW_NAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_. \-\u4e00-\u9fff]{0,122}(?<! )\.json$")

    def _page_validate_workflow_name(self, name, *, allow_aux: bool = False) -> "tuple[str, str]":
        value = str(name or "").strip()
        if not value or len(value) > 128 or Path(value).name != value:
            return "", "工作流文件名无效"
        if "/" in value or "\\" in value or ".." in value:
            return "", "工作流文件名无效"
        if not self._PAGE_WORKFLOW_NAME_RE.match(value):
            return "", "工作流文件名无效"
        if not allow_aux and self._is_workflow_aux_file(value):
            return "", "该文件不是工作流文件"
        return value, ""

    def _page_png_chunk(self, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + payload + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)

    def _page_png_itxt_chunk(self, keyword: str, text: str) -> bytes:
        payload = keyword.encode("latin-1") + b"\x00" + b"\x00\x00\x00\x00" + text.encode("utf-8")
        return self._page_png_chunk(b"iTXt" + payload)

    def _page_embed_png_metadata(self, png_bytes: bytes, metadata: dict, *, strict: bool = False) -> bytes:
        return embed_png_metadata(png_bytes, metadata, strict=strict)

    def _page_metadata(self, record: dict) -> dict:
        item = record if isinstance(record, dict) else {}
        try:
            width = int(item.get("width")) if item.get("width") not in (None, "") else None
        except (TypeError, ValueError):
            width = None
        try:
            height = int(item.get("height")) if item.get("height") not in (None, "") else None
        except (TypeError, ValueError):
            height = None
        return {
            "prompt": str(item.get("prompt") or ""),
            "workflow": str(item.get("workflow") or ""),
            "width": width,
            "height": height,
            "params": item.get("params") if isinstance(item.get("params"), dict) else {},
            "models": item.get("models") if isinstance(item.get("models"), list) else [],
            "loras": item.get("loras") if isinstance(item.get("loras"), list) else [],
            "source": str(item.get("source") or ""),
            "user": str(item.get("user") or ""),
            "ts": int(item.get("ts") or 0),
        }

    def _persisted_output_dir(self) -> Path:
        base = self._get_persistent_dir()
        return Path(base) / "output"

    def _safe_output_image(self, filename) -> "Path | None":
        """校验文件名确实指向 output 目录内的图片，防目录穿越"""
        name = str(filename or "").strip()
        if not name or "/" in name or "\\" in name or ".." in name:
            return None
        try:
            output_dir = self._persisted_output_dir().resolve()
            candidate = (output_dir / name).resolve()
            if candidate.parent != output_dir:
                return None
            if not candidate.is_file():
                return None
            return candidate
        except Exception:
            return None

    def _read_history_records(self) -> list:
        records = []
        try:
            if self.history_path.exists():
                with open(self.history_path, "r", encoding="utf-8", errors="ignore") as stream:
                    for line in stream:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            item = json.loads(line)
                        except Exception:
                            continue
                        if isinstance(item, dict) and item.get("file"):
                            records.append(item)
        except Exception as e:
            logger.warning(f"[ComfyUI] 读取出图历史失败: {e}")
        latest = {}
        for item in records:
            latest[item["file"]] = item
        return list(latest.values())

    def _page_write_history_records(self, records: list) -> None:
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.history_path.with_name(self.history_path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as stream:
            for record in records:
                if isinstance(record, dict) and record.get("file"):
                    stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        os.replace(tmp, self.history_path)

    def _page_history_map(self) -> dict:
        return {str(item.get("file")): item for item in self._read_history_records() if item.get("file")}

    def _page_history_record_for_file(self, file: str) -> dict:
        existing = self._page_history_map().get(file)
        if existing:
            return dict(existing)
        path = self._persisted_output_dir() / file
        try:
            ts = int(path.stat().st_mtime)
        except Exception:
            ts = 0
        return {
            "file": file, "ts": ts, "prompt": "", "workflow": "", "width": None,
            "height": None, "params": {}, "loras": [], "models": [], "source": "",
            "user": "", "favorite": False,
        }

    async def _record_generation(self, filename: str, prompt: str, source: str,
                                 lora_selections=None, event=None, models=None, workflow=None,
                                 width=None, height=None, params=None, user=None, ts=None,
                                 favorite=False, persist: bool = True):
        """成功出图后追加一条出图历史（异步，不阻塞主流程）"""
        api = getattr(self, "api", None)
        entry = {
            "file": filename,
            "ts": int(ts if ts is not None else time.time()),
            "prompt": str(prompt or ""),
            "workflow": str(workflow or "") or (getattr(api, "wf_filename", "") or ""),
            "width": width if width is not None else getattr(api, "width", None),
            "height": height if height is not None else getattr(api, "height", None),
            "params": dict(params) if isinstance(params, dict) else {},
            "loras": [
                str(x.get("display_name") or x.get("name") or "").strip()
                if isinstance(x, dict) else str(x).strip()
                for x in (lora_selections or [])
                if (isinstance(x, dict) and str(x.get("display_name") or x.get("name") or "").strip())
                or (not isinstance(x, dict) and str(x).strip())
            ] if isinstance(lora_selections, (list, tuple, set)) else [],
            "models": [
                {"node_id": str(x.get("node_id", "")), "type": str(x.get("type", "")), "name": str(x.get("name", ""))}
                for x in (models or []) if isinstance(x, dict) and str(x.get("name", "")).strip()
            ] if isinstance(models, (list, tuple)) else [],
            "source": str(source or ""),
            "user": str(user or "") if user is not None else "",
            "favorite": bool(favorite),
        }
        if user is None and event is not None:
            try:
                getter = getattr(event, "get_sender_id", None)
                if callable(getter):
                    entry["user"] = str(getter() or "")
                name_getter = getattr(event, "get_sender_name", None)
                if callable(name_getter):
                    entry["user"] = f"{entry['user']} {name_getter() or ''}".strip()
            except Exception:
                pass
        if persist:
            await self._append_generation_entry(entry)
        return entry

    async def _append_generation_entry(self, entry: dict) -> bool:
        """追加一条已构造的出图历史；页面任务只在 PNG 写盘成功后调用。"""
        try:
            self.history_path.parent.mkdir(parents=True, exist_ok=True)
            async with self._page_lock:
                with open(self.history_path, "a", encoding="utf-8") as stream:
                    stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
            return True
        except Exception as e:
            logger.warning(f"[ComfyUI] 写入出图历史失败: {e}")
            return False

    async def _page_backup_workflow(self, source: Path, api, *, stem: str = None) -> "Path | None":
        source = Path(source)
        if not source.is_file():
            return None
        backup_dir = self._page_workflow_dir(api) / "workflow_backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stem_value = stem or source.stem
        backup_path = backup_dir / f"{stem_value}.{int(time.time())}-{uuid.uuid4().hex[:8]}.json"
        await asyncio.to_thread(shutil.copy2, source, backup_path)
        try:
            try:
                from .comfyui_api import prune_workflow_backups
            except ImportError:
                from comfyui_api import prune_workflow_backups
            await asyncio.to_thread(
                prune_workflow_backups, backup_dir,
                getattr(api, "workflow_backup_keep", 20), stem=stem_value,
            )
        except Exception as exc:
            logger.warning(f"[ComfyUI] 清理工作流备份失败: {exc}")
        return backup_path

    def _page_delete_thumbnails(self, path: Path) -> None:
        try:
            if self.thumb_dir.exists():
                for thumb in self.thumb_dir.glob(path.stem + "_*.jpg"):
                    try:
                        thumb.unlink()
                    except Exception:
                        pass
        except Exception:
            pass

    @staticmethod
    def _page_parse_json_text(value, *, max_bytes: int = 2 * 1024 * 1024) -> "tuple[dict | None, str]":
        if isinstance(value, dict):
            return value, ""
        if not isinstance(value, str):
            return None, "工作流必须是 JSON 对象或文本"
        text = value.lstrip("\ufeff").strip()
        if not text:
            return None, "工作流不能为空"
        if len(text.encode("utf-8")) > max_bytes:
            return None, "工作流文件过大（上限 2MB）"
        try:
            parsed = json.loads(text)
        except Exception as exc:
            return None, f"工作流 JSON 解析失败：{str(exc)[:160]}"
        if not isinstance(parsed, dict):
            return None, "工作流必须是 JSON 对象"
        return parsed, ""

    @staticmethod
    def _page_validate_workflow_shape(workflow) -> str:
        if not isinstance(workflow, dict) or not workflow:
            return "工作流不能为空"
        count = 0
        for node in workflow.values():
            if isinstance(node, dict) and str(node.get("class_type", "")).strip():
                count += 1
        if count < 1:
            return "工作流必须包含至少一个带 class_type 的节点"
        return ""

    @classmethod
    def _page_is_reverse_data(cls, workflow) -> bool:
        classes = {str(node.get("class_type", "")) for node in (workflow or {}).values() if isinstance(node, dict)}
        return "WD14TaggerPlus" in classes or "DanbooruTagClassifier" in classes

    def _page_read_workflow_json(self, path: Path) -> dict:
        with open(path, "r", encoding="utf-8-sig") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            raise ValueError("工作流必须是 JSON 对象")
        return data

    def _page_workflow_size_from_data(self, workflow) -> "tuple[int | None, int | None]":
        for node in (workflow or {}).values():
            if not isinstance(node, dict):
                continue
            cls = str(node.get("class_type", "")).lower()
            if "upscale" in cls or "scale" in cls:
                continue
            if "latent" not in cls and "params" not in cls:
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            width, height = inputs.get("width"), inputs.get("height")
            if isinstance(width, (int, float)) and not isinstance(width, bool) and isinstance(height, (int, float)) and not isinstance(height, bool):
                try:
                    return int(width), int(height)
                except Exception:
                    continue
        return None, None

    def _workflow_size_nodes(self, workflow: dict) -> list:
        """列出可覆写基础尺寸的 Latent/params 节点（排除放大节点）。"""
        nodes = []
        for node_id, node in (workflow or {}).items():
            if not isinstance(node, dict):
                continue
            cls = str(node.get("class_type", "")).lower()
            if "upscale" in cls or "scale" in cls:
                continue
            if "latent" not in cls and "params" not in cls:
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            width, height = inputs.get("width"), inputs.get("height")
            if isinstance(width, (int, float)) and not isinstance(width, bool) and isinstance(height, (int, float)) and not isinstance(height, bool):
                nodes.append((str(node_id), node))
        return nodes

    def _current_workflow_size(self):
        """读取当前工作流文件的出图分辨率，失败返回 (None, None)"""
        api = getattr(self, "api", None)
        path = getattr(api, "workflow_path", None) if api else None
        if not path or not Path(path).exists():
            return None, None
        try:
            workflow = self._page_read_workflow_json(Path(path))
        except Exception:
            return None, None
        return self._page_workflow_size_from_data(workflow)

    def _page_lora_labels(self, api, selections, workflow_file: str = "") -> list:
        labels = []
        try:
            context = api.get_lora_runtime_context(workflow_file or None)
            catalog = context.get("catalog", {}) if isinstance(context, dict) else {}
            lookup = api._build_lora_lookup(catalog)
        except Exception:
            catalog, lookup = {}, {}
        for selection in selections or []:
            if not isinstance(selection, dict) or selection.get("control"):
                continue
            name = str(selection.get("name") or "")
            try:
                key = lookup.get(api._normalize_lora_key(name)) if lookup else None
            except Exception:
                key = None
            entry = catalog.get(key, {}) if key else {}
            labels.append(
                f"{entry.get('display_name') or name} "
                f"({selection.get('strength')}/{selection.get('clip_strength')})"
            )
        return labels

    def _page_lora_supported(self, api, workflow_file: str = None) -> bool:
        try:
            context = api.get_lora_runtime_context(workflow_file)
            return bool(isinstance(context, dict) and context.get("supported"))
        except Exception:
            return False

    @staticmethod
    def _page_ok(data=None):
        payload = {"status": "ok"}
        if data is not None:
            payload["data"] = data
        return payload

    @staticmethod
    def _page_error(message: str, data=None):
        payload = {"status": "error", "message": str(message or "操作失败")}
        if data is not None:
            payload["data"] = data
        return payload

    def _page_normalize_history_item(self, record: dict) -> dict:
        item = dict(record or {})
        item["file"] = str(item.get("file") or "")
        try:
            item["ts"] = int(item.get("ts") or 0)
        except (TypeError, ValueError):
            item["ts"] = 0
        item["prompt"] = str(item.get("prompt") or "")
        item["workflow"] = str(item.get("workflow") or "")
        item["source"] = str(item.get("source") or "")
        item["user"] = str(item.get("user") or "")
        item["favorite"] = bool(item.get("favorite"))
        if not isinstance(item.get("params"), dict):
            item["params"] = {}
        if not isinstance(item.get("models"), list):
            item["models"] = []
        if not isinstance(item.get("loras"), list):
            item["loras"] = []
        return item

    @staticmethod
    def _page_model_names(models) -> list:
        names = []
        if not isinstance(models, list):
            return names
        for model in models:
            if isinstance(model, dict):
                value = model.get("name") or model.get("model_name") or model.get("label") or ""
            else:
                value = model
            text = str(value or "").strip()
            if text:
                names.append(text)
        return names

    async def page_status(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        strict_enabled = self._page_strict_mode_enabled()
        wf_w, wf_h = self._current_workflow_size() if api else (None, None)
        data = {
            "server": getattr(api, "url", "") or "",
            "workflow": getattr(api, "wf_filename", "") or "",
            "width": wf_w,
            "height": wf_h,
            "total_images": await asyncio.to_thread(self._count_output_images),
            "comfy_alive": False,
            "online": False,
            "version": "",
            "system": {},
            "devices": [],
            "queue": {},
            "plugin_tasks": {"active": self.page_jobs.count_active()},
            "recent_errors": [],
            "remote_error": "",
            "is_admin": bool(auth.is_admin),
            "native_img2img_strict": strict_enabled,
        }
        if api:
            try:
                status = await self._page_call_api(api, "get_system_status")
                if isinstance(status, dict):
                    data["online"] = bool(status.get("online"))
                    data["comfy_alive"] = data["online"]
                    data["version"] = str(status.get("version") or "")
                    data["system"] = status.get("system") if isinstance(status.get("system"), dict) else {}
                    data["devices"] = status.get("devices") if isinstance(status.get("devices"), list) else []
                    queue = status.get("queue")
                    data["queue"] = queue if isinstance(queue, dict) else {}
                    recent = status.get("recent_errors")
                    data["recent_errors"] = recent if isinstance(recent, list) else []
                    data["remote_error"] = str(status.get("error") or "")
            except Exception as exc:
                data["online"] = False
                data["comfy_alive"] = False
                data["remote_error"] = str(exc)[:200]
        return self._page_ok(data)

    @staticmethod
    def _page_comfy_process_public(info) -> dict:
        """只向前端返回启停所需的进程状态，不暴露本机路径与日志位置。"""
        if not isinstance(info, dict):
            return {}
        keys = (
            "enabled", "host", "port", "is_local", "running",
            "owned", "owned_pid", "owned_status", "config_error",
        )
        return {key: info.get(key) for key in keys if key in info}

    @staticmethod
    def _page_comfy_process_timeout(mgr, key: str, default: int) -> int:
        getter = getattr(mgr, "_timeout", None)
        if callable(getter):
            try:
                value = int(getter(key, default))
                if value > 0:
                    return value
            except (TypeError, ValueError):
                pass
        return int(default)

    async def _page_comfy_process_payload(self, mgr, auth) -> dict:
        info = await mgr.status()
        data = self._page_comfy_process_public(info)
        data["is_admin"] = bool(auth.is_admin)
        data["can_manage"] = bool(auth.is_admin)
        data["startup_timeout"] = self._page_comfy_process_timeout(mgr, "startup_timeout", 120)
        data["stop_timeout"] = self._page_comfy_process_timeout(mgr, "stop_timeout", 20)
        return data

    async def page_comfy_process_status(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        mgr = self._get_comfy_process_manager()
        if mgr is None:
            return self._page_error("进程管理模块不可用，请查看插件日志")
        try:
            data = await self._page_comfy_process_payload(mgr, auth)
        except Exception as exc:
            logger.error(f"[ComfyUI] ❌ WebUI 读取进程状态失败: {exc}")
            return self._page_error(f"读取 ComfyUI 进程状态失败：{exc}")
        return self._page_ok(data)

    async def _page_comfy_process_action(self, action: str):
        is_start = action == "start"
        audit_action = "comfy_process_start" if is_start else "comfy_process_stop"
        verb = "启动" if is_start else "停止"
        auth, allowed, message = await self._page_require(admin_only=True, action=audit_action)
        if not allowed:
            return self._page_error(message)
        mgr = self._get_comfy_process_manager()
        if mgr is None:
            await self._page_audit(auth, audit_action, False, "进程管理模块不可用")
            return self._page_error("进程管理模块不可用，请查看插件日志")
        identity = str(getattr(auth, "identity", "") or "")
        logger.info(f"[ComfyUI] 管理员 {identity} 请求通过 WebUI {verb} ComfyUI")
        try:
            handler = mgr.start if is_start else mgr.stop
            msg = await handler()
        except Exception as exc:
            detail = str(exc)
            logger.error(f"[ComfyUI] ❌ WebUI {verb} ComfyUI 失败: {detail}")
            await self._page_audit(auth, audit_action, False, detail)
            return self._page_error(f"{verb} ComfyUI 失败：{detail}")
        logger.info(f"[ComfyUI] ✅ 管理员 {identity} 通过 WebUI {verb} ComfyUI：{msg}")
        await self._page_audit(auth, audit_action, True, msg)
        data = {"message": str(msg or f"ComfyUI {verb}完成")}
        try:
            data["process"] = await self._page_comfy_process_payload(mgr, auth)
        except Exception as exc:
            logger.warning(f"[ComfyUI] ⚠️ WebUI {verb} ComfyUI 后读取进程状态失败: {exc}")
        return self._page_ok(data)

    async def page_comfy_process_start(self):
        return await self._page_comfy_process_action("start")

    async def page_comfy_process_stop(self):
        return await self._page_comfy_process_action("stop")

    def _page_strict_mode_enabled(self) -> bool:
        api = getattr(self, "api", None)
        check = getattr(api, "is_native_img2img_strict", None) if api else None
        if callable(check):
            try:
                return bool(check())
            except Exception:
                pass
        if api and hasattr(api, "native_img2img_strict"):
            return bool(getattr(api, "native_img2img_strict"))
        cfg = getattr(self, "config", None)
        if isinstance(cfg, dict):
            wf_conf = cfg.get("workflow_settings", {}) or {}
            if isinstance(wf_conf, dict):
                value = wf_conf.get("native_img2img_strict", True)
                if value is None:
                    return True
                if isinstance(value, str):
                    return value.strip().lower() not in ("", "0", "false", "no", "off")
                return bool(value)
        return True

    async def page_set_strict_mode(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="set_strict_mode")
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            return self._page_error("enabled 参数必须是布尔值 true 或 false")
        cfg = getattr(self, "config", None)
        if not isinstance(cfg, dict):
            return self._page_error("插件配置不可用")
        save_async = getattr(cfg, "save_config_async", None)
        save_sync = getattr(cfg, "save_config", None)
        if not callable(save_async) and not callable(save_sync):
            return self._page_error("当前配置对象不支持持久化保存")
        wf_conf = cfg.get("workflow_settings")
        if not isinstance(wf_conf, dict):
            wf_conf = {}
            cfg["workflow_settings"] = wf_conf
        had_key = "native_img2img_strict" in wf_conf
        old_value = wf_conf.get("native_img2img_strict")
        old_runtime = self._page_strict_mode_enabled()
        wf_conf["native_img2img_strict"] = enabled
        api = getattr(self, "api", None)
        setter = getattr(api, "set_native_img2img_strict", None) if api else None
        if callable(setter):
            setter(enabled)
        elif api:
            api.native_img2img_strict = enabled
        try:
            if callable(save_async):
                saved = await save_async()
                if saved is False:
                    raise RuntimeError("配置已被更新的保存操作覆盖")
            else:
                await asyncio.to_thread(save_sync)
        except Exception as exc:
            if had_key:
                wf_conf["native_img2img_strict"] = old_value
            else:
                wf_conf.pop("native_img2img_strict", None)
            if api:
                api.native_img2img_strict = old_runtime
            await self._page_audit(auth, "set_strict_mode", False, f"{enabled}: {exc}")
            logger.error(f"[ComfyUI] 保存严格原生图生图模式失败: {exc}")
            return self._page_error(f"保存严格模式开关失败: {exc}")
        logger.info(f"[ComfyUI] 严格原生图生图模式 -> {'开启' if enabled else '关闭'}（{auth.identity}）")
        await self._page_audit(auth, "set_strict_mode", True, f"enabled={enabled}")
        return self._page_ok({
            "native_img2img_strict": enabled,
            "message": "严格原生图生图模式已开启" if enabled else "严格原生图生图模式已关闭（恢复旧版注入行为）",
        })

    def _count_output_images(self) -> int:
        try:
            return sum(1 for p in self._persisted_output_dir().iterdir() if p.is_file())
        except Exception:
            return 0

    async def page_history(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        params = await self._page_params()
        try:
            limit = max(1, min(2000, int(params.get("limit", 600))))
        except (TypeError, ValueError):
            limit = 600
        try:
            offset = max(0, int(params.get("offset", 0)))
        except (TypeError, ValueError):
            offset = 0
        output_dir = self._persisted_output_dir()
        history = self._page_history_map()
        all_items = []
        try:
            files = await asyncio.to_thread(lambda: [p for p in output_dir.iterdir() if p.is_file()] if output_dir.exists() else [])
        except Exception:
            files = []
        for path in files:
            try:
                fallback_ts = int(path.stat().st_mtime)
            except OSError:
                continue
            record = history.get(path.name) or {"file": path.name, "ts": fallback_ts}
            record = dict(record)
            record["file"] = path.name
            if not record.get("ts"):
                try:
                    record["ts"] = int(path.stat().st_mtime)
                except Exception:
                    record["ts"] = 0
            all_items.append(self._page_normalize_history_item(record))

        workflows = sorted({item["workflow"] for item in all_items if item["workflow"]})
        models = sorted({name for item in all_items for name in self._page_model_names(item.get("models"))})
        sources = sorted({item["source"] for item in all_items if item["source"]})
        facets = {
            "count": len(all_items),
            "favorites": sum(1 for item in all_items if item["favorite"]),
            "workflows": workflows,
            "models": models,
            "sources": sources,
        }

        q = str(params.get("q") or "").strip().lower()
        f_workflow = str(params.get("workflow") or "").strip()
        f_model = str(params.get("model") or "").strip()
        f_source = str(params.get("source") or "").strip()
        f_user = str(params.get("user") or "").strip()
        f_favorite = str(params.get("favorite") or "").strip().lower() in ("1", "true", "yes", "on")
        try:
            from_ts = int(params["from_ts"]) if params.get("from_ts") not in (None, "") else None
        except (TypeError, ValueError):
            from_ts = None
        try:
            to_ts = int(params["to_ts"]) if params.get("to_ts") not in (None, "") else None
        except (TypeError, ValueError):
            to_ts = None
        sort_oldest = str(params.get("sort") or "newest").strip().lower() == "oldest"

        filtered = []
        for item in all_items:
            if q and q not in item["prompt"].lower() and q not in item["file"].lower():
                continue
            if f_workflow and item["workflow"] != f_workflow:
                continue
            if f_model and f_model not in self._page_model_names(item.get("models")):
                continue
            if f_source and item["source"] != f_source:
                continue
            if f_user and item["user"] != f_user:
                continue
            if f_favorite and not item["favorite"]:
                continue
            if from_ts is not None and item["ts"] < from_ts:
                continue
            if to_ts is not None and item["ts"] > to_ts:
                continue
            filtered.append(item)
        filtered.sort(key=lambda item: (item["ts"], item["file"]), reverse=not sort_oldest)
        total = len(filtered)
        items = filtered[offset:offset + limit]
        return self._page_ok({"total": total, "items": items, "facets": facets})

    async def page_thumb(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        params = await self._page_params()
        file = params.get("file", "")
        path = self._safe_output_image(file)
        if path is None:
            return self._page_error("图片不存在")
        size = 512
        try:
            size = max(64, min(1024, int(params.get("size", 512))))
        except Exception:
            pass

        def _build_thumb():
            thumb_path = self.thumb_dir / (path.stem + f"_{size}.jpg")
            mime = "image/jpeg"
            try:
                if not (thumb_path.exists() and thumb_path.stat().st_mtime >= path.stat().st_mtime):
                    self.thumb_dir.mkdir(parents=True, exist_ok=True)
                    if HAS_PIL:
                        with PILImage.open(path) as im:
                            im = im.convert("RGB")
                            im.thumbnail((size, size))
                            im.save(thumb_path, "JPEG", quality=82)
                    else:
                        return path.read_bytes(), "image/png"
                return thumb_path.read_bytes(), mime
            except Exception as exc:
                logger.warning(f"[ComfyUI] 生成缩略图失败 {file}: {exc}")
                return path.read_bytes(), "image/png"

        try:
            payload, mime = await asyncio.to_thread(_build_thumb)
        except Exception as exc:
            return self._page_error(f"读取图片失败: {exc}")
        encoded = base64.b64encode(payload).decode("ascii")
        return self._page_ok({"data_url": f"data:{mime};base64,{encoded}"})

    async def page_image(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        params = await self._page_params()
        path = self._safe_output_image(params.get("file", ""))
        if path is None:
            return self._page_error("图片不存在")
        try:
            payload = await asyncio.to_thread(path.read_bytes)
        except Exception:
            return self._page_error("读取图片失败")
        mime = "image/png"
        suffix = path.suffix.lower()
        if suffix in (".jpg", ".jpeg"):
            mime = "image/jpeg"
        elif suffix == ".webp":
            mime = "image/webp"
        elif suffix == ".gif":
            mime = "image/gif"
        encoded = base64.b64encode(payload).decode("ascii")
        return self._page_ok({"data_url": f"data:{mime};base64,{encoded}"})

    async def page_workflows(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        workflow_dir = self._page_workflow_dir(api)
        items = []

        def _workflow_entries():
            names = list(self._selectable_workflow_names())
            reverse = []
            try:
                for path in sorted(workflow_dir.glob("*.json")):
                    name = path.name
                    if self._is_workflow_aux_file(name):
                        continue
                    if name not in names:
                        try:
                            if self._is_tag_reverse_workflow(name):
                                reverse.append({"file": name, "size": path.stat().st_size, "mtime": int(path.stat().st_mtime)})
                        except Exception:
                            pass
            except Exception:
                pass
            entries = []
            for name in names:
                path = workflow_dir / name
                if not path.is_file():
                    continue
                try:
                    stat = path.stat()
                    entries.append((name, path, stat.st_size, int(stat.st_mtime)))
                except Exception:
                    continue
            return entries, reverse

        try:
            entries, reverse = await asyncio.to_thread(_workflow_entries)
        except Exception as exc:
            entries, reverse = [], []
            logger.warning(f"[ComfyUI] 列举工作流失败: {exc}")
        current = getattr(api, "wf_filename", "") or ""
        for name, path, size, mtime in entries:
            item = {
                "file": name, "size": size, "mtime": mtime, "valid": True, "error": "",
                "node_count": 0, "stage_count": 0, "is_current": name == current,
                "summary": "",
            }
            try:
                workflow = await asyncio.to_thread(self._page_read_workflow_json, path)
                analysis = await self._page_analyze_workflow(api, workflow, name)
                nodes = [n for n in workflow.values() if isinstance(n, dict) and str(n.get("class_type", "")).strip()]
                stages = sum(1 for n in nodes if "sampler" in str(n.get("class_type", "")).lower())
                node_count = int(analysis.get("node_count") or len(nodes))
                stage_count = int(analysis.get("stage_count") or stages)
                item["node_count"] = node_count
                item["stage_count"] = stage_count
                item["summary"] = str(analysis.get("summary") or f"{node_count} 个节点 · {stage_count} 个采样阶段")
                analysis_error = str(analysis.get("error") or "").strip()
                valid = analysis.get("valid")
                if valid is False:
                    item["valid"] = False
                    item["error"] = analysis_error or "工作流无效"
            except Exception as exc:
                item["valid"] = False
                item["error"] = str(exc)[:200]
                item["summary"] = "工作流解析失败"
            items.append(item)
        return self._page_ok({"current": current, "items": items, "tag_reverse_workflows": reverse})

    async def page_switch_workflow(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="switch_workflow")
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        file, name_err = self._page_validate_workflow_name(body.get("file"))
        if name_err:
            return self._page_error(name_err)
        target = self._page_workflow_dir(api) / file
        if not target.is_file():
            return self._page_error("工作流文件不存在")
        try:
            if getattr(api, "auto_free_vram_on_switch", False):
                await api.free_vram()
            async with self._page_lock:
                exists, msg = await asyncio.to_thread(api.reload_config, file)
            logger.info(f"[ComfyUI] 视图页切换工作流 -> {file} (exists={exists})")
            await self._page_audit(auth, "switch_workflow", True, f"{file} exists={exists}")
            return self._page_ok({"exists": bool(exists), "message": msg or ""})
        except Exception as exc:
            await self._page_audit(auth, "switch_workflow", False, f"{file}: {exc}")
            return self._page_error(f"切换失败: {exc}")

    def _plugin_page_identity(self) -> str:
        request = _plugin_web_request
        username = str(getattr(request, "username", "") or "").strip() if request is not None else ""
        return username

    def _page_optional_workflow_file(self, raw, api) -> "tuple[str | None, str]":
        value = str(raw or "").strip()
        if not value:
            return None, ""
        name, err = self._page_validate_workflow_name(value)
        if err:
            return None, err
        if not (self._page_workflow_dir(api) / name).is_file():
            return None, "工作流文件不存在"
        return name, ""

    async def page_models(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        params = await self._page_params()
        workflow_file, wf_err = self._page_optional_workflow_file(params.get("workflow"), api)
        if wf_err:
            return self._page_error(wf_err)
        try:
            context = await self._page_call_api(api, "get_model_switch_context", workflow_file or None)
        except Exception as exc:
            return self._page_error(f"读取模型列表失败: {exc}")
        if not isinstance(context, dict) or not context.get("loaders"):
            msg = context.get("error", "当前工作流没有模型加载器") if isinstance(context, dict) else "当前工作流没有模型加载器"
            return self._page_error(msg, context if isinstance(context, dict) else None)
        return self._page_ok(context)

    async def page_set_model(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="set_model")
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        node_id = str(body.get("node_id", "")).strip()
        model_name = str(body.get("model_name", "")).strip()
        if not node_id or not model_name:
            return self._page_error("请指定加载器和模型")
        try:
            if getattr(api, "auto_free_vram_on_switch", False):
                await api.free_vram()
            async with self._page_lock:
                ok, msg = await self._page_call_api(api, "set_workflow_model", node_id, model_name)
            await self._page_audit(auth, "set_model", bool(ok), f"node={node_id} model={model_name[:80]}")
        except Exception as exc:
            ok, msg = False, str(exc)
            await self._page_audit(auth, "set_model", False, f"node={node_id}: {exc}")
        if not ok:
            return self._page_error(msg or "设置模型失败")
        return self._page_ok({"message": msg or "", "workflow": getattr(api, "wf_filename", "")})

    async def page_loras(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        params = await self._page_params()
        workflow_file, wf_err = self._page_optional_workflow_file(params.get("workflow"), api)
        if wf_err:
            return self._page_error(wf_err)
        try:
            context = await self._page_call_api(api, "get_lora_runtime_context", workflow_file)
        except Exception as exc:
            return self._page_error(f"读取 LoRA 列表失败：{exc}")
        if not isinstance(context, dict):
            return self._page_error("读取 LoRA 列表失败")
        strength_min = float(getattr(api, "lora_strength_min", 0.0))
        strength_max = float(getattr(api, "lora_strength_max", 1.5))
        supported = bool(context.get("supported"))
        catalog = context.get("catalog") if isinstance(context.get("catalog"), dict) else {}
        items = []
        for key, entry in catalog.items():
            if not isinstance(entry, dict):
                continue
            items.append({
                "name": str(entry.get("name") or key),
                "display_name": str(entry.get("display_name") or entry.get("name") or key),
                "description": str(entry.get("description") or ""),
                "default_active": bool(entry.get("default_active")),
                "default_strength": entry.get("default_strength"),
                "default_clip_strength": entry.get("default_clip_strength"),
                "trigger_options": entry.get("trigger_options") if isinstance(entry.get("trigger_options"), list) else [],
                "tags": entry.get("tags") if isinstance(entry.get("tags"), list) else [],
            })
        data = {
            "workflow": workflow_file or getattr(api, "wf_filename", "") or "",
            "enabled": supported,
            "supported": supported,
            "max_lora_count": int(getattr(api, "max_lora_count", 3) or 3),
            "strength_min": strength_min,
            "strength_max": strength_max,
            "items": items,
        }
        return self._page_ok(data)

    async def page_workflow_size(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        params = await self._page_params()
        workflow_file, wf_err = self._page_optional_workflow_file(params.get("workflow"), api)
        if wf_err:
            return self._page_error(wf_err)
        width = height = None
        workflow_name = workflow_file or getattr(api, "wf_filename", "") or ""
        try:
            if workflow_file:
                path = self._page_workflow_dir(api) / workflow_file
            else:
                path = Path(getattr(api, "workflow_path")) if api and getattr(api, "workflow_path", None) else None
            if path and path.is_file():
                workflow = await asyncio.to_thread(self._page_read_workflow_json, path)
                width, height = self._page_workflow_size_from_data(workflow)
        except Exception as exc:
            return self._page_error(f"读取工作流尺寸失败: {exc}")
        return self._page_ok({"workflow": workflow_name, "width": width, "height": height,
                              "aspect_ratio": (round(width / height, 4) if width and height else None)})

    async def _page_prepare_workflow_size(self, body: dict, api):
        raw_width, raw_height = body.get("width"), body.get("height")

        def _parse_dimensions(w, h):
            if w is None and h is None:
                return None, None, ""
            if w is None or h is None:
                return None, None, "宽度和高度必须同时设置"
            if isinstance(w, bool) or isinstance(h, bool):
                return None, None, "宽度和高度必须是整数"
            try:
                fw, fh = float(w), float(h)
                if not (fw.is_integer() and fh.is_integer()):
                    return None, None, "宽度和高度必须是整数"
                iw, ih = int(fw), int(fh)
            except (TypeError, ValueError):
                return None, None, "宽度和高度必须是整数"
            if not (64 <= iw <= 4096 and 64 <= ih <= 4096):
                return None, None, "宽度和高度必须在 64 到 4096 之间"
            max_pixels = getattr(api, "max_pixels", None) or 8388608
            if iw * ih > max_pixels:
                return None, None, f"图片总像素超过上限（{max_pixels}）"
            return iw - (iw % 8), ih - (ih % 8), ""

        width, height, err = _parse_dimensions(raw_width, raw_height)
        if err:
            return None, err
        if width is None:
            workflow_file, wf_err = self._page_optional_workflow_file(body.get("workflow"), api)
            if wf_err:
                return None, wf_err
            path = (self._page_workflow_dir(api) / workflow_file) if workflow_file else Path(getattr(api, "workflow_path", "") or "")
            if path and path.is_file():
                workflow = await asyncio.to_thread(self._page_read_workflow_json, path)
                width, height = self._page_workflow_size_from_data(workflow)
        return (width, height), ""

    async def page_set_workflow_size(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="set_workflow_size")
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        workflow_file, wf_err = self._page_optional_workflow_file(body.get("workflow"), api)
        if wf_err:
            return self._page_error(wf_err)
        raw_w, raw_h = body.get("width"), body.get("height")
        if raw_w is None or raw_h is None:
            return self._page_error("请同时提供宽度和高度")
        if isinstance(raw_w, bool) or isinstance(raw_h, bool):
            return self._page_error("宽度和高度必须是整数")
        try:
            w, h = int(raw_w), int(raw_h)
        except (TypeError, ValueError):
            return self._page_error("宽度和高度必须是整数")
        if w < 64 or h < 64 or w > 4096 or h > 4096:
            return self._page_error("宽度和高度必须在 64 到 4096 之间")
        w, h = w - (w % 8), h - (h % 8)
        max_pixels = getattr(api, "max_pixels", None) or 8388608
        if w * h > max_pixels:
            return self._page_error(f"图片总像素超过上限（{max_pixels}）")
        if workflow_file:
            target = self._page_workflow_dir(api) / workflow_file
        else:
            target = Path(getattr(api, "workflow_path", "") or "")
            workflow_file = getattr(api, "wf_filename", "") or target.name
            if api.workflow_path and not target.is_file():
                return self._page_error("当前工作流文件不存在")
        if not target.is_file():
            return self._page_error("工作流文件不存在")
        try:
            async with self._page_lock:
                workflow = await asyncio.to_thread(self._page_read_workflow_json, target)
                nodes = self._workflow_size_nodes(workflow)
                if not nodes:
                    return self._page_error("当前工作流没有可覆盖分辨率的基础节点")
                backup = await self._page_backup_workflow(target, api, stem=target.stem)
                updated = 0
                for _node_id, node in nodes:
                    inputs = node.get("inputs")
                    if isinstance(inputs, dict) and "width" in inputs and "height" in inputs:
                        inputs["width"] = w
                        inputs["height"] = h
                        updated += 1
                if not updated:
                    return self._page_error("当前工作流没有可覆盖分辨率的基础节点")
                tmp = target.with_name(target.name + f".tmp.{uuid.uuid4().hex[:8]}")
                try:
                    await asyncio.to_thread(tmp.write_text, json.dumps(workflow, ensure_ascii=False, indent=2), "utf-8")
                    await asyncio.to_thread(os.replace, tmp, target)
                finally:
                    if tmp.exists():
                        try:
                            tmp.unlink()
                        except Exception:
                            pass
                try:
                    api.width, api.height = w, h
                except Exception:
                    pass
            try:
                self._auto_update_schema()
            except Exception:
                pass
            await self._page_audit(auth, "set_workflow_size", True, f"{target.name} {w}x{h} updated={updated}")
            return self._page_ok({
                "workflow": target.name, "width": w, "height": h, "updated": updated,
                "aspect_ratio": round(w / h, 4), "backup": str(backup.name) if backup else "",
            })
        except Exception as exc:
            await self._page_audit(auth, "set_workflow_size", False, f"{target.name}: {exc}")
            return self._page_error(f"修改工作流尺寸失败: {exc}")

    _PAGE_IMAGE_MAX_BYTES = 32 * 1024 * 1024

    _PAGE_TEMP_IMAGE_TAGS = ("tag_reverse_input_", "img2img_input_")

    @classmethod
    def _page_is_temp_image(cls, path) -> bool:
        try:
            name = Path(str(path)).name
        except Exception:
            return False
        return any(name.startswith(prefix) for prefix in cls._PAGE_TEMP_IMAGE_TAGS)

    @classmethod
    def _page_discard_temp(cls, path) -> None:
        try:
            if path and cls._page_is_temp_image(path):
                Path(path).unlink(missing_ok=True)
        except Exception:
            pass

    def _page_decode_image(self, body: dict, tag: str) -> "tuple[Path | None, str]":
        """把页面传来的图片落成临时文件：支持 output 历史文件名或 base64 data URL。"""
        file = str(body.get("file") or "").strip()
        if file:
            path = self._safe_output_image(file)
            if path is None:
                return None, "图片不存在"
            return path, ""
        raw = body.get("image")
        if not isinstance(raw, str) or not raw.strip():
            return None, "请先选择要处理的图片"
        data = raw.strip()
        if data.startswith("data:"):
            comma = data.find(",")
            if comma < 0:
                return None, "图片数据格式无效"
            data = data[comma + 1:]
        try:
            blob = base64.b64decode(data, validate=False)
        except Exception as e:
            return None, f"图片解码失败: {str(e)[:80]}"
        if not blob:
            return None, "图片数据为空"
        if len(blob) > self._PAGE_IMAGE_MAX_BYTES:
            return None, "图片过大（上限 32MB）"
        target = self.data_dir / f"{tag}_{uuid.uuid4().hex}.png"
        try:
            if HAS_PIL:
                with PILImage.open(io.BytesIO(blob)) as im:
                    im = im.convert("RGB")
                    w, h = im.size
                    max_side = max(w, h)
                    if max_side > 1536:
                        scale = 1536 / max_side
                        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), PILImage.LANCZOS)
                    im.save(target, "PNG")
            else:
                with open(target, "wb") as fp:
                    fp.write(blob)
        except Exception as e:
            try:
                target.unlink(missing_ok=True)
            except Exception:
                pass
            return None, f"图片处理失败: {str(e)[:80]}"
        return target, ""

    def _page_validate_loras(self, body: dict, api, workflow_file: str = None) -> "tuple[list | None, str]":
        """校验页面提交的 LoRA 选择，返回 (selections, error)。"""
        raw_loras = body.get("loras") or []
        clear_defaults = body.get("clear_defaults", False)
        if not isinstance(raw_loras, list) or not isinstance(clear_defaults, bool):
            return None, "LoRA 选择格式无效"
        max_loras = max(0, int(getattr(api, "max_lora_count", 4) or 0))
        if len(raw_loras) > max_loras:
            return None, f"最多选择 {max_loras} 个 LoRA"
        if not raw_loras and not clear_defaults:
            return [], ""
        context = api.get_lora_runtime_context(workflow_file)
        catalog = context.get("catalog", {})
        lookup = api._build_lora_lookup(catalog)
        try:
            strength_min = float(api.lora_strength_min)
            strength_max = float(api.lora_strength_max)
        except (TypeError, ValueError, AttributeError):
            strength_min, strength_max = -2.0, 2.0
        if strength_min > strength_max:
            strength_min, strength_max = strength_max, strength_min
        selections = []
        seen = set()
        for raw in raw_loras:
            if not isinstance(raw, dict):
                return None, "LoRA 参数格式无效"
            name = raw.get("name")
            if not isinstance(name, str) or not name.strip():
                return None, "LoRA 名称无效"
            name = name.strip()
            key = lookup.get(api._normalize_lora_key(name))
            if not key:
                return None, f"LoRA 不在当前工作流目录中：{name[:80]}"
            if key in seen:
                return None, f"重复选择 LoRA：{name[:80]}"
            seen.add(key)
            item = catalog[key]
            try:
                strength = float(raw.get("strength", item.get("default_strength", 1.0)))
                clip = float(raw.get("clip_strength", item.get("default_clip_strength", strength)))
            except (TypeError, ValueError):
                return None, f"LoRA 权重必须是数字：{name[:80]}"
            if not (math.isfinite(strength) and math.isfinite(clip)):
                return None, f"LoRA 权重必须为有限数值：{name[:80]}"
            if not (strength_min <= strength <= strength_max and strength_min <= clip <= strength_max):
                return None, f"LoRA 权重范围为 {strength_min:g}..{strength_max:g}：{name[:80]}"
            trigger_indexes = raw.get("trigger_indexes", [])
            if not isinstance(trigger_indexes, list):
                return None, f"LoRA 触发词选择格式无效：{name[:80]}"
            valid_indexes = set(range(1, len(item.get("trigger_options", [])) + 1))
            if any(isinstance(i, bool) or not isinstance(i, int) or i not in valid_indexes for i in trigger_indexes):
                return None, f"LoRA 触发词序号无效：{name[:80]}"
            if len(set(trigger_indexes)) != len(trigger_indexes):
                return None, f"LoRA 触发词重复：{name[:80]}"
            selections.append({
                "name": name, "strength": strength, "clip_strength": clip,
                "trigger_indexes": trigger_indexes,
            })
        if selections and not context.get("supported"):
            return None, "当前工作流没有可应用 LoRA 的加载器"
        if context.get("supported"):
            selections.insert(0, {"name": "!clear_defaults", "control": "clear_defaults"})
        return selections, ""

    @staticmethod
    def _page_task_snapshot(task: dict) -> dict:
        """兼容旧调用：返回不含 owner 的任务快照。"""
        return {k: v for k, v in task.items() if k != "owner"}

    def _page_img2img_workflow(self, raw, api) -> "tuple[str, str]":
        """校验 WebUI 图生图选中的工作流；空值表示沿用全局当前工作流。"""
        name = str(raw or "").strip()
        if not name:
            return "", ""
        name, err = self._page_validate_workflow_name(name)
        if err:
            return "", "工作流文件名非法"
        workflow_dir = self._page_workflow_dir(api)
        target = workflow_dir / name
        if target.parent != workflow_dir or not target.is_file():
            return "", f"工作流不存在: {name}"
        if self._is_tag_reverse_workflow(name):
            return "", "这是反推专用工作流，不能用于图生图"
        return name, ""

    async def _page_validate_loras_async(self, body: dict, api, workflow_file: str = None):
        try:
            return await asyncio.to_thread(self._page_validate_loras, body, api, workflow_file)
        except Exception as exc:
            return None, f"读取 LoRA 列表失败: {str(exc)[:180]}"

    async def _page_normalize_params(self, body: dict, api) -> "tuple[dict | None, str]":
        raw = body.get("params")
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            return None, "生成参数格式无效"
        try:
            params = await self._page_call_api(api, "normalize_generation_params", raw)
            if not isinstance(params, dict):
                return None, "生成参数格式无效"
            return params, ""
        except ValueError as exc:
            return None, str(exc)[:200] or "生成参数无效"
        except Exception as exc:
            return None, f"解析生成参数失败: {str(exc)[:180]}"

    async def _page_explicit_size(self, body: dict, api) -> "tuple[int | None, int | None, str]":
        """只解析用户显式填写的宽高；成对出现，按 8 对齐并限制总像素。"""
        raw_w, raw_h = body.get("width"), body.get("height")
        if raw_w in (None, "") and raw_h in (None, ""):
            return None, None, ""
        if raw_w in (None, "") or raw_h in (None, ""):
            return None, None, "宽度和高度必须同时设置"
        if isinstance(raw_w, bool) or isinstance(raw_h, bool):
            return None, None, "宽度和高度必须是整数"
        try:
            fw, fh = float(raw_w), float(raw_h)
            if not (fw.is_integer() and fh.is_integer()):
                return None, None, "宽度和高度必须是整数"
            w, h = int(fw), int(fh)
        except (TypeError, ValueError):
            return None, None, "宽度和高度必须是整数"
        if not (64 <= w <= 4096 and 64 <= h <= 4096):
            return None, None, "宽度和高度必须在 64 到 4096 之间"
        w, h = w - (w % 8), h - (h % 8)
        max_pixels = getattr(api, "max_pixels", None) or 8388608
        if w * h > max_pixels:
            return None, None, f"图片总像素超过上限（{max_pixels}）"
        return w, h, ""

    def _page_cooldown_remaining(self, auth) -> int:
        if auth.can_bypass_cooldown:
            return 0
        try:
            total = float(getattr(self, "cooldown_seconds", 0) or 0)
        except (TypeError, ValueError):
            total = 0.0
        if total <= 0:
            return 0
        try:
            last = float(self._page_generation_cooldowns.get(auth.identity, 0) or 0)
        except (TypeError, ValueError, AttributeError):
            last = 0.0
        remain = total - (time.time() - last)
        return max(0, int(math.ceil(remain))) if remain > 0 else 0

    def _page_mark_cooldown(self, identity: str) -> None:
        try:
            self._page_generation_cooldowns[identity] = time.time()
        except Exception:
            pass

    @staticmethod
    def _page_preflight_errors(result: dict) -> str:
        if not isinstance(result, dict):
            return "预检返回格式无效"
        ok = result.get("ok")
        blocking = result.get("blocking")
        online = result.get("server_online", True)
        if ok is not False and not blocking and online is not False:
            return ""
        parts = []
        errors = result.get("errors")
        if isinstance(errors, list):
            parts.extend(str(x) for x in errors if str(x).strip())
        node_errors = result.get("node_errors")
        if isinstance(node_errors, dict):
            for nid, info in node_errors.items():
                if isinstance(info, dict):
                    item_errors = info.get("errors")
                    if isinstance(item_errors, list) and item_errors:
                        parts.append(f"节点 {nid}: " + "、".join(str(x) for x in item_errors[:3]))
                    else:
                        parts.append(f"节点 {nid}: {info.get('class_type', '')} 校验失败")
                elif str(info).strip():
                    parts.append(f"节点 {nid}: {info}")
        elif isinstance(node_errors, list):
            parts.extend(str(x) for x in node_errors if str(x).strip())
        missing_nodes = result.get("missing_nodes")
        if isinstance(missing_nodes, list) and missing_nodes:
            parts.append("缺少节点: " + "、".join(str(x) for x in missing_nodes[:5]))
        missing_models = result.get("missing_models")
        if isinstance(missing_models, list) and missing_models:
            parts.append("缺少模型: " + "、".join(str(x) for x in missing_models[:5]))
        if online is False:
            parts.insert(0, "ComfyUI 服务不可用")
        if not parts:
            parts.append("预检未通过，请检查工作流和模型配置")
        unique = []
        for part in parts:
            if part not in unique:
                unique.append(part)
        return "预检未通过：" + "；".join(unique[:6])[:600]

    @staticmethod
    def _page_extract_meta_size(meta: dict, api):
        width = height = None
        if isinstance(meta, dict):
            size = meta.get("size")
            if isinstance(size, dict):
                width, height = size.get("width"), size.get("height")
            elif isinstance(size, (list, tuple)) and len(size) == 2:
                width, height = size[0], size[1]
            if width is None:
                width = meta.get("width")
            if height is None:
                height = meta.get("height")
        if width is None and api is not None:
            width = getattr(api, "width", None)
        if height is None and api is not None:
            height = getattr(api, "height", None)
        try:
            width = int(width) if width is not None else None
            height = int(height) if height is not None else None
        except (TypeError, ValueError):
            width = height = None
        return width, height

    @staticmethod
    def _page_normalize_models(models) -> list:
        result = []
        if not isinstance(models, list):
            return result
        for item in models:
            if isinstance(item, dict):
                name = item.get("name") or item.get("model_name") or item.get("label")
                if not str(name or "").strip():
                    continue
                result.append({
                    "node_id": str(item.get("node_id", "")),
                    "type": str(item.get("type", "")),
                    "name": str(name),
                })
            elif str(item or "").strip():
                result.append({"node_id": "", "type": "", "name": str(item)})
        return result

    @staticmethod
    def _page_normalize_loras(meta, derived) -> list:
        if derived:
            return list(derived)
        raw = meta.get("loras") if isinstance(meta, dict) else None
        if not isinstance(raw, list):
            return []
        result = []
        for item in raw:
            if isinstance(item, dict):
                label = item.get("display_name") or item.get("name") or item.get("label")
                if str(label or "").strip():
                    result.append(str(label))
            elif str(item or "").strip():
                result.append(str(item))
        return result

    def _page_write_output_png(self, path: Path, img_data: bytes, metadata: dict = None) -> None:
        data = bytes(img_data)
        if metadata:
            data = self._page_embed_png_metadata(data, metadata, strict=False)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as fp:
            fp.write(data)

    @staticmethod
    def _page_record_params(meta: dict, fallback: dict = None) -> dict:
        source = meta.get("params") if isinstance(meta, dict) and isinstance(meta.get("params"), dict) else {}
        base = fallback if isinstance(fallback, dict) else {}
        result = {}
        for key in ("seed", "steps", "cfg", "sampler_name", "scheduler"):
            value = source.get(key, base.get(key))
            if value not in (None, ""):
                result[key] = value
        return result

    async def page_generation_defaults(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        params = await self._page_params()
        workflow_file, wf_err = self._page_optional_workflow_file(params.get("workflow"), api)
        if wf_err:
            return self._page_error(wf_err)
        try:
            context = await self._page_call_api(api, "get_generation_context", workflow_file or None)
        except Exception as exc:
            return self._page_error(f"读取生成参数失败: {str(exc)[:200]}")
        if not isinstance(context, dict):
            return self._page_error("读取生成参数失败")
        return self._page_ok(context)

    async def page_preflight(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        body = await self._page_body()
        img2img = bool(body.get("img2img"))
        workflow_file, wf_err = self._page_optional_workflow_file(body.get("workflow"), api)
        if wf_err:
            return self._page_error(wf_err)
        prompt = str(body.get("prompt") or "")
        prompt = self._strip_prompt_residue(prompt)
        prompt = re.sub(r"<think[^>]*>.*?</think>", "", prompt, flags=re.S | re.I).strip()
        if not img2img and not prompt:
            return self._page_error("提示词不能为空")
        if len(prompt) > 4000:
            return self._page_error("提示词过长（最多 4000 字符）")
        selections, lora_err = await self._page_validate_loras_async(body, api, workflow_file)
        if lora_err:
            return self._page_error(lora_err)
        gen_params, params_err = await self._page_normalize_params(body, api)
        if params_err:
            return self._page_error(params_err)
        width, height, size_err = await self._page_explicit_size(body, api)
        if size_err:
            return self._page_error(size_err)
        try:
            result = await self._page_api_preflight(
                api, workflow_file, prompt,
                [x for x in (selections or []) if not x.get("control")],
                gen_params, width, height, img2img,
            )
        except Exception as exc:
            return self._page_error(f"预检失败: {str(exc)[:200]}")
        return self._page_ok(result)

    async def page_generate(self):
        auth, allowed, message = await self._page_require(action="generate")
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        body = await self._page_body()
        try:
            native_info = await asyncio.to_thread(api.native_img2img_targets, None)
        except Exception as exc:
            native_info = {}
            logger.warning(f"[ComfyUI] 检查严格原生图生图工作流失败: {exc}")
        strict_image_nodes = []
        if isinstance(native_info, dict) and native_info.get("strict"):
            strict_image_nodes = [str(x) for x in (native_info.get("image_input_ids") or [])]
        if strict_image_nodes:
            ids_text = "、".join(strict_image_nodes)
            wf_name = str(getattr(api, "wf_filename", "") or "")
            native_msg = (
                f"当前工作流「{wf_name}」包含原生图像输入节点（{ids_text}），严格原生图生图模式下禁止用于文生图。"
                "请先切换到不含图像输入节点的文生图工作流，或在插件配置 workflow_settings 中关闭 native_img2img_strict（严格原生图生图）开关后重试。"
            )
            return self._page_error(native_msg, {"errors": [native_msg], "warnings": [], "native_image_nodes": strict_image_nodes})
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return self._page_error("提示词不能为空")
        prompt = self._strip_prompt_residue(prompt)
        prompt = re.sub(r"<think[^>]*>.*?</think>", "", prompt, flags=re.S | re.I).strip()
        if not prompt:
            return self._page_error("提示词不能为空")
        if len(prompt) > 4000:
            return self._page_error("提示词过长（最多 4000 字符）")
        current_wf = str(getattr(api, "wf_filename", "") or "")
        requested_wf = str(body.get("workflow") or "").strip()
        if requested_wf and requested_wf != current_wf:
            return self._page_error("文生图只能使用当前工作流，请先切换工作流")
        hits = await asyncio.to_thread(
            self._find_sensitive_words, prompt, None, self.default_private_policy
        )
        if hits and not auth.can_bypass_sensitive:
            return self._page_error("提示词包含敏感词，已拒绝生成")
        remaining = self._page_cooldown_remaining(auth)
        if remaining > 0:
            return self._page_error(f"操作过于频繁，请 {remaining} 秒后再试")
        selections, lora_err = await self._page_validate_loras_async(
            {"loras": body.get("loras") or [], "clear_defaults": True}, api, None
        )
        if lora_err:
            return self._page_error(lora_err)
        gen_params, params_err = await self._page_normalize_params(body, api)
        if params_err:
            return self._page_error(params_err)
        width, height, size_err = await self._page_explicit_size(body, api)
        if size_err:
            return self._page_error(size_err)
        try:
            pf = await self._page_api_preflight(
                api, None, prompt,
                [x for x in (selections or []) if not x.get("control")],
                gen_params, width, height, False,
            )
        except Exception as exc:
            return self._page_error(f"预检失败: {str(exc)[:200]}")
        pf_err = self._page_preflight_errors(pf)
        if pf_err:
            return self._page_error(pf_err, pf)
        try:
            batch_count = int(body.get("batch_count", 1) or 1)
        except (TypeError, ValueError):
            batch_count = 1
        batch_count = max(1, min(4, batch_count))
        labels = await asyncio.to_thread(self._page_lora_labels, api, selections, "")
        try:
            task = self.page_jobs.create(
                auth.identity, "txt2img", prompt=prompt, workflow=current_wf,
                width=width, height=height, params=gen_params, loras=labels, models=[],
                batch_count=batch_count, files=[], progress={},
            )
        except QueueLimitError as exc:
            return self._page_error(str(exc))
        except Exception as exc:
            return self._page_error(f"创建任务失败: {str(exc)[:200]}")
        task_id = task["id"]
        self._page_mark_cooldown(auth.identity)
        await self._page_audit(auth, "generate", True, f"task={task_id} batch={batch_count}")
        try:
            negative_extra = str(body.get("negative_extra") or "").strip()[:1000] or None
            self._spawn_task(self._run_page_generation(
                task_id, auth.identity, prompt, selections, width, height, gen_params,
                batch_count=batch_count, negative_extra=negative_extra,
            ))
        except Exception:
            self.page_jobs.finish(task_id, "failed", message="启动生成任务失败")
            raise
        snapshot = self._page_public_snapshot(self.page_jobs.snapshot(task_id))
        return self._page_ok(snapshot)

    async def _run_page_generation(self, task_id, identity, prompt, selections, width, height, params, batch_count: int = 1, negative_extra: str = None):
        api = getattr(self, "api", None)
        if self.page_jobs.is_canceled(task_id):
            self.page_jobs.finish(task_id, "canceled", message="已停止本次任务")
            return
        total = max(1, min(4, int(batch_count or 1)))
        self.page_jobs.mark_running(task_id, message=f"正在生成（1/{total}）…" if total > 1 else "正在生成…")
        event = self.page_jobs.cancel_event(task_id)
        try:
            if not api:
                self.page_jobs.finish(task_id, "failed", message="ComfyUI API 未初始化")
                return
            rendered = self._sanitize_positive_prompt(prompt)
            saved_files = []
            last_workflow = str(getattr(api, "wf_filename", "") or "")
            last_labels, last_models = [], []
            last_w = last_h = None
            last_params = dict(params or {})

            for idx in range(total):
                if self.page_jobs.is_canceled(task_id):
                    if saved_files:
                        self.page_jobs.finish(
                            task_id, "canceled", message=f"已停止（已生成 {len(saved_files)}/{total} 张）",
                            file=saved_files[0], files=saved_files, prompt=prompt,
                            workflow=last_workflow, width=last_w, height=last_h,
                            params=last_params, loras=last_labels, models=last_models,
                        )
                    else:
                        self.page_jobs.finish(task_id, "canceled", message="已停止本次任务")
                    return
                iter_params = dict(params or {})
                if total > 1 and isinstance(iter_params.get("seed"), int):
                    iter_params["seed"] = iter_params["seed"] + idx

                def _on_progress(pinfo, _idx=idx):
                    step, mx = pinfo.get("step") or 0, pinfo.get("max_steps") or 0
                    node_title = pinfo.get("node_title") or pinfo.get("node_id") or ""
                    prefix = f"[{_idx + 1}/{total}] " if total > 1 else ""
                    if mx > 0:
                        msg = f"{prefix}{node_title or '采样中'} {step}/{mx} ({pinfo.get('percent', 0)}%)"
                    elif node_title:
                        msg = f"{prefix}正在执行：{node_title}"
                    else:
                        msg = f"{prefix}正在生成…"
                    try:
                        self.page_jobs.set(task_id, message=msg, progress=pinfo)
                    except Exception:
                        pass

                result = await api.generate(
                    rendered, lora_selections=selections, img_width=width, img_height=height,
                    apply_lora_selections=bool(selections), return_metadata=True,
                    cancel_event=event, generation_params=iter_params,
                    progress_callback=_on_progress,
                    negative_extra=negative_extra,
                )
                img_data, err, meta = (result + (None,))[:3] if isinstance(result, (tuple, list)) else (None, "生成返回格式无效", None)
                meta = meta if isinstance(meta, dict) else {}
                if err or not img_data:
                    if self.page_jobs.is_canceled(task_id):
                        self.page_jobs.finish(task_id, "canceled", message="已停止本次任务", files=saved_files)
                    elif saved_files:
                        self.page_jobs.finish(
                            task_id, "completed",
                            message=f"部分完成（{len(saved_files)}/{total} 张，后续失败：{str(err or '生成失败')[:120]}）",
                            file=saved_files[0], files=saved_files, prompt=prompt,
                            workflow=last_workflow, width=last_w, height=last_h,
                            params=last_params, loras=last_labels, models=last_models,
                        )
                    else:
                        self.page_jobs.finish(task_id, "failed", message=str(err or "生成失败")[:300])
                    return
                workflow = str(meta.get("workflow") or getattr(api, "wf_filename", "") or "")
                derived_labels = await asyncio.to_thread(self._page_lora_labels, api, selections, workflow)
                labels = self._page_normalize_loras(meta, derived_labels)
                model_snapshot = self._page_normalize_models(meta.get("models"))
                out_w, out_h = self._page_extract_meta_size(meta, api)
                record_params = self._page_record_params(meta, iter_params)
                filename = f"{uuid.uuid4().hex}.png"
                record = await self._record_generation(
                    filename, prompt, "WebUI 批量生成" if total > 1 else "WebUI 单次生成",
                    labels, models=model_snapshot,
                    workflow=workflow, width=out_w, height=out_h, params=record_params, user=identity,
                    persist=False,
                )
                await asyncio.to_thread(
                    self._page_write_output_png,
                    self._persisted_output_dir() / filename, bytes(img_data),
                    self._page_metadata(record),
                )
                await self._append_generation_entry(record)
                saved_files.append(filename)
                last_workflow, last_labels, last_models = workflow, labels, model_snapshot
                last_w, last_h, last_params = out_w, out_h, record_params
                if total > 1 and idx + 1 < total:
                    self.page_jobs.set(task_id, files=list(saved_files), message=f"已完成 {idx + 1}/{total} 张，正在生成下一张…")

            self.page_jobs.finish(
                task_id, "completed",
                message=f"生成完成（共 {len(saved_files)} 张）" if total > 1 else "生成完成",
                file=saved_files[0], files=saved_files, prompt=prompt,
                workflow=last_workflow, width=last_w, height=last_h, params=last_params,
                loras=last_labels, models=last_models, progress={},
            )
        except Exception as exc:
            try:
                if self.page_jobs.is_canceled(task_id):
                    self.page_jobs.finish(task_id, "canceled", message="已停止本次任务")
                else:
                    self.page_jobs.finish(task_id, "failed", message=f"生成失败: {str(exc)[:200]}")
            except Exception:
                pass
            logger.warning(f"[ComfyUI] WebUI 生成任务异常 task={task_id}: {type(exc).__name__}: {exc}")

    async def page_generation_status(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        params = await self._page_params()
        task_id = str(params.get("task_id") or params.get("id") or "").strip()
        if not task_id:
            return self._page_error("缺少任务 ID")
        snapshot = self.page_jobs.owner_get(task_id, auth.identity, is_admin=bool(auth.is_admin))
        if snapshot is None:
            return self._page_error("找不到该任务")
        return self._page_ok(self._page_public_snapshot(snapshot, include_owner=bool(auth.is_admin)))

    async def page_cancel(self):
        auth, allowed, message = await self._page_require(action="cancel")
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        task_id = str(body.get("task_id") or body.get("id") or "").strip()
        if not task_id:
            return self._page_error("缺少任务 ID")
        ok, msg, snapshot = self.page_jobs.request_cancel(
            task_id, auth.identity, is_admin=bool(auth.is_admin)
        )
        if not ok:
            await self._page_audit(auth, "cancel", False, f"task={task_id} {msg}")
            return self._page_error(msg)
        await self._page_audit(auth, "cancel", True, f"task={task_id} {msg}")
        data = self._page_public_snapshot(snapshot, include_owner=bool(auth.is_admin)) if snapshot else {"task_id": task_id}
        data["message"] = msg
        return self._page_ok(data)

    async def page_queue(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        params = await self._page_params()
        all_owners = bool(auth.is_admin and str(params.get("all") or "") in ("1", "true", "True"))
        max_per_user = int(getattr(self.page_jobs, "max_per_user", getattr(self, "webui_max_concurrent_per_user", 2)))
        max_total = int(getattr(self.page_jobs, "max_total", getattr(self, "webui_max_queue_size", 20)))
        include_owner = bool(auth.is_admin)
        tasks = self.page_jobs.list(auth.identity, all_owners=all_owners) if all_owners else self.page_jobs.list(auth.identity)
        items = [self._page_public_snapshot(item, include_owner=include_owner) for item in tasks]
        remote = {
            "online": False, "running": 0, "pending": 0,
            "own_running": 0, "own_pending": 0, "error": "",
        }
        api = getattr(self, "api", None)
        if api:
            try:
                info = await self._page_call_api(api, "get_remote_queue")
                if isinstance(info, dict):
                    remote.update({k: info.get(k, remote[k]) for k in remote})
                    remote["online"] = bool(info.get("online", not bool(info.get("error"))))
                    remote["error"] = str(info.get("error") or "")
            except Exception as exc:
                remote["error"] = str(exc)[:200]
        else:
            remote["error"] = "ComfyUI API 未初始化"
        data = {
            "items": items,
            "limits": {"max_per_user": max_per_user, "max_total": max_total},
            "max_per_user": max_per_user,
            "max_total": max_total,
            "active": self.page_jobs.count_active(auth.identity if not all_owners else None),
            "remote": remote,
        }
        return self._page_ok(data)

    async def page_img2img(self):
        auth, allowed, message = await self._page_require(action="img2img")
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        body = await self._page_body()
        prompt = body.get("prompt")
        if prompt is None:
            prompt = ""
        if not isinstance(prompt, str):
            return self._page_error("提示词格式无效")
        workflow, wf_err = self._page_img2img_workflow(body.get("workflow"), api)
        if wf_err:
            return self._page_error(wf_err)
        wf_for_api = workflow or None
        # 严格原生图生图判定必须先于所有用户输入校验：工作流自带参数/提示词生效时，
        # 本次请求的提示词、重绘力度、LoRA、生成参数、宽高和模型选择都应被忽略而不是阻塞。
        strict_native = False
        strict_ids = []
        try:
            native_info = await asyncio.to_thread(api.native_img2img_targets, wf_for_api)
            if isinstance(native_info, dict):
                strict_native = bool(native_info.get("strict")) and bool(native_info.get("native"))
                strict_ids = [str(x) for x in (native_info.get("targets") or [])]
        except Exception as exc:
            logger.warning(f"[ComfyUI] 检查严格原生图生图工作流失败: {exc}")
        ignored_fields = []
        if strict_native:
            raw_prompt = str(prompt or "").strip()
            if raw_prompt:
                ignored_fields.append("prompt")
            raw_denoise = body.get("denoise")
            if raw_denoise not in (None, ""):
                ignored_fields.append("denoise")
            for key in ("loras", "params", "model"):
                if body.get(key) not in (None, "", [], {}):
                    ignored_fields.append(key)
            if body.get("width") not in (None, "") or body.get("height") not in (None, ""):
                ignored_fields.append("width/height")
            prompt = ""
            default_denoise = getattr(api, "tag_reverse_default_denoise", 0.55)
            denoise = default_denoise
            width, height = None, None
            selections = []
            gen_params = {}
            model_override = None
        else:
            if len(prompt) > 4000:
                return self._page_error("提示词过长（最多 4000 字符）")
            prompt = self._strip_prompt_residue(prompt)
            prompt = re.sub(r"<think[^>]*>.*?</think>", "", prompt, flags=re.S | re.I).strip()
            if prompt:
                hits = await asyncio.to_thread(
                    self._find_sensitive_words, prompt, None, self.default_private_policy
                )
                if hits and not auth.can_bypass_sensitive:
                    return self._page_error("提示词包含敏感词，已拒绝生成")
            default_denoise = getattr(api, "tag_reverse_default_denoise", 0.55)
            raw_denoise = body.get("denoise", default_denoise)
            if isinstance(raw_denoise, bool):
                return self._page_error("重绘强度必须是数字")
            try:
                denoise = float(raw_denoise)
            except (TypeError, ValueError):
                return self._page_error("重绘强度必须是数字")
            if not math.isfinite(denoise):
                return self._page_error("重绘强度必须是有限数值")
            if denoise > 1:
                denoise = denoise / 100.0
            if not (0.0 <= denoise <= 1.0):
                return self._page_error("重绘强度必须在 0 到 1 之间")
            width, height, size_err = await self._page_explicit_size(body, api)
            if size_err:
                return self._page_error(size_err)
            selections, lora_err = await self._page_validate_loras_async(body, api, wf_for_api)
            if lora_err:
                return self._page_error(lora_err)
            gen_params, params_err = await self._page_normalize_params(body, api)
            if params_err:
                return self._page_error(params_err)
            model_override, model_err = None, ""
            raw_model = body.get("model")
            if raw_model not in (None, "", {}):
                if not isinstance(raw_model, dict):
                    return self._page_error("模型选择格式无效")
                try:
                    model_override, model_err = await self._page_call_api(
                        api, "resolve_model_override", wf_for_api,
                        raw_model.get("node_id"), raw_model.get("name"),
                    )
                except Exception as exc:
                    model_override, model_err = None, f"解析模型选择失败: {str(exc)[:160]}"
            if model_err:
                return self._page_error(str(model_err))
        try:
            pf = await self._page_api_preflight(
                api, wf_for_api, prompt,
                [x for x in (selections or []) if not x.get("control")],
                gen_params, width, height, True,
            )
            if strict_native and isinstance(pf, dict):
                warnings = pf.get("warnings")
                if not isinstance(warnings, list):
                    warnings = []
                    pf["warnings"] = warnings
                detail = ("；本次请求中已忽略的字段：" + "、".join(ignored_fields)) if ignored_fields else ""
                warnings.append(
                    "严格原生图生图：只把本次上传图像写入节点 " + "、".join(strict_ids) +
                    "，工作流自带提示词/重绘力度/seed 等参数全部保留" + detail
                )
        except Exception as exc:
            return self._page_error(f"预检失败: {str(exc)[:200]}")
        pf_err = self._page_preflight_errors(pf)
        if pf_err:
            return self._page_error(pf_err, pf)
        source_path, image_err = await asyncio.to_thread(self._page_decode_image, body, "img2img_input")
        if image_err or source_path is None:
            return self._page_error(image_err or "图片无效")
        labels = await asyncio.to_thread(self._page_lora_labels, api, selections, workflow)
        try:
            task = self.page_jobs.create(
                auth.identity, "img2img", prompt=prompt, workflow=workflow or str(getattr(api, "wf_filename", "") or ""),
                width=width, height=height, params=gen_params, loras=labels, models=[],
                denoise=denoise, workflow_file=workflow,
                strict_native=strict_native, native_image_nodes=strict_ids, ignored_fields=ignored_fields,
            )
        except QueueLimitError as exc:
            self._page_discard_temp(source_path)
            return self._page_error(str(exc))
        except Exception as exc:
            self._page_discard_temp(source_path)
            return self._page_error(f"创建任务失败: {str(exc)[:200]}")
        task_id = task["id"]
        await self._page_audit(auth, "img2img", True, f"task={task_id} workflow={workflow or 'current'} denoise={denoise}")
        try:
            self._spawn_task(self._run_page_img2img(
                task_id, auth.identity, prompt, source_path, denoise, selections,
                workflow, model_override, width, height, gen_params,
            ))
        except Exception:
            self._page_discard_temp(source_path)
            self.page_jobs.finish(task_id, "failed", message="启动图生图任务失败")
            raise
        return self._page_ok(self._page_public_snapshot(self.page_jobs.snapshot(task_id)))

    async def _run_page_img2img(self, task_id, identity, prompt, source_path, denoise,
                                selections, workflow_file, model_override, width, height, params):
        api = getattr(self, "api", None)
        event = None
        try:
            if self.page_jobs.is_canceled(task_id):
                self.page_jobs.finish(task_id, "canceled", message="已停止本次任务")
                return
            self.page_jobs.mark_running(task_id)
            event = self.page_jobs.cancel_event(task_id)
            if not api:
                self.page_jobs.finish(task_id, "failed", message="ComfyUI API 未初始化")
                return
            rendered = self._sanitize_positive_prompt(prompt)
            def _on_i2i_progress(pinfo):
                step, mx = pinfo.get("step") or 0, pinfo.get("max_steps") or 0
                node_title = pinfo.get("node_title") or pinfo.get("node_id") or ""
                msg = f"{node_title or '重绘中'} {step}/{mx} ({pinfo.get('percent', 0)}%)" if mx > 0 else (f"正在执行：{node_title}" if node_title else "正在重绘…")
                try:
                    self.page_jobs.set(task_id, message=msg, progress=pinfo)
                except Exception:
                    pass

            result = await api.generate_img2img(
                rendered, str(source_path), denoise=denoise, lora_selections=selections,
                return_metadata=True, workflow_file=workflow_file or None,
                model_override=model_override, cancel_event=event, width=width, height=height,
                apply_lora_selections=bool(selections), generation_params=params,
                progress_callback=_on_i2i_progress,
            )
            img_data, err, meta = (result + (None,))[:3] if isinstance(result, (tuple, list)) else (None, "生成返回格式无效", None)
            meta = meta if isinstance(meta, dict) else {}
            if err or not img_data:
                if self.page_jobs.is_canceled(task_id):
                    self.page_jobs.finish(task_id, "canceled", message="已停止本次任务")
                else:
                    self.page_jobs.finish(task_id, "failed", message=str(err or "图生图失败")[:300])
                return
            actual_wf = str(meta.get("workflow") or workflow_file or getattr(api, "wf_filename", "") or "")
            derived = await asyncio.to_thread(self._page_lora_labels, api, selections, actual_wf)
            labels = self._page_normalize_loras(meta, derived)
            model_snapshot = self._page_normalize_models(meta.get("models"))
            out_w, out_h = self._page_extract_meta_size(meta, api)
            record_params = self._page_record_params(meta, params)
            filename = f"{uuid.uuid4().hex}.png"
            record = await self._record_generation(
                filename, prompt, "WebUI 图生图", labels, models=model_snapshot,
                workflow=actual_wf, width=out_w, height=out_h, params=record_params, user=identity,
                persist=False,
            )
            await asyncio.to_thread(
                self._page_write_output_png,
                self._persisted_output_dir() / filename, bytes(img_data),
                self._page_metadata(record),
            )
            await self._append_generation_entry(record)
            fields = dict(
                status="completed", message="图生图完成", file=filename, prompt=prompt,
                workflow=actual_wf, width=out_w, height=out_h, params=record_params,
                loras=labels, models=model_snapshot, denoise=denoise,
            )
            if isinstance(meta.get("model_override"), dict):
                fields["model"] = meta["model_override"].get("name") or meta["model_override"].get("model_name") or ""
            elif model_override:
                fields["model"] = model_override.get("name") or model_override.get("model_name") or ""
            self.page_jobs.finish(task_id, **fields)
        except Exception as exc:
            try:
                if self.page_jobs.is_canceled(task_id):
                    self.page_jobs.finish(task_id, "canceled", message="已停止本次任务")
                else:
                    self.page_jobs.finish(task_id, "failed", message=f"图生图失败: {str(exc)[:200]}")
            except Exception:
                pass
            logger.warning(f"[ComfyUI] WebUI 图生图任务异常 task={task_id}: {type(exc).__name__}: {exc}")
        finally:
            self._page_discard_temp(source_path)

    async def page_tag_reverse(self):
        auth, allowed, message = await self._page_require(action="tag_reverse")
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        body = await self._page_body()
        workflow, wf_err = await asyncio.to_thread(self._page_reverse_workflow, body.get("workflow"), api)
        if wf_err:
            return self._page_error(wf_err)
        api_query = None
        if body.get("api_query") is not None:
            api_query = body.get("api_query")
        elif body.get("enable_api_query") is not None:
            api_query = body.get("enable_api_query")
        if api_query is not None and not isinstance(api_query, bool):
            return self._page_error("api_query 必须是布尔值")
        source_path, image_err = await asyncio.to_thread(self._page_decode_image, body, "tag_reverse_input")
        if image_err or source_path is None:
            return self._page_error(image_err or "图片无效")
        try:
            task = self.page_jobs.create(
                auth.identity, "tag_reverse", workflow=workflow or str(getattr(api, "tag_reverse_workflow", "") or ""),
                api_query=api_query,
            )
        except QueueLimitError as exc:
            self._page_discard_temp(source_path)
            return self._page_error(str(exc))
        except Exception as exc:
            self._page_discard_temp(source_path)
            return self._page_error(f"创建任务失败: {str(exc)[:200]}")
        task_id = task["id"]
        await self._page_audit(auth, "tag_reverse", True, f"task={task_id} workflow={workflow or 'default'}")
        try:
            self._spawn_task(self._run_page_tag_reverse(task_id, auth.identity, source_path, workflow, api_query))
        except Exception:
            self._page_discard_temp(source_path)
            self.page_jobs.finish(task_id, "failed", message="启动反推任务失败")
            raise
        return self._page_ok(self._page_public_snapshot(self.page_jobs.snapshot(task_id)))

    def _page_reverse_workflow(self, raw, api) -> "tuple[str, str]":
        """校验反推专用的工作流选择；空值使用 tag_reverse.workflow_file 配置。"""
        name = str(raw or "").strip()
        if not name:
            return "", ""
        name, err = self._page_validate_workflow_name(name)
        if err:
            return "", "反推工作流文件名非法"
        workflow_dir = self._page_workflow_dir(api)
        target = workflow_dir / name
        if target.parent != workflow_dir or not target.is_file():
            return "", f"反推工作流不存在: {name}"
        try:
            data = self._page_read_workflow_json(target)
        except Exception as exc:
            return "", f"读取反推工作流失败: {str(exc)[:160]}"
        if not self._page_is_reverse_data(data):
            return "", "所选工作流不是反推工作流（不含 WD14TaggerPlus / DanbooruTagClassifier 节点）"
        return name, ""

    async def _run_page_tag_reverse(self, task_id, identity, source_path, workflow_file, api_query):
        api = getattr(self, "api", None)
        try:
            if self.page_jobs.is_canceled(task_id):
                self.page_jobs.finish(task_id, "canceled", message="已停止本次任务")
                return
            self.page_jobs.mark_running(task_id)
            event = self.page_jobs.cancel_event(task_id)
            if not api:
                self.page_jobs.finish(task_id, "failed", message="ComfyUI API 未初始化")
                return
            result = await api.generate_tag_reverse(
                str(source_path), workflow_file=workflow_file or None,
                cancel_event=event, api_query=api_query,
            )
            payload, err = (result + (None,))[:2] if isinstance(result, (tuple, list)) else (None, "反推返回格式无效")
            payload = payload if isinstance(payload, dict) else {}
            if err:
                if self.page_jobs.is_canceled(task_id) or str(err) == str(getattr(api, "CANCELED_MESSAGE", "")):
                    self.page_jobs.finish(task_id, "canceled", message="已停止本次任务")
                else:
                    self.page_jobs.finish(task_id, "failed", message=str(err)[:300])
                return
            self.page_jobs.finish(
                task_id, "completed", message="反推完成",
                workflow=str(payload.get("workflow") or workflow_file or ""),
                categories=payload.get("categories") if isinstance(payload.get("categories"), list) else [],
                tags=payload.get("tags") if isinstance(payload.get("tags"), list) else [],
                elapsed=payload.get("elapsed"), removed_nodes=payload.get("removed_nodes") or [],
                api_query=payload.get("api_query", api_query),
                prompt_id=payload.get("prompt_id"),
            )
        except Exception as exc:
            try:
                if self.page_jobs.is_canceled(task_id):
                    self.page_jobs.finish(task_id, "canceled", message="已停止本次任务")
                else:
                    self.page_jobs.finish(task_id, "failed", message=f"反推失败: {str(exc)[:200]}")
            except Exception:
                pass
            logger.warning(f"[ComfyUI] WebUI 反推任务异常 task={task_id}: {type(exc).__name__}: {exc}")
        finally:
            self._page_discard_temp(source_path)

    async def page_tag_reverse_info(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        workflow_dir = self._page_workflow_dir(api)
        current = str(getattr(api, "tag_reverse_workflow", "") or "wd_reverse_api.json")
        items = []
        found = False
        try:
            names = sorted(p for p in workflow_dir.iterdir() if p.is_file() and p.suffix.lower() == ".json") if workflow_dir.is_dir() else []
        except Exception:
            names = []
        for path in names:
            name = path.name
            try:
                if self._is_workflow_aux_file(name):
                    continue
            except Exception:
                pass
            item = {"file": name, "size": 0, "has_classifier": False, "has_pause_node": False}
            try:
                item["size"] = path.stat().st_size
            except Exception:
                pass
            try:
                data = self._page_read_workflow_json(path)
                classes = []
                if isinstance(data, dict):
                    for node in data.values():
                        if isinstance(node, dict) and node.get("class_type"):
                            classes.append(str(node.get("class_type")))
                item["has_classifier"] = any(("WD14TaggerPlus" in c or "DanbooruTagClassifier" in c) for c in classes)
                item["has_pause_node"] = any("Pause" in c or " pause" in c.lower() for c in classes)
                if item["has_classifier"]:
                    items.append(item)
                    if name == current:
                        found = True
            except Exception:
                continue
        if current and not found and (workflow_dir / current).is_file():
            rw = await asyncio.to_thread(self._page_reverse_workflow, current, api)
            if not rw[1]:
                items.insert(0, {"file": current, "size": 0, "has_classifier": True, "has_pause_node": False})
                found = True
        for item in items:
            if item.get("file") == current:
                item["current"] = True
        categories = []
        raw_categories = getattr(api, "TAG_REVERSE_CATEGORIES", ()) or ()
        try:
            for entry in raw_categories:
                if isinstance(entry, (tuple, list)) and len(entry) >= 2:
                    categories.append({"key": str(entry[0]), "label": str(entry[1])})
                elif isinstance(entry, dict):
                    categories.append({"key": str(entry.get("key", "")), "label": str(entry.get("label", ""))})
        except Exception:
            categories = []
        data = {
            "current": current if items else "",
            "items": items,
            "missing": bool(current and not found),
            "api_query": bool(getattr(api, "tag_reverse_enable_api_query", False)),
            "enable_api_query": bool(getattr(api, "tag_reverse_enable_api_query", False)),
            "denoise": getattr(api, "tag_reverse_default_denoise", 0.55),
            "timeout": getattr(api, "tag_reverse_timeout", 600),
            "categories": categories,
        }
        return self._page_ok(data)

    async def page_favorite(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        file = str(body.get("file") or "").strip()
        if not file or self._safe_output_image(file) is None:
            return self._page_error("图片不存在")
        favorite = body.get("favorite")
        if favorite is None:
            favorite = True
        if not isinstance(favorite, bool):
            return self._page_error("favorite 必须是布尔值")
        async with self._page_lock:
            records = self._read_history_records()
            updated = False
            found = False
            for record in records:
                if record.get("file") == file:
                    record["favorite"] = favorite
                    found = True
                    updated = True
                    break
            if not found:
                record = self._page_history_record_for_file(file)
                record["favorite"] = favorite
                records.append(record)
                updated = True
            if updated:
                self._page_write_history_records(records)
        return self._page_ok({"file": file, "favorite": favorite})

    async def page_export_metadata(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        fmt = str(body.get("format") or "json").lower()
        files = body.get("files")
        if files is None and body.get("file"):
            files = [body.get("file")]
        if not isinstance(files, list) or not files:
            return self._page_error("请选择要导出元数据的图片")
        if fmt not in ("json", "png"):
            return self._page_error("不支持的导出格式")
        if fmt == "png" and len(files) != 1:
            return self._page_error("PNG 元数据导出一次只能选择一个文件")
        history = self._page_history_map()
        safe_files = []
        for raw in files:
            name = str(raw or "").strip()
            if not name or self._safe_output_image(name) is None:
                return self._page_error(f"图片不存在或文件名非法: {name[:120]}")
            safe_files.append(name)
        if fmt == "png":
            name = safe_files[0]
            record = history.get(name) or self._page_history_record_for_file(name)
            metadata = self._page_metadata(record)
            try:
                raw_bytes = await asyncio.to_thread((self._persisted_output_dir() / name).read_bytes)
                embedded = self._page_embed_png_metadata(raw_bytes, metadata, strict=True)
            except ValueError:
                return self._page_error("该文件不是有效的 PNG 图片，无法写入元数据")
            except Exception as exc:
                return self._page_error(f"读取图片失败: {str(exc)[:160]}")
            data_url = "data:image/png;base64," + base64.b64encode(embedded).decode("ascii")
            return self._page_ok({"file": name, "data_url": data_url})
        items = []
        for name in safe_files:
            record = history.get(name) or self._page_history_record_for_file(name)
            items.append({"file": name, "metadata": self._page_metadata(record)})
        return self._page_ok({"items": items})

    def _page_history_owner(self, record: dict) -> str:
        return str((record or {}).get("user") or "").strip()

    async def _page_delete_one(self, file, auth) -> "tuple[str, str]":
        """删除单个历史文件；返回 (status, message)，status 为 deleted/failed/skipped。"""
        if not isinstance(file, str) or not file.strip():
            return "skipped", "文件名无效"
        file = file.strip()
        path = await asyncio.to_thread(self._safe_output_image, file)
        if path is None:
            return "failed", "图片不存在或文件名非法"
        async with self._page_lock:
            records = self._read_history_records()
            record = next((r for r in records if r.get("file") == file), None)
            if record is None and not path.is_file():
                return "failed", "图片不存在"
            owner = self._page_history_owner(record or {})
            if not auth.is_admin and (not owner or owner != auth.identity):
                return "failed", "只能删除自己的图片"
            try:
                if path.is_file():
                    path.unlink()
            except Exception as exc:
                return "failed", f"删除图片失败: {str(exc)[:140]}"
            self._page_delete_thumbnails(path)
            kept = [r for r in records if r.get("file") != file]
            if len(kept) != len(records):
                self._page_write_history_records(kept)
            return "deleted", "已删除"

    async def page_delete(self):
        auth, allowed, message = await self._page_require(action="delete")
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        files = body.get("files")
        batch = bool(body.get("batch") or files is not None)
        if not batch:
            file = body.get("file")
            if not isinstance(file, str) or not file.strip():
                return self._page_error("缺少要删除的文件名")
            status, msg = await self._page_delete_one(file.strip(), auth)
            if status == "deleted":
                await self._page_audit(auth, "delete", True, file.strip())
                return self._page_ok({"deleted": file.strip()})
            return self._page_error(msg)
        if not isinstance(files, list) or not files:
            return self._page_error("请选择要删除的图片")
        deleted, failed, skipped = [], [], []
        for raw in files:
            status, msg = await self._page_delete_one(raw, auth)
            if status == "deleted":
                deleted.append(raw.strip())
            elif status == "skipped":
                skipped.append(raw if isinstance(raw, str) else str(raw))
            else:
                name = raw.strip() if isinstance(raw, str) else str(raw)
                failed.append({"file": name, "message": msg})
        await self._page_audit(auth, "delete", True, f"deleted={len(deleted)} failed={len(failed)} skipped={len(skipped)}")
        return self._page_ok({"deleted": deleted, "failed": failed, "skipped": skipped})

    async def _page_analysis_public(self, api, workflow: dict, workflow_file: str = "") -> dict:
        analysis = await self._page_analyze_workflow(api, workflow, workflow_file)
        if not isinstance(analysis, dict):
            analysis = self._page_local_analysis(workflow)
        out = dict(analysis)
        nodes = out.get("nodes")
        if isinstance(nodes, list):
            out.setdefault("node_count", len(nodes))
        if "stage_count" not in out:
            out["stage_count"] = self._page_local_analysis(workflow).get("stage_count", 0)
        warning_list = []
        raw_warnings = out.get("warnings")
        if isinstance(raw_warnings, list):
            warning_list.extend(str(item) for item in raw_warnings if str(item).strip())
        error = str(out.get("error") or "").strip()
        if error and error not in warning_list:
            warning_list.append(error)
        out["warnings"] = warning_list
        out["valid"] = not error and int(out.get("node_count") or 0) > 0
        if not out.get("summary"):
            out["summary"] = f"{out.get('node_count', 0)} 个节点 · {out.get('stage_count', 0)} 个采样阶段"
        return out

    async def _page_backup_workflow_full(self, source: Path, api) -> "tuple[str, list]":
        """Back up a workflow and any stem sidecars; return (main backup name, sidecar names)."""
        main = await self._page_backup_workflow(source, api)
        if main is None:
            return "", []
        sidecars = []
        base_name = main.name[:-len(".json")] if main.name.endswith(".json") else main.name
        for suffix in (".steps.json", ".lora.json"):
            src = source.with_name(source.stem + suffix)
            if not src.is_file():
                continue
            dest = main.parent / (base_name + suffix)
            try:
                await asyncio.to_thread(shutil.copy2, src, dest)
                sidecars.append(dest.name)
            except Exception as exc:
                logger.warning(f"[ComfyUI] 备份工作流附属文件失败 {src.name}: {exc}")
        return main.name, sidecars

    @staticmethod
    def _page_workflow_sidecars(root: Path, stem: str) -> list:
        return [root / (stem + ".steps.json"), root / (stem + ".lora.json")]

    async def page_workflow_upload(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="workflow_upload")
        if not allowed:
            return self._page_error(message)
        api = self.api
        if api is None:
            return self._page_error("ComfyUI 接口未初始化")
        body = await self._page_body()
        name, err = self._page_validate_workflow_name(body.get("name"))
        if err:
            return self._page_error(err)
        workflow, err = self._page_parse_json_text(body.get("workflow"))
        if err:
            return self._page_error(err)
        err = self._page_validate_workflow_shape(workflow)
        if err:
            return self._page_error(err)
        overwrite = bool(body.get("overwrite"))
        root = self._page_workflow_dir_checked(api)
        target = root / name
        try:
            if target.parent.resolve() != root.resolve():
                return self._page_error("工作流文件名无效")
        except Exception:
            return self._page_error("工作流文件名无效")
        analysis = await self._page_analysis_public(api, workflow, name)
        if analysis.get("valid") is False:
            return self._page_error(str(analysis.get("error") or analysis.get("warnings") or "工作流校验未通过"))
        encoded = (json.dumps(workflow, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(encoded) > 2 * 1024 * 1024:
            return self._page_error("工作流文件过大（上限 2MB）")
        async with self._page_lock:
            exists = target.is_file()
            if exists and not overwrite:
                return self._page_error(f"工作流已存在：{name}")
            backup_name = ""
            if exists:
                backup_name, _ = await self._page_backup_workflow_full(target, api)
            tmp_path = root / f".{name}.{uuid.uuid4().hex}.tmp"
            try:
                await asyncio.to_thread(tmp_path.write_bytes, encoded)
                await asyncio.to_thread(os.replace, tmp_path, target)
            except Exception as exc:
                try:
                    await asyncio.to_thread(tmp_path.unlink)
                except Exception:
                    pass
                return self._page_error(f"保存工作流失败：{str(exc)[:160]}")
            if exists:
                for sidecar in self._page_workflow_sidecars(root, Path(name).stem):
                    try:
                        if sidecar.is_file():
                            await asyncio.to_thread(sidecar.unlink)
                    except Exception as exc:
                        logger.warning(f"[ComfyUI] 覆盖工作流后清理旧附属文件失败 {sidecar.name}: {exc}")
            try:
                self._auto_update_schema()
            except Exception as exc:
                logger.warning(f"[ComfyUI] 更新工作流配置项失败: {exc}")
        await self._page_audit(auth, "workflow_upload", True, f"{name} overwrite={exists}")
        data = {
            "file": name,
            "analysis": analysis,
            "warnings": analysis.get("warnings", []),
        }
        if backup_name:
            data["backup"] = backup_name
        return self._page_ok(data)

    async def page_workflow_rename(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="workflow_rename")
        if not allowed:
            return self._page_error(message)
        api = self.api
        if api is None:
            return self._page_error("ComfyUI 接口未初始化")
        body = await self._page_body()
        src_name, err = self._page_validate_workflow_name(body.get("from"))
        if err:
            return self._page_error(err)
        dst_name, err = self._page_validate_workflow_name(body.get("to"))
        if err:
            return self._page_error(err)
        if src_name == dst_name:
            return self._page_error("目标工作流名必须与原名称不同")
        root = self._page_workflow_dir_checked(api)
        src = root / src_name
        dst = root / dst_name
        async with self._page_lock:
            if not src.is_file():
                return self._page_error(f"工作流不存在：{src_name}")
            if dst.exists():
                return self._page_error(f"目标工作流已存在：{dst_name}")
            src_sidecars = self._page_workflow_sidecars(root, src.stem)
            dst_sidecars = self._page_workflow_sidecars(root, dst.stem)
            for sidecar in dst_sidecars:
                if sidecar.exists():
                    return self._page_error(f"目标工作流附属文件已存在：{sidecar.name}")
            current_file = str(getattr(api, "wf_filename", "") or "")
            was_current = current_file == src_name
            moves = [(src, dst)] + [(a, b) for a, b in zip(src_sidecars, dst_sidecars) if a.exists()]
            done = []
            try:
                for from_path, to_path in moves:
                    await asyncio.to_thread(os.replace, from_path, to_path)
                    done.append((from_path, to_path))
            except Exception as exc:
                for from_path, to_path in reversed(done):
                    try:
                        await asyncio.to_thread(os.replace, to_path, from_path)
                    except Exception:
                        pass
                return self._page_error(f"重命名工作流失败：{str(exc)[:160]}")
            reload_msg = ""
            if was_current:
                try:
                    exists, reload_msg = await asyncio.to_thread(api.reload_config, dst_name)
                    if not exists:
                        logger.warning(f"[ComfyUI] 重命名后重新加载工作流失败: {reload_msg}")
                except Exception as exc:
                    reload_msg = f"重新加载当前工作流失败: {exc}"
                    logger.warning(f"[ComfyUI] {reload_msg}")
            try:
                self._auto_update_schema()
            except Exception as exc:
                logger.warning(f"[ComfyUI] 更新工作流配置项失败: {exc}")
        await self._page_audit(auth, "workflow_rename", True, f"{src_name} -> {dst_name}")
        return self._page_ok({"from": src_name, "to": dst_name, "current": was_current, "message": reload_msg})

    async def page_workflow_delete(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="workflow_delete")
        if not allowed:
            return self._page_error(message)
        api = self.api
        if api is None:
            return self._page_error("ComfyUI 接口未初始化")
        body = await self._page_body()
        name, err = self._page_validate_workflow_name(body.get("file"))
        if err:
            return self._page_error(err)
        root = self._page_workflow_dir_checked(api)
        target = root / name
        async with self._page_lock:
            if not target.is_file():
                return self._page_error(f"工作流不存在：{name}")
            current_file = str(getattr(api, "wf_filename", "") or "")
            if current_file == name:
                return self._page_error("不能删除当前正在使用的工作流，请先切换工作流")
            selectable = [item for item in self._selectable_workflow_names() if item != name]
            if len(selectable) < 1:
                return self._page_error("至少需要保留一个工作流")
            backup_name, sidecars = await self._page_backup_workflow_full(target, api)
            if not backup_name:
                return self._page_error("创建删除前备份失败，已取消删除")
            try:
                await asyncio.to_thread(target.unlink)
                for sidecar in self._page_workflow_sidecars(root, target.stem):
                    if sidecar.is_file():
                        await asyncio.to_thread(sidecar.unlink)
            except Exception as exc:
                return self._page_error(f"删除工作流失败：{str(exc)[:160]}")
            try:
                self._auto_update_schema()
            except Exception as exc:
                logger.warning(f"[ComfyUI] 更新工作流配置项失败: {exc}")
        await self._page_audit(auth, "workflow_delete", True, f"{name} backup={backup_name}")
        return self._page_ok({"file": name, "backup": backup_name, "sidecar_backups": sidecars})

    async def page_workflow_validate(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="workflow_validate")
        if not allowed:
            return self._page_error(message)
        api = self.api
        if api is None:
            return self._page_error("ComfyUI 接口未初始化")
        body = await self._page_body()
        file = str(body.get("file") or "").strip()
        workflow = None
        inline = body.get("workflow")
        if inline is None:
            inline = body.get("content")
        if inline is not None:
            workflow, err = self._page_parse_json_text(inline)
            if err:
                return self._page_error(err, {"valid": False, "error": err})
            label = file
        elif file:
            name, err = self._page_validate_workflow_name(file)
            if err:
                return self._page_error(err, {"valid": False, "error": err})
            path = self._page_workflow_dir_checked(api) / name
            if not path.is_file():
                err = f"工作流不存在：{name}"
                return self._page_error(err, {"valid": False, "error": err})
            try:
                workflow = await asyncio.to_thread(self._page_read_workflow_json, path)
            except Exception as exc:
                err = f"工作流 JSON 解析失败：{str(exc)[:160]}"
                return self._page_error(err, {"valid": False, "error": err})
            label = name
        else:
            return self._page_error("请提供工作流文件或 JSON 内容")
        err = self._page_validate_workflow_shape(workflow)
        if err:
            return self._page_error(err, {"valid": False, "error": err})
        analysis = await self._page_analysis_public(api, workflow, label or "")
        if analysis.get("error"):
            err = str(analysis.get("error"))
            return self._page_error(err, analysis)
        return self._page_ok(analysis)

    async def page_audit(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="audit_read")
        if not allowed:
            return self._page_error(message)
        params = await self._page_params()
        try:
            limit = int(params.get("limit") or 200)
        except Exception:
            limit = 200
        limit = max(1, min(limit, 1000))
        items = await asyncio.to_thread(self._page_audit_tail, limit)
        return self._page_ok({"items": items, "enabled": bool(self.webui_audit_enabled)})

    async def page_free_vram(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="free_vram")
        if not allowed:
            return self._page_error(message)
        api = getattr(self, "api", None)
        if not api:
            return self._page_error("ComfyUI API 未初始化")
        body = await self._page_body()
        ok, msg = await api.free_vram(
            unload_models=bool(body.get("unload_models", True)),
            free_memory=bool(body.get("free_memory", True)),
        )
        await self._page_audit(auth, "free_vram", bool(ok), msg)
        return self._page_ok({"message": msg}) if ok else self._page_error(msg)

    async def page_parse_png_metadata(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        file = str(body.get("file") or "").strip()
        if file:
            path = self._safe_output_image(file)
            if path is None:
                return self._page_error("图片不存在")
            try:
                raw_bytes = await asyncio.to_thread(path.read_bytes)
            except Exception as exc:
                return self._page_error(f"读取图片失败: {str(exc)[:120]}")
        else:
            raw = body.get("image")
            if not isinstance(raw, str) or not raw.strip():
                return self._page_error("请上传 PNG 图片或选择历史图片")
            data = raw.strip()
            if data.startswith("data:"):
                comma = data.find(",")
                if comma < 0:
                    return self._page_error("图片数据格式无效")
                data = data[comma + 1:]
            try:
                raw_bytes = base64.b64decode(data, validate=False)
            except Exception as exc:
                return self._page_error(f"图片解码失败: {str(exc)[:80]}")
            if len(raw_bytes) > self._PAGE_IMAGE_MAX_BYTES:
                return self._page_error("图片过大（上限 32MB）")
        parsed = await asyncio.to_thread(parse_png_metadata, raw_bytes)
        if not parsed.get("found"):
            return self._page_error("该 PNG 图片中未找到可识别的生成元数据（需包含 comfyui / prompt / parameters 信息块）")
        return self._page_ok(parsed)

    async def page_presets(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        params = await self._page_params()
        mode = str(params.get("mode") or "").strip().lower() or None
        items = await asyncio.to_thread(lambda: self.preset_store.list(mode=mode))
        return self._page_ok({"items": items, "is_admin": bool(auth.is_admin)})

    async def page_preset_reset(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="preset_reset")
        if not allowed:
            return self._page_error(message)
        count = await asyncio.to_thread(lambda: self.preset_store.ensure_default_presets(force=True))
        await self._page_audit(auth, "preset_reset", True, f"seeded={count}")
        return self._page_ok({"count": count, "message": f"已恢复 {count} 套默认风格预设"})

    async def page_preset_export(self):
        auth, allowed, message = await self._page_require()
        if not allowed:
            return self._page_error(message)
        items = await asyncio.to_thread(self.preset_store.list)
        return self._page_ok({"version": "4.1.1", "items": items})

    async def page_preset_import(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="preset_import")
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        items = body.get("items")
        if items is None and isinstance(body.get("presets"), list):
            items = body.get("presets")
        if not isinstance(items, list):
            return self._page_error("导入格式无效：缺少 items 预设数组")
        overwrite = bool(body.get("overwrite", True))
        imported, skipped, errors = await asyncio.to_thread(
            lambda: self.preset_store.import_many(items, overwrite=overwrite)
        )
        msg = f"导入完成：成功 {imported} 个" + (f"，跳过 {skipped} 个" if skipped else "") + (f"，失败 {len(errors)} 个" if errors else "")
        await self._page_audit(auth, "preset_import", True, msg)
        return self._page_ok({"imported": imported, "skipped": skipped, "errors": errors, "message": msg})

    async def page_preset_save(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="preset_save")
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        entry, err = await asyncio.to_thread(self.preset_store.save, body)
        if err or entry is None:
            await self._page_audit(auth, "preset_save", False, err or "保存失败")
            return self._page_error(err or "保存预设失败")
        await self._page_audit(auth, "preset_save", True, entry["name"])
        return self._page_ok({"preset": entry, "message": f"已保存风格预设：{entry['name']}"})

    async def page_preset_delete(self):
        auth, allowed, message = await self._page_require(admin_only=True, action="preset_delete")
        if not allowed:
            return self._page_error(message)
        body = await self._page_body()
        name = str(body.get("name") or "").strip()
        ok, msg = await asyncio.to_thread(self.preset_store.delete, name)
        await self._page_audit(auth, "preset_delete", bool(ok), msg)
        return self._page_ok({"deleted": name, "message": msg}) if ok else self._page_error(msg)

    async def _strict_txt2img_block_message(self) -> str:
        """严格原生图生图开启且当前工作流含原生图像输入时，返回可操作的文生图拦截提示。"""
        api = getattr(self, "api", None)
        if not api:
            return ""
        target_fn = getattr(api, "native_img2img_targets", None)
        if not callable(target_fn):
            return ""
        try:
            info = await asyncio.to_thread(target_fn, None)
        except Exception as exc:
            logger.warning(f"[ComfyUI] 检查严格原生图生图工作流失败: {exc}")
            return ""
        if not isinstance(info, dict) or not info.get("strict"):
            return ""
        image_nodes = [str(x) for x in (info.get("image_input_ids") or [])]
        if not image_nodes:
            return ""
        ids_text = "、".join(image_nodes)
        wf_name = str(getattr(api, "wf_filename", "") or "")
        return (
            f"当前工作流「{wf_name}」包含原生图像输入节点（{ids_text}），严格原生图生图模式下禁止用于文生图。"
            "请先切换到不含图像输入节点的文生图工作流，或在插件配置 workflow_settings 中关闭 native_img2img_strict（严格原生图生图）开关后重试。"
        )

    # ====== 核心绘图逻辑 ======
    async def _handle_paint_logic(self, event: AstrMessageEvent, direct_send: bool):
        """处理画图的核心逻辑"""
        # 权限检查
        allowed, reason = self._check_access(event)
        if not allowed:
            self._remember_draw_failure(
                event,
                reason,
                prompt=self._extract_command_prompt(event),
                source="用户指令",
            )
            yield event.plain_result(reason)
            return

        strict_msg = await self._strict_txt2img_block_message()
        if strict_msg:
            self._remember_draw_failure(
                event,
                strict_msg,
                prompt=self._extract_command_prompt(event),
                source="用户指令",
            )
            yield event.plain_result(strict_msg)
            return

        try:
            full_message = event.message_str.strip()
            parts = full_message.split(None, 1)
            prompt = parts[1].strip() if len(parts) > 1 else ""

            # 解析提示词末尾的可选分辨率，如 "832x1216"（WxH，支持 x/×/*）
            img_width = img_height = None
            size_match = re.search(r'[\s,，](\d{2,4})\s*[x×*]\s*(\d{2,4})\s*$', prompt or "")
            if size_match:
                img_width = int(size_match.group(1))
                img_height = int(size_match.group(2))
                prompt = (prompt[:size_match.start()] + " ").strip().strip(',，').strip()
                logger.info(f"[ComfyUI] 指令指定分辨率: {img_width}x{img_height}")

            preset_name, stripped_prompt = extract_preset_tag(prompt)
            if preset_name:
                preset = self.preset_store.get(preset_name)
                if preset:
                    applied = apply_preset_to_generation(stripped_prompt, preset, width=img_width, height=img_height)
                    prompt = applied["prompt"]
                    img_width = applied["width"]
                    img_height = applied["height"]
                    if applied.get("params") or applied.get("loras") or applied.get("negative_extra"):
                        event.set_extra("comfy_preset_applied", applied)
                    logger.info(f"[ComfyUI] 指令应用风格预设 #{preset['name']}")

            if not prompt:
                message = "❌ 请输入提示词，例如：/画图 1girl, smile 或 /画图 #预设名 1girl"
                self._remember_draw_failure(event, message, source="用户指令")
                yield event.plain_result(message)
                return

            # 敏感词检查
            prompt_to_check, _ = self._extract_lora_control_tags(prompt)
            passed, sensitive = self._check_sensitive(prompt_to_check, event)
            if not passed:
                tip = "、".join(sensitive[:5])  # 最多显示5个
                extra = f"等 {len(sensitive)} 个" if len(sensitive) > 5 else ""
                message = f"🚫 检测到敏感词：{tip}{extra}，无法生成图片"
                self._remember_draw_failure(
                    event,
                    message,
                    prompt=prompt,
                    source="用户指令",
                )
                yield event.plain_result(message)
                return

            event.set_extra("comfy_draw_source", "用户指令")
            async for result in self.comfyui_txt2img(event, prompt=prompt, img_width=img_width, img_height=img_height, direct_send=direct_send):
                if isinstance(result, str):
                    yield event.plain_result(result)
                else:
                    yield result
                
        except Exception as e:
            logger.error(f"[ComfyUI] 绘图异常: {e}")
            logger.error(traceback.format_exc())
            message = f"❌ 执行出错：{str(e)[:50]}"
            self._remember_draw_failure(
                event,
                message,
                prompt=self._extract_command_prompt(event),
                source="用户指令",
            )
            yield event.plain_result(message)
    @filter.command("comfy帮助")
    async def cmd_comfyui_help(self, event: AstrMessageEvent):
        allowed, reason = self._check_access(event)
        if not allowed:
            yield event.plain_result(reason)
            return
        
        gid = self._get_group_id(event)
        policy = self._get_policy_for_event(event)
        user_id = str(event.get_sender_id())
        is_admin = user_id in self.admin_user_ids
        
        tips = [
            "🎨 ComfyUI_Remix 插件帮助",
            "━━━━━━━━━━━━━━━━━━",
            "",
            "【基础指令】",
            "  /画图 <提示词> [宽x高]   生成图片（转发模式），如 /画图 1girl 832x1216",
            "  /画图no <提示词> [宽x高] 生成图片（直发模式）",
            "  /反推              对图（或引用的图）反推 Danbooru tag，按 14 类分组",
            "  /图生图 [力度] [描述] 对图（或引用的图）重绘一版",
            "  /comfy帮助         显示此帮助",
            "",
            "【LLM 模式】",
            "  直接对话：'帮我画一个可爱的猫娘'",
            ""
        ]
        
        if is_admin:
            tips.extend([
                "【管理员指令】 👑",
                "  /comfy_ls              列出所有工作流",
                "  /comfy_use <序号>      切换工作流",
                "  /comfy_model list     列出兼容模型；用数字序号切换",
                "  /comfy_save            导入新工作流",
                "  /comfy_add             步数覆盖（按节点ID）",
                "  /comfy_lock on|off     切换全局锁定",
                "  /comfy_wl              群白名单管理",
                "  /违禁级别              设置群敏感度",
                "  /comfy_start           启动本机 ComfyUI（需配置 comfyui_process）",
                "  /comfy_stop            关闭本机 ComfyUI",
                "  /comfy_status          查看 ComfyUI 运行状态",
                ""
            ])
        
        # 状态信息
        tips.append("━━━━━━━━━━━━━━━━━━")
        tips.append(f"📍 当前位置：{'群聊 ' + gid if gid else '私聊'}")
        tips.append(f"🔒 违禁级别：{policy}")
        tips.append(f"⏱️ 冷却时间：{self.cooldown_seconds} 秒")
        tips.append(f"🔐 全局锁定：{'开启' if self.lockdown else '关闭'}")
        if is_admin:
            tips.append(f"👑 身份：管理员")
            tips.append(f"📂 数据目录：{self.data_dir}")
        
        yield event.plain_result("\n".join(tips))
    @filter.command("违禁级别", alias={"banlevel", "敏感级别"})
    async def cmd_set_policy(self, event: AstrMessageEvent):
        allowed, reason = self._check_access(event)
        if not allowed:
            yield event.plain_result(reason)
            return
        
        if not self._is_group_message(event):
            yield event.plain_result("⚠️ 该指令仅支持在群聊中使用")
            return

        # 检查管理员权限
        user_id = str(event.get_sender_id())
        if user_id not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可修改违禁级别")
            return

        full_msg = event.message_str.strip()
        parts = full_msg.split()
        gid = self._get_group_id(event) or "未知"

        if len(parts) == 1:
            current = self.group_policies.get(gid, self.default_group_policy)
            yield event.plain_result(
                f"📊 本群当前违禁级别：{current}\n"
                f"━━━━━━━━━━━━━━\n"
                f"可选级别：\n"
                f"  none - 不过滤\n"
                f"  lite - 轻度过滤\n"
                f"  full - 完全过滤\n"
                f"━━━━━━━━━━━━━━\n"
                f"用法：/违禁级别 <级别>"
            )
            return

        level = parts[1].lower()
        if level not in self.policies:
            yield event.plain_result("❌ 无效级别，可选：none / lite / full")
            return

        self.group_policies[gid] = level
        logger.info(f"[ComfyUI] 群 {gid} 违禁级别已设为 {level}（操作者：{user_id}）")
        yield event.plain_result(f"✅ 已将本群违禁级别设置为：{level}")

    @filter.command("comfy_lock", alias={"全局锁定", "锁图", "绘图锁定"})
    async def cmd_comfy_lock(self, event: AstrMessageEvent):
        """管理员动态切换全局锁定状态"""
        user_id = str(event.get_sender_id())
        if user_id not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可切换全局锁定")
            return

        if not self.lockdown_command_enabled:
            yield event.plain_result("⚠️ 锁定命令开关已关闭，请在插件配置中启用 control.lockdown_command_enabled")
            return

        args = event.message_str.split()
        action = args[1].lower() if len(args) > 1 else "status"

        if action in ("status", "状态", "查询"):
            yield event.plain_result(
                "🔐 全局锁定状态\n"
                "━━━━━━━━━━━━━━━━━━\n"
                f"当前: {'开启' if self.lockdown else '关闭'}\n"
                f"命令开关: {'开启' if self.lockdown_command_enabled else '关闭'}\n"
                "用法: /comfy_lock on|off|status"
            )
            return

        if action in ("on", "true", "1", "enable", "start", "开启"):
            self.lockdown = True
            logger.warning(f"[ComfyUI] 管理员 {user_id} 通过命令开启全局锁定")
            yield event.plain_result("🔒 已开启全局锁定：当前仅超级管理员可用绘图功能")
            return

        if action in ("off", "false", "0", "disable", "stop", "关闭"):
            self.lockdown = False
            logger.info(f"[ComfyUI] 管理员 {user_id} 通过命令关闭全局锁定")
            yield event.plain_result("🔓 已关闭全局锁定：恢复正常访问控制")
            return

        yield event.plain_result("❌ 参数无效，用法：/comfy_lock on|off|status")

    def _get_comfy_process_manager(self):
        """懒加载 ComfyUI 进程管理器（老实例或加载失败时兜底重试）。"""
        mgr = getattr(self, "comfy_process", None)
        if mgr is not None:
            return mgr
        try:
            try:
                from .comfyui_process import ComfyUIProcessManager
            except ImportError:
                from comfyui_process import ComfyUIProcessManager
            log_dir = Path(getattr(self, "data_dir", PLUGIN_DIR)) / "logs"
            mgr = ComfyUIProcessManager(self.config, log_dir=log_dir)
            self.comfy_process = mgr
            return mgr
        except Exception as e:
            logger.error(f"[ComfyUI] ❌ 进程管理器加载失败: {e}")
            return None

    @filter.command("comfy_start", alias={"comfy启动", "启动comfyui"})
    async def cmd_comfy_start(self, event: AstrMessageEvent):
        """管理员通过 QQ 指令启动本机 ComfyUI"""
        user_id = str(event.get_sender_id())
        if user_id not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可启动 ComfyUI")
            return
        mgr = self._get_comfy_process_manager()
        if mgr is None:
            yield event.plain_result("❌ 进程管理模块不可用，请查看插件日志")
            return
        logger.info(f"[ComfyUI] 管理员 {user_id} 请求通过 QQ 指令启动 ComfyUI")
        try:
            msg = await mgr.start()
        except Exception as e:
            logger.error(f"[ComfyUI] ❌ 启动 ComfyUI 失败: {e}")
            yield event.plain_result(f"❌ 启动 ComfyUI 失败：{e}")
            return
        logger.info(f"[ComfyUI] ✅ 管理员 {user_id} 启动 ComfyUI：{msg}")
        yield event.plain_result(msg)

    @filter.command("comfy_stop", alias={"comfy关闭", "关闭comfyui", "停止comfyui"})
    async def cmd_comfy_stop(self, event: AstrMessageEvent):
        """管理员通过 QQ 指令关闭本机 ComfyUI"""
        user_id = str(event.get_sender_id())
        if user_id not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可关闭 ComfyUI")
            return
        mgr = self._get_comfy_process_manager()
        if mgr is None:
            yield event.plain_result("❌ 进程管理模块不可用，请查看插件日志")
            return
        logger.info(f"[ComfyUI] 管理员 {user_id} 请求通过 QQ 指令关闭 ComfyUI")
        try:
            msg = await mgr.stop()
        except Exception as e:
            logger.error(f"[ComfyUI] ❌ 关闭 ComfyUI 失败: {e}")
            yield event.plain_result(f"❌ 关闭 ComfyUI 失败：{e}")
            return
        logger.info(f"[ComfyUI] ✅ 管理员 {user_id} 关闭 ComfyUI：{msg}")
        yield event.plain_result(msg)

    @filter.command("comfy_status", alias={"comfy状态", "ComfyUI状态"})
    async def cmd_comfy_status(self, event: AstrMessageEvent):
        """管理员通过 QQ 指令查看本机 ComfyUI 运行状态"""
        user_id = str(event.get_sender_id())
        if user_id not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可查看 ComfyUI 状态")
            return
        mgr = self._get_comfy_process_manager()
        if mgr is None:
            yield event.plain_result("❌ 进程管理模块不可用，请查看插件日志")
            return
        try:
            text = await mgr.status_text()
        except Exception as e:
            logger.error(f"[ComfyUI] ❌ 查询 ComfyUI 状态失败: {e}")
            yield event.plain_result(f"❌ 查询 ComfyUI 状态失败：{e}")
            return
        yield event.plain_result(text)

    @filter.command("comfy_free", alias={"释放显存", "comfy释放显存"})
    async def cmd_comfy_free(self, event: AstrMessageEvent):
        """管理员主动释放 ComfyUI 显存（POST /free）"""
        if str(event.get_sender_id()) not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可释放显存")
            return
        if not getattr(self, "api", None):
            yield event.plain_result("❌ ComfyUI API 未初始化")
            return
        ok, msg = await self.api.free_vram(unload_models=True, free_memory=True)
        yield event.plain_result(("✅ " if ok else "❌ ") + msg)

    @filter.command("comfy_preset", alias={"风格预设", "画图预设"})
    async def cmd_comfy_preset(self, event: AstrMessageEvent):
        """查看或删除风格预设（群聊可直接用 /画图 #预设名 关键词 调用）"""
        allowed, reason = self._check_access(event)
        if not allowed:
            yield event.plain_result(reason)
            return
        args = (event.message_str or "").split()
        sub = args[1].lower() if len(args) > 1 else "list"
        if sub in ("del", "delete", "rm", "删除"):
            if str(event.get_sender_id()) not in self.admin_user_ids:
                yield event.plain_result("🚫 权限不足，仅管理员可删除风格预设")
                return
            if len(args) < 3:
                yield event.plain_result("❌ 用法：/comfy_preset del <预设名>")
                return
            ok, msg = await asyncio.to_thread(self.preset_store.delete, args[2])
            yield event.plain_result(("✅ " if ok else "❌ ") + msg)
            return
        items = await asyncio.to_thread(self.preset_store.list)
        if not items:
            yield event.plain_result("🎨 当前暂无风格预设；可在 WebUI「文生图」页保存常用风格为预设，群聊用 /画图 #预设名 关键词 调用。")
            return
        lines = [f"🎨 风格预设列表（共 {len(items)} 个）", "━━━━━━━━━━━━━━━━━━"]
        for idx, item in enumerate(items, 1):
            desc = f" — {item['description']}" if item.get("description") else ""
            size_txt = f" [{item['width']}x{item['height']}]" if item.get("width") and item.get("height") else ""
            lines.append(f"  {idx}. #{item['name']}{size_txt}{desc}")
        lines.append("━━━━━━━━━━━━━━━━━━")
        lines.append("用法：/画图 #预设名 <画面描述>")
        yield event.plain_result("\n".join(lines))

    @filter.command("comfy_wl", alias={"白名单", "comfy_whitelist"})
    async def cmd_comfy_wl(self, event: AstrMessageEvent):
        """管理员管理绘图群白名单（list/add/del/clear）"""
        user_id = str(event.get_sender_id())
        if user_id not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可管理白名单")
            return
        
        args = event.message_str.split()
        action = args[1].lower() if len(args) > 1 else "list"
        gid_here = str(self._get_group_id(event) or "")
        
        def _save_whitelist():
            control = self.config.setdefault("control", {})
            control["whitelist_group_ids"] = sorted(self.whitelist_group_ids)
            save = getattr(self.config, "save_config", None)
            if callable(save):
                save()
        
        def _parse_ids(tokens):
            ids = []
            for t in tokens:
                for part in str(t).replace("，", " ").replace(",", " ").split():
                    if part.isdigit():
                        ids.append(part)
            return ids
        
        if action in ("list", "状态", "查询", "show"):
            groups = sorted(self.whitelist_group_ids)
            if not groups:
                yield event.plain_result("🏠 群白名单为空（所有群不可用绘图，管理员可绕过）")
                return
            rows = ["🏠 群白名单（共 %d 个）" % len(groups), "━━━━━━━━━━━━━━━━━━"]
            for i, g in enumerate(groups, 1):
                rows.append(f"  {i}. {g}" + ("（本群）" if g == gid_here else ""))
            rows.append("用法: /comfy_wl add|del [群号...] ，/comfy_wl clear")
            yield event.plain_result("\n".join(rows))
            return
        
        if action in ("add", "添加", "加入"):
            ids = _parse_ids(args[2:])
            if not ids:
                if gid_here:
                    ids = [gid_here]
                else:
                    yield event.plain_result("❌ 请提供群号，用法：/comfy_wl add 群号1 群号2 ...（群内使用可不填，默认本群）")
                    return
            added = [i for i in ids if i not in self.whitelist_group_ids]
            for i in added:
                self.whitelist_group_ids.add(i)
            _save_whitelist()
            logger.info(f"[ComfyUI] 管理员 {user_id} 添加群白名单: {added}")
            if added:
                yield event.plain_result("✅ 已加入白名单：" + "、".join(added) + f"（现共 {len(self.whitelist_group_ids)} 个群）")
            else:
                yield event.plain_result("ℹ️ 这些群已在白名单中：" + "、".join(ids))
            return
        
        if action in ("del", "remove", "rm", "删除", "移除"):
            ids = _parse_ids(args[2:])
            if not ids:
                if gid_here:
                    ids = [gid_here]
                else:
                    yield event.plain_result("❌ 请提供群号，用法：/comfy_wl del 群号1 ...（群内使用可不填，默认本群）")
                    return
            removed = [i for i in ids if i in self.whitelist_group_ids]
            for i in removed:
                self.whitelist_group_ids.discard(i)
            _save_whitelist()
            logger.info(f"[ComfyUI] 管理员 {user_id} 移除群白名单: {removed}")
            if removed:
                yield event.plain_result("✅ 已移出白名单：" + "、".join(removed) + f"（现共 {len(self.whitelist_group_ids)} 个群）")
            else:
                yield event.plain_result("ℹ️ 这些群本就不在白名单中：" + "、".join(ids))
            return
        
        if action in ("clear", "清空"):
            self.whitelist_group_ids.clear()
            _save_whitelist()
            logger.warning(f"[ComfyUI] 管理员 {user_id} 清空了群白名单")
            yield event.plain_result("✅ 白名单已清空（管理员仍可绕过白名单使用）")
            return
        
        yield event.plain_result("❌ 参数无效，用法：/comfy_wl list|add|del|clear [群号...]")
    @filter.command("comfy_ls")
    async def cmd_comfy_list(self, event: AstrMessageEvent):
        """列出当前所有可用工作流"""
        user_id = str(event.get_sender_id())
        if user_id not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可查看工作流列表")
            return

        if not self.workflow_dir.exists():
            yield event.plain_result("❌ 工作流目录不存在")
            return

        # 排除辅助文件与插件自带模板工作流
        files = self._selectable_workflow_names()
    
        if not files:
            yield event.plain_result("📂 目录中没有工作流文件")
            return

        current_file = self.api.wf_filename if self.api else "未知"
    
        msg = ["📂 可用工作流列表", "━━━━━━━━━━━━━━━━━━"]
    
        for i, f in enumerate(files, 1):
            stem = Path(f).stem
            sidecar = self.workflow_dir / f"{stem}.steps.json"
        
            # 检查是否有步数覆盖（新格式：按节点ID存储）
            steps_info = ""
            if sidecar.exists():
                try:
                    with open(sidecar, "r", encoding="utf-8") as sf:
                        data = json.load(sf)
                        if data and isinstance(data, dict):
                            count = len(data)
                            steps_info = f" [覆盖:{count}项]"
                except Exception:
                    pass
        
            if f == current_file:
                msg.append(f"✅ {i}. {f}{steps_info} (当前)")
            else:
                msg.append(f"   {i}. {f}{steps_info}")
    
        msg.append("")
        if current_file and current_file not in files:
            msg.append(f"📌 当前工作流：{current_file}（插件自带模板，不参与编号）")
            msg.append("")
        msg.append("━━━━━━━━━━━━━━━━━━")
        msg.append("切换：/comfy_use <序号>")
        msg.append("覆盖：/comfy_add <节点ID> <步数>")
        msg.append("查看：/comfy_add list")
    
        yield event.plain_result("\n".join(msg))

    @filter.command("comfy_use")
    async def cmd_comfy_use(self, event: AstrMessageEvent):
        """切换工作流"""
        user_id = str(event.get_sender_id())
        if user_id not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可切换工作流")
            return

        args = event.message_str.split()
        if len(args) < 2:
            yield event.plain_result(
                "❌ 参数不足\n"
                "用法：/comfy_use <序号> [正面ID] [负面ID] [输出ID]\n"
                "示例：/comfy_use 1 6 7 9"
            )
            return

        try:
            # 与 /comfy_ls 共用同一份列表，排除辅助文件与插件自带模板
            files = self._selectable_workflow_names()
        
            index = int(args[1])
            if not (1 <= index <= len(files)):
                yield event.plain_result(f"❌ 序号错误，请输入 1 到 {len(files)} 之间的数字")
                return
            filename = files[index - 1]
        except ValueError:
            yield event.plain_result("❌ 请输入有效的数字序号")
            return
        except Exception as e:
            yield event.plain_result(f"❌ 查找工作流失败: {e}")
            return

        inp_id = args[2] if len(args) > 2 else None
        neg_id = args[3] if len(args) > 3 else None
        out_id = args[4] if len(args) > 4 else None

        if not self.api:
            yield event.plain_result("❌ ComfyUI API 未初始化")
            return

        exists, msg = self.api.reload_config(
            filename, 
            input_id=inp_id, 
            neg_node_id=neg_id,
            output_id=out_id
        )
        
        status = "✅" if exists else "⚠️"
        logger.info(f"[ComfyUI] 管理员 {user_id} 切换工作流: {filename}")
        yield event.plain_result(f"{status} {msg}")

    @filter.command("comfy_model")
    async def cmd_comfy_model(self, event: AstrMessageEvent):
        """按当前工作流的加载器类型列出并切换 UNet/Checkpoint 模型。"""
        user_id = str(event.get_sender_id())
        if user_id not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可查看或切换模型")
            return
        if not self.api:
            yield event.plain_result("❌ ComfyUI API 未初始化")
            return

        args = event.message_str.split()
        user_args = args[1:]
        show_list = not user_args or user_args[0].casefold() in ("list", "ls", "列表")

        context = await self.api.get_model_switch_context()
        loaders = context.get("loaders", [])
        if not loaders:
            yield event.plain_result(context.get("error", "当前工作流没有可用的模型加载器"))
            return
        if not show_list:
            try:
                if len(loaders) == 1 and len(user_args) == 1:
                    loader_index, model_index = 1, int(user_args[0])
                elif len(loaders) > 1 and len(user_args) == 2:
                    loader_index, model_index = int(user_args[0]), int(user_args[1])
                else:
                    raise ValueError("usage")
            except ValueError:
                yield event.plain_result("❌ 单加载器：/comfy_model <模型序号>；多加载器：/comfy_model <加载器序号> <模型序号>")
                return
            if not (1 <= loader_index <= len(loaders)):
                yield event.plain_result(f"❌ 加载器序号应为 1 到 {len(loaders)}")
                return
            loader = loaders[loader_index - 1]
            options = loader.get("options", [])
            if not (1 <= model_index <= len(options)):
                yield event.plain_result(f"❌ 模型序号应为 1 到 {len(options)}；请先用 /comfy_model list 查看")
                return
            ok, message = await self.api.set_workflow_model(loader["node_id"], options[model_index - 1])
            if ok:
                logger.info(f"[ComfyUI] 管理员 {user_id} 切换模型：workflow={context.get('workflow')} node={loader['node_id']} model={options[model_index - 1]}")
            yield event.plain_result(("✅ " if ok else "❌ ") + message)
            return

        lines = [f"🧩 当前工作流：{context.get('workflow', self.api.wf_filename)}"]
        lines.append("家族类型由工作流/模型名称标记推断；未知类型会展示完整候选，仍以 ComfyUI 实际兼容性为准。")
        for loader_index, loader in enumerate(loaders, 1):
            title = loader.get("title") or f"{loader.get('model_type')}加载器"
            family = loader.get("family", "unknown")
            lines.append(f"\n{loader_index}. {title}（节点 {loader['node_id']}，{loader['model_type']}，类型 {family}）")
            if loader.get("current") and loader['current'] not in loader.get("options", []):
                lines.append(f"   当前模型（不在兼容候选内）：{loader['current']}")
            if loader.get("error"):
                lines.append(f"   ⚠️ {loader['error']}")
                continue
            if loader.get("filtered") and loader.get("unknown_count"):
                lines.append(f"   注：隐藏 {loader['unknown_count']} 个无法从名称识别类型的候选。")
            for model_index, model_name in enumerate(loader.get("options", []), 1):
                current = " ← 当前" if model_name == loader.get("current") else ""
                lines.append(f"   {model_index}. {model_name}{current}")
        if len(loaders) == 1:
            lines.append("\n切换：/comfy_model <模型序号>")
        else:
            lines.append("\n切换：/comfy_model <加载器序号> <模型序号>")
        yield event.plain_result("\n".join(lines))

    @filter.command("comfy_redraw", alias={"图生图", "comfy_img2img"})
    async def cmd_comfy_redraw(self, event: AstrMessageEvent):
        """图生图：把一张图作为画布，交给当前工作流重绘"""
        draw_source = "指令图生图"
        allowed, reason = self._check_access(event)
        if not allowed:
            yield reason
            return

        if not getattr(self, "api", None):
            yield event.plain_result("❌ ComfyUI 服务未连接，请检查配置")
            return

        images = await self._collect_event_images(event)
        image_comp = images[0] if images else None
        if image_comp is None:
            yield event.plain_result(
                "❌ 没有检测到图片\n"
                "用法：**同一条消息**里发送 图片 + /comfy_redraw [重绘力度0~1] [画面描述]，"
                "或**引用**一张图再发指令\n"
                "示例：/comfy_redraw 0.6 冬季服装，雪景（描述可省略，力度默认 0.55；"
                "0 = 不重绘直接按描述生成，1 = 完全重画）"
            )
            return

        strict_native = False
        strict_ids = []
        try:
            target_fn = getattr(self.api, "native_img2img_targets", None)
            if callable(target_fn):
                native_info = await asyncio.to_thread(target_fn)
                if isinstance(native_info, dict):
                    strict_native = bool(native_info.get("strict")) and bool(native_info.get("native"))
                    strict_ids = [str(x) for x in (native_info.get("targets") or [])]
        except Exception as exc:
            logger.warning(f"[ComfyUI] 检查严格原生图生图工作流失败: {exc}")

        raw = (event.message_str or "").strip()
        tokens = raw.split()
        denoise = 0.55
        lora_selections = None
        prompt = ""
        # 严格原生图生图：工作流自带提示词/重绘力度/seed 等参数，本次命令附加的描述、
        # 重绘力度和 LoRA 都不参与提交与校验，上传图也保持原图不做缩放。
        if not strict_native:
            if tokens and re.fullmatch(r"0*\.[0-9]+|1\.0*|[01]", tokens[0]):
                try:
                    val = float(tokens[0])
                    if 0.0 <= val <= 1.0:
                        denoise = val
                        tokens = tokens[1:]
                except ValueError:
                    pass
            prompt = " ".join(tokens).strip()
            if prompt:
                prompt, lora_selections = self._extract_lora_control_tags(prompt)
                passed, sensitive = self._check_sensitive(prompt, event)
                if not passed:
                    tip = "、".join(sensitive[:5])
                    logger.warning(f"[ComfyUI] 用户 {event.get_sender_id()} 触发敏感词: {tip}")
                    yield event.plain_result(f"🚫 检测到敏感词：{tip}，无法生成")
                    return
                prompt = await self._englishize_prompt(event, prompt)
                prompt = self._sanitize_positive_prompt(prompt)
        else:
            denoise = None

        ok, remain = self._check_cooldown(event)
        if not ok:
            yield event.plain_result(f"⏱️ 冷却中，请在 {remain} 秒后重试")
            return

        try:
            local_path = await image_comp.convert_to_file_path()
        except Exception as e:
            logger.warning(f"[ComfyUI] 图生图读取图片失败: {e}")
            yield event.plain_result(f"❌ 图片读取失败: {str(e)[:60]}")
            return

        prepared = str(local_path)
        tmp_path = None
        try:
            if HAS_PIL and not strict_native:
                with PILImage.open(local_path) as im:
                    im = im.convert("RGB")
                    w, h = im.size
                    max_side = max(w, h)
                    if max_side > 1536:
                        scale = 1536 / max_side
                        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), PILImage.LANCZOS)
                    tmp_path = self.data_dir / f"redraw_input_{uuid.uuid4().hex[:12]}.png"
                    im.save(tmp_path, "PNG")
                    prepared = str(tmp_path)
        except Exception as e:
            logger.warning(f"[ComfyUI] 图片预处理失败，按原图上传: {e}")

        logger.info(
            f"[ComfyUI] 🖌️ 图生图开始 | 用户: {event.get_sender_id()} | "
            + ("严格原生图生图（仅替换节点 " + "、".join(strict_ids) + "，沿用工作流提示词/重绘力度）" if strict_native else f"denoise={denoise} | Prompt: {(prompt or '')[:50]}")
        )
        qq_queue_task_id = self._qq_job_start(
            event,
            "qq_img2img",
            prompt=prompt or "",
            workflow=str(getattr(self.api, "wf_filename", "") or ""),
            denoise=denoise,
        )
        try:
            img_data, error_msg, generation_metadata = await self.api.generate_img2img(
                prompt, prepared, denoise=denoise, lora_selections=lora_selections, return_metadata=True,
                cancel_event=self._qq_job_cancel_event(qq_queue_task_id),
            )
        except Exception as exc:
            self._qq_job_finish(qq_queue_task_id, ok=False, error=f"图生图失败: {str(exc)[:200]}")
            raise
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        self._qq_job_finish(
            qq_queue_task_id,
            ok=bool(img_data),
            error=str(error_msg or "图生图失败"),
            message="图生图完成",
            **self._qq_job_meta_fields(generation_metadata),
        )
        if not img_data:
            logger.error(f"[ComfyUI] 图生图失败: {error_msg}")
            yield event.plain_result(f"❌ 图生图失败：{error_msg}")
            return

        img_filename = f"{uuid.uuid4()}.png"
        img_path = self.output_dir / img_filename
        await asyncio.to_thread(img_path.write_bytes, img_data)
        logger.info(f"[ComfyUI] ✅ 图生图已保存: {img_filename}")
        self._spawn_task(
            self._record_generation(
                img_filename, prompt or "（无描述，直接重绘）", draw_source, lora_selections, event,
                models=(generation_metadata or {}).get("models", []),
            )
        )
        self._clear_draw_failures(event)
        image_component = Image.fromFileSystem(str(img_path))
        self_id = self._get_self_id_int(event)
        if self_id is None:
            yield event.chain_result([image_component])
            return
        forward_node = Node(
            user_id=self_id,
            nickname="ComfyUI",
            content=[image_component],
        )
        yield event.chain_result([forward_node])
    async def _collect_event_images(self, event: AstrMessageEvent, quoted: bool = True) -> list:
        """收集本消息与被引用（回复）消息里的图片组件，供反推 / 图生图共用。

        引用消息的图片在 OneBot 适配器里会被放进 ``Reply.chain``；若该平台只给
        了消息 ID，退化为调用 AstrBot 的引用解析工具取图片引用。
        """
        components = list(getattr(event.message_obj, "message", None) or [])
        images = [comp for comp in components if type(comp).__name__ == "Image"]
        if not quoted or images:
            return images

        for comp in components:
            if type(comp).__name__ != "Reply":
                continue
            for inner in (getattr(comp, "chain", None) or []):
                if type(inner).__name__ == "Image":
                    images.append(inner)

        if images:
            return images

        try:
            from astrbot.core.utils.quoted_message import extract_quoted_message_images

            refs = await extract_quoted_message_images(event)
        except Exception as exc:
            logger.debug(f"[ComfyUI] 引用图片解析不可用: {exc}")
            refs = []
        for ref in refs or []:
            try:
                images.append(Image(file=str(ref)))
            except Exception:
                continue
        return images

    # 单条聊天消息的长度上限（QQ 单条约 1300 字上限）；超长结果按行切分成多条消息连续发出，
    # 保证全部 tag 都能到达聊天窗口，不再降级成「只看分类数量」。
    _TAG_REVERSE_CHUNK_LIMIT = 1300

    @staticmethod
    def _format_tag_reverse(payload: dict) -> str:
        """把反推结果排成聊天可读的分段文本；始终输出全部 tag，不做截断。"""
        categories = payload.get("categories") or []
        tags = payload.get("tags") or []
        elapsed = payload.get("elapsed")
        workflow = payload.get("workflow") or ""
        head = f"🏷️ 反推完成 · {len(tags)} 个 tag"
        if isinstance(elapsed, (int, float)):
            head += f" · {elapsed:.1f} 秒"
        if workflow:
            head += f" · {workflow}"
        lines = [head, "━━━━━━━━━━━━━━━━━━"]

        body = []
        for item in categories:
            item_tags = item.get("tags") or []
            if not item_tags:
                continue
            body.append(f"{item.get('label', '')}({len(item_tags)})")
            body.append("  " + ", ".join(str(tag) for tag in item_tags))

        if not body:
            lines.append("（没有识别到 tag）")
            return "\n".join(lines)

        return "\n".join(lines + body)

    @classmethod
    def _split_chat_text(cls, text: str, limit: int = 0) -> list:
        """按行把长文本切成多条消息，尽量不拆散单个 tag 行。"""
        limit = limit or cls._TAG_REVERSE_CHUNK_LIMIT
        text = text or ""
        if limit <= 0 or len(text) <= limit:
            return [text] if text else []

        chunks = []
        buf = ""
        for line in text.split("\n"):
            while len(line) > limit:
                if buf:
                    chunks.append(buf)
                    buf = ""
                # 优先在 tag 之间的 ", " 处断开，避免把一个 tag 切成两半；
                # 找不到合适断点再硬切，保证拼回后与原文完全一致。
                cut = line.rfind(", ", 0, max(1, limit - 2))
                if cut >= limit // 2:
                    chunks.append(line[: cut + 2])
                    line = line[cut + 2 :]
                else:
                    chunks.append(line[:limit])
                    line = line[limit:]
            if not buf:
                buf = line
            elif len(buf) + 1 + len(line) <= limit:
                buf = f"{buf}\n{line}"
            else:
                chunks.append(buf)
                buf = line
        if buf:
            chunks.append(buf)
        return [chunk for chunk in chunks if chunk]

    @filter.command("反推", alias={"comfy_tag", "反推tag", "taging"})
    async def cmd_tag_reverse(self, event: AstrMessageEvent):
        """反推 tag：对消息里的图片（或引用消息里的图片）跑反推工作流，返回分类 tag"""
        allowed, reason = self._check_access(event)
        if not allowed:
            yield event.plain_result(reason)
            return

        if not getattr(self, "api", None):
            yield event.plain_result("❌ ComfyUI 服务未连接，请检查配置")
            return

        images = await self._collect_event_images(event)
        if not images:
            yield event.plain_result(
                "❌ 没有检测到图片\n"
                "用法：**同一条消息**里发送 图片 + /反推，或**引用**一张图再发 /反推\n"
                "反推会用当前配置的反推工作流（默认 wd_reverse_api.json）识别 Danbooru tag 并按 14 类分组"
            )
            return

        ok, remain = self._check_cooldown(event)
        if not ok:
            yield event.plain_result(f"⏱️ 冷却中，请在 {remain} 秒后重试")
            return

        image_comp = images[0]
        try:
            local_path = await image_comp.convert_to_file_path()
        except Exception as e:
            logger.warning(f"[ComfyUI] 反推读取图片失败: {e}")
            yield event.plain_result(f"❌ 图片读取失败: {str(e)[:60]}")
            return

        prepared = str(local_path)
        tmp_path = None
        try:
            if HAS_PIL:
                with PILImage.open(local_path) as im:
                    im = im.convert("RGB")
                    w, h = im.size
                    max_side = max(w, h)
                    if max_side > 1536:
                        scale = 1536 / max_side
                        im = im.resize(
                            (max(1, int(w * scale)), max(1, int(h * scale))),
                            PILImage.LANCZOS,
                        )
                    tmp_path = self.data_dir / f"tag_reverse_input_{uuid.uuid4().hex[:12]}.png"
                    im.save(tmp_path, "PNG")
                    prepared = str(tmp_path)
        except Exception as e:
            logger.warning(f"[ComfyUI] 反推图片预处理失败，按原图上传: {e}")

        logger.info(f"[ComfyUI] 🏷️ 反推开始 | 用户: {event.get_sender_id()}")
        qq_queue_task_id = self._qq_job_start(event, "qq_tag_reverse")
        try:
            payload, error = await self.api.generate_tag_reverse(
                prepared, cancel_event=self._qq_job_cancel_event(qq_queue_task_id)
            )
        except Exception as exc:
            self._qq_job_finish(qq_queue_task_id, ok=False, error=f"反推失败: {str(exc)[:200]}")
            raise
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        self._qq_job_finish(
            qq_queue_task_id, ok=bool(payload), error=str(error or "反推失败"), message="反推完成"
        )
        if not payload:
            logger.error(f"[ComfyUI] 反推失败: {error}")
            yield event.plain_result(f"❌ 反推失败：{error}")
            return

        logger.info(
            f"[ComfyUI] ✅ 反推完成 | 用户: {event.get_sender_id()} "
            f"| tags={len(payload.get('tags') or [])}"
        )
        for chunk in self._split_chat_text(self._format_tag_reverse(payload)):
            yield event.plain_result(chunk)

    @filter.command("comfy_save")
    async def cmd_comfy_save(self, event: AstrMessageEvent):
        """保存/导入工作流"""
        user_id = str(event.get_sender_id())
        if user_id not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可导入工作流")
            return

        full_text = event.message_str
        content = full_text.split(maxsplit=2)
        
        if len(content) < 3:
            yield event.plain_result(
                "❌ 参数不足\n"
                "用法：/comfy_save <文件名> <JSON内容>\n"
                "示例：/comfy_save my_workflow.json {\"1\":{...}}"
            )
            return
        
        filename = str(content[1] or "").strip()
        json_str = content[2]

        if not filename.endswith(".json"):
            filename += ".json"
        if (not filename or len(filename) > 128 or filename != Path(filename).name
                or "/" in filename or "\\" in filename or ".." in filename
                or filename.startswith(".") or any(ord(ch) < 32 for ch in filename)
                or self._is_workflow_aux_file(filename)):
            yield event.plain_result("❌ 工作流文件名无效：仅支持当前目录下的 .json 文件")
            return

        try:
            json_str = json_str.replace(chr(96) * 3 + "json", "").replace(chr(96) * 3, "").strip()
            json_data = json.loads(json_str)
        except json.JSONDecodeError as e:
            yield event.plain_result(f"❌ JSON 解析失败：{str(e)[:50]}")
            return

        shape_error = self._page_validate_workflow_shape(json_data)
        if shape_error:
            yield event.plain_result(f"❌ 工作流格式无效：{shape_error}")
            return

        save_path = self.workflow_dir / filename

        backup_label = ""
        if save_path.exists():
            try:
                backup = await self._page_backup_workflow(save_path, getattr(self, "api", None))
            except Exception as e:
                yield event.plain_result(f"❌ 原工作流备份失败，已取消保存：{e}")
                return
            if backup is None:
                yield event.plain_result("❌ 原工作流备份失败，已取消保存")
                return
            backup_label = chr(10) + "备份：" + backup.name

        tmp_path = save_path.with_name(f".{save_path.name}.{uuid.uuid4().hex}.tmp")
        try:
            tmp_path.write_text(json.dumps(json_data, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, save_path)
            self._auto_update_schema()
            logger.info(f"[ComfyUI] 管理员 {user_id} 导入工作流: {filename}")
            message_lines = [
                "✅ 保存成功！",
                "文件：" + filename + backup_label,
                "使用 /comfy_ls 查看列表",
            ]
            yield event.plain_result(chr(10).join(message_lines))
        except Exception as e:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            yield event.plain_result(f"❌ 保存失败: {e}")

    @filter.command("comfy_add")
    async def cmd_comfy_add(self, event: AstrMessageEvent):
        """给当前工作流的指定节点绑定步数覆盖"""
    
        # 权限检查
        user_id = str(event.get_sender_id())
        if user_id not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可设置步数覆盖")
            return
    
        # 检查 API
        if not self.api:
            yield event.plain_result("❌ ComfyUI API 未初始化")
            return
    
        # 解析参数
        args = event.message_str.split()
    
        # 无参数：显示帮助
        if len(args) < 2:
            yield event.plain_result(
                "📝 步数覆盖设置（按节点ID）\n"
                "━━━━━━━━━━━━━━━━━━\n"
                "用法：\n"
                "  /comfy_add <节点ID> <步数>      单个设置\n"
                "  /comfy_add <ID1> <步数1> <ID2> <步数2>  批量设置\n"
                "  /comfy_add <节点ID> off         取消单个\n"
                "  /comfy_add list                 查看当前覆盖\n"
                "  /comfy_add clear                清空所有覆盖\n"
                "━━━━━━━━━━━━━━━━━━\n"
                "示例：\n"
                "  /comfy_add 3839 20              节点3839设为20步\n"
                "  /comfy_add 3839 20 4521 50      同时设置两个节点\n"
                "━━━━━━━━━━━━━━━━━━\n"
                "💡 节点ID可在工作流JSON中查找 ParameterBreak 节点"
            )
            return
    
        sub_cmd = args[1].lower()
    
        # 子命令：list
        if sub_cmd == "list":
            async for result in self._comfy_add_list(event):
                yield result
            return
    
        # 子命令：clear
        if sub_cmd == "clear":
            async for result in self._comfy_add_clear(event):
                yield result
            return
    
        # 正常流程：解析 <节点ID> <步数> 对
        params = args[1:]
    
        if len(params) % 2 != 0:
            yield event.plain_result("❌ 参数格式错误，需要成对输入：<节点ID> <步数>")
            return
    
        # 获取当前工作流的 sidecar 路径
        current_file = self.api.wf_filename
        stem = Path(current_file).stem
        sidecar_path = self.workflow_dir / f"{stem}.steps.json"
    
        # 读取现有配置
        existing = {}
        if sidecar_path.exists():
            try:
                with open(sidecar_path, "r", encoding="utf-8") as f:
                    existing = json.load(f)
            except Exception:
                existing = {}
    
        # 解析并更新
        changes = []
        removes = []
    
        for i in range(0, len(params), 2):
            node_id = params[i]
            value = params[i + 1].lower()
        
            if value in ("off", "0", "del", "delete", "rm", "remove"):
                # 删除该节点的覆盖
                if node_id in existing:
                    del existing[node_id]
                    removes.append(node_id)
            else:
                # 设置步数
                try:
                    steps = int(value)
                    if not (1 <= steps <= 200):
                        yield event.plain_result(f"❌ 步数应在 1-200 之间，节点 {node_id} 的值 {value} 无效")
                        return
                    existing[node_id] = {"steps": steps}
                    changes.append(f"{node_id}:{steps}步")
                except ValueError:
                    yield event.plain_result(f"❌ 无效的步数值：{value}")
                    return
    
        # 保存
        try:
            if existing:
                with open(sidecar_path, "w", encoding="utf-8") as f:
                    json.dump(existing, f, ensure_ascii=False, indent=2)
            else:
                # 如果清空了，删除文件
                if sidecar_path.exists():
                    sidecar_path.unlink()
        
            # 构建反馈消息
            msg_parts = []
            if changes:
                msg_parts.append(f"✅ 已设置: {', '.join(changes)}")
            if removes:
                msg_parts.append(f"🗑️ 已移除: {', '.join(removes)}")
        
            msg_parts.append(f"📍 工作流: {current_file}")
        
            logger.info(f"[ComfyUI] 管理员 {user_id} 修改步数覆盖: {current_file} -> {existing}")
            yield event.plain_result("\n".join(msg_parts))
    
        except Exception as e:
            yield event.plain_result(f"❌ 保存失败: {e}")

    async def _comfy_add_list(self, event: AstrMessageEvent):
        """列出当前工作流的步数覆盖"""
    
        current_file = self.api.wf_filename
        stem = Path(current_file).stem
        sidecar_path = self.workflow_dir / f"{stem}.steps.json"
    
        lines = [
            f"📊 当前工作流步数覆盖",
            f"━━━━━━━━━━━━━━━━━━",
            f"📍 工作流: {current_file}",
            ""
        ]
    
        if not sidecar_path.exists():
            lines.append("ℹ️ 暂无步数覆盖配置")
        else:
            try:
                with open(sidecar_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            
                if not data:
                    lines.append("ℹ️ 暂无步数覆盖配置")
                else:
                    lines.append("节点覆盖列表：")
                    for node_id, value in data.items():
                        if isinstance(value, dict):
                            steps = value.get("steps", "?")
                        else:
                            steps = value
                        lines.append(f"  • 节点 {node_id}: {steps} 步")
            except Exception as e:
                lines.append(f"❌ 读取配置失败: {e}")
    
        lines.append("")
        lines.append("━━━━━━━━━━━━━━━━━━")
        lines.append("设置：/comfy_add <节点ID> <步数>")
        lines.append("清空：/comfy_add clear")
    
        yield event.plain_result("\n".join(lines))
    async def _comfy_add_clear(self, event: AstrMessageEvent):
        """清空当前工作流的所有步数覆盖"""
    
        current_file = self.api.wf_filename
        stem = Path(current_file).stem
        sidecar_path = self.workflow_dir / f"{stem}.steps.json"
    
        if not sidecar_path.exists():
            yield event.plain_result(f"ℹ️ {current_file} 本来就没有步数覆盖")
            return
    
        try:
            sidecar_path.unlink()
            user_id = str(event.get_sender_id())
            logger.info(f"[ComfyUI] 管理员 {user_id} 清空步数覆盖: {current_file}")
            yield event.plain_result(f"✅ 已清空 {current_file} 的所有步数覆盖")
        except Exception as e:
            yield event.plain_result(f"❌ 清空失败: {e}")

    @filter.command("当前工作流", alias={"comfy_current", "当前wf"})
    async def cmd_comfy_current(self, event: AstrMessageEvent):
        allowed, reason = self._check_access(event)
        if not allowed:
            yield event.plain_result(reason)
            return
        if str(event.get_sender_id()) not in self.admin_user_ids:
            yield event.plain_result("🚫 权限不足，仅管理员可查看当前工作流")
            return
        api = getattr(self, "api", None)
        if api is None:
            yield event.plain_result("❌ ComfyUI 服务未连接，请先检查插件配置")
            return
        current_file = api.wf_filename or "未配置"
        input_id = api.input_id or "未配置"
        node = {}
        auto_note = ""
        try:
            wf = api._load_workflow()
            node = wf.get(str(input_id)) or {}
            if not api._is_positive_text_node(wf, input_id):
                auto_note = "（⚠️ 该节点不是采样器的正向文本节点，出图时会自动纠正）"
        except Exception:
            node = {}
        lines = [
            "🧠 当前 ComfyUI 工作流",
            f"- 文件: {current_file}",
            f"- 正向节点: {input_id}{auto_note}",
            f"- 负面节点: {api.neg_node_id or '未配置（自动识别）'}",
            f"- 输出节点: {api.output_id or '自动'}",
        ]
        if node:
            text = str((node.get("inputs") or {}).get("text", "")).strip()
            if isinstance((node.get("inputs") or {}).get("text"), list):
                text = "(由上游节点提供，插件不写入)"
            if text:
                lines.append(f"- 该节点当前文本: {text[:80]}")
        yield event.plain_result("\n".join(lines))

    @filter.command("测试lora", alias={"lora_test", "lora测试"})
    async def cmd_lora_test(self, event: AstrMessageEvent):
        allowed, reason = self._check_access(event)
        if not allowed:
            yield event.plain_result(reason)
            return

        if not getattr(self, "api", None):
            yield event.plain_result("❌ ComfyUI 服务未连接，请先检查插件配置")
            return

        try:
            context = self.api.get_lora_runtime_context()
        except Exception as e:
            yield event.plain_result(f"❌ 读取 LoRA 上下文失败: {e}")
            return

        if not context.get("supported"):
            yield event.plain_result("⚠️ 当前工作流未检测到 LoRA 堆节点（Lora Loader / LoraManager）")
            return

        full_msg = (event.message_str or "").strip()
        parts = full_msg.split(None, 1)
        arg_text = parts[1].strip() if len(parts) > 1 else ""

        catalog_entries = list(context.get("catalog", {}).values())
        default_entries = list(context.get("default_active_loras", []))
        workflow_name = getattr(self.api, "wf_filename", "未知")
        scan_roots = context.get("scan_roots", [])
        lora_enabled = "开启" if self.lora_control_enabled else "关闭"

        if not arg_text or arg_text.lower() in ("help", "status", "状态", "帮助"):
            default_names = ", ".join(item.get("display_name", "") for item in default_entries) or "无"
            lines = [
                "🧪 LoRA 测试命令",
                "━━━━━━━━━━━━━━━━━━",
                f"当前工作流: {workflow_name}",
                f"LoRA 控制功能: {lora_enabled}",
                f"已识别 LoRA 数量: {len(catalog_entries)}",
                f"默认启用 LoRA: {default_names}",
            ]
            if scan_roots:
                lines.append("扫描目录:")
                lines.extend(f"- {root}" for root in scan_roots)
            lines.extend(
                [
                    "━━━━━━━━━━━━━━━━━━",
                    "用法示例:",
                    "/测试lora 列表",
                    "/测试lora 列表 菲比",
                    "/测试lora QAQ1121-24:0.8",
                    "/测试lora !clear_defaults, 菲比 鸣潮:0.8@1",
                    '/测试lora <lora picks="!clear_defaults, QAQ1121-24:0.8@1+2">',
                    "说明:",
                    "- @1 / @1+2 表示选该 LoRA 的第 1 个或第 1+2 个触发词候选",
                    "- !clear_defaults 表示本次禁用工作流默认 LoRA",
                    "- 如果用了 @序号，系统会自动注入对应触发词，<pic prompt> 里不要再手抄同一串角色/外观 tags",
                    "- 这个命令只做解析预演，不会真的出图",
                ]
            )
            yield event.plain_result("\n".join(lines))
            return

        arg_lower = arg_text.lower()
        if arg_lower == "列表" or arg_lower.startswith("列表 ") or arg_lower == "list" or arg_lower.startswith("list "):
            keyword = ""
            tokens = arg_text.split(None, 1)
            if len(tokens) > 1:
                keyword = tokens[1].strip()

            if keyword:
                normalized_keyword = self._normalize_lora_key(keyword)
                matched = []
                for entry in catalog_entries:
                    search_fields = [
                        entry.get("display_name", ""),
                        entry.get("workflow_name", ""),
                        entry.get("loader_name", ""),
                        entry.get("model_name", ""),
                    ] + list(entry.get("aliases", []))
                    if any(normalized_keyword in self._normalize_lora_key(value) for value in search_fields if value):
                        matched.append(entry)
            else:
                matched = catalog_entries

            if not matched:
                yield event.plain_result(f"🔍 没找到匹配的 LoRA: {keyword}")
                return

            limit = 20
            lines = [
                "📚 LoRA 列表",
                "━━━━━━━━━━━━━━━━━━",
                f"工作流: {workflow_name}",
                f"匹配数量: {len(matched)}",
            ]
            if len(matched) > limit:
                lines.append(f"仅展示前 {limit} 个结果")
            for entry in matched[:limit]:
                strength_text = self.api._format_lora_strength(entry.get("default_strength", 1.0))
                clip_text = self.api._format_lora_strength(
                    entry.get("default_clip_strength", entry.get("default_strength", 1.0))
                )
                status_text = "默认启用" if entry.get("default_active") else "可选"
                lines.append(
                    f"- {entry.get('display_name')} | {status_text} | 默认强度 {strength_text}/{clip_text}"
                )
                lines.append(
                    f"  触发词: {self._format_lora_trigger_preview(entry, limit=getattr(self.api, 'max_trigger_options_per_lora', 3))}"
                )
            yield event.plain_result("\n".join(lines))
            return

        parse_text = arg_text
        if arg_lower.startswith("解析 "):
            parse_text = arg_text.split(None, 1)[1].strip()
        elif arg_lower.startswith("test "):
            parse_text = arg_text.split(None, 1)[1].strip()

        if "<lora" in parse_text.lower():
            _, parsed = self._extract_lora_control_tags(parse_text)
        else:
            parsed = self._parse_lora_pick_string(parse_text)

        if not parsed:
            yield event.plain_result(
                "❌ 没解析到任何 LoRA 选择\n"
                "示例: /测试lora QAQ1121-24:0.8\n"
                "示例: /测试lora !clear_defaults, 菲比 鸣潮:0.8@1"
            )
            return

        resolved = self.api.resolve_lora_selections(parsed)
        preview_prompt, injected_hints = self.api._inject_selected_lora_prompt_hints(
            "1girl, masterpiece", resolved
        )
        clear_defaults = any(item.get("control") == "clear_defaults" for item in parsed)

        parsed_names = [
            str(item.get("name", "")).strip()
            for item in parsed
            if item.get("control") != "clear_defaults" and str(item.get("name", "")).strip()
        ]
        resolved_names = {
            str(item.get("requested_name", "")).strip()
            for item in resolved
            if item.get("control") != "clear_defaults"
        }
        unresolved_names = [name for name in parsed_names if name not in resolved_names]

        lines = [
            "🧪 LoRA 解析预演",
            "━━━━━━━━━━━━━━━━━━",
            f"工作流: {workflow_name}",
            f"默认 LoRA 处理: {'本次清空' if clear_defaults else '保持默认行为'}",
            f"原始输入: {parse_text}",
            "",
            "解析结果:",
        ]

        for item in parsed:
            if item.get("control") == "clear_defaults":
                lines.append("- !clear_defaults")
                continue
            trigger_indexes = item.get("trigger_indexes", []) or []
            trigger_text = f" @ {'+'.join(map(str, trigger_indexes))}" if trigger_indexes else ""
            lines.append(
                f"- {item.get('name')} | 强度 {item.get('strength')} / {item.get('clip_strength')}{trigger_text}"
            )

        lines.append("")
        lines.append("命中结果:")

        for item in resolved:
            if item.get("control") == "clear_defaults":
                lines.append("- 本次会清空工作流默认 LoRA")
                continue

            strength_text = self.api._format_lora_strength(item.get("strength", 1.0))
            clip_text = self.api._format_lora_strength(item.get("clip_strength", item.get("strength", 1.0)))
            trigger_indexes = item.get("trigger_indexes", []) or []
            trigger_index_text = "+".join(map(str, trigger_indexes)) if trigger_indexes else "无"
            lines.append(
                f"- {item.get('display_name')} | 实际载入名 {item.get('name')} | 强度 {strength_text}/{clip_text} | 触发词编号 {trigger_index_text}"
            )
            selected_hints = item.get("selected_prompt_hints", []) or []
            if selected_hints:
                preview = " | ".join(
                    re.sub(r"\s+", " ", str(text).strip())[:80] + ("…" if len(re.sub(r'\s+', ' ', str(text).strip())) > 80 else "")
                    for text in selected_hints[:3]
                )
                lines.append(f"  注入提示: {preview}")

        if unresolved_names:
            lines.append("")
            lines.append("未命中:")
            lines.extend(f"- {name}" for name in unresolved_names)

        if injected_hints:
            lines.append("")
            lines.append("提示词注入预览:")
            lines.append(f"- {preview_prompt[:300]}{'…' if len(preview_prompt) > 300 else ''}")

        yield event.plain_result("\n".join(lines))

    @filter.command("重绘", alias={"重抽", "reroll"})
    async def cmd_reroll(self, event: AstrMessageEvent):
        full_msg = (event.message_str or "").strip()
        full_msg = re.sub(r'\[At:\d+\]\s*', '', full_msg).strip()
        parts = full_msg.split(None, 1)
        prompt = parts[1].strip() if len(parts) > 1 else ""
        if not prompt:
            yield event.plain_result("📖 用法: /重绘 <提示词>\n示例: /重绘 1girl, silver hair, cinematic lighting")
            return
        async for result in self._handle_paint_logic(event, direct_send=True):
            yield result

    @filter.command("画图", alias={"绘画"})
    async def cmd_paint(self, event: AstrMessageEvent):
        async for result in self._handle_paint_logic(event, direct_send=False):
            yield result

    @filter.command("画图no")
    async def cmd_paint_no(self, event: AstrMessageEvent):
        async for result in self._handle_paint_logic(event, direct_send=True):
            yield result

    # ====== 辅助方法 ======
    def _is_group_message(self, event: AstrMessageEvent) -> bool:
        mt = getattr(event, "message_type", None)
        if mt is not None:
            return mt == "group"
        try:
            if hasattr(event, "get_group_id"):
                gid = event.get_group_id()
                if gid:
                    return True
            gid_attr = getattr(event, "group_id", None)
            return gid_attr is not None
        except Exception:
            return False

    def _get_group_id(self, event: AstrMessageEvent):
        if not self._is_group_message(event):
            return None
        getters = [
            lambda e: e.get_group_id() if hasattr(e, "get_group_id") else None,
            lambda e: getattr(e, "group_id", None),
            lambda e: getattr(getattr(e, "scene", None), "group_id", None),
        ]
        for g in getters:
            try:
                gid = g(event)
                if gid:
                    return str(gid)
            except Exception:
                continue
        return None

    def _get_self_id(self, event: AstrMessageEvent):
        getters = [
            lambda e: e.get_self_id() if hasattr(e, "get_self_id") else None,
            lambda e: getattr(e, "self_id", None),
            lambda e: getattr(getattr(self.context, "bot", None), "self_id", None),
            lambda e: getattr(self.context, "self_id", None),
        ]
        for g in getters:
            try:
                sid = g(event)
                if sid:
                    return str(sid)
            except Exception:
                continue
        return None

    def _get_self_id_int(self, event: AstrMessageEvent):
        raw = self._get_self_id(event)
        if raw is None:
            return None
        value = str(raw).strip()
        if not value.isdigit():
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _coerce_dimension_value(self, value, label: str):
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError(f"{label}必须是整数")
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if not math.isfinite(value) or not value.is_integer():
                raise ValueError(f"{label}必须是整数")
            return int(value)
        if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
            return int(value.strip())
        raise ValueError(f"{label}必须是整数")

    def _is_ascii_term(self, s: str) -> bool:
        return all(ord(ch) < 128 for ch in s)

    def _build_policy_patterns(self):
        for policy, cats in self.policies.items():
            word_terms = []
            phrase_terms = []
            for cat in cats:
                for t in self.lexicon.get(cat, []):
                    if not t:
                        continue
                    if self._is_ascii_term(t):
                        if " " in t: 
                            phrase_terms.append(re.escape(t))
                        else:         
                            word_terms.append(re.escape(t))
            word_terms = list(dict.fromkeys(word_terms))
            phrase_terms = list(dict.fromkeys(phrase_terms))

            parts = []
            if word_terms:
                parts.append(r'(?<![A-Za-z0-9_])(?:' + '|'.join(word_terms) + r')(?![A-Za-z0-9_])')
            if phrase_terms:
                parts.append('|'.join(phrase_terms))

            ascii_pat = re.compile('|'.join(parts), re.IGNORECASE) if parts else None
            self._policy_patterns[policy] = ascii_pat

    def _get_policy_for_event(self, event: AstrMessageEvent) -> str:
        if self._is_group_message(event):
            gid = self._get_group_id(event)
            if not gid:
                return self.default_group_policy
            return self.group_policies.get(gid, self.default_group_policy)
        return self.default_private_policy

    def _find_sensitive_words(self, text: str, event: AstrMessageEvent = None, policy: str = None):
        if not text:
            return []
        policy = str(policy or (self._get_policy_for_event(event) if event is not None else "full")).lower()

        if policy == "none":
            return []

        ascii_pat = self._policy_patterns.get(str(policy).lower())
        if not ascii_pat:
            return []

        seen = set()
        result = []
        for m in ascii_pat.finditer(text):
            w = m.group(0)
            key = w.lower()
            if key not in seen:
                seen.add(key)
                result.append(w)
        return result

    # ====== 修改提取逻辑 ======
    @filter.on_llm_response(priority=70)
    async def _extract_prompt_before_filter(self, event: AstrMessageEvent, resp: LLMResponse):
        """提取 LLM 回复中的提示词（使用 <pic prompt="..."> 格式）"""
        if not resp or not resp.completion_text:
            return
    
        # 模型偶尔不写正文，直接把内部 parts 结构按 repr 整段吐出来；
        # 这种文本没有 <think>/<pic> 可剥，必须先还原成「正文 + think」。
        resp = self._recover_part_dump_reply(event, resp)
        if not resp:
            return

        full_text = resp.completion_text or ""
        cleaned_text = self._strip_comfy_control_tags(full_text, remove_think=True)
        # 模型偶尔把导演笔记直接写进正文（无标签可剥），这里再做一层兜底
        planning_free = self._strip_planning_prefix(cleaned_text)
        if planning_free != cleaned_text:
            logger.warning(
                "[ComfyUI] 🧹 已剥离正文开头的规划文本: %s",
                cleaned_text[:60].replace("\n", " "),
            )
            cleaned_text = planning_free
            self._write_back_visible_text(resp, cleaned_text)
        cleaned_entries = self._extract_usable_prompt_entries(full_text)
        if cleaned_entries:
            supplemented_entries = await self._generate_force_draw_prompt_entries(
                event,
                cleaned_text,
                cleaned_entries,
            )
            if supplemented_entries:
                cleaned_entries = cleaned_entries + supplemented_entries
        if not cleaned_entries:
            # 诊断日志：本轮没有可用提示词，绘图链路就此静默结束。
            # 这里必须留下痕迹，否则「调用多次但没有图」在日志里完全不可见。
            preview = re.sub(r"\s+", " ", cleaned_text).strip()[:40]
            raw_tag_count = len(self._find_pic_prompt_matches(full_text))
            if raw_tag_count:
                logger.info(
                    "[ComfyUI] ⏭️ 本轮回复含 %s 个 <pic> 标签但均不可用（过短或占位符），跳过绘图 | 正文: %s",
                    raw_tag_count,
                    preview,
                )
            elif "<pic" in full_text.lower():
                logger.info(
                    "[ComfyUI] ⏭️ 本轮回复出现 <pic 字样但未解析出可用提示词，跳过绘图 | 正文: %s",
                    preview,
                )
            else:
                logger.info(
                    '[ComfyUI] ⏭️ 本轮回复未输出 <pic prompt="...">，跳过绘图'
                    "｜强制兜底 force_draw_when_no_prompt=%s | 正文: %s",
                    self.force_draw_when_no_prompt,
                    preview,
                )

            # 意图触发兜底：用户消息明确要求画图，但模型没有输出 <pic> 标签
            # （敏感内容在部分 provider 的可见文本层被拦截时会出现这种情况）。
            # 第一优先级：模型 think 里已规划好的 tags，直接采用（画面与模型意图一致，免二次调用）；
            # think 里也没有 → 才用一次独立的 LLM 调用补齐 <pic> 标签。
            if self._user_requests_draw(event):
                reasoning_text = getattr(resp, "reasoning_content", None) or ""
                think_blocks = re.findall(
                    r"<think[^>]*>(.*?)</think>",
                    full_text or "",
                    flags=re.DOTALL | re.IGNORECASE,
                )
                combined_think = reasoning_text + "\n" + "\n".join(think_blocks)
                think_tags = self._extract_tags_from_reasoning(combined_think)
                if think_tags:
                    logger.info(
                        "[ComfyUI] 🧠 think 内已有规划 tags，直接采用（与模型意图一致）: %s",
                        think_tags[-1][:80],
                    )
                    cleaned_entries = [{"prompt": think_tags[-1], "lora_selections": []}]
                else:
                    logger.info(
                        "[ComfyUI] 🎯 用户消息含画图请求但模型未输出 <pic> 且 think 无 tags，启用后台兜底补画 | 用户消息: %s",
                        (event.message_str or "")[:50],
                    )
                    self._queue_deferred_force_draw(event, cleaned_text, force=True)
            elif self.force_draw_when_no_prompt:
                logger.info(
                    "[ComfyUI] 🎯 未输出 <pic>，启用后台强制兜底补画 | 正文: %s",
                    re.sub(r"\s+", " ", cleaned_text).strip()[:40],
                )
                self._queue_deferred_force_draw(event, cleaned_text, force=False)

        if not cleaned_entries:
            # 免底也没拿到提示词 → 维持原行为：只发文本回复，不出图。
            if cleaned_text != full_text:
                self._write_back_visible_text(resp, cleaned_text)
            return

        # 清理文本供其他插件使用（移除 <pic>、<think>、<ctx> 标签）
        event.set_extra("comfy_cleaned_text", cleaned_text)
        # 人设锚点：用户要求画「你自己」时强制注入人设 tags，统一覆盖 <pic>/think/兜底三条来源。
        try:
            cleaned_entries = self._enforce_self_draw_anchor(event, cleaned_entries)
        except Exception as anchor_err:
            logger.warning(f"[ComfyUI] 人设锚点注入失败，使用原始 prompt: {anchor_err}")

        cleaned_prompts = [item["prompt"] for item in cleaned_entries]
        use_multi_image_mode = self._should_use_multi_image_mode(len(cleaned_entries))
    
        # 单图模式
        if not use_multi_image_mode:
            event._comfy_extracted_prompt = cleaned_entries[0]["prompt"]
            event._comfy_extracted_loras = cleaned_entries[0].get("lora_selections", [])
            logger.info(f"[ComfyUI] 📝 检测到单图模式: {cleaned_prompts[0][:50]}...")
            # 始终清理可见回复，标签不应出现在聊天里；历史清理由配置单独控制
            self._write_back_visible_text(resp, cleaned_text)
            if self.discard_prompt_from_history:
                logger.info("[ComfyUI] 🗑️ 已从历史记录中移除绘图提示词")
            return
    
        # 多图模式
        if use_multi_image_mode:
            pic_matches = self._find_pic_prompt_matches(full_text)
            parts = []
            cursor = 0
            for item in pic_matches:
                parts.append(full_text[cursor:item["start"]])
                cursor = item["end"]
            parts.append(full_text[cursor:])
        
            # 旧版曾有 HtmlRender(priority=40) 负责把 <render> 卡片渲染成图片，
            # 该渲染器在现行版本中不存在，因此这里不再补回标签对，直接剥离。
            segments = []
            prompt_idx = 0
        
            for i, text in enumerate(parts):
                text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL)
                text = re.sub(r'</?ctx>', '', text)
                text = re.sub(r'</pic>', '', text, flags=re.IGNORECASE)
                text = self._strip_lora_control_markup(text)
                text = re.sub(r'</?render\b[^>]*>', '', text, flags=re.IGNORECASE)
                text = self._strip_prompt_residue(text)
                text = text.strip()
                if text:
                    segments.append({"type": "text", "content": text})
                if prompt_idx < len(cleaned_prompts):
                    segments.append(
                        {
                            "type": "prompt",
                            "content": cleaned_prompts[prompt_idx],
                            "lora_selections": cleaned_entries[prompt_idx].get("lora_selections", []),
                        }
                    )
                    prompt_idx += 1

            while prompt_idx < len(cleaned_prompts):
                segments.append(
                    {
                        "type": "prompt",
                        "content": cleaned_prompts[prompt_idx],
                        "lora_selections": cleaned_entries[prompt_idx].get("lora_selections", []),
                    }
                )
                prompt_idx += 1
        
            if segments:
                event._comfy_segments = segments
                logger.info(f"[ComfyUI] 📝 检测到多图模式，共 {len(cleaned_prompts)} 张图片")
                # 始终清理可见回复，标签不应出现在聊天里；历史清理由配置单独控制
                self._write_back_visible_text(resp, cleaned_text)
                if self.discard_prompt_from_history:
                    logger.info("[ComfyUI] 🗑️ 已从历史记录中移除绘图提示词（多图模式）")

    def _queue_deferred_force_draw(
        self,
        event: AstrMessageEvent,
        latest_reply_text: str,
        force: bool = False,
    ) -> None:
        event.set_extra(
            "comfy_deferred_force_draw",
            {
                "latest_reply_text": latest_reply_text,
                "force": bool(force),
            },
        )

    @filter.after_message_sent(priority=90)
    async def _start_deferred_force_draw(self, event: AstrMessageEvent):
        payload = event.get_extra("comfy_deferred_force_draw")
        if not payload:
            return
        event.set_extra("comfy_deferred_force_draw", None)
        self._spawn_task(self._run_deferred_force_draw(event, payload))

    async def _run_deferred_force_draw(self, event: AstrMessageEvent, payload: dict):
        try:
            allowed, reason = self._check_access(event)
            if not allowed:
                logger.info("[ComfyUI] 强制补画权限校验未通过: %s", reason)
                self._remember_draw_failure(
                    event,
                    reason,
                    source="强制兜底补画",
                )
                try:
                    await event.send(event.plain_result(reason))
                except Exception as e:
                    logger.error(f"[ComfyUI] 发送权限拒绝提示失败: {e}")
                return

            if not getattr(self, "api", None):
                logger.info("[ComfyUI] 强制补画跳过：ComfyUI 服务未连接")
                return

            latest_reply_text = payload.get("latest_reply_text", "")
            force = bool(payload.get("force", False))
            entries = await self._generate_force_draw_prompt_entries(
                event,
                latest_reply_text,
                None,
                force=force,
            )
            if not entries:
                return

            try:
                entries = self._enforce_self_draw_anchor(event, entries)
            except Exception as anchor_err:
                logger.warning(f"[ComfyUI] 人设锚点注入失败，使用原始 prompt: {anchor_err}")

            for entry in entries:
                prompt = entry.get("prompt") or ""
                if not prompt:
                    continue
                passed, sensitive = self._check_sensitive(prompt, event)
                if not passed:
                    tip = "、".join(sensitive[:5])
                    logger.warning(f"[ComfyUI] 强制补画触发敏感词: {tip}")
                    message = f"🚫 检测到敏感词：{tip}，无法生成图片"
                    self._remember_draw_failure(
                        event,
                        message,
                        prompt=prompt,
                        source="强制兜底补画",
                    )
                    try:
                        await event.send(event.plain_result(message))
                    except Exception as e:
                        logger.error(f"[ComfyUI] 发送敏感词提示失败: {e}")
                    return

            ok, remain = self._check_cooldown(event)
            if not ok:
                logger.info(f"[ComfyUI] 用户 {event.get_sender_id()} 冷却中，强制补画跳过")
                message = f"⏱️ 冷却中，请在 {remain} 秒后重试"
                self._remember_draw_failure(
                    event,
                    message,
                    prompt=[entry.get("prompt", "") for entry in entries],
                    source="强制兜底补画",
                )
                try:
                    await event.send(event.plain_result(message))
                except Exception as e:
                    logger.error(f"[ComfyUI] 发送冷却提示失败: {e}")
                return

            for entry in entries:
                prompt = entry.get("prompt") or ""
                if not prompt:
                    continue
                await self._send_image_async(
                    event,
                    prompt,
                    entry.get("lora_selections", []),
                )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[ComfyUI] 强制补画后台任务异常: {e}")
            logger.error(traceback.format_exc())

    # ====== 自动绘图逻辑保持不变 ======
    @filter.on_decorating_result(priority=99)
    async def _auto_paint_from_llm(self, event: AstrMessageEvent):
        """自动绘图 - 阶段1：构建 chain（多图）或启动异步任务（单图）"""
        if getattr(event, "_comfy_auto_painted", False):
            return
        if event.get_extra("comfy_tool_generated"):
            return

        # 检查是否有多图段落
        segments = getattr(event, "_comfy_segments", None)

        # === 多图分段模式：构建带标记的 chain，交给 HtmlRender 渲染后由 priority=10 发送 ===
        if segments and self._should_use_multi_image_mode(
            sum(1 for item in segments if item.get("type") == "prompt"),
        ):
            event._comfy_auto_painted = True

            # 权限检查
            allowed, reason = self._check_access(event)
            if not allowed:
                logger.warning(f"[ComfyUI] 多图请求被拒绝: {reason}")
                self._remember_draw_failure(
                    event,
                    reason,
                    prompt=[
                        item.get("content", "")
                        for item in segments
                        if item.get("type") == "prompt"
                    ],
                    source="LLM 自动多图",
                )
                try:
                    await event.send(event.plain_result(reason))
                except Exception as e:
                    logger.error(f"[ComfyUI] 发送权限拒绝提示失败: {e}")
                return

            # 敏感词预检所有 prompt
            for s in segments:
                if s["type"] == "prompt":
                    passed, sensitive = self._check_sensitive(s["content"], event)
                    if not passed:
                        tip = "、".join(sensitive[:3])
                        logger.warning(f"[ComfyUI] 多图模式触发敏感词: {tip}")
                        message = f"🚫 检测到敏感词：{tip}，无法生成图片"
                        self._remember_draw_failure(
                            event,
                            message,
                            prompt=s["content"],
                            source="LLM 自动多图",
                        )
                        try:
                            await event.send(event.plain_result(message))
                        except Exception as e:
                            logger.error(f"[ComfyUI] 发送敏感词提示失败: {e}")
                        return

            # 冷却检查
            ok, remain = self._check_cooldown(event)
            if not ok:
                logger.info(f"[ComfyUI] 用户 {event.get_sender_id()} 冷却中")
                message = f"⏱️ 冷却中，请在 {remain} 秒后重试"
                self._remember_draw_failure(
                    event,
                    message,
                    prompt=[
                        item.get("content", "")
                        for item in segments
                        if item.get("type") == "prompt"
                    ],
                    source="LLM 自动多图",
                )
                try:
                    await event.send(event.plain_result(message))
                except Exception as e:
                    logger.error(f"[ComfyUI] 发送冷却提示失败: {e}")
                return

            # 构建新的 chain：文字段 + 图片标记交替
            result = event.get_result()
            if not result:
                return

            new_chain = []
            img_idx = 0
            for segment in segments:
                if segment["type"] == "text":
                    new_chain.append(Plain(segment["content"]))
                elif segment["type"] == "prompt":
                    img_idx += 1
                    new_chain.append(
                        _ComfyImageMarker(
                            segment["content"],
                            img_idx,
                            segment.get("lora_selections", []),
                        )
                    )

            result.chain = new_chain
            event.set_extra("comfy_multi_image_mode", True)
            event.set_extra("comfy_multi_prompt_count", img_idx)
            logger.info(f"[ComfyUI] 📝 多图 chain 已构建: {len(new_chain)} 个元素, {img_idx} 张图片待生成")
            # → HtmlRender(priority=40) 渲染文字 → _send_multi_image_results(priority=10) 分组发送
            return

        # === 单图模式：文字先发，图片异步后发 ===
        prompt = getattr(event, "_comfy_extracted_prompt", None)
        if not prompt:
            return

        event._comfy_auto_painted = True

        # 权限检查
        allowed, reason = self._check_access(event)
        if not allowed:
            logger.warning(f"[ComfyUI] 单图请求被拒绝: {reason}")
            self._remember_draw_failure(
                event,
                reason,
                prompt=prompt,
                source="LLM 自动绘图",
            )
            try:
                await event.send(event.plain_result(reason))
            except Exception as e:
                logger.error(f"[ComfyUI] 发送权限拒绝提示失败: {e}")
            return

        # 敏感词检查
        passed, sensitive = self._check_sensitive(prompt, event)
        if not passed:
            tip = "、".join(sensitive[:5])
            logger.warning(f"[ComfyUI] 用户 {event.get_sender_id()} 触发敏感词: {tip}")
            message = f"🚫 检测到敏感词：{tip}，无法生成图片"
            self._remember_draw_failure(
                event,
                message,
                prompt=prompt,
                source="LLM 自动绘图",
            )
            try:
                await event.send(event.plain_result(message))
            except Exception as e:
                logger.error(f"[ComfyUI] 发送敏感词提示失败: {e}")
            return

        # 冷却检查
        ok, remain = self._check_cooldown(event)
        if not ok:
            logger.info(f"[ComfyUI] 用户 {event.get_sender_id()} 冷却中，图片跳过")
            message = f"⏱️ 冷却中，请在 {remain} 秒后重试"
            self._remember_draw_failure(
                event,
                message,
                prompt=prompt,
                source="LLM 自动绘图",
            )
            try:
                await event.send(event.plain_result(message))
            except Exception as e:
                logger.error(f"[ComfyUI] 发送冷却提示失败: {e}")
            return

        # 不修改 result.chain → 文字由框架/HtmlRender 正常发送
        # 图片异步生成后单独发送
        self._spawn_task(
            self._send_image_async(
                event,
                prompt,
                getattr(event, "_comfy_extracted_loras", []),
            )
        )
    
    async def _send_image_async(self, event: AstrMessageEvent, prompt: str, lora_selections=None):
        """异步生成并发送图片（不阻塞文字消息发送）"""
        try:
            if not getattr(self, 'api', None):
                message = "❌ ComfyUI API 未初始化，无法生成图片"
                logger.error(f"[ComfyUI] {message}")
                self._remember_draw_failure(
                    event,
                    message,
                    prompt=prompt,
                    source="LLM 自动绘图",
                )
                return

            strict_msg = await self._strict_txt2img_block_message()
            if strict_msg:
                self._remember_draw_failure(
                    event,
                    strict_msg,
                    prompt=prompt,
                    source="LLM 自动绘图",
                )
                await event.send(event.plain_result(strict_msg))
                return

            prompt = await self._englishize_prompt(event, prompt)
            prompt = self._sanitize_positive_prompt(prompt)
            logger.info(f"[ComfyUI] 🎨 异步生成开始 | Prompt: {prompt[:50]}...")
            qq_queue_task_id = self._qq_job_start(
                event,
                "qq_txt2img",
                prompt=prompt,
                workflow=str(getattr(self.api, "wf_filename", "") or ""),
            )
            try:
                img_data, error_msg, generation_metadata = await self.api.generate(
                    prompt, lora_selections=lora_selections, return_metadata=True,
                    cancel_event=self._qq_job_cancel_event(qq_queue_task_id),
                )
            except Exception as exc:
                self._qq_job_finish(qq_queue_task_id, ok=False, error=f"生成失败: {str(exc)[:200]}")
                raise
            self._qq_job_finish(
                qq_queue_task_id,
                ok=bool(img_data),
                error=str(error_msg or "生成失败"),
                message="生成完成",
                **self._qq_job_meta_fields(generation_metadata),
            )

            if not img_data:
                message = f"❌ 图片生成失败：{error_msg}"
                logger.error(f"[ComfyUI] 异步生成失败: {error_msg}")
                self._remember_draw_failure(
                    event,
                    message,
                    prompt=prompt,
                    source="LLM 自动绘图",
                )
                try:
                    await event.send(event.plain_result(message))
                except Exception as e:
                    logger.error(f"[ComfyUI] 发送失败消息异常: {e}")
                return

            img_filename = f"{uuid.uuid4()}.png"
            img_path = self.output_dir / img_filename
            await asyncio.to_thread(img_path.write_bytes, img_data)

            logger.info(f"[ComfyUI] ✅ 异步图片已保存: {img_filename}")
            self._spawn_task(
                self._record_generation(
                    img_filename, prompt, "LLM 自动绘图", lora_selections, event,
                    models=(generation_metadata or {}).get("models", []),
                )
            )

            image_component = Image.fromFileSystem(str(img_path))
            await event.send(event.chain_result([image_component]))
            self._clear_draw_failures(event)
            logger.info(f"[ComfyUI] 📤 异步图片已发送: {img_filename}")

        except Exception as e:
            logger.error(f"[ComfyUI] 异步绘图异常: {e}")
            logger.error(traceback.format_exc())
            self._remember_draw_failure(
                event,
                f"❌ 异步绘图异常：{str(e)[:50]}",
                prompt=prompt,
                source="LLM 自动绘图",
            )
    @filter.on_decorating_result(priority=5)
    async def _cleanup_history_prompts(self, event: AstrMessageEvent):
        """移除本轮 assistant 回复中的绘图控制标签，保留历史消息的 parts 结构。"""
        if not self.discard_prompt_from_history:
            return

        has_prompt = hasattr(event, "_comfy_extracted_prompt") or hasattr(event, "_comfy_segments")
        if not has_prompt:
            return

        try:
            conv_mgr = self.context.conversation_manager
            unified_msg_origin = event.unified_msg_origin
            conv_id = await conv_mgr.get_curr_conversation_id(unified_msg_origin)
            if not conv_id:
                return
            conversation = await conv_mgr.get_conversation(unified_msg_origin, conv_id)
            if not conversation:
                return

            history = getattr(conversation, "history", None)
            if isinstance(history, str):
                try:
                    history = json.loads(history or "[]")
                except json.JSONDecodeError:
                    return
            if not isinstance(history, list):
                return

            baseline = event.get_extra("_comfy_history_baseline_count", None)
            if isinstance(baseline, int) and not isinstance(baseline, bool) and 0 <= baseline <= len(history):
                start_index = baseline
            else:
                start_index = None
                for index in range(len(history) - 1, -1, -1):
                    entry = history[index]
                    if isinstance(entry, dict) and entry.get("role") == "assistant":
                        start_index = index
                        break
                if start_index is None:
                    return

            modified = False
            for entry in history[start_index:]:
                if not isinstance(entry, dict) or entry.get("role") != "assistant":
                    continue
                content = entry.get("content")
                if isinstance(content, str):
                    cleaned = self._strip_comfy_control_tags(content, remove_think=True)
                    if cleaned != content.strip():
                        entry["content"] = cleaned
                        modified = True
                    continue
                if not isinstance(content, list):
                    continue

                changed = False
                new_parts = []
                for part in content:
                    if isinstance(part, dict):
                        if part.get("type") == "text" and isinstance(part.get("text"), str):
                            original = part["text"]
                            cleaned = self._strip_comfy_control_tags(original, remove_think=False)
                            if cleaned != original.strip():
                                copied = dict(part)
                                copied["text"] = cleaned
                                part = copied
                                changed = True
                        new_parts.append(part)
                        continue

                    part_type = getattr(part, "type", None)
                    part_text = getattr(part, "text", None)
                    if part_type == "text" and isinstance(part_text, str):
                        cleaned = self._strip_comfy_control_tags(part_text, remove_think=False)
                        if cleaned != part_text.strip():
                            copied_part = None
                            copier = getattr(part, "model_copy", None)
                            if callable(copier):
                                try:
                                    copied_part = copier(update={"text": cleaned})
                                except Exception:
                                    copied_part = None
                            if copied_part is None:
                                try:
                                    copied_part = copy.copy(part)
                                    copied_part.text = cleaned
                                except Exception:
                                    copied_part = None
                            if copied_part is not None:
                                part = copied_part
                                changed = True
                    new_parts.append(part)

                if changed:
                    entry["content"] = new_parts
                    modified = True

            if modified:
                await conv_mgr.update_conversation(
                    unified_msg_origin=unified_msg_origin,
                    conversation_id=conv_id,
                    history=history,
                )
                logger.info("[ComfyUI] 已从本轮对话历史中清理绘图提示词")
        except Exception as e:
            logger.error(f"[ComfyUI] 清理历史记录失败: {e}")

    @filter.on_decorating_result(priority=10)
    async def _send_multi_image_results(self, event: AstrMessageEvent):
        """多图模式 - 阶段2：在 HtmlRender 渲染完成后，分组发送"""
        if not event.get_extra("comfy_multi_image_mode"):
            return

        result = event.get_result()
        if not result or not result.chain:
            return

        prompt_count = event.get_extra("comfy_multi_prompt_count") or 0
        logger.info(f"[ComfyUI] 📤 多图发送阶段开始，chain 共 {len(result.chain)} 个元素")

        # 按 _ComfyImageMarker 分组：每组 = [渲染后的元素...] + 一个标记
        groups = []
        current_group = []

        for item in result.chain:
            if isinstance(item, _ComfyImageMarker):
                groups.append({"items": current_group, "marker": item})
                current_group = []
            else:
                current_group.append(item)

        # 最后一组（标记之后可能还有文字）
        if current_group:
            groups.append({"items": current_group, "marker": None})

        self._clear_draw_failures(event)

        # 逐组发送
        for group in groups:
            items = group["items"]
            marker = group["marker"]

            # 发送本组的渲染内容（文字/图片）
            if items:
                # 过滤空 Plain
                filtered = [it for it in items if not (isinstance(it, Plain) and not it.text.strip())]
                if filtered:
                    try:
                        await event.send(event.chain_result(filtered))
                        logger.info(f"[ComfyUI] 📤 文字段已发送 ({len(filtered)} 个元素)")
                    except Exception as e:
                        logger.error(f"[ComfyUI] 发送文字段失败: {e}")

            # 生成并发送图片
            if marker:
                try:
                    logger.info(f"[ComfyUI] 🎨 [{marker.index}/{prompt_count}] 开始生成: {marker.prompt[:50]}...")
                    marker.prompt = await self._englishize_prompt(event, marker.prompt)
                    marker.prompt = self._sanitize_positive_prompt(marker.prompt)
                    qq_queue_task_id = self._qq_job_start(
                        event,
                        "qq_txt2img",
                        prompt=marker.prompt,
                        workflow=str(getattr(self.api, "wf_filename", "") or ""),
                    )
                    try:
                        img_data, error_msg, generation_metadata = await self.api.generate(
                            marker.prompt,
                            lora_selections=marker.lora_selections,
                            return_metadata=True,
                            cancel_event=self._qq_job_cancel_event(qq_queue_task_id),
                        )
                    except Exception as exc:
                        self._qq_job_finish(qq_queue_task_id, ok=False, error=f"生成失败: {str(exc)[:200]}")
                        raise
                    self._qq_job_finish(
                        qq_queue_task_id,
                        ok=bool(img_data),
                        error=str(error_msg or "生成失败"),
                        message=f"图片{marker.index} 生成完成",
                        **self._qq_job_meta_fields(generation_metadata),
                    )

                    if not img_data:
                        message = f"❌ [图片{marker.index}] 生成失败：{error_msg}"
                        logger.error(f"[ComfyUI] 图片 {marker.index} 生成失败: {error_msg}")
                        self._remember_draw_failure(
                            event,
                            message,
                            prompt=marker.prompt,
                            source=f"LLM 多图 图片{marker.index}",
                            append=True,
                        )
                        try:
                            await event.send(event.plain_result(message))
                        except Exception:
                            pass
                        continue

                    img_filename = f"{uuid.uuid4()}.png"
                    img_path = self.output_dir / img_filename
                    await asyncio.to_thread(img_path.write_bytes, img_data)

                    await event.send(event.chain_result([Image.fromFileSystem(str(img_path))]))
                    logger.info(f"[ComfyUI] ✅ [{marker.index}/{prompt_count}] 图片已发送: {img_filename}")
                    self._spawn_task(
                        self._record_generation(
                            img_filename, marker.prompt, f"LLM 多图 图片{marker.index}",
                            marker.lora_selections, event, models=(generation_metadata or {}).get("models", []),
                        )
                    )

                except Exception as e:
                    logger.error(f"[ComfyUI] 图片 {marker.index} 处理异常: {e}")
                    logger.error(traceback.format_exc())
                    self._remember_draw_failure(
                        event,
                        f"❌ [图片{marker.index}] 处理异常：{str(e)[:50]}",
                        prompt=marker.prompt,
                        source=f"LLM 多图 图片{marker.index}",
                        append=True,
                    )

        # 清空 chain，防止框架重复发送
        result.chain.clear()
        logger.info(f"[ComfyUI] ✅ 多图模式发送完成")
    @llm_tool(name="comfyui_txt2img")
    async def comfyui_txt2img(self, event: AstrMessageEvent, ctx: Context = None, prompt: str = None, text: str = None, img_width: int = None, img_height: int = None, direct_send: bool = False) -> MessageEventResult:
        """ComfyUI 文生图工具，把提示词提交给本地 ComfyUI 工作流生成一张图片。

        Args:
            prompt(string): 画面提示词，Stable Diffusion / Danbooru 风格英文 tags，半角逗号分隔，例如 1girl, solo, short hair, white hair, expressionless, sitting, looking at viewer
            img_width(number): 可选。出图宽度（像素，8 的倍数）；不填则使用工作流默认分辨率
            img_height(number): 可选。出图高度（像素，8 的倍数）；不填则使用工作流默认分辨率
            direct_send(boolean): 可选。true 时图片以普通消息直发；不填或 false 时以转发卡片发送
        """
        draw_source = event.get_extra("comfy_draw_source") or "LLM 工具"
        
        # 权限检查
        allowed, reason = self._check_access(event)
        if not allowed:
            self._remember_draw_failure(
                event,
                reason,
                prompt=prompt or text or self._extract_command_prompt(event),
                source=draw_source,
            )
            yield reason  # 以字符串形式返回，让 AI 能在 tool 上下文中看到拒绝原因
            return

        # 参数处理
        if not prompt and text:
            prompt = text

        if not prompt:
            message = "❌ 未提供 prompt，请重试"
            self._remember_draw_failure(event, message, source=draw_source)
            yield message
            return

        if not isinstance(prompt, str) or not prompt.strip():
            raw = getattr(event, "message_str", "") or ""
            prompt = re.sub(r'\[At:\d+\]\s*', '', raw).strip()
            if not prompt:
                message = "❌ 请输入提示词"
                self._remember_draw_failure(event, message, source=draw_source)
                yield message
                return

        # API 检查
        if not getattr(self, 'api', None):
            message = "❌ ComfyUI 服务未连接，请检查配置"
            self._remember_draw_failure(
                event,
                message,
                prompt=prompt,
                source=draw_source,
            )
            yield message
            return

        strict_msg = await self._strict_txt2img_block_message()
        if strict_msg:
            self._remember_draw_failure(
                event,
                strict_msg,
                prompt=prompt,
                source=draw_source,
            )
            yield strict_msg
            return

        try:
            img_width = self._coerce_dimension_value(img_width, "图像宽度")
            img_height = self._coerce_dimension_value(img_height, "图像高度")
            img_width, img_height = self.api.validate_dimensions(img_width, img_height)
        except ValueError as exc:
            message = f"❌ 分辨率无效：{exc}"
            self._remember_draw_failure(event, message, prompt=prompt, source=draw_source)
            yield message
            return

        try:
            # 敏感词检查
            prompt, lora_selections = self._extract_lora_control_tags(prompt)
            passed, sensitive = self._check_sensitive(prompt, event)
            if not passed:
                tip = "、".join(sensitive[:5])
                logger.warning(f"[ComfyUI] 用户 {event.get_sender_id()} 触发敏感词: {tip}")
                message = f"🚫 检测到敏感词：{tip}，无法生成"
                self._remember_draw_failure(
                    event,
                    message,
                    prompt=prompt,
                    source=draw_source,
                )
                yield message
                return

            # 冷却检查
            ok, remain = self._check_cooldown(event)
            if not ok:
                message = f"⏱️ 冷却中，请在 {remain} 秒后重试"
                self._remember_draw_failure(
                    event,
                    message,
                    prompt=prompt,
                    source=draw_source,
                )
                yield message
                return

            prompt = await self._englishize_prompt(event, prompt)
            prompt = self._sanitize_positive_prompt(prompt)
            logger.info(f"[ComfyUI] 🎨 开始生成 | 用户: {event.get_sender_id()} | Prompt: {prompt[:50]}...")

            # 调用 API（显式分辨率优先，否则走 image_size 配置/工作流默认）
            qq_queue_task_id = self._qq_job_start(
                event,
                "qq_txt2img",
                prompt=prompt,
                workflow=str(getattr(self.api, "wf_filename", "") or ""),
            )
            try:
                preset_applied = event.get_extra("comfy_preset_applied") if event is not None else None
                if preset_applied is not None and event is not None:
                    try:
                        event.set_extra("comfy_preset_applied", None)
                    except Exception:
                        pass
                gen_params = None
                effective_loras = lora_selections
                apply_lora_flag = False
                negative_extra = None
                if isinstance(preset_applied, dict):
                    if preset_applied.get("params"):
                        gen_params = preset_applied.get("params")
                    if not effective_loras and preset_applied.get("loras"):
                        effective_loras = preset_applied.get("loras")
                        apply_lora_flag = True
                    if preset_applied.get("negative_extra"):
                        negative_extra = str(preset_applied.get("negative_extra")).strip()
                img_data, error_msg, generation_metadata = await self.api.generate(
                    prompt, lora_selections=effective_loras,
                    img_width=img_width, img_height=img_height, return_metadata=True,
                    apply_lora_selections=apply_lora_flag,
                    generation_params=gen_params,
                    negative_extra=negative_extra,
                    cancel_event=self._qq_job_cancel_event(qq_queue_task_id),
                )
            except Exception as exc:
                self._qq_job_finish(qq_queue_task_id, ok=False, error=f"生成失败: {str(exc)[:200]}")
                raise
            self._qq_job_finish(
                qq_queue_task_id,
                ok=bool(img_data),
                error=str(error_msg or "生成失败"),
                message="生成完成",
                **self._qq_job_meta_fields(generation_metadata),
            )

            if not img_data:
                logger.error(f"[ComfyUI] 生成失败: {error_msg}")
                message = f"❌ 生成失败：{error_msg}"
                self._remember_draw_failure(
                    event,
                    message,
                    prompt=prompt,
                    source=draw_source,
                )
                yield message
                return

            # 保存图片
            img_filename = f"{uuid.uuid4()}.png"
            img_path = self.output_dir / img_filename
            await asyncio.to_thread(img_path.write_bytes, img_data)
            
            logger.info(f"[ComfyUI] ✅ 图片已保存: {img_filename}")
            generation_metadata = generation_metadata or {}
            meta_size = generation_metadata.get("size") if isinstance(generation_metadata.get("size"), dict) else {}
            record_width = meta_size.get("width") or img_width
            record_height = meta_size.get("height") or img_height
            self._spawn_task(
                self._record_generation(
                    img_filename, prompt, draw_source, generation_metadata.get("loras") or effective_loras, event,
                    models=generation_metadata.get("models", []),
                    workflow=generation_metadata.get("workflow") or getattr(self.api, "wf_filename", None),
                    width=record_width,
                    height=record_height,
                    params=generation_metadata.get("params"),
                )
            )
            self._clear_draw_failures(event)
            # 工具已经出过图，抑制同一轮回复里 <pic> 标签的二次自动绘图
            event._comfy_auto_painted = True
            event.set_extra("comfy_tool_generated", True)

            # 发送结果
            image_component = Image.fromFileSystem(str(img_path))
            self_id = self._get_self_id_int(event)
            if direct_send or self_id is None:
                yield event.chain_result([image_component])
            else:
                forward_node = Node(
                    user_id=self_id,
                    nickname="ComfyUI",
                    content=[image_component]
                )
                yield event.chain_result([forward_node])

        except Exception as e:
            logger.error(f"[ComfyUI] 执行异常: {e}")
            logger.error(traceback.format_exc())
            message = f"❌ 内部错误: {str(e)[:50]}"
            self._remember_draw_failure(
                event,
                message,
                prompt=prompt,
                source=draw_source,
            )
            yield message
