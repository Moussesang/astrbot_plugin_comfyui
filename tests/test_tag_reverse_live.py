# -*- coding: utf-8 -*-
"""真实 ComfyUI 端到端验证：上传一张图 -> 反推 -> 打印分类 tag。"""
import asyncio
import io
import json
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import astrbot.api  # noqa: F401
except ModuleNotFoundError:
    astrbot_stub = types.ModuleType("astrbot")
    astrbot_stub.__path__ = []
    api_stub = types.ModuleType("astrbot.api")
    api_stub.logger = types.SimpleNamespace(
        info=lambda *a, **k: print('[log]', *a),
        warning=lambda *a, **k: print('[warn]', *a),
        error=lambda *a, **k: print('[err]', *a),
        exception=lambda *a, **k: print('[exc]', *a),
    )
    sys.modules.setdefault("astrbot", astrbot_stub)
    sys.modules["astrbot.api"] = api_stub

from comfyui_api import ComfyUI  # noqa: E402

IMAGE = Path(os.environ.get("COMFY_TEST_IMAGE") or r"D:\.astrbot\data\plugin_data\astrbot_plugin_comfyui\output\5a236455-e3dc-47a2-940d-bbeb1d1b250c.png")


def _comfy_alive(address='127.0.0.1:8188'):
    """ComfyUI 没起就跳过，避免把环境问题当成测试失败。"""
    import socket

    host, _, port = address.partition(':')
    try:
        with socket.create_connection((host or '127.0.0.1', int(port or 8188)), timeout=2):
            return True
    except OSError:
        print("SKIP: ComfyUI 未运行")
        return False


def _require(*paths):
    """缺少本机资源时跳过（这些 live 测试只在开发机上有意义）。"""
    missing = [str(p) for p in paths if not Path(str(p)).exists()]
    if missing:
        print("SKIP: 缺少本机资源", missing)
        return False
    return True


async def main():
    if not _require(IMAGE, ROOT / 'workflow' / 'wd_reverse_api.json') or not _comfy_alive():
        return

    tmp = Path(os.environ.get("COMFY_TEST_DIR") or Path(__file__).resolve().parent.parent / ".testtmp") / "_revtest"
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / 'output').mkdir(parents=True, exist_ok=True)
    (tmp / 'workflow').mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / 'workflow' / 'wd_reverse_api.json', tmp / 'workflow' / 'wd_reverse_api.json')
    config = {
        'server_address': '127.0.0.1:8188',
        'workflow_settings': {'json_file': 'wd_reverse_api.json', 'timeout_seconds': 600},
        'tag_reverse': {'workflow_file': 'wd_reverse_api.json', 'enable_api_query': False, 'timeout_seconds': 300},
    }
    api = ComfyUI(config, data_dir=tmp)
    print('url =', api.url, '| workflow_dir =', api.workflow_dir)
    payload, err = await api.generate_tag_reverse(str(IMAGE))
    if err:
        print('FAILED:', err)
        return 1
    print('workflow   :', payload['workflow'])
    print('server img :', payload['image'])
    print('elapsed    :', payload['elapsed'], 's')
    print('pruned     :', payload['removed_nodes'])
    print('tag count  :', len(payload['tags']))
    print('tags       :', ', '.join(payload['tags']))
    print('--- categories ---')
    for cat in payload['categories']:
        print('%-14s %2d  %s' % (cat['label'], len(cat['tags']), ', '.join(cat['tags'])[:120]))
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
