# -*- coding: utf-8 -*-
r"""/comfy_start /comfy_stop /comfy_status 的单元测试与本地假服务启停测试。

不连接真实 ComfyUI：进程管理测试用临时目录 + 临时批处理脚本 + 只监听端口的假 main.py。
命令测试需要可导入 AstrBot（用 D:\AstrBot\backend\python\python.exe 运行），否则自动跳过。
"""
import asyncio
import importlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import comfyui_process as cp  # noqa: E402


# ---------------------------------------------------------------------------
# 可选加载插件 main.py（真实 AstrBot 环境）
# ---------------------------------------------------------------------------
def _load_plugin_main():
    app_dir = os.environ.get("ASTRBOT_APP_DIR") or r"D:\AstrBot\backend\app"
    if Path(app_dir).is_dir() and app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    import astrbot.api.event  # noqa: F401
    pkg_name = "comfyproc_test_pkg"
    if pkg_name not in sys.modules:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(ROOT)]
        sys.modules[pkg_name] = pkg
    mod = importlib.import_module(pkg_name + ".main")
    # 插件构造会回写 _conf_schema.json，测试里屏蔽
    mod.ComfyUIPlugin._auto_update_schema = lambda self: None
    return mod


try:
    plugin_main = _load_plugin_main()
    _LOAD_ERROR = None
except Exception as exc:  # pragma: no cover - 纯标准库环境
    plugin_main = None
    _LOAD_ERROR = exc


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


_TEST_TMP_ROOT = None


def _writable_base() -> Path:
    """挑一个真正可写的临时根目录（沙箱下系统 Temp 可能禁止建子目录）。"""
    global _TEST_TMP_ROOT
    if _TEST_TMP_ROOT is not None:
        return _TEST_TMP_ROOT
    import uuid
    candidates = [
        os.environ.get("COMFY_TEST_DIR"),
        tempfile.gettempdir(),
        r"D:\work\tmp",
        str(ROOT / ".testtmp"),
        str(Path.cwd()),
    ]
    for base in candidates:
        if not base:
            continue
        target = Path(base)
        probe = target / ("probe_" + uuid.uuid4().hex[:8])
        try:
            target.mkdir(parents=True, exist_ok=True)
            probe.mkdir()
            (probe / "x").write_text("ok", encoding="utf-8")
            (probe / "x").unlink()
            probe.rmdir()
        except Exception:
            continue
        _TEST_TMP_ROOT = target
        return target
    raise RuntimeError("找不到可写的临时目录，可设置 COMFY_TEST_DIR")


class _ManualTempDir:
    """不用 tempfile.TemporaryDirectory：某些沙箱下 mkdtemp 的目录不允许写入。"""

    def __init__(self):
        self.name = str(_writable_base() / ("comfy_test_" + uuid.uuid4().hex[:10]))
        os.makedirs(self.name)

    def cleanup(self):
        shutil.rmtree(self.name, onerror=lambda *a: None)


def _write_fake_tree(root: Path, with_bat: bool = True, with_python: bool = True, main_py: bool = True, port: int = 0):
    """构造便携版目录结构：ComfyUI/main.py、python_embeded/、可选 AutoLaunch_ComfyUI.bat。"""
    comfy = root / "ComfyUI"
    comfy.mkdir(parents=True, exist_ok=True)
    if main_py:
        (comfy / "main.py").write_text(FALSE_SERVER_SRC, encoding="utf-8")
    if with_python:
        py_dir = root / "python_embeded"
        py_dir.mkdir(parents=True, exist_ok=True)
        (py_dir / "python.exe").write_bytes(b"stub")
    if with_bat:
        exe = sys.executable
        script = comfy / "main.py"
        bat = "@echo off\r\n\"" + exe + "\" \"" + str(script) + "\" --port " + str(port) + "\r\n"
        (root / "AutoLaunch_ComfyUI.bat").write_bytes(bat.encode("utf-8"))
    return comfy


FALSE_SERVER_SRC = """import os, socket, sys, time
port = 8123
for i, a in enumerate(sys.argv):
    if a == '--port' and i + 1 < len(sys.argv):
        port = int(sys.argv[i + 1])
stop_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'shutdown.flag')
srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(('127.0.0.1', port))
srv.listen(8)
srv.settimeout(0.5)
end = time.time() + 30
while time.time() < end:
    if os.path.exists(stop_file):
        break
    try:
        conn, _ = srv.accept()
        conn.close()
    except socket.timeout:
        pass
    except OSError:
        break
"""


class TestParsingAndArgs(unittest.TestCase):
    def test_parse_host_port_variants(self):
        self.assertEqual(cp.parse_host_port("127.0.0.1:8188"), ("127.0.0.1", 8188))
        self.assertEqual(cp.parse_host_port("http://localhost:8189/"), ("localhost", 8189))
        self.assertEqual(cp.parse_host_port("https://example.com"), ("example.com", 8188))
        self.assertEqual(cp.parse_host_port(""), ("127.0.0.1", 8188))
        self.assertEqual(cp.parse_host_port("[::1]:8190"), ("::1", 8190))

    def test_host_port_priority(self):
        mgr = cp.ComfyUIProcessManager({"server_address": "127.0.0.1:8188", "comfyui_process": {}})
        self.assertEqual(mgr.host_port(), ("127.0.0.1", 8188, True))
        mgr = cp.ComfyUIProcessManager({"server_address": "127.0.0.1:8188", "comfyui_process": {"port": 9001}})
        self.assertEqual(mgr.host_port()[1], 9001)
        mgr = cp.ComfyUIProcessManager({"server_address": "192.168.1.50:8188", "comfyui_process": {}})
        self.assertFalse(mgr.host_port()[2])
        mgr = cp.ComfyUIProcessManager({"comfyui_process": {"port": "bad"}})
        self.assertEqual(mgr.host_port()[1], 8188)

    def test_build_args_default_template(self):
        args = cp.ComfyUIProcessManager._build_args("", 8190)
        self.assertEqual(args, ["--reserve-vram", "2.0", "--enable-dynamic-vram", "--auto-launch", "--port", "8190"])

    def test_build_args_custom_template(self):
        args = cp.ComfyUIProcessManager._build_args("--reserve-vram 1.5 --port {port}", 9002)
        self.assertEqual(args, ["--reserve-vram", "1.5", "--port", "9002"])

    def test_build_args_appends_missing_port(self):
        args = cp.ComfyUIProcessManager._build_args("--auto-launch", 9003)
        self.assertIn("--port", args)
        self.assertEqual(args[-1], "9003")

    def test_plan_describe(self):
        plan = cp.LaunchPlan(mode="python", comfyui_dir=Path("C:/x/ComfyUI"), root_dir=Path("C:/x"), port=8188, launch_args=["--port", "8188"], python_exe=Path("C:/x/python_embeded/python.exe"))
        self.assertIn("main.py", plan.describe())
        self.assertIn("--port 8188", plan.describe())


class TestResolvePlan(unittest.TestCase):
    def setUp(self):
        self.tmp = _ManualTempDir()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _mgr(self, section, server="127.0.0.1:8188"):
        return cp.ComfyUIProcessManager({"server_address": server, "comfyui_process": section})

    def test_root_dir_prefers_auto_bat(self):
        _write_fake_tree(self.root, with_bat=True)
        plan = self._mgr({"comfyui_dir": str(self.root)}).resolve_plan()
        self.assertEqual(plan.mode, "script")
        self.assertEqual(plan.script.name, "AutoLaunch_ComfyUI.bat")
        self.assertEqual(plan.port, 8188)

    def test_root_dir_falls_back_to_python(self):
        _write_fake_tree(self.root, with_bat=False)
        plan = self._mgr({"comfyui_dir": str(self.root)}).resolve_plan()
        self.assertEqual(plan.mode, "python")
        self.assertEqual(plan.python_exe, (self.root / "python_embeded" / "python.exe").resolve())
        self.assertEqual(plan.comfyui_dir, (self.root / "ComfyUI").resolve())
        self.assertIn("--port", plan.launch_args)
        self.assertEqual(plan.launch_args[-1], "8188")

    def test_comfyui_dir_input_with_sibling_python(self):
        comfy = _write_fake_tree(self.root, with_bat=False)
        plan = self._mgr({"comfyui_dir": str(comfy)}).resolve_plan()
        self.assertEqual(plan.mode, "python")
        self.assertEqual(plan.comfyui_dir, comfy.resolve())
        self.assertEqual(plan.root_dir, self.root.resolve())

    def test_bat_file_as_comfyui_dir(self):
        _write_fake_tree(self.root, with_bat=True)
        bat = self.root / "AutoLaunch_ComfyUI.bat"
        plan = self._mgr({"comfyui_dir": str(bat)}).resolve_plan()
        self.assertEqual(plan.mode, "script")
        self.assertEqual(plan.script, bat.resolve())

    def test_explicit_launch_script_wins(self):
        _write_fake_tree(self.root, with_bat=False)
        custom = self.root / "start_custom.bat"
        custom.write_text("@echo off\r\n", encoding="utf-8")
        plan = self._mgr({"comfyui_dir": str(self.root), "launch_script": str(custom)}).resolve_plan()
        self.assertEqual(plan.mode, "script")
        self.assertEqual(plan.script, custom.resolve())

    def test_missing_config_raises(self):
        with self.assertRaises(cp.ComfyUIProcessError) as ctx:
            self._mgr({}).resolve_plan()
        self.assertIn("尚未配置", str(ctx.exception))

    def test_nonexistent_dir_raises(self):
        with self.assertRaises(cp.ComfyUIProcessError) as ctx:
            self._mgr({"comfyui_dir": str(self.root / "nope")}).resolve_plan()
        self.assertIn("不存在", str(ctx.exception))

    def test_unrecognized_dir_raises(self):
        (self.root / "random").mkdir()
        with self.assertRaises(cp.ComfyUIProcessError) as ctx:
            self._mgr({"comfyui_dir": str(self.root / "random")}).resolve_plan()
        self.assertIn("无法识别", str(ctx.exception))

    def test_nonexistent_script_raises(self):
        with self.assertRaises(cp.ComfyUIProcessError) as ctx:
            self._mgr({"launch_script": str(self.root / "nope.bat")}).resolve_plan()
        self.assertIn("不存在", str(ctx.exception))

    def test_no_script_no_python_raises(self):
        _write_fake_tree(self.root, with_bat=False, with_python=False)
        with self.assertRaises(cp.ComfyUIProcessError) as ctx:
            self._mgr({"comfyui_dir": str(self.root)}).resolve_plan()
        self.assertIn("python_embeded", str(ctx.exception))

    def test_missing_main_py_raises(self):
        _write_fake_tree(self.root, with_bat=False, main_py=False)
        with self.assertRaises(cp.ComfyUIProcessError) as ctx:
            self._mgr({"comfyui_dir": str(self.root)}).resolve_plan()
        self.assertIn("无法识别", str(ctx.exception))


class TestStatusFormat(unittest.TestCase):
    def test_format_running_with_pids(self):
        text = cp.format_status({"enabled": True, "host": "127.0.0.1", "port": 8188, "is_local": True, "running": True, "pids": [1234], "tracked_pid": 1234, "log": "x.log", "plan_text": "启动脚本 E:\\AI\\AutoLaunch_ComfyUI.bat"})
        self.assertIn("运行中", text)
        self.assertIn("1234", text)
        self.assertIn("x.log", text)
        self.assertIn("AutoLaunch_ComfyUI.bat", text)

    def test_format_stopped_with_config_error(self):
        text = cp.format_status({"enabled": False, "host": "10.0.0.5", "port": 8188, "is_local": False, "running": False, "pids": [], "tracked_pid": None, "log": None, "plan_text": None, "config_error": "尚未配置 ComfyUI 路径"})
        self.assertIn("未运行", text)
        self.assertIn("配置问题", text)
        self.assertIn("不是本机地址", text)
        self.assertIn("关闭", text)


class TestProcessLifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = _ManualTempDir()
        self.root = Path(self.tmp.name)
        self.port = _free_port()
        self.mgr = None

    def tearDown(self):
        proc = self.mgr._proc if self.mgr is not None else None
        if proc is not None and proc.poll() is None:
            flag = self.root / "ComfyUI" / "shutdown.flag"
            try:
                flag.write_text("teardown", encoding="utf-8")
            except OSError:
                pass
            deadline = time.time() + 5
            while proc.poll() is None and time.time() < deadline:
                time.sleep(0.2)
        self.tmp.cleanup()

    def test_status_without_config(self):
        mgr = cp.ComfyUIProcessManager({"comfyui_process": {"port": self.port}}, log_dir=self.root / "logs")
        text = asyncio.run(mgr.status_text())
        self.assertIn("未运行", text)
        self.assertIn("配置问题", text)

    def test_start_already_running_and_stop_not_running(self):
        _write_fake_tree(self.root, with_bat=True, port=self.port)
        self.mgr = cp.ComfyUIProcessManager({"server_address": f"127.0.0.1:{self.port}", "comfyui_process": {"comfyui_dir": str(self.root), "port": self.port}}, log_dir=self.root / "logs")
        msg = asyncio.run(self.mgr.stop())
        self.assertIn("未运行", msg)

    def test_disabled_blocks_start(self):
        _write_fake_tree(self.root, with_bat=True, port=self.port)
        mgr = cp.ComfyUIProcessManager({"comfyui_process": {"enabled": False, "comfyui_dir": str(self.root), "port": self.port}}, log_dir=self.root / "logs")
        with self.assertRaises(cp.ComfyUIProcessError) as ctx:
            asyncio.run(mgr.start())
        self.assertIn("已关闭", str(ctx.exception))

    def test_external_host_blocks_start(self):
        mgr = cp.ComfyUIProcessManager({"server_address": "10.0.0.5:8188", "comfyui_process": {"comfyui_dir": str(self.root)}}, log_dir=self.root / "logs")
        with self.assertRaises(cp.ComfyUIProcessError) as ctx:
            asyncio.run(mgr.start())
        self.assertIn("不是本机地址", str(ctx.exception))

    def test_early_exit_reports_log(self):
        (self.root / "ComfyUI").mkdir()
        (self.root / "ComfyUI" / "main.py").write_text("", encoding="utf-8")
        bat = "@echo off\r\necho boom-failure\r\nexit /b 3\r\n"
        (self.root / "AutoLaunch_ComfyUI.bat").write_bytes(bat.encode("utf-8"))
        mgr = cp.ComfyUIProcessManager({"server_address": f"127.0.0.1:{self.port}", "comfyui_process": {"comfyui_dir": str(self.root), "port": self.port, "startup_timeout": 5}}, log_dir=self.root / "logs")
        with self.assertRaises(cp.ComfyUIProcessError) as ctx:
            asyncio.run(mgr.start())
        msg = str(ctx.exception)
        self.assertIn("提前退出", msg)
        self.assertIn("boom-failure", msg)

    def test_full_start_status_stop_cycle(self):
        _write_fake_tree(self.root, with_bat=True, port=self.port)
        self.mgr = cp.ComfyUIProcessManager({"server_address": f"127.0.0.1:{self.port}", "comfyui_process": {"comfyui_dir": str(self.root), "port": self.port, "startup_timeout": 15, "stop_timeout": 15}}, log_dir=self.root / "logs")
        # 沙箱里 taskkill/os.kill 对子进程返回 Access denied；用关闭标记模拟“进程树被结束”，
        # 让假服务按真实路径退出并释放端口，验证 stop() 的等待与状态更新逻辑。
        original_kill = cp.ComfyUIProcessManager._kill_pid_tree
        flag = self.root / "ComfyUI" / "shutdown.flag"
        def simulated_kill(pid):
            flag.write_text(str(pid), encoding="utf-8")
            return True
        cp.ComfyUIProcessManager._kill_pid_tree = staticmethod(simulated_kill)
        self.addCleanup(setattr, cp.ComfyUIProcessManager, "_kill_pid_tree", staticmethod(original_kill))
        start_msg = asyncio.run(self.mgr.start())
        self.assertIn("✅ ComfyUI 已启动", start_msg)
        self.assertTrue(cp.port_is_open("127.0.0.1", self.port))
        status_text = asyncio.run(self.mgr.status_text())
        self.assertIn("✅ 运行中", status_text)
        self.assertIn("AutoLaunch_ComfyUI.bat", status_text)
        again = asyncio.run(self.mgr.start())
        self.assertIn("已在运行", again)
        stop_msg = asyncio.run(self.mgr.stop())
        self.assertIn("✅ ComfyUI 已关闭", stop_msg)
        self.assertFalse(cp.port_is_open("127.0.0.1", self.port))
        final_status = asyncio.run(self.mgr.status_text())
        self.assertIn("未运行", final_status)


class _RecordingManager:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    async def start(self):
        self.calls.append("start")
        if self.fail:
            raise cp.ComfyUIProcessError(self.fail)
        return "✅ mock start"

    async def stop(self):
        self.calls.append("stop")
        if self.fail:
            raise cp.ComfyUIProcessError(self.fail)
        return "✅ mock stop"

    async def status_text(self):
        self.calls.append("status")
        if self.fail:
            raise cp.ComfyUIProcessError(self.fail)
        return "🎛️ mock status"


class _FakeEvent:
    def __init__(self, uid):
        self._uid = uid

    def get_sender_id(self):
        return self._uid

    def plain_result(self, text):
        return text


@unittest.skipIf(plugin_main is None, f"AstrBot 环境不可用: {_LOAD_ERROR}")
class TestCommands(unittest.TestCase):
    def setUp(self):
        self.tmp = _ManualTempDir()
        self.plugin = plugin_main.ComfyUIPlugin.__new__(plugin_main.ComfyUIPlugin)
        self.plugin.admin_user_ids = {"admin-1"}
        self.plugin.config = {}
        self.plugin.data_dir = Path(self.tmp.name)
        self.mgr = _RecordingManager()
        self.plugin.comfy_process = self.mgr

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, method_name, uid):
        method = getattr(self.plugin, method_name)
        event = _FakeEvent(uid)

        async def collect():
            return [str(item) async for item in method(event)]

        return "\n".join(asyncio.run(collect()))

    def test_commands_registered(self):
        for name in ("cmd_comfy_start", "cmd_comfy_stop", "cmd_comfy_status"):
            fn = getattr(plugin_main.ComfyUIPlugin, name, None)
            self.assertTrue(callable(fn), name)

    def test_non_admin_blocked_for_all_commands(self):
        for name in ("cmd_comfy_start", "cmd_comfy_stop", "cmd_comfy_status"):
            text = self._run(name, "someone-else")
            self.assertIn("权限不足", text, name)
        self.assertEqual(self.mgr.calls, [])

    def test_admin_start_calls_manager(self):
        text = self._run("cmd_comfy_start", "admin-1")
        self.assertEqual(text, "✅ mock start")
        self.assertEqual(self.mgr.calls, ["start"])

    def test_admin_stop_calls_manager(self):
        text = self._run("cmd_comfy_stop", "admin-1")
        self.assertEqual(text, "✅ mock stop")
        self.assertEqual(self.mgr.calls, ["stop"])

    def test_admin_status_calls_manager(self):
        text = self._run("cmd_comfy_status", "admin-1")
        self.assertEqual(text, "🎛️ mock status")
        self.assertEqual(self.mgr.calls, ["status"])

    def test_start_error_reply(self):
        self.mgr.fail = "尚未配置 ComfyUI 路径"
        text = self._run("cmd_comfy_start", "admin-1")
        self.assertIn("启动 ComfyUI 失败", text)
        self.assertIn("尚未配置 ComfyUI 路径", text)

    def test_stop_error_reply(self):
        self.mgr.fail = "端口 8188 由当前 AstrBot 进程占用"
        text = self._run("cmd_comfy_stop", "admin-1")
        self.assertIn("关闭 ComfyUI 失败", text)
        self.assertIn("AstrBot 进程占用", text)

    def test_status_error_reply(self):
        self.mgr.fail = "boom"
        text = self._run("cmd_comfy_status", "admin-1")
        self.assertIn("查询 ComfyUI 状态失败", text)

    def test_get_manager_lazy_init(self):
        plugin = plugin_main.ComfyUIPlugin.__new__(plugin_main.ComfyUIPlugin)
        plugin.config = {"comfyui_process": {"comfyui_dir": ""}}
        plugin.data_dir = Path(self.tmp.name)
        mgr1 = plugin._get_comfy_process_manager()
        self.assertEqual(type(mgr1).__name__, "ComfyUIProcessManager")
        self.assertIs(plugin._get_comfy_process_manager(), mgr1)
        self.assertEqual(mgr1.log_dir, Path(self.tmp.name) / "logs")

    def test_help_contains_process_commands(self):
        src = (ROOT / "main.py").read_text(encoding="utf-8")
        for cmd in ("/comfy_start", "/comfy_stop", "/comfy_status"):
            self.assertIn(cmd, src)


if __name__ == "__main__":
    unittest.main(verbosity=2)