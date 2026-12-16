# -*- coding: utf-8 -*-
r"""ComfyUI 本机进程管理：供 QQ 指令 /comfy_start /comfy_stop /comfy_status 使用。

只依赖 Python 标准库，可脱离 AstrBot 单独导入测试。所有路径来自插件配置 comfyui_process 段：
- comfyui_dir: ComfyUI 便携版根目录（含 ComfyUI\ 与 python_embeded\），也可填写 ComfyUI 目录或 .bat 文件
- launch_script: 可选，显式指定启动脚本（如 E:\AI\AutoLaunch_ComfyUI.bat）
- launch_args: 直接以 python main.py 启动时附加的参数模板（{port} 会被端口替换）
- port / startup_timeout / stop_timeout / enabled
启动优先顺序：launch_script → 根目录 AutoLaunch_ComfyUI.bat（或 *comfy*.bat）→ python_embeded\python.exe main.py。
停止时用 taskkill /T /F（Windows）结束启动进程树及监听该端口的进程。
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

DEFAULT_PORT = 8188
DEFAULT_LAUNCH_ARGS = "--reserve-vram 2.0 --enable-dynamic-vram --auto-launch --port {port}"
# 只把回环/通配地址视作本机；其它地址仅允许查看状态
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", "::"}


class ComfyUIProcessError(RuntimeError):
    """启停过程中的可读错误，message 直接作为 QQ 回复内容展示。"""


def parse_host_port(address, default_host: str = "127.0.0.1", default_port: int = DEFAULT_PORT) -> Tuple[str, int]:
    """解析 server_address（如 127.0.0.1:8188 / http://127.0.0.1:8188/）。"""
    raw = str(address or "").strip()
    if not raw:
        return default_host, default_port
    raw = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", raw).rstrip("/")
    raw = raw.split("/")[0]
    if raw.startswith("[") and "]" in raw:
        host, _, rest = raw[1:].partition("]")
        m = re.match(r":(\d+)", rest)
        return host or default_host, int(m.group(1)) if m else default_port
    if ":" in raw:
        host, _, port_s = raw.rpartition(":")
        if port_s.isdigit():
            return host or default_host, int(port_s)
        return raw or default_host, default_port
    return raw or default_host, default_port


def port_is_open(host: str, port: int, timeout: float = 0.6) -> bool:
    """TCP 探测：能连上即认为端口已开放。"""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


@dataclass
class LaunchPlan:
    """一次启动的完整描述。"""
    mode: str  # script | python
    comfyui_dir: Path
    root_dir: Path
    port: int
    launch_args: List[str] = field(default_factory=list)
    script: Optional[Path] = None
    python_exe: Optional[Path] = None
    startup_timeout: int = 120
    stop_timeout: int = 20

    def describe(self) -> str:
        if self.mode == "script":
            return f"启动脚本 {self.script}"
        return f"{self.python_exe} main.py {' '.join(self.launch_args)}".strip()


def format_status(info: dict) -> str:
    """把状态字典渲染成 QQ 文本。"""
    lines = ["🎛️ ComfyUI 进程状态", "━━━━━━━━━━━━━━━━━━"]
    state = "✅ 运行中" if info.get("running") else "⏹️ 未运行"
    lines.append(f"运行状态：{state}（{info.get('host')}:{info.get('port')}）")
    pids = info.get("pids") or []
    tracked = info.get("tracked_pid")
    if pids:
        lines.append(f"监听 PID：{'、'.join(str(p) for p in pids)}")
    elif tracked:
        lines.append(f"已启动 PID：{tracked}")
    lines.append(f"启停开关：{'开启' if info.get('enabled') else '关闭'}")
    if info.get("plan_text"):
        lines.append(f"启动方式：{info['plan_text']}")
    if info.get("config_error"):
        lines.append(f"⚠️ 配置问题：{info['config_error']}")
    if info.get("log"):
        lines.append(f"最近日志：{info['log']}")
    if not info.get("is_local", True):
        lines.append("⚠️ server_address 不是本机地址，仅能查看状态，不能启停")
    lines.append("用法：/comfy_start 启动 ｜ /comfy_stop 关闭 ｜ /comfy_status 状态")
    return "\n".join(lines)


class ComfyUIProcessManager:
    """本机 ComfyUI 的启动 / 停止 / 状态查询。"""

    def __init__(self, config, log_dir=None):
        self.config = config
        self.log_dir = Path(log_dir) if log_dir else Path(tempfile.gettempdir()) / "astrbot_comfyui_process"
        self._lock = None  # 延迟到事件循环中创建，兼容不同 asyncio 版本
        self._proc = None
        self._log_path: Optional[Path] = None
        self._started_at: Optional[float] = None

    # ---------- 配置读取 ----------
    def _section(self) -> dict:
        conf = self.config.get("comfyui_process", {}) if hasattr(self.config, "get") else {}
        return conf if isinstance(conf, dict) else {}

    @property
    def enabled(self) -> bool:
        return bool(self._section().get("enabled", True))

    def _timeout(self, key: str, default: int) -> int:
        try:
            value = int(self._section().get(key, default))
            return max(1, value)
        except (TypeError, ValueError):
            return default

    def host_port(self) -> Tuple[str, int, bool]:
        """返回 (host, port, 是否本机)；port 配置优先，其次 server_address。"""
        section = self._section()
        server = self.config.get("server_address") if hasattr(self.config, "get") else ""
        srv_host, srv_port = parse_host_port(server)
        raw_port = section.get("port", None)
        try:
            port = int(raw_port) if raw_port not in (None, "") else srv_port
        except (TypeError, ValueError):
            port = srv_port
        if port <= 0 or port > 65535:
            port = srv_port
        host = srv_host
        return host, port, host.lower() in _LOCAL_HOSTS

    @staticmethod
    def _probe_host(host: str) -> str:
        return "127.0.0.1" if host in ("0.0.0.0", "::") else host

    # ---------- 路径识别 ----------
    @staticmethod
    def _expand_path(raw: str) -> Path:
        return Path(os.path.expandvars(os.path.expanduser(raw))).resolve()

    @staticmethod
    def _find_python(root: Path) -> Optional[Path]:
        for rel in (("python_embeded", "python.exe"),
                    ("python_embeded", "bin", "python3"),
                    ("python_embeded", "bin", "python")):
            cand = root.joinpath(*rel)
            if cand.is_file():
                return cand
        return None

    @staticmethod
    def _find_script_in(root: Path) -> Optional[Path]:
        for name in ("AutoLaunch_ComfyUI.bat", "AutoLaunch_ComfyUI.cmd"):
            cand = root / name
            if cand.is_file():
                return cand
        # 仅当根目录是便携版根目录（含 python_embeded）时才泛匹配 *comfy*.bat
        if (root / "python_embeded").is_dir():
            for cand in sorted(root.glob("*.bat")):
                if "comfy" in cand.name.lower():
                    return cand
        return None

    @staticmethod
    def _build_args(template: str, port: int) -> List[str]:
        text = (template or DEFAULT_LAUNCH_ARGS).replace("{port}", str(port))
        try:
            args = shlex.split(text, posix=True)
        except ValueError as exc:
            raise ComfyUIProcessError(f"launch_args 解析失败：{exc}")
        if "--port" not in args:
            args += ["--port", str(port)]
        return args

    def resolve_plan(self) -> LaunchPlan:
        """按配置解析出可执行的启动方案；路径缺失/无法识别时抛 ComfyUIProcessError。"""
        section = self._section()
        port = self.host_port()[1]
        startup_timeout = self._timeout("startup_timeout", 120)
        stop_timeout = self._timeout("stop_timeout", 20)
        raw_dir = str(section.get("comfyui_dir") or "").strip().strip('"')
        raw_script = str(section.get("launch_script") or "").strip().strip('"')
        args_template = str(section.get("launch_args") or "").strip()

        script: Optional[Path] = None
        if raw_script:
            script = self._expand_path(raw_script)
            if not script.is_file():
                raise ComfyUIProcessError(f"配置的启动脚本不存在：{script}")

        root: Optional[Path] = None
        comfy_dir: Optional[Path] = None
        if raw_dir:
            path = self._expand_path(raw_dir)
            if path.is_file():
                if script is None:
                    script = path
                root = path.parent
                comfy_dir = root / "ComfyUI"
            elif path.is_dir():
                if (path / "ComfyUI" / "main.py").is_file():
                    root = path
                    comfy_dir = path / "ComfyUI"
                elif (path / "ComfyUI").is_dir() and not (path / "main.py").is_file():
                    raise ComfyUIProcessError(
                        f"无法识别 ComfyUI 目录：{path}（未找到 {path / 'ComfyUI' / 'main.py'}）"
                    )
                elif (path / "main.py").is_file():
                    comfy_dir = path
                    parent = path.parent
                    if (parent / "python_embeded").is_dir() or self._find_script_in(parent) is not None:
                        root = parent
                    else:
                        root = path
                else:
                    raise ComfyUIProcessError(
                        f"无法识别 ComfyUI 目录：{path}（里面既没有 ComfyUI\\main.py 也没有 main.py）"
                    )
            else:
                raise ComfyUIProcessError(f"配置的 ComfyUI 路径不存在：{path}")

        if script is None and root is not None:
            script = self._find_script_in(root)

        if script is None and root is None:
            raise ComfyUIProcessError(
                "尚未配置 ComfyUI 路径：请在插件配置 comfyui_process 中填写 comfyui_dir"
                "（如 E:\\AI，里面包含 ComfyUI 与 python_embeded 文件夹）或 launch_script（如 E:\\AI\\AutoLaunch_ComfyUI.bat）"
            )

        if root is None:
            root = script.parent
        if comfy_dir is None:
            comfy_dir = (root / "ComfyUI") if (root / "ComfyUI").is_dir() else root

        if script is not None:
            return LaunchPlan(
                mode="script",
                comfyui_dir=comfy_dir,
                root_dir=script.parent,
                port=port,
                script=script,
                startup_timeout=startup_timeout,
                stop_timeout=stop_timeout,
            )

        python_exe = self._find_python(root)
        if python_exe is None:
            raise ComfyUIProcessError(
                f"在 {root} 下未找到 python_embeded\\python.exe，也未找到 AutoLaunch_ComfyUI.bat 启动脚本。"
                "请确认 comfyui_dir 指向 ComfyUI 便携版根目录，或在配置中填写 launch_script"
            )
        main_py = comfy_dir / "main.py"
        if not main_py.is_file():
            raise ComfyUIProcessError(f"未找到 {main_py}，请检查 comfyui_dir 是否指向正确的 ComfyUI 目录")
        args = self._build_args(args_template, port)
        return LaunchPlan(
            mode="python",
            comfyui_dir=comfy_dir,
            root_dir=root,
            port=port,
            launch_args=args,
            python_exe=python_exe,
            startup_timeout=startup_timeout,
            stop_timeout=stop_timeout,
        )

    # ---------- 进程启动 ----------
    def _spawn(self, plan: LaunchPlan):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        log_path = self.log_dir / f"comfyui_{stamp}.log"
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUNBUFFERED", "1")
        cwd = plan.root_dir if plan.mode == "script" else plan.comfyui_dir
        log_file = open(log_path, "ab")
        try:
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if plan.mode == "script":
                    cmd = ["cmd.exe", "/d", "/c", str(plan.script)]
                else:
                    cmd = [str(plan.python_exe), str(plan.comfyui_dir / "main.py")] + list(plan.launch_args)
                proc = subprocess.Popen(
                    cmd, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=log_file,
                    stderr=subprocess.STDOUT, env=env, creationflags=flags,
                )
            else:
                if plan.mode == "script":
                    cmd = ["/bin/sh", str(plan.script)]
                else:
                    cmd = [str(plan.python_exe), str(plan.comfyui_dir / "main.py")] + list(plan.launch_args)
                proc = subprocess.Popen(
                    cmd, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=log_file,
                    stderr=subprocess.STDOUT, env=env, start_new_session=True,
                )
        finally:
            log_file.close()
        self._proc = proc
        self._log_path = log_path
        self._started_at = time.time()
        return proc, log_path

    @staticmethod
    def _log_tail(path, limit: int = 800) -> str:
        try:
            data = Path(path).read_bytes()[-limit:]
            text = data.decode("utf-8", errors="replace").strip()
            return text or "（日志为空）"
        except OSError:
            return "（无法读取日志）"

    def _get_lock(self):
        if self._lock is None:
            import asyncio
            self._lock = asyncio.Lock()
        return self._lock

    async def is_running(self) -> bool:
        import asyncio
        host, port, _ = self.host_port()
        return await asyncio.to_thread(port_is_open, self._probe_host(host), port)

    async def start(self) -> str:
        """启动 ComfyUI，等待端口监听后返回可读结果文本；失败抛 ComfyUIProcessError。"""
        import asyncio
        if not self.enabled:
            raise ComfyUIProcessError("ComfyUI 启停功能已关闭（插件配置 comfyui_process.enabled）")
        host, port, is_local = self.host_port()
        if not is_local:
            raise ComfyUIProcessError(f"server_address 指向 {host}:{port}，不是本机地址，不能从 QQ 指令启动 ComfyUI")
        probe = self._probe_host(host)
        async with self._get_lock():
            if await asyncio.to_thread(port_is_open, probe, port):
                return f"ℹ️ ComfyUI 已在运行（{host}:{port}），无需重复启动"
            plan = self.resolve_plan()
            proc, log_path = self._spawn(plan)
            started = time.monotonic()
            timeout = self._timeout("startup_timeout", 120)
            while True:
                if await asyncio.to_thread(port_is_open, probe, port):
                    elapsed = time.monotonic() - started
                    return (
                        f"✅ ComfyUI 已启动（{host}:{port}，耗时 {elapsed:.1f} 秒）\n"
                        f"PID：{proc.pid}\n方式：{plan.describe()}\n日志：{log_path}"
                    )
                code = proc.poll()
                if code is not None:
                    tail = self._log_tail(log_path)
                    raise ComfyUIProcessError(
                        f"ComfyUI 启动失败：进程提前退出（退出码 {code}）\n日志：{log_path}\n日志末尾：\n{tail}"
                    )
                if time.monotonic() - started >= timeout:
                    tail = self._log_tail(log_path)
                    raise ComfyUIProcessError(
                        f"等待 {timeout} 秒后端口 {port} 仍未开放，进程 PID {proc.pid} 仍在运行\n"
                        f"日志：{log_path}\n日志末尾：\n{tail}"
                    )
                await asyncio.sleep(0.5)

    # ---------- 进程停止 ----------
    @staticmethod
    def _protected_pids() -> set:
        pids = {os.getpid()}
        try:
            pids.add(os.getppid())
        except Exception:
            pass
        return pids

    def _find_listening_pids(self, port: int) -> List[int]:
        pids: List[int] = []
        try:
            if os.name == "nt":
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                res = subprocess.run(
                    ["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                    timeout=10, creationflags=flags,
                )
                for line in (res.stdout or "").splitlines():
                    parts = line.split()
                    if len(parts) < 5 or parts[0].upper() != "TCP":
                        continue
                    if parts[3].upper() != "LISTENING":
                        continue
                    try:
                        local_port = int(parts[1].rsplit(":", 1)[1])
                        pid = int(parts[4])
                    except (ValueError, IndexError):
                        continue
                    if local_port == port and pid > 0 and pid not in pids:
                        pids.append(pid)
                return pids
            if shutil.which("lsof"):
                res = subprocess.run(
                    ["lsof", f"-tiTCP:{port}", "-sTCP:LISTEN"],
                    capture_output=True, text=True, timeout=10,
                )
                for token in (res.stdout or "").split():
                    if token.isdigit():
                        pids.append(int(token))
                return pids
            if shutil.which("ss"):
                res = subprocess.run(
                    ["ss", "-ltnp", f"sport = :{port}"],
                    capture_output=True, text=True, timeout=10,
                )
                for token in re.findall(r"pid=(\d+)", res.stdout or ""):
                    pid = int(token)
                    if pid not in pids:
                        pids.append(pid)
        except Exception:
            pass
        return pids

    @staticmethod
    def _kill_pid_tree(pid: int) -> bool:
        if os.name == "nt":
            try:
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                res = subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True, text=True, timeout=15, creationflags=flags,
                )
                return res.returncode in (0, 128)
            except Exception:
                return False
        try:
            os.kill(pid, signal.SIGTERM)
            return True
        except ProcessLookupError:
            return True
        except OSError:
            return False

    async def stop(self) -> str:
        """关闭本机 ComfyUI：结束已启动进程树并清理监听配置端口的进程，等待端口释放。"""
        import asyncio
        if not self.enabled:
            raise ComfyUIProcessError("ComfyUI 启停功能已关闭（插件配置 comfyui_process.enabled）")
        host, port, is_local = self.host_port()
        if not is_local:
            raise ComfyUIProcessError(f"server_address 指向 {host}:{port}，不是本机地址，不能从 QQ 指令关闭 ComfyUI")
        probe = self._probe_host(host)
        async with self._get_lock():
            running = await asyncio.to_thread(port_is_open, probe, port)
            tracked_pid = None
            if self._proc is not None and self._proc.poll() is None:
                tracked_pid = self._proc.pid
            raw_pids: List[int] = []
            if tracked_pid:
                raw_pids.append(tracked_pid)
            if running:
                for pid in await asyncio.to_thread(self._find_listening_pids, port):
                    if pid not in raw_pids:
                        raw_pids.append(pid)
            if not running and not tracked_pid:
                self._proc = None
                return f"ℹ️ ComfyUI 当前未运行（{host}:{port} 未监听）"
            protected = self._protected_pids()
            pids = [p for p in raw_pids if p not in protected]
            if not pids:
                raise ComfyUIProcessError(
                    f"端口 {port} 由当前 AstrBot 进程占用，已拒绝结束该进程；请检查 comfyui_process.port 与 server_address 是否配置冲突"
                )
            killed: List[int] = []
            for pid in pids:
                ok = await asyncio.to_thread(self._kill_pid_tree, pid)
                if ok:
                    killed.append(pid)
            started = time.monotonic()
            timeout = self._timeout("stop_timeout", 20)
            while True:
                still_running = await asyncio.to_thread(port_is_open, probe, port)
                tracked_alive = self._proc is not None and self._proc.poll() is None
                if not still_running and not tracked_alive:
                    break
                if time.monotonic() - started >= timeout:
                    remain = [p for p in pids if p not in killed]
                    raise ComfyUIProcessError(
                        f"已发送停止指令，但 {timeout} 秒后仍检测到 ComfyUI 在运行（{host}:{port} 仍在监听或进程未退出）。"
                        f"请检查进程 PID：{'、'.join(map(str, pids))}，或从任务管理器手动结束"
                    )
                await asyncio.sleep(0.3)
            self._proc = None
            elapsed = time.monotonic() - started
            pid_text = "、".join(map(str, killed)) or "无"
            return f"✅ ComfyUI 已关闭（{host}:{port} 已停止监听，耗时 {elapsed:.1f} 秒，结束进程：{pid_text}）"

    # ---------- 状态 ----------
    async def status(self) -> dict:
        import asyncio
        host, port, is_local = self.host_port()
        probe = self._probe_host(host)
        running = await asyncio.to_thread(port_is_open, probe, port)
        info = {
            "enabled": self.enabled,
            "host": host,
            "port": port,
            "is_local": is_local,
            "running": running,
            "pids": [],
            "tracked_pid": None,
            "log": str(self._log_path) if self._log_path else None,
            "plan_text": None,
            "config_error": None,
        }
        if self._proc is not None and self._proc.poll() is None:
            info["tracked_pid"] = self._proc.pid
        if running:
            info["pids"] = await asyncio.to_thread(self._find_listening_pids, port)
        try:
            info["plan_text"] = self.resolve_plan().describe()
        except ComfyUIProcessError as exc:
            info["config_error"] = str(exc)
        return info

    async def status_text(self) -> str:
        info = await self.status()
        return format_status(info)
