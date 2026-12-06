import ast
import asyncio
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch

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
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "anime_checkpoint.safetensors"}},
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
        api.lora_control_enabled = False
        api.keep_workflow_defaults_when_selected = True
        api._load_workflow = lambda: json.loads(json.dumps(source))
        api.resolve_lora_selections = lambda requested: selections
        api._inject_selected_lora_prompt_hints = lambda prompt, resolved: (prompt, [])
        applied_flags = []
        api._inject_params = lambda workflow, prompt, resolved, **kwargs: (
            applied_flags.append(kwargs.get("apply_lora_selections", False)),
            api._apply_lora_selections(workflow, resolved),
        )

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
            image, error, metadata = await api.generate(
                "test prompt", lora_selections=selections, apply_lora_selections=True, return_metadata=True
            )

        self.assertIsNone(image)
        self.assertIn("连接 ComfyUI 失败", error)
        self.assertEqual(metadata["models"], [{"node_id": "1", "type": "Checkpoint", "name": "anime_checkpoint.safetensors"}])
        posted_items = posted["prompt"]["10"]["inputs"]["loras"]["__value__"]
        self.assertEqual(posted_items[0]["active"], True)
        self.assertEqual(posted_items[0]["strength"], "0.35")
        self.assertEqual(posted_items[0]["clipStrength"], "0.6")
        self.assertEqual(posted_items[1]["active"], False)
        self.assertEqual(applied_flags, [True])
        self.assertEqual(source["10"]["inputs"]["loras"]["__value__"][0]["strength"], "0.7")
        self.assertEqual(source["10"]["inputs"]["loras"]["__value__"][1]["active"], True)

        # Existing callers keep the original (image, error) contract by default.
        with patch("comfyui_api.aiohttp.ClientSession", Session):
            legacy_result = await api.generate("compatibility check")
        self.assertEqual(len(legacy_result), 2)

    def test_model_snapshot_extracts_checkpoint_and_unet_loaders(self):
        snapshot = ComfyUI._extract_generation_models({
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "base.safetensors"}},
            "2": {"class_type": "UNETLoaderGGUF", "inputs": {"unet_name": "anime.gguf"}},
            "3": {"class_type": "KSampler", "inputs": {}},
        })
        self.assertEqual(snapshot, [
            {"node_id": "1", "type": "Checkpoint", "name": "base.safetensors"},
            {"node_id": "2", "type": "UNet", "name": "anime.gguf"},
        ])


class HistoryModelRecordTests(unittest.IsolatedAsyncioTestCase):
    async def test_record_generation_serializes_checkpoint_snapshot(self):
        source = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        plugin_class = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == "ComfyUIPlugin")
        method = next(node for node in plugin_class.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "_record_generation")
        isolated = ast.Module(body=[method], type_ignores=[])
        ast.fix_missing_locations(isolated)
        namespace = {"time": types.SimpleNamespace(time=lambda: 1234), "json": json}
        exec(compile(isolated, "main.py", "exec"), namespace)

        plugin = types.SimpleNamespace(
            _page_lock=asyncio.Lock(),
            history_path="history.jsonl",
            api=types.SimpleNamespace(wf_filename="active.json", width=832, height=1216),
        )
        handle = mock_open()
        with patch("builtins.open", handle):
            await namespace["_record_generation"](
                plugin,
                "image.png",
                "sample prompt",
                "webui",
                models=[{"node_id": "7", "type": "Checkpoint", "name": "model.safetensors"}],
            )
        handle().write.assert_called_once()
        entry = json.loads(handle().write.call_args.args[0])
        self.assertEqual(entry["models"], [{"node_id": "7", "type": "Checkpoint", "name": "model.safetensors"}])
        self.assertEqual(entry["file"], "image.png")
        self.assertEqual(entry["workflow"], "active.json")


class WorkflowLoraCatalogTests(unittest.TestCase):
    def test_embedded_workflow_loras_are_discovered_without_llm_toggle(self):
        api = ComfyUI.__new__(ComfyUI)
        api.lora_control_enabled = False
        api.inject_lora_catalog = True
        api.lora_scan_roots = []
        api.workflow_path = Path("/fixtures/MiaoMiao_api.json")
        api.wf_filename = api.workflow_path.name
        api._lora_context_cache_key = None
        api._lora_context_cache = None
        api._lora_context_cache_at = 0.0
        workflow = {
            "50": {"class_type": "Lora Loader (LoraManager)", "inputs": {"loras": {"__value__": [
                {"name": "alpha.safetensors", "active": True, "strength": "0.7", "clipStrength": "0.6"},
                {"name": "beta.safetensors", "active": False, "strength": 1, "clipStrength": 1},
            ]}}},
        }
        api._load_workflow = lambda: workflow
        api._merge_scanned_lora_catalog = lambda catalog: catalog
        api._apply_manifest_metadata = lambda catalog: catalog
        context = api.get_lora_runtime_context()
        self.assertTrue(context["supported"])
        self.assertEqual(set(context["catalog"]), {"alpha.safetensors", "beta.safetensors"})


class PageLorasEndpointTests(unittest.IsolatedAsyncioTestCase):
    def test_endpoint_source_no_longer_gates_catalog_on_llm_flag(self):
        source = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        plugin_class = next(node for node in module.body if isinstance(node, ast.ClassDef) and node.name == "ComfyUIPlugin")
        endpoint = next(node for node in plugin_class.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "page_loras")
        endpoint_module = ast.Module(body=[endpoint], type_ignores=[])
        ast.fix_missing_locations(endpoint_module)
        namespace = {"asyncio": asyncio}
        exec(compile(endpoint_module, "main.py", "exec"), namespace)
        page_loras = namespace["page_loras"]

        class API:
            wf_filename = "active.json"
            lora_strength_min = 0.0
            lora_strength_max = 1.5
            max_lora_count = 4
            def get_lora_runtime_context(self):
                return {"supported": True, "catalog": {"x": {"workflow_name": "x", "default_strength": 0.7, "default_clip_strength": 0.6, "trigger_options": [], "tags": []}}}
            @staticmethod
            def _coerce_lora_strength(value, default):
                return float(default if value in (None, "") else value)

        plugin = type("PluginFixture", (), {})()
        plugin._plugin_page_identity = lambda: "dashboard-user"
        plugin.api = API()
        plugin.lora_control_enabled = False
        result = asyncio.run(page_loras(plugin))
        self.assertEqual(result["status"], "ok")
        self.assertFalse(result["data"]["enabled"])
        self.assertEqual(len(result["data"]["items"]), 1)


if __name__ == "__main__":
    unittest.main()
