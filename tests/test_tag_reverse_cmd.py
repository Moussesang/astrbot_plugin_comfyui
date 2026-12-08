# -*- coding: utf-8 -*-
"""/反推 QQ 指令的单元测试：图片收集（含引用图片）与结果排版，不连 ComfyUI。"""
import asyncio
import os
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------------------
# AstrBot 依赖（本机存在真实后端时直接用真实模块，否则用最小桩）
# ---------------------------------------------------------------------------
def _test_dir(name):
    """挑一个可写的临时目录（环境变量 > 系统临时目录 > 仓库内 .testtmp > 开发机 tmp）。"""
    import tempfile

    candidates = [
        os.environ.get("COMFY_TEST_DIR"),
        tempfile.gettempdir(),
        str(Path(__file__).resolve().parent.parent / ".testtmp"),
        r"D:\work\tmp",
    ]
    for base in candidates:
        if not base:
            continue
        target = Path(base) / name
        try:
            target.mkdir(parents=True, exist_ok=True)
            probe = target / ".writable"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return target
        except Exception:
            continue
    return Path(name)


def _astrbot_app():
    """AstrBot 后端源码目录：优先环境变量，其次常见安装位置。"""
    candidates = [
        os.environ.get("ASTRBOT_APP_DIR"),
        os.environ.get("ASTRBOT_ROOT") and str(Path(os.environ["ASTRBOT_ROOT"]).parent / "AstrBot" / "backend" / "app"),
        r"D:\AstrBot\backend\app",
    ]
    for base in candidates:
        if base and Path(base).is_dir():
            return Path(base)
    return Path("astrbot_missing")


ASTRBOT_APP = _astrbot_app()
if ASTRBOT_APP.is_dir():
    sys.path.insert(0, str(ASTRBOT_APP))

try:  # pragma: no cover - 真实环境
    import astrbot.api  # noqa: F401
except Exception:  # pragma: no cover - 纯桩环境
    astrbot = types.ModuleType("astrbot")
    api_pkg = types.ModuleType("astrbot.api")

    class _Logger:
        def info(self, *a, **k):
            pass

        def warning(self, *a, **k):
            pass

        def error(self, *a, **k):
            pass

        def debug(self, *a, **k):
            pass

        def exception(self, *a, **k):
            pass

    class _Filter:
        @staticmethod
        def command(*a, **k):
            def deco(fn):
                return fn

            return deco

        @staticmethod
        def llm_tool(*a, **k):
            def deco(fn):
                return fn

            return deco

    class _Star:
        def __init__(self, *a, **k):
            pass

    def _register(*a, **k):
        def deco(cls):
            return cls

        return deco

    class _AstrMessageEvent:
        pass

    class _MessageEventResult:
        pass

    api_pkg.logger = _Logger()
    api_pkg.llm_tool = lambda *a, **k: (lambda fn: fn)
    event_mod = types.ModuleType("astrbot.api.event")
    event_mod.filter = _Filter()
    event_mod.AstrMessageEvent = _AstrMessageEvent
    event_mod.MessageEventResult = _MessageEventResult
    star_mod = types.ModuleType("astrbot.api.star")
    star_mod.Context = object
    star_mod.Star = _Star
    star_mod.register = _register
    comp_mod = types.ModuleType("astrbot.api.message_components")

    class _Base:
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

    class Image(_Base):
        pass

    class Reply(_Base):
        pass

    for name in ("Plain", "At", "Face", "Node", "Nodes", "Poke"):
        setattr(comp_mod, name, type(name, (_Base,), {}))
    comp_mod.Image = Image
    comp_mod.Reply = Reply
    api_pkg.message_components = comp_mod

    provider_mod = types.ModuleType("astrbot.api.provider")

    class LLMResponse:
        pass

    provider_mod.LLMResponse = LLMResponse
    api_pkg.provider = provider_mod

    core = types.ModuleType("astrbot.core")
    core_msg = types.ModuleType("astrbot.core.message")
    core_msg_mod = types.ModuleType("astrbot.core.message.message_event_result")

    class MessageChain:
        def __init__(self, chain=None):
            self.chain = chain or []

    core_msg_mod.MessageChain = MessageChain
    utils = types.ModuleType("astrbot.core.utils")
    utils_quoted = types.ModuleType("astrbot.core.utils.quoted_message")

    async def extract_quoted_message_images(event, **kw):
        return []

    utils_quoted.extract_quoted_message_images = extract_quoted_message_images

    sys.modules.update(
        {
            "astrbot": astrbot,
            "astrbot.api": api_pkg,
            "astrbot.api.event": event_mod,
            "astrbot.api.star": star_mod,
            "astrbot.api.message_components": comp_mod,
            "astrbot.api.provider": provider_mod,
            "astrbot.core": core,
            "astrbot.core.message": core_msg,
            "astrbot.core.message.message_event_result": core_msg_mod,
            "astrbot.core.utils": utils,
            "astrbot.core.utils.quoted_message": utils_quoted,
        }
    )

# 伪包，满足 main.py 里的 `from .comfyui_api import ComfyUI`
_PKG = types.ModuleType("tagrev_cmd_pkg")
_PKG.__path__ = [str(ROOT)]
sys.modules["tagrev_cmd_pkg"] = _PKG

import tagrev_cmd_pkg.main as plugin_main  # noqa: E402

# 插件构造会回写 _conf_schema.json，测试里屏蔽
plugin_main.ComfyUIPlugin._auto_update_schema = lambda self: None


class _Component:
    def __init__(self, label, **kw):
        self._name = label
        self.__dict__.update(kw)

    def __repr__(self):
        return f"<{self._name}>"

    @property
    def kind(self):
        return self._name


class _Event:
    def __init__(self, chain):
        self.message_obj = types.SimpleNamespace(message=chain)

    def get_sender_id(self):
        return "tester"


class _FakeImage:
    """带 convert_to_file_path 的图片桩。"""

    def __init__(self, name):
        self._name = "Image"
        self.name = name

    def __repr__(self):
        return f"<Image {self.name}>"


_COMPONENT_CLASSES = {}


def _comp_class(label):
    """按组件标签生成（并缓存）同名类，让 type(comp).__name__ 与真实组件一致。"""
    cls = _COMPONENT_CLASSES.get(label)
    if cls is None:
        cls = type(label, (_Component,), {})
        _COMPONENT_CLASSES[label] = cls
    return cls


def make_comp(label, **kw):
    comp = _comp_class(label)(label, **kw)
    return comp


class TestCollectImages(unittest.TestCase):
    def setUp(self):
        self.plugin = plugin_main.ComfyUIPlugin.__new__(plugin_main.ComfyUIPlugin)

    def run_collect(self, chain):
        return asyncio.run(self.plugin._collect_event_images(_Event(chain)))

    def test_direct_image_preferred(self):
        direct = make_comp("Image", name="direct")
        quoted = make_comp("Reply", chain=[make_comp("Image", name="quoted")])
        images = self.run_collect([direct, quoted])
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0].name, "direct")

    def test_quoted_image_found(self):
        quoted = make_comp(
            "Reply",
            chain=[make_comp("Plain", text="hi"), make_comp("Image", name="inner")],
        )
        images = self.run_collect([make_comp("Plain", text="/反推"), quoted])
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0].name, "inner")

    def test_quoted_without_image(self):
        quoted = make_comp("Reply", chain=[make_comp("Plain", text="no image")])
        self.assertEqual(self.run_collect([quoted]), [])

    def test_reply_chain_none(self):
        self.assertEqual(self.run_collect([make_comp("Reply", chain=None)]), [])

    def test_quoted_disabled(self):
        quoted = make_comp("Reply", chain=[make_comp("Image", name="inner")])
        images = asyncio.run(
            self.plugin._collect_event_images(_Event([quoted]), quoted=False)
        )
        self.assertEqual(images, [])

    def test_empty_message(self):
        self.assertEqual(self.run_collect([]), [])

    def test_message_obj_missing(self):
        event = types.SimpleNamespace(message_obj=None)
        self.assertEqual(asyncio.run(self.plugin._collect_event_images(event)), [])


class TestFormat(unittest.TestCase):
    def payload(self, n=2):
        cats = []
        for idx in range(14):
            tags = [f"tag{idx}_{i}" for i in range(n)] if idx < 3 else []
            cats.append({"key": f"k{idx}", "label": f"分类{idx}", "tags": tags})
        return {"categories": cats, "tags": [t for c in cats for t in c["tags"]], "elapsed": 2.05, "workflow": "wd_reverse_api.json"}

    def test_full_output(self):
        text = plugin_main.ComfyUIPlugin._format_tag_reverse(self.payload())
        self.assertIn("🏷️ 反推完成 · 6 个 tag", text)
        self.assertIn("wd_reverse_api.json", text)
        self.assertIn("分类0(2)", text)
        self.assertIn("tag0_0, tag0_1", text)
        # 空分类不出现
        self.assertNotIn("分类5(", text)

    def test_long_output_keeps_all_tags(self):
        """长结果也必须输出全部 tag，不再降级成分类计数。"""
        payload = self.payload(n=200)
        text = plugin_main.ComfyUIPlugin._format_tag_reverse(payload)
        self.assertNotIn("仅显示各分类数量", text)
        self.assertNotIn("WebUI", text)
        for idx in range(3):
            for i in range(200):
                self.assertIn(f"tag{idx}_{i}", text)
        self.assertGreater(len(text), 1800)

    def test_split_chat_text_chunks(self):
        """超长文本按行切成多条，拼回去不丢内容。"""
        lines = [f"L{i}:" + ",".join(f"tag{i}_{j}" for j in range(20)) for i in range(40)]
        raw = "\n".join(lines)
        chunks = plugin_main.ComfyUIPlugin._split_chat_text(raw, limit=1300)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 1300)
        self.assertEqual("\n".join(chunks), raw)

    def test_split_single_overlong_line(self):
        raw = ",".join(f"tag{i}" for i in range(900))
        chunks = plugin_main.ComfyUIPlugin._split_chat_text(raw, limit=1300)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 1300)
        self.assertEqual("".join(chunks), raw)

    def test_empty_payload(self):
        text = plugin_main.ComfyUIPlugin._format_tag_reverse({"categories": [], "tags": []})
        self.assertIn("没有识别到 tag", text)

    def test_missing_elapsed(self):
        text = plugin_main.ComfyUIPlugin._format_tag_reverse(
            {"categories": [{"label": "A", "tags": ["x"]}], "tags": ["x"]}
        )
        self.assertNotIn("秒", text)

    def test_all_empty_categories(self):
        cats = [{"label": f"L{i}", "tags": []} for i in range(14)]
        text = plugin_main.ComfyUIPlugin._format_tag_reverse({"categories": cats, "tags": []})
        self.assertIn("没有识别到 tag", text)


class TestCommandRegistration(unittest.TestCase):
    def test_command_present(self):
        plugin = plugin_main.ComfyUIPlugin.__new__(plugin_main.ComfyUIPlugin)
        self.assertTrue(hasattr(plugin, "cmd_tag_reverse"))
        self.assertTrue(hasattr(plugin, "_collect_event_images"))
        self.assertTrue(hasattr(plugin, "_format_tag_reverse"))

    def test_alias_registered(self):
        """别名必须是 CommandFilter.alias；写成 aliases= 会被塞进 extras_configs 而不生效。"""
        try:
            from astrbot.core.star.star_handler import star_handlers_registry
            from astrbot.core.star.filter.command import CommandFilter
        except Exception as exc:  # pragma: no cover - 纯桩环境
            raise unittest.SkipTest(f"无真实 astrbot 核心: {exc}")

        found = None
        for md in star_handlers_registry:
            if md.handler_name != "cmd_tag_reverse":
                continue
            for f in md.event_filters:
                if isinstance(f, CommandFilter):
                    found = f
        self.assertIsNotNone(found, "cmd_tag_reverse 未注册命令过滤器")
        self.assertEqual(found.command_name, "反推")
        self.assertTrue({"comfy_tag", "反推tag", "taging"} <= set(found.alias), sorted(found.alias))

    def test_alias_matches_message(self):
        """/反推、/comfy_tag 等都应命中同一过滤器。"""
        try:
            from astrbot.core.star.filter.command import CommandFilter
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"无真实 astrbot 核心: {exc}")

        flt = CommandFilter("反推", {"comfy_tag", "反推tag", "taging"})
        names = flt.get_complete_command_names()
        for expect in ("反推", "comfy_tag", "反推tag", "taging"):
            self.assertIn(expect, names)


if __name__ == "__main__":
    unittest.main(verbosity=2)
