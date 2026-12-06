# -*- coding: utf-8 -*-
"""用原始 wd反推.json（含 DanbooruTextPassthrough 暂停节点）验证自动剪枝。"""
import asyncio
import io
import json
import os
import shutil
import sys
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
SRC_WF = Path(r'K:\下载\wd反推.json')
TMP = Path(os.environ.get("COMFY_TEST_DIR") or Path(__file__).resolve().parent.parent / ".testtmp") / "_revtest_orig"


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
    if not _require(IMAGE, SRC_WF) or not _comfy_alive():
        return

    (TMP / 'workflow').mkdir(parents=True, exist_ok=True)
    (TMP / 'output').mkdir(parents=True, exist_ok=True)
    shutil.copy(SRC_WF, TMP / 'workflow' / 'wd反推.json')
    config = {
        'server_address': '127.0.0.1:8188',
        'workflow_settings': {'json_file': 'workflow_api.json', 'timeout_seconds': 600},
        'tag_reverse': {'workflow_file': 'wd反推.json', 'enable_api_query': False, 'timeout_seconds': 300},
    }
    api = ComfyUI(config, data_dir=TMP)
    print('using workflow:', api.tag_reverse_workflow)
    payload, err = await api.generate_tag_reverse(str(IMAGE))
    if err:
        print('FAILED:', err)
        return 1
    print('elapsed  :', payload['elapsed'], 's')
    print('pruned   :', payload['removed_nodes'])
    print('tags(%d) : %s' % (len(payload['tags']), ', '.join(payload['tags'])))
    for cat in payload['categories']:
        if cat['tags']:
            print('  [%s] %d' % (cat['key'], len(cat['tags'])))
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
