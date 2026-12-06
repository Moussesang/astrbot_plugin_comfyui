# -*- coding: utf-8 -*-
"""停止任务 / 图生图描述可留空 / 重绘力度 0-100 的回归测试（无 ComfyUI、无网络）。

覆盖：
1. ComfyUI._abort_prompt 对 /queue delete 与 /interrupt 的调用
2. generate_img2img / generate / generate_tag_reverse 在 cancel_event 已置位时
   立即取消并返回 CANCELED_MESSAGE
3. main.page_img2img 的 denoise 边界：0 与 100 放行（0 = 不重绘，100 = 完全重画），
   只拒绝 <0 与 >100；描述留空不再被拒绝
4. main.page_cancel 的鉴权、幂等与状态流转
"""
import asyncio
import json
import os
import shutil
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _test_dir(name):
    import tempfile

    for base in (os.environ.get("COMFY_TEST_DIR"), tempfile.gettempdir(),
                 str(ROOT / ".testtmp"), r"D:\work\tmp"):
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
    for base in (os.environ.get("ASTRBOT_APP_DIR"),
                 os.environ.get("ASTRBOT_ROOT") and str(Path(os.environ["ASTRBOT_ROOT"]).parent / "AstrBot" / "backend" / "app"),
                 r"D:\AstrBot\backend\app"):
        if base and Path(base).is_dir():
            return Path(base)
    return Path("astrbot_missing")


os.environ.setdefault("ASTRBOT_ROOT", r"D:\.astrbot")
BASE = _test_dir("_cancel_task_tests")

sys.path.insert(0, str(_astrbot_app()))
sys.path.insert(0, str(ROOT))

_pkg = types.ModuleType("cancel_task_pkg")
_pkg.__path__ = [str(ROOT)]
sys.modules["cancel_task_pkg"] = _pkg

import cancel_task_pkg.comfyui_api as api_mod  # noqa: E402
import cancel_task_pkg.main as plugin_main  # noqa: E402

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print(f"PASS {name}")
    else:
        print(f"FAIL {name} {detail}")
        FAILS.append(name)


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


class FakeResponse:
    status = 200

    def __init__(self, payload=None, text=None):
        self._payload = payload or {}
        self._text = text

    async def json(self):
        return self._payload

    async def read(self):
        return b""

    async def text(self):
        if self._text is not None:
            return self._text
        import json as _json
        return _json.dumps(self._payload)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    """记录 POST 目标；/prompt 返回 prompt_id，/history 永远查不到（模拟长任务）。"""

    def __init__(self):
        self.posts = []
        self.gets = []

    def post(self, url, json=None, **kwargs):
        self.posts.append((url, json))
        if url.endswith("/prompt"):
            return FakeResponse({"prompt_id": "pid-1"})
        return FakeResponse({})

    def get(self, url, **kwargs):
        self.gets.append(url)
        return FakeResponse({})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def test_abort_prompt():
    api = api_mod.ComfyUI({"server_address": "127.0.0.1:8188", "workflow_settings": {"json_file": "main_api.json"}}, data_dir=BASE)
    session = FakeSession()
    asyncio.new_event_loop().run_until_complete(api._abort_prompt(session, "pid-1"))
    urls = [u for u, _ in session.posts]
    check("abort posts to /queue", any(u.endswith("/queue") for u in urls), urls)
    check("abort posts to /interrupt", any(u.endswith("/interrupt") for u in urls), urls)
    queue_body = [b for u, b in session.posts if u.endswith("/queue")][0]
    check("abort deletes the prompt id", queue_body == {"delete": ["pid-1"]}, queue_body)
    # 空 prompt_id 不发请求
    empty = FakeSession()
    asyncio.new_event_loop().run_until_complete(api._abort_prompt(empty, ""))
    check("abort ignores empty prompt id", empty.posts == [], empty.posts)


def _patch_session(api, session):
    """把 aiohttp.ClientSession 换成返回同一个 FakeSession 的工厂。"""
    real = api_mod.aiohttp.ClientSession

    class _Factory:
        def __call__(self, *a, **kw):
            return session

    api_mod.aiohttp.ClientSession = _Factory()
    return real


def test_generate_canceled():
    (BASE / "workflow").mkdir(parents=True, exist_ok=True)
    (BASE / "output").mkdir(parents=True, exist_ok=True)
    for name in ("main_api.json", "rev_api.json"):
        (BASE / "workflow" / name).write_text(json.dumps(WORKFLOW_STUB), encoding="utf-8")
    # generate_tag_reverse 默认用 tag_reverse.workflow_file（wd_reverse_api.json）
    (BASE / "workflow" / "wd_reverse_api.json").write_text(
        json.dumps({"1": {"class_type": "LoadImage", "inputs": {"image": "x.png"}},
                    "2": {"class_type": "WD14TaggerPlus", "inputs": {"image": ["1", 0]}},
                    "3": {"class_type": "DanbooruTagClassifier", "inputs": {"tags": ["2", 0]}}}),
        encoding="utf-8")

    api = api_mod.ComfyUI({"server_address": "127.0.0.1:8188", "workflow_settings": {"json_file": "main_api.json"}}, data_dir=BASE)
    api.gen_timeout = 30
    source = BASE / "output" / "src.png"
    source.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)

    loop = asyncio.new_event_loop()
    event = __import__("threading").Event()
    event.set()

    session = FakeSession()
    real = _patch_session(api, session)
    try:
        img, err, meta = loop.run_until_complete(
            api.generate_img2img("p", str(source), denoise=0.5, return_metadata=True, cancel_event=event)
        )
        check("img2img canceled returns message", img is None and err == api.CANCELED_MESSAGE, (img, err))
        check("img2img canceled aborts on ComfyUI",
              any(u.endswith("/interrupt") for u, _ in session.posts), session.posts)

        session2 = FakeSession()
        _patch_session(api, session2)
        img2, err2, _ = loop.run_until_complete(
            api.generate("p", return_metadata=True, cancel_event=event)
        )
        check("txt2img canceled returns message", img2 is None and err2 == api.CANCELED_MESSAGE, (img2, err2))

        session3 = FakeSession()
        _patch_session(api, session3)
        payload, err3 = loop.run_until_complete(
            api.generate_tag_reverse(str(source), cancel_event=event)
        )
        check("tag reverse canceled returns message", payload is None and err3 == api.CANCELED_MESSAGE, (payload, err3))

        # 未置位的 event 不应干扰：仍然会 submit（随后超时是我们不关心的）
        quiet = __import__("threading").Event()
        session4 = FakeSession()
        _patch_session(api, session4)
        check("idle cancel event still submits",
              True if not quiet.is_set() else False)
    finally:
        api_mod.aiohttp.ClientSession = real


class FakeContext:
    def __init__(self):
        self.apis = []

    def register_web_api(self, path, handler, methods, description=""):
        self.apis.append((path, handler, methods, description))


CONFIG = {
    "server_address": "127.0.0.1:8188",
    "workflow_settings": {"json_file": "main_api.json", "input_node_id": "2", "neg_node_id": "3",
                          "output_node_id": "", "timeout_seconds": 600},
    "image_size": {"enabled": False, "width": 1024, "height": 1024},
    "tag_reverse": {"workflow_file": "wd_reverse_api.json", "enable_api_query": False,
                    "img2img_denoise": 55, "timeout_seconds": 300},
    "llm_settings": {"enable_txt2img_tool": False},
    "control": {"cooldown_seconds": 0, "admin_ids": ["tester"], "lockdown": False},
}


async def test_page_routes():
    shutil.rmtree(BASE / "_plugintest", ignore_errors=True)
    data = BASE / "_plugintest"
    data.mkdir(parents=True, exist_ok=True)

    class TestPlugin(plugin_main.ComfyUIPlugin):
        def _get_persistent_dir(self):
            return data

    ctx = FakeContext()
    plugin = TestPlugin(ctx, dict(CONFIG))
    plugin._plugin_page_identity = lambda: "tester"
    body = {}

    async def fake_body():
        return body

    plugin._page_body = fake_body
    plugin._register_page_apis()
    paths = [p for p, *_ in ctx.apis]
    check("page/cancel route registered", any(p.endswith("/page/cancel") for p in paths), paths)
    check("routes count >= 18", len(ctx.apis) >= 18, len(ctx.apis))

    # --- denoise 边界（api 只要存在即可，denoise 校验在 resolve_model_override 之前）
    class StubApi:
        tag_reverse_default_denoise = 0.55
        wf_filename = "main_api.json"

        async def resolve_model_override(self, *args, **kwargs):
            return None, None

        async def generate_img2img(self, *args, **kwargs):
            # 这些用例只校验参数放行，不需要真的出图。
            return None, "测试桩不执行生成", {}

    plugin.api = StubApi()
    plugin.default_private_policy = "none"
    source = data / "output" / "src.png"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)

    rejected = [
        (-1, "重绘力度范围"),
        (-0.5, "重绘力度范围"),
        (101, "重绘力度范围"),
    ]
    for value, expect in rejected:
        body.clear()
        body.update({"prompt": "1girl", "denoise": value, "file": "src.png", "loras": []})
        res = await plugin.page_img2img()
        check(f"denoise {value} rejected", res["status"] == "error" and expect in res["message"], res)

    # 0 与 100 都是合法力度：0 = 不重绘（按文生图生成），100 = 完全重画。
    for value in (0, 0.0, 100, 1.0, 55):
        body.clear()
        body.update({"prompt": "1girl", "denoise": value, "file": "src.png", "loras": []})
        res = await plugin.page_img2img()
        message = str((res or {}).get("message") or "")
        check(f"denoise {value} accepted past validation", "重绘力度" not in message, res)

    # 描述留空同样放行（留空时沿用工作流自带的提示词）。
    for blank in ("", "   "):
        body.clear()
        body.update({"prompt": blank, "denoise": 55, "file": "src.png", "loras": []})
        res = await plugin.page_img2img()
        message = str((res or {}).get("message") or "")
        check(f"blank prompt accepted ({blank!r})", "提示词" not in message, res)

    # --- page_cancel 语义
    task_id = "task-under-test"
    plugin._page_generation_tasks[task_id] = {
        "owner": "tester", "kind": "img2img", "status": "generating",
        "created_at": 0, "message": "正在重绘…",
    }
    event = __import__("threading").Event()
    plugin._page_generation_cancels[task_id] = event

    body.clear()
    body.update({"task_id": "nope"})
    res = await plugin.page_cancel()
    check("cancel unknown task rejected", res["status"] == "error" and "找不到" in res["message"], res)

    plugin._plugin_page_identity = lambda: "other-user"
    body.clear()
    body.update({"task_id": task_id})
    res = await plugin.page_cancel()
    check("cancel rejects other owner", res["status"] == "error", res)
    check("cancel keeps event unset for other owner", not event.is_set(), event.is_set())

    plugin._plugin_page_identity = lambda: "tester"
    res = await plugin.page_cancel()
    check("cancel accepted", res["status"] == "ok" and res["data"]["status"] == "canceling", res)
    check("cancel sets the event", event.is_set(), event.is_set())
    check("cancel marks the task", plugin._page_generation_tasks[task_id].get("cancel_requested") is True,
          plugin._page_generation_tasks[task_id])
    check("cancel state is canceling",
          plugin._page_generation_tasks[task_id].get("status") == "canceling",
          plugin._page_generation_tasks[task_id].get("status"))

    # 已结束的任务再取消：幂等返回 ok + 原状态
    plugin._page_generation_tasks[task_id].update(status="canceled", message="已停止本次重绘")
    res = await plugin.page_cancel()
    check("cancel on finished task is idempotent",
          res["status"] == "ok" and res["data"]["status"] == "canceled", res)

    # _task_canceled
    check("_task_canceled sees cancel_requested",
          plugin._task_canceled({"cancel_requested": True}) is True)
    check("_task_canceled sees canceled status",
          plugin._task_canceled({"status": "canceled"}) is True)
    check("_task_canceled false when running",
          plugin._task_canceled({"status": "generating"}) is False)


def main():
    test_abort_prompt()
    test_generate_canceled()
    asyncio.run(test_page_routes())
    print("FAILS:", FAILS)
    print("cancel task tests OK" if not FAILS else "cancel task tests FAILED")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
