# -*- coding: utf-8 -*-
"""反推 tag 后端逻辑单元测试（不联网）。"""
import io
import json
import os
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# 隔离环境可能缺少 AstrBot / aiohttp，仅在缺失时注入最小桩。
try:
    import aiohttp  # noqa: F401
except ModuleNotFoundError:
    aiohttp_stub = types.ModuleType("aiohttp")
    aiohttp_stub.ClientTimeout = lambda **kwargs: kwargs
    aiohttp_stub.ClientSession = object
    aiohttp_stub.FormData = object
    sys.modules["aiohttp"] = aiohttp_stub
try:
    import astrbot.api  # noqa: F401
except ModuleNotFoundError:
    astrbot_stub = types.ModuleType("astrbot")
    astrbot_stub.__path__ = []
    astrbot_api_stub = types.ModuleType("astrbot.api")
    astrbot_api_stub.logger = types.SimpleNamespace(
        info=lambda *a, **k: None, warning=lambda *a, **k: None,
        error=lambda *a, **k: None, exception=lambda *a, **k: None,
    )
    sys.modules.setdefault("astrbot", astrbot_stub)
    sys.modules["astrbot.api"] = astrbot_api_stub

from comfyui_api import ComfyUI  # noqa: E402


def load_template():
    with io.open(ROOT / "workflow" / "wd_reverse_api.json", encoding="utf-8") as f:
        return json.load(f)


class TagReverseTransformTest(unittest.TestCase):
    def test_template_has_required_nodes(self):
        wf = load_template()
        classes = {n["class_type"] for n in wf.values()}
        self.assertIn("LoadImage", classes)
        self.assertIn("WD14TaggerPlus", classes)
        self.assertIn("DanbooruTagClassifier", classes)

    def test_template_text_node_is_empty(self):
        """LoadImage 的 image 字段必须留空或占位，运行期才写入真实文件名。"""
        wf = load_template()
        image_nodes = [n for n in wf.values() if n["class_type"] == "LoadImage"]
        self.assertEqual(len(image_nodes), 1)
        self.assertEqual(image_nodes[0]["inputs"]["image"], "example.png")

    def test_template_api_query_off(self):
        wf = load_template()
        classifier = [n for n in wf.values() if n["class_type"] == "DanbooruTagClassifier"][0]
        self.assertIs(classifier["inputs"]["启用API查询"], False)
        self.assertEqual(classifier["inputs"]["分类模式"], "D站模式")

    def test_categories_table(self):
        cats = ComfyUI.TAG_REVERSE_CATEGORIES
        self.assertEqual(len(cats), 14)
        self.assertEqual([c[2] for c in cats], list(range(14)))
        self.assertEqual(cats[0][1], "全部标签")
        self.assertEqual(cats[13][1], "未分类标签")

    def test_find_first_node_id(self):
        wf = load_template()
        node_id = ComfyUI._find_first_node_id(wf, "LoadImage")
        self.assertIsNotNone(node_id)
        self.assertEqual(wf[node_id]["class_type"], "LoadImage")
        self.assertIsNone(ComfyUI._find_first_node_id(wf, "NotARealNode"))

    def test_prune_dependent_nodes_removes_downstream(self):
        wf = {
            "1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
            "2": {"class_type": "DanbooruTextPassthrough", "inputs": {"prompt_text": "x", "text": ["1", 0]}},
            "3": {"class_type": "ShowAnything", "inputs": {"text": ["2", 0]}},
            "4": {"class_type": "Other", "inputs": {"x": ["1", 0]}},
        }
        removed = ComfyUI._prune_dependent_nodes(wf, ["2"])
        self.assertEqual(removed, ["2", "3"])
        self.assertEqual(sorted(wf.keys()), ["1", "4"])

    def test_prune_keeps_unrelated_chain(self):
        wf = load_template()
        wf["9"] = {"class_type": "DanbooruTextPassthrough", "inputs": {"prompt_text": "", "text": ["3", 0]}}
        wf["10"] = {"class_type": "ShowAnything", "inputs": {"text": ["9", 0]}}
        removed = ComfyUI._prune_dependent_nodes(wf, ["9"])
        self.assertEqual(removed, ["10", "9"])
        self.assertEqual(wf["3"]["class_type"], "DanbooruTagClassifier")

    def test_parse_outputs(self):
        outputs = {
            "comfybot_tagcat_0": {"text": ["1girl, solo, standing"]},
            "comfybot_tagcat_8": {"text": ["standing, leaning_forward"]},
            "comfybot_tagcat_3": {"text": [""]},
        }
        plan = [
            ("comfybot_tagcat_0", "all", "全部标签"),
            ("comfybot_tagcat_3", "character", "角色标签"),
            ("comfybot_tagcat_8", "pose", "姿势标签"),
            ("comfybot_tagcat_99", "missing", "缺失"),
        ]
        got = ComfyUI._parse_tagcat_outputs(outputs, plan)
        self.assertEqual(got[0]["tags"], ["1girl", "solo", "standing"])
        self.assertEqual(got[1]["tags"], [])
        self.assertEqual(got[2]["tags"], ["standing", "leaning_forward"])
        self.assertEqual(got[3]["tags"], [])

    def test_parse_outputs_handles_plain_string(self):
        got = ComfyUI._parse_tagcat_outputs({"n": {"text": "a, b"}}, [("n", "all", "全部")])
        self.assertEqual(got[0]["tags"], ["a", "b"])

    def test_build_plan_when_classifier_present(self):
        api = ComfyUI.__new__(ComfyUI)
        api.tag_reverse_enable_api_query = False
        wf = load_template()
        plan, err = api._tag_reverse_plan(wf, 3)
        self.assertIsNone(err)
        self.assertEqual(len(plan), 14)
        self.assertEqual(plan[0][0], "comfybot_tagcat_0")
        self.assertEqual(plan[13][2], "未分类标签")

    def test_build_plan_without_classifier(self):
        api = ComfyUI.__new__(ComfyUI)
        wf = {"1": {"class_type": "LoadImage", "inputs": {}}, "2": {"class_type": "WD14TaggerPlus", "inputs": {}}}
        plan, err = api._tag_reverse_plan(wf, None)
        self.assertIsNone(err)
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0][3], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
