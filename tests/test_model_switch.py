import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

# The isolated DSH Python runtime may not include AstrBot/aiohttp. Provide minimal
# import-time stubs only when those external dependencies are absent.
try:
    import aiohttp  # noqa: F401
except ModuleNotFoundError:
    aiohttp_stub = types.ModuleType("aiohttp")
    aiohttp_stub.ClientTimeout = lambda **kwargs: kwargs
    aiohttp_stub.ClientSession = object
    sys.modules["aiohttp"] = aiohttp_stub
try:
    import astrbot.api  # noqa: F401
except ModuleNotFoundError:
    astrbot_stub = types.ModuleType("astrbot")
    astrbot_stub.__path__ = []
    astrbot_api_stub = types.ModuleType("astrbot.api")
    astrbot_api_stub.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None)
    sys.modules.setdefault("astrbot", astrbot_stub)
    sys.modules["astrbot.api"] = astrbot_api_stub

from comfyui_api import ComfyUI


class ModelFamilyTests(unittest.TestCase):
    def test_family_precedence_keeps_anime_separate_from_krea2(self):
        self.assertEqual(ComfyUI._model_family("Anime_Krea2_workflow.json"), "anime")
        self.assertEqual(ComfyUI._model_family("Krea2_v1.safetensors"), "krea2")
        self.assertEqual(ComfyUI._model_family("Anima_lh3d.json"), "anima")
        self.assertEqual(ComfyUI._model_family("other.json"), "unknown")


class ModelSwitchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.workflow_dir = Path("C:/fixture/workflow")
        self.workflow_path = self.workflow_dir / "Anime_workflow.json"
        self.workflow = {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "anime_v1.safetensors"}},
            "2": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "realistic_v1.safetensors"}},
        }
        self.api = ComfyUI.__new__(ComfyUI)
        self.api.url = "http://comfy.invalid"
        self.api.wf_filename = self.workflow_path.name
        self.api.workflow_dir = self.workflow_dir
        self.api.workflow_path = self.workflow_path
        self.api._load_workflow = lambda: json.loads(json.dumps(self.workflow))
        self.cache_cleared = False
        self.api._clear_lora_caches = lambda: setattr(self, "cache_cleared", True)

    async def test_lists_supported_loaders_and_filters_by_workflow_family(self):
        response_by_url = {
            "http://comfy.invalid/object_info/UNETLoader": {"UNETLoader": {"input": {"required": {"unet_name": [["anime_v2.safetensors", "krea2_model.safetensors", "mystery_model.safetensors"]]}}}},
            "http://comfy.invalid/object_info/CheckpointLoaderSimple": {"CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["photo_realistic.safetensors", "anime_ckpt.safetensors"]]}}}},
        }
        class Response:
            def __init__(self, data): self.status, self.data = 200, data
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def json(self, **kwargs): return self.data
        class Session:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def get(self, url): return Response(response_by_url[url])
        with patch("comfyui_api.aiohttp.ClientSession", Session):
            context = await self.api.get_model_switch_context()
        self.assertEqual([x["node_id"] for x in context["loaders"]], ["1", "2"])
        self.assertEqual(context["loaders"][0]["options"], ["anime_v1.safetensors", "anime_v2.safetensors"])
        self.assertEqual(context["loaders"][1]["options"], ["anime_ckpt.safetensors"])
        self.assertEqual(context["loaders"][0]["unknown_count"], 1)
        self.assertNotIn("krea2_model.safetensors", context["loaders"][0]["options"])
        self.assertNotIn("mystery_model.safetensors", context["loaders"][0]["options"])
        self.assertEqual(context["loaders"][1]["current"], "realistic_v1.safetensors")
        self.assertNotIn("realistic_v1.safetensors", context["loaders"][0]["options"])

    async def test_switch_backups_then_atomically_replaces_and_clears_cache(self):
        async def context():
            return {"loaders": [{"node_id": "1", "input_key": "unet_name", "model_type": "UNet", "options": ["anime_v2.safetensors"]}]}
        self.api.get_model_switch_context = context
        with (
            patch("comfyui_api.Path.resolve", autospec=True, side_effect=lambda path, strict=False: path),
            patch("comfyui_api.Path.mkdir") as mkdir,
            patch("comfyui_api.Path.exists", return_value=False),
            patch("shutil.copy2") as copy2,
            patch("builtins.open", autospec=True) as open_file,
            patch("comfyui_api.os.replace") as replace,
        ):
            ok, message = await self.api.set_workflow_model("1", "anime_v2.safetensors")
        self.assertTrue(ok, message)
        mkdir.assert_called_once()
        copy2.assert_called_once()
        self.assertEqual(open_file.call_count, 1)
        self.assertEqual(replace.call_count, 1)
        written_json = "".join(c.args[0] for c in open_file.return_value.__enter__.return_value.write.call_args_list)
        self.assertEqual(json.loads(written_json)["1"]["inputs"]["unet_name"], "anime_v2.safetensors")
        self.assertEqual(replace.call_args.args[1], self.workflow_path)
        self.assertTrue(self.cache_cleared)

    async def test_rejects_path_escape_and_unlisted_model(self):
        async def context():
            return {"loaders": [{"node_id": "1", "input_key": "unet_name", "model_type": "UNet", "options": ["anime_v2.safetensors"]}]}
        self.api.get_model_switch_context = context
        ok, _ = await self.api.set_workflow_model("1", "not-listed.safetensors")
        self.assertFalse(ok)
        self.api.workflow_path = self.workflow_dir.parent / "outside.json"
        with patch("comfyui_api.Path.resolve", autospec=True, side_effect=lambda path, strict=False: path):
            ok, message = await self.api.set_workflow_model("1", "anime_v2.safetensors")
        self.assertFalse(ok)
        self.assertIn("阻止写入", message)


class PerGenerationLoraTests(unittest.IsolatedAsyncioTestCase):
    async def test_generate_posts_lora_changes_without_mutating_source_workflow(self):
        source = {
            "10": {"inputs": {"loras": {"__value__": [
                {"name": "default-a.safetensors", "active": True, "strength": "0.7", "clipStrength": "0.7"},
                {"name": "default-b.safetensors", "active": True, "strength": "1", "clipStrength": "1"},
            ]}}}
        }
        selections = [
            {"name": "!clear_defaults", "control": "clear_defaults"},
            {"name": "default-a.safetensors", "strength": 0.35, "clip_strength": 0.6},
        ]
        api = ComfyUI.__new__(ComfyUI)
        api.lora_control_enabled = True
        api.keep_workflow_defaults_when_selected = True
        api._load_workflow = lambda: json.loads(json.dumps(source))
        api.resolve_lora_selections = lambda requested: selections
        api._inject_selected_lora_prompt_hints = lambda prompt, resolved: (prompt, [])
        api._inject_params = lambda workflow, prompt, resolved: api._apply_lora_selections(workflow, resolved)
        api._apply_size_override = lambda workflow, width, height: 0
        api.url = "http://comfy.invalid"
        posted = {}

        class Response:
            status = 400
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False

        class Session:
            def __init__(self, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            def post(self, url, json):
                posted.update(json)
                return Response()

        with patch("comfyui_api.aiohttp.ClientSession", Session):
            image, error = await api.generate("test prompt", lora_selections=selections)

        self.assertIsNone(image)
        self.assertIn("连接 ComfyUI 失败", error)
        posted_items = posted["prompt"]["10"]["inputs"]["loras"]["__value__"]
        self.assertEqual(posted_items[0]["active"], True)
        self.assertEqual(posted_items[0]["strength"], "0.35")
        self.assertEqual(posted_items[0]["clipStrength"], "0.6")
        self.assertEqual(posted_items[1]["active"], False)
        self.assertEqual(source["10"]["inputs"]["loras"]["__value__"][0]["strength"], "0.7")
        self.assertEqual(source["10"]["inputs"]["loras"]["__value__"][1]["active"], True)


if __name__ == "__main__":
    unittest.main()
