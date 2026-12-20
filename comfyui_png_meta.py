# -*- coding: utf-8 -*-
"""PNG metadata embedding and reverse-reading helpers (v4.1.0)."""

from __future__ import annotations

import json
import struct
import zlib
from typing import Any

try:
    from .comfyui_graph import WorkflowGraphAnalyzer, is_link
except ImportError:
    from comfyui_graph import WorkflowGraphAnalyzer, is_link

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_MAX_DECOMPRESSED_TEXT_BYTES = 2 * 1024 * 1024
_SENSITIVE_META_KEYS = frozenset({"api_key", "token", "authorization", "password", "secret"})


def _redact_meta(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _redact_meta(v) for k, v in value.items() if str(k).lower() not in _SENSITIVE_META_KEYS}
    if isinstance(value, list):
        return [_redact_meta(v) for v in value]
    return value


def _safe_zlib_decompress(raw: bytes, max_bytes: int = _MAX_DECOMPRESSED_TEXT_BYTES) -> bytes:
    decomp = zlib.decompressobj()
    out = decomp.decompress(raw, max_bytes + 1)
    if len(out) > max_bytes or not decomp.eof:
        raise ValueError("压缩元数据块超过大小上限")
    return out



def make_png_chunk(payload: bytes) -> bytes:
    """Wrap 4-byte chunk type + data with spec-compliant data length and CRC32."""
    data_len = max(0, len(payload) - 4)
    return struct.pack(">I", data_len) + payload + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)


def make_itxt_chunk(keyword: str, text: str) -> bytes:
    payload = keyword.encode("latin-1") + b"\x00" + b"\x00\x00\x00\x00" + text.encode("utf-8")
    return make_png_chunk(b"iTXt" + payload)


def embed_png_metadata(png_bytes: bytes, metadata: dict, *, strict: bool = False) -> bytes:
    data = bytes(png_bytes or b"")
    if not data.startswith(PNG_SIGNATURE):
        if strict:
            raise ValueError("不是有效的 PNG 图片")
        return data
    meta = _redact_meta(dict(metadata or {}))
    chunk = make_itxt_chunk("comfyui", json.dumps(meta, ensure_ascii=False, separators=(",", ":")))
    out = bytearray(data[:8])
    pos = 8
    found_end = False
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        end = pos + 12 + length
        if end > len(data):
            if strict:
                raise ValueError("PNG 数据不完整")
            return data
        chunk_type = data[pos + 4:pos + 8]
        chunk_payload = data[pos + 8:pos + 8 + length]
        whole = data[pos:end]
        if chunk_type == b"iTXt" and chunk_payload.startswith(b"comfyui\x00"):
            pos = end
            continue
        if chunk_type == b"IEND":
            out.extend(chunk)
            out.extend(whole)
            found_end = True
            pos = end
            break
        out.extend(whole)
        pos = end
    if not found_end:
        if strict:
            raise ValueError("PNG 缺少 IEND")
        return data
    if pos < len(data):
        out.extend(data[pos:])
    return bytes(out)


def read_png_text_chunks(png_bytes: bytes) -> dict[str, str]:
    data = bytes(png_bytes or b"")
    if not data.startswith(PNG_SIGNATURE):
        return {}
    chunks: dict[str, str] = {}
    pos = 8
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        end = pos + 12 + length
        if end > len(data):
            break
        chunk_type = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        pos = end
        if chunk_type == b"tEXt":
            sep = payload.find(b"\x00")
            if sep > 0:
                chunks[payload[:sep].decode("latin-1", errors="ignore")] = payload[sep + 1:].decode("utf-8", errors="replace")
        elif chunk_type == b"zTXt":
            sep = payload.find(b"\x00")
            if sep > 0 and sep + 2 <= len(payload) and payload[sep + 1] == 0:
                try:
                    chunks[payload[:sep].decode("latin-1", errors="ignore")] = _safe_zlib_decompress(payload[sep + 2:]).decode("utf-8", errors="replace")
                except Exception:
                    pass
        elif chunk_type == b"iTXt":
            sep = payload.find(b"\x00")
            if sep > 0 and sep + 3 <= len(payload):
                key = payload[:sep].decode("latin-1", errors="ignore")
                comp_flag, comp_method = payload[sep + 1], payload[sep + 2]
                rest = payload[sep + 3:]
                n1 = rest.find(b"\x00")
                if n1 >= 0:
                    rest = rest[n1 + 1:]
                    n2 = rest.find(b"\x00")
                    if n2 >= 0:
                        text_bytes = rest[n2 + 1:]
                        if comp_flag == 1 and comp_method == 0:
                            try:
                                text_bytes = _safe_zlib_decompress(text_bytes)
                            except Exception:
                                continue
                        chunks[key] = text_bytes.decode("utf-8", errors="replace")
        elif chunk_type == b"IEND":
            break
    return chunks


def _extract_text_from_node(node: dict) -> str:
    if not isinstance(node, dict):
        return ""
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        return ""
    for key in ("text", "opt_text", "string", "text_positive", "positive", "prompt", "wildcard_text", "negative", "text_negative"):
        val = inputs.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _parse_comfyui_prompt_graph(prompt_graph: dict) -> dict[str, Any]:
    graph = WorkflowGraphAnalyzer(prompt_graph).analyze()
    pos_id = graph.get("positive_node_id")
    neg_id = graph.get("negative_node_id")
    positive = _extract_text_from_node(prompt_graph.get(str(pos_id))) if pos_id else ""
    negative = _extract_text_from_node(prompt_graph.get(str(neg_id))) if neg_id else ""
    params: dict[str, Any] = {}
    base_samplers = graph.get("base_sampler_ids") or graph.get("sampler_ids") or []
    if base_samplers:
        s_node = prompt_graph.get(str(base_samplers[0])) or {}
        s_ins = s_node.get("inputs") if isinstance(s_node.get("inputs"), dict) else {}
        for k in ("seed", "noise_seed", "steps", "cfg", "sampler_name", "scheduler", "denoise"):
            val = s_ins.get(k)
            if val is not None and not is_link(val):
                target_k = "seed" if k == "noise_seed" else k
                if target_k not in params:
                    params[target_k] = val
        if "seed" not in params and is_link(s_ins.get("noise")):
            rn = prompt_graph.get(str(s_ins["noise"][0]))
            if isinstance(rn, dict) and str(rn.get("class_type") or "") == "RandomNoise":
                ns = (rn.get("inputs") or {}).get("noise_seed")
                if ns is not None and not is_link(ns):
                    params["seed"] = ns
    width = height = None
    for lid in graph.get("base_latent_ids") or []:
        lnode = prompt_graph.get(str(lid)) or {}
        lins = lnode.get("inputs") if isinstance(lnode.get("inputs"), dict) else {}
        w, h = lins.get("width"), lins.get("height")
        if isinstance(w, (int, float)) and not isinstance(w, bool) and isinstance(h, (int, float)) and not isinstance(h, bool):
            width, height = int(w), int(h)
            break
    loras = [str(item["name"]) for item in (graph.get("loras") or []) if isinstance(item, dict) and item.get("active") and item.get("name")]
    return {
        "format": "comfyui_native",
        "prompt": positive,
        "negative_prompt": negative,
        "workflow": "",
        "width": width,
        "height": height,
        "params": params,
        "models": graph.get("models") or [],
        "loras": loras,
    }


def parse_png_metadata(png_bytes: bytes) -> dict[str, Any]:
    chunks = read_png_text_chunks(png_bytes)
    if not chunks:
        return {"found": False, "format": "none", "prompt": "", "negative_prompt": "", "workflow": "", "width": None, "height": None, "params": {}, "models": [], "loras": []}
    if "comfyui" in chunks:
        try:
            obj = json.loads(chunks["comfyui"])
            if isinstance(obj, dict):
                return {
                    "found": True,
                    "format": "astrbot_comfyui",
                    "prompt": str(obj.get("prompt") or ""),
                    "negative_prompt": str(obj.get("negative_prompt") or ""),
                    "workflow": str(obj.get("workflow") or ""),
                    "width": obj.get("width"),
                    "height": obj.get("height"),
                    "params": obj.get("params") if isinstance(obj.get("params"), dict) else {},
                    "models": obj.get("models") if isinstance(obj.get("models"), list) else [],
                    "loras": obj.get("loras") if isinstance(obj.get("loras"), list) else [],
                    "source": str(obj.get("source") or ""),
                    "ts": obj.get("ts"),
                }
        except Exception:
            pass
    if "prompt" in chunks:
        try:
            prompt_graph = json.loads(chunks["prompt"])
            if isinstance(prompt_graph, dict) and prompt_graph:
                parsed = _parse_comfyui_prompt_graph(prompt_graph)
                parsed["found"] = True
                return parsed
        except Exception:
            pass
    if "parameters" in chunks and chunks["parameters"].strip():
        import re as _re
        raw_text = chunks["parameters"].strip()
        pos_part, neg_part, tail = raw_text, "", ""
        if "\nNegative prompt:" in raw_text:
            pos_part, rest = raw_text.split("\nNegative prompt:", 1)
            if "\nSteps:" in rest:
                neg_part, tail_rest = rest.split("\nSteps:", 1)
                tail = "Steps:" + tail_rest
            else:
                neg_part = rest
            neg_part = neg_part.strip()
        elif "\nSteps:" in raw_text:
            pos_part, tail_rest = raw_text.split("\nSteps:", 1)
            tail = "Steps:" + tail_rest
        a_params: dict[str, Any] = {}
        width = height = None
        if tail:
            m = _re.search(r"Steps:\s*(\d+)", tail)
            if m:
                a_params["steps"] = int(m.group(1))
            m = _re.search(r"Sampler:\s*([^,]+)", tail)
            if m:
                a_params["sampler_name"] = m.group(1).strip()
            m = _re.search(r"CFG scale:\s*([0-9.]+)", tail)
            if m:
                a_params["cfg"] = float(m.group(1))
            m = _re.search(r"Seed:\s*(\d+)", tail)
            if m:
                a_params["seed"] = int(m.group(1))
            m = _re.search(r"Size:\s*(\d+)x(\d+)", tail)
            if m:
                width, height = int(m.group(1)), int(m.group(2))
        return {"found": True, "format": "a1111", "prompt": pos_part.strip(), "negative_prompt": neg_part, "workflow": "", "width": width, "height": height, "params": a_params, "models": [], "loras": []}
    return {"found": False, "format": "none", "prompt": "", "negative_prompt": "", "workflow": "", "width": None, "height": None, "params": {}, "models": [], "loras": []}
