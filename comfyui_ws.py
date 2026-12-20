# -*- coding: utf-8 -*-
"""ComfyUI WebSocket progress & preview monitor (v4.1.0)."""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import time
from typing import Any, Callable


def http_to_ws_url(base_url: str, client_id: str) -> str:
    url = str(base_url or "").strip().rstrip("/")
    if url.startswith("https://"):
        ws_base = "wss://" + url[len("https://"):]
    elif url.startswith("http://"):
        ws_base = "ws://" + url[len("http://"):]
    elif url.startswith(("ws://", "wss://")):
        ws_base = url
    else:
        ws_base = "ws://" + url
    return f"{ws_base}/ws?clientId={client_id}"


def decode_ws_preview_frame(payload: bytes) -> str | None:
    if not isinstance(payload, (bytes, bytearray)) or len(payload) <= 8:
        return None
    event_type, img_type = struct.unpack(">II", payload[:8])
    if event_type != 1:
        return None
    raw = bytes(payload[8:])
    if not raw or len(raw) > 512 * 1024:
        return None
    mime = "image/png" if img_type == 2 or raw.startswith(b"\x89PNG") else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(raw).decode("ascii")


async def watch_prompt_via_ws(
    session: Any,
    base_url: str,
    client_id: str,
    prompt_id: str,
    *,
    deadline: float,
    cancel_event: Any = None,
    workflow: dict | None = None,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    ws_connect = getattr(session, "ws_connect", None)
    if not callable(ws_connect):
        return {"status": "fallback", "error": ""}

    ws_url = http_to_ws_url(base_url, client_id)
    node_titles: dict[str, str] = {}
    if isinstance(workflow, dict):
        for nid, nd in workflow.items():
            if not isinstance(nd, dict):
                continue
            meta = nd.get("_meta") if isinstance(nd.get("_meta"), dict) else {}
            title = str(meta.get("title") or nd.get("class_type") or "").strip()
            if title:
                node_titles[str(nid)] = title

    state: dict[str, Any] = {"node_id": "", "node_title": "", "step": 0, "max_steps": 0, "percent": 0, "preview": ""}

    def _emit():
        if callable(progress_callback):
            try:
                progress_callback(dict(state))
            except Exception:
                pass

    try:
        async with ws_connect(ws_url, heartbeat=20.0) as ws:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return {"status": "canceled", "error": ""}
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"status": "timeout", "error": ""}
                try:
                    msg = await asyncio.wait_for(ws.receive(), timeout=min(0.4, remaining))
                except asyncio.TimeoutError:
                    continue
                msg_type = getattr(msg, "type", None)
                if msg_type in (8, 256, 257, 258):
                    return {"status": "fallback", "error": ""}
                if msg_type == 2 or isinstance(getattr(msg, "data", None), (bytes, bytearray)):
                    preview_url = decode_ws_preview_frame(getattr(msg, "data", b""))
                    if preview_url:
                        state["preview"] = preview_url
                        _emit()
                    continue
                if msg_type == 1 or isinstance(getattr(msg, "data", None), str):
                    try:
                        packet = json.loads(msg.data)
                    except Exception:
                        continue
                    if not isinstance(packet, dict):
                        continue
                    ev = str(packet.get("type") or "")
                    data = packet.get("data") if isinstance(packet.get("data"), dict) else {}
                    ev_pid = data.get("prompt_id")
                    if ev_pid is not None and str(ev_pid) != str(prompt_id):
                        continue
                    if ev == "executing":
                        node = data.get("node")
                        if node is None:
                            if ev_pid is None or str(ev_pid) != str(prompt_id):
                                continue
                            return {"status": "done", "error": ""}
                        nid = str(node)
                        state.update({"node_id": nid, "node_title": node_titles.get(nid, nid), "step": 0, "max_steps": 0, "percent": 0})
                        _emit()
                    elif ev == "progress":
                        try:
                            val = int(data.get("value") or 0)
                        except (TypeError, ValueError):
                            val = 0
                        try:
                            mx = int(data.get("max") or 0)
                        except (TypeError, ValueError):
                            mx = 0
                        nid = str(data.get("node") or state["node_id"] or "")
                        state["node_id"] = nid
                        if nid:
                            state["node_title"] = node_titles.get(nid, state["node_title"] or nid)
                        state["step"], state["max_steps"] = val, mx
                        state["percent"] = int(round((val / mx) * 100)) if mx > 0 else 0
                        _emit()
                    elif ev == "execution_error":
                        if ev_pid is not None and str(ev_pid) != str(prompt_id):
                            continue
                        exc_msg = str(data.get("exception_message") or data.get("exception_type") or "工作流执行失败")
                        node_type = str(data.get("node_type") or "")
                        node_id = str(data.get("node_id") or "")
                        prefix = f"节点 {node_id}({node_type}) " if node_id else ""
                        return {"status": "error", "error": f"工作流执行失败: {prefix}{exc_msg}"[:400]}
                    elif ev == "execution_interrupted":
                        if ev_pid is not None and str(ev_pid) != str(prompt_id):
                            continue
                        return {"status": "canceled", "error": ""}
    except Exception:
        return {"status": "fallback", "error": ""}
