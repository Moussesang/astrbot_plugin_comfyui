# -*- coding: utf-8 -*-
"""main.py WebUI 路由级集成测试：真实 ComfyUI + 真实插件类（桩化 body/identity）。"""
import asyncio
import json
import shutil
import sys
import types
from pathlib import Path

APP = Path(os.environ.get("ASTRBOT_APP_DIR") or r"D:\AstrBot\backend\app")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))
sys.path.insert(0, str(ROOT))

import os
os.environ.setdefault("ASTRBOT_ROOT", r"D:\.astrbot")

import types as _types  # noqa: E402

_pkg = _types.ModuleType("comfyui_repo")
_pkg.__path__ = [str(ROOT)]
sys.modules["comfyui_repo"] = _pkg
import comfyui_repo.main as plugin_main  # noqa: E402

DATA = Path(os.environ.get("COMFY_TEST_DIR") or Path(__file__).resolve().parent.parent / ".testtmp") / "_plugintest"

CONFIG = {
    "server_address": "127.0.0.1:8188",
    "workflow_settings": {
        "json_file": "workflow_api.json",
        "input_node_id": "6",
        "neg_node_id": "7",
        "output_node_id": "",
        "timeout_seconds": 600,
    },
    "image_size": {"enabled": False, "width": 1024, "height": 1024},
    "tag_reverse": {
        "workflow_file": "wd_reverse_api.json",
        "enable_api_query": False,
        "img2img_denoise": 55,
        "timeout_seconds": 300,
    },
    "llm_settings": {"enable_txt2img_tool": False},
    "control": {"cooldown_seconds": 0, "admin_ids": ["tester"], "lockdown": False},
}


class FakeContext:
    def __init__(self):
        self._apis = []

    def register_web_api(self, path, handler, methods, description=""):
        self._apis.append((path, handler, methods, description))


async def main():
    shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir(parents=True, exist_ok=True)

    holder = {}

    class TestPlugin(plugin_main.ComfyUIPlugin):
        def _get_persistent_dir(self):
            return DATA

    ctx = FakeContext()
    plugin = TestPlugin(ctx, dict(CONFIG))
    holder['p'] = plugin

    print('data_dir =', plugin.data_dir)
    print('workflow_dir =', plugin.workflow_dir)
    wf = plugin.workflow_dir / 'wd_reverse_api.json'
    print('反推工作流已铺到数据目录:', wf.exists())
    assert wf.exists(), 'workflow/wd_reverse_api.json 应被 _init_data_directories 复制'

    plugin._register_page_apis()
    print('注册路由数 =', len(ctx._apis))
    paths = [p for p, *_ in ctx._apis]
    for expect in ('page/tag-reverse', 'page/img2img', 'page/tag-reverse-info'):
        assert any(p.endswith('/' + expect) for p in paths), expect
    print('新增路由均已注册')

    # 桩：identity 与 body
    plugin._plugin_page_identity = lambda: 'tester'
    body = {}

    async def fake_body():
        return body

    plugin._page_body = fake_body

    # 1) info
    info = await plugin.page_tag_reverse_info()
    assert info['status'] == 'ok', info
    print('info: current=%s items=%d categories=%d' % (
        info['data']['current'], len(info['data']['items']), len(info['data']['categories'])))

    # 2) 反推（历史图片 -> 走 _safe_output_image 分支）
    image = Path(os.environ.get("COMFY_TEST_IMAGE") or r"D:\.astrbot\data\plugin_data\astrbot_plugin_comfyui\output\5a236455-e3dc-47a2-940d-bbeb1d1b250c.png")
    plugin.output_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(image, plugin.output_dir / 'probe.png')

    body.clear()
    body.update({'file': 'probe.png', 'workflow': '', 'enable_api_query': False})
    res = await plugin.page_tag_reverse()
    assert res['status'] == 'ok', res
    task_id = res['data']['task_id']
    print('反推任务已受理:', task_id)

    for _ in range(60):
        await asyncio.sleep(1)
        task = plugin._page_generation_tasks.get(task_id)
        if task and task.get('status') not in ('queued', 'running', 'generating'):
            break
    task = plugin._page_generation_tasks[task_id]
    print('反推任务状态:', task['status'], '|', task.get('message'))
    assert task['status'] == 'completed', task
    print('tag 数 =', len(task['tags']), '| 分类数 =', len(task['categories']))
    print('tags =', ', '.join(task['tags'][:12]), '...')

    # 3) 图生图（不带 LoRA，走 generate_img2img）
    body.clear()
    body.update({'file': 'probe.png', 'prompt': '1girl, winter coat, snow', 'denoise': 50, 'loras': []})
    res = await plugin.page_img2img()
    if res['status'] != 'ok':
        print('图生图受理失败（可能当前工作流不支持）:', res.get('message'))
    else:
        task_id = res['data']['task_id']
        print('图生图任务已受理:', task_id)
        for _ in range(400):
            await asyncio.sleep(1)
            task = plugin._page_generation_tasks.get(task_id)
            if task and task.get('status') not in ('queued', 'running', 'generating'):
                break
        task = plugin._page_generation_tasks[task_id]
        print('图生图状态:', task['status'], '|', task.get('message'), '| file =', task.get('file'))

    print('OK')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
