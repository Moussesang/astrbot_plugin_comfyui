# -*- coding: utf-8 -*-
"""图生图路由用真实工作流验证（复制安装版 MiaoMiao 工作流到测试数据目录）。"""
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

_pkg = types.ModuleType("comfyui_repo")
_pkg.__path__ = [str(ROOT)]
sys.modules["comfyui_repo"] = _pkg
import comfyui_repo.main as plugin_main  # noqa: E402

DATA = Path(os.environ.get("COMFY_TEST_DIR") or Path(__file__).resolve().parent.parent / ".testtmp") / "_plugintest2"
SRC_WF = Path(r'D:\.astrbot\data\plugin_data\astrbot_plugin_comfyui\workflow\MiaoMiao_Harem_anima11_api.json')

CONFIG = {
    "server_address": "127.0.0.1:8188",
    "workflow_settings": {"json_file": "workflow_api.json", "input_node_id": "", "neg_node_id": "", "output_node_id": "", "timeout_seconds": 900},
    "image_size": {"enabled": False, "width": 1024, "height": 1024},
    "tag_reverse": {"workflow_file": "wd_reverse_api.json", "enable_api_query": False, "img2img_denoise": 55, "timeout_seconds": 300},
    "llm_settings": {"enable_txt2img_tool": False},
    "control": {"cooldown_seconds": 0, "admin_ids": ["tester"], "lockdown": False},
}


class FakeContext:
    def register_web_api(self, *a, **k):
        pass


async def main():
    shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir(parents=True, exist_ok=True)

    class TestPlugin(plugin_main.ComfyUIPlugin):
        def _get_persistent_dir(self):
            return DATA

    plugin = TestPlugin(FakeContext(), dict(CONFIG))
    await plugin.initialize()

    wf_name = SRC_WF.name
    shutil.copy(SRC_WF, plugin.workflow_dir / wf_name)
    ok, msg = plugin.api.reload_config(wf_name)
    print('switch workflow:', ok, msg)

    plugin._plugin_page_identity = lambda: 'tester'
    body = {}

    async def fake_body():
        return body

    plugin._page_body = fake_body

    image = Path(os.environ.get("COMFY_TEST_IMAGE") or r"D:\.astrbot\data\plugin_data\astrbot_plugin_comfyui\output\5a236455-e3dc-47a2-940d-bbeb1d1b250c.png")
    plugin.output_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(image, plugin.output_dir / 'probe.png')

    body.clear()
    body.update({'file': 'probe.png', 'prompt': '1girl, winter coat, snow, city street', 'denoise': 45, 'loras': [], 'width': 832, 'height': 1248})
    res = await plugin.page_img2img()
    print('img2img accept:', res.get('status'), res.get('message'))
    if res['status'] != 'ok':
        return 1
    task_id = res['data']['task_id']
    for _ in range(600):
        await asyncio.sleep(1)
        task = plugin._page_generation_tasks.get(task_id)
        if task and task.get('status') not in ('queued', 'running', 'generating'):
            break
    task = plugin._page_generation_tasks[task_id]
    print('img2img status:', task['status'], '|', task.get('message'))
    print('file:', task.get('file'), '| models:', task.get('models'))
    if task['status'] == 'completed':
        out = plugin.output_dir / task['file']
        print('output exists:', out.exists(), out.stat().st_size if out.exists() else 0, 'bytes')
        hist = plugin.history_path.read_text(encoding='utf-8').strip().splitlines()
        print('history last:', json.loads(hist[-1]).get('source'), json.loads(hist[-1]).get('file'))
    print('原图是否保留:', (plugin.output_dir / 'probe.png').exists())
    print('OK')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
