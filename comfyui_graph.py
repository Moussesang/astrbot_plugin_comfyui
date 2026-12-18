# -*- coding: utf-8 -*-
"""ComfyUI API-format workflow dependency analysis (v4.0.3).

Pure standard library. The analyzer follows the real link graph
(links are `[node_id, output_index]`) instead of guessing roles from
class_type substrings, and never raises for malformed workflows.
"""

from __future__ import annotations

KSAMPLER_CLASSES = ("KSampler", "KSamplerAdvanced")
OUTPUT_CLASSES = ("SaveImage", "PreviewImage", "SaveAnimatedWEBP", "SaveAnimatedPNG")
UPSCALE_CLASSES = ("LatentUpscale", "LatentUpscaleBy", "LatentUpscaleModelLoader")
IMAGE_INPUT_CLASSES = ("LoadImage", "LoadImageMask", "LoadImageOutput")
MODEL_LOADER_SPECS = {
    "UNETLoader": ("unet_name", "UNet"),
    "UNETLoaderGGUF": ("unet_name", "UNet"),
    "CheckpointLoaderSimple": ("ckpt_name", "Checkpoint"),
    "CheckpointLoader": ("ckpt_name", "Checkpoint"),
}
TEXT_INPUT_KEYS = ("text", "opt_text", "string", "text_positive", "positive", "prompt", "wildcard_text")
NEGATIVE_TEXT_KEYS = ("text", "string", "negative", "text_negative", "prompt")
LATENT_LINK_KEYS = ("samples", "latent", "latent_image", "pixels", "image", "images")


def is_link(value):
    """True when value looks like a ComfyUI link `[node_id, output_index]`."""
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return False
    first, second = value[0], value[1]
    if isinstance(first, bool) or not isinstance(first, (str, int)):
        return False
    if isinstance(second, bool):
        return False
    if isinstance(second, int):
        return True
    return isinstance(second, str) and second.isdigit()


def _is_sampler_class(class_type, inputs=None):
    """Recognize standard samplers and custom nodes like `XB_KSampler`.

    Custom sampler nodes keep the same contract (`latent_image` input plus
    positive/negative conditioning) while changing the class name.  Require the
    `latent_image` input when inputs are available so unrelated helper nodes
    mentioning KSampler are not treated as sampling stages.
    """
    class_type = str(class_type or "")
    if class_type in KSAMPLER_CLASSES:
        return True
    if "ksampler" not in class_type.lower():
        return False
    if inputs is None:
        return True
    return isinstance(inputs, dict) and "latent_image" in inputs


def link_source(value):
    if is_link(value):
        return str(value[0])
    return None


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_upscale_class(class_type):
    if class_type in UPSCALE_CLASSES:
        return True
    low = class_type.lower()
    return "upscale" in low and "latent" in low


def _is_encode_image_class(class_type, inputs):
    if class_type in ("VAEEncode", "VAEEncodeTiled", "VAEEncodeForInpaint"):
        return True
    if "Encode" in class_type and "Text" not in class_type:
        return any(key in inputs for key in ("pixels", "image", "images"))
    return False


def _is_text_encode(class_type):
    return "TextEncode" in class_type


def _empty_result():
    return {
        "nodes": [],
        "classes": [],
        "sampler_ids": [],
        "base_sampler_ids": [],
        "secondary_sampler_ids": [],
        "base_latent_ids": [],
        "upscale_ids": [],
        "base_latent_class": None,
        "image_input_ids": [],
        "native_image_input_ids": [],
        "encode_image_ids": [],
        "text_encode_ids": [],
        "text_encode_positive_ids": [],
        "text_node_ids": [],
        "positive_node_id": None,
        "negative_node_id": None,
        "output_ids": [],
        "models": [],
        "loras": [],
        "lora_loader_ids": [],
        "vae_node_id": None,
        "stage_count": 0,
        "supports": {
            "lora": False,
            "width_height": False,
            "denoise": False,
            "native_img2img": False,
            "img2img": False,
            "multi_stage": False,
        },
    }


class WorkflowGraphAnalyzer:
    """Analyze one API-format workflow.

    Parameters
    ----------
    workflow:
        API-format prompt graph (`{node_id: {"class_type": ..., "inputs": {...}}}`).
    input_id / neg_node_id / output_id:
        Optional configured node ids.  `positive_node_id` / `negative_node_id`
        / `output_ids` prefer the configured ids when they exist and suit the role.
    """

    def __init__(self, workflow, *, input_id=None, neg_node_id=None, output_id=None):
        self.workflow = workflow if isinstance(workflow, dict) else {}
        self.configured_input = str(input_id).strip() if input_id not in (None, "") else None
        self.configured_neg = str(neg_node_id).strip() if neg_node_id not in (None, "") else None
        self.configured_output = str(output_id).strip() if output_id not in (None, "") else None
        self._nodes = {}
        for key, node in self.workflow.items():
            if isinstance(node, dict):
                self._nodes[str(key)] = node

    # -- small accessors -------------------------------------------------
    def _inputs(self, node_id):
        node = self._nodes.get(str(node_id))
        if not isinstance(node, dict):
            return {}
        inputs = node.get("inputs")
        return inputs if isinstance(inputs, dict) else {}

    def _class(self, node_id):
        node = self._nodes.get(str(node_id))
        if not isinstance(node, dict):
            return ""
        return str(node.get("class_type") or "")

    def _link_inputs(self, node_id):
        for value in self._inputs(node_id).values():
            src = link_source(value)
            if src is not None:
                yield src

    def _upstream_nodes(self, start_ids):
        """BFS over link inputs starting at start_ids (inclusive); no samplers."""
        seen = []
        seen_set = set()
        queue = [str(x) for x in start_ids if str(x) in self._nodes]
        while queue:
            nid = queue.pop(0)
            if nid in seen_set or nid not in self._nodes:
                continue
            seen_set.add(nid)
            seen.append(nid)
            for src in self._link_inputs(nid):
                if src not in seen_set and src in self._nodes:
                    queue.append(src)
        return seen, seen_set

    # -- sampler stages --------------------------------------------------
    def _sampler_depth(self, sampler_id, memo, visiting):
        """1 for a base sampler, 1 + max(upstream sampler depth) otherwise."""
        sid = str(sampler_id)
        if sid in memo:
            return memo[sid]
        if sid in visiting:
            return 1
        visiting.add(sid)
        depth = 1
        link = self._inputs(sid).get("latent_image")
        src = link_source(link)
        if src is not None:
            chain, _ = self._upstream_nodes([src])
            upstream_samplers = [n for n in chain if _is_sampler_class(self._class(n), self._inputs(n)) and n != sid]
            for up in upstream_samplers:
                depth = max(depth, 1 + self._sampler_depth(up, memo, visiting))
        visiting.discard(sid)
        memo[sid] = depth
        return depth

    @staticmethod
    def _skip_link_for_role(key, role):
        low = str(key).lower()
        if role == "positive" and "negative" in low:
            return True
        if role == "negative" and "positive" in low:
            return True
        return False

    def _reachable_text_nodes(self, link_value, role=None):
        """Text-encode nodes reachable upstream from a conditioning link.

        role="positive"/"negative" avoids walking through a ConditioningCombine's
        opposite branch, so positive and negative prompt nodes stay separated.
        """
        src = link_source(link_value)
        if src is None:
            return []
        queue = [src]
        seen = set()
        result = []
        while queue:
            nid = queue.pop(0)
            if nid in seen or nid not in self._nodes:
                continue
            seen.add(nid)
            ct = self._class(nid)
            if _is_sampler_class(ct, self._inputs(nid)):
                continue
            inputs = self._inputs(nid)
            if _is_text_encode(ct) and any(key in inputs for key in TEXT_INPUT_KEYS):
                result.append(nid)
                continue
            for key, value in inputs.items():
                nxt = link_source(value)
                if nxt is None or nxt in seen:
                    continue
                if self._skip_link_for_role(key, role):
                    continue
                queue.append(nxt)
        return result

    def _all_reachable_nodes(self, link_value, role=None):
        src = link_source(link_value)
        if src is None:
            return []
        queue = [src]
        seen = set()
        result = []
        while queue:
            nid = queue.pop(0)
            if nid in seen or nid not in self._nodes:
                continue
            seen.add(nid)
            result.append(nid)
            ct = self._class(nid)
            if _is_sampler_class(ct, self._inputs(nid)):
                continue
            for key, value in self._inputs(nid).items():
                nxt = link_source(value)
                if nxt is not None and nxt not in seen and not self._skip_link_for_role(key, role):
                    queue.append(nxt)
        return result

    def _is_writable_text(self, node_id):
        node_id = str(node_id)
        if node_id not in self._nodes:
            return False
        inputs = self._inputs(node_id)
        if _is_sampler_class(self._class(node_id), inputs):
            return False
        return any(key in inputs for key in TEXT_INPUT_KEYS)

    # -- main ------------------------------------------------------------
    def analyze(self):
        try:
            return self._analyze()
        except Exception:
            return _empty_result()

    def _analyze(self):
        result = _empty_result()
        if not self._nodes:
            return result
        wf = self.workflow
        nodes = []
        for key, node in wf.items():
            if not isinstance(node, dict):
                continue
            nid = str(key)
            ct = str(node.get("class_type") or "")
            meta = node.get("_meta") if isinstance(node.get("_meta"), dict) else {}
            nodes.append({"id": nid, "class_type": ct, "title": str(meta.get("title") or "")})
        result["nodes"] = nodes
        result["classes"] = sorted({n["class_type"] for n in nodes if n["class_type"]})

        sampler_ids = [n["id"] for n in nodes if _is_sampler_class(n["class_type"], self._inputs(n["id"]))]
        result["sampler_ids"] = sampler_ids
        memo, depths = {}, {}
        for sid in sampler_ids:
            depths[sid] = self._sampler_depth(sid, memo, set())
        base_ids = [sid for sid in sampler_ids if depths.get(sid, 1) == 1]
        secondary_ids = [sid for sid in sampler_ids if sid not in base_ids]
        result["base_sampler_ids"] = base_ids
        result["secondary_sampler_ids"] = secondary_ids
        result["stage_count"] = max(depths.values()) if depths else 0

        # base latent / parameter nodes: upstream of base samplers' latent_image
        base_latent_ids = []
        seen_latent = set()
        for sid in base_ids:
            src = link_source(self._inputs(sid).get("latent_image"))
            if src is None or src not in self._nodes:
                continue
            chain, _ = self._upstream_nodes([src])
            for nid in chain:
                if nid in seen_latent or nid == sid:
                    continue
                ct = self._class(nid)
                if _is_sampler_class(ct, self._inputs(nid)) or _is_upscale_class(ct):
                    continue
                inputs = self._inputs(nid)
                w, h = inputs.get("width"), inputs.get("height")
                if not (_is_number(w) and _is_number(h) and w > 0 and h > 0):
                    continue
                if any(is_link(inputs.get(key)) for key in LATENT_LINK_KEYS):
                    continue
                # a linked latent/image input would make this a transform node
                linked_any = any(is_link(v) for k, v in inputs.items() if k in LATENT_LINK_KEYS)
                if linked_any:
                    continue
                seen_latent.add(nid)
                base_latent_ids.append(nid)
        result["base_latent_ids"] = base_latent_ids
        if base_latent_ids:
            result["base_latent_class"] = self._class(base_latent_ids[0]) or None

        result["upscale_ids"] = [n["id"] for n in nodes if _is_upscale_class(n["class_type"])]
        result["image_input_ids"] = [
            n["id"] for n in nodes
            if n["class_type"] in IMAGE_INPUT_CLASSES or n["class_type"].startswith("LoadImage")
        ]
        # Native image inputs: LoadImage-family nodes reachable through any linked
        # input branch upstream of a base sampler (latent/image, conditioning/
        # reference and model-adapter branches alike). Text encoders and other
        # samplers terminate traversal; orphan LoadImage nodes are ignored.
        image_input_set = set(result["image_input_ids"])
        native_image_ids = []
        native_queue = []
        for sid in base_ids:
            s_inputs = self._inputs(sid)
            # Follow every linked input of the base sampler, not only latent/image
            # keys: reference and conditioning branches (e.g. ReferenceLatent,
            # IPAdapter, ControlNet) can consume native image inputs too.
            for value in s_inputs.values():
                src = link_source(value)
                if src is not None:
                    native_queue.append(src)
        native_seen = set()
        while native_queue:
            nid = native_queue.pop(0)
            if nid in native_seen or nid not in self._nodes:
                continue
            native_seen.add(nid)
            ct = self._class(nid)
            if ct in IMAGE_INPUT_CLASSES or ct.startswith("LoadImage"):
                if nid in image_input_set and nid not in native_image_ids:
                    native_image_ids.append(nid)
                continue
            inputs = self._inputs(nid)
            if _is_sampler_class(ct, inputs):
                continue
            if _is_text_encode(ct):
                continue
            # Follow every data link upstream of the base sampler, including
            # conditioning/reference/model-adapter branches (e.g. Flux Kontext
            # reference latents or IPAdapter/ControlNet image inputs).  Prompt
            # text encoders and other samplers are terminal so prompt-only or
            # secondary-stage graphs are not misclassified.
            for key, value in inputs.items():
                nxt = link_source(value)
                if nxt is not None and nxt not in native_seen:
                    native_queue.append(nxt)
        # fall back to workflow order for stable ids
        order = {n["id"]: idx for idx, n in enumerate(nodes)}
        native_image_ids.sort(key=lambda x: order.get(x, 0))
        result["native_image_input_ids"] = native_image_ids
        result["encode_image_ids"] = [
            n["id"] for n in nodes
            if _is_encode_image_class(n["class_type"], self._inputs(n["id"]))
        ]

        text_node_ids = [
            n["id"] for n in nodes
            if not _is_sampler_class(n["class_type"], self._inputs(n["id"])) and any(k in self._inputs(n["id"]) for k in TEXT_INPUT_KEYS)
        ]
        text_encode_ids = [nid for nid in text_node_ids if _is_text_encode(self._class(nid))]
        result["text_node_ids"] = text_node_ids
        result["text_encode_ids"] = text_encode_ids

        # positive / negative reachability per sampler link
        pos_text, neg_text = [], []
        for sid in sampler_ids:
            inputs = self._inputs(sid)
            for nid in self._reachable_text_nodes(inputs.get("positive"), "positive"):
                if nid not in pos_text:
                    pos_text.append(nid)
            for nid in self._reachable_text_nodes(inputs.get("negative"), "negative"):
                if nid not in neg_text:
                    neg_text.append(nid)
        # if links are missing, don't guess from class names
        pos_only = [nid for nid in pos_text if nid not in neg_text]
        result["text_encode_positive_ids"] = pos_only

        # negative-side reachable nodes (any node, for safety checks)
        neg_reach_ids = set()
        for sid in sampler_ids:
            for nid in self._all_reachable_nodes(self._inputs(sid).get("negative"), "negative"):
                neg_reach_ids.add(nid)

        neg_text_set = set(neg_text)
        all_neg_ids = set(neg_reach_ids)

        def _valid_positive(nid):
            if not nid or nid not in self._nodes:
                return False
            if nid in all_neg_ids:
                return False
            return self._is_writable_text(nid)

        positive_node_id = None
        if self.configured_input and _valid_positive(self.configured_input):
            positive_node_id = self.configured_input
        else:
            for nid in pos_only:
                if _valid_positive(nid):
                    positive_node_id = nid
                    break
            if positive_node_id is None:
                # editor-style prompt node (e.g. EasyQwenEdit) not linked as a plain TextEncode
                for nid in text_node_ids:
                    if nid in neg_text_set or nid in all_neg_ids:
                        continue
                    if _valid_positive(nid):
                        positive_node_id = nid
                        break
            if positive_node_id is None:
                for nid in pos_only:
                    if self._nodes.get(nid):
                        positive_node_id = nid
                        break
        result["positive_node_id"] = positive_node_id

        negative_node_id = None
        if self.configured_neg and self.configured_neg in self._nodes and self.configured_neg != positive_node_id:
            inputs = self._inputs(self.configured_neg)
            if any(k in inputs for k in NEGATIVE_TEXT_KEYS) or _is_text_encode(self._class(self.configured_neg)):
                negative_node_id = self.configured_neg
        if negative_node_id is None:
            for nid in neg_text:
                if nid != positive_node_id:
                    negative_node_id = nid
                    break
        if negative_node_id is None:
            for nid in text_encode_ids:
                if nid != positive_node_id and nid not in pos_only:
                    negative_node_id = nid
                    break
        if negative_node_id is None:
            for nid in text_node_ids:
                if nid != positive_node_id and nid not in pos_only and nid not in neg_text_set:
                    inputs = self._inputs(nid)
                    if "prompt" in inputs and "clip" not in inputs:
                        continue
                    negative_node_id = nid
                    break
        result["negative_node_id"] = negative_node_id

        output_ids = [n["id"] for n in nodes if n["class_type"] in OUTPUT_CLASSES]
        if self.configured_output and self.configured_output in output_ids:
            output_ids = [self.configured_output] + [nid for nid in output_ids if nid != self.configured_output]
        result["output_ids"] = output_ids

        # models
        models = []
        for n in nodes:
            spec = MODEL_LOADER_SPECS.get(n["class_type"])
            if not spec:
                continue
            key, mtype = spec
            value = self._inputs(n["id"]).get(key)
            if isinstance(value, str) and value.strip():
                models.append({"node_id": n["id"], "type": mtype, "name": value.strip()})
        result["models"] = models

        # loras
        loras = []
        lora_loader_ids = []
        for n in nodes:
            loras_input = self._inputs(n["id"]).get("loras")
            if not isinstance(loras_input, dict):
                continue
            entries = loras_input.get("__value__")
            if not isinstance(entries, list):
                continue
            lora_loader_ids.append(n["id"])
            for item in entries:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                if not name:
                    continue
                strength = item.get("strength")
                clip_strength = item.get("clipStrength", strength)
                loras.append({
                    "node_id": n["id"],
                    "name": name,
                    "active": bool(item.get("active", False)),
                    "strength": strength,
                    "clip_strength": clip_strength,
                })
        result["loras"] = loras
        result["lora_loader_ids"] = lora_loader_ids

        # VAE source: prefer the vae link of the last decode-family node, else first VAELoader
        decode_vae = None
        vae_loaders = []
        for n in nodes:
            ct = n["class_type"]
            if ct == "VAELoader":
                vae_loaders.append(n["id"])
            if "Decode" not in ct:
                continue
            src = link_source(self._inputs(n["id"]).get("vae"))
            if src is not None and src in self._nodes:
                decode_vae = src
        result["vae_node_id"] = decode_vae or (vae_loaders[0] if vae_loaders else None)

        supports = {
            "lora": bool(lora_loader_ids),
            "width_height": bool(base_latent_ids),
            "denoise": bool(base_ids),
            "native_img2img": bool(native_image_ids),
            "img2img": bool(sampler_ids),
            "multi_stage": bool(secondary_ids),
        }
        result["supports"] = supports
        return result


def analyze_workflow(workflow, input_node_id=None, negative_node_id=None, output_node_id=None):
    """Convenience wrapper: analyze an API-format workflow dict (never raises)."""
    return WorkflowGraphAnalyzer(
        workflow,
        input_id=input_node_id,
        neg_node_id=negative_node_id,
        output_id=output_node_id,
    ).analyze()
