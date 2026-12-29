#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Surgical multi-round SVG DOM patcher with scope guard, editable-text check, and 300-DPI preview."""
from __future__ import annotations

import copy
import difflib
import enum
import hashlib
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

try:
    import cairosvg  # type: ignore[import-not-found]
except ImportError:
    cairosvg = None

try:
    import fitz  # type: ignore[import-not-found]
except ImportError:
    fitz = None

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]

from .pixel_compositor import ColorScience


SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)


class SvgOpKind(str, enum.Enum):
    REPLACE_TEXT = "replace_text"
    SET_ATTR = "set_attr"
    REPLACE_STYLE = "replace_style"
    REPLACE_NODE = "replace_node"


ALLOWED_SVG_ATTRS = frozenset(
    {
        "fill",
        "stroke",
        "stroke-width",
        "stroke-dasharray",
        "stroke-linecap",
        "stroke-linejoin",
        "opacity",
        "fill-opacity",
        "stroke-opacity",
        "rx",
        "ry",
        "r",
        "cx",
        "cy",
        "x",
        "y",
        "width",
        "height",
        "transform",
        "font-size",
        "font-weight",
        "font-family",
        "text-anchor",
        "visibility",
        "class",
        "d",
        "points",
    }
)
FORBIDDEN_ROOT_ATTRS = frozenset({"viewBox", "width", "height", "preserveAspectRatio"})


@dataclass
class SvgPatchOutcome:
    """Structured audit of surgical SVG patching, untouched-node provenance, and 300-DPI preview."""

    status: str  # success | refused_out_of_scope | error
    parent_svg_path: str
    output_svg_path: str
    parent_sha256_before: str
    parent_sha256_after: str
    parent_preserved_exact: bool
    output_sha256: str
    canvas_dimensions_preserved: bool
    editable_text_count_before: int
    editable_text_count_after: int
    editable_text_preserved: bool
    base_version: str = "v1"
    delivered_version: str = "v2"
    parent_archive_file: str = ""
    untouched_nodes_count: int = 0
    untouched_nodes_sha256_before: str = ""
    untouched_nodes_sha256_after: str = ""
    untouched_nodes_bit_exact: bool = True
    unexpected_mutations: int = 0
    deleted_nodes: int = 0
    node_preservation_ratio: float = 1.0
    byte_preservation_ratio: float = 1.0
    serialization_mode: str = "span_preserving_utf8"
    protected_ids_verified_intact: list[str] = field(default_factory=list)
    protected_bboxes: list[list[int]] = field(default_factory=list)
    protected_bboxes_by_id: dict[str, list[int]] = field(default_factory=dict)
    protected_text_excerpts: dict[str, list[str]] = field(default_factory=dict)
    confirmed_prior_edits_inherited: list[str] = field(default_factory=list)
    applied_ops: list[dict[str, Any]] = field(default_factory=list)
    refused_ops: list[dict[str, Any]] = field(default_factory=list)
    modified_ids: list[str] = field(default_factory=list)
    protected_ids: list[str] = field(default_factory=list)
    preview_png_path: str = ""
    preview_backend: str = ""
    preview_size: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def derive_delivered_version(base_version: str) -> str:
    """Computes next sequential version tag (e.g. v2 -> v3)."""
    cleaned = (base_version or "v1").strip()
    m = re.match(r"^(v)(\d+)$", cleaned, re.IGNORECASE)
    if m:
        return f"{m.group(1)}{int(m.group(2)) + 1}"
    return f"{cleaned}_next"


class VectorSurgeon:
    """Applies scope-guarded surgical edits to an SVG DOM without altering protected nodes."""

    @staticmethod
    def _sha256(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    @staticmethod
    def _local_tag(elem: ET.Element) -> str:
        tag = elem.tag
        return tag.split("}", 1)[1] if "}" in tag else tag

    @staticmethod
    def _build_parent_map(root: ET.Element) -> dict[ET.Element, ET.Element]:
        return {child: parent for parent in root.iter() for child in parent}

    @classmethod
    def _is_node_protected(
        cls,
        elem: ET.Element,
        parent_map: dict[ET.Element, ET.Element],
        protected_ids: set[str],
    ) -> str | None:
        cur: ET.Element | None = elem
        while cur is not None:
            nid = cur.attrib.get("id") or cur.attrib.get("data-id") or ""
            if nid and nid in protected_ids:
                return nid
            cur = parent_map.get(cur)
        return None

    SHAPE_PAINT_ATTRS = frozenset({"fill", "stroke", "stroke-width", "fill-opacity", "stroke-opacity", "rx", "ry"})
    SHAPE_PRIMITIVE_TAGS = frozenset({"rect", "circle", "ellipse", "polygon", "polyline", "path", "line"})

    @classmethod
    def _find_targets(cls, root: ET.Element, op: dict[str, Any]) -> list[ET.Element]:
        # Strict priority: target_id -> target -> node_id -> id (so edit record id="E1" never shadows target)
        target_id = op.get("target_id") or op.get("target") or op.get("node_id") or op.get("id")
        if isinstance(target_id, str) and target_id.strip():
            tid = target_id.strip().lstrip("#")
            hits = [el for el in root.iter() if el.attrib.get("id") == tid or el.attrib.get("data-id") == tid]
            if hits:
                return hits
        match_text = op.get("match_text") or op.get("old_text") or op.get("from")
        if isinstance(match_text, str) and match_text.strip():
            needle = match_text.strip()
            hits = []
            for el in root.iter():
                if cls._local_tag(el) in {"text", "tspan"} and needle in (el.text or ""):
                    hits.append(el)
            return hits
        return []

    @classmethod
    def _apply_attr_to_element(cls, elem: ET.Element, attr_key: str, attr_val: str) -> None:
        elem.attrib[attr_key] = attr_val
        if "style" in elem.attrib:
            st = cls._parse_style_dict(elem.attrib["style"])
            if attr_key in st:
                st[attr_key] = attr_val
                elem.attrib["style"] = cls._serialize_style_dict(st)

    @classmethod
    def _replace_text_on_target(
        cls,
        target: ET.Element,
        new_text: str,
        from_text: str | None,
        parent_map: dict[ET.Element, ET.Element],
        prot_set: set[str],
    ) -> list[tuple[str, str]]:
        """Updates text directly on <text>/<tspan> or on matching descendant text nodes inside a <g> group."""
        tag = cls._local_tag(target)
        candidates: list[ET.Element] = []
        if tag in {"text", "tspan"}:
            # Prefer child <tspan> if parent <text> delegates its text to <tspan> children
            tspans = [ch for ch in target.iter() if ch is not target and cls._local_tag(ch) == "tspan" and (ch.text or "").strip()]
            candidates = tspans if (tspans and not (target.text or "").strip()) else [target]
        else:
            # Container such as <g>: search non-protected descendant <text>/<tspan> elements
            for el in target.iter():
                if el is target:
                    continue
                if cls._local_tag(el) not in {"text", "tspan"}:
                    continue
                if cls._is_node_protected(el, parent_map, prot_set) is not None:
                    continue
                if cls._local_tag(el) == "text" and not (el.text or "").strip() and any(cls._local_tag(c) == "tspan" for c in el):
                    continue
                candidates.append(el)

        if not candidates:
            return []

        changes: list[tuple[str, str]] = []
        if from_text:
            matched = [el for el in candidates if from_text in (el.text or "")]
            if not matched:
                matched = [el for el in candidates if from_text.strip() in (el.text or "").strip()]
            for el in matched:
                old_val = el.text or ""
                updated = old_val.replace(from_text, new_text) if from_text in old_val else new_text
                el.text = updated
                changes.append((old_val, updated))
        else:
            chosen = next((el for el in candidates if (el.text or "").strip()), candidates[0])
            old_val = chosen.text or ""
            chosen.text = new_text
            changes.append((old_val, new_text))
        return changes

    @staticmethod
    def _parse_style_dict(style_str: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for part in style_str.split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                k, v = k.strip(), v.strip()
                if k:
                    out[k] = v
        return out

    @staticmethod
    def _serialize_style_dict(style_map: dict[str, str]) -> str:
        return ";".join(f"{k}:{v}" for k, v in style_map.items())

    @classmethod
    def _load_prior_protected_ids(cls, prior_audit_paths: list[Path]) -> set[str]:
        ids: set[str] = set()
        for ap in prior_audit_paths:
            if not ap.is_file():
                continue
            try:
                data = json.loads(ap.read_text(encoding="utf-8"))
            except Exception:
                continue
            for nid in data.get("modified_ids") or []:
                if isinstance(nid, str) and nid.strip():
                    ids.add(nid.strip())
            for nid in data.get("protected_ids") or []:
                if isinstance(nid, str) and nid.strip():
                    ids.add(nid.strip())
        return ids

    @staticmethod
    def _canonical_node_snapshot(root: ET.Element) -> dict[int, str]:
        return {
            id(el): ET.tostring(el, encoding="unicode", short_empty_elements=True)
            for el in root.iter()
            if el is not root
        }

    @classmethod
    def _collect_protected_xml_map(cls, root: ET.Element, prot_set: set[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for el in root.iter():
            nid = el.attrib.get("id") or el.attrib.get("data-id") or ""
            if nid and nid in prot_set and nid not in out:
                out[nid] = ET.tostring(el, encoding="unicode", short_empty_elements=True)
        return out

    # -----------------------------------------------------------------------
    # Span-preserving raw-UTF8 surgical editor (byte_preservation_ratio >= 0.985)
    # -----------------------------------------------------------------------

    @staticmethod
    def _find_raw_element_span(xml_text: str, elem_id: str) -> tuple[int, int, str] | None:
        """Finds exact (start, end, tag_name) byte span for element matching id or data-id."""
        escaped_id = re.escape(elem_id)
        open_pat = re.compile(
            rf"<([A-Za-z_][\w:.\-]*)\b[^>]*?\b(?:id|data-id)\s*=\s*(['\"]){escaped_id}\2[^>]*?(/)?>",
            re.DOTALL,
        )
        m = open_pat.search(xml_text)
        if not m:
            return None
        tag_name = m.group(1)
        start = m.start()
        if m.group(3) == "/":
            return (start, m.end(), tag_name)

        # Scan balanced open/close tags for container elements like <g>...</g>
        pos = m.end()
        depth = 1
        tag_esc = re.escape(tag_name)
        tok_pat = re.compile(rf"<(/)?{tag_esc}\b[^>]*?(/)?>", re.DOTALL)
        while depth > 0:
            tm = tok_pat.search(xml_text, pos)
            if not tm:
                return None
            if tm.group(1) == "/":
                depth -= 1
            elif tm.group(2) != "/":
                depth += 1
            pos = tm.end()
        return (start, pos, tag_name)

    @classmethod
    def _patch_open_tag_attr(cls, tag_str: str, attr_key: str, attr_val: str) -> str:
        """Replaces or inserts a single XML attribute inside an opening tag preserving surrounding bytes."""
        esc_val = xml_escape(attr_val, {'"': "&quot;"})
        ak_esc = re.escape(attr_key)
        attr_pat = re.compile(rf"(\b{ak_esc}\s*=\s*)(['\"])([^'\"]*)\2")

        updated = tag_str
        if attr_pat.search(updated):
            updated = attr_pat.sub(lambda m: f"{m.group(1)}{m.group(2)}{esc_val}{m.group(2)}", updated, count=1)
        else:
            # Check if attribute already exists inside style="..." before inserting standalone attribute
            style_pat = re.compile(r"(\bstyle\s*=\s*)(['\"])([^'\"]*)\2")
            sm = style_pat.search(updated)
            inserted_in_style = False
            if sm:
                st_map = cls._parse_style_dict(sm.group(3))
                if attr_key in st_map:
                    st_map[attr_key] = attr_val
                    new_st = cls._serialize_style_dict(st_map)
                    updated = updated[: sm.start()] + f"{sm.group(1)}{sm.group(2)}{new_st}{sm.group(2)}" + updated[sm.end() :]
                    inserted_in_style = True
            if not inserted_in_style:
                if updated.endswith("/>"):
                    updated = updated[:-2] + f' {attr_key}="{esc_val}"/>'
                elif updated.endswith(">"):
                    updated = updated[:-1] + f' {attr_key}="{esc_val}">'
        # Also sync inline style="..." if both standalone attr and style contained attr_key
        style_pat2 = re.compile(r"(\bstyle\s*=\s*)(['\"])([^'\"]*)\2")
        sm2 = style_pat2.search(updated)
        if sm2:
            st_map2 = cls._parse_style_dict(sm2.group(3))
            if attr_key in st_map2 and st_map2[attr_key] != attr_val:
                st_map2[attr_key] = attr_val
                new_st2 = cls._serialize_style_dict(st_map2)
                updated = updated[: sm2.start()] + f"{sm2.group(1)}{sm2.group(2)}{new_st2}{sm2.group(2)}" + updated[sm2.end() :]
        return updated

    @classmethod
    def _apply_span_preserving_edits(
        cls,
        raw_xml: str,
        span_records: list[dict[str, Any]],
        expected_root: ET.Element,
    ) -> tuple[str, bool]:
        """Applies surgical edits directly to raw UTF-8 SVG text, verified via exact ET round-trip parity."""
        if not span_records:
            return raw_xml, True
        if any(rec.get("kind") == SvgOpKind.REPLACE_NODE.value for rec in span_records):
            return "", False

        cur = raw_xml
        shape_tag_pat = re.compile(r"<(?:rect|circle|ellipse|polygon|polyline|path|line)\b[^>]*?>", re.DOTALL)
        text_node_pat = re.compile(r"(<(?:text|tspan)\b[^>]*>)([^<]*)(</(?:text|tspan)>)", re.DOTALL)

        for rec in span_records:
            kind = rec["kind"]
            tid = rec.get("target_id", "")
            span = cls._find_raw_element_span(cur, tid) if tid else None
            if span is None:
                return "", False
            s0, s1, tag_name = span
            chunk = cur[s0:s1]

            if kind == SvgOpKind.REPLACE_TEXT.value:
                old_txt = rec["old_text"]
                new_txt = rec["new_text"]
                esc_new = xml_escape(new_txt)
                replaced_any = False

                def _sub_text(m: re.Match[str]) -> str:
                    nonlocal replaced_any
                    inner = m.group(2)
                    if inner == old_txt or inner == xml_escape(old_txt):
                        replaced_any = True
                        return m.group(1) + esc_new + m.group(3)
                    return m.group(0)

                new_chunk = text_node_pat.sub(_sub_text, chunk)
                if not replaced_any:
                    return "", False
                cur = cur[:s0] + new_chunk + cur[s1:]

            elif kind == SvgOpKind.SET_ATTR.value:
                attrs = rec["attrs"]
                is_group = tag_name.split(":")[-1] == "g"
                if is_group:
                    # Apply shape paint attrs to matching descendant shape tags inside <g>
                    new_chunk = chunk
                    for ak, av in attrs.items():
                        sv = str(av)
                        if ak in cls.SHAPE_PAINT_ATTRS:
                            shape_matches = list(shape_tag_pat.finditer(new_chunk))
                            if shape_matches:
                                overriding = [
                                    sm for sm in shape_matches
                                    if re.search(rf"\b{re.escape(ak)}\s*[:=]", sm.group(0))
                                ]
                                targets_m = overriding if overriding else shape_matches
                                # Apply right-to-left so offsets stay exact
                                for sm in reversed(targets_m):
                                    patched_tag = cls._patch_open_tag_attr(sm.group(0), ak, sv)
                                    new_chunk = new_chunk[: sm.start()] + patched_tag + new_chunk[sm.end() :]
                            else:
                                open_end = new_chunk.find(">") + 1
                                new_chunk = cls._patch_open_tag_attr(new_chunk[:open_end], ak, sv) + new_chunk[open_end:]
                        else:
                            open_end = new_chunk.find(">") + 1
                            new_chunk = cls._patch_open_tag_attr(new_chunk[:open_end], ak, sv) + new_chunk[open_end:]
                    cur = cur[:s0] + new_chunk + cur[s1:]
                else:
                    open_end = chunk.find(">") + 1
                    open_tag = chunk[:open_end]
                    for ak, av in attrs.items():
                        open_tag = cls._patch_open_tag_attr(open_tag, ak, str(av))
                    cur = cur[:s0] + open_tag + chunk[open_end:] + cur[s1:]

            elif kind == SvgOpKind.REPLACE_STYLE.value:
                updates = rec["style"]
                open_end = chunk.find(">") + 1
                open_tag = chunk[:open_end]
                style_pat = re.compile(r"(\bstyle\s*=\s*)(['\"])([^'\"]*)\2")
                sm = style_pat.search(open_tag)
                if sm:
                    st_map = cls._parse_style_dict(sm.group(3))
                    for sk, sv in updates.items():
                        st_map[str(sk).strip()] = str(sv).strip()
                    new_st = cls._serialize_style_dict(st_map)
                    open_tag = open_tag[: sm.start()] + f"{sm.group(1)}{sm.group(2)}{new_st}{sm.group(2)}" + open_tag[sm.end() :]
                else:
                    new_st = cls._serialize_style_dict({str(k).strip(): str(v).strip() for k, v in updates.items()})
                    open_tag = cls._patch_open_tag_attr(open_tag, "style", new_st)
                cur = cur[:s0] + open_tag + chunk[open_end:] + cur[s1:]

        # Mandatory round-trip ET parity check against authoritative DOM tree
        try:
            reparsed = ET.fromstring(cur)
        except ET.ParseError:
            return "", False
        canon_expected = ET.tostring(expected_root, encoding="unicode", short_empty_elements=True)
        canon_patched = ET.tostring(reparsed, encoding="unicode", short_empty_elements=True)
        if canon_patched != canon_expected:
            return "", False
        return cur, True

    # -----------------------------------------------------------------------
    # Real scaled SVG protected-element bounding boxes & text excerpts
    # -----------------------------------------------------------------------

    @staticmethod
    def _parse_svg_viewbox(root: ET.Element) -> tuple[float, float, float, float]:
        vb = (root.attrib.get("viewBox") or "").replace(",", " ").split()
        if len(vb) == 4:
            try:
                return (float(vb[0]), float(vb[1]), max(1.0, float(vb[2])), max(1.0, float(vb[3])))
            except ValueError:
                pass

        def _num(s: str | None, default: float) -> float:
            m = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", s or "")
            return max(1.0, float(m.group(1))) if m else default

        return (0.0, 0.0, _num(root.attrib.get("width"), 900.0), _num(root.attrib.get("height"), 600.0))

    @staticmethod
    def _parse_translate(transform_str: str) -> tuple[float, float]:
        tx, ty = 0.0, 0.0
        for m in re.finditer(r"translate\s*\(\s*([\-0-9.]+)(?:[\s,]+([\-0-9.]+))?\s*\)", transform_str or ""):
            tx += float(m.group(1))
            ty += float(m.group(2)) if m.group(2) is not None else 0.0
        return (tx, ty)

    @classmethod
    def extract_protected_geometry(
        cls,
        root: ET.Element,
        protected_ids: list[str] | set[str],
        render_size: tuple[int, int] | None = None,
    ) -> tuple[list[list[int]], dict[str, list[int]], dict[str, list[str]]]:
        """Extracts real viewBox-to-pixel scaled bounding boxes and text excerpts for protected SVG IDs."""
        vb_x, vb_y, vb_w, vb_h = cls._parse_svg_viewbox(root)
        rw = int(render_size[0]) if (render_size and render_size[0] > 0) else int(round(vb_w))
        rh = int(render_size[1]) if (render_size and render_size[1] > 0) else int(round(vb_h))
        sx = rw / max(1e-6, vb_w)
        sy = rh / max(1e-6, vb_h)

        parent_map = cls._build_parent_map(root)

        def _cum_translate(el: ET.Element) -> tuple[float, float]:
            tx, ty = 0.0, 0.0
            cur: ET.Element | None = el
            while cur is not None:
                dx, dy = cls._parse_translate(cur.attrib.get("transform", ""))
                tx += dx
                ty += dy
                cur = parent_map.get(cur)
            return (tx, ty)

        def _fnum(el: ET.Element, key: str, default: float = 0.0) -> float:
            m = re.match(r"\s*([\-0-9.]+)", el.attrib.get(key, ""))
            return float(m.group(1)) if m else default

        boxes_list: list[list[int]] = []
        boxes_by_id: dict[str, list[int]] = {}
        texts_by_id: dict[str, list[str]] = {}

        for pid in sorted({p.strip() for p in protected_ids if p and p.strip()}):
            node = next((el for el in root.iter() if el.attrib.get("id") == pid or el.attrib.get("data-id") == pid), None)
            if node is None:
                continue
            xs: list[float] = []
            ys: list[float] = []
            excerpts: list[str] = []

            for el in node.iter():
                tag = cls._local_tag(el)
                tx, ty = _cum_translate(el)
                if tag == "rect":
                    x, y = _fnum(el, "x") + tx, _fnum(el, "y") + ty
                    w, h = _fnum(el, "width"), _fnum(el, "height")
                    if w > 0 and h > 0:
                        xs.extend([x, x + w])
                        ys.extend([y, y + h])
                elif tag == "circle":
                    cx, cy, r = _fnum(el, "cx") + tx, _fnum(el, "cy") + ty, _fnum(el, "r")
                    if r > 0:
                        xs.extend([cx - r, cx + r])
                        ys.extend([cy - r, cy + r])
                elif tag == "ellipse":
                    cx, cy = _fnum(el, "cx") + tx, _fnum(el, "cy") + ty
                    rx, ry = _fnum(el, "rx"), _fnum(el, "ry")
                    if rx > 0 and ry > 0:
                        xs.extend([cx - rx, cx + rx])
                        ys.extend([cy - ry, cy + ry])
                elif tag == "line":
                    xs.extend([_fnum(el, "x1") + tx, _fnum(el, "x2") + tx])
                    ys.extend([_fnum(el, "y1") + ty, _fnum(el, "y2") + ty])
                elif tag in {"polygon", "polyline"}:
                    nums = [float(v) for v in re.findall(r"[\-0-9.]+", el.attrib.get("points", ""))]
                    for i in range(0, len(nums) - 1, 2):
                        xs.append(nums[i] + tx)
                        ys.append(nums[i + 1] + ty)
                elif tag == "path":
                    d_str = el.attrib.get("d", "")
                    nums = [float(v) for v in re.findall(r"[\-0-9]+(?:\.[0-9]+)?", d_str)]
                    if len(nums) >= 2:
                        # Capture coordinate pairs for absolute path commands
                        for i in range(0, len(nums) - 1, 2):
                            px_v, py_v = nums[i] + tx, nums[i + 1] + ty
                            if vb_x - vb_w <= px_v <= vb_x + 2 * vb_w and vb_y - vb_h <= py_v <= vb_y + 2 * vb_h:
                                xs.append(px_v)
                                ys.append(py_v)
                elif tag in {"text", "tspan"}:
                    txt_val = (el.text or "").strip()
                    if txt_val and txt_val not in excerpts:
                        excerpts.append(txt_val)
                    if tag == "text" and ("x" in el.attrib or "y" in el.attrib):
                        x, y = _fnum(el, "x") + tx, _fnum(el, "y") + ty
                        fs = _fnum(el, "font-size", 14.0)
                        full_t = "".join(el.itertext()).strip()
                        est_w = max(fs, len(full_t) * fs * 0.58)
                        xs.extend([x, x + est_w])
                        ys.extend([y - fs, y + fs * 0.25])

            if excerpts:
                texts_by_id[pid] = excerpts[:8]
            if xs and ys:
                px0 = max(0, min(rw, int(round((min(xs) - vb_x) * sx))))
                py0 = max(0, min(rh, int(round((min(ys) - vb_y) * sy))))
                px1 = max(0, min(rw, int(round((max(xs) - vb_x) * sx))))
                py1 = max(0, min(rh, int(round((max(ys) - vb_y) * sy))))
                if px1 > px0 + 2 and py1 > py0 + 2:
                    box = [px0, py0, px1, py1]
                    boxes_list.append(box)
                    boxes_by_id[pid] = box

        return boxes_list, boxes_by_id, texts_by_id

    @classmethod
    def patch_svg(
        cls,
        base_svg: Path,
        ops: list[dict[str, Any]],
        out_svg: Path,
        protected_ids: list[str] | None = None,
        prior_audit_paths: list[Path] | None = None,
        preview_png: Path | None = None,
        audit_out: Path | None = None,
        base_version: str = "v1",
        confirmed_prior_edits: list[str] | None = None,
        archive_parent: bool = True,
    ) -> SvgPatchOutcome:
        if not base_svg.is_file():
            raise FileNotFoundError(f"Base SVG missing: {base_svg}")
        if out_svg.resolve() == base_svg.resolve():
            raise ValueError("Refusing in-place SVG overwrite; out_svg must differ from parent base_svg.")

        parent_raw_bytes = base_svg.read_bytes()
        parent_sha_before = hashlib.sha256(parent_raw_bytes).hexdigest()
        raw_xml = parent_raw_bytes.decode("utf-8")
        root = ET.fromstring(raw_xml)
        root_canvas_before = (
            root.attrib.get("width", ""),
            root.attrib.get("height", ""),
            root.attrib.get("viewBox", ""),
        )
        text_before = sum(1 for el in root.iter() if cls._local_tag(el) == "text")
        total_nodes_before = sum(1 for el in root.iter() if el is not root)

        prot_set = {p.strip() for p in (protected_ids or []) if p and p.strip()}
        prot_set |= cls._load_prior_protected_ids(prior_audit_paths or [])

        # Snapshot canonical XML of every non-root element & protected node BEFORE mutation
        before_snap = cls._canonical_node_snapshot(root)
        before_prot_xml = cls._collect_protected_xml_map(root, prot_set)
        ordered_before_ids = [id(el) for el in root.iter() if el is not root]

        applied: list[dict[str, Any]] = []
        refused: list[dict[str, Any]] = []
        span_records: list[dict[str, Any]] = []
        modified_ids: list[str] = []
        targeted_obj_ids: set[int] = set()
        parent_map = cls._build_parent_map(root)

        def _mark_targeted(elem: ET.Element) -> None:
            for sub in elem.iter():
                targeted_obj_ids.add(id(sub))
            cur = parent_map.get(elem)
            while cur is not None:
                targeted_obj_ids.add(id(cur))
                cur = parent_map.get(cur)

        allowed_names = {k.value for k in SvgOpKind}

        for idx, op in enumerate(ops):
            if not isinstance(op, dict):
                refused.append({"index": idx, "edit_id": f"E{idx+1}", "reason": "malformed_op_not_dict"})
                continue
            edit_id = str(op.get("id") or f"E{idx+1}")
            kind = str(op.get("op") or op.get("action") or op.get("type") or "").strip().lower()
            if kind not in allowed_names:
                refused.append({"index": idx, "edit_id": edit_id, "op": kind, "target": str(op.get("target_id") or op.get("target") or ""), "reason": "out_of_scope_operation_forbidden"})
                continue

            targets = cls._find_targets(root, op)
            if not targets:
                refused.append({"index": idx, "edit_id": edit_id, "op": kind, "target": str(op.get("target_id") or op.get("target") or ""), "reason": "target_node_not_found"})
                continue

            for target in targets:
                if target is root:
                    refused.append({"index": idx, "edit_id": edit_id, "op": kind, "reason": "root_svg_canvas_immutable"})
                    continue
                locked_by = cls._is_node_protected(target, parent_map, prot_set)
                if locked_by is not None:
                    refused.append({"index": idx, "edit_id": edit_id, "op": kind, "target": locked_by, "reason": "protected_or_prior_locked_node"})
                    continue

                nid = target.attrib.get("id") or target.attrib.get("data-id") or f"anon_{idx}"

                if kind == SvgOpKind.REPLACE_TEXT.value:
                    if "text" in op:
                        new_text = str(op["text"])
                    elif "new_text" in op:
                        new_text = str(op["new_text"])
                    elif "to" in op:
                        new_text = str(op["to"])
                    else:
                        new_text = str(op.get("value", ""))
                    from_raw = op.get("from") or op.get("old_text") or op.get("match_text")
                    from_text = str(from_raw) if isinstance(from_raw, str) and from_raw else None
                    replaced = cls._replace_text_on_target(target, new_text, from_text, parent_map, prot_set)
                    if not replaced:
                        refused.append({"index": idx, "edit_id": edit_id, "op": kind, "target": nid, "reason": "no_matching_text_node_in_target"})
                        continue
                    _mark_targeted(target)
                    for old_s, new_s in replaced:
                        span_records.append({"kind": kind, "target_id": nid, "old_text": old_s, "new_text": new_s})
                    applied.append({
                        "index": idx,
                        "edit_id": edit_id,
                        "op": kind,
                        "id": nid,
                        "target": nid,
                        "before": replaced[0][0],
                        "after": replaced[0][1],
                        "old": replaced[0][0],
                        "new": replaced[0][1],
                        "count": len(replaced),
                    })
                    if nid not in modified_ids:
                        modified_ids.append(nid)

                elif kind == SvgOpKind.SET_ATTR.value:
                    attrs = op.get("attrs") if isinstance(op.get("attrs"), dict) else {}
                    if not attrs:
                        attr_name = op.get("attr") or op.get("attribute")
                        if isinstance(attr_name, str) and attr_name.strip():
                            attr_val = op["value"] if "value" in op else op.get("to", "")
                            attrs = {attr_name.strip(): attr_val}
                    if not attrs:
                        refused.append({"index": idx, "edit_id": edit_id, "op": kind, "target": nid, "reason": "empty_attr_spec"})
                        continue
                    bad_attrs = [a for a in attrs if a not in ALLOWED_SVG_ATTRS or a in FORBIDDEN_ROOT_ATTRS]
                    if bad_attrs:
                        refused.append({"index": idx, "edit_id": edit_id, "op": kind, "target": nid, "reason": f"disallowed_attr:{','.join(bad_attrs)}"})
                        continue
                    is_group = cls._local_tag(target) == "g"
                    desc_shapes = [
                        el for el in target.iter()
                        if el is not target
                        and cls._local_tag(el) in cls.SHAPE_PRIMITIVE_TAGS
                        and cls._is_node_protected(el, parent_map, prot_set) is None
                    ] if is_group else []
                    before_attrs: dict[str, str] = {}
                    for ak, av in attrs.items():
                        sv = str(av)
                        if is_group and ak in cls.SHAPE_PAINT_ATTRS and desc_shapes:
                            overriding = [
                                el for el in desc_shapes
                                if ak in el.attrib or ak in cls._parse_style_dict(el.attrib.get("style", ""))
                            ]
                            shape_targets = overriding if overriding else desc_shapes
                            first_st = cls._parse_style_dict(shape_targets[0].attrib.get("style", ""))
                            before_attrs[ak] = shape_targets[0].attrib.get(ak) or first_st.get(ak) or ""
                            for sh in shape_targets:
                                cls._apply_attr_to_element(sh, ak, sv)
                        else:
                            cur_st = cls._parse_style_dict(target.attrib.get("style", ""))
                            before_attrs[ak] = target.attrib.get(ak) or cur_st.get(ak) or ""
                            cls._apply_attr_to_element(target, ak, sv)
                    _mark_targeted(target)
                    span_records.append({"kind": kind, "target_id": nid, "attrs": {k: str(v) for k, v in attrs.items()}})
                    applied.append({
                        "index": idx,
                        "edit_id": edit_id,
                        "op": kind,
                        "id": nid,
                        "target": nid,
                        "before": before_attrs,
                        "after": {k: str(v) for k, v in attrs.items()},
                        "attrs": dict(attrs),
                    })
                    if nid not in modified_ids:
                        modified_ids.append(nid)

                elif kind == SvgOpKind.REPLACE_STYLE.value:
                    updates = op.get("style") if isinstance(op.get("style"), dict) else {}
                    if not updates and isinstance(op.get("property"), str):
                        updates = {op["property"]: str(op.get("value", ""))}
                    if not updates:
                        refused.append({"index": idx, "edit_id": edit_id, "op": kind, "target": nid, "reason": "empty_style_update"})
                        continue
                    cur_style = cls._parse_style_dict(target.attrib.get("style", ""))
                    before_st = {str(k).strip(): cur_style.get(str(k).strip(), "") for k in updates}
                    for sk, sv in updates.items():
                        cur_style[str(sk).strip()] = str(sv).strip()
                    target.attrib["style"] = cls._serialize_style_dict(cur_style)
                    _mark_targeted(target)
                    span_records.append({"kind": kind, "target_id": nid, "style": {str(k).strip(): str(v).strip() for k, v in updates.items()}})
                    applied.append({
                        "index": idx,
                        "edit_id": edit_id,
                        "op": kind,
                        "id": nid,
                        "target": nid,
                        "before": before_st,
                        "after": {str(k).strip(): str(v).strip() for k, v in updates.items()},
                        "style_keys": sorted(updates.keys()),
                    })
                    if nid not in modified_ids:
                        modified_ids.append(nid)

                elif kind == SvgOpKind.REPLACE_NODE.value:
                    frag_xml = str(op.get("fragment") or op.get("xml") or "").strip()
                    if not frag_xml:
                        refused.append({"index": idx, "edit_id": edit_id, "op": kind, "target": nid, "reason": "empty_replacement_fragment"})
                        continue
                    try:
                        wrapper = ET.fromstring(f'<g xmlns="{SVG_NS}">{frag_xml}</g>')
                    except ET.ParseError as exc:
                        refused.append({"index": idx, "edit_id": edit_id, "op": kind, "target": nid, "reason": f"invalid_xml_fragment:{exc}"})
                        continue
                    parent_el = parent_map.get(target)
                    if parent_el is None:
                        refused.append({"index": idx, "edit_id": edit_id, "op": kind, "target": nid, "reason": "cannot_replace_root"})
                        continue
                    _mark_targeted(target)
                    span_records.append({"kind": kind, "target_id": nid})
                    for ch in list(target):
                        target.remove(ch)
                    target.text = None
                    for new_ch in list(wrapper):
                        target.append(copy.deepcopy(new_ch))
                    parent_map = cls._build_parent_map(root)
                    applied.append({"index": idx, "edit_id": edit_id, "op": kind, "id": nid, "target": nid, "before": "subtree", "after": f"replaced({len(list(target))} children)", "children": len(list(target))})
                    if nid not in modified_ids:
                        modified_ids.append(nid)

        # Compute exact untouched-node & protected-node provenance AFTER mutation
        after_snap = cls._canonical_node_snapshot(root)
        after_prot_xml = cls._collect_protected_xml_map(root, prot_set)
        total_nodes_after = sum(1 for el in root.iter() if el is not root)
        deleted_nodes = max(0, total_nodes_before - total_nodes_after)

        untouched_ids = [oid for oid in ordered_before_ids if oid not in targeted_obj_ids]
        h_before = hashlib.sha256()
        h_after = hashlib.sha256()
        unexpected_mutations = 0
        untouched_intact = 0
        for oid in untouched_ids:
            b_xml = before_snap.get(oid, "")
            a_xml = after_snap.get(oid, "")
            h_before.update(b_xml.encode("utf-8") + b"\n")
            h_after.update(a_xml.encode("utf-8") + b"\n")
            if b_xml == a_xml and oid in after_snap:
                untouched_intact += 1
            else:
                unexpected_mutations += 1

        untouched_sha_before = h_before.hexdigest()
        untouched_sha_after = h_after.hexdigest()
        untouched_bit_exact = (untouched_sha_before == untouched_sha_after) and (unexpected_mutations == 0)
        node_pres_ratio = round(untouched_intact / float(max(1, total_nodes_before)), 6)

        protected_verified = [
            pid for pid in sorted(before_prot_xml.keys())
            if pid in after_prot_xml and before_prot_xml[pid] == after_prot_xml[pid]
        ]

        root_canvas_after = (
            root.attrib.get("width", ""),
            root.attrib.get("height", ""),
            root.attrib.get("viewBox", ""),
        )
        canvas_preserved = root_canvas_before == root_canvas_after
        text_after = sum(1 for el in root.iter() if cls._local_tag(el) == "text")
        editable_text_preserved = (text_before == 0) or (text_after >= text_before)

        # Span-preserving raw-UTF8 serialization (byte_preservation_ratio >= 0.985) with ET parity fallback
        out_svg.parent.mkdir(parents=True, exist_ok=True)
        span_text, span_ok = cls._apply_span_preserving_edits(raw_xml, span_records, root)
        if span_ok and span_text:
            out_text = span_text
            ser_mode = "span_preserving_utf8"
        else:
            body_str = ET.tostring(root, encoding="unicode", short_empty_elements=True)
            out_text = f'<?xml version="1.0" encoding="UTF-8"?>\n{body_str}\n'
            ser_mode = "elementtree_canonical"
        out_svg.write_text(out_text, encoding="utf-8")

        byte_pres_ratio = round(difflib.SequenceMatcher(None, raw_xml, out_text).ratio(), 6)

        # Archive unmodified parent SVG byte-exact alongside output SVG
        clean_base_ver = re.sub(r"[^A-Za-z0-9_.\-]", "_", (base_version or "v1").strip()) or "v1"
        delivered_ver = derive_delivered_version(clean_base_ver)
        parent_archive_name = ""
        if archive_parent:
            arc_path = out_svg.parent / f"parent_{clean_base_ver}.svg"
            if arc_path.resolve() != out_svg.resolve():
                arc_path.write_bytes(parent_raw_bytes)
                if cls._sha256(arc_path) == parent_sha_before:
                    parent_archive_name = arc_path.name

        parent_sha_after = cls._sha256(base_svg)
        out_sha = cls._sha256(out_svg)

        preview_backend = ""
        preview_size: list[int] = []
        preview_str = ""
        if preview_png is not None:
            preview_backend, preview_size = cls.render_svg_preview(out_svg, preview_png, dpi=300)
            preview_str = preview_png.name

        # Extract real scaled pixel bounding boxes & text excerpts for declared protected_ids
        r_size = (preview_size[0], preview_size[1]) if len(preview_size) == 2 and preview_size[0] > 0 else None
        prot_boxes, prot_boxes_by_id, prot_texts = cls.extract_protected_geometry(root, prot_set, render_size=r_size)

        if applied:
            status = "success"
        elif refused:
            status = "refused_out_of_scope"
        else:
            status = "success"

        outcome = SvgPatchOutcome(
            status=status,
            parent_svg_path=base_svg.name,
            output_svg_path=out_svg.name,
            parent_sha256_before=parent_sha_before,
            parent_sha256_after=parent_sha_after,
            parent_preserved_exact=(parent_sha_before == parent_sha_after),
            output_sha256=out_sha,
            canvas_dimensions_preserved=canvas_preserved,
            editable_text_count_before=text_before,
            editable_text_count_after=text_after,
            editable_text_preserved=editable_text_preserved,
            base_version=clean_base_ver,
            delivered_version=delivered_ver,
            parent_archive_file=parent_archive_name,
            untouched_nodes_count=len(untouched_ids),
            untouched_nodes_sha256_before=untouched_sha_before,
            untouched_nodes_sha256_after=untouched_sha_after,
            untouched_nodes_bit_exact=untouched_bit_exact,
            unexpected_mutations=unexpected_mutations,
            deleted_nodes=deleted_nodes,
            node_preservation_ratio=node_pres_ratio,
            byte_preservation_ratio=byte_pres_ratio,
            serialization_mode=ser_mode,
            protected_ids_verified_intact=protected_verified,
            protected_bboxes=prot_boxes,
            protected_bboxes_by_id=prot_boxes_by_id,
            protected_text_excerpts=prot_texts,
            confirmed_prior_edits_inherited=list(confirmed_prior_edits or []),
            applied_ops=applied,
            refused_ops=refused,
            modified_ids=modified_ids,
            protected_ids=sorted(prot_set),
            preview_png_path=preview_str,
            preview_backend=preview_backend,
            preview_size=preview_size,
        )
        if audit_out is not None:
            audit_out.parent.mkdir(parents=True, exist_ok=True)
            audit_out.write_text(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return outcome

    @classmethod
    def render_svg_preview(cls, svg_path: Path, png_out: Path, dpi: int = 300) -> tuple[str, list[int]]:
        """Renders SVG to pure-white 300-DPI RGB PNG via cairosvg -> fitz -> rsvg-convert -> Pillow 2x."""
        png_out.parent.mkdir(parents=True, exist_ok=True)
        svg_bytes = svg_path.read_bytes()

        # Backend 1: cairosvg
        if cairosvg is not None:
            try:
                tmp_png = png_out.with_suffix(".cairo_tmp.png")
                cairosvg.svg2png(bytestring=svg_bytes, write_to=str(tmp_png), background_color="white", dpi=dpi)
                size = cls._canonicalize_white_rgb(tmp_png, png_out, dpi=dpi)
                tmp_png.unlink(missing_ok=True)
                return ("cairosvg", size)
            except Exception:
                pass

        # Backend 2: PyMuPDF (fitz)
        if fitz is not None:
            try:
                doc = fitz.open(stream=svg_bytes, filetype="svg")
                page = doc[0]
                zoom = dpi / 72.0
                pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                tmp_png = png_out.with_suffix(".fitz_tmp.png")
                pix.save(str(tmp_png))
                doc.close()
                size = cls._canonicalize_white_rgb(tmp_png, png_out, dpi=dpi)
                tmp_png.unlink(missing_ok=True)
                return ("fitz", size)
            except Exception:
                pass

        # Backend 3: rsvg-convert CLI
        rsvg = shutil.which("rsvg-convert")
        if rsvg:
            try:
                tmp_png = png_out.with_suffix(".rsvg_tmp.png")
                proc = subprocess.run(
                    [rsvg, "-b", "white", "--dpi-x", str(dpi), "--dpi-y", str(dpi), "-o", str(tmp_png), str(svg_path)],
                    capture_output=True,
                    timeout=30,
                )
                if proc.returncode == 0 and tmp_png.is_file():
                    size = cls._canonicalize_white_rgb(tmp_png, png_out, dpi=dpi)
                    tmp_png.unlink(missing_ok=True)
                    return ("rsvg-convert", size)
            except Exception:
                pass

        # Backend 4: Pure Pillow 2x supersampled SVG primitive fallback
        return ("pillow_2x_fallback", cls._render_svg_pillow_2x(svg_bytes, png_out, dpi=dpi))

    @staticmethod
    def _canonicalize_white_rgb(src_png: Path, dst_png: Path, dpi: int = 300) -> list[int]:
        if Image is None:
            if src_png != dst_png:
                shutil.copyfile(src_png, dst_png)
            return [0, 0]
        with Image.open(src_png) as raw:
            if raw.mode in ("RGBA", "LA") or (raw.mode == "P" and "transparency" in raw.info):
                rgba = raw.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.split()[3])
                rgb = canvas
            else:
                rgb = raw.convert("RGB")
            rgb.save(dst_png, format="PNG", dpi=(dpi, dpi))
            return [int(rgb.size[0]), int(rgb.size[1])]

    @classmethod
    def _render_svg_pillow_2x(cls, svg_bytes: bytes, png_out: Path, dpi: int = 300) -> list[int]:
        if Image is None:
            raise RuntimeError("No SVG rasterizer available and Pillow is not installed.")
        root = ET.fromstring(svg_bytes.decode("utf-8", errors="replace"))
        vb = (root.attrib.get("viewBox") or "").replace(",", " ").split()
        if len(vb) == 4:
            w, h = max(64, int(round(float(vb[2])))), max(64, int(round(float(vb[3]))))
        else:
            def _num(s: str | None, default: int) -> int:
                m = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", s or "")
                return max(64, int(round(float(m.group(1))))) if m else default

            w, h = _num(root.attrib.get("width"), 900), _num(root.attrib.get("height"), 600)

        scale = 2
        img2 = Image.new("RGB", (w * scale, h * scale), (255, 255, 255))
        draw = ImageDraw.Draw(img2)

        def _fval(el: ET.Element, key: str, default: float = 0.0) -> float:
            m = re.match(r"\s*([\-0-9.]+)", el.attrib.get(key, ""))
            return float(m.group(1)) if m else default

        def _prop(el: ET.Element, key: str, default: str = "") -> str:
            st = cls._parse_style_dict(el.attrib.get("style", ""))
            return st.get(key) or el.attrib.get(key) or default

        for el in root.iter():
            tag = cls._local_tag(el)
            fill_s = _prop(el, "fill", "")
            stroke_s = _prop(el, "stroke", "")
            fill_rgb = None if fill_s.lower() in {"", "none", "transparent"} else ColorScience.parse_rgb(fill_s)
            stroke_rgb = None if stroke_s.lower() in {"", "none", "transparent"} else ColorScience.parse_rgb(stroke_s)
            sw = max(1, int(round(float(re.match(r"([0-9.]+)", _prop(el, "stroke-width", "1") or "1").group(1)) * scale)))

            if tag == "rect":
                x, y = _fval(el, "x") * scale, _fval(el, "y") * scale
                rw, rh = _fval(el, "width") * scale, _fval(el, "height") * scale
                rx = _fval(el, "rx") * scale
                if rx > 1:
                    draw.rounded_rectangle([x, y, x + rw, y + rh], radius=rx, fill=fill_rgb, outline=stroke_rgb, width=sw)
                else:
                    draw.rectangle([x, y, x + rw, y + rh], fill=fill_rgb, outline=stroke_rgb, width=sw)
            elif tag == "circle":
                cx, cy, r = _fval(el, "cx") * scale, _fval(el, "cy") * scale, _fval(el, "r") * scale
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill_rgb, outline=stroke_rgb, width=sw)
            elif tag == "ellipse":
                cx, cy = _fval(el, "cx") * scale, _fval(el, "cy") * scale
                rx, ry = _fval(el, "rx") * scale, _fval(el, "ry") * scale
                draw.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=fill_rgb, outline=stroke_rgb, width=sw)
            elif tag == "line":
                x1, y1 = _fval(el, "x1") * scale, _fval(el, "y1") * scale
                x2, y2 = _fval(el, "x2") * scale, _fval(el, "y2") * scale
                draw.line([x1, y1, x2, y2], fill=stroke_rgb or (30, 41, 59), width=sw)
            elif tag in {"polygon", "polyline"}:
                nums = [float(v) * scale for v in re.findall(r"[\-0-9.]+", el.attrib.get("points", ""))]
                pts = [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]
                if len(pts) >= 2:
                    if tag == "polygon":
                        draw.polygon(pts, fill=fill_rgb, outline=stroke_rgb)
                    else:
                        draw.line(pts, fill=stroke_rgb or (30, 41, 59), width=sw)
            elif tag == "text" and (el.text or "").strip():
                tx, ty = _fval(el, "x") * scale, _fval(el, "y") * scale
                fsz = max(16, int(round(float(re.match(r"([0-9.]+)", _prop(el, "font-size", "14") or "14").group(1)) * scale)))
                font = ImageFont.load_default()
                for fp in (
                    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                    "C:/Windows/Fonts/msyh.ttc",
                    "C:/Windows/Fonts/arial.ttf",
                ):
                    if Path(fp).is_file():
                        try:
                            font = ImageFont.truetype(fp, size=fsz)
                            break
                        except Exception:
                            pass
                draw.text((tx, max(0.0, ty - fsz * 0.85)), (el.text or "").strip(), fill=fill_rgb or (26, 35, 50), font=font)

        final_img = img2.resize((w, h), Image.Resampling.LANCZOS)
        final_img.save(png_out, format="PNG", dpi=(dpi, dpi))
        return [w, h]
