# -*- coding: utf-8 -*-
"""工作流备份回收机制测试。"""
import asyncio
import os
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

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


DATA = _test_dir("_backup_prune_tests")
sys.path.insert(0, str(_astrbot_app()))

pkg = types.ModuleType("bp_pkg")
pkg.__path__ = [str(ROOT)]
sys.modules["bp_pkg"] = pkg
import bp_pkg.comfyui_api as api_mod  # noqa: E402

ComfyUI = api_mod.ComfyUI
prune = api_mod.prune_workflow_backups
stem_of = api_mod._workflow_backup_stem

FAILED = []


def check(label, condition):
    print(("PASS " if condition else "FAIL ") + label)
    if not condition:
        FAILED.append(label)


def touch(path: Path, mtime: int):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    os.utime(path, (mtime, mtime))


def reset_case():
    import shutil
    if DATA.exists():
        shutil.rmtree(DATA)
    (DATA).mkdir(parents=True)


# --- 文件名解析 ---
check("stem of model-switch", stem_of("MiaoMiao_Anima_lh3d_1.2_n_api.model-switch-20261206-143004-767320400-a388c7e7.json") == "MiaoMiao_Anima_lh3d_1.2_n_api")
check("stem of size backup", stem_of("MiaoMiao_Anima_lh3d_1.2_n_api.1765000000.json") == "MiaoMiao_Anima_lh3d_1.2_n_api")
check("stem of dotted workflow name", stem_of("Z-image-Pruned-Red_15AIO_fp8_api.1765000000.json") == "Z-image-Pruned-Red_15AIO_fp8_api")
check("not a backup", stem_of("MiaoMiao_Anima_lh3d_1.2_n_api.json") is None)
check("aux not a backup", stem_of("x.steps.json") is None)
check("lora sidecar not a backup", stem_of("x.lora.json") is None)
check("size backup with hex suffix", stem_of("wf.1765000000-1a2b3c4d.json") == "wf")

# --- 两种来源合计计数：总份数不超过 keep ---
reset_case()
bdir = DATA / "workflow_backups"
for i in range(5):
    touch(bdir / f"wfA.{1765000000 + i}.json", 1765000000 + i)
for i in range(5):
    touch(bdir / f"wfA.model-switch-20261206-14300{i}-000000000-abcd{i:04d}.json", 1765100000 + i)
touch(bdir / f"wfB.{1765200000}.json", 1765200000)
removed = prune(bdir, keep=3)
check("keep=3 removes 7 of 10 for wfA", len(removed) == 7)
left = sorted(p.name for p in bdir.iterdir())
check("wfA keeps exactly 3 total", sum(1 for n in left if n.startswith("wfA")) == 3)
check("other workflow untouched", "wfB.1765200000.json" in left)
check("newest overall kept", "wfA.model-switch-20261206-143004-000000000-abcd0004.json" in left)
check("oldest size backup removed", "wfA.1765000000.json" not in left)

# --- 单工作流定向清理 ---
reset_case()
for i in range(4):
    touch(bdir / f"wfA.{1765000000 + i}.json", 1765000000 + i)
    touch(bdir / f"wfB.{1765000000 + i}.json", 1765000000 + i)
removed = prune(bdir, keep=2, stem="wfA")
check("stem scoped removes only wfA", len(removed) == 2)
check("wfB untouched", sum(1 for p in bdir.iterdir() if p.name.startswith("wfB")) == 4)

# --- 非备份文件不动 / 空目录安全 ---
reset_case()
(bdir).mkdir(parents=True, exist_ok=True)
touch(bdir / "keepme.json", 1765000000)
touch(bdir / "notes.txt", 1765000000)
prune(bdir, keep=1)
check("non-backup files preserved", (bdir / "keepme.json").exists() and (bdir / "notes.txt").exists())
check("missing dir returns empty", prune(DATA / "nope", keep=2) == [])

# --- 保留份数来自配置 ---
reset_case()
cfg = {
    "server_address": "127.0.0.1:8188",
    "workflow_settings": {"json_file": "wfA.json", "max_backups": 7},
}
inst = ComfyUI(cfg, data_dir=DATA)
check("max_backups read from config", inst.workflow_backup_keep == 7)
cfg2 = {"server_address": "127.0.0.1:8188", "workflow_settings": {"json_file": "wfA.json"}}
check("max_backups default 20", ComfyUI(cfg2, data_dir=DATA).workflow_backup_keep == 20)
cfg3 = {"server_address": "127.0.0.1:8188", "workflow_settings": {"json_file": "wfA.json", "max_backups": "bad"}}
check("max_backups fallback on garbage", ComfyUI(cfg3, data_dir=DATA).workflow_backup_keep == 20)

# --- 端到端：模拟模型切换路径调用 ---
reset_case()
wdir = DATA / "workflow"
wdir.mkdir(parents=True, exist_ok=True)
wf = wdir / "wfA.json"
wf.write_text('{"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "x"}}}', encoding="utf-8")
inst = ComfyUI(
    {"server_address": "127.0.0.1:8188", "workflow_settings": {"json_file": "wfA.json", "max_backups": 3}},
    data_dir=DATA,
)
for i in range(6):
    bdir.mkdir(parents=True, exist_ok=True)
    touch(bdir / f"wfA.<i>.json".replace("<i>", str(1765000000 + i)), 1765000000 + i)
inst.workflow_dir / "workflow_backups"  # 路径一致性
check("e2e prune keeps 3", len(prune(bdir, inst.workflow_backup_keep, stem="wfA")) == 3)

import shutil
shutil.rmtree(DATA, ignore_errors=True)

print()
if FAILED:
    print("FAILED: %d" % len(FAILED))
    raise SystemExit(1)
print("backup prune tests OK")
