
from __future__ import annotations
import os
from pathlib import Path
from typing import Any
from PIL import Image, ImageOps 
import json

# --- Metadata Extraction & Parsing ---
CUSTOM_ORDER = ["Positive prompt", "Negative prompt", "Size", "Seed", "CFG scale"]
RECOGNIZED_PROPS = [
    "Negative prompt",
    "Steps",
    "Sampler",
    "Schedule type",
    "CFG scale",
    "Seed",
    "Size",
    "Model hash",
    "Model",
    "VAE hash",
    "VAE",
    "Clip skip",
    "TI hashes",
    "Version",
] 
TEXT_KEYS = ("text", "prompt", "string", "text_g", "text_l", "clip_l", "t5xxl", "MasterString","pos_prompt", "neg_prompt")

def extract_prompt_from_jpeg(img: Image.Image) -> str:
    exif_bytes = img.info.get("exif")
    if not exif_bytes:
        return "No EXIF metadata found."

    marker = b"UNICODE\x00\x00"
    idx = exif_bytes.find(marker)
    if idx == -1:
        return "No UNICODE prompt marker found in EXIF."

    payload = exif_bytes[idx + len(marker) :]
    # Ensure even byte count for UTF-16LE decoding
    if len(payload) % 2 == 1:
        payload = payload[:-1]
    text = payload.decode("utf-16le", errors="replace").replace("\x00", "").strip()
    return text or "UNICODE marker was empty."


def read_metadata(file_path: Path) -> dict[str, Any] | str:
    ext = file_path.suffix.lower()
    try:
        with Image.open(file_path) as img:
            if ext == ".png":
                params = img.info.get("parameters")
                if params:
                    if "tool" in img.info:
                        try:
                            return json.loads(params)
                        except json.JSONDecodeError:
                            return str(params)


                if '"inputs":' in str(img.info): # in this case it ComfyUI
                    try: 
                        img.info["tool"]="comfyui"
                        return img.info
                    except json.JSONDecodeError:
                        return str(img.info) 
                     

                if not img.info:
                    return "Image has no PNG metadata chunks."
                return f"Unrecognized PNG metadata keys: {', '.join(img.info.keys())}"

            if ext in (".jpg", ".jpeg"):
                return extract_prompt_from_jpeg(img)

            # other formats Fallbacks
            if img.info.get("parameters"):
                return str(img.info["parameters"])
            if img.info.get("exif"):
                return extract_prompt_from_jpeg(img)
            return "No recognized AI metadata found."
    except Exception as exc:
        return f"Error reading metadata: {exc}"


def parse_prompt_text(raw_text: str) -> dict[str, str]:
    """Parse A1111/Forge-style parameter strings into structured fields."""
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    if not lines:
        return {}

    props: dict[str, str] = {}
    positive_lines: list[str] = []
    current_multiline_key: str | None = None

    for line in lines:
        matched_key = next(
            (key for key in RECOGNIZED_PROPS if line.startswith(f"{key}:")), None
        )
        if matched_key is not None:
            _, value = line.split(":", 1)
            val_clean = value.strip()
            props[matched_key] = val_clean
            current_multiline_key = (
                "Negative prompt" if matched_key == "Negative prompt" else None
            )
        elif current_multiline_key == "Negative prompt":
            props["Negative prompt"] = f"{props['Negative prompt']} {line}".strip()
        elif not props:
            positive_lines.append(line)
        else: 
            last_key = next(reversed(props))
            props[last_key] = f"{props[last_key]} {line}".strip()

    if positive_lines:
        props["Positive prompt"] = " ".join(positive_lines).strip()

    return props


def parse_jade_dict(gen_data: dict[str, Any]) -> dict[str, str]:
    return {
        "Positive prompt": str(gen_data.get("prompt", "")),
        "Negative prompt": str(gen_data.get("ng_prompt", "")),
        "Steps": str(gen_data.get("steps", "")),
        "Sampler": str(gen_data.get("sampler", "")),
        "Schedule type": str(gen_data.get("sigma_mode", "")),
        "CFG scale": str(gen_data.get("cfg", "")),
        "Seed": str(gen_data.get("seed", "")),
        "Version": "JadePrism",
    }


def format_other_props(props: dict[str, str], exclude: set[str]) -> str:
    ordered: list[str] = []
    seen: set[str] = set()

    for key in CUSTOM_ORDER:
        if key not in exclude and key in props and props[key] != "":
            ordered.append(f"{key}: {props[key]}")
            seen.add(key)

    for key, val in props.items():
        if key not in exclude and key not in seen and val != "":
            ordered.append(f"{key}: {val}")

    return "\n".join(ordered)


#------|comfyUI|-------- 

def _resolve_link(
    graph: dict[str, Any], value: Any, _seen: set[str] | None = None
) -> Any:
    """If value is a ComfyUI node link [node_id, slot_idx], return the target node dict."""
    if (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], str)
        and isinstance(value[1], int)
    ):
        node_id = value[0]
        if _seen is None:
            _seen = set()
        if node_id in _seen:
            return None
        _seen.add(node_id)
        return graph.get(node_id)
    return None


def _extract_text_from_node(node: dict[str, Any] | None) -> str | None:
    """Best-effort text extraction from a prompt/text node."""
    if not isinstance(node, dict):  
        return None
    inputs = node.get("inputs")
    if not isinstance(inputs, dict): 
        return None

    for key in ("text", "prompt", "string", "text_g", "text_l"):
        val = inputs.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def parse_comfyui_prompt_graph(raw_prompt: str | dict[str, Any]) -> dict[str, str]:
    """
    Parse a ComfyUI API 'prompt' JSON string or dict into normalized fields.
    Returns {} if it doesn't look like a valid ComfyUI prompt graph.
    """
    if isinstance(raw_prompt, str):
        try:
            graph = json.loads(raw_prompt)
        except json.JSONDecodeError:
            return {"ERROR-0":"invalid metadata"}
    elif isinstance(raw_prompt, dict):
        graph = raw_prompt
    else:
        return {"ERROR-1":"invalid metadata"}

    if not isinstance(graph, dict) or not graph:
        return {"ERROR-2":"invalid metadata"}

    # Verify nodes look like ComfyUI API entries
    nodes = {
        str(k): v
        for k, v in graph.items()
        if isinstance(v, dict) and "class_type" in v and isinstance(v.get("inputs"), dict)
    }
    if not nodes:
        return graph

    out: dict[str, str] = {"Version": "ComfyUI"}

    # Finding sampler nodes
    samplers = [
        node
        for node in nodes.values()
        if "sampler" in str(node.get("class_type", "")).lower()
    ]

    pos_texts: list[str] = []
    neg_texts: list[str] = []

    for sampler in samplers:
        s_inputs = sampler["inputs"] 

        # Pull scalar sampling params if present
        for out_key, candidates in (
            ("Steps", ("steps",)),
            ("CFG scale", ("cfg",)),
            ("Seed", ("seed", "noise_seed")),
            ("Sampler", ("sampler_name",)),
            ("Schedule type", ("scheduler",)),
        ):   
            if out_key not in out:
                for c in candidates:
                    if c in s_inputs and not isinstance(s_inputs[c], list):
                        out[out_key] = str(s_inputs[c])
                        break

        # Trace positive & negative conditioning links
        for sock_name, bucket in (("positive", pos_texts), ("negative", neg_texts)):
            target = _resolve_link(nodes, s_inputs.get(sock_name))
            txt = _extract_text_from_node(target)
            if txt and txt not in bucket:
                bucket.append(txt)

    # Fallback: scan text-bearing nodes if sampler conditioning wasn't directly linked
    if not pos_texts and not neg_texts:
        for node in nodes.values():
            cls_name = str(node.get("class_type", "")).lower()
            if "clip" in cls_name or "text" in cls_name or "prompt" in cls_name:
                txt = _extract_text_from_node(node)
                if txt and txt not in pos_texts:
                    pos_texts.append(txt)

    if pos_texts:
        out["Positive prompt"] = "\n---\n".join(pos_texts)
    if neg_texts:
        out["Negative prompt"] = "\n---\n".join(neg_texts)

    # Model & size best-effort lookup across nodes
    for node in nodes.values():
        cls_name = str(node.get("class_type", "")).lower()
        n_inputs = node["inputs"]

        if "Model" not in out:
            for m_key in ("ckpt_name", "unet_name", "model_name", "diffusion_name"):
                m_val = n_inputs.get(m_key)
                if isinstance(m_val, str) and m_val:
                    out["Model"] = m_val
                    break

        if "Size" not in out and ("width" in n_inputs and "height" in n_inputs):
            w, h = n_inputs["width"], n_inputs["height"]
            if not isinstance(w, list) and not isinstance(h, list):
                out["Size"] = f"{w}x{h}"

    return out 


# modded comfy



def _try_parse_json(val: Any) -> Any:
    if isinstance(val, str):
        s = val.strip()
        if s.startswith("{") or s.startswith("["):
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                return val
    return val


def _normalize_graph(raw_data: str | dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    data = _try_parse_json(raw_data)
    if not isinstance(data, dict):
        return {}, {}

    # Unwrap common containers (including stringified JSON values)
    for container_key in ("prompt", "workflow", "output"):
        if container_key in data:
            unwrapped = _try_parse_json(data[container_key])
            if isinstance(unwrapped, dict):
                # Prefer API 'prompt' structure if present
                if container_key == "prompt":
                    data = unwrapped
                    break
                if "nodes" in unwrapped and "class_type" not in str(data):
                    data = unwrapped

    # 1. Standard ComfyUI API format: {node_id: {"class_type": ..., "inputs": ...}}
    nodes_by_id: dict[str, dict[str, Any]] = {}
    for k, v in data.items():
        v = _try_parse_json(v)
        if isinstance(v, dict) and ("class_type" in v or ("inputs" in v and "type" in v)):
            node_copy = dict(v)
            node_copy.setdefault("class_type", node_copy.get("type", ""))
            if not isinstance(node_copy.get("inputs"), dict):
                node_copy["inputs"] = {}
            nodes_by_id[str(k)] = node_copy

    if nodes_by_id:
        return nodes_by_id, {"link_map": {}}

    # 2. Workflow format: 'nodes' as list or dict + optional 'links'
    raw_nodes = _try_parse_json(data.get("nodes"))
    raw_links = _try_parse_json(data.get("links"))

    link_map: dict[int, tuple[str, int]] = {}
    if isinstance(raw_links, list):
        for raw_link in raw_links:
            if isinstance(raw_link, list) and len(raw_link) >= 3:
                try:
                    link_map[int(raw_link[0])] = (str(raw_link[1]), int(raw_link[2]))
                except (ValueError, TypeError):
                    continue

    wf_items: list[tuple[str, dict[str, Any]]] = []
    if isinstance(raw_nodes, list):
        for idx, item in enumerate(raw_nodes):
            item = _try_parse_json(item)
            if isinstance(item, dict):
                wf_items.append((str(item.get("id", idx)), item))
    elif isinstance(raw_nodes, dict):
        for k, item in raw_nodes.items():
            item = _try_parse_json(item)
            if isinstance(item, dict):
                wf_items.append((str(item.get("id", k)), item))

    for node_id, wf_node in wf_items:
        node_type = wf_node.get("class_type") or wf_node.get("type") or ""
        inputs: dict[str, Any] = {}

        raw_inputs = wf_node.get("inputs")
        if isinstance(raw_inputs, dict):
            inputs.update(raw_inputs)
        elif isinstance(raw_inputs, list):
            for inp in raw_inputs:
                if isinstance(inp, dict) and "name" in inp:
                    link_id = inp.get("link")
                    if isinstance(link_id, int) and link_id in link_map:
                        src_id, src_slot = link_map[link_id]
                        inputs[inp["name"]] = [src_id, src_slot]

        nodes_by_id[node_id] = {
            "class_type": node_type,
            "inputs": inputs,
            "mode": wf_node.get("mode"),
            "widgets_values": wf_node.get("widgets_values"),
            "_raw": wf_node,
        }

    return nodes_by_id, {"link_map": link_map}
def is_node_bypassed(node: dict[str, Any]) -> bool:
    """
    In ComfyUI frontend/workflow JSON, mode == 4 means Bypassed (mode == 2 is Muted).
    API exports sometimes omit mode or include custom bypass flags.
    """
    mode = node.get("mode")
    if mode == 4:
        return True
    if bool(node.get("bypassed")) or bool(node.get("is_bypassed")):
        return True
    return False


def _node_summary_text(node_id: str, node: dict[str, Any]) -> str:
    """Build a readable text representation of any node, even if it has no prompt string."""
    extracted = _extract_node_text(node)
    if extracted:
        return extracted

    parts: list[str] = []
    node_type = str(node.get("class_type") or node.get("type") or "Unknown")
    parts.append(f"Node ID: {node_id}")
    parts.append(f"Type: {node_type}")

    if is_node_bypassed(node):
        parts.append("Status: Bypassed")

    inputs = node.get("inputs")
    if isinstance(inputs, dict) and inputs:
        # Show non-link scalar inputs and link summaries
        scalars: list[str] = []
        links: list[str] = []
        for k, v in inputs.items():
            if isinstance(v, list) and len(v) >= 1:
                links.append(f"{k} <- [{v[0]}]")
            elif not isinstance(v, dict):
                scalars.append(f"{k}={v!r}")
        if scalars:
            parts.append("Inputs: " + ", ".join(scalars))
        if links:
            parts.append("Links: " + ", ".join(links))

    widgets_named = node.get("widgets_values_named")
    if isinstance(widgets_named, dict) and widgets_named:
        w_items = [f"{k}={v!r}" for k, v in widgets_named.items()]
        parts.append("Named Widgets: " + ", ".join(w_items))
    else:
        widgets = node.get("widgets_values")
        if isinstance(widgets, list) and widgets:
            parts.append("Widgets: " + ", ".join(repr(w) for w in widgets))

    return "\n".join(parts)


def _format_all_node_label(node_id: str, node: dict[str, Any], detail_text: str) -> str:
    node_type = str(node.get("class_type") or node.get("type") or "Unknown")
    meta = node.get("_meta")
    title = meta.get("title", "") if isinstance(meta, dict) else ""
    if not title and isinstance(node.get("_raw"), dict):
        title = str(node["_raw"].get("title") or "")

    header = f"{node_type} ({title})" if title and title != node_type else node_type
    bypass_tag = " [BYPASSED]" if is_node_bypassed(node) else ""
    preview = " ".join(detail_text.split())
    if len(preview) > 65:
        preview = preview[:62].rstrip() + "..."
    return f"{header}{bypass_tag} — {preview}"


def find_ksampler_nodes(
    nodes_by_id: dict[str, dict[str, Any]],
) -> tuple[list[tuple[str, dict[str, Any]]], list[tuple[str, str, str]]]:
 
    KSampler_Nodes: list[tuple[str, dict[str, Any]]] = []
    fallback_all_nodes: list[tuple[str, str, str]] = []

    for node_id, node in nodes_by_id.items():
        if not isinstance(node, dict):
            continue

        node_type = node.get("class_type") or node.get("type") or ""
        if node_type == "KSampler" and not is_node_bypassed(node):
            KSampler_Nodes.append((node_id, node))

        detail_text = _node_summary_text(node_id, node)
        label = _format_all_node_label(node_id, node, detail_text)
        fallback_all_nodes.append((node_id, label, detail_text))

    return KSampler_Nodes, fallback_all_nodes

def _extract_node_text(node: dict[str, Any]) -> str | None:
 
    inputs = node.get("inputs")
    if isinstance(inputs, dict): 
        for key in TEXT_KEYS:
            val = inputs.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()

    # Sometimes text is stored in widgets_values on workflow-converted nodes
    widgets = node.get("widgets_values")
    if isinstance(widgets, list):
        for item in widgets:
            if isinstance(item, str) and item.strip():
                return item.strip()

    return None


def _iter_upstream_links(node: dict[str, Any]) -> list[str]:
    """Return list of upstream node IDs referenced in node['inputs']."""
    upstream_ids: list[str] = []
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        return upstream_ids

    for val in inputs.values():
        if (
            isinstance(val, list)
            and len(val) >= 1
            and isinstance(val[0], (str, int))
        ):
            upstream_ids.append(str(val[0]))
    return upstream_ids


def follow_node_trail(
    nodes_by_id: dict[str, dict[str, Any]],
    start_node_id: str,
    max_depth: int,
    *,
    _depth: int = 0,
    _visited: set[str] | None = None,
) -> str | None:
    """
    Walk upstream from `start_node_id` up to `max_depth` hops to find a prompt string.
    Returns the first non-empty text found, or None.
    """
    if max_depth < 0 or _depth > max_depth:
        return None

    if _visited is None:
        _visited = set()

    if start_node_id in _visited:
        return None
    _visited.add(start_node_id)

    node = nodes_by_id.get(start_node_id)
    if not isinstance(node, dict) or is_node_bypassed(node):
        return None

    text = _extract_node_text(node)
    if text:
        return text

    if _depth == max_depth:
        return None

    for next_id in _iter_upstream_links(node):
        found = follow_node_trail(
            nodes_by_id,
            next_id,
            max_depth,
            _depth=_depth + 1,
            _visited=_visited,
        )
        if found:
            return found

    return None


def extract_prompts_from_ksamplers(
    raw_metadata: str | dict[str, Any],
    max_depth: int = 7,
) -> tuple[dict[str, str], list[tuple]]:
    """
    1. Find active 'KSampler' nodes (ignoring bypassed ones).
    2. For each candidate, follow 'positive' up to `max_depth`.
    3. If found, save positive and follow 'negative' up to `max_depth`.
    4. If nothing found on positive, move to the next KSampler candidate.
    """
    nodes_by_id, _ = _normalize_graph(raw_metadata)
    fallback_candidates = []
    if not nodes_by_id:
        return {}, fallback_candidates

    KSampler_Nodes, fallback_candidates = find_ksampler_nodes(nodes_by_id)

    for sampler_id, sampler_node in KSampler_Nodes:
        inputs = sampler_node.get("inputs")
        if not isinstance(inputs, dict):
            continue

        pos_link = inputs.get("positive")
        if not (isinstance(pos_link, list) and len(pos_link) >= 1):
            continue 

        pos_text = follow_node_trail(nodes_by_id, str(pos_link[0]), max_depth=max_depth)

        if not pos_text: 
            continue
 
        result: dict[str, str] = {
            "Positive prompt": pos_text,
            "Sampler node ID": sampler_id,
            "Version": "ComfyUI",
        }

        neg_link = inputs.get("negative")
        if isinstance(neg_link, list) and len(neg_link) >= 1:
            neg_text = follow_node_trail(nodes_by_id, str(neg_link[0]), max_depth=max_depth)
            if neg_text:
                result["Negative prompt"] = neg_text

        for other_input_key in ["sampler_name", "steps", "cfg", "seed"]:
            other_input = inputs.get(other_input_key)
            if other_input:
                result[other_input_key.title().replace('_',' ')] = str(other_input) if not isinstance(other_input, list) else f"node ID{other_input}"
   



        return result,fallback_candidates

    return {},fallback_candidates