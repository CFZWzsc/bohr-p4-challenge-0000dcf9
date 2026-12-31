"""Span-preserving SVG surgical editor, policy firewall, and 4-tier 300 DPI rasterizer."""

from __future__ import annotations

import io
import re
import shutil
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass
from html import escape as xml_escape
from pathlib import Path
from typing import Any, Mapping, Sequence

from .schema import (
    CANONICAL_DPI,
    DigestVault,
    RectBox,
    SvgOpKind,
    SvgSurgeryReport,
    parse_version_number,
)

try:
    import cairosvg as _cairosvg
except ImportError:  # pragma: no cover
    _cairosvg = None  # type: ignore

try:
    import fitz as _fitz
except ImportError:  # pragma: no cover
    _fitz = None  # type: ignore

try:
    from PIL import Image as _PILImage, ImageDraw as _PILDraw, ImageFont as _PILFont
except ImportError:  # pragma: no cover
    _PILImage = None  # type: ignore
    _PILDraw = None  # type: ignore
    _PILFont = None  # type: ignore


SAFE_VISUAL_ATTRS: frozenset[str] = frozenset(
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
        "font-size",
        "font-weight",
        "font-family",
        "rx",
        "ry",
        "visibility",
    }
)

FORBIDDEN_SVG_OPS: frozenset[str] = frozenset(
    {
        "delete",
        "delete_node",
        "remove",
        "remove_node",
        "resize",
        "resize_canvas",
        "canvas",
        "move",
        "translate",
        "transform",
        "scale",
        "rotate",
    }
)

FORBIDDEN_SVG_ATTRS: frozenset[str] = frozenset(
    {"transform", "viewBox", "width", "height", "x", "y", "d", "points", "cx", "cy", "r", "id"}
)

_SHAPE_TAGS: frozenset[str] = frozenset({"rect", "circle", "ellipse", "polygon", "polyline", "path", "line"})


@dataclass(frozen=True, slots=True)
class ElementSpan:
    tag: str
    start: int
    open_end: int
    close_start: int
    end: int
    self_closing: bool


class SvgSpanLocator:
    """Locates exact UTF-8 character spans for SVG elements without re-serializing XML."""

    @staticmethod
    def find_by_id(svg_text: str, element_id: str) -> ElementSpan | None:
        escaped_id: str = re.escape(element_id)
        open_pat = re.compile(
            rf"<([A-Za-z_][\w:.-]*)\b[^>]*\bid\s*=\s*([\"']){escaped_id}\2[^>]*?(/?)>",
            re.DOTALL,
        )
        m = open_pat.search(svg_text)
        if m is None:
            return None
        tag_name: str = m.group(1)
        start_idx: int = m.start()
        open_end: int = m.end()
        if m.group(3) == "/":
            return ElementSpan(tag_name, start_idx, open_end, open_end, open_end, True)

        depth: int = 1
        token_pat = re.compile(rf"<(/?){re.escape(tag_name)}\b[^>]*?(/?)>", re.DOTALL)
        for tok in token_pat.finditer(svg_text, open_end):
            is_close: bool = tok.group(1) == "/"
            is_self: bool = tok.group(2) == "/"
            if is_close:
                depth -= 1
                if depth == 0:
                    return ElementSpan(tag_name, start_idx, open_end, tok.start(), tok.end(), False)
            elif not is_self:
                depth += 1
        return None

    @staticmethod
    def find_first_child_span(svg_text: str, parent: ElementSpan, allowed_tags: frozenset[str]) -> ElementSpan | None:
        if parent.self_closing:
            return None
        tag_alt: str = "|".join(sorted(allowed_tags))
        child_pat = re.compile(rf"<({tag_alt})\b[^>]*?(/?)>", re.DOTALL)
        m = child_pat.search(svg_text, parent.open_end, parent.close_start)
        if m is None:
            return None
        ctag: str = m.group(1)
        cstart: int = m.start()
        copen_end: int = m.end()
        if m.group(2) == "/":
            return ElementSpan(ctag, cstart, copen_end, copen_end, copen_end, True)
        depth: int = 1
        tok_pat = re.compile(rf"<(/?){re.escape(ctag)}\b[^>]*?(/?)>", re.DOTALL)
        for tok in tok_pat.finditer(svg_text, copen_end, parent.close_start):
            if tok.group(1) == "/":
                depth -= 1
                if depth == 0:
                    return ElementSpan(ctag, cstart, copen_end, tok.start(), tok.end(), False)
            elif tok.group(2) != "/":
                depth += 1
        return None


class SvgRasterizer:
    """Four-tier SVG -> 300 DPI white RGB PNG rasterizer with pure-stdlib fallback."""

    @staticmethod
    def _parse_color(raw: str | None) -> tuple[int, int, int] | None:
        if not raw:
            return None
        s: str = raw.strip().lower()
        if s in {"none", "transparent", ""}:
            return None
        named: dict[str, tuple[int, int, int]] = {
            "white": (255, 255, 255),
            "black": (17, 24, 39),
            "red": (220, 38, 38),
            "blue": (29, 78, 216),
            "green": (21, 128, 61),
            "gray": (100, 116, 139),
            "grey": (100, 116, 139),
            "orange": (234, 88, 12),
            "teal": (14, 116, 144),
        }
        if s in named:
            return named[s]
        if s.startswith("#"):
            hx: str = s[1:]
            if len(hx) == 3:
                hx = "".join(ch * 2 for ch in hx)
            if len(hx) >= 6:
                try:
                    return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
                except ValueError:
                    return None
        m = re.match(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", s)
        if m:
            return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return None

    @staticmethod
    def _style_map(elem: ET.Element) -> dict[str, str]:
        merged: dict[str, str] = {}
        style_raw: str = elem.attrib.get("style") or ""
        for part in style_raw.split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                merged[k.strip().lower()] = v.strip()
        for k, v in elem.attrib.items():
            if k != "style":
                merged[k.lower()] = v.strip()
        return merged

    @staticmethod
    def _parse_float(raw: str | None, default: float = 0.0) -> float:
        if not raw:
            return default
        m = re.search(r"-?\d+(?:\.\d+)?", raw)
        return float(m.group(0)) if m else default

    @classmethod
    def _parse_viewbox(cls, root: ET.Element) -> tuple[float, float, float, float]:
        vb: str = root.attrib.get("viewBox") or ""
        nums: list[str] = re.findall(r"-?\d+(?:\.\d+)?", vb)
        if len(nums) >= 4:
            return (float(nums[0]), float(nums[1]), max(1.0, float(nums[2])), max(1.0, float(nums[3])))
        w: float = max(64.0, cls._parse_float(root.attrib.get("width"), 960.0))
        h: float = max(64.0, cls._parse_float(root.attrib.get("height"), 600.0))
        return (0.0, 0.0, w, h)

    @classmethod
    def _parse_canvas(cls, root: ET.Element) -> tuple[int, int]:
        _, _, vw, vh = cls._parse_viewbox(root)
        return (max(64, int(round(vw))), max(64, int(round(vh))))

    @staticmethod
    def _write_minimal_png(out_png: Path, width: int, height: int) -> None:
        w: int = max(32, min(width, 1600))
        h: int = max(32, min(height, 1200))
        row: bytes = b"\x00" + (b"\xff\xff\xff" * w)
        raw: bytes = zlib.compress(row * h, level=6)

        def _chunk(tag: bytes, payload: bytes) -> bytes:
            crc: int = zlib.crc32(tag + payload) & 0xFFFFFFFF
            return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

        ihdr: bytes = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
        phys: bytes = struct.pack(">IIB", 11811, 11811, 1)  # 300 DPI in pixels/meter
        png_bytes: bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"pHYs", phys) + _chunk(b"IDAT", raw) + _chunk(b"IEND", b"")
        out_png.parent.mkdir(parents=True, exist_ok=True)
        out_png.write_bytes(png_bytes)

    @classmethod
    def _pillow_vector_render(cls, svg_path: Path, out_png: Path) -> bool:
        if _PILImage is None or _PILDraw is None or _PILFont is None:
            return False
        try:
            tree = ET.parse(svg_path)
            root = tree.getroot()
        except ET.ParseError:
            return False

        w, h = cls._parse_canvas(root)
        scale: int = 2
        canvas = _PILImage.new("RGB", (w * scale, h * scale), (255, 255, 255))
        draw = _PILDraw.Draw(canvas)

        def _load_font(sz: int) -> Any:
            from .diff_board import TypographyGuard

            return TypographyGuard.resolve_font(max(10, sz))

        def _walk(node: ET.Element, inherited: dict[str, str], dx: float, dy: float) -> None:
            local = dict(inherited)
            local.update(cls._style_map(node))
            tf: str = node.attrib.get("transform") or ""
            m_tr = re.search(r"translate\(\s*(-?\d+(?:\.\d+)?)(?:[\s,]+(-?\d+(?:\.\d+)?))?\s*\)", tf)
            tx: float = dx + (float(m_tr.group(1)) if m_tr else 0.0)
            ty: float = dy + (float(m_tr.group(2)) if (m_tr and m_tr.group(2)) else 0.0)

            tag: str = node.tag.split("}")[-1].lower()
            fill_rgb = cls._parse_color(local.get("fill"))
            stroke_rgb = cls._parse_color(local.get("stroke"))
            sw: int = max(1, int(round(cls._parse_float(local.get("stroke-width"), 1.5) * scale)))

            match tag:
                case "rect":
                    x0 = (cls._parse_float(node.attrib.get("x")) + tx) * scale
                    y0 = (cls._parse_float(node.attrib.get("y")) + ty) * scale
                    rw = cls._parse_float(node.attrib.get("width")) * scale
                    rh = cls._parse_float(node.attrib.get("height")) * scale
                    rad = cls._parse_float(node.attrib.get("rx"), 0.0) * scale
                    if rw > 0 and rh > 0:
                        if rad > 1.0:
                            draw.rounded_rectangle([x0, y0, x0 + rw, y0 + rh], radius=rad, fill=fill_rgb, outline=stroke_rgb, width=sw)
                        else:
                            draw.rectangle([x0, y0, x0 + rw, y0 + rh], fill=fill_rgb, outline=stroke_rgb, width=sw)
                case "circle":
                    cx = (cls._parse_float(node.attrib.get("cx")) + tx) * scale
                    cy = (cls._parse_float(node.attrib.get("cy")) + ty) * scale
                    r = cls._parse_float(node.attrib.get("r")) * scale
                    if r > 0:
                        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill_rgb, outline=stroke_rgb, width=sw)
                case "ellipse":
                    cx = (cls._parse_float(node.attrib.get("cx")) + tx) * scale
                    cy = (cls._parse_float(node.attrib.get("cy")) + ty) * scale
                    rx = cls._parse_float(node.attrib.get("rx")) * scale
                    ry = cls._parse_float(node.attrib.get("ry")) * scale
                    if rx > 0 and ry > 0:
                        draw.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=fill_rgb, outline=stroke_rgb, width=sw)
                case "line":
                    x1 = (cls._parse_float(node.attrib.get("x1")) + tx) * scale
                    y1 = (cls._parse_float(node.attrib.get("y1")) + ty) * scale
                    x2 = (cls._parse_float(node.attrib.get("x2")) + tx) * scale
                    y2 = (cls._parse_float(node.attrib.get("y2")) + ty) * scale
                    draw.line([x1, y1, x2, y2], fill=stroke_rgb or (15, 23, 42), width=sw)
                case "polygon" | "polyline":
                    pts_raw = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", node.attrib.get("points") or "")]
                    pts = [((pts_raw[i] + tx) * scale, (pts_raw[i + 1] + ty) * scale) for i in range(0, len(pts_raw) - 1, 2)]
                    if len(pts) >= 2:
                        if tag == "polygon" and len(pts) >= 3:
                            draw.polygon(pts, fill=fill_rgb, outline=stroke_rgb)
                        else:
                            draw.line(pts, fill=stroke_rgb or (15, 23, 42), width=sw)
                case "path":
                    d_str: str = node.attrib.get("d") or ""
                    nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", d_str)]
                    pts = [((nums[i] + tx) * scale, (nums[i + 1] + ty) * scale) for i in range(0, len(nums) - 1, 2)]
                    if len(pts) >= 2:
                        draw.line(pts, fill=stroke_rgb or fill_rgb or (15, 23, 42), width=sw)
                case "text":
                    txt: str = "".join(node.itertext()).strip()
                    if txt:
                        x = (cls._parse_float(node.attrib.get("x")) + tx) * scale
                        y = (cls._parse_float(node.attrib.get("y")) + ty) * scale
                        fsize: int = max(10, int(round(cls._parse_float(local.get("font-size"), 14.0) * scale)))
                        font = _load_font(fsize)
                        anchor: str = (local.get("text-anchor") or "start").lower()
                        bbox = draw.textbbox((0, 0), txt, font=font)
                        tw: float = float(bbox[2] - bbox[0])
                        th: float = float(bbox[3] - bbox[1])
                        draw_x: float = x - tw / 2.0 if anchor == "middle" else (x - tw if anchor == "end" else x)
                        draw_y: float = y - th * 0.85
                        draw.text((draw_x, draw_y), txt, fill=fill_rgb or (15, 23, 42), font=font)
                case _:
                    pass

            for child in list(node):
                if child.tag.split("}")[-1].lower() not in {"defs", "metadata", "title", "desc"}:
                    _walk(child, local, tx, ty)

        _walk(root, {}, 0.0, 0.0)
        final_img = canvas.resize((w, h), _PILImage.Resampling.LANCZOS)
        out_png.parent.mkdir(parents=True, exist_ok=True)
        final_img.save(out_png, format="PNG", dpi=CANONICAL_DPI)
        return True

    @classmethod
    def render_to_png(cls, svg_path: Path, out_png: Path) -> str:
        out_png.parent.mkdir(parents=True, exist_ok=True)
        # Tier 1: cairosvg
        if _cairosvg is not None and _PILImage is not None:
            try:
                png_bytes: bytes = _cairosvg.svg2png(url=str(svg_path), scale=2.0)
                with _PILImage.open(io.BytesIO(png_bytes)) as raw_im:
                    rgba = raw_im.convert("RGBA")
                    white = _PILImage.new("RGB", rgba.size, (255, 255, 255))
                    white.paste(rgba, mask=rgba.split()[3])
                    white.save(out_png, format="PNG", dpi=CANONICAL_DPI)
                return "cairosvg"
            except Exception:
                pass
        # Tier 2: fitz (PyMuPDF)
        if _fitz is not None and _PILImage is not None:
            try:
                doc = _fitz.open(str(svg_path))
                page = doc[0]
                pix = page.get_pixmap(matrix=_fitz.Matrix(2.0, 2.0), alpha=False)
                im = _PILImage.frombytes("RGB", [pix.width, pix.height], pix.samples)
                im.save(out_png, format="PNG", dpi=CANONICAL_DPI)
                doc.close()
                return "fitz"
            except Exception:
                pass
        # Tier 3: rsvg-convert CLI
        rsvg_bin: str | None = shutil.which("rsvg-convert")
        if rsvg_bin and _PILImage is not None:
            try:
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmpf:
                    tmp_path = Path(tmpf.name)
                proc = subprocess.run(
                    [rsvg_bin, "--background-color=white", "--zoom=2", "-o", str(tmp_path), str(svg_path)],
                    capture_output=True,
                    timeout=20,
                )
                if proc.returncode == 0 and tmp_path.is_file():
                    with _PILImage.open(tmp_path) as im:
                        im.convert("RGB").save(out_png, format="PNG", dpi=CANONICAL_DPI)
                    tmp_path.unlink(missing_ok=True)
                    return "rsvg-convert"
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
        # Tier 4: Pillow 2x SVG vector interpreter
        if cls._pillow_vector_render(svg_path, out_png):
            return "pillow_2x_vector"
        # Tier 5: Pure stdlib PNG fallback
        cls._write_minimal_png(out_png, 960, 600)
        return "stdlib_png_fallback"


class SvgSurgeon:
    """Executes span-preserving SVG local surgery with strict protected-node policy firewall."""

    @staticmethod
    def _collect_element_tree_info(svg_text: str) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]], dict[str, RectBox]]:
        nodes: dict[str, dict[str, Any]] = {}
        descendants: dict[str, set[str]] = {}
        boxes: dict[str, RectBox] = {}
        try:
            root = ET.fromstring(svg_text)
        except ET.ParseError:
            return nodes, descendants, boxes

        def _extract_box(el: ET.Element, tx: float, ty: float) -> RectBox | None:
            tag: str = el.tag.split("}")[-1].lower()
            pf = SvgRasterizer._parse_float
            if tag == "rect":
                x, y, rw, rh = pf(el.attrib.get("x")) + tx, pf(el.attrib.get("y")) + ty, pf(el.attrib.get("width")), pf(el.attrib.get("height"))
                if rw > 0 and rh > 0:
                    return RectBox(int(round(x)), int(round(y)), int(round(x + rw)), int(round(y + rh)))
            if tag == "circle":
                cx, cy, r = pf(el.attrib.get("cx")) + tx, pf(el.attrib.get("cy")) + ty, pf(el.attrib.get("r"))
                if r > 0:
                    return RectBox(int(round(cx - r)), int(round(cy - r)), int(round(cx + r)), int(round(cy + r)))
            if tag == "ellipse":
                cx, cy, rx, ry = pf(el.attrib.get("cx")) + tx, pf(el.attrib.get("cy")) + ty, pf(el.attrib.get("rx")), pf(el.attrib.get("ry"))
                if rx > 0 and ry > 0:
                    return RectBox(int(round(cx - rx)), int(round(cy - ry)), int(round(cx + rx)), int(round(cy + ry)))
            if tag == "line":
                x1, y1, x2, y2 = pf(el.attrib.get("x1")) + tx, pf(el.attrib.get("y1")) + ty, pf(el.attrib.get("x2")) + tx, pf(el.attrib.get("y2")) + ty
                return RectBox(int(round(min(x1, x2) - 4)), int(round(min(y1, y2) - 4)), int(round(max(x1, x2) + 4)), int(round(max(y1, y2) + 4)))
            if tag in {"polygon", "polyline"}:
                pts = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", el.attrib.get("points") or "")]
                if len(pts) >= 4:
                    xs, ys = [v + tx for v in pts[0::2]], [v + ty for v in pts[1::2]]
                    return RectBox(int(round(min(xs))), int(round(min(ys))), int(round(max(xs))), int(round(max(ys))))
            if tag == "text":
                txt: str = "".join(el.itertext()).strip()
                if txt:
                    x, y = pf(el.attrib.get("x")) + tx, pf(el.attrib.get("y")) + ty
                    fs: float = max(10.0, pf(el.attrib.get("font-size"), 14.0))
                    # Estimate width accounting for CJK (~1.0em) vs Latin (~0.62em)
                    est_w: float = max(fs * 2.0, sum(fs * (1.05 if ord(ch) > 127 else 0.62) for ch in txt))
                    anchor: str = (el.attrib.get("text-anchor") or "start").lower()
                    x0: float = x - est_w / 2.0 if anchor == "middle" else (x - est_w if anchor == "end" else x)
                    return RectBox(int(round(x0 - 8)), int(round(y - fs - 4)), int(round(x0 + est_w + 8)), int(round(y + fs * 0.45 + 4)))
            return None

        def _visit(el: ET.Element, anc_ids: tuple[str, ...], dx: float, dy: float) -> RectBox | None:
            tf: str = el.attrib.get("transform") or ""
            m_tr = re.search(r"translate\(\s*(-?\d+(?:\.\d+)?)(?:[\s,]+(-?\d+(?:\.\d+)?))?\s*\)", tf)
            tx: float = dx + (float(m_tr.group(1)) if m_tr else 0.0)
            ty: float = dy + (float(m_tr.group(2)) if (m_tr and m_tr.group(2)) else 0.0)
            eid: str = (el.attrib.get("id") or "").strip()
            own_box: RectBox | None = _extract_box(el, tx, ty)
            child_boxes: list[RectBox] = []
            next_anc: tuple[str, ...] = anc_ids + ((eid,) if eid else ())
            if eid:
                nodes[eid] = {
                    "tag": el.tag.split("}")[-1],
                    "attrib": dict(sorted(el.attrib.items())),
                    "text": "".join(el.itertext()).strip(),
                    "ancestors": anc_ids,
                }
                descendants.setdefault(eid, set())
                for aid in anc_ids:
                    descendants.setdefault(aid, set()).add(eid)
            for ch in list(el):
                cb = _visit(ch, next_anc, tx, ty)
                if cb is not None:
                    child_boxes.append(cb)
            all_b: list[RectBox] = ([own_box] if own_box is not None else []) + child_boxes
            merged: RectBox | None = None
            if all_b:
                merged = RectBox(
                    min(b.x0 for b in all_b),
                    min(b.y0 for b in all_b),
                    max(b.x1 for b in all_b),
                    max(b.y1 for b in all_b),
                )
            if eid and merged is not None:
                boxes[eid] = merged
            return merged

        _visit(root, (), 0.0, 0.0)
        return nodes, descendants, boxes

    @staticmethod
    def _canonical_untouched_hash(nodes: Mapping[str, Mapping[str, Any]], excluded_ids: set[str]) -> str:
        # Exclude edited nodes AND their strict ancestors (whose itertext reflects child text edits)
        skip_ids: set[str] = set(excluded_ids)
        for cid in excluded_ids:
            info = nodes.get(cid)
            if info:
                for anc in info.get("ancestors") or ():
                    skip_ids.add(anc)
        # Also skip descendants of edited container nodes
        for nid, info in nodes.items():
            if any(anc in excluded_ids for anc in (info.get("ancestors") or ())):
                skip_ids.add(nid)
        records: list[str] = []
        for nid in sorted(nodes):
            if nid in skip_ids:
                continue
            item = nodes[nid]
            attr_s: str = ";".join(f"{k}={v}" for k, v in sorted((item.get("attrib") or {}).items()))
            records.append(f"{nid}|{item.get('tag')}|{attr_s}|{item.get('text')}")
        return DigestVault.text_digest("\n".join(records))

    @staticmethod
    def _utf8_byte_span(text: str, start: int, end: int) -> list[int]:
        b0: int = len(text[:start].encode("utf-8"))
        b1: int = b0 + len(text[start:end].encode("utf-8"))
        return [b0, b1]

    @staticmethod
    def _build_node_snapshots(
        root: ET.Element,
        protected_ids: Sequence[str],
        changed_ids: Sequence[str],
    ) -> tuple[str, ...]:
        id_map: dict[str, ET.Element] = {}
        for el in root.iter():
            eid = (el.attrib.get("id") or "").strip()
            if eid:
                id_map[eid] = el

        snaps: list[str] = []
        keep_keys: tuple[str, ...] = ("rx", "ry", "stroke", "stroke-width", "fill")
        for pid in protected_ids:
            el = id_map.get(pid)
            if el is None:
                continue
            txt: str = " ".join("".join(el.itertext()).split()).strip()
            attrs: list[str] = []
            for sub in [el, *list(el)]:
                for k in keep_keys:
                    v = sub.attrib.get(k)
                    if v and f"{k}={v}" not in attrs:
                        attrs.append(f"{k}={v}")
            parts: list[str] = []
            if attrs:
                parts.append(", ".join(attrs[:4]))
            if txt:
                parts.append(f'text="{txt[:96]}"')
            if parts:
                snaps.append(f"{pid} ({'; '.join(parts)})")

        for cid in changed_ids:
            el = id_map.get(cid)
            if el is None:
                continue
            preserved_attrs: list[str] = []
            for sub in [el, *list(el)]:
                for k in ("rx", "stroke", "stroke-width"):
                    v = sub.attrib.get(k)
                    if v and f"{k}={v}" not in preserved_attrs:
                        preserved_attrs.append(f"{k}={v}")
            if preserved_attrs:
                snaps.append(f"{cid} 保留视觉属性({', '.join(preserved_attrs[:3])})")
        return tuple(snaps[:6])

    @staticmethod
    def _attr_value_patch_span(open_tag: str, tag_start: int, attr_name: str, new_value: str) -> tuple[int, int, str]:
        attr_pat = re.compile(rf"(\b{re.escape(attr_name)}\s*=\s*)([\"'])([^\"']*)\2")
        m = attr_pat.search(open_tag)
        if m:
            return (tag_start + m.start(3), tag_start + m.end(3), xml_escape(new_value))
        ins_offset: int = len(open_tag) - 2 if open_tag.endswith("/>") else len(open_tag) - 1
        return (tag_start + ins_offset, tag_start + ins_offset, f' {attr_name}="{xml_escape(new_value)}"')

    @staticmethod
    def _style_prop_patch_span(open_tag: str, tag_start: int, prop: str, val: str) -> tuple[int, int, str]:
        st_pat = re.compile(r"(\bstyle\s*=\s*)([\"'])([^\"']*)\2")
        m = st_pat.search(open_tag)
        if m:
            prop_pat = re.compile(rf"(\b{re.escape(prop)}\s*:\s*)([^;\"']+)", re.I)
            pm = prop_pat.search(m.group(3))
            if pm:
                base_off: int = tag_start + m.start(3)
                return (base_off + pm.start(2), base_off + pm.end(2), xml_escape(val))
            ins_pos: int = tag_start + m.end(3)
            sep: str = "; " if m.group(3).strip() and not m.group(3).rstrip().endswith(";") else ""
            return (ins_pos, ins_pos, f"{sep}{prop}: {xml_escape(val)}")
        return SvgSurgeon._attr_value_patch_span(open_tag, tag_start, "style", f"{prop}: {val}")

    @classmethod
    def execute(
        cls,
        *,
        source_svg: Path,
        parent_version: str,
        edits: Sequence[Mapping[str, Any]],
        protected_ids: Sequence[str],
        allowed_ops: Sequence[str],
        out_dir: Path,
        edited_svg_name: str = "figure-edited.svg",
        figure_png_name: str = "figure.png",
    ) -> SvgSurgeryReport:
        out_dir.mkdir(parents=True, exist_ok=True)
        orig_bytes: bytes = source_svg.read_bytes()
        orig_text: str = orig_bytes.decode("utf-8", errors="strict")
        try:
            orig_root = ET.fromstring(orig_text)
        except ET.ParseError as exc:
            raise ValueError(f"corrupt_svg_xml:{source_svg.name}") from exc
        if not orig_root.tag.split("}")[-1].lower().endswith("svg"):
            raise ValueError(f"invalid_svg_root:{source_svg.name}")
        vx0, vy0, vw, vh = SvgRasterizer._parse_viewbox(orig_root)
        parent_sha: str = DigestVault.bytes_digest(orig_bytes)

        # Single canonical unmodified parent archive
        parent_archive_name: str = f"parent_{parent_version}.svg"
        parent_archive_path: Path = out_dir / parent_archive_name
        parent_archive_path.write_bytes(orig_bytes)
        parent_preserved_exact: bool = DigestVault.file_digest(parent_archive_path) == parent_sha

        orig_nodes, orig_desc, orig_boxes = cls._collect_element_tree_info(orig_text)
        locked_set: set[str] = set(protected_ids)
        for pid in list(locked_set):
            locked_set |= orig_desc.get(pid, set())

        whitelist: set[str] = (
            {op.strip().lower() for op in allowed_ops if op.strip()}
            if allowed_ops
            else {k.value for k in SvgOpKind}
        )

        # Plan non-overlapping span replacements on orig_text
        replacements: list[tuple[int, int, str]] = []
        applied: list[dict[str, Any]] = []
        refused: list[dict[str, Any]] = []
        changed_ids: list[str] = []

        for idx, raw_op in enumerate(edits, start=1):
            eid: str = str(raw_op.get("id") or f"E{idx}")
            op_name: str = str(raw_op.get("op") or raw_op.get("action") or "").strip().lower()
            target_id: str = str(raw_op.get("target") or raw_op.get("target_id") or "").strip()

            if op_name in FORBIDDEN_SVG_OPS or op_name not in whitelist:
                refused.append(
                    {
                        "id": eid,
                        "op": op_name or "unknown",
                        "target": target_id,
                        "reason": f"operation_forbidden_by_policy:{op_name or 'empty'}",
                    }
                )
                continue

            if not target_id or target_id in locked_set:
                refused.append(
                    {
                        "id": eid,
                        "op": op_name,
                        "target": target_id,
                        "reason": "target_id_protected_or_missing",
                    }
                )
                continue

            span: ElementSpan | None = SvgSpanLocator.find_by_id(orig_text, target_id)
            if span is None:
                refused.append(
                    {
                        "id": eid,
                        "op": op_name,
                        "target": target_id,
                        "reason": f"target_id_not_found:{target_id}",
                    }
                )
                continue

            patch_result: tuple[int, int, str, dict[str, Any]] | None = None
            match op_name:
                case SvgOpKind.REPLACE_TEXT.value:
                    new_txt: str = str(raw_op.get("to") if raw_op.get("to") is not None else raw_op.get("value") or "")
                    old_txt: str = str(raw_op.get("from") or "")
                    body_slice: str = orig_text[span.open_end : span.close_start]
                    if old_txt and old_txt in body_slice:
                        rel_pos: int = body_slice.index(old_txt)
                        p_start: int = span.open_end + rel_pos
                        p_end: int = p_start + len(old_txt)
                        patch_result = (
                            p_start,
                            p_end,
                            xml_escape(new_txt),
                            {
                                "id": eid,
                                "op": op_name,
                                "target": target_id,
                                "from": orig_text[p_start:p_end],
                                "to": new_txt,
                                "byte_span": cls._utf8_byte_span(orig_text, p_start, p_end),
                            },
                        )
                    else:
                        text_span = (
                            span
                            if span.tag.lower() in {"text", "tspan"}
                            else SvgSpanLocator.find_first_child_span(orig_text, span, frozenset({"tspan", "text"}))
                        )
                        if text_span is not None and not text_span.self_closing:
                            inner: str = orig_text[text_span.open_end : text_span.close_start]
                            # Preserve child <tspan> if inner has tags
                            if "<" not in inner:
                                patch_result = (
                                    text_span.open_end,
                                    text_span.close_start,
                                    xml_escape(new_txt),
                                    {
                                        "id": eid,
                                        "op": op_name,
                                        "target": target_id,
                                        "from": inner.strip(),
                                        "to": new_txt,
                                        "byte_span": cls._utf8_byte_span(orig_text, text_span.open_end, text_span.close_start),
                                    },
                                )
                            else:
                                inner_tspan = SvgSpanLocator.find_first_child_span(orig_text, text_span, frozenset({"tspan"}))
                                if inner_tspan is not None and not inner_tspan.self_closing:
                                    patch_result = (
                                        inner_tspan.open_end,
                                        inner_tspan.close_start,
                                        xml_escape(new_txt),
                                        {
                                            "id": eid,
                                            "op": op_name,
                                            "target": target_id,
                                            "from": orig_text[inner_tspan.open_end : inner_tspan.close_start].strip(),
                                            "to": new_txt,
                                            "byte_span": cls._utf8_byte_span(orig_text, inner_tspan.open_end, inner_tspan.close_start),
                                        },
                                    )
                case SvgOpKind.SET_ATTR.value:
                    attr_name: str = str(raw_op.get("attribute") or raw_op.get("attr") or "fill").strip()
                    new_val: str = str(raw_op.get("to") if raw_op.get("to") is not None else raw_op.get("value") or "").strip()
                    if attr_name.lower() in FORBIDDEN_SVG_ATTRS or attr_name.lower() not in SAFE_VISUAL_ATTRS:
                        refused.append(
                            {
                                "id": eid,
                                "op": op_name,
                                "target": target_id,
                                "reason": f"attribute_not_in_safe_visual_whitelist:{attr_name}",
                            }
                        )
                        continue
                    target_span: ElementSpan = span
                    if span.tag.lower() == "g" and attr_name.lower() in {"fill", "stroke", "stroke-width", "rx", "ry"}:
                        child_shape = SvgSpanLocator.find_first_child_span(orig_text, span, _SHAPE_TAGS)
                        if child_shape is not None:
                            target_span = child_shape
                    open_slice: str = orig_text[target_span.start : target_span.open_end]
                    p_s, p_e, p_rep = cls._attr_value_patch_span(open_slice, target_span.start, attr_name, new_val)
                    patch_result = (
                        p_s,
                        p_e,
                        p_rep,
                        {
                            "id": eid,
                            "op": op_name,
                            "target": target_id,
                            "attribute": attr_name,
                            "from": orig_text[p_s:p_e],
                            "to": new_val,
                            "byte_span": cls._utf8_byte_span(orig_text, p_s, p_e),
                        },
                    )
                case SvgOpKind.REPLACE_STYLE.value:
                    prop_name: str = str(raw_op.get("property") or raw_op.get("attribute") or "fill").strip()
                    new_val = str(raw_op.get("to") if raw_op.get("to") is not None else raw_op.get("value") or "").strip()
                    if prop_name.lower() not in SAFE_VISUAL_ATTRS:
                        refused.append(
                            {
                                "id": eid,
                                "op": op_name,
                                "target": target_id,
                                "reason": f"style_property_forbidden:{prop_name}",
                            }
                        )
                        continue
                    open_slice = orig_text[span.start : span.open_end]
                    p_s, p_e, p_rep = cls._style_prop_patch_span(open_slice, span.start, prop_name, new_val)
                    patch_result = (
                        p_s,
                        p_e,
                        p_rep,
                        {
                            "id": eid,
                            "op": op_name,
                            "target": target_id,
                            "property": prop_name,
                            "from": orig_text[p_s:p_e],
                            "to": new_val,
                            "byte_span": cls._utf8_byte_span(orig_text, p_s, p_e),
                        },
                    )
                case SvgOpKind.REPLACE_NODE.value:
                    snippet: str = str(raw_op.get("markup") or raw_op.get("to") or "").strip()
                    if not snippet or f'id="{target_id}"' not in snippet and f"id='{target_id}'" not in snippet:
                        refused.append(
                            {
                                "id": eid,
                                "op": op_name,
                                "target": target_id,
                                "reason": "replace_node_must_preserve_target_id",
                            }
                        )
                        continue
                    patch_result = (
                        span.start,
                        span.end,
                        snippet,
                        {
                            "id": eid,
                            "op": op_name,
                            "target": target_id,
                            "from": orig_text[span.start : span.end][:80],
                            "to": snippet[:80],
                            "byte_span": cls._utf8_byte_span(orig_text, span.start, span.end),
                            "bytes": len(snippet.encode("utf-8")),
                        },
                    )
                case _:
                    refused.append({"id": eid, "op": op_name, "target": target_id, "reason": "unsupported_op"})
                    continue

            if patch_result is None:
                refused.append({"id": eid, "op": op_name, "target": target_id, "reason": "span_patch_unavailable"})
                continue

            p_start, p_end, new_chunk, meta_rec = patch_result
            if any(not (p_end <= ex_s or p_start >= ex_e) for ex_s, ex_e, _ in replacements):
                refused.append({"id": eid, "op": op_name, "target": target_id, "reason": "overlapping_span_conflict"})
                continue
            replacements.append((p_start, p_end, new_chunk))
            applied.append(meta_rec)
            if target_id not in changed_ids:
                changed_ids.append(target_id)

        # Apply span edits in sorted order and compute exact untouched byte conservation
        replacements.sort(key=lambda item: item[0])
        out_chunks: list[str] = []
        untouched_chunks: list[str] = []
        cursor: int = 0
        for p_start, p_end, new_chunk in replacements:
            untouched_seg: str = orig_text[cursor:p_start]
            out_chunks.append(untouched_seg)
            untouched_chunks.append(untouched_seg)
            out_chunks.append(new_chunk)
            cursor = p_end
        tail_seg: str = orig_text[cursor:]
        out_chunks.append(tail_seg)
        untouched_chunks.append(tail_seg)

        edited_text: str = "".join(out_chunks)
        untouched_joined: bytes = "".join(untouched_chunks).encode("utf-8")
        untouched_bytes_sha: str = DigestVault.bytes_digest(untouched_joined)
        byte_ratio: float = min(1.0, len(untouched_joined) / float(max(1, len(orig_bytes))))

        edited_path: Path = out_dir / edited_svg_name
        edited_bytes: bytes = edited_text.encode("utf-8")
        edited_path.write_bytes(edited_bytes)
        edited_sha: str = DigestVault.bytes_digest(edited_bytes)

        # Verify DOM integrity on edited SVG
        new_nodes, _, new_boxes = cls._collect_element_tree_info(edited_text)
        removed_ids: tuple[str, ...] = tuple(sorted(set(orig_nodes.keys()) - set(new_nodes.keys())))
        changed_set: set[str] = set(changed_ids)
        allowed_desc: set[str] = set(changed_set)
        for cid in changed_set:
            allowed_desc |= orig_desc.get(cid, set())

        unexpected: list[str] = []
        for nid, old_info in sorted(orig_nodes.items()):
            if nid in allowed_desc:
                continue
            new_info = new_nodes.get(nid)
            if new_info is None:
                continue
            # Ancestors wrapping changed elements naturally see updated itertext
            if any(cid in orig_desc.get(nid, set()) for cid in changed_set):
                continue
            if old_info["attrib"] != new_info["attrib"] or old_info["text"] != new_info["text"]:
                unexpected.append(nid)

        before_nodes_sha: str = cls._canonical_untouched_hash(orig_nodes, changed_set)
        after_nodes_sha: str = cls._canonical_untouched_hash(new_nodes, changed_set)
        nodes_bit_exact: bool = (before_nodes_sha == after_nodes_sha) and (not removed_ids) and (not unexpected)
        skip_for_preserved: set[str] = set(allowed_desc)
        for cid in changed_set:
            cinfo = orig_nodes.get(cid)
            if cinfo:
                for anc in cinfo.get("ancestors") or ():
                    skip_for_preserved.add(anc)
        preserved_ids: tuple[str, ...] = tuple(sorted(nid for nid in orig_nodes if nid not in skip_for_preserved))
        prot_snapshots: tuple[str, ...] = cls._build_node_snapshots(orig_root, protected_ids, changed_ids)

        # Render 300 DPI white RGB preview PNG & scale viewBox coordinates to actual rendered pixel space
        fig_png_path: Path = out_dir / figure_png_name
        raster_backend: str = SvgRasterizer.render_to_png(edited_path, fig_png_path)

        pw, ph = int(round(vw)), int(round(vh))
        if fig_png_path.is_file():
            if _PILImage is not None:
                try:
                    with _PILImage.open(fig_png_path) as r_im:
                        pw, ph = int(r_im.width), int(r_im.height)
                except Exception:
                    pass
            else:
                hdr: bytes = fig_png_path.read_bytes()[:24]
                if len(hdr) >= 24 and hdr[:8] == b"\x89PNG\r\n\x1a\n":
                    pw = int.from_bytes(hdr[16:20], "big")
                    ph = int.from_bytes(hdr[20:24], "big")

        sx: float = (pw / vw) if (vw > 0.0 and pw > 0) else 1.0
        sy: float = (ph / vh) if (vh > 0.0 and ph > 0) else 1.0

        def _scale_box(b: RectBox) -> RectBox:
            return RectBox(
                int(round((b.x0 - vx0) * sx)),
                int(round((b.y0 - vy0) * sy)),
                int(round((b.x1 - vx0) * sx)),
                int(round((b.y1 - vy0) * sy)),
            ).clamp(pw, ph)

        def _union_box(cid: str) -> RectBox | None:
            b_old = orig_boxes.get(cid)
            b_new = new_boxes.get(cid)
            if b_old is not None and b_new is not None:
                return RectBox(min(b_old.x0, b_new.x0), min(b_old.y0, b_new.y0), max(b_old.x1, b_new.x1), max(b_old.y1, b_new.y1))
            return b_new or b_old

        next_ver: str = f"v{parse_version_number(parent_version) + 1}"
        edit_boxes: tuple[RectBox, ...] = tuple(
            _scale_box(ub) for cid in changed_ids if (ub := _union_box(cid)) is not None
        )
        prot_boxes: tuple[RectBox, ...] = tuple(_scale_box(orig_boxes[pid]) for pid in protected_ids if pid in orig_boxes)

        return SvgSurgeryReport(
            parent_version=parent_version,
            delivered_version=next_ver,
            parent_archive_file=parent_archive_name,
            edited_svg_file=edited_svg_name,
            parent_sha256=parent_sha,
            edited_sha256=edited_sha,
            applied_edits=tuple(applied),
            refused_edits=tuple(refused),
            changed_element_ids=tuple(changed_ids),
            removed_elements=removed_ids,
            unexpected_mutations=tuple(unexpected),
            byte_preservation_ratio=byte_ratio,
            untouched_bytes_sha256=untouched_bytes_sha,
            untouched_nodes_before_sha256=before_nodes_sha,
            untouched_nodes_after_sha256=after_nodes_sha,
            untouched_nodes_bit_exact=nodes_bit_exact,
            parent_preserved_exact=parent_preserved_exact,
            raster_backend=raster_backend,
            preserved_element_ids=preserved_ids,
            protected_node_snapshots=prot_snapshots,
            edit_boxes=edit_boxes,
            protected_boxes=prot_boxes,
        )
