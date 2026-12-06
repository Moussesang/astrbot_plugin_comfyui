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

    print("FAILS:", FAILS)
    print("img2img workflow tests OK" if not FAILS else "img2img workflow tests FAILED")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
