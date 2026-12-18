# -*- coding: utf-8 -*-
r"""ComfyUI 本机进程管理：供 QQ 指令 /comfy_start /comfy_stop /comfy_status 与 WebUI 使用。

日志统一通过 AstrBot 的 logger 接口输出，其余依赖 Python 标准库。所有路径来自插件配置 comfyui_process 段：
- comfyui_dir: ComfyUI 便携版根目录（含 ComfyUI\ 与 python_embeded\），也可填写 ComfyUI 目录或 .bat 文件
- launch_script: 可选，显式指定启动脚本（如 E:\AI\AutoLaunch_ComfyUI.bat）
- launch_args: 直接以 python main.py 启动时附加的参数模板（{port} 会被端口替换）
- port / startup_timeout / stop_timeout / enabled

安全模型（v4.0）：
- 只管理本管理器启动的进程。启动后把 pid、进程创建时间、命令行标识（cmd_marker）、端口写入
  log_dir/comfyui_process_state.json（构造参数 state_path 可覆盖）。
- stop 只终止状态中记录、仍活着且指纹匹配的自有进程树；Windows 用 taskkill /PID /T /F，
  类 Unix 结束该子进程所属进程组。绝不通过“谁在监听端口”来识别并终止进程。
- 端口被外部进程占用时 start 只报告占用，不当作已运行、也不终止；stop 找不到自有状态时
  报告未由插件启动，同样不终止任何进程。
- PID 不存在、PID 被复用或指纹不匹配时只清理状态并报告，不杀进程。
- 每次启动生成的 comfyui_YYYYmmdd_HHMMSS.log 默认只保留 30 天（comfyui_process.log_retention_days
  可覆盖），每次 start 时自动清理 log_dir 下过期的 comfyui_*.log，本次日志与其它文件保留。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from astrbot.api import logger


DEFAULT_PORT = 8188
DEFAULT_LAUNCH_ARGS = "--reserve-vram 2.0 --enable-dynamic-vram --auto-launch --port {port}"
# 只把回环/通配地址视作本机；其它地址仅允许查看状态
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", "::"}
_STATE_FILENAME = "comfyui_process_state.json"
# 启动日志默认仅保留 30 天；每次启动时自动清理 log_dir 下过期的 comfyui_*.log
DEFAULT_LOG_RETENTION_DAYS = 30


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
    """TCP 探测：能连上即认为端口已开放（只用于状态展示与启动等待）。"""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 平台进程检查辅助（仅标准库）
# ---------------------------------------------------------------------------
def _read_proc_stat(pid: int) -> Optional[Tuple[str, int, int]]:
    """Linux: 返回 (state, pgid, starttime_ticks)；不可用返回 None。"""
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    try:
        rest = raw.rsplit(")", 1)[1].split()
        # rest[0] = field 3 (state)，rest[2] = field 5 (pgrp)，rest[19] = field 22 (starttime)
        return (str(rest[0]), int(rest[2]), int(rest[19]))
    except (IndexError, ValueError):
        return None


def _read_proc_cmdline(pid: int) -> Optional[str]:
    try:
        data = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except OSError:
        return None
    return data.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()


def _posix_pid_is_alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    stat = _read_proc_stat(pid)
    if stat is not None and stat[0] == "Z":
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _windows_pid_is_alive(pid: int) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def _pid_is_alive(pid: int) -> bool:
    """进程是否存在且未退出；Windows 用 OpenProcess/GetExitCodeProcess，POSIX 用 /proc + kill(0)。"""
    if os.name == "nt":
        return _windows_pid_is_alive(pid)
    return _posix_pid_is_alive(pid)


def _normalize_for_match(text: str) -> str:
    s = str(text or "")
    if os.name == "nt":
        s = s.replace("/", "\\").casefold()
    return s


def _cmdline_matches(cmdline: str, marker: str) -> bool:
    """命令行是否包含记录的标识（路径大小写/斜杠做规范化）。"""
    m = _normalize_for_match(marker).strip()
    c = _normalize_for_match(cmdline)
    return bool(m) and m in c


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
    owned_pid = info.get("owned_pid")
    if owned_pid:
        lines.append(f"插件自有进程 PID：{owned_pid}")
    if info.get("state_pid") and info.get("owned_status") != "owned":
        lines.append(f"⚠️ 状态文件中记录的 PID {info.get('state_pid')} 未通过指纹核验（{info.get('owned_status')}），未视为自有进程")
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
    """本机 ComfyUI 的启动 / 停止 / 状态查询（仅管理自己启动的进程）。"""

    def __init__(self, config, log_dir=None, state_path=None, state_file=None):
        self.config = config
        self.log_dir = Path(log_dir) if log_dir else Path(tempfile.gettempdir()) / "astrbot_comfyui_process"
        # 状态文件路径：构造参数（state_path / 兼容别名 state_file）优先，否则放在 log_dir 下
        raw_state = state_path if state_path is not None else state_file
        self.state_path = Path(raw_state) if raw_state else (self.log_dir / _STATE_FILENAME)
        self.state_file = self.state_path  # 兼容别名
        self._state_io_lock = threading.RLock()
        self._lock = None  # 延迟到事件循环中创建，兼容不同 asyncio 版本
        self._lock_loop = None
        self._proc = None
        self._log_path: Optional[Path] = None
        self._started_at: Optional[float] = None
        self._owned_state: Optional[Dict[str, Any]] = None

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

    # ---------- 进程指纹与状态文件 ----------
    @staticmethod
    def _powershell_exe() -> Optional[str]:
        for name in ("powershell.exe", "powershell", "pwsh"):
            found = shutil.which(name)
            if found:
                return found
        sysroot = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
        cand = Path(sysroot) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        return str(cand) if cand.is_file() else None

    def _inspect_process(self, pid: int) -> Optional[Dict[str, Any]]:
        """读取进程身份：{"create_time", "cmdline", "pgid"}；进程不存在或无法查询返回 None。

        create_time 是不透明身份令牌：Windows 为 FILETIME ticks，Linux 为 /proc stat 的 starttime ticks，
        macOS 为 ps lstart 文本；仅用于精确比较，检测 PID 复用。
        """
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return None
        if pid <= 0:
            return None
        if os.name == "nt":
            ps = self._powershell_exe()
            if not ps:
                return None
            script = (
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
                "$ErrorActionPreference='Stop'; "
                f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' -ErrorAction SilentlyContinue; "
                "if ($null -eq $p) { exit 3 }; "
                "$c = $p.CreationDate; $t = 0; "
                "try { $t = [int64]$c.ToFileTimeUtc() } catch { try { $t = ([DateTime]$c).ToFileTimeUtc() } catch { $t = 0 } }; "
                "[pscustomobject]@{ create_time=$t; cmdline=[string]$p.CommandLine } | ConvertTo-Json -Compress"
            )
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                res = subprocess.run(
                    [ps, "-NoProfile", "-NonInteractive", "-Command", script],
                    capture_output=True, timeout=20, creationflags=flags,
                )
            except Exception:
                return None
            if res.returncode == 3:
                return None
            if res.returncode != 0:
                return None
            out = (res.stdout or b"").decode("utf-8", errors="replace").strip()
            if not out:
                return None
            payload: Any = None
            for line in reversed(out.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        payload = json.loads(line)
                        break
                    except ValueError:
                        continue
            if isinstance(payload, list) and payload:
                payload = payload[0]
            if not isinstance(payload, dict):
                return None
            try:
                ticks = int(payload.get("create_time") or 0)
            except (TypeError, ValueError):
                ticks = 0
            if ticks <= 0:
                return None
            cmdline = str(payload.get("cmdline") or "")
            return {"create_time": ticks, "cmdline": cmdline, "pgid": None}

        # POSIX：优先 /proc，其次 ps（macOS 等）
        stat = _read_proc_stat(pid)
        if stat is not None:
            _state, pgid, starttime = stat
            cmdline = _read_proc_cmdline(pid) or ""
            return {"create_time": starttime, "cmdline": cmdline, "pgid": pgid}
        ps_exe = shutil.which("ps")
        if ps_exe:
            try:
                r1 = subprocess.run([ps_exe, "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
                r2 = subprocess.run([ps_exe, "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
            except Exception:
                return None
            if r1.returncode == 0 and r1.stdout.strip():
                return {"create_time": r1.stdout.strip(), "cmdline": (r2.stdout or "").strip(), "pgid": None}
        return None

    def _save_state(self, state: Dict[str, Any]) -> None:
        with self._state_io_lock:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_name(self.state_path.name + f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.state_path)

    def _load_state(self) -> Optional[Dict[str, Any]]:
        with self._state_io_lock:
            try:
                raw = self.state_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return None
            except OSError:
                return None
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                logger.warning("[ComfyUI] 进程状态文件损坏，已忽略: %s", self.state_path)
                return None
            if isinstance(data, dict) and data.get("pid"):
                return data
            return None

    def _clear_state(self) -> None:
        with self._state_io_lock:
            self._owned_state = None
            try:
                self.state_path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.warning("[ComfyUI] 无法删除进程状态文件 %s: %s", self.state_path, exc)

    def _current_state(self) -> Optional[Dict[str, Any]]:
        """优先读取持久状态；文件缺失/损坏但本实例仍持有存活子进程句柄时回退到内存记录。"""
        state = self._load_state()
        if state is None and self._owned_state and self._proc is not None and self._proc.poll() is None:
            try:
                if int(self._owned_state.get("pid", -1)) == self._proc.pid:
                    return dict(self._owned_state)
            except (TypeError, ValueError):
                pass
        return state

    def _pid_gone(self, pid: int) -> bool:
        """自有子进程是否确已退出（优先用 Popen 句柄回收状态）。"""
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return True
        if self._proc is not None and self._proc.pid == pid:
            if self._proc.poll() is not None:
                return True
            return False
        return not _pid_is_alive(pid)

    def _verify_owned_state(self, state: Optional[Dict[str, Any]]) -> Tuple[str, Optional[Dict[str, Any]]]:
        """核对状态记录是否仍指向本管理器启动的同一进程。

        返回 (status, live_info)：status ∈ none/gone/mismatch/unverified/owned。
        - owned: 指纹匹配（或在世的 Popen 句柄可证明）；才允许停止。
        - gone: 记录的进程已不存在；调用方清状态。
        - mismatch: PID 已被复用或命令行不含记录的标识；调用方清状态、不杀。
        - unverified: 进程存在但读不到指纹；不杀、不当作自有进程。
        """
        if not isinstance(state, dict) or not state:
            return ("none", None)
        try:
            pid = int(state.get("pid"))
        except (TypeError, ValueError):
            return ("mismatch", None)
        if pid <= 0 or pid in self._protected_pids():
            return ("mismatch", None)
        handle_owned = bool(self._proc is not None and self._proc.pid == pid and self._proc.poll() is None)
        if handle_owned:
            # 存活的 Popen 句柄指向的仍是本管理器创建的原始进程；这是最直接的归属证明
            return ("owned", None)
        if not _pid_is_alive(pid):
            return ("gone", None)
        info = self._inspect_process(pid)
        if info is None:
            return ("unverified", None)
        recorded_create = state.get("create_time")
        if recorded_create not in (None, "") and str(info.get("create_time")) != str(recorded_create):
            return ("mismatch", None)
        marker = str(state.get("cmd_marker") or "").strip()
        cmdline = str(info.get("cmdline") or "")
        if not marker or not cmdline or not _cmdline_matches(cmdline, marker):
            return ("mismatch", None)
        return ("owned", info)

    # ---------- 启动日志保留 ----------
    def _log_retention_days(self) -> int:
        """启动日志保留天数；配置 comfyui_process.log_retention_days 可覆盖，默认 30 天。"""
        section = self._section()
        try:
            days = int(section.get("log_retention_days", DEFAULT_LOG_RETENTION_DAYS))
        except (TypeError, ValueError):
            days = DEFAULT_LOG_RETENTION_DAYS
        return max(1, days)

    def _prune_old_logs(self, keep_path=None) -> List[str]:
        """删除 log_dir 中超过保留期（默认 30 天）的 comfyui_*.log，返回已删除文件名。

        只匹配 comfyui_ 前缀且 .log 后缀的普通文件；当前启动正在使用的日志（keep_path）
        和其它文件一律保留。单个文件删除失败只记录警告，不影响启停流程。
        """
        removed: List[str] = []
        try:
            cutoff = time.time() - self._log_retention_days() * 86400
            keep = None
            if keep_path:
                try:
                    keep = Path(keep_path).resolve()
                except OSError:
                    keep = Path(keep_path)
            if not self.log_dir.is_dir():
                return removed
            for cand in list(self.log_dir.iterdir()):
                name = cand.name
                if not name.startswith("comfyui_") or not name.lower().endswith(".log"):
                    continue
                try:
                    if not cand.is_file():
                        continue
                    resolved = cand.resolve()
                    if keep is not None and resolved == keep:
                        continue
                    if cand.stat().st_mtime >= cutoff:
                        continue
                    cand.unlink()
                    removed.append(name)
                except OSError as exc:
                    logger.warning("[ComfyUI] 清理过期启动日志失败 %s: %s", cand, exc)
            if removed:
                logger.info(
                    "[ComfyUI] 已清理 %d 个超过 %d 天的启动日志：%s",
                    len(removed), self._log_retention_days(), "、".join(removed),
                )
        except Exception as exc:
            logger.warning("[ComfyUI] 清理过期启动日志异常: %s", exc)
        return removed

    # ---------- 进程启动 ----------
    def _spawn(self, plan: LaunchPlan):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        log_path = self.log_dir / f"comfyui_{stamp}.log"
        env = os.environ.copy()
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUNBUFFERED", "1")
        cwd = plan.root_dir if plan.mode == "script" else plan.comfyui_dir
        with open(log_path, "ab") as log_file:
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
        """按当前事件循环返回 asyncio.Lock（同一循环内串行化 start/stop）。"""
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    async def is_running(self) -> bool:
        host, port, _ = self.host_port()
        return await asyncio.to_thread(port_is_open, self._probe_host(host), port)

    @staticmethod
    def _expected_marker(plan: LaunchPlan) -> str:
        if plan.mode == "script" and plan.script is not None:
            return str(plan.script)
        return str(plan.comfyui_dir / "main.py")

    async def _terminate_owned_and_wait(self, pid: int, timeout: float) -> bool:
        """终止已核验的自有进程树并等待退出；返回是否已退出。"""
        try:
            await asyncio.to_thread(self._kill_pid_tree, pid)
        except Exception:
            pass
        deadline = time.monotonic() + max(0.1, float(timeout))
        while True:
            if await asyncio.to_thread(self._pid_gone, pid):
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.2)

    async def start(self) -> str:
        """启动 ComfyUI，等待端口监听后返回可读结果文本；失败抛 ComfyUIProcessError。

        端口被外部进程占用时报告占用并拒绝启动（不视为已运行、不杀进程）。
        启动超时或提前退出时清理自有的已启动进程/状态/句柄。
        """
        if not self.enabled:
            raise ComfyUIProcessError("ComfyUI 启停功能已关闭（插件配置 comfyui_process.enabled）")
        host, port, is_local = self.host_port()
        if not is_local:
            raise ComfyUIProcessError(f"server_address 指向 {host}:{port}，不是本机地址，不能从插件指令启动 ComfyUI")
        probe = self._probe_host(host)
        async with self._get_lock():
            # 每次启动自动清理超过保留期（默认 30 天）的旧启动日志
            try:
                await asyncio.to_thread(self._prune_old_logs)
            except Exception:
                pass
            port_open = await asyncio.to_thread(port_is_open, probe, port)
            state = self._current_state()
            if state is not None:
                status, _live = await asyncio.to_thread(self._verify_owned_state, state)
                pid = state.get("pid")
                if status == "owned":
                    if port_open:
                        return f"ℹ️ ComfyUI 已在运行（{host}:{port}），无需重复启动\nPID：{pid}（插件自有进程）"
                    raise ComfyUIProcessError(
                        f"插件自有进程 PID {pid} 仍在运行，但端口 {host}:{port} 未监听；"
                        "为避免重复启动已取消本次启动，请先停止 ComfyUI（/comfy_stop 或 WebUI 进程按钮）或检查该进程"
                    )
                if status == "gone":
                    self._clear_state()
                elif status == "mismatch":
                    logger.warning("[ComfyUI] 状态文件中的 PID %s 指纹不匹配（PID 复用或非本管理器启动），清理状态且不终止该进程", pid)
                    self._clear_state()
                elif status == "unverified":
                    raise ComfyUIProcessError(
                        f"状态文件记录的 PID {pid} 仍存在，但无法读取进程指纹完成核验；"
                        "本次启动已取消，且不会终止该进程。请手动检查该 PID 后再重试"
                    )

            if port_open:
                listener_pids = await asyncio.to_thread(self._find_listening_pids, port)
                pid_text = "、".join(map(str, listener_pids)) if listener_pids else "未知"
                raise ComfyUIProcessError(
                    f"端口 {host}:{port} 已被其他进程占用（PID：{pid_text}），不是本插件启动的 ComfyUI；"
                    "本次启动已取消，且不会终止任何进程。请释放端口或修改 comfyui_process.port"
                )

            plan = self.resolve_plan()
            try:
                proc, log_path = self._spawn(plan)
            except ComfyUIProcessError:
                raise
            except Exception as exc:
                raise ComfyUIProcessError(f"启动 ComfyUI 失败：无法创建进程：{exc}")

            try:
                await asyncio.to_thread(self._prune_old_logs, log_path)
            except Exception:
                pass
            started = time.monotonic()
            timeout = self._timeout("startup_timeout", 120)
            marker = self._expected_marker(plan)
            try:
                live = await asyncio.to_thread(self._inspect_process, proc.pid)
                state = {
                    "version": 1,
                    "pid": int(proc.pid),
                    "create_time": live.get("create_time") if live else None,
                    "cmd_marker": marker,
                    "cmdline": live.get("cmdline") if live else None,
                    "pgid": live.get("pgid") if live else None,
                    "host": host,
                    "mode": plan.mode,
                    "log_path": str(log_path),
                    "started_at": time.time(),
                    "manager_pid": os.getpid(),
                    "port": int(port),
                }
                await asyncio.to_thread(self._save_state, state)
                self._owned_state = dict(state)
            except Exception as exc:
                await self._terminate_owned_and_wait(proc.pid, min(self._timeout("stop_timeout", 20), 10))
                self._clear_state()
                self._proc = None
                raise ComfyUIProcessError(
                    f"ComfyUI 进程已创建（PID {proc.pid}）但无法记录进程指纹状态：{exc}；已清理刚启动的自有进程"
                )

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
                    self._clear_state()
                    self._proc = None
                    raise ComfyUIProcessError(
                        f"ComfyUI 启动失败：进程提前退出（退出码 {code}）\n日志：{log_path}\n日志末尾：\n{tail}"
                    )
                if time.monotonic() - started >= timeout:
                    tail = self._log_tail(log_path)
                    stop_wait = self._timeout("stop_timeout", 20)
                    cleaned = await self._terminate_owned_and_wait(proc.pid, stop_wait)
                    if cleaned:
                        self._clear_state()
                        self._proc = None
                        note = f"已终止本次启动的自有进程 PID {proc.pid}"
                    else:
                        note = f"自有进程 PID {proc.pid} 仍在运行，已保留状态记录以便再次停止"
                    raise ComfyUIProcessError(
                        f"等待 {timeout} 秒后端口 {port} 仍未开放（{note}）\n"
                        f"日志：{log_path}\n日志末尾：\n{tail}"
                    )
                await asyncio.sleep(0.3)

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
        """仅用于状态展示：列出监听端口的 PID。停止流程绝不使用该结果。"""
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
        """结束单个已核验的自有进程树（调用方必须先完成归属核验）。

        Windows：taskkill /PID <pid> /T /F；类 Unix：向该子进程所属进程组发送 SIGTERM，
        短暂等待后升级为 SIGKILL。不会按端口扫描或终止其他进程。
        """
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return False
        if pid <= 0 or pid in ComfyUIProcessManager._protected_pids():
            return False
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
            try:
                pgid = os.getpgid(pid)
            except OSError:
                pgid = None
            own_pgid = os.getpgrp()
            use_group = bool(pgid and pgid > 0 and pgid != own_pgid)
            try:
                if use_group:
                    os.killpg(pgid, signal.SIGTERM)
                else:
                    os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                return True
            except OSError:
                return False
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if not _posix_pid_is_alive(pid):
                    return True
                time.sleep(0.15)
            try:
                if use_group:
                    os.killpg(pgid, signal.SIGKILL)
                else:
                    os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                return True
            except OSError:
                return False
            return True
        except Exception:
            return False

    async def stop(self) -> str:
        """关闭本机 ComfyUI。

        只终止状态文件中记录的、经创建时间与命令行指纹核验仍属本管理器启动的进程树。
        端口被外部进程占用、记录缺失/过期/PID 被复用时只报告并清理（如适用），不杀任何进程。
        """
        if not self.enabled:
            raise ComfyUIProcessError("ComfyUI 启停功能已关闭（插件配置 comfyui_process.enabled）")
        host, port, is_local = self.host_port()
        if not is_local:
            raise ComfyUIProcessError(f"server_address 指向 {host}:{port}，不是本机地址，不能从插件指令关闭 ComfyUI")
        probe = self._probe_host(host)
        async with self._get_lock():
            state = self._current_state()
            if state is not None:
                status, _live = await asyncio.to_thread(self._verify_owned_state, state)
                pid = state.get("pid")
                running = await asyncio.to_thread(port_is_open, probe, port)
                if status == "owned":
                    return await self._stop_owned(int(pid), host, port, probe)
                if status == "gone":
                    self._clear_state()
                    if self._proc is not None and self._proc.poll() is not None:
                        self._proc = None
                    if running:
                        return (
                            f"ℹ️ 记录的自有进程（PID：{pid}）已退出；端口 {host}:{port} 目前由其他进程占用，"
                            "不是本插件启动的进程，未终止任何进程"
                        )
                    return f"ℹ️ ComfyUI 当前未运行（{host}:{port} 未监听；已清理过期的进程记录 PID：{pid}）"
                if status == "mismatch":
                    self._clear_state()
                    if self._proc is not None and self._proc.poll() is not None:
                        self._proc = None
                    port_note = "仍被其他进程占用" if running else "未监听"
                    return (
                        f"ℹ️ 记录的 PID {pid} 已被复用或不属于本插件启动的 ComfyUI（进程指纹不匹配），"
                        f"已清除状态，未终止任何进程；端口 {host}:{port} {port_note}"
                    )
                # unverified
                return (
                    f"ℹ️ 记录的 PID {pid} 仍存在，但无法读取其命令行/创建时间完成指纹核验；"
                    "为确保不误杀，未终止该进程，也未清除状态。请手动检查该 PID"
                )

            if self._proc is not None and self._proc.poll() is not None:
                self._proc = None
            running = await asyncio.to_thread(port_is_open, probe, port)
            if running:
                return (
                    f"ℹ️ 端口 {host}:{port} 正被其他进程占用，但该进程未由插件启动，无法停止；"
                    "本插件不会按端口终止任何进程"
                )
            return f"ℹ️ ComfyUI 当前未运行（{host}:{port} 未监听）"

    async def _stop_owned(self, pid: int, host: str, port: int, probe: str) -> str:
        killed_ok = False
        try:
            killed_ok = await asyncio.to_thread(self._kill_pid_tree, pid)
        except Exception:
            killed_ok = False
        started = time.monotonic()
        timeout = self._timeout("stop_timeout", 20)
        port_other = False
        while True:
            gone = await asyncio.to_thread(self._pid_gone, pid)
            running = await asyncio.to_thread(port_is_open, probe, port)
            if gone:
                if running:
                    port_other = True
                break
            if time.monotonic() - started >= timeout:
                log_path = self._log_path or ""
                raise ComfyUIProcessError(
                    f"已发送停止指令，但 {timeout} 秒后自有进程 PID {pid} 仍未退出"
                    f"（kill 调用结果：{'成功' if killed_ok else '失败'}）；"
                    "未按端口终止其他进程。请检查进程 PID 或日志"
                    + (f"：{log_path}" if log_path else "")
                )
            await asyncio.sleep(0.3)

        self._clear_state()
        self._proc = None
        elapsed = time.monotonic() - started
        if port_other:
            return (
                f"✅ ComfyUI 已关闭（自有进程 PID {pid} 已结束，耗时 {elapsed:.1f} 秒；"
                f"端口 {host}:{port} 仍由其他进程监听，未终止该进程）"
            )
        return (
            f"✅ ComfyUI 已关闭（{host}:{port} 已停止监听，耗时 {elapsed:.1f} 秒，"
            f"结束进程：{pid}）"
        )

    # ---------- 状态 ----------
    async def status(self) -> dict:
        """只读状态：端口监听、插件自有进程是否仍在且通过指纹核验、最近日志等。"""
        host, port, is_local = self.host_port()
        probe = self._probe_host(host)
        running = await asyncio.to_thread(port_is_open, probe, port)
        state = self._current_state()
        owned_status = "none"
        owned_pid = None
        if state is not None:
            owned_status, _live = await asyncio.to_thread(self._verify_owned_state, state)
            if owned_status == "owned":
                try:
                    owned_pid = int(state.get("pid"))
                except (TypeError, ValueError):
                    owned_pid = None
        info = {
            "enabled": self.enabled,
            "host": host,
            "port": port,
            "is_local": is_local,
            "running": running,
            "pids": [],
            "tracked_pid": owned_pid,
            "owned": bool(owned_pid),
            "owned_pid": owned_pid,
            "owned_status": owned_status,
            "state_path": str(self.state_path),
            "log": str(self._log_path) if self._log_path else (str(state.get("log_path")) if state and state.get("log_path") else None),
            "plan_text": None,
            "config_error": None,
        }
        if state is not None:
            info["state_pid"] = state.get("pid")
            info["state_port"] = state.get("port")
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
