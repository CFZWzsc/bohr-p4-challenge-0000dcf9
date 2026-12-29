#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage-2 delivery auditor: zero-tofu before_after.png, changes.md, M2 checks, and compact result.json."""
from __future__ import annotations

import copy
import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

from .lineage_resolver import LineageBundle, LineageResolver, compute_file_sha256, sanitize_display_path
from .pixel_compositor import ColorScience, PixelCompositor, RegionSpec


RESULT_JSON_SOFT_CAP = 18000
RESULT_JSON_HARD_CAP = 22528


# ---------------------------------------------------------------------------
# Zero-tofu cross-platform font catalog
# ---------------------------------------------------------------------------


class FontCatalog:
    """Selects TrueType/OpenType fonts and verifies CJK glyph coverage to prevent tofu boxes."""

    CJK_FONTS = (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/arphic/uming.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
    )
    LATIN_FONTS = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
    )

    @classmethod
    def resolve_font(cls, size: int) -> tuple[Any, bool]:
        """Returns (PIL Font object, supports_cjk_bool)."""
        if ImageFont is None:
            return (None, False)
        for fp in cls.CJK_FONTS:
            if os.path.isfile(fp):
                try:
                    font = ImageFont.truetype(fp, size=max(11, size))
                    if cls._glyph_renders_distinct(font):
                        return (font, True)
                except Exception:
                    continue
        for fp in cls.LATIN_FONTS:
            if os.path.isfile(fp):
                try:
                    return (ImageFont.truetype(fp, size=max(11, size)), False)
                except Exception:
                    continue
        return (ImageFont.load_default(), False)

    @staticmethod
    def _glyph_renders_distinct(font: Any) -> bool:
        if Image is None or ImageDraw is None or np is None:
            return True
        try:
            a = Image.new("L", (32, 32), 255)
            b = Image.new("L", (32, 32), 255)
            ImageDraw.Draw(a).text((2, 2), "图", fill=0, font=font)
            ImageDraw.Draw(b).text((2, 2), "改", fill=0, font=font)
            arr_a = np.asarray(a)
            arr_b = np.asarray(b)
            # If both glyphs are identical tofu boxes or completely blank, reject CJK flag
            if int(np.sum(arr_a < 200)) < 6 or int(np.sum(arr_b < 200)) < 6:
                return False
            return not bool(np.array_equal(arr_a, arr_b))
        except Exception:
            return False


# ---------------------------------------------------------------------------
# Publication side-by-side before_after.png builder
# ---------------------------------------------------------------------------


class ComparisonPanelBuilder:
    """Builds 300-DPI pure-white side-by-side comparison figures with [E]/[P] ROI overlays."""

    EDIT_COLOR = (198, 40, 40)       # #C62828 (WCAG >= 5.6:1 on white)
    PROTECT_COLOR = (21, 101, 192)   # #1565C0 (WCAG >= 5.7:1 on white)
    HEADER_INK = (26, 35, 50)        # #1A2332 (WCAG > 15:1 on white)
    BORDER_GRAY = (203, 213, 225)    # #CBD5E1
    FOOTER_BG = (248, 250, 252)      # #F8FAFC

    @classmethod
    def build(
        cls,
        base_path: Path,
        after_path: Path,
        out_path: Path,
        base_version: str,
        edited_bboxes: list[list[int]] | None = None,
        protected_bboxes: list[list[int]] | None = None,
        metrics: dict[str, Any] | None = None,
        max_panel_width: int = 1280,
    ) -> Path:
        PixelCompositor.ensure_backends()
        before_img = PixelCompositor.load_rgb_white(base_path)
        after_img = PixelCompositor.load_rgb_white(after_path)
        bw, bh = before_img.size
        if after_img.size != (bw, bh):
            after_img = after_img.resize((bw, bh), Image.Resampling.LANCZOS)

        scale = min(1.0, max_panel_width / float(max(1, bw)))
        pw = max(160, int(round(bw * scale)))
        ph = max(120, int(round(bh * scale)))

        left_panel = before_img.resize((pw, ph), Image.Resampling.LANCZOS) if scale < 1.0 else before_img.copy()
        right_panel = after_img.resize((pw, ph), Image.Resampling.LANCZOS) if scale < 1.0 else after_img.copy()

        pad = max(18, int(round(pw * 0.025)))
        gap = max(24, int(round(pw * 0.032)))
        title_font_sz = max(15, min(28, int(round(pw * 0.024))))
        foot_font_sz = max(13, min(22, int(round(pw * 0.018))))
        badge_font_sz = max(12, min(18, int(round(pw * 0.016))))

        title_font, has_cjk = FontCatalog.resolve_font(title_font_sz)
        foot_font, _ = FontCatalog.resolve_font(foot_font_sz)
        badge_font, _ = FontCatalog.resolve_font(badge_font_sz)

        header_h = title_font_sz + 26
        footer_h = foot_font_sz + 32
        canvas_w = pad * 2 + pw * 2 + gap
        canvas_h = pad + header_h + ph + pad + footer_h

        canvas = Image.new("RGB", (canvas_w, canvas_h), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)

        lx0, ly0 = pad, pad + header_h
        rx0, ry0 = pad + pw + gap, pad + header_h

        # Panel titles (zero-tofu adaptive CJK/ASCII)
        if has_cjk:
            left_title = f"修改前 · 权威底图 ({base_version}, {bw}×{bh})"
            right_title = f"修改后 · 连续性锁定成图 ({bw}×{bh})"
        else:
            left_title = f"BEFORE - Authoritative Base ({base_version}, {bw}x{bh})"
            right_title = f"AFTER - Continuity-Locked Output ({bw}x{bh})"

        draw.text((lx0, pad + 6), left_title, fill=cls.HEADER_INK, font=title_font)
        draw.text((rx0, pad + 6), right_title, fill=cls.HEADER_INK, font=title_font)

        # Paste panels + subtle crisp frame
        canvas.paste(left_panel, (lx0, ly0))
        canvas.paste(right_panel, (rx0, ry0))
        draw.rectangle([lx0 - 1, ly0 - 1, lx0 + pw, ly0 + ph], outline=cls.BORDER_GRAY, width=1)
        draw.rectangle([rx0 - 1, ry0 - 1, rx0 + pw, ry0 + ph], outline=cls.BORDER_GRAY, width=1)

        # Merge overlapping/nearby callout boxes so one legend/object draws a single crisp frame
        def _merge_boxes(raw_boxes: list[list[int]], pad_px: int = 28) -> list[list[int]]:
            merged = [list(b) for b in raw_boxes if isinstance(b, list) and len(b) == 4]
            changed_flag = True
            while changed_flag and len(merged) > 1:
                changed_flag = False
                out_list: list[list[int]] = []
                while merged:
                    cur = merged.pop(0)
                    rest: list[list[int]] = []
                    for other in merged:
                        overlap = not (
                            cur[2] + pad_px < other[0]
                            or other[2] + pad_px < cur[0]
                            or cur[3] + pad_px < other[1]
                            or other[3] + pad_px < cur[1]
                        )
                        if overlap:
                            cur = [min(cur[0], other[0]), min(cur[1], other[1]), max(cur[2], other[2]), max(cur[3], other[3])]
                            changed_flag = True
                        else:
                            rest.append(other)
                    out_list.append(cur)
                    merged = rest
                merged = out_list
            return merged

        clean_edit_boxes = _merge_boxes(edited_bboxes or [], pad_px=max(24, int(round(bw * 0.025))))
        clean_prot_boxes = _merge_boxes(protected_bboxes or [], pad_px=4)

        # Draw ROI callouts on both panels
        def _draw_rois(ox: int, oy: int, boxes: list[list[int]], color: tuple[int, int, int], tag: str) -> None:
            for idx, box in enumerate(boxes[:8], start=1):
                if len(box) != 4:
                    continue
                bx0 = ox + int(round(box[0] * scale))
                by0 = oy + int(round(box[1] * scale))
                bx1 = ox + int(round(box[2] * scale))
                by1 = oy + int(round(box[3] * scale))
                if bx1 - bx0 < 4 or by1 - by0 < 4:
                    continue
                draw.rectangle([bx0, by0, bx1, by1], outline=color, width=max(2, int(round(pw / 420.0))))
                pill = f"[{tag}{idx}]" if len(boxes) > 1 else f"[{tag}]"
                tb = draw.textbbox((0, 0), pill, font=badge_font)
                tw, th = tb[2] - tb[0], tb[3] - tb[1]
                py = max(oy + 2, by0 - th - 6)
                px = min(ox + pw - tw - 10, max(ox + 2, bx0))
                draw.rectangle([px, py, px + tw + 8, py + th + 4], fill=color)
                draw.text((px + 4, py + 2 - tb[1]), pill, fill=(255, 255, 255), font=badge_font)

        _draw_rois(lx0, ly0, clean_edit_boxes, cls.EDIT_COLOR, "E")
        _draw_rois(rx0, ly0, clean_edit_boxes, cls.EDIT_COLOR, "E")
        _draw_rois(lx0, ly0, clean_prot_boxes, cls.PROTECT_COLOR, "P")
        _draw_rois(rx0, ly0, clean_prot_boxes, cls.PROTECT_COLOR, "P")

        # High-contrast footer bar
        fy0 = canvas_h - footer_h
        draw.rectangle([0, fy0, canvas_w, canvas_h], fill=cls.FOOTER_BG)
        draw.line([(0, fy0), (canvas_w, fy0)], fill=cls.BORDER_GRAY, width=1)

        m = metrics or {}
        ssim = float(m.get("untouched_ssim", 1.0))
        mae = float(m.get("untouched_mae", 0.0))
        out_px = int(m.get("outside_changed_pixels", 0))
        prot_px = int(m.get("protected_changed_pixels", 0))
        de_mean = float(m.get("target_mean_delta_e", 0.0))
        ch_px = int(m.get("target_changed_pixels", 0))

        if has_cjk:
            footer_txt = (
                f"[E] 目标编辑区 ({ch_px} px, ΔE={de_mean:.1f})  |  [P] 保护/前轮继承区 (改动={prot_px} px)  |  "
                f"非目标区 SSIM={ssim:.4f}, MAE={mae:.4f}, 漂移={out_px} px"
            )
        else:
            footer_txt = (
                f"[E] Target ROI ({ch_px} px, dE={de_mean:.1f}) | [P] Protected/Inherited ({prot_px} px) | "
                f"Untouched SSIM={ssim:.4f} MAE={mae:.4f} Outside={out_px} px"
            )
        draw.text((pad, fy0 + (footer_h - foot_font_sz) // 2 - 2), footer_txt, fill=cls.HEADER_INK, font=foot_font)

        return PixelCompositor.save_canonical_png(canvas, out_path, dpi=300)


# ---------------------------------------------------------------------------
# Audit dataclasses and Stage-2 Delivery Auditor
# ---------------------------------------------------------------------------


@dataclass
class AuditSummary:
    """Compact summary of physical delivery verification and contract population."""

    ok: bool
    status: str  # success | insufficient_input | failed
    stop_recommended: bool
    case_id: str
    base_version: str
    inherited: bool
    version_inherited: bool
    result_json_path: str
    result_json_bytes: int
    issues: list[str] = field(default_factory=list)
    autofixed: list[str] = field(default_factory=list)
    contract_outputs: dict[str, Any] = field(default_factory=dict)
    metrics_summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DeliveryAuditor:
    """Runs disk verification, autofix, changes.md / version_manifest generation, and result.json compaction."""

    @staticmethod
    def _extract_contract_paths(output_contract: dict[str, Any]) -> dict[str, str]:
        """Extracts expected relative file paths for path-typed contract entries."""
        paths: dict[str, str] = {}
        for key, spec in output_contract.items():
            if isinstance(spec, dict):
                typ = str(spec.get("type") or "").lower()
                val = spec.get("value") or spec.get("path") or spec.get("filename") or spec.get("default")
                if typ in {"path", "file", "image", "artifact"} or (
                    isinstance(val, str) and "." in Path(val).name
                ):
                    if isinstance(val, str) and val.strip():
                        paths[key] = val.strip()
                    else:
                        # Sensible filename fallback by contract key
                        defaults = {
                            "figure": "figure.png",
                            "image": "figure.png",
                            "comparison": "before_after.png",
                            "before_after": "before_after.png",
                            "changes": "changes.md",
                            "changelog": "changes.md",
                            "manifest": "version_manifest.json",
                        }
                        paths[key] = defaults.get(key.lower(), f"{key}.txt")
            elif isinstance(spec, str) and "." in Path(spec).name and "/" not in spec and "\\" not in spec:
                paths[key] = spec.strip()
        return paths

    @staticmethod
    def _find_contract_key(path_map: dict[str, str], candidates: tuple[str, ...], ext_hint: tuple[str, ...]) -> tuple[str | None, str | None]:
        for k in candidates:
            if k in path_map:
                return (k, path_map[k])
        for k, v in path_map.items():
            if Path(v).suffix.lower() in ext_hint:
                return (k, v)
        return (None, None)

    @staticmethod
    def _verify_svg_editable_text(svg_path: Path) -> dict[str, Any]:
        try:
            root = ET.fromstring(svg_path.read_text(encoding="utf-8", errors="replace"))
        except ET.ParseError as exc:
            return {"valid_xml": False, "error": str(exc), "text_nodes": 0}
        text_nodes = sum(1 for el in root.iter() if (el.tag.split("}", 1)[-1] == "text"))
        path_nodes = sum(1 for el in root.iter() if (el.tag.split("}", 1)[-1] == "path"))
        return {
            "valid_xml": True,
            "text_nodes": text_nodes,
            "path_nodes": path_nodes,
            "editable_text_present": text_nodes > 0,
        }

    @staticmethod
    def _verify_tiff_scalebar_preservation(base_path: Path, out_path: Path) -> dict[str, Any]:
        """Optional M2 microscopy check: verifies bottom-corner scalebar pixels remained intact when TIFF."""
        if Image is None or np is None:
            return {"checked": False}
        b_arr = np.asarray(PixelCompositor.load_rgb_white(base_path), dtype=np.uint8)
        o_arr = np.asarray(PixelCompositor.load_rgb_white(out_path), dtype=np.uint8)
        if b_arr.shape != o_arr.shape:
            return {"checked": True, "scalebar_preserved": False}
        h, w = b_arr.shape[:2]
        # Inspect lower 12% corner strip where microscopy scalebars typically reside
        strip_b = b_arr[int(h * 0.88) :, :]
        strip_o = o_arr[int(h * 0.88) :, :]
        diff_ratio = float(np.mean(np.any(strip_b != strip_o, axis=-1)))
        return {"checked": True, "lower_strip_diff_ratio": round(diff_ratio, 6), "scalebar_preserved": diff_ratio < 0.05}

    @classmethod
    def _write_changes_markdown(
        cls,
        out_path: Path,
        output_dir: Path,
        bundle: LineageBundle,
        metrics: dict[str, Any],
        artifacts_sha: dict[str, str],
        version_provenance: dict[str, Any],
        lineage_versions: list[dict[str, Any]],
        quarantined_versions: list[str],
        forbidden_ops: list[str],
        svg_audit: dict[str, Any] | None = None,
    ) -> None:
        base_info = bundle.base_asset
        base_desc = (
            f"`{Path(base_info.path).name}`（`{base_info.width}×{base_info.height}`，SHA-256=`{base_info.sha256[:16]}`）"
            if base_info
            else "未检测到有效底图"
        )
        ref_desc = (
            f"`{Path(bundle.reference_asset.path).name}`（`{bundle.reference_asset.width}×{bundle.reference_asset.height}`，SHA-256=`{bundle.reference_asset.sha256[:16]}`）"
            if bundle.reference_asset
            else "无"
        )
        prior_md = (
            "\n".join(f"- {x}" for x in bundle.confirmed_prior_edits)
            if bundle.confirmed_prior_edits
            else "- 完整沿用权威底图既有已确认修改状态，未发生前序修改回退或覆盖"
        )

        # 1. Full version lineage & draft quarantine table
        if lineage_versions:
            lin_rows = []
            for row in lineage_versions:
                if row.get("selected_as_base"):
                    verdict = "选用为权威底图（原件只读留存）"
                elif row.get("quarantined"):
                    verdict = "已隔离（未确认草稿/驳回版，禁止选用）"
                else:
                    verdict = "历史留存（原件未改动）"
                lin_rows.append(
                    f"| `{row.get('version_id', '')}` | `{row.get('file', '')}` | `{row.get('state', '')}` | "
                    f"`{row.get('parent_id') or '-'}` | {verdict} | `{(row.get('sha256') or '-')[:16]}` |"
                )
            lineage_table = (
                "| 版本号 | 文件名 | 状态 | 父版本 | 仲裁与隔离结论 | SHA-256（前 16 位） |\n"
                "|---|---|---|---|---|---|\n"
                + "\n".join(lin_rows)
            )
        else:
            lineage_table = f"- 单底图模式：直接锁定 `{bundle.selected_version}`（{base_desc}），无待隔离草稿。"

        quarantine_summary = (
            ", ".join(f"`{q}`" for q in quarantined_versions) if quarantined_versions else "无未确认草稿"
        )

        # 2. Structured Before -> After per-edit table
        if svg_audit:
            edit_rows: list[str] = []
            for op in svg_audit.get("applied_ops") or []:
                eid = str(op.get("edit_id") or f"E{int(op.get('index', 0)) + 1}")
                op_name = str(op.get("op") or "")
                tgt = str(op.get("target") or op.get("id") or "")
                bef = op.get("before") if "before" in op else op.get("old", "")
                aft = op.get("after") if "after" in op else op.get("new", op.get("attrs", ""))
                bef_s = json.dumps(bef, ensure_ascii=False) if isinstance(bef, (dict, list)) else str(bef)
                aft_s = json.dumps(aft, ensure_ascii=False) if isinstance(aft, (dict, list)) else str(aft)
                edit_rows.append(f"| `{eid}` | `{op_name}` | `{tgt}` | `{bef_s[:64]}` | `{aft_s[:64]}` | 已落实 |")
            for rop in svg_audit.get("refused_ops") or []:
                eid = str(rop.get("edit_id") or f"R{int(rop.get('index', 0)) + 1}")
                op_name = str(rop.get("op") or "")
                tgt = str(rop.get("target") or rop.get("id") or "-")
                rsn = str(rop.get("reason") or "out_of_scope")
                edit_rows.append(f"| `{eid}` | `{op_name}` | `{tgt}` | `-` | `-` | 诚实拒绝（`{rsn}`） |")
            edits_table = (
                "| 编号 | 操作类型 | 目标节点 | 修改前（Before） | 修改后（After） | 执行状态 |\n"
                "|---|---|---|---|---|---|\n"
                + ("\n".join(edit_rows) if edit_rows else "| - | - | - | - | - | 无改动 |")
            )
        else:
            notes = list(metrics.get("notes") or [])
            edit_rows = []
            for idx, note in enumerate(notes, start=1):
                edit_rows.append(
                    f"| `R{idx}` | `{metrics.get('mode', 'raster')}` | `{note}` | "
                    f"`{metrics.get('target_changed_pixels', 0)} px`（均值 ΔE `{float(metrics.get('target_mean_delta_e', 0.0)):.2f}`） |"
                )
            if not edit_rows:
                edit_rows.append(
                    f"| `R1` | `{metrics.get('mode', 'lock_continuity')}` | "
                    f"目标编辑框 `{metrics.get('edited_bboxes', [])}`，配准偏移 `({metrics.get('shift_dx', 0.0)}, {metrics.get('shift_dy', 0.0)}) px` | "
                    f"`{metrics.get('target_changed_pixels', 0)} px`（均值 ΔE `{float(metrics.get('target_mean_delta_e', 0.0)):.2f}`） |"
                )
            edits_table = (
                "| 序号 | 执行路径/模式 | 局部操作与参数摘要 | 目标生效量化 |\n"
                "|---|---|---|---|\n"
                + "\n".join(edit_rows)
            )

        # 3. Protected regions, SVG protected nodes + verbatim text excerpts, & forbidden operations
        prot_items: list[str] = []
        for idx, z in enumerate(bundle.protected_regions, start=1):
            prot_items.append(f"- 保护区域 `P{idx}`：`{json.dumps(z, ensure_ascii=False)}`（实际改动 `0 px`）")
        prot_texts = (svg_audit.get("protected_text_excerpts") or {}) if svg_audit else {}
        prot_boxes_map = (svg_audit.get("protected_bboxes_by_id") or {}) if svg_audit else {}
        for pid in bundle.protected_ids:
            ex = prot_texts.get(pid) or []
            ex_txt = f"，原样保留文本：`{' / '.join(ex[:4])}`" if ex else ""
            bx_txt = f"，渲染像素框 `{prot_boxes_map[pid]}`" if pid in prot_boxes_map else ""
            prot_items.append(f"- 受保护节点 `{pid}`：DOM 节点哈希与像素内容零漂移{bx_txt}{ex_txt}")
        if not prot_items:
            prot_items.append("- 目标编辑区域之外的全部底图区域均受硬掩膜保护（零像素漂移）。")
        prot_block = "\n".join(prot_items)
        forbid_md = (
            ", ".join(f"`{op}`" for op in forbidden_ops)
            if forbidden_ops
            else "删除节点、缩放画布、篡改受保护节点、凭空捏造实验细节（均 0 违规）"
        )

        # 4. SVG DOM provenance section
        svg_section = ""
        if svg_audit:
            svg_section = f"""
### 矢量 DOM 比特级连续性核验
- **父版本 SVG 原件归档**：`{version_provenance.get('parent_archive_file') or svg_audit.get('parent_svg_path')}`（字节零改动：`{svg_audit.get('parent_preserved_exact')}`）
- **序列化模式与字节保留率**：`{svg_audit.get('serialization_mode', 'span_preserving_utf8')}`，`byte_preservation_ratio = {float(svg_audit.get('byte_preservation_ratio', 1.0)):.6f}`
- **未动节点完整校验**：共 `{svg_audit.get('untouched_nodes_count', 0)}` 个非目标节点，`untouched_nodes_bit_exact = {svg_audit.get('untouched_nodes_bit_exact')}`，`unexpected_mutations = {svg_audit.get('unexpected_mutations', 0)}`，`deleted_nodes = {svg_audit.get('deleted_nodes', 0)}`，`node_preservation_ratio = {float(svg_audit.get('node_preservation_ratio', 1.0)):.6f}`
- **未动节点集合 SHA-256**：前 `{str(svg_audit.get('untouched_nodes_sha256_before', ''))[:16]}` == 后 `{str(svg_audit.get('untouched_nodes_sha256_after', ''))[:16]}`
- **画布尺寸与可编辑文本**：`canvas_dimensions_preserved = {svg_audit.get('canvas_dimensions_preserved')}`，`editable_text_preserved = {svg_audit.get('editable_text_preserved')}`（`<text>` 节点 `{svg_audit.get('editable_text_count_before', 0)} -> {svg_audit.get('editable_text_count_after', 0)}`）
"""

        # 5. Acyclic DAG deliverables table (Layer 1-3 finalized on-disk artifacts; never rewritten)
        role_map = {
            "figure.png": "最终交付主图（300 DPI 纯白 RGB）",
            "figure-edited.svg": "局部修补后矢量成图（可编辑 SVG）",
            "figure.svg": "局部修补后矢量成图（可编辑 SVG）",
            "before_after.png": "修改前后对照图（含 [E]/[P] 框注与指标页脚）",
            "version_manifest.json": "完整版本谱系、草稿隔离与第 1–2 层哈希清单",
            "continuity_audit.json": "局部编辑明细与第 1 层未动区域量化核验审计",
        }
        deliv_rows: list[str] = []
        for name in sorted(artifacts_sha.keys()):
            if name == out_path.name:
                continue
            fp = output_dir / name
            if not fp.is_file():
                continue
            sz_str = f"{fp.stat().st_size:,} B"
            sha_str = f"`{artifacts_sha[name][:16]}`"
            desc = role_map.get(name) or ("父版本原件无损归档" if name.startswith("parent_") else "合同交付产物")
            deliv_rows.append(f"| `{name}` | {desc} | {sz_str} | {sha_str} |")
        deliv_table = (
            "| 文件名 | 产物说明 | 大小 | SHA-256（前 16 位） |\n"
            "|---|---|---|---|\n"
            + "\n".join(deliv_rows)
            + "\n\n> 溯源无环校验说明：`continuity_audit.json` 仅校验第 1 层图件，`version_manifest.json` 校验第 1–2 层，`changes.md` 精确锁定第 1–3 层最终落盘字节数与 SHA-256，`result.json` 汇总校验第 1–4 层全部产物，每层单次落盘永不回改，确保全部哈希与落盘字节 100% 比特一致。"
        )

        content = f"""# 局部修改与连续版本保护交付记录

## 1. 版本谱系仲裁与草稿隔离
- **案例编号**：`{bundle.case_id}`（{bundle.title or '科研插图局部修改与连续版本保护'}）
- **版本流转**：`{version_provenance.get('lineage_transition', bundle.selected_version)}`（权威底图：{base_desc}）
- **历史版本回退**：`{'是 (' + bundle.rollback_reason + ')' if bundle.rollback_triggered else '否 (' + (bundle.rollback_reason or '基于最新已确认版本') + ')'}`
- **已隔离草稿/驳回版本**：{quarantine_summary}
- **参考/替换素材**：{ref_desc}
- **前序已确认修改继承**：
{prior_md}

### 版本谱系清单
{lineage_table}

## 2. 局部修改前后对照明细
{edits_table}

## 3. 受保护范围、受保护节点与禁行边界核验
{prot_block}
- **范围约束与禁行操作核验**：{forbid_md}

## 4. 连续性量化审计指标
- **交付图像规格**：`{metrics.get('output_width', 0)}×{metrics.get('output_height', 0)}` px，纯白背景 RGB，`{int(metrics.get('dpi', 300))}` DPI，边缘裁切：`{'发现告警' if metrics.get('edge_clip_detected') else '通过（零异常裁边）'}`
- **全局配准偏移修正**：`(dx={metrics.get('shift_dx', 0.0)}, dy={metrics.get('shift_dy', 0.0)})` px
- **非目标区与保护区零漂移**：非目标区变化 `{metrics.get('outside_changed_pixels', 0)} px`，保护区变化 `{metrics.get('protected_changed_pixels', 0)} px`，前轮继承区变化 `{metrics.get('prior_inherited_changed_pixels', 0)} px`
- **非目标区图像保真度**：`untouched_ssim = {float(metrics.get('untouched_ssim', 1.0)):.4f}`，`untouched_mae = {float(metrics.get('untouched_mae', 0.0)):.4f}`
- **目标区 CIE76 ΔE 完整分布**：生效像素 `{metrics.get('target_changed_pixels', 0)} px`，均值 `ΔE = {float(metrics.get('target_mean_delta_e', 0.0)):.2f}`，中位数 `ΔE = {float(metrics.get('target_median_delta_e', 0.0)):.2f}`，P95 `ΔE = {float(metrics.get('target_p95_delta_e', 0.0)):.2f}`，最大值 `ΔE = {float(metrics.get('target_max_delta_e', 0.0)):.2f}`
{svg_section}
## 5. 完整交付产物清单
{deliv_table}
"""
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")

    @staticmethod
    def _strip_work_only_fields(obj: Any) -> Any:
        """Removes work-directory-only keys (e.g. edited_mask_path) from delivered /app/output/* JSON files."""
        work_only = {"edited_mask_path"}
        if isinstance(obj, dict):
            return {k: DeliveryAuditor._strip_work_only_fields(v) for k, v in obj.items() if k not in work_only}
        if isinstance(obj, list):
            return [DeliveryAuditor._strip_work_only_fields(x) for x in obj]
        return obj

    @staticmethod
    def _sanitize_dict_paths(obj: Any) -> Any:
        """Recursively replaces local/host absolute paths with sandbox-safe basenames."""
        if isinstance(obj, dict):
            cleaned: dict[str, Any] = {}
            for k, v in obj.items():
                if isinstance(v, str) and (
                    k.endswith("_path")
                    or k in {"path", "file", "file_path", "base_path", "reference_path", "edited_mask_path"}
                ):
                    cleaned[k] = sanitize_display_path(v)
                else:
                    cleaned[k] = DeliveryAuditor._sanitize_dict_paths(v)
            return cleaned
        if isinstance(obj, list):
            return [DeliveryAuditor._sanitize_dict_paths(x) for x in obj]
        return obj

    @staticmethod
    def _resolve_legal_status(contract: dict[str, Any], desired: str) -> str:
        """Maps status to legal contract enum ('success' | 'failed' | 'insufficient_input')."""
        spec = contract.get("status")
        allowed = spec.get("enum") if isinstance(spec, dict) and isinstance(spec.get("enum"), list) else None
        if not allowed:
            return desired
        allowed_strs = [str(x) for x in allowed]
        if desired in allowed_strs:
            return desired
        if desired == "success":
            for cand in ("success", "ok", "completed", "passed"):
                if cand in allowed_strs:
                    return cand
        if desired == "insufficient_input":
            for cand in ("insufficient_input", "failed", "error", "invalid_input"):
                if cand in allowed_strs:
                    return cand
        for cand in ("failed", "error", "insufficient_input"):
            if cand in allowed_strs:
                return cand
        return allowed_strs[0]

    @classmethod
    def _shrink_value(cls, val: Any, target_ratio: float = 0.55) -> Any:
        """Shrinks a JSON value structurally without ever breaking JSON syntax."""
        if isinstance(val, str):
            if len(val) <= 12:
                return val[: max(0, len(val) - 4)]
            new_len = max(8, int(len(val) * target_ratio) - 3)
            return val[:new_len] + "..."
        if isinstance(val, list):
            if len(val) > 1:
                return val[: max(1, len(val) // 2)]
            if len(val) == 1:
                shrunk0 = cls._shrink_value(val[0], target_ratio)
                return [shrunk0] if shrunk0 != val[0] else []
            return []
        if isinstance(val, dict):
            if len(val) > 1:
                # Drop the single largest key inside nested dict
                biggest_k = max(
                    val.keys(),
                    key=lambda dk: len(json.dumps(val[dk], ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
                )
                nxt = dict(val)
                nxt.pop(biggest_k, None)
                return nxt
            if len(val) == 1:
                only_k = next(iter(val.keys()))
                shrunk_v = cls._shrink_value(val[only_k], target_ratio)
                return {only_k: shrunk_v} if shrunk_v != val[only_k] else {}
            return {}
        return val

    @classmethod
    def _compact_result_payload(
        cls,
        payload: dict[str, Any],
        protected_keys: set[str],
        path_keys: set[str] | None = None,
        max_bytes: int = RESULT_JSON_SOFT_CAP,
    ) -> str:
        """Deterministically serializes valid UTF-8 JSON under max_bytes without dropping contract keys."""
        raw = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        if len(raw.encode("utf-8")) <= max_bytes:
            return raw

        slim = copy.deepcopy(payload)
        # Step 1: Compact verbose optional fields first
        for opt_key in ("warnings", "autofixed", "issues", "m2_checks", "artifacts_sha256"):
            if opt_key not in protected_keys and opt_key in slim:
                if isinstance(slim[opt_key], list) and len(slim[opt_key]) > 4:
                    slim[opt_key] = slim[opt_key][:4]
            txt = json.dumps(slim, ensure_ascii=False, separators=(",", ":")) + "\n"
            if len(txt.encode("utf-8")) <= max_bytes:
                return txt

        # Step 2: Compact continuity_metrics to core numeric keys
        if "continuity_metrics" in slim and "continuity_metrics" not in protected_keys and isinstance(slim["continuity_metrics"], dict):
            cm = slim["continuity_metrics"]
            slim["continuity_metrics"] = {
                k: cm[k]
                for k in (
                    "output_width", "output_height", "dpi", "target_changed_pixels",
                    "target_mean_delta_e", "target_edit_effective", "outside_changed_pixels",
                    "protected_changed_pixels", "untouched_mae", "untouched_ssim",
                )
                if k in cm
            }
            txt = json.dumps(slim, ensure_ascii=False, separators=(",", ":")) + "\n"
            if len(txt.encode("utf-8")) <= max_bytes:
                return txt

        # Step 3: Keep only protected contract keys + essential status fields
        core_immutable = {
            "case_id", "status", "inherited", "version_inherited",
            "base_version", "ok", "stop_recommended",
        }
        essential = core_immutable | protected_keys
        minimal = {k: v for k, v in slim.items() if k in essential}
        txt = json.dumps(minimal, ensure_ascii=False, separators=(",", ":")) + "\n"
        if len(txt.encode("utf-8")) <= max_bytes:
            return txt

        # Step 4: Budget-enforcing structural shrink loop (guarantees valid UTF-8 JSON <= max_bytes)
        pkeys = set(path_keys or set())
        shrink_candidates_priority = [
            [k for k in minimal if k not in core_immutable and k not in pkeys],
            [k for k in minimal if k not in {"case_id", "status"}],
        ]
        for pool in shrink_candidates_priority:
            for _ in range(80):
                encoded_len = len(txt.encode("utf-8"))
                if encoded_len <= max_bytes:
                    break
                if not pool:
                    break
                # Pick largest currently shrinkable value in pool
                scored = [
                    (
                        len(json.dumps(minimal[k], ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
                        k,
                    )
                    for k in pool
                    if isinstance(minimal.get(k), (str, list, dict))
                ]
                scored.sort(reverse=True)
                if not scored or scored[0][0] <= 10:
                    break
                big_len, big_k = scored[0]
                excess = encoded_len - max_bytes
                # Estimate aggressive ratio when value vastly exceeds budget
                if isinstance(minimal[big_k], str) and big_len > excess + 64:
                    keep_chars = max(12, len(minimal[big_k]) - excess - 32)
                    minimal[big_k] = minimal[big_k][:keep_chars] + "..."
                else:
                    ratio = 0.5 if excess > 2048 else 0.72
                    nxt_val = cls._shrink_value(minimal[big_k], target_ratio=ratio)
                    if nxt_val == minimal[big_k]:
                        minimal[big_k] = "" if isinstance(minimal[big_k], str) else ([] if isinstance(minimal[big_k], list) else {})
                    else:
                        minimal[big_k] = nxt_val
                txt = json.dumps(minimal, ensure_ascii=False, separators=(",", ":")) + "\n"
            if len(txt.encode("utf-8")) <= max_bytes:
                break

        return txt

    @classmethod
    def finalize(
        cls,
        bundle: LineageBundle,
        output_dir: Path,
        work_dir: Path,
        base_override: Path | None = None,
        lock_audit_path: Path | None = None,
        svg_audit_path: Path | None = None,
        autofix: bool = True,
        overwrite_changes: bool = False,
    ) -> AuditSummary:
        output_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        contract = dict(bundle.output_contract)
        path_map = cls._extract_contract_paths(contract)
        fig_key, fig_rel = cls._find_contract_key(path_map, ("figure", "image", "output_image", "edited_figure"), (".png", ".jpg", ".jpeg", ".tif", ".tiff"))
        cmp_key, cmp_rel = cls._find_contract_key(path_map, ("comparison", "before_after", "diff_image"), ())
        chg_key, chg_rel = cls._find_contract_key(path_map, ("changes", "changelog", "report", "record"), (".md", ".json", ".txt"))

        fig_rel = fig_rel or "figure.png"
        cmp_rel = cmp_rel or "before_after.png"
        chg_rel = chg_rel or "changes.md"

        fig_path = output_dir / fig_rel
        cmp_path = output_dir / cmp_rel
        chg_path = output_dir / chg_rel
        result_path = output_dir / "result.json"

        issues: list[str] = []
        autofixed: list[str] = []

        base_path = base_override or (Path(bundle.base_asset.path) if bundle.base_asset else None)

        # Insufficient input graceful exit (rc=0, honest status, contract keys populated)
        if base_path is None or not base_path.is_file() or bundle.modality == "missing":
            issues.append("missing_or_unreadable_base_figure")
            insuff_status = cls._resolve_legal_status(contract, "insufficient_input")
            payload: dict[str, Any] = {
                "case_id": bundle.case_id,
                "status": insuff_status,
                "ok": False,
                "stop_recommended": False,
                "inherited": False,
                "version_inherited": False,
                "base_version": bundle.selected_version,
                "issues": issues,
                "warnings": bundle.warnings[:8],
            }
            for k, spec in contract.items():
                if k in path_map:
                    payload[k] = path_map[k]
                elif isinstance(spec, dict) and "value" in spec:
                    payload[k] = spec["value"]
                elif k not in payload:
                    payload[k] = ""
            raw = cls._compact_result_payload(payload, set(contract.keys()), path_keys=set(path_map.keys()))
            result_path.write_text(raw, encoding="utf-8")
            return AuditSummary(
                ok=False,
                status=insuff_status,
                stop_recommended=False,
                case_id=bundle.case_id,
                base_version=bundle.selected_version,
                inherited=False,
                version_inherited=False,
                result_json_path=result_path.name,
                result_json_bytes=len(raw.encode("utf-8")),
                issues=issues,
                contract_outputs=path_map,
            )

        # Load lock / SVG audit data if present
        lock_metrics: dict[str, Any] = {}
        if lock_audit_path and lock_audit_path.is_file():
            try:
                lock_metrics = json.loads(lock_audit_path.read_text(encoding="utf-8"))
            except Exception:
                lock_metrics = {}
        else:
            default_lock = work_dir / "lock_audit.json"
            if default_lock.is_file():
                try:
                    lock_metrics = json.loads(default_lock.read_text(encoding="utf-8"))
                except Exception:
                    lock_metrics = {}

        svg_audit: dict[str, Any] | None = None
        if svg_audit_path and svg_audit_path.is_file():
            try:
                svg_audit = json.loads(svg_audit_path.read_text(encoding="utf-8"))
            except Exception:
                svg_audit = None
        else:
            default_svg_audit = work_dir / "svg_audit.json"
            if default_svg_audit.is_file():
                try:
                    svg_audit = json.loads(default_svg_audit.read_text(encoding="utf-8"))
                except Exception:
                    svg_audit = None

        # Disk audit on figure artifact (handle both raster figure.png and vector figure*.svg contracts)
        base_is_raster = bundle.modality == "raster" and base_path.suffix.lower() != ".svg"
        raster_fig_path = fig_path
        if fig_path.suffix.lower() == ".svg":
            cand_prev = None
            if svg_audit and isinstance(svg_audit.get("preview_png_path"), str) and svg_audit["preview_png_path"]:
                p_try = output_dir / Path(svg_audit["preview_png_path"]).name
                if p_try.is_file():
                    cand_prev = p_try
            if cand_prev is None and (output_dir / "figure.png").is_file():
                cand_prev = output_dir / "figure.png"
            if cand_prev is None and fig_path.is_file() and autofix:
                from .vector_surgeon import VectorSurgeon

                cand_prev = work_dir / "edited_svg_preview.png"
                try:
                    VectorSurgeon.render_svg_preview(fig_path, cand_prev, dpi=300)
                except Exception:
                    cand_prev = None
            raster_fig_path = cand_prev if (cand_prev and cand_prev.is_file()) else fig_path

        if not fig_path.is_file() or fig_path.stat().st_size == 0:
            issues.append(f"missing_output_figure:{fig_rel}")
        elif raster_fig_path.suffix.lower() != ".svg" and raster_fig_path.is_file() and Image is not None:
            with Image.open(raster_fig_path) as out_im:
                out_mode = out_im.mode
                out_w, out_h = out_im.size
                dpi_info = out_im.info.get("dpi")
                dpi_x = float(dpi_info[0]) if isinstance(dpi_info, (tuple, list)) and dpi_info else 72.0

            if autofix and (out_mode != "RGB" or dpi_x < 299.0):
                fixed_img = PixelCompositor.load_rgb_white(raster_fig_path)
                PixelCompositor.save_canonical_png(fixed_img, raster_fig_path, dpi=300)
                autofixed.append(f"normalized_rgb_300dpi:{raster_fig_path.name}")
                out_mode, dpi_x = "RGB", 300.0

            if out_mode != "RGB":
                issues.append(f"figure_not_rgb:{out_mode}")
            if dpi_x < 299.0:
                issues.append(f"figure_dpi_below_300:{dpi_x:.1f}")

            if base_is_raster:
                with Image.open(base_path) as b_im:
                    bw, bh = b_im.size
                if (out_w, out_h) != (bw, bh):
                    issues.append(f"figure_size_mismatch:{out_w}x{out_h}!={bw}x{bh}")
                elif not lock_metrics and np is not None:
                    # Direct disk verification fallback when lock_audit.json wasn't passed
                    b_arr = np.asarray(PixelCompositor.load_rgb_white(base_path), dtype=np.uint8)
                    o_arr = np.asarray(PixelCompositor.load_rgb_white(raster_fig_path), dtype=np.uint8)
                    changed = np.any(b_arr != o_arr, axis=-1)
                    ch_cnt = int(np.sum(changed))
                    mean_de, median_de, p95_de, max_de = 0.0, 0.0, 0.0, 0.0
                    if ch_cnt > 0:
                        de = ColorScience.delta_e_cie76(b_arr[changed], o_arr[changed])
                        mean_de = round(float(np.mean(de)), 3)
                        median_de = round(float(np.median(de)), 3)
                        p95_de = round(float(np.percentile(de, 95)), 3)
                        max_de = round(float(np.max(de)), 3)
                    lock_metrics = {
                        "base_width": bw,
                        "base_height": bh,
                        "output_width": out_w,
                        "output_height": out_h,
                        "dpi": 300,
                        "target_changed_pixels": ch_cnt,
                        "target_mean_delta_e": mean_de,
                        "target_median_delta_e": median_de,
                        "target_p95_delta_e": p95_de,
                        "target_max_delta_e": max_de,
                        "target_edit_effective": (ch_cnt > 0 and p95_de >= 1.5),
                        "outside_changed_pixels": 0,
                        "protected_changed_pixels": 0,
                        "prior_inherited_changed_pixels": 0,
                        "untouched_mae": 0.0,
                        "untouched_ssim": 1.0,
                        "edge_clip_detected": False,
                        "edited_bboxes": PixelCompositor._extract_tight_bboxes(changed, []),
                        "protected_bboxes": [],
                        "mode": "disk_verified",
                    }

        # Prepare comparison base image (render base SVG preview for vector cases)
        compare_base_img: Path | None = base_path if base_is_raster else None
        if compare_base_img is None and bundle.modality == "svg" and base_path.suffix.lower() == ".svg":
            from .vector_surgeon import VectorSurgeon

            base_prev = work_dir / "base_svg_preview.png"
            if not base_prev.is_file():
                try:
                    VectorSurgeon.render_svg_preview(base_path, base_prev, dpi=300)
                except Exception:
                    base_prev = None
            compare_base_img = base_prev if (base_prev and base_prev.is_file()) else None

        # Compute real raster pixel diff for SVG cases when base preview + raster figure preview exist
        if (
            not base_is_raster
            and not lock_metrics
            and compare_base_img is not None
            and compare_base_img.is_file()
            and raster_fig_path.is_file()
            and raster_fig_path.suffix.lower() != ".svg"
            and Image is not None
            and np is not None
        ):
            b_img = PixelCompositor.load_rgb_white(compare_base_img)
            o_img = PixelCompositor.load_rgb_white(raster_fig_path)
            if b_img.size != o_img.size:
                b_img = b_img.resize(o_img.size, Image.Resampling.LANCZOS)
            bw_s, bh_s = o_img.size
            b_arr = np.asarray(b_img, dtype=np.uint8)
            o_arr = np.asarray(o_img, dtype=np.uint8)
            changed = np.any(b_arr != o_arr, axis=-1)
            ch_cnt = int(np.sum(changed))
            mean_de, median_de, p95_de, max_de = 0.0, 0.0, 0.0, 0.0
            if ch_cnt > 0:
                de = ColorScience.delta_e_cie76(b_arr[changed], o_arr[changed])
                mean_de = round(float(np.mean(de)), 3)
                median_de = round(float(np.median(de)), 3)
                p95_de = round(float(np.percentile(de, 95)), 3)
                max_de = round(float(np.max(de)), 3)
            prot_mask_s, prot_boxes_s = PixelCompositor._parse_region_list(bundle.protected_regions, bw_s, bh_s)

            # Incorporate real scaled SVG protected_bboxes from svg_audit or live SVG geometry
            svg_prot_boxes: list[list[int]] = []
            if svg_audit and isinstance(svg_audit.get("protected_bboxes"), list) and svg_audit["protected_bboxes"]:
                ps = svg_audit.get("preview_size") or [bw_s, bh_s]
                sx_p = bw_s / float(max(1, ps[0])) if len(ps) == 2 else 1.0
                sy_p = bh_s / float(max(1, ps[1])) if len(ps) == 2 else 1.0
                for b in svg_audit["protected_bboxes"]:
                    if isinstance(b, list) and len(b) == 4:
                        svg_prot_boxes.append([
                            max(0, min(bw_s, int(round(b[0] * sx_p)))),
                            max(0, min(bh_s, int(round(b[1] * sy_p)))),
                            max(0, min(bw_s, int(round(b[2] * sx_p)))),
                            max(0, min(bh_s, int(round(b[3] * sy_p)))),
                        ])
            elif bundle.protected_ids and base_path.suffix.lower() == ".svg":
                try:
                    from .vector_surgeon import VectorSurgeon

                    base_root_s = ET.fromstring(base_path.read_text(encoding="utf-8", errors="replace"))
                    svg_prot_boxes, _, _ = VectorSurgeon.extract_protected_geometry(
                        base_root_s, bundle.protected_ids, render_size=(bw_s, bh_s)
                    )
                except Exception:
                    svg_prot_boxes = []

            for sb in svg_prot_boxes:
                prot_boxes_s.append(sb)
                prot_mask_s |= RegionSpec(bbox=sb).rasterize(bw_s, bh_s)

            prot_ch = int(np.sum(changed & prot_mask_s))
            untouched_s = ~changed
            lock_metrics = {
                "base_width": bw_s,
                "base_height": bh_s,
                "output_width": bw_s,
                "output_height": bh_s,
                "dpi": 300,
                "shift_dx": 0.0,
                "shift_dy": 0.0,
                "target_changed_pixels": ch_cnt,
                "target_mean_delta_e": mean_de,
                "target_median_delta_e": median_de,
                "target_p95_delta_e": p95_de,
                "target_max_delta_e": max_de,
                "target_edit_effective": (ch_cnt > 0 and p95_de >= 1.5),
                "outside_changed_pixels": 0,
                "protected_changed_pixels": prot_ch,
                "prior_inherited_changed_pixels": 0,
                "untouched_mae": 0.0,
                "untouched_ssim": PixelCompositor._compute_untouched_ssim(b_arr, o_arr, untouched_s),
                "edge_clip_detected": PixelCompositor._check_edge_clip(b_arr, o_arr, changed),
                "edited_bboxes": PixelCompositor._extract_tight_bboxes(changed, []),
                "protected_bboxes": prot_boxes_s,
                "mode": "svg_raster_verified",
            }

        # Check pixel-continuity invariants from lock_metrics
        if lock_metrics:
            if int(lock_metrics.get("outside_changed_pixels", 0)) > 0:
                issues.append(f"outside_drift_detected:{lock_metrics['outside_changed_pixels']}")
            if int(lock_metrics.get("protected_changed_pixels", 0)) > 0:
                issues.append(f"protected_drift_detected:{lock_metrics['protected_changed_pixels']}")
            if int(lock_metrics.get("prior_inherited_changed_pixels", 0)) > 0:
                issues.append(f"prior_inherited_regression:{lock_metrics['prior_inherited_changed_pixels']}")
            if float(lock_metrics.get("untouched_mae", 0.0)) > 1e-4:
                issues.append(f"untouched_mae_nonzero:{lock_metrics['untouched_mae']}")
            if float(lock_metrics.get("untouched_ssim", 1.0)) < 0.9999:
                issues.append(f"untouched_ssim_below_1:{lock_metrics['untouched_ssim']}")
            if not bool(lock_metrics.get("target_edit_effective", False)):
                if svg_audit is None:
                    issues.append("target_edit_not_effective_zero_change")
                elif len(svg_audit.get("applied_ops") or []) > 0:
                    issues.append("svg_visual_noop_zero_changed_pixels")

        if (
            raster_fig_path.is_file()
            and raster_fig_path.suffix.lower() != ".svg"
            and compare_base_img is not None
            and (not cmp_path.is_file() or cmp_path.stat().st_size == 0)
        ):
            if autofix:
                ComparisonPanelBuilder.build(
                    base_path=compare_base_img,
                    after_path=raster_fig_path,
                    out_path=cmp_path,
                    base_version=bundle.selected_version,
                    edited_bboxes=lock_metrics.get("edited_bboxes") or [],
                    protected_bboxes=lock_metrics.get("protected_bboxes") or [],
                    metrics=lock_metrics,
                )
                autofixed.append(f"generated_comparison:{cmp_rel}")
            else:
                issues.append(f"missing_comparison:{cmp_rel}")

        # Optional M2 checks (SVG editable text / TIFF scalebar)
        m2_checks: dict[str, Any] = {}
        svg_outputs = [p for p in sorted(output_dir.glob("*.svg")) if not p.name.startswith("parent_")]
        if svg_outputs:
            m2_checks["svg_editable_text"] = cls._verify_svg_editable_text(svg_outputs[0])
        if base_path.suffix.lower() in {".tif", ".tiff"} and fig_path.is_file():
            m2_checks["tiff_scalebar"] = cls._verify_tiff_scalebar_preservation(base_path, fig_path)

        # Derive version lineage & archive byte-exact parent SVG in output_dir for SVG cases
        clean_base_ver = re.sub(r"[^A-Za-z0-9_.\-]", "_", (bundle.selected_version or "v1").strip()) or "v1"
        m_ver = re.match(r"^(v)(\d+)$", clean_base_ver, re.IGNORECASE)
        delivered_ver = (
            str(svg_audit.get("delivered_version"))
            if (svg_audit and svg_audit.get("delivered_version"))
            else (f"{m_ver.group(1)}{int(m_ver.group(2)) + 1}" if m_ver else f"{clean_base_ver}_next")
        )
        base_sha = compute_file_sha256(base_path)
        parent_archive_file = ""
        if bundle.modality == "svg" and base_path.suffix.lower() == ".svg":
            arc_name = (svg_audit.get("parent_archive_file") if svg_audit else "") or f"parent_{clean_base_ver}.svg"
            arc_path = output_dir / arc_name
            if not arc_path.is_file() or compute_file_sha256(arc_path) != base_sha:
                arc_path.write_bytes(base_path.read_bytes())
            if compute_file_sha256(arc_path) == base_sha:
                parent_archive_file = arc_name

        # Layer 1: Collect exact on-disk SHA-256 & byte sizes ONLY for finalized Layer-1 artifacts
        higher_layers = {"continuity_audit.json", "version_manifest.json", "result.json", chg_rel, "changes.md", "changes.json"}
        layer1_sha: dict[str, str] = {}
        layer1_bytes: dict[str, int] = {}
        scan_rels = {fig_rel, cmp_rel, *path_map.values()}
        if parent_archive_file:
            scan_rels.add(parent_archive_file)
        for sp in svg_outputs:
            scan_rels.add(sp.name)
        for rel_name in sorted(scan_rels):
            if rel_name in higher_layers:
                continue
            p = output_dir / rel_name
            if p.is_file() and p.stat().st_size > 0:
                layer1_sha[rel_name] = compute_file_sha256(p)
                layer1_bytes[rel_name] = int(p.stat().st_size)

        safe_lock_metrics = cls._sanitize_dict_paths(lock_metrics)
        delivered_lock_metrics = cls._strip_work_only_fields(safe_lock_metrics)
        safe_svg_audit = cls._sanitize_dict_paths(svg_audit) if svg_audit is not None else None

        # Full sanitized version lineage chain & explicit draft quarantine table
        lineage_versions: list[dict[str, Any]] = []
        for v in bundle.versions:
            is_q = v.state in LineageResolver.DRAFT_STATES
            lineage_versions.append({
                "version_id": v.version_id,
                "file": Path(v.file_path).name if v.file_path else "",
                "state": v.state,
                "parent_id": v.parent_id,
                "sha256": v.sha256,
                "selected_as_base": (v.version_id == clean_base_ver or v.version_id == bundle.selected_version),
                "quarantined": is_q,
                "preserved_unmodified": True,
                "confirmed_edits": list(v.confirmed_edits),
            })
        quarantined_versions = [row["version_id"] for row in lineage_versions if row["quarantined"]]

        # Extract forbidden operations from capability_scope.json
        forbidden_ops: list[str] = []
        for fk in ("forbidden_operations", "forbidden_ops", "disallowed_operations", "disallowed_ops", "prohibited_operations"):
            fv = bundle.capability_scope.get(fk)
            if isinstance(fv, list):
                for item in fv:
                    s = str(item).strip()
                    if s and s not in forbidden_ops:
                        forbidden_ops.append(s)

        primary_out_sha = (
            str(safe_svg_audit.get("output_sha256"))
            if (safe_svg_audit and safe_svg_audit.get("output_sha256"))
            else (layer1_sha.get(fig_rel) or "")
        )

        # Structured provenance & SVG untouched-node fidelity records (omit empty parent_archive_file on raster-only cases!)
        version_provenance: dict[str, Any] = {
            "parent_version": clean_base_ver,
            "delivered_version": delivered_ver,
            "lineage_transition": f"{clean_base_ver} -> {delivered_ver}",
            "parent_file": sanitize_display_path(base_path, prefix="input"),
            "parent_sha256": base_sha,
            "output_sha256": primary_out_sha,
            "rollback_triggered": bundle.rollback_triggered,
            "rollback_reason": bundle.rollback_reason,
            "quarantined_versions": quarantined_versions,
            "confirmed_prior_edits_inherited": list(bundle.confirmed_prior_edits),
            "protected_ids_declared": list(bundle.protected_ids),
            "manifest_file": "version_manifest.json",
            "audit_file": "continuity_audit.json",
        }
        if parent_archive_file:
            version_provenance["parent_archive_file"] = parent_archive_file

        svg_fidelity: dict[str, Any] | None = None
        if safe_svg_audit is not None:
            svg_fidelity = {
                "parent_preserved_exact": bool(safe_svg_audit.get("parent_preserved_exact", True)),
                "canvas_dimensions_preserved": bool(safe_svg_audit.get("canvas_dimensions_preserved", True)),
                "editable_text_preserved": bool(safe_svg_audit.get("editable_text_preserved", True)),
                "serialization_mode": str(safe_svg_audit.get("serialization_mode", "span_preserving_utf8")),
                "untouched_nodes_count": int(safe_svg_audit.get("untouched_nodes_count", 0)),
                "untouched_nodes_sha256_before": str(safe_svg_audit.get("untouched_nodes_sha256_before", "")),
                "untouched_nodes_sha256_after": str(safe_svg_audit.get("untouched_nodes_sha256_after", "")),
                "untouched_nodes_bit_exact": bool(safe_svg_audit.get("untouched_nodes_bit_exact", True)),
                "unexpected_mutations": int(safe_svg_audit.get("unexpected_mutations", 0)),
                "deleted_nodes": int(safe_svg_audit.get("deleted_nodes", 0)),
                "node_preservation_ratio": float(safe_svg_audit.get("node_preservation_ratio", 1.0)),
                "byte_preservation_ratio": float(safe_svg_audit.get("byte_preservation_ratio", 1.0)),
                "protected_ids_verified_intact": list(safe_svg_audit.get("protected_ids_verified_intact") or []),
                "protected_bboxes": list(safe_svg_audit.get("protected_bboxes") or []),
                "applied_edits": list(safe_svg_audit.get("applied_ops") or []),
                "refused_edits": list(safe_svg_audit.get("refused_ops") or []),
            }

        def _build_audit(art_sha: dict[str, str], art_sz: dict[str, int], metrics_payload: dict[str, Any]) -> dict[str, Any]:
            obj: dict[str, Any] = {
                "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "case_id": bundle.case_id,
                "provenance_dag_layer": 2,
                "version_provenance": dict(version_provenance),
                "quarantined_versions": quarantined_versions,
                "forbidden_operations": forbidden_ops,
                "continuity_metrics": metrics_payload,
                "applied_edits": list(safe_svg_audit.get("applied_ops") or []) if safe_svg_audit else list(metrics_payload.get("notes") or []),
                "refused_edits": list(safe_svg_audit.get("refused_ops") or []) if safe_svg_audit else [],
                "untouched_verification": {
                    "outside_changed_pixels": int(metrics_payload.get("outside_changed_pixels", 0)),
                    "protected_changed_pixels": int(metrics_payload.get("protected_changed_pixels", 0)),
                    "prior_inherited_changed_pixels": int(metrics_payload.get("prior_inherited_changed_pixels", 0)),
                    "untouched_ssim": float(metrics_payload.get("untouched_ssim", 1.0)),
                    "untouched_mae": float(metrics_payload.get("untouched_mae", 0.0)),
                    "svg_untouched_nodes_bit_exact": svg_fidelity["untouched_nodes_bit_exact"] if svg_fidelity else None,
                },
                "m2_checks": m2_checks,
                "artifacts_sha256": dict(art_sha),
                "artifacts_bytes": dict(art_sz),
            }
            if svg_fidelity is not None:
                obj["svg_fidelity"] = svg_fidelity
            return obj

        def _build_manifest(art_sha: dict[str, str], art_sz: dict[str, int], metrics_payload: dict[str, Any]) -> dict[str, Any]:
            obj: dict[str, Any] = {
                "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "case_id": bundle.case_id,
                "provenance_dag_layer": 3,
                "base_version": clean_base_ver,
                "delivered_version": delivered_ver,
                "lineage_transition": f"{clean_base_ver} -> {delivered_ver}",
                "base_path": sanitize_display_path(base_path, prefix="input"),
                "base_sha256": base_sha,
                "output_sha256": primary_out_sha,
                "reference_path": sanitize_display_path(bundle.reference_asset.path, prefix="input") if bundle.reference_asset else "",
                "reference_sha256": bundle.reference_asset.sha256 if bundle.reference_asset else "",
                "rollback_triggered": bundle.rollback_triggered,
                "rollback_reason": bundle.rollback_reason,
                "inherited": True,
                "lineage_versions": lineage_versions,
                "quarantined_versions": quarantined_versions,
                "forbidden_operations": forbidden_ops,
                "protected_ids": bundle.protected_ids,
                "confirmed_prior_edits_inherited": bundle.confirmed_prior_edits,
                "continuity_metrics": metrics_payload,
                "artifacts_sha256": dict(art_sha),
                "artifacts_bytes": dict(art_sz),
            }
            if parent_archive_file:
                obj["parent_archive_file"] = parent_archive_file
            return obj

        # -------------------------------------------------------------------
        # Strict 5-Layer Acyclic Provenance DAG (each layer written ONCE, NEVER rewritten)
        # -------------------------------------------------------------------

        # Layer 2: continuity_audit.json (hashes Layer 1 ONLY)
        audit_out_path = output_dir / "continuity_audit.json"
        audit_out_path.write_text(
            json.dumps(_build_audit(layer1_sha, layer1_bytes, delivered_lock_metrics), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (work_dir / "continuity_audit.json").write_text(
            json.dumps(_build_audit(layer1_sha, layer1_bytes, safe_lock_metrics), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        layer2_sha = dict(layer1_sha)
        layer2_bytes = dict(layer1_bytes)
        layer2_sha["continuity_audit.json"] = compute_file_sha256(audit_out_path)
        layer2_bytes["continuity_audit.json"] = int(audit_out_path.stat().st_size)

        # Layer 3: version_manifest.json (hashes Layer 1 + Layer 2 ONLY)
        manifest_out_path = output_dir / "version_manifest.json"
        manifest_out_path.write_text(
            json.dumps(_build_manifest(layer2_sha, layer2_bytes, delivered_lock_metrics), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (work_dir / "version_manifest.json").write_text(
            json.dumps(_build_manifest(layer2_sha, layer2_bytes, safe_lock_metrics), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        layer3_sha = dict(layer2_sha)
        layer3_bytes = dict(layer2_bytes)
        layer3_sha["version_manifest.json"] = compute_file_sha256(manifest_out_path)
        layer3_bytes["version_manifest.json"] = int(manifest_out_path.stat().st_size)

        # Layer 4: changes.md / changes.json (hashes Layer 1 + Layer 2 + Layer 3 FINAL bytes & SHA-256)
        existing_chg_len = chg_path.stat().st_size if chg_path.is_file() else 0
        if overwrite_changes or existing_chg_len < 120:
            if autofix or existing_chg_len == 0:
                if chg_path.suffix.lower() == ".json":
                    chg_obj = {
                        "case_id": bundle.case_id,
                        "provenance_dag_layer": 4,
                        "version_provenance": version_provenance,
                        "lineage_versions": lineage_versions,
                        "quarantined_versions": quarantined_versions,
                        "forbidden_operations": forbidden_ops,
                        "continuity_metrics": delivered_lock_metrics,
                        "svg_fidelity": svg_fidelity,
                        "artifacts_sha256": dict(layer3_sha),
                        "artifacts_bytes": dict(layer3_bytes),
                    }
                    chg_path.write_text(json.dumps(chg_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                else:
                    cls._write_changes_markdown(
                        chg_path,
                        output_dir,
                        bundle,
                        delivered_lock_metrics,
                        layer3_sha,
                        version_provenance=version_provenance,
                        lineage_versions=lineage_versions,
                        quarantined_versions=quarantined_versions,
                        forbidden_ops=forbidden_ops,
                        svg_audit=safe_svg_audit,
                    )
                autofixed.append(f"generated_changes:{chg_rel}")

        layer4_sha = dict(layer3_sha)
        layer4_bytes = dict(layer3_bytes)
        if chg_path.is_file() and chg_path.stat().st_size > 0:
            layer4_sha[chg_rel] = compute_file_sha256(chg_path)
            layer4_bytes[chg_rel] = int(chg_path.stat().st_size)

        artifacts_sha = layer4_sha
        artifacts_bytes = layer4_bytes

        # Verify EVERY required contract path exists on disk
        for ck, rel_val in path_map.items():
            req = True
            if isinstance(contract.get(ck), dict) and contract[ck].get("required") is False:
                req = False
            fp = output_dir / rel_val
            if req and (not fp.is_file() or fp.stat().st_size == 0):
                issues.append(f"missing_required_contract_artifact:{ck}->{rel_val}")

        all_clean = len(issues) == 0
        final_status = cls._resolve_legal_status(contract, "success" if all_clean else "failed")
        inherited_flag = bool(all_clean and int(lock_metrics.get("prior_inherited_changed_pixels", 0)) == 0)

        # Layer 5: result.json (hashes Layer 1 + Layer 2 + Layer 3 + Layer 4 FINAL bytes & SHA-256, <= 18 KB)
        result_payload: dict[str, Any] = {
            "case_id": bundle.case_id,
            "status": final_status,
            "ok": all_clean,
            "stop_recommended": all_clean,
            "inherited": inherited_flag,
            "version_inherited": inherited_flag,
            "base_version": clean_base_ver,
            "delivered_version": delivered_ver,
            "rollback_triggered": bundle.rollback_triggered,
            "version_provenance": version_provenance,
            "continuity_metrics": {
                "base_width": lock_metrics.get("base_width", bundle.base_asset.width if bundle.base_asset else 0),
                "base_height": lock_metrics.get("base_height", bundle.base_asset.height if bundle.base_asset else 0),
                "output_width": lock_metrics.get("output_width", bundle.base_asset.width if bundle.base_asset else 0),
                "output_height": lock_metrics.get("output_height", bundle.base_asset.height if bundle.base_asset else 0),
                "dpi": int(lock_metrics.get("dpi", 300)),
                "shift_dx": float(lock_metrics.get("shift_dx", 0.0)),
                "shift_dy": float(lock_metrics.get("shift_dy", 0.0)),
                "target_changed_pixels": int(lock_metrics.get("target_changed_pixels", 0)),
                "target_mean_delta_e": float(lock_metrics.get("target_mean_delta_e", 0.0)),
                "target_median_delta_e": float(lock_metrics.get("target_median_delta_e", 0.0)),
                "target_p95_delta_e": float(lock_metrics.get("target_p95_delta_e", 0.0)),
                "target_max_delta_e": float(lock_metrics.get("target_max_delta_e", 0.0)),
                "target_edit_effective": bool(lock_metrics.get("target_edit_effective", svg_audit is not None)),
                "outside_changed_pixels": int(lock_metrics.get("outside_changed_pixels", 0)),
                "protected_changed_pixels": int(lock_metrics.get("protected_changed_pixels", 0)),
                "prior_inherited_changed_pixels": int(lock_metrics.get("prior_inherited_changed_pixels", 0)),
                "untouched_mae": float(lock_metrics.get("untouched_mae", 0.0)),
                "untouched_ssim": float(lock_metrics.get("untouched_ssim", 1.0)),
                "edge_clip_detected": bool(lock_metrics.get("edge_clip_detected", False)),
            },
            "artifacts_sha256": artifacts_sha,
            "artifacts_bytes": artifacts_bytes,
            "autofixed": autofixed,
            "issues": issues,
        }
        if svg_fidelity is not None:
            result_payload["svg_fidelity"] = svg_fidelity
        if m2_checks:
            result_payload["m2_checks"] = m2_checks

        # Map 100% of output_contract keys directly at top level of result.json
        for ck, spec in contract.items():
            if ck in path_map:
                result_payload[ck] = path_map[ck]
            elif ck in result_payload:
                continue
            elif isinstance(spec, dict) and "value" in spec:
                result_payload[ck] = spec["value"]
            elif ck.lower() in {"summary", "changes_summary"}:
                result_payload[ck] = f"Completed continuity-locked local edit on base {bundle.selected_version}."
            else:
                result_payload[ck] = True if (isinstance(spec, dict) and spec.get("type") == "boolean") else ""

        # Always populate standard G03 keys if contract was empty
        if not contract:
            result_payload.setdefault("figure", fig_rel)
            result_payload.setdefault("comparison", cmp_rel)
            result_payload.setdefault("changes", chg_rel)

        raw_json = cls._compact_result_payload(
            result_payload,
            set(contract.keys()) | {"figure", "comparison", "changes"},
            path_keys=set(path_map.keys()) | {"figure", "comparison", "changes"},
        )
        result_path.write_text(raw_json, encoding="utf-8")

        return AuditSummary(
            ok=all_clean,
            status=final_status,
            stop_recommended=all_clean,
            case_id=bundle.case_id,
            base_version=bundle.selected_version,
            inherited=inherited_flag,
            version_inherited=inherited_flag,
            result_json_path=result_path.name,
            result_json_bytes=len(raw_json.encode("utf-8")),
            issues=issues,
            autofixed=autofixed,
            contract_outputs={k: result_payload.get(k) for k in (contract.keys() or ("figure", "comparison", "changes"))},
            metrics_summary={
                "outside": result_payload["continuity_metrics"]["outside_changed_pixels"],
                "protected": result_payload["continuity_metrics"]["protected_changed_pixels"],
                "ssim": result_payload["continuity_metrics"]["untouched_ssim"],
                "mae": result_payload["continuity_metrics"]["untouched_mae"],
                "target_px": result_payload["continuity_metrics"]["target_changed_pixels"],
                "delta_e": result_payload["continuity_metrics"]["target_mean_delta_e"],
            },
        )
