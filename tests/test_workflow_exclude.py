# -*- coding: utf-8 -*-
"""反推类工作流排除逻辑测试：从文生图/图生图候选里剔除反推工作流。"""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# AstrBot 运行时目录（存在时优先用真依赖，避免桩不全）
for _extra in (os.environ.get("ASTRBOT_APP_DIR") or r"D:\AstrBot\backend\app",):
    if Path(_extra).is_dir() and _extra not in sys.path:
        sys.path.insert(0, _extra)

# ---- 依赖桩（无 aiohttp / astrbot 环境也能跑） ----
try:
    import aiohttp  # noqa: F401
except Exception:  # pragma: no cover
    aiohttp_stub = types.ModuleType("aiohttp")

    class _Timeout:
        def __init__(self, *args, **kwargs):
            pass

    class _Session:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _FormData:
        def add_field(self, *args, **kwargs):
            pass

    aiohttp_stub.ClientTimeout = _Timeout
    aiohttp_stub.ClientSession = _Session
    aiohttp_stub.FormData = _FormData
    sys.modules["aiohttp"] = aiohttp_stub

try:
    from astrbot.api import logger  # noqa: F401
except Exception:  # pragma: no cover
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    for name in ("info", "warning", "error", "debug", "exception"):
        setattr(api, name, lambda *a, **k: None)
    api.llm_tool = lambda *a, **k: (lambda fn: fn)
    star = types.ModuleType("astrbot.api.star")
    star.Context = object
    star.Star = object
    star.register = lambda *a, **k: (lambda cls: cls)
    event = types.ModuleType("astrbot.api.event")
    event.filter = types.SimpleNamespace()
    event.AstrMessageEvent = object
    event.MessageEventResult = object
    comp = types.ModuleType("astrbot.api.message_components")
    comp.Image = object
    comp.Plain = object
    web = types.ModuleType("astrbot.api.web")
    web.request = types.SimpleNamespace()
    astrbot.api = api
    api.logger = api
    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api
    sys.modules["astrbot.api.star"] = star
    sys.modules["astrbot.api.event"] = event
    sys.modules["astrbot.api.message_components"] = comp
    sys.modules["astrbot.api.web"] = web
    llm_resp = types.ModuleType("astrbot.core.llm.entities")
    llm_resp.LLMResponse = object
    sys.modules["astrbot.core"] = types.ModuleType("astrbot.core")
    sys.modules["astrbot.core.llm"] = types.ModuleType("astrbot.core.llm")
    sys.modules["astrbot.core.llm.entities"] = llm_resp
    msg_chain = types.ModuleType("astrbot.core.message.message_event_result")
    msg_chain.MessageChain = object
    sys.modules["astrbot.core.message"] = types.ModuleType("astrbot.core.message")
    sys.modules["astrbot.core.message.message_event_result"] = msg_chain

_pkg = types.ModuleType("wf_exclude_pkg")
_pkg.__path__ = [str(ROOT)]
sys.modules["wf_exclude_pkg"] = _pkg

# 测试不得回写插件自带的 _conf_schema.json（__init__ 会扫描并改 options/enum）
import wf_exclude_pkg.main as plugin_main  # noqa: E402

plugin_main.ComfyUIPlugin._auto_update_schema = lambda self: None

T2I_WORKFLOW = {
    "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "a.safetensors"}},
    "2": {"class_type": "KSampler", "inputs": {"seed": 1, "model": ["1", 0]}},
}

REVERSE_WORKFLOW = {
    "1": {"class_type": "LoadImage", "inputs": {"image": "example.png"}},
    "2": {"class_type": "WD14TaggerPlus", "inputs": {"image": ["1", 0]}},
    "3": {"class_type": "DanbooruTagClassifier", "inputs": {"原始标签": ["2", 0]}},
}


class WorkflowExcludeTest(unittest.TestCase):
    def setUp(self):
        # 用固定路径（沙箱下 mkdtemp 后新建子目录会被拒绝），每个用例前清空重建。
        # 候选目录按顺序尝试：环境变量 → 系统临时目录 → D:\work\tmp（安装版下前者不可写时兜底）
        base = None
        for root in (
            os.environ.get("WF_EXCLUDE_TEST_DIR"),
            str(Path(tempfile.gettempdir()) / "_wf_exclude_tests"),
            str(Path(__file__).resolve().parent.parent / ".testtmp" / "_wf_exclude_tests"),
        ):
            if not root:
                continue
            candidate = Path(root) / "case"
            try:
                candidate.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                continue
            base = candidate
            break
        if base is None:
            raise unittest.SkipTest("无可写的测试临时目录")
        if base.exists():
            shutil.rmtree(base, ignore_errors=True)
        self.tmp = base
        self.workflow_dir = self.tmp / "workflow"
        self.workflow_dir.mkdir(parents=True)
        (self.tmp / "output").mkdir()

        self._write("normal_t2i_api.json", T2I_WORKFLOW)
        self._write("wd_reverse_api.json", REVERSE_WORKFLOW)
        self._write("my_reverse.json", REVERSE_WORKFLOW)
        self._write("bad.json", "not a json object")
        (self.workflow_dir / "aux.steps.json").write_text("{}", encoding="utf-8")

        self.plugin = self._make_plugin()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, name, payload):
        path = self.workflow_dir / name
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def _make_plugin(self):
        outer = self

        class TestPlugin(plugin_main.ComfyUIPlugin):
            def _get_persistent_dir(self):
                return outer.tmp

        class FakeContext:
            def register_web_api(self, *args, **kwargs):
                return None

        plugin = TestPlugin(FakeContext(), {})
        plugin.data_dir = self.tmp
        plugin.workflow_dir = self.workflow_dir
        plugin.output_dir = self.tmp / "output"
        return plugin

    def test_reverse_workflow_detected(self):
        self.assertTrue(self.plugin._is_tag_reverse_workflow("wd_reverse_api.json"))
        self.assertTrue(self.plugin._is_tag_reverse_workflow("my_reverse.json"))

    def test_normal_workflow_not_detected(self):
        self.assertFalse(self.plugin._is_tag_reverse_workflow("normal_t2i_api.json"))

    def test_missing_and_broken_files_are_safe(self):
        self.assertFalse(self.plugin._is_tag_reverse_workflow("nope.json"))
        self.assertFalse(self.plugin._is_tag_reverse_workflow("bad.json"))

    def test_selectable_excludes_reverse_and_aux(self):
        names = self.plugin._selectable_workflow_names()
        self.assertIn("normal_t2i_api.json", names)
        self.assertNotIn("wd_reverse_api.json", names)
        self.assertNotIn("my_reverse.json", names)
        self.assertNotIn("aux.steps.json", names)

    def test_sampler_workflow_with_tagger_is_kept(self):
        """既含 WD14 又含采样节点的是「图 + 反推」组合流，保留在出图列表。"""
        mixed = dict(T2I_WORKFLOW)
        mixed["9"] = {"class_type": "WD14TaggerPlus", "inputs": {"image": ["1", 0]}}
        self._write("mixed_api.json", mixed)
        self.assertFalse(self.plugin._is_tag_reverse_workflow("mixed_api.json"))
        self.assertIn("mixed_api.json", self.plugin._selectable_workflow_names())

    def test_cache_invalidated_on_rewrite(self):
        self.assertFalse(self.plugin._is_tag_reverse_workflow("normal_t2i_api.json"))
        self._write("normal_t2i_api.json", REVERSE_WORKFLOW)
        self.assertTrue(self.plugin._is_tag_reverse_workflow("normal_t2i_api.json"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
