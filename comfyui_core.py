"""Shared, standard-library-only core helpers for astrbot_plugin_comfyui v4.0.3.

This module deliberately has no dependency on AstrBot, aiohttp, or any ComfyUI
runtime. It is imported by the plugin's main process and can be tested fully
offline.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

__all__ = ["PageAuthContext", "QueueLimitError", "GenerationJobRunner"]


@dataclass(frozen=True)
class PageAuthContext:
    """Authorization context for one authenticated WebUI Dashboard identity.

    The Dashboard identity is intentionally independent from QQ's admin_ids.
    Use from_config with the plugin's full config mapping to build the context
    from control.webui_admin_users / control.webui_allow_users.
    """

    identity: str
    admin_users: frozenset[str]
    allow_users: frozenset[str]
    lockdown: bool
    bypass_cooldown: bool
    bypass_sensitive: bool

    @staticmethod
    def _clean(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value.strip()
        return str(value).strip()

    @classmethod
    def _identity_set(cls, value: Any) -> frozenset[str]:
        if value is None:
            return frozenset()
        if isinstance(value, str):
            value = [value]
        try:
            items = list(value)
        except TypeError:
            return frozenset()
        return frozenset(item for item in (cls._clean(v) for v in items) if item)

    def __post_init__(self) -> None:
        # Normalize direct-constructor inputs too, so both PageAuthContext(...)
        # and PageAuthContext.from_config(...) are safe.
        object.__setattr__(self, "identity", self._clean(self.identity))
        object.__setattr__(self, "admin_users", self._identity_set(self.admin_users))
        object.__setattr__(self, "allow_users", self._identity_set(self.allow_users))
        object.__setattr__(self, "lockdown", bool(self.lockdown))
        object.__setattr__(self, "bypass_cooldown", bool(self.bypass_cooldown))
        object.__setattr__(self, "bypass_sensitive", bool(self.bypass_sensitive))

    @classmethod
    def from_config(
        cls,
        config: dict,
        identity: Any,
        *,
        control_key: str = "control",
    ) -> "PageAuthContext":
        """Build a context from the plugin config mapping.

        control_key selects the control subsection (default "control").
        Passing control_key=None treats the whole mapping as the control
        section. Missing or invalid sections degrade to safe defaults.
        """
        section: Mapping[str, Any] = {}
        if isinstance(config, Mapping):
            if control_key:
                candidate = config.get(control_key, {})
            else:
                candidate = config
            if isinstance(candidate, Mapping):
                section = candidate

        admin_users = cls._identity_set(section.get("webui_admin_users", []))
        allow_users = cls._identity_set(section.get("webui_allow_users", []))
        raw_lockdown = section.get("lockdown", False)
        if isinstance(raw_lockdown, str):
            lockdown = raw_lockdown.strip().lower() not in ("", "0", "false", "no", "off")
        else:
            lockdown = bool(raw_lockdown)

        # WebUI uses the existing plugin admin_bypass settings. Missing values
        # follow the plugin's historical defaults from the config schema.
        bypass = section.get("admin_bypass", {})
        if not isinstance(bypass, Mapping):
            bypass = {}
        bypass_cooldown = bool(bypass.get("cooldown", True))
        bypass_sensitive = bool(bypass.get("sensitive_words", True))

        return cls(
            identity=cls._clean(identity),
            admin_users=admin_users,
            allow_users=allow_users,
            lockdown=lockdown,
            bypass_cooldown=bypass_cooldown,
            bypass_sensitive=bypass_sensitive,
        )

    @property
    def is_admin(self) -> bool:
        return bool(self.identity and self.identity in self.admin_users)

    def check_use(self, *, admin_only: bool = False) -> tuple[bool, str]:
        """Return (allowed, reason) for using or administering the WebUI."""
        if not self.identity:
            return False, "未能确认当前 Dashboard 用户"
        if admin_only and not self.is_admin:
            return False, "需要 WebUI 管理员权限"
        if not self.is_admin and self.allow_users and self.identity not in self.allow_users:
            return False, "当前 Dashboard 用户不在插件允许名单中"
        if not self.is_admin and self.lockdown:
            return False, "绘图功能全局锁定中，仅 WebUI 管理员可用"
        return True, ""

    @property
    def can_bypass_cooldown(self) -> bool:
        return bool(self.is_admin and self.bypass_cooldown)

    @property
    def can_bypass_sensitive(self) -> bool:
        return bool(self.is_admin and self.bypass_sensitive)


class QueueLimitError(RuntimeError):
    """Raised when a generation task cannot be queued because of a limit."""


class GenerationJobRunner:
    """In-memory, thread-safe registry of asynchronous generation tasks.

    Public tasks returned by this class never contain internal cancel Events or
    underscore-prefixed bookkeeping fields. Callers should treat returned
    dictionaries as snapshots, not live mutable state.
    """

    ACTIVE_STATUSES = ("queued", "generating", "canceling")
    TERMINAL_STATUSES = ("completed", "failed", "canceled")
    _ALL_STATUSES = ACTIVE_STATUSES + TERMINAL_STATUSES

    _CREATE_PROTECTED_KEYS = frozenset(
        {
            "id",
            "owner",
            "kind",
            "created_at",
            "started_at",
            "finished_at",
            "status",
            "message",
            "cancel_requested",
        }
    )
    _FINISH_PROTECTED_KEYS = _CREATE_PROTECTED_KEYS

    def __init__(
        self,
        max_per_user: int = 2,
        max_total: int = 20,
        ttl_seconds: float = 3600,
        now_fn: Callable[[], float] = time.time,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self.max_per_user = int(max_per_user)
        self.max_total = int(max_total)
        self.ttl_seconds = ttl_seconds
        self.now_fn = now_fn or time.time
        self.id_factory = id_factory
        self._lock = threading.RLock()
        self._tasks: dict[str, dict[str, Any]] = {}
        # The contract names this internal mapping explicitly; keep it
        # available as "cancels" while retaining the private alias used by
        # the helper methods below. Both names refer to the same dict.
        self.cancels: dict[str, threading.Event] = {}
        self._cancels = self.cancels
        self._orders: dict[str, int] = {}
        self._next_order = 0

    # ------------------------------------------------------------------
    # Internal helpers (callers hold self._lock)
    # ------------------------------------------------------------------
    def _now_value(self) -> float:
        return float(self.now_fn())

    @staticmethod
    def _normalize_owner(owner: Any) -> str:
        if owner is None:
            return ""
        if isinstance(owner, str):
            return owner.strip()
        return str(owner).strip()

    @staticmethod
    def _validate_field_names(fields: Mapping[str, Any], protected: frozenset[str]) -> None:
        for key in fields:
            if not isinstance(key, str):
                raise ValueError("字段名必须是字符串")
            if key in protected:
                raise ValueError(f"字段 {key} 为任务核心字段，不能通过扩展字段覆盖")

    @staticmethod
    def _round_elapsed(value: float) -> float:
        try:
            rounded = Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            return float(rounded)
        except Exception:
            return round(float(value), 1)

    def _new_task_id_locked(self) -> str:
        if self.id_factory is None:
            while True:
                task_id = uuid.uuid4().hex
                if task_id not in self._tasks:
                    return task_id
        for _ in range(10):
            raw = self.id_factory()
            task_id = "" if raw is None else str(raw).strip()
            if task_id and task_id not in self._tasks:
                return task_id
        raise ValueError("无法生成唯一任务 ID")

    def _count_active_locked(
        self, owner: str | None = None, *, include_exempt: bool = True
    ) -> int:
        active = self.ACTIVE_STATUSES
        if owner is None:
            return sum(
                1
                for task in self._tasks.values()
                if task.get("status") in active
                and (include_exempt or not task.get("_limit_exempt"))
            )
        return sum(
            1
            for task in self._tasks.values()
            if task.get("status") in active
            and task.get("owner") == owner
            and (include_exempt or not task.get("_limit_exempt"))
        )

    def _queued_ids_locked(self) -> list[str]:
        queued = [
            task_id
            for task_id, task in self._tasks.items()
            if task.get("status") == "queued"
        ]
        queued.sort(key=self._task_sort_key_locked)
        return queued

    def _task_sort_key_locked(self, task_id: str) -> tuple[float, int]:
        task = self._tasks.get(task_id)
        if task is None:
            return (float("inf"), self._orders.get(task_id, 0))
        try:
            created = float(task.get("created_at"))
        except (TypeError, ValueError):
            created = float("inf")
        return (created, self._orders.get(task_id, 0))

    def _snapshot_locked(
        self,
        task_id: str,
        now: float,
        queued_ids: list[str] | None = None,
    ) -> dict[str, Any] | None:
        task = self._tasks.get(task_id)
        if task is None:
            return None

        if queued_ids is None:
            queued_ids = self._queued_ids_locked()
        queue_position: int | None
        status = task.get("status")
        if status == "queued":
            try:
                queue_position = queued_ids.index(task_id) + 1
            except ValueError:
                queue_position = None
        elif status in ("generating", "canceling"):
            queue_position = 0
        else:
            queue_position = None

        snapshot: dict[str, Any] = {}
        for key, value in task.items():
            if isinstance(key, str) and key.startswith("_"):
                continue
            if isinstance(value, threading.Event):
                continue
            snapshot[key] = value

        terminal = status in self.TERMINAL_STATUSES
        start = task.get("started_at")
        if start is None:
            start = task.get("created_at")
        if terminal:
            end = task.get("finished_at")
            if end is None:
                # A terminal state set through set() has no finished_at; using
                # current time is more useful than failing the snapshot.
                end = now
        else:
            end = now
        try:
            elapsed = self._round_elapsed(float(end) - float(start))
        except (TypeError, ValueError):
            elapsed = 0.0

        snapshot["elapsed_seconds"] = elapsed
        snapshot["terminal"] = bool(terminal)
        snapshot["queue_position"] = queue_position
        return snapshot

    def _cleanup_locked(self, now: float) -> int:
        removed = 0
        ttl = float(self.ttl_seconds)
        for task_id, task in list(self._tasks.items()):
            status = task.get("status")
            if status not in self.TERMINAL_STATUSES:
                # Active tasks are retained no matter how old they are.
                continue
            # Terminal tasks never need a cancel event. This also repairs
            # tasks made terminal through set().
            self._cancels.pop(task_id, None)
            reference = task.get("finished_at")
            if reference is None:
                reference = task.get("created_at")
            try:
                age = now - float(reference)
            except (TypeError, ValueError):
                continue
            if age > ttl:
                self._tasks.pop(task_id, None)
                self._orders.pop(task_id, None)
                self._cancels.pop(task_id, None)
                removed += 1
        return removed

    # ------------------------------------------------------------------
    # Task lifecycle
    # ------------------------------------------------------------------
    def create(
        self,
        owner: str,
        kind: str = "txt2img",
        *,
        exempt_limits: bool = False,
        **fields: Any,
    ) -> dict[str, Any]:
        """Create a queued task and return its snapshot.

        Extra fields may include underscore-prefixed internal fields (which
        snapshots hide), but must not use core task keys
        (id/owner/kind/timestamps/status/message/cancel_requested). Passing a
        reserved key raises ValueError. task_id and other domain fields such
        as prompt/workflow/params are allowed.

        exempt_limits=True keeps an auxiliary task visible in the queue while
        excluding it from this runner's per-user and total quota counts.
        """
        owner_value = self._normalize_owner(owner)
        if not owner_value:
            raise QueueLimitError("任务所属用户不能为空")
        self._validate_field_names(fields, self._CREATE_PROTECTED_KEYS)

        with self._lock:
            now = self._now_value()
            self._cleanup_locked(now)

            if not exempt_limits:
                if self._count_active_locked(owner_value, include_exempt=False) >= self.max_per_user:
                    raise QueueLimitError(f"每位用户最多同时 {self.max_per_user} 个任务")
                if self._count_active_locked(None, include_exempt=False) >= self.max_total:
                    raise QueueLimitError(f"任务队列已满（上限 {self.max_total}）")

            task_id = self._new_task_id_locked()
            task: dict[str, Any] = {
                "id": task_id,
                "owner": owner_value,
                "kind": kind,
                "status": "queued",
                "created_at": now,
                "started_at": None,
                "finished_at": None,
                "message": "已加入生成队列",
                "cancel_requested": False,
            }
            task.update(fields)
            if exempt_limits:
                task["_limit_exempt"] = True
            self._tasks[task_id] = task
            self._orders[task_id] = self._next_order
            self._next_order += 1
            self._cancels[task_id] = threading.Event()
            return self._snapshot_locked(task_id, now)

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._snapshot_locked(task_id, self._now_value())

    def owner_get(
        self,
        task_id: str,
        identity: str,
        *,
        is_admin: bool = False,
    ) -> dict[str, Any] | None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            if not is_admin and task.get("owner") != identity:
                return None
            return self._snapshot_locked(task_id, self._now_value())

    def cancel_event(self, task_id: str) -> threading.Event | None:
        with self._lock:
            if task_id not in self._tasks:
                return None
            return self._cancels.get(task_id)

    def is_canceled(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return False
            return bool(task.get("cancel_requested")) or task.get("status") in (
                "canceling",
                "canceled",
            )

    def mark_running(self, task_id: str, message: str = "正在生成…") -> dict[str, Any] | None:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            status = task.get("status")
            if status not in self.ACTIVE_STATUSES:
                return None
            now = self._now_value()
            # Cancellation wins: never turn a canceling task back into a
            # generating one after a cancel request was observed.
            if status == "canceling" or task.get("cancel_requested"):
                return self._snapshot_locked(task_id, now)
            task["status"] = "generating"
            if task.get("started_at") is None:
                task["started_at"] = now
            task["message"] = message
            return self._snapshot_locked(task_id, now)

    def set(self, task_id: str, **fields: Any) -> dict[str, Any] | None:
        """Update task fields; status values must be known task statuses."""
        for key, value in fields.items():
            if not isinstance(key, str):
                raise ValueError("字段名必须是字符串")
            if key == "id":
                raise ValueError("不能修改任务 id")
            if key == "status" and value not in self._ALL_STATUSES:
                raise ValueError(f"任务状态不合法: {value!r}")

        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return None
            now = self._now_value()

            task.update(fields)
            status = task.get("status")
            if status in self.TERMINAL_STATUSES:
                self._cancels.pop(task_id, None)
            else:
                # Keep the internal cancel Event consistent with the public
                # status/flag even after arbitrary field updates (including
                # reopening a terminal task or naming canceling directly).
                event = self._cancels.get(task_id)
                if event is None:
                    event = threading.Event()
                    self._cancels[task_id] = event
                if status == "canceling":
                    task["cancel_requested"] = True
                    event.set()
                elif task.get("cancel_requested"):
                    event.set()
                else:
                    event.clear()
            return self._snapshot_locked(task_id, now)

    def finish(
        self,
        task_id: str,
        status: str,
        message: str | None = None,
        **fields: Any,
    ) -> dict[str, Any] | None:
        """Move an active task to a terminal state.

        Calling finish again on an already terminal task is a no-op for that
        task (its status, finished_at and fields are not overwritten). The
        call still runs TTL cleanup as required by the contract.
        """
        if status not in self.TERMINAL_STATUSES:
            raise ValueError(f"终止状态不合法: {status!r}")
        self._validate_field_names(fields, self._FINISH_PROTECTED_KEYS)

        with self._lock:
            now = self._now_value()
            task = self._tasks.get(task_id)
            if task is None:
                self._cleanup_locked(now)
                return None

            if task.get("status") in self.TERMINAL_STATUSES:
                self._cleanup_locked(now)
                return self._snapshot_locked(task_id, now)

            for key, value in fields.items():
                task[key] = value
            task["status"] = status
            task["finished_at"] = now
            if message is not None:
                task["message"] = message
            self._cancels.pop(task_id, None)
            self._cleanup_locked(now)
            return self._snapshot_locked(task_id, now)

    def request_cancel(
        self,
        task_id: str,
        identity: str,
        *,
        is_admin: bool = False,
    ) -> tuple[bool, str, dict[str, Any] | None]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return False, "找不到该任务", None
            if not is_admin and task.get("owner") != identity:
                return False, "找不到该任务", None

            now = self._now_value()
            if task.get("status") in self.TERMINAL_STATUSES:
                return True, "任务已结束", self._snapshot_locked(task_id, now)

            event = self._cancels.get(task_id)
            if event is None:
                event = threading.Event()
                self._cancels[task_id] = event
            event.set()
            task["cancel_requested"] = True
            task["status"] = "canceling"
            task["message"] = "正在停止…"
            return True, "正在停止…", self._snapshot_locked(task_id, now)

    # ------------------------------------------------------------------
    # TTL / snapshots / listing
    # ------------------------------------------------------------------
    def cleanup(self) -> int:
        with self._lock:
            return self._cleanup_locked(self._now_value())

    def snapshot(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._snapshot_locked(task_id, self._now_value())

    def list(
        self,
        owner: str | None = None,
        *,
        all_owners: bool = False,
    ) -> list[dict[str, Any]]:
        """List snapshots ordered by created_at (ties: creation order).

        Unless all_owners=True, owner is matched exactly (owner=None thus
        matches no task). queue_position is global across all queued tasks
        and counts only status == queued.
        """
        with self._lock:
            now = self._now_value()
            self._cleanup_locked(now)
            if all_owners:
                task_ids = list(self._tasks.keys())
            else:
                task_ids = [
                    task_id
                    for task_id, task in self._tasks.items()
                    if task.get("owner") == owner
                ]
            task_ids.sort(key=self._task_sort_key_locked)
            queued_ids = self._queued_ids_locked()
            snapshots: list[dict[str, Any]] = []
            for task_id in task_ids:
                item = self._snapshot_locked(task_id, now, queued_ids)
                if item is not None:
                    snapshots.append(item)
            return snapshots

    def count_active(self, owner: str | None = None) -> int:
        with self._lock:
            return self._count_active_locked(owner)
