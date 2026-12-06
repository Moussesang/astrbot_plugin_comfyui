"""Unit tests for per-page img2img workflow threading (no ComfyUI / no network)."""

import asyncio
import json
import os
import shutil
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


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


BASE = _test_dir("_i2i_wf_tests")

sys.path.insert(0, str(_astrbot_app()))
sys.path.insert(0, str(ROOT))

_pkg = types.ModuleType("i2i_wf_pkg")
_pkg.__path__ = [str(ROOT)]
sys.modules["i2i_wf_pkg"] = _pkg

import i2i_wf_pkg.comfyui_api as api_mod  # noqa: E402

WORKFLOW_STUB = {
    "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "x.safetensors", "weight_dtype": "default"}},
    "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "a", "clip": ["1", 0]}},
    "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "b", "clip": ["1", 0]}},
    "4": {
        "class_type": "KSampler",
        "inputs": {
            "seed": 1, "steps": 20, "cfg": 5.0, "sampler_name": "euler", "scheduler": "normal",
            "denoise": 1.0, "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0],
            "latent_image": ["5", 0],
        },
    },
    "5": {"class_type": "EmptyLatentImage", "inputs": {"width": 512, "height": 512, "batch_size": 1}},
    "6": {"class_type": "VAEDecode", "inputs": {"samples": ["4", 0], "vae": ["7", 0]}},
    "7": {"class_type": "VAELoader", "inputs": {"vae_name": "v.safetensors"}},
}

# 模拟 K2-Anything2Real-V3 这类原生图生图工作流：自带 LoadImage + VAEEncode，
# 两个 KSampler —— 4 号是图生图采样阶段（潜空间来自 8 号 VAEEncode），9 号是
# 细化阶段（潜空间来自 11 号编辑模型）。整条链没有任何 Empty*Latent* 节点。
NATIVE_WORKFLOW_STUB = {
    "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "krea2.safetensors", "weight_dtype": "default"}},
    "2": {"class_type": "CLIPTextEncode", "inputs": {"text": "a", "clip": ["10", 0]}},
    "3": {"class_type": "CLIPTextEncode", "inputs": {"text": "b", "clip": ["10", 0]}},
    "4": {
        "class_type": "KSampler",
        "inputs": {
            "seed": 1, "steps": 20, "cfg": 5.0, "sampler_name": "euler", "scheduler": "normal",
            "denoise": 0.18, "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0],
            "latent_image": ["8", 0],
        },
    },
    "5": {"class_type": "VAEDecode", "inputs": {"samples": ["4", 0], "vae": ["6", 0]}},
    "6": {"class_type": "VAELoader", "inputs": {"vae_name": "v.safetensors"}},
    "7": {"class_type": "LoadImage", "inputs": {"image": "ComfyUI_00001_.png"}},
    "8": {"class_type": "VAEEncode", "inputs": {"pixels": ["12", 0], "vae": ["6", 0]}},
    "9": {
        "class_type": "KSampler",
        "inputs": {
            "seed": 2, "steps": 8, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple",
            "denoise": 1.0, "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0],
            "latent_image": ["11", 2],
        },
    },
    "10": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl.safetensors", "type": "krea2"}},
    "11": {"class_type": "Easy_QwenEdit2509", "inputs": {"image1": ["12", 0], "latent_image": ["12", 0]}},
    "12": {"class_type": "ImageScaleToTotalPixels", "inputs": {"megapixels": 1.5, "image": ["7", 0]}},
    "13": {"class_type": "SaveImage", "inputs": {"images": ["5", 0]}},
}

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print(f"PASS {name}")
    else:
        print(f"FAIL {name} {detail}")
        FAILS.append(name)


def reset_case():
    if BASE.exists():
        shutil.rmtree(BASE, ignore_errors=True)
    (BASE / "workflow").mkdir(parents=True, exist_ok=True)
    (BASE / "output").mkdir(parents=True, exist_ok=True)
    for name in ("main_api.json", "alt_api.json"):
        (BASE / "workflow" / name).write_text(json.dumps(WORKFLOW_STUB), encoding="utf-8")
    (BASE / "workflow" / "native_api.json").write_text(json.dumps(NATIVE_WORKFLOW_STUB), encoding="utf-8")
    (BASE / "workflow" / "rev_api.json").write_text(
        json.dumps({"1": {"class_type": "WD14TaggerPlus", "inputs": {}}}), encoding="utf-8"
    )


def make_api():
    cfg = {"server_address": "127.0.0.1:8188", "workflow_settings": {"json_file": "main_api.json"}}
    return api_mod.ComfyUI(cfg, data_dir=BASE)


def main():
    reset_case()
    api = make_api()

    check("resolve none -> global", api._resolve_workflow_path(None) == BASE / "workflow" / "main_api.json")
    check("resolve empty -> global", api._resolve_workflow_path("") == BASE / "workflow" / "main_api.json")
    check("resolve name", api._resolve_workflow_path("alt_api.json") == BASE / "workflow" / "alt_api.json")
    for bad in ("../x.json", "a/b.json", "a\\b.json"):
        try:
            api._resolve_workflow_path(bad)
            check(f"reject {bad}", False, "no raise")
        except ValueError:
            check(f"reject {bad}", True)

    before = api.workflow_path
    wf_alt = api._load_workflow("alt_api.json")
    check("load alt", isinstance(wf_alt, dict) and "4" in wf_alt)
    check("global pointer untouched", api.workflow_path == before)

    ctx_main = api.get_lora_runtime_context()
    ctx_alt = api.get_lora_runtime_context("alt_api.json")
    check("manifest main", ctx_main["manifest_path"].endswith("main_api.lora.json"), ctx_main["manifest_path"])
    check("manifest alt", ctx_alt["manifest_path"].endswith("alt_api.lora.json"), ctx_alt["manifest_path"])
    check("cache key follows arg", str(api._lora_context_cache_key[0]).endswith("alt_api.json"))

    (BASE / "workflow" / "alt_api.steps.json").write_text('{"4": {"steps": 12}}', encoding="utf-8")
    check("steps alt", api._load_steps_override("alt_api.json") == {"4": 12}, api._load_steps_override("alt_api.json"))
    check("steps main empty", api._load_steps_override() == {})

    # generate_img2img with a missing image: metadata must already name the chosen workflow,
    # and the global pointer must stay untouched.
    missing = BASE / "output" / "nope.png"
    out = asyncio.new_event_loop().run_until_complete(
        api.generate_img2img("hello", str(missing), denoise=0.5, return_metadata=True, workflow_file="alt_api.json")
    )
    check("generate returns metadata", isinstance(out, tuple) and len(out) == 3, out)
    check("meta workflow alt", (out[2] or {}).get("workflow") == "alt_api.json", (out[2] or {}).get("workflow"))
    check("generate errored softly", out[0] is None and isinstance(out[1], str), out)
    check("global pointer still main", api.workflow_path == BASE / "workflow" / "main_api.json")

    out_bad = asyncio.new_event_loop().run_until_complete(
        api.generate_img2img("hello", str(missing), denoise=0.5, return_metadata=True, workflow_file="rev_api.json")
    )
    check("generate bad wf tolerated", isinstance(out_bad, tuple) and out_bad[0] is None, out_bad)

    # ---- 模型下拉：仅本次生成的模型覆盖 ----
    wf_copy = json.loads(json.dumps(WORKFLOW_STUB))
    api._apply_model_override(wf_copy, {"node_id": "1", "model_name": "picked.safetensors"})
    check("override writes unet_name", wf_copy["1"]["inputs"]["unet_name"] == "picked.safetensors")
    check("override keeps other fields", wf_copy["1"]["inputs"]["weight_dtype"] == "default")

    try:
        api._apply_model_override(wf_copy, {"node_id": "999", "model_name": "x"})
        check("override unknown node rejected", False, "no raise")
    except ValueError:
        check("override unknown node rejected", True)

    try:
        api._apply_model_override(wf_copy, {"node_id": "2", "model_name": "x"})
        check("override non-loader rejected", False, "no raise")
    except ValueError:
        check("override non-loader rejected", True)

    loop = asyncio.new_event_loop()
    check("override empty pair", loop.run_until_complete(api.resolve_model_override(None, "", "")) == (None, None))
    check(
        "override partial rejected",
        loop.run_until_complete(api.resolve_model_override(None, "1", ""))[1] == "模型选择不完整：需要同时指定加载器节点与模型名",
    )

    async def _fake_ctx(workflow_file=None):
        return {
            "workflow": "main_api.json",
            "loaders": [{"node_id": "1", "model_type": "UNet", "input_key": "unet_name",
                         "current": "x.safetensors", "options": ["x.safetensors", "picked.safetensors"]}],
        }

    real_ctx = api.get_model_switch_context
    api.get_model_switch_context = _fake_ctx
    override, err2 = loop.run_until_complete(api.resolve_model_override(None, "1", "picked.safetensors"))
    check("override resolved", err2 is None and override == {"node_id": "1", "model_name": "picked.safetensors", "input_key": "unet_name"}, (override, err2))
    _, err3 = loop.run_until_complete(api.resolve_model_override(None, "1", "absent.safetensors"))
    check("override incompatible rejected", isinstance(err3, str) and "兼容候选" in err3, err3)
    _, err4 = loop.run_until_complete(api.resolve_model_override(None, "8", "x.safetensors"))
    check("override missing loader rejected", isinstance(err4, str) and "没有加载器节点" in err4, err4)
    api.get_model_switch_context = real_ctx

    out_ovr = loop.run_until_complete(
        api.generate_img2img("hello", str(missing), denoise=0.5, return_metadata=True,
                             workflow_file="alt_api.json", model_override={"node_id": "1", "model_name": "picked.safetensors"})
    )
    check("override recorded in metadata", (out_ovr[2] or {}).get("model_override", {}).get("model_name") == "picked.safetensors", out_ovr[2])
    check("override does not touch disk", json.loads((BASE / "workflow" / "alt_api.json").read_text(encoding="utf-8"))["1"]["inputs"]["unet_name"] == "x.safetensors")

    # ---- 0% 力度：不重绘，跳过原图上传与 VAEEncode，按文生图生成 ----
    uploads = []

    async def _fake_upload(path):
        uploads.append(path)
        return "comfybot_fake.png", None

    async def _fake_prompt(self, url, json=None, **kwargs):
        submitted.append(json)
        raise RuntimeError("stop after submit")

    submitted = []
    api.upload_image = _fake_upload
    real_post = api_mod.aiohttp.ClientSession

    class _Recorder:
        def __call__(self, *args, **kwargs):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def post(self, url, json=None, **kwargs):
            submitted.append(json)
            raise RuntimeError("stop after submit")

        def get(self, url, **kwargs):
            raise RuntimeError("stop after submit")

    api_mod.aiohttp.ClientSession = _Recorder()
    try:
        out_zero = loop.run_until_complete(
            api.generate_img2img("hello", str(missing), denoise=0, return_metadata=True, workflow_file="alt_api.json")
        )
    finally:
        api_mod.aiohttp.ClientSession = real_post

    check("denoise 0 does not upload the source image", uploads == [], uploads)
    submitted_wf = (submitted[0] or {}).get("prompt") if submitted else None
    check("denoise 0 still submits the workflow", isinstance(submitted_wf, dict), submitted_wf)
    if isinstance(submitted_wf, dict):
        classes = {str(node.get("class_type")) for node in submitted_wf.values() if isinstance(node, dict)}
        check("denoise 0 skips LoadImage/VAEEncode", "LoadImage" not in classes and "VAEEncode" not in classes, classes)
        check("denoise 0 keeps the empty latent", "EmptyLatentImage" in classes, classes)
        check("denoise 0 writes the prompt", submitted_wf["2"]["inputs"]["text"] == "hello", submitted_wf["2"]["inputs"])
        check("denoise 0 keeps sampler latent on EmptyLatent",
              submitted_wf["4"]["inputs"]["latent_image"] == ["5", 0], submitted_wf["4"]["inputs"]["latent_image"])

    # 空描述：保留工作流自带提示词，不写入空串
    uploaded_blank = []
    submitted.clear()

    async def _fake_upload2(path):
        uploaded_blank.append(path)
        return "comfybot_fake.png", None

    api.upload_image = _fake_upload2
    api_mod.aiohttp.ClientSession = _Recorder()
    try:
        loop.run_until_complete(
            api.generate_img2img("", str(missing), denoise=0, return_metadata=True, workflow_file="alt_api.json")
        )
    finally:
        api_mod.aiohttp.ClientSession = real_post
    blank_wf = (submitted[0] or {}).get("prompt") if submitted else None
    check("blank prompt keeps workflow text",
          isinstance(blank_wf, dict) and blank_wf["2"]["inputs"]["text"] == "a",
          (blank_wf or {}).get("2"))

    # ---- 100% 力度：完全重画，仍走图生图改造，denoise 写 1.0 ----
    uploaded_full = []
    submitted.clear()

    async def _fake_upload3(path):
        uploaded_full.append(path)
        return "comfybot_full.png", None

    api.upload_image = _fake_upload3
    api_mod.aiohttp.ClientSession = _Recorder()
    try:
        loop.run_until_complete(
            api.generate_img2img("hello", str(missing), denoise=1.0, return_metadata=True, workflow_file="alt_api.json")
        )
    finally:
        api_mod.aiohttp.ClientSession = real_post
    full_wf = (submitted[0] or {}).get("prompt") if submitted else None
    check("denoise 1 uploads the source image", uploaded_full == [str(missing)], uploaded_full)
    if isinstance(full_wf, dict):
        full_classes = {str(node.get("class_type")) for node in full_wf.values() if isinstance(node, dict)}
        check("denoise 1 builds LoadImage/VAEEncode",
              "LoadImage" in full_classes and "VAEEncode" in full_classes, full_classes)
        check("denoise 1 writes denoise 1.0", full_wf["4"]["inputs"]["denoise"] == 1.0, full_wf["4"]["inputs"]["denoise"])

    # ---- 原生图生图工作流 0% 力度：补空潜空间，只改图生图采样阶段 ----
    native_uploads = []
    submitted.clear()

    async def _fake_upload_native(path):
        native_uploads.append(path)
        return "comfybot_native.png", None

    api.upload_image = _fake_upload_native
    api._latent_class_cache = {}
    submitted.clear()
    api_mod.aiohttp.ClientSession = _Recorder()
    try:
        out_native = loop.run_until_complete(
            api.generate_img2img("hello", str(missing), denoise=0, return_metadata=True,
                                 workflow_file="native_api.json")
        )
    finally:
        api_mod.aiohttp.ClientSession = real_post

    native_wf = (submitted[0] or {}).get("prompt") if submitted else None
    check("native 0% still submits", isinstance(native_wf, dict), native_wf or out_native)
    if isinstance(native_wf, dict):
        native_classes = {str(node.get("class_type")) for node in native_wf.values() if isinstance(node, dict)}
        empty_ids = [nid for nid, node in native_wf.items()
                     if isinstance(node, dict) and "Empty" in str(node.get("class_type") or "")
                     and "Latent" in str(node.get("class_type") or "")]
        check("native 0% creates an empty latent", len(empty_ids) == 1, empty_ids)
        latent_node = native_wf[empty_ids[0]] if empty_ids else {}
        check("native 0% empty latent is sized", isinstance(latent_node.get("inputs"), dict)
              and int(latent_node["inputs"].get("width", 0)) >= 256
              and int(latent_node["inputs"].get("height", 0)) >= 256, latent_node)
        check("native 0% first sampler starts from the empty latent",
              native_wf["4"]["inputs"]["latent_image"] == [empty_ids[0], 0] if empty_ids else False,
              native_wf["4"]["inputs"]["latent_image"])
        check("native 0% first sampler denoise is 1",
              native_wf["4"]["inputs"]["denoise"] == 1.0, native_wf["4"]["inputs"]["denoise"])
        check("native 0% keeps the refine stage untouched",
              native_wf["9"]["inputs"]["latent_image"] == ["11", 2], native_wf["9"]["inputs"]["latent_image"])
        check("native 0% still fills its own LoadImage",
              native_wf["7"]["inputs"]["image"] == "comfybot_native.png", native_wf["7"]["inputs"]["image"])
        check("native 0% uploads the reference image", native_uploads == [str(missing)], native_uploads)
        check("native 0% keeps the workflow prompt text",
              native_wf["2"]["inputs"]["text"] == "a", native_wf["2"]["inputs"]["text"])
        check("native 0% keeps VAEEncode for the refine chain",
              "VAEEncode" in native_classes, native_classes)

    # ---- 无采样节点的工作流：0% 才报明确错误 ----
    (BASE / "workflow" / "nosampler_api.json").write_text(
        json.dumps({"1": {"class_type": "LoadImage", "inputs": {"image": "x.png"}}}), encoding="utf-8"
    )
    out_nos = loop.run_until_complete(
        api.generate_img2img("hello", str(missing), denoise=0, return_metadata=True,
                             workflow_file="nosampler_api.json")
    )
    check("no sampler workflow reports a clear error",
          out_nos[0] is None and isinstance(out_nos[1], str) and "采样节点" in out_nos[1], out_nos)

    print("FAILS:", FAILS)
    print("img2img workflow tests OK" if not FAILS else "img2img workflow tests FAILED")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
