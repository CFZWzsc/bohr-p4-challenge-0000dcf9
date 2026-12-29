#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dual-path raster continuity compositor: Path-A registration/mask-lock + Path-B surgical ops."""
from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFilter = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]

try:
    from scipy import ndimage as sp_ndimage  # type: ignore[import-untyped]
except ImportError:
    sp_ndimage = None


# ---------------------------------------------------------------------------
# Color science & WCAG >= 4.5:1 publication contrast toolkit
# ---------------------------------------------------------------------------


class ColorScience:
    """CIE76 Delta-E colorimetry and WCAG 2.1 publication contrast guard."""

    NAMED_COLORS: dict[str, tuple[int, int, int]] = {
        "black": (18, 24, 34),
        "charcoal": (30, 41, 59),
        "white": (255, 255, 255),
        "red": (198, 40, 40),
        "crimson": (183, 28, 28),
        "vermilion": (213, 62, 34),
        "blue": (25, 118, 210),
        "cobalt": (21, 101, 192),
        "navy": (26, 54, 93),
        "teal": (0, 121, 107),
        "cyan": (0, 131, 143),
        "green": (46, 125, 50),
        "emerald": (16, 124, 65),
        "orange": (216, 107, 16),
        "amber": (196, 125, 14),
        "gold": (184, 134, 11),
        "purple": (106, 27, 154),
        "violet": (94, 53, 177),
        "magenta": (173, 20, 87),
        "gray": (96, 108, 122),
        "grey": (96, 108, 122),
        "silver": (158, 167, 176),
    }
    LOW_CONTRAST_HEX_ON_WHITE = {"#e69f00", "#56b4e9", "#f0e442"}

    @classmethod
    def parse_rgb(cls, spec: Any, default: tuple[int, int, int] = (26, 35, 50)) -> tuple[int, int, int]:
        if isinstance(spec, (list, tuple)) and len(spec) >= 3:
            return tuple(max(0, min(255, int(round(float(c))))) for c in spec[:3])  # type: ignore[return-value]
        if not isinstance(spec, str):
            return default
        s = spec.strip().lower()
        if s in cls.NAMED_COLORS:
            return cls.NAMED_COLORS[s]
        if s.startswith("#"):
            h = s[1:]
            if len(h) == 3:
                h = "".join(ch * 2 for ch in h)
            if len(h) == 6:
                try:
                    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
                except ValueError:
                    return default
        return default

    @staticmethod
    def to_hex(rgb: tuple[int, int, int]) -> str:
        return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"

    @staticmethod
    def relative_luminance(rgb: tuple[int, int, int]) -> float:
        def _lin(ch: int) -> float:
            v = ch / 255.0
            return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

        r, g, b = (_lin(c) for c in rgb)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    @classmethod
    def contrast_ratio(cls, fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
        l1 = cls.relative_luminance(fg)
        l2 = cls.relative_luminance(bg)
        hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
        return (hi + 0.05) / (lo + 0.05)

    @classmethod
    def enforce_wcag_text_color(
        cls,
        fg_spec: Any,
        bg_rgb: tuple[int, int, int] = (255, 255, 255),
        min_ratio: float = 4.5,
    ) -> tuple[tuple[int, int, int], bool, float]:
        rgb = cls.parse_rgb(fg_spec, default=(26, 35, 50))
        hex_norm = cls.to_hex(rgb)
        bg_is_light = cls.relative_luminance(bg_rgb) > 0.5
        ratio = cls.contrast_ratio(rgb, bg_rgb)
        needs_fix = (ratio < min_ratio) or (bg_is_light and hex_norm in cls.LOW_CONTRAST_HEX_ON_WHITE)
        if not needs_fix:
            return rgb, False, round(ratio, 3)

        # Iteratively darken (on light canvas) or lighten (on dark canvas) preserving hue
        cur = rgb
        for step in range(1, 20):
            factor = max(0.0, 1.0 - step * 0.055)
            if bg_is_light:
                cand = (int(cur[0] * factor), int(cur[1] * factor), int(cur[2] * factor))
            else:
                cand = (
                    int(cur[0] + (255 - cur[0]) * (1.0 - factor)),
                    int(cur[1] + (255 - cur[1]) * (1.0 - factor)),
                    int(cur[2] + (255 - cur[2]) * (1.0 - factor)),
                )
            cr = cls.contrast_ratio(cand, bg_rgb)
            if cr >= min_ratio and not (bg_is_light and cls.to_hex(cand) in cls.LOW_CONTRAST_HEX_ON_WHITE):
                return cand, True, round(cr, 3)

        fallback = (22, 30, 44) if bg_is_light else (248, 250, 252)
        return fallback, True, round(cls.contrast_ratio(fallback, bg_rgb), 3)

    @staticmethod
    def rgb_to_lab(arr_u8: Any) -> Any:
        """Vectorized sRGB uint8 [..., 3] -> CIE L*a*b* (D65) float32."""
        srgb = arr_u8.astype(np.float32) / 255.0
        lin = np.where(srgb <= 0.04045, srgb / 12.92, np.power((srgb + 0.055) / 1.055, 2.4))
        x = (lin[..., 0] * 0.4124564 + lin[..., 1] * 0.3575761 + lin[..., 2] * 0.1804375) / 0.95047
        y = (lin[..., 0] * 0.2126729 + lin[..., 1] * 0.7151522 + lin[..., 2] * 0.0721750) / 1.00000
        z = (lin[..., 0] * 0.0193339 + lin[..., 1] * 0.1191920 + lin[..., 2] * 0.9503041) / 1.08883
        eps = 216.0 / 24389.0
        kappa = 24389.0 / 27.0

        def _f(t: Any) -> Any:
            return np.where(t > eps, np.cbrt(np.maximum(t, 0.0)), (kappa * t + 16.0) / 116.0)

        fx, fy, fz = _f(x), _f(y), _f(z)
        L = 116.0 * fy - 16.0
        a = 500.0 * (fx - fy)
        b = 200.0 * (fy - fz)
        return np.stack([L, a, b], axis=-1)

    @classmethod
    def delta_e_cie76(cls, arr_a: Any, arr_b: Any) -> Any:
        lab_a = cls.rgb_to_lab(arr_a)
        lab_b = cls.rgb_to_lab(arr_b)
        diff = lab_a - lab_b
        return np.sqrt(np.sum(diff * diff, axis=-1))


# ---------------------------------------------------------------------------
# Spatial regions & continuity metrics
# ---------------------------------------------------------------------------


@dataclass
class RegionSpec:
    """Normalized or pixel spatial region (rect, ellipse, or polygon)."""

    bbox: list[int]  # [x0, y0, x1, y1] in target canvas pixels
    kind: str = "rect"  # rect | ellipse | polygon
    points: list[tuple[int, int]] = field(default_factory=list)
    label: str = ""
    feather_px: float = 0.0

    @classmethod
    def from_raw(cls, raw: Any, width: int, height: int) -> RegionSpec | None:
        if isinstance(raw, (list, tuple)) and len(raw) == 4:
            box = cls._normalize_box([float(v) for v in raw], width, height, force_norm=False)
            return cls(bbox=box)
        if not isinstance(raw, dict):
            return None
        kind = str(raw.get("kind") or raw.get("shape") or raw.get("type") or "rect").strip().lower()
        label = str(raw.get("label") or raw.get("name") or raw.get("id") or "")
        feather = float(raw.get("feather_px") or 0.0)

        pts_raw = raw.get("polygon") or raw.get("points")
        if isinstance(pts_raw, list) and len(pts_raw) >= 3:
            is_norm = all(
                isinstance(pt, (list, tuple)) and len(pt) >= 2 and 0.0 <= float(pt[0]) <= 1.0001 and 0.0 <= float(pt[1]) <= 1.0001
                for pt in pts_raw
            )
            pts: list[tuple[int, int]] = []
            for pt in pts_raw:
                px = int(round(float(pt[0]) * width)) if is_norm else int(round(float(pt[0])))
                py = int(round(float(pt[1]) * height)) if is_norm else int(round(float(pt[1])))
                pts.append((max(0, min(width, px)), max(0, min(height, py))))
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            return cls(bbox=[min(xs), min(ys), max(xs), max(ys)], kind="polygon", points=pts, label=label, feather_px=feather)

        norm_box = raw.get("norm_bbox") or raw.get("normalized_bbox")
        if isinstance(norm_box, (list, tuple)) and len(norm_box) == 4:
            box = cls._normalize_box([float(v) for v in norm_box], width, height, force_norm=True)
            return cls(bbox=box, kind=kind, label=label, feather_px=feather)

        for key in ("bbox", "box", "rect", "region", "xyxy"):
            val = raw.get(key)
            if isinstance(val, (list, tuple)) and len(val) == 4:
                box = cls._normalize_box([float(v) for v in val], width, height, force_norm=False)
                return cls(bbox=box, kind=kind, label=label, feather_px=feather)

        if all(k in raw for k in ("x", "y", "w", "h")):
            x, y, w, h = float(raw["x"]), float(raw["y"]), float(raw["w"]), float(raw["h"])
            box = cls._normalize_box([x, y, x + w, y + h], width, height, force_norm=False)
            return cls(bbox=box, kind=kind, label=label, feather_px=feather)
        return None

    @staticmethod
    def _normalize_box(vals: list[float], width: int, height: int, force_norm: bool) -> list[int]:
        x0, y0, x1, y1 = vals
        is_norm = force_norm or (0.0 <= x0 <= 1.0001 and 0.0 <= y0 <= 1.0001 and 0.0 <= x1 <= 1.0001 and 0.0 <= y1 <= 1.0001 and (x1 > x0 or y1 > y0))
        if is_norm:
            x0, x1 = x0 * width, x1 * width
            y0, y1 = y0 * height, y1 * height
        ix0, ix1 = sorted((max(0, min(width, int(round(x0)))), max(0, min(width, int(round(x1))))))
        iy0, iy1 = sorted((max(0, min(height, int(round(y0)))), max(0, min(height, int(round(y1))))))
        return [ix0, iy0, ix1, iy1]

    def rasterize(self, width: int, height: int, expand_px: int = 0) -> Any:
        mask_img = Image.new("L", (width, height), 0)
        draw = ImageDraw.Draw(mask_img)
        if self.kind == "polygon" and len(self.points) >= 3:
            draw.polygon(self.points, fill=255)
        else:
            x0 = max(0, self.bbox[0] - expand_px)
            y0 = max(0, self.bbox[1] - expand_px)
            x1 = min(width, self.bbox[2] + expand_px)
            y1 = min(height, self.bbox[3] + expand_px)
            if x1 > x0 and y1 > y0:
                if self.kind in {"ellipse", "circle"}:
                    draw.ellipse([x0, y0, x1 - 1, y1 - 1], fill=255)
                else:
                    draw.rectangle([x0, y0, x1 - 1, y1 - 1], fill=255)
        if expand_px > 0 and self.kind == "polygon":
            mask_img = mask_img.filter(ImageFilter.MaxFilter(size=max(3, (expand_px * 2) | 1)))
        return np.asarray(mask_img) > 127


@dataclass
class ContinuityMetrics:
    """Exact mathematical audit of pixel-lock fidelity and target effectiveness."""

    base_width: int
    base_height: int
    output_width: int
    output_height: int
    dpi: int = 300
    shift_dx: float = 0.0
    shift_dy: float = 0.0
    shift_ncc_before: float = 1.0
    shift_ncc_after: float = 1.0
    letterbox_trimmed: list[int] = field(default_factory=lambda: [0, 0, 0, 0])
    target_mask_pixels: int = 0
    target_changed_pixels: int = 0
    target_mean_delta_e: float = 0.0
    target_median_delta_e: float = 0.0
    target_p95_delta_e: float = 0.0
    target_max_delta_e: float = 0.0
    target_edit_effective: bool = False
    outside_changed_pixels: int = 0
    protected_changed_pixels: int = 0
    prior_inherited_changed_pixels: int = 0
    untouched_mae: float = 0.0
    untouched_ssim: float = 1.0
    edge_clip_detected: bool = False
    edited_bboxes: list[list[int]] = field(default_factory=list)
    protected_bboxes: list[list[int]] = field(default_factory=list)
    edited_mask_path: str = ""
    mode: str = "lock_continuity"
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Letterbox trimming & NCC sub-pixel translation registration
# ---------------------------------------------------------------------------


class RegistrationEngine:
    """Corrects artificial letterbox padding and 1-12 px model drift via NCC alignment."""

    @staticmethod
    def strip_letterbox(cand: Any, base_size: tuple[int, int]) -> tuple[Any, list[int]]:
        bw, bh = base_size
        cw, ch = cand.size
        arr = np.asarray(cand, dtype=np.float32)
        base_ar = bw / float(max(1, bh))
        cand_ar = cw / float(max(1, ch))

        # Detect uniform outer bars (constant color strips on edges) when aspect differs or bars are visible
        row_std = np.std(arr, axis=(1, 2))
        col_std = np.std(arr, axis=(0, 2))
        row_diff_top = np.max(np.abs(arr - arr[0:1, :, :]), axis=(1, 2))
        row_diff_bot = np.max(np.abs(arr - arr[-1:, :, :]), axis=(1, 2))
        col_diff_lft = np.max(np.abs(arr - arr[:, 0:1, :]), axis=(0, 2))
        col_diff_rgt = np.max(np.abs(arr - arr[:, -1:, :]), axis=(0, 2))

        def _leading_uniform(std_vec: Any, diff_vec: Any, limit: int) -> int:
            idx = 0
            while idx < limit and std_vec[idx] < 2.0 and diff_vec[idx] < 4.0:
                idx += 1
            return idx

        max_v = int(ch * 0.22)
        max_h = int(cw * 0.22)
        top = _leading_uniform(row_std, row_diff_top, max_v)
        bot = _leading_uniform(row_std[::-1], row_diff_bot[::-1], max_v)
        lft = _leading_uniform(col_std, col_diff_lft, max_h)
        rgt = _leading_uniform(col_std[::-1], col_diff_rgt[::-1], max_h)

        # Only trim if border is dark/colored OR cropping improves aspect match toward base_ar
        def _is_dark_bar(patch: Any) -> bool:
            return float(np.mean(patch)) < 240.0

        trim_t = top if (top >= 4 and (_is_dark_bar(arr[:top]) or abs(cand_ar - base_ar) > 0.02)) else 0
        trim_b = bot if (bot >= 4 and (_is_dark_bar(arr[ch - bot :]) or abs(cand_ar - base_ar) > 0.02)) else 0
        trim_l = lft if (lft >= 4 and (_is_dark_bar(arr[:, :lft]) or abs(cand_ar - base_ar) > 0.02)) else 0
        trim_r = rgt if (rgt >= 4 and (_is_dark_bar(arr[:, cw - rgt :]) or abs(cand_ar - base_ar) > 0.02)) else 0

        if (trim_t + trim_b) < ch * 0.45 and (trim_l + trim_r) < cw * 0.45 and (trim_t or trim_b or trim_l or trim_r):
            cropped = cand.crop((trim_l, trim_t, cw - trim_r, ch - trim_b))
            new_ar = cropped.size[0] / float(max(1, cropped.size[1]))
            # Accept crop if dark bars were removed or aspect ratio got closer to base
            if (
                (trim_t and _is_dark_bar(arr[:trim_t]))
                or (trim_l and _is_dark_bar(arr[:, :trim_l]))
                or abs(new_ar - base_ar) <= abs(cand_ar - base_ar) + 0.005
            ):
                return cropped, [trim_l, trim_t, trim_r, trim_b]
        return cand, [0, 0, 0, 0]

    @staticmethod
    def _ncc_pair(a: Any, b: Any, weight_mask: Any | None = None) -> float:
        if weight_mask is not None:
            valid = weight_mask
            if int(np.sum(valid)) < 64:
                valid = np.ones_like(a, dtype=bool)
            av = a[valid]
            bv = b[valid]
        else:
            av = a.ravel()
            bv = b.ravel()
        am = av - float(np.mean(av))
        bm = bv - float(np.mean(bv))
        denom = float(np.sqrt(np.sum(am * am) * np.sum(bm * bm)))
        if denom < 1e-8:
            return 1.0 if float(np.mean(np.abs(av - bv))) < 1e-3 else 0.0
        return float(np.sum(am * bm) / denom)

    @classmethod
    def _eval_shift_ncc(cls, base_g: Any, cand_g: Any, valid_mask: Any, dx: int, dy: int) -> float:
        h, w = base_g.shape
        x0_b = max(0, dx)
        x1_b = min(w, w + dx)
        y0_b = max(0, dy)
        y1_b = min(h, h + dy)
        if (x1_b - x0_b) < 32 or (y1_b - y0_b) < 32:
            return -1.0
        x0_c = x0_b - dx
        x1_c = x1_b - dx
        y0_c = y0_b - dy
        y1_c = y1_b - dy
        return cls._ncc_pair(
            base_g[y0_b:y1_b, x0_b:x1_b],
            cand_g[y0_c:y1_c, x0_c:x1_c],
            valid_mask[y0_b:y1_b, x0_b:x1_b],
        )

    @classmethod
    def align_translation(
        cls,
        base_img: Any,
        cand_img: Any,
        exclude_mask: Any | None = None,
        max_shift: int = 12,
    ) -> tuple[Any, float, float, float, float]:
        bw, bh = base_img.size
        if cand_img.size != (bw, bh):
            cand_img = cand_img.resize((bw, bh), Image.Resampling.LANCZOS)

        base_g = np.asarray(base_img.convert("L"), dtype=np.float32)
        cand_g = np.asarray(cand_img.convert("L"), dtype=np.float32)
        valid = (~exclude_mask) if exclude_mask is not None else np.ones((bh, bw), dtype=bool)
        if int(np.sum(valid)) < 128:
            valid = np.ones((bh, bw), dtype=bool)

        ncc_zero = cls._eval_shift_ncc(base_g, cand_g, valid, 0, 0)
        if ncc_zero >= 0.99995:
            return cand_img, 0.0, 0.0, round(ncc_zero, 6), round(ncc_zero, 6)

        # Fast 2-stage coarse-to-fine search so even 3000px scientific figures align in < 1s
        max_side = max(bw, bh)
        if max_side > 320:
            scale = 320.0 / float(max_side)
            sw = max(64, int(round(bw * scale)))
            sh = max(64, int(round(bh * scale)))
            bg_s = np.asarray(base_img.convert("L").resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)
            cg_s = np.asarray(cand_img.convert("L").resize((sw, sh), Image.Resampling.BILINEAR), dtype=np.float32)
            vm_s = np.asarray(
                Image.fromarray((valid.astype(np.uint8) * 255)).resize((sw, sh), Image.Resampling.NEAREST)
            ) > 127
            s_max = max(2, int(math.ceil(max_shift * scale)))
            best_s = (0, 0)
            best_score = cls._eval_shift_ncc(bg_s, cg_s, vm_s, 0, 0)
            for sy in range(-s_max, s_max + 1):
                for sx in range(-s_max, s_max + 1):
                    sc = cls._eval_shift_ncc(bg_s, cg_s, vm_s, sx, sy)
                    if sc > best_score:
                        best_score = sc
                        best_s = (sx, sy)
            cx = int(round(best_s[0] / scale))
            cy = int(round(best_s[1] / scale))
            # Refine on strided full-res grid (every 2 px if large) then local ±1 exact
            stride = 2 if max_side > 1100 else 1
            bg_r = base_g[::stride, ::stride]
            cg_r = cand_g[::stride, ::stride]
            vm_r = valid[::stride, ::stride]
            rad = max(2, int(math.ceil(1.0 / scale)) + 1)
            best_dx, best_dy = cx, cy
            best_ncc = ncc_zero
            score_grid: dict[tuple[int, int], float] = {(0, 0): ncc_zero}
            for dy in range(max(-max_shift, cy - rad), min(max_shift, cy + rad) + 1):
                for dx in range(max(-max_shift, cx - rad), min(max_shift, cx + rad) + 1):
                    sc = cls._eval_shift_ncc(bg_r, cg_r, vm_r, int(round(dx / stride)), int(round(dy / stride))) if stride > 1 else cls._eval_shift_ncc(base_g, cand_g, valid, dx, dy)
                    score_grid[(dx, dy)] = sc
                    if sc > best_ncc:
                        best_ncc = sc
                        best_dx, best_dy = dx, dy
            if stride > 1:
                # Final full-resolution ±1 refinement around (best_dx, best_dy)
                c_dx, c_dy = best_dx, best_dy
                best_ncc = cls._eval_shift_ncc(base_g, cand_g, valid, c_dx, c_dy)
                score_grid = {(0, 0): ncc_zero, (c_dx, c_dy): best_ncc}
                for dy in range(max(-max_shift, c_dy - 1), min(max_shift, c_dy + 1) + 1):
                    for dx in range(max(-max_shift, c_dx - 1), min(max_shift, c_dx + 1) + 1):
                        sc = cls._eval_shift_ncc(base_g, cand_g, valid, dx, dy)
                        score_grid[(dx, dy)] = sc
                        if sc > best_ncc:
                            best_ncc = sc
                            best_dx, best_dy = dx, dy
        else:
            best_dx, best_dy = 0, 0
            best_ncc = ncc_zero
            score_grid = {(0, 0): ncc_zero}
            for dy in range(-max_shift, max_shift + 1):
                for dx in range(-max_shift, max_shift + 1):
                    sc = cls._eval_shift_ncc(base_g, cand_g, valid, dx, dy)
                    score_grid[(dx, dy)] = sc
                    if sc > best_ncc:
                        best_ncc = sc
                        best_dx, best_dy = dx, dy

        if (best_dx == 0 and best_dy == 0) or (best_ncc - ncc_zero) < 0.0015:
            return cand_img, 0.0, 0.0, round(ncc_zero, 6), round(ncc_zero, 6)

        # Parabolic sub-pixel refinement around (best_dx, best_dy)
        def _parabolic(v_neg: float, v_mid: float, v_pos: float) -> float:
            denom = v_neg - 2.0 * v_mid + v_pos
            if abs(denom) < 1e-7:
                return 0.0
            delta = 0.5 * (v_neg - v_pos) / denom
            return max(-0.49, min(0.49, delta))

        sub_x = float(best_dx)
        sub_y = float(best_dy)
        if (best_dx - 1, best_dy) in score_grid and (best_dx + 1, best_dy) in score_grid:
            sub_x += _parabolic(score_grid[(best_dx - 1, best_dy)], best_ncc, score_grid[(best_dx + 1, best_dy)])
        if (best_dx, best_dy - 1) in score_grid and (best_dx, best_dy + 1) in score_grid:
            sub_y += _parabolic(score_grid[(best_dx, best_dy - 1)], best_ncc, score_grid[(best_dx, best_dy + 1)])

        # PIL AFFINE maps output pixel (x, y) -> input pixel (x - sub_x, y - sub_y)
        shifted = cand_img.transform(
            (bw, bh),
            Image.Transform.AFFINE,
            (1.0, 0.0, -sub_x, 0.0, 1.0, -sub_y),
            resample=Image.Resampling.BICUBIC,
            fillcolor=(255, 255, 255),
        )
        return shifted, round(sub_x, 3), round(sub_y, 3), round(ncc_zero, 6), round(best_ncc, 6)


# ---------------------------------------------------------------------------
# Main dual-path raster compositor
# ---------------------------------------------------------------------------


class PixelCompositor:
    """Executes Path-A mask-lock and Path-B deterministic surgical raster operations."""

    FONT_CANDIDATES = (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/arial.ttf",
    )

    @staticmethod
    def ensure_backends() -> None:
        if Image is None or np is None:
            raise RuntimeError("PIL (Pillow) and numpy are required for raster pixel operations.")

    @classmethod
    def load_rgb_white(cls, path: Path) -> Any:
        cls.ensure_backends()
        with Image.open(path) as raw:
            if raw.mode in ("RGBA", "LA") or (raw.mode == "P" and "transparency" in raw.info):
                rgba = raw.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.split()[3])
                return canvas
            return raw.convert("RGB")

    @staticmethod
    def save_canonical_png(img: Any, out_path: Path, dpi: int = 300) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        rgb = img.convert("RGB") if img.mode != "RGB" else img
        rgb.save(out_path, format="PNG", dpi=(dpi, dpi), optimize=False)
        return out_path

    @classmethod
    def load_prior_masks(
        cls, prior_audit_paths: list[Path], width: int, height: int
    ) -> tuple[Any, list[list[int]]]:
        mask = np.zeros((height, width), dtype=bool)
        bboxes: list[list[int]] = []
        for ap in prior_audit_paths:
            if not ap.is_file():
                continue
            try:
                data = json.loads(ap.read_text(encoding="utf-8"))
            except Exception:
                continue
            # Prefer exact saved binary mask if present and same resolution
            mp_str = data.get("edited_mask_path")
            loaded_exact = False
            if isinstance(mp_str, str) and mp_str:
                mp = ap.parent / Path(mp_str).name
                if not mp.is_file():
                    mp = Path(mp_str)
                if mp.is_file():
                    try:
                        with Image.open(mp) as m_img:
                            if m_img.size == (width, height):
                                mask |= (np.asarray(m_img.convert("L")) > 127)
                                loaded_exact = True
                    except Exception:
                        pass
            for box in data.get("edited_bboxes") or []:
                if isinstance(box, list) and len(box) == 4:
                    b = [int(v) for v in box]
                    bboxes.append(b)
                    if not loaded_exact:
                        spec = RegionSpec(bbox=b)
                        mask |= spec.rasterize(width, height)
        return mask, bboxes

    @staticmethod
    def _parse_region_list(raw_regions: list[Any] | None, width: int, height: int) -> tuple[Any, list[list[int]]]:
        mask = np.zeros((height, width), dtype=bool)
        boxes: list[list[int]] = []
        for item in raw_regions or []:
            spec = RegionSpec.from_raw(item, width, height)
            if spec is not None:
                mask |= spec.rasterize(width, height)
                boxes.append(spec.bbox)
        return mask, boxes

    @staticmethod
    def _discover_organic_diff_mask(
        base_arr: Any, cand_arr: Any, protected_mask: Any, diff_thresh: float = 14.0
    ) -> Any:
        diff_max = np.max(np.abs(cand_arr.astype(np.int16) - base_arr.astype(np.int16)), axis=-1)
        active = (diff_max >= diff_thresh) & (~protected_mask)
        if not np.any(active):
            active = (diff_max >= 4.0) & (~protected_mask)
        if not np.any(active):
            return active

        # Morphological closing + connected component cluster filtering
        if sp_ndimage is not None:
            struct = np.ones((7, 7), dtype=bool)
            closed = sp_ndimage.binary_closing(active, structure=struct)
            closed = sp_ndimage.binary_dilation(closed, iterations=2) & (~protected_mask)
            labeled, n_comp = sp_ndimage.label(closed)
            if n_comp > 0:
                sizes = np.bincount(labeled.ravel())
                sizes[0] = 0
                max_sz = int(np.max(sizes))
                keep_labels = np.where(sizes >= max(24, int(max_sz * 0.12)))[0]
                if len(keep_labels) > 0:
                    return np.isin(labeled, keep_labels) & (~protected_mask)
            return closed

        # Pure PIL MaxFilter fallback if scipy is absent
        m_img = Image.fromarray((active.astype(np.uint8) * 255))
        m_img = m_img.filter(ImageFilter.MaxFilter(size=5))
        return (np.asarray(m_img) > 127) & (~protected_mask)

    @staticmethod
    def _compute_untouched_ssim(base_arr: Any, out_arr: Any, untouched_mask: Any) -> float:
        if not np.any(untouched_mask):
            return 1.0
        # Bit-exact untouched regions mathematically yield SSIM == 1.0
        if np.array_equal(base_arr[untouched_mask], out_arr[untouched_mask]):
            return 1.0
        b_lum = (0.299 * base_arr[..., 0] + 0.587 * base_arr[..., 1] + 0.114 * base_arr[..., 2])[untouched_mask]
        o_lum = (0.299 * out_arr[..., 0] + 0.587 * out_arr[..., 1] + 0.114 * out_arr[..., 2])[untouched_mask]
        mu_b = float(np.mean(b_lum))
        mu_o = float(np.mean(o_lum))
        var_b = float(np.var(b_lum))
        var_o = float(np.var(o_lum))
        cov = float(np.mean((b_lum - mu_b) * (o_lum - mu_o)))
        c1 = (0.01 * 255.0) ** 2
        c2 = (0.03 * 255.0) ** 2
        num = (2.0 * mu_b * mu_o + c1) * (2.0 * cov + c2)
        den = (mu_b * mu_b + mu_o * mu_o + c1) * (var_b + var_o + c2)
        return round(max(0.0, min(1.0, num / max(den, 1e-8))), 6)

    @staticmethod
    def _extract_tight_bboxes(mask: Any, fallback_boxes: list[list[int]]) -> list[list[int]]:
        if not np.any(mask):
            return fallback_boxes
        if sp_ndimage is not None:
            labeled, n_comp = sp_ndimage.label(mask)
            boxes: list[list[int]] = []
            for idx in range(1, min(n_comp + 1, 16)):
                ys, xs = np.where(labeled == idx)
                if len(xs) < 9:
                    continue
                boxes.append([int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1])
            if boxes:
                return boxes
        ys, xs = np.where(mask)
        return [[int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]]

    @staticmethod
    def _check_edge_clip(base_arr: Any, out_arr: Any, changed_mask: Any) -> bool:
        if not np.any(changed_mask):
            return False
        h, w = changed_mask.shape
        border = np.zeros((h, w), dtype=bool)
        border[0, :] = True
        border[-1, :] = True
        border[:, 0] = True
        border[:, -1] = True
        border_changed = changed_mask & border
        if not np.any(border_changed):
            return False
        # Flag clipping if clean white canvas border became non-white ink
        base_white = np.min(base_arr[border_changed], axis=-1) > 245
        out_dark = np.min(out_arr[border_changed], axis=-1) < 220
        return bool(np.any(base_white & out_dark))

    @classmethod
    def _evaluate_and_save_audit(
        cls,
        base_arr: Any,
        out_arr: Any,
        effective_allowed: Any,
        protected_mask: Any,
        prior_mask: Any,
        protected_boxes: list[list[int]],
        shift_info: tuple[float, float, float, float],
        letterbox_trimmed: list[int],
        mode: str,
        audit_out: Path | None,
        notes: list[str] | None = None,
    ) -> ContinuityMetrics:
        bh, bw = base_arr.shape[:2]
        changed = np.any(out_arr != base_arr, axis=-1)
        untouched_region = ~effective_allowed

        outside_changed = int(np.sum(changed & untouched_region))
        protected_changed = int(np.sum(changed & protected_mask))
        prior_changed = int(np.sum(changed & prior_mask))
        target_changed = int(np.sum(changed & effective_allowed))
        target_mask_px = int(np.sum(effective_allowed))

        if int(np.sum(untouched_region)) > 0:
            untouched_mae = float(
                np.mean(np.abs(out_arr[untouched_region].astype(np.float32) - base_arr[untouched_region].astype(np.float32)))
            )
        else:
            untouched_mae = 0.0
        untouched_ssim = cls._compute_untouched_ssim(base_arr, out_arr, untouched_region)

        mean_de, median_de, p95_de, max_de = 0.0, 0.0, 0.0, 0.0
        if target_changed > 0:
            ch_mask = changed & effective_allowed
            de_vals = ColorScience.delta_e_cie76(base_arr[ch_mask], out_arr[ch_mask])
            mean_de = round(float(np.mean(de_vals)), 3)
            median_de = round(float(np.median(de_vals)), 3)
            p95_de = round(float(np.percentile(de_vals, 95)), 3)
            max_de = round(float(np.max(de_vals)), 3)

        effective = (target_changed > 0) and (p95_de >= 1.5)
        edge_clip = cls._check_edge_clip(base_arr, out_arr, changed)
        edited_bboxes = cls._extract_tight_bboxes(changed & effective_allowed, [])

        mask_file_str = ""
        if audit_out is not None:
            audit_out.parent.mkdir(parents=True, exist_ok=True)
            mask_path = audit_out.with_suffix(".edited_mask.png")
            mask_img = Image.fromarray(((changed & effective_allowed).astype(np.uint8) * 255), mode="L")
            mask_img.save(mask_path, format="PNG")
            mask_file_str = mask_path.name

        metrics = ContinuityMetrics(
            base_width=bw,
            base_height=bh,
            output_width=bw,
            output_height=bh,
            dpi=300,
            shift_dx=shift_info[0],
            shift_dy=shift_info[1],
            shift_ncc_before=shift_info[2],
            shift_ncc_after=shift_info[3],
            letterbox_trimmed=letterbox_trimmed,
            target_mask_pixels=target_mask_px,
            target_changed_pixels=target_changed,
            target_mean_delta_e=mean_de,
            target_median_delta_e=median_de,
            target_p95_delta_e=p95_de,
            target_max_delta_e=max_de,
            target_edit_effective=effective,
            outside_changed_pixels=outside_changed,
            protected_changed_pixels=protected_changed,
            prior_inherited_changed_pixels=prior_changed,
            untouched_mae=round(untouched_mae, 6),
            untouched_ssim=untouched_ssim,
            edge_clip_detected=edge_clip,
            edited_bboxes=edited_bboxes,
            protected_bboxes=protected_boxes,
            edited_mask_path=mask_file_str,
            mode=mode,
            notes=list(notes or []),
        )
        if audit_out is not None:
            audit_out.write_text(json.dumps(metrics.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return metrics

    @classmethod
    def lock_continuity(
        cls,
        base_path: Path,
        candidate_path: Path,
        out_path: Path,
        target_regions: list[Any] | None = None,
        protected_regions: list[Any] | None = None,
        prior_audit_paths: list[Path] | None = None,
        auto_diff: bool = False,
        hard_region_copy: bool = False,
        feather_px: float = 1.8,
        noise_floor: int = 3,
        expand_px: int = 0,
        audit_out: Path | None = None,
    ) -> ContinuityMetrics:
        """Path-A post-edit pipeline: letterbox trim -> NCC align -> 2-stage organic mask-lock."""
        cls.ensure_backends()
        base_img = cls.load_rgb_white(base_path)
        cand_raw = cls.load_rgb_white(candidate_path)
        bw, bh = base_img.size

        cand_trimmed, trim_box = RegistrationEngine.strip_letterbox(cand_raw, (bw, bh))

        # Parse spatial masks
        prior_mask, prior_boxes = cls.load_prior_masks(prior_audit_paths or [], bw, bh)
        explicit_prot, prot_boxes = cls._parse_region_list(protected_regions, bw, bh)
        protected_mask = explicit_prot | prior_mask
        all_prot_boxes = prot_boxes + prior_boxes

        target_mask = np.zeros((bh, bw), dtype=bool)
        if target_regions:
            for item in target_regions:
                spec = RegionSpec.from_raw(item, bw, bh)
                if spec is not None:
                    target_mask |= spec.rasterize(bw, bh, expand_px=expand_px)

        # Register candidate onto base ignoring the target ROI so the edit doesn't pull shift
        aligned_img, dx, dy, ncc_b, ncc_a = RegistrationEngine.align_translation(
            base_img,
            cand_trimmed,
            exclude_mask=target_mask if np.any(target_mask) else None,
        )

        base_arr = np.asarray(base_img, dtype=np.uint8)
        cand_arr = np.asarray(aligned_img, dtype=np.uint8)

        # Stage 1: Spatial + Precedence allowed mask
        if np.any(target_mask) and not auto_diff:
            allowed_mask = target_mask
        else:
            organic = cls._discover_organic_diff_mask(base_arr, cand_arr, protected_mask)
            allowed_mask = (organic & target_mask) if np.any(target_mask) else organic

        effective_allowed = allowed_mask & (~protected_mask)

        # Stage 2: Organic diff-aware feathering strictly clamped inside effective_allowed
        if hard_region_copy:
            alpha = effective_allowed.astype(np.float32)
            if feather_px > 0.25 and np.any(effective_allowed):
                a_img = Image.fromarray((alpha * 255).astype(np.uint8), mode="L").filter(
                    ImageFilter.GaussianBlur(radius=min(feather_px, 2.0))
                )
                alpha = np.asarray(a_img, dtype=np.float32) / 255.0
                alpha[~effective_allowed] = 0.0
        else:
            diff_mag = np.max(np.abs(cand_arr.astype(np.int16) - base_arr.astype(np.int16)), axis=-1)
            active_in_roi = effective_allowed & (diff_mag >= noise_floor)
            if not np.any(active_in_roi) and np.any(effective_allowed):
                active_in_roi = effective_allowed
            if feather_px > 0.25 and np.any(active_in_roi):
                a_img = Image.fromarray((active_in_roi.astype(np.uint8) * 255), mode="L").filter(
                    ImageFilter.GaussianBlur(radius=min(feather_px, 3.0))
                )
                alpha = np.asarray(a_img, dtype=np.float32) / 255.0
                alpha[active_in_roi] = np.maximum(alpha[active_in_roi], 0.92)
            else:
                alpha = active_in_roi.astype(np.float32)
            # Hard mathematical clamp outside effective_allowed
            alpha[~effective_allowed] = 0.0

        # Exact bit-preserving composition
        out_arr = base_arr.copy()
        blend_px = alpha > 0.0
        if np.any(blend_px):
            a3 = alpha[blend_px, None]
            blended = np.round(base_arr[blend_px].astype(np.float32) * (1.0 - a3) + cand_arr[blend_px].astype(np.float32) * a3)
            out_arr[blend_px] = np.clip(blended, 0, 255).astype(np.uint8)
        # Double-lock untouched pixels bit-exact
        out_arr[~effective_allowed] = base_arr[~effective_allowed]

        cls.save_canonical_png(Image.fromarray(out_arr, mode="RGB"), out_path, dpi=300)
        return cls._evaluate_and_save_audit(
            base_arr=base_arr,
            out_arr=out_arr,
            effective_allowed=effective_allowed,
            protected_mask=protected_mask,
            prior_mask=prior_mask,
            protected_boxes=all_prot_boxes,
            shift_info=(dx, dy, ncc_b, ncc_a),
            letterbox_trimmed=trim_box,
            mode="lock_continuity",
            audit_out=audit_out,
        )

    # -----------------------------------------------------------------------
    # Path-B deterministic surgical raster operations
    # -----------------------------------------------------------------------

    @classmethod
    def _load_font(cls, size: int) -> Any:
        for fp in cls.FONT_CANDIDATES:
            if os.path.isfile(fp):
                try:
                    return ImageFont.truetype(fp, size=max(10, size))
                except Exception:
                    continue
        return ImageFont.load_default()

    @staticmethod
    def _sample_border_color(arr: Any, box: list[int], pad: int = 3) -> tuple[int, int, int]:
        h, w = arr.shape[:2]
        x0, y0, x1, y1 = box
        samples: list[Any] = []
        if y0 > 0:
            samples.append(arr[max(0, y0 - pad) : y0, x0:x1].reshape(-1, 3))
        if y1 < h:
            samples.append(arr[y1 : min(h, y1 + pad), x0:x1].reshape(-1, 3))
        if x0 > 0:
            samples.append(arr[y0:y1, max(0, x0 - pad) : x0].reshape(-1, 3))
        if x1 < w:
            samples.append(arr[y0:y1, x1 : min(w, x1 + pad)].reshape(-1, 3))
        non_empty = [s for s in samples if s.size > 0]
        if not non_empty:
            return (255, 255, 255)
        cat = np.concatenate(non_empty, axis=0)
        med = np.median(cat, axis=0)
        return (int(round(med[0])), int(round(med[1])), int(round(med[2])))

    @classmethod
    def _op_transplant(
        cls,
        work_arr: Any,
        op: dict[str, Any],
        default_ref: Any | None,
        bw: int,
        bh: int,
        notes: list[str],
    ) -> Any:
        src_img = default_ref
        if isinstance(op.get("source"), str) and Path(op["source"]).is_file():
            src_img = cls.load_rgb_white(Path(op["source"]))
        if src_img is None:
            notes.append("transplant_skipped:missing_reference_image")
            return np.zeros((bh, bw), dtype=bool)

        rw, rh = src_img.size
        dst_spec = RegionSpec.from_raw(op.get("dst_bbox") or op.get("target_bbox") or op.get("bbox"), bw, bh)
        if dst_spec is None:
            notes.append("transplant_skipped:missing_dst_bbox")
            return np.zeros((bh, bw), dtype=bool)

        src_raw = op.get("src_bbox") or op.get("source_bbox")
        if src_raw is not None:
            src_spec = RegionSpec.from_raw(src_raw, rw, rh)
        else:
            # Cross-resolution proportional projection from dst_bbox
            sx = rw / float(max(1, bw))
            sy = rh / float(max(1, bh))
            db = dst_spec.bbox
            src_spec = RegionSpec(
                bbox=[
                    max(0, min(rw, int(round(db[0] * sx)))),
                    max(0, min(rh, int(round(db[1] * sy)))),
                    max(0, min(rw, int(round(db[2] * sx)))),
                    max(0, min(rh, int(round(db[3] * sy)))),
                ]
            )
        if src_spec is None or src_spec.bbox[2] <= src_spec.bbox[0] or src_spec.bbox[3] <= src_spec.bbox[1]:
            notes.append("transplant_skipped:empty_src_bbox")
            return np.zeros((bh, bw), dtype=bool)

        patch = src_img.crop(tuple(src_spec.bbox))
        if op.get("trim_src_margin", False):
            p_arr = np.asarray(patch, dtype=np.uint8)
            non_bg = np.min(p_arr, axis=-1) < 245
            if np.any(non_bg):
                ys, xs = np.where(non_bg)
                pad_m = int(op.get("trim_pad_px", 4))
                patch = patch.crop((
                    max(0, int(xs.min()) - pad_m),
                    max(0, int(ys.min()) - pad_m),
                    min(patch.size[0], int(xs.max()) + 1 + pad_m),
                    min(patch.size[1], int(ys.max()) + 1 + pad_m),
                ))

        dx0, dy0, dx1, dy1 = dst_spec.bbox
        dw, dh = max(1, dx1 - dx0), max(1, dy1 - dy0)
        bg_mode = str(op.get("bg_match") or "sample_border").lower()
        bg_rgb = (255, 255, 255) if bg_mode == "white" else cls._sample_border_color(work_arr, dst_spec.bbox)

        if op.get("clear_dst_first", True):
            work_arr[dy0:dy1, dx0:dx1] = np.array(bg_rgb, dtype=np.uint8)

        fit_mode = str(op.get("fit_mode") or "contain").lower()
        pw, ph = patch.size
        if fit_mode == "stretch":
            resized = patch.resize((dw, dh), Image.Resampling.LANCZOS)
            ox, oy = dx0, dy0
        elif fit_mode == "cover":
            scale = max(dw / float(max(1, pw)), dh / float(max(1, ph)))
            nw, nh = max(1, int(round(pw * scale))), max(1, int(round(ph * scale)))
            scaled = patch.resize((nw, nh), Image.Resampling.LANCZOS)
            cx, cy = (nw - dw) // 2, (nh - dh) // 2
            resized = scaled.crop((cx, cy, cx + dw, cy + dh))
            ox, oy = dx0, dy0
        else:
            # Aspect-ratio preserving "contain" placement
            scale = min(dw / float(max(1, pw)), dh / float(max(1, ph)))
            nw, nh = max(1, int(round(pw * scale))), max(1, int(round(ph * scale)))
            resized = patch.resize((nw, nh), Image.Resampling.LANCZOS)
            ox = dx0 + (dw - nw) // 2
            oy = dy0 + (dh - nh) // 2

        r_arr = np.asarray(resized, dtype=np.uint8)
        rh2, rw2 = r_arr.shape[:2]
        feather = float(op.get("feather_px", 1.0))
        if feather > 0.2 and rw2 > 6 and rh2 > 6:
            fmask = Image.new("L", (rw2, rh2), 255)
            fdraw = ImageDraw.Draw(fmask)
            fdraw.rectangle([0, 0, rw2 - 1, rh2 - 1], outline=0, width=1)
            fmask = fmask.filter(ImageFilter.GaussianBlur(radius=min(feather, 2.0)))
            fa = (np.asarray(fmask, dtype=np.float32) / 255.0)[..., None]
            dst_slice = work_arr[oy : oy + rh2, ox : ox + rw2].astype(np.float32)
            work_arr[oy : oy + rh2, ox : ox + rw2] = np.clip(
                np.round(dst_slice * (1.0 - fa) + r_arr.astype(np.float32) * fa), 0, 255
            ).astype(np.uint8)
        else:
            work_arr[oy : oy + rh2, ox : ox + rw2] = r_arr
        notes.append(f"transplant:{src_spec.bbox}->({ox},{oy},{ox+rw2},{oy+rh2}) fit={fit_mode}")
        return dst_spec.rasterize(bw, bh)

    @classmethod
    def _op_recolor(cls, work_arr: Any, op: dict[str, Any], bw: int, bh: int, notes: list[str]) -> Any:
        spec = RegionSpec.from_raw(op, bw, bh)
        if spec is None:
            return np.zeros((bh, bw), dtype=bool)
        roi_mask = spec.rasterize(bw, bh)
        target_rgb = ColorScience.parse_rgb(op.get("target_color") or op.get("color") or "#1565C0")
        t_pil = Image.new("RGB", (1, 1), target_rgb).convert("HSV")
        t_h, t_s, t_v = t_pil.getpixel((0, 0))

        x0, y0, x1, y1 = spec.bbox
        sub_rgb = work_arr[y0:y1, x0:x1]
        sub_mask = roi_mask[y0:y1, x0:x1]
        sub_hsv = np.asarray(Image.fromarray(sub_rgb, mode="RGB").convert("HSV"), dtype=np.float32)

        h_ch = sub_hsv[..., 0]
        s_ch = sub_hsv[..., 1] / 255.0
        v_ch = sub_hsv[..., 2] / 255.0

        # Preserve dark ink/outlines and pure-white paper background
        is_dark_ink = (v_ch < 0.22) & (s_ch < 0.28)
        is_white_bg = (v_ch > 0.94) & (s_ch < 0.08)
        min_sat = float(op.get("min_saturation", 0.08))
        active = sub_mask & (~is_dark_ink) & (~is_white_bg) & (s_ch >= min_sat)

        hue_range = op.get("source_hue_range")
        if isinstance(hue_range, (list, tuple)) and len(hue_range) == 2:
            h_deg = h_ch * (360.0 / 255.0)
            lo_h, hi_h = float(hue_range[0]) % 360.0, float(hue_range[1]) % 360.0
            if lo_h <= hi_h:
                active &= (h_deg >= lo_h) & (h_deg <= hi_h)
            else:
                active &= (h_deg >= lo_h) | (h_deg <= hi_h)

        if np.any(active):
            strength = float(op.get("strength", 0.92))
            new_hsv = sub_hsv.copy()
            new_hsv[active, 0] = float(t_h)
            new_hsv[active, 1] = np.clip(
                sub_hsv[active, 1] * (1.0 - strength) + max(float(t_s), 90.0) * strength, 0, 255
            )
            # Preserve local luminance shading while gently nudging toward target value
            val_blend = float(op.get("value_blend", 0.25))
            new_hsv[active, 2] = np.clip(
                sub_hsv[active, 2] * (1.0 - val_blend) + float(t_v) * val_blend, 18, 250
            )
            recolored = np.asarray(Image.fromarray(new_hsv.astype(np.uint8), mode="HSV").convert("RGB"), dtype=np.uint8)
            sub_rgb[active] = recolored[active]
            work_arr[y0:y1, x0:x1] = sub_rgb
            notes.append(f"recolor:{ColorScience.to_hex(target_rgb)} px={int(np.sum(active))}")
        return roi_mask

    @classmethod
    def _op_material(cls, work_arr: Any, op: dict[str, Any], bw: int, bh: int, notes: list[str]) -> Any:
        spec = RegionSpec.from_raw(op, bw, bh)
        if spec is None:
            return np.zeros((bh, bw), dtype=bool)
        roi_mask = spec.rasterize(bw, bh)
        style = str(op.get("material") or op.get("style") or "metallic").strip().lower()
        x0, y0, x1, y1 = spec.bbox
        sub = work_arr[y0:y1, x0:x1].astype(np.float32)
        sh, sw = sub.shape[:2]
        if sh < 2 or sw < 2:
            return roi_mask
        smask = roi_mask[y0:y1, x0:x1]
        bg_white = (np.min(sub, axis=-1) > 242.0) & (np.max(sub, axis=-1) - np.min(sub, axis=-1) < 12.0)
        dark_ink = np.max(sub, axis=-1) < 42.0
        fg = smask & (~bg_white) & (~dark_ink)
        if not np.any(fg):
            fg = smask & (~bg_white)
        if not np.any(fg):
            return roi_mask

        yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
        xn = (xx / float(max(1, sw - 1))) * 2.0 - 1.0
        yn = (yy / float(max(1, sh - 1))) * 2.0 - 1.0
        diag = (xn * 0.72 + yn * 0.68)

        if style == "metallic":
            sheen = np.exp(-((diag + 0.18) ** 2) / 0.055) * 95.0 - np.exp(-((diag - 0.55) ** 2) / 0.14) * 38.0
            gray_base = np.mean(sub, axis=-1, keepdims=True)
            styled = sub * 0.72 + gray_base * 0.28 + sheen[..., None]
        elif style == "glossy":
            spec_spot = np.exp(-(((xn + 0.35) ** 2) / 0.12 + ((yn + 0.38) ** 2) / 0.09)) * 105.0
            styled = sub * 1.06 + spec_spot[..., None] - 8.0
        elif style == "matte":
            avg = np.mean(sub[fg], axis=0)
            styled = sub * 0.78 + avg * 0.22 - diag[..., None] * 10.0
        elif style == "ceramic":
            rim = np.exp(-(((xn + 0.28) ** 2) + ((yn + 0.30) ** 2)) / 0.22) * 58.0
            styled = sub * 0.94 + np.array([10.0, 10.0, 12.0]) + rim[..., None]
        else:  # glass
            rim = np.clip((xn * xn + yn * yn - 0.55) * 85.0, 0.0, 70.0)
            glint = np.exp(-((diag + 0.32) ** 2) / 0.03) * 82.0
            styled = sub * 0.62 + 255.0 * 0.38 + glint[..., None] - rim[..., None] * 0.35

        sub[fg] = np.clip(styled[fg], 0.0, 255.0)
        work_arr[y0:y1, x0:x1] = np.round(sub).astype(np.uint8)
        notes.append(f"material:{style} px={int(np.sum(fg))}")
        return roi_mask

    @classmethod
    def _op_shape(cls, work_arr: Any, op: dict[str, Any], bw: int, bh: int, notes: list[str]) -> Any:
        spec = RegionSpec.from_raw(op, bw, bh)
        if spec is None:
            return np.zeros((bh, bw), dtype=bool)
        x0, y0, x1, y1 = spec.bbox
        dw, dh = max(2, x1 - x0), max(2, y1 - y0)
        shape_kind = str(op.get("shape") or op.get("shape_kind") or "rounded_rect").strip().lower()
        fill_rgb = ColorScience.parse_rgb(op.get("fill") or op.get("color") or "#1976D2")
        stroke_rgb = ColorScience.parse_rgb(op.get("stroke") or "#1A2332")
        stroke_w = max(1, int(op.get("stroke_width", 2)))
        bg_rgb = cls._sample_border_color(work_arr, spec.bbox)

        # 2x supersampled anti-aliased rendering
        scale = 2
        patch = Image.new("RGB", (dw * scale, dh * scale), bg_rgb)
        draw = ImageDraw.Draw(patch)
        pad = stroke_w * scale + 2
        box2 = [pad, pad, dw * scale - pad - 1, dh * scale - pad - 1]
        cx, cy = (dw * scale) / 2.0, (dh * scale) / 2.0
        rx, ry = max(2.0, (dw * scale) / 2.0 - pad), max(2.0, (dh * scale) / 2.0 - pad)

        if shape_kind in {"ellipse", "oval"}:
            draw.ellipse(box2, fill=fill_rgb, outline=stroke_rgb, width=stroke_w * scale)
        elif shape_kind == "circle":
            rad = min(rx, ry)
            draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=fill_rgb, outline=stroke_rgb, width=stroke_w * scale)
        elif shape_kind == "diamond":
            pts = [(cx, cy - ry), (cx + rx, cy), (cx, cy + ry), (cx - rx, cy)]
            draw.polygon(pts, fill=fill_rgb, outline=stroke_rgb, width=stroke_w * scale)
        elif shape_kind == "hexagon":
            pts = [
                (cx + rx * math.cos(math.radians(60 * k)), cy + ry * math.sin(math.radians(60 * k)))
                for k in range(6)
            ]
            draw.polygon(pts, fill=fill_rgb, outline=stroke_rgb, width=stroke_w * scale)
        elif shape_kind == "rect":
            draw.rectangle(box2, fill=fill_rgb, outline=stroke_rgb, width=stroke_w * scale)
        else:
            radius = int(min(dw, dh) * scale * 0.18)
            draw.rounded_rectangle(box2, radius=max(4, radius), fill=fill_rgb, outline=stroke_rgb, width=stroke_w * scale)

        down = patch.resize((dw, dh), Image.Resampling.LANCZOS)
        work_arr[y0:y1, x0:x1] = np.asarray(down, dtype=np.uint8)
        notes.append(f"shape:{shape_kind} fill={ColorScience.to_hex(fill_rgb)}")
        return spec.rasterize(bw, bh)

    @classmethod
    def _op_erase(cls, work_arr: Any, op: dict[str, Any], bw: int, bh: int, notes: list[str]) -> Any:
        spec = RegionSpec.from_raw(op, bw, bh)
        if spec is None:
            return np.zeros((bh, bw), dtype=bool)
        x0, y0, x1, y1 = spec.bbox
        bg_rgb = ColorScience.parse_rgb(op["fill"]) if op.get("fill") else cls._sample_border_color(work_arr, spec.bbox)
        roi_mask = spec.rasterize(bw, bh)
        work_arr[roi_mask] = np.array(bg_rgb, dtype=np.uint8)
        notes.append(f"erase:bg={ColorScience.to_hex(bg_rgb)}")
        return roi_mask

    @classmethod
    def _op_label(cls, work_arr: Any, op: dict[str, Any], bw: int, bh: int, notes: list[str]) -> Any:
        spec = RegionSpec.from_raw(op, bw, bh)
        if spec is None:
            return np.zeros((bh, bw), dtype=bool)
        text = str(op.get("text") or "").strip()
        if not text:
            return np.zeros((bh, bw), dtype=bool)
        x0, y0, x1, y1 = spec.bbox
        bg_rgb = ColorScience.parse_rgb(op["bg_color"]) if op.get("bg_color") else cls._sample_border_color(work_arr, spec.bbox)
        fg_rgb, adjusted, ratio = ColorScience.enforce_wcag_text_color(op.get("color") or "#1A2332", bg_rgb=bg_rgb)

        if op.get("clear_bg", True):
            work_arr[y0:y1, x0:x1] = np.array(bg_rgb, dtype=np.uint8)

        pil_img = Image.fromarray(work_arr, mode="RGB")
        draw = ImageDraw.Draw(pil_img)
        font_sz = int(op.get("font_size") or max(14, int((y1 - y0) * 0.55)))
        font = cls._load_font(font_sz)
        tb = draw.textbbox((0, 0), text, font=font)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        tx = x0 + max(0, ((x1 - x0) - tw) // 2) - tb[0]
        ty = y0 + max(0, ((y1 - y0) - th) // 2) - tb[1]
        draw.text((tx, ty), text, fill=fg_rgb, font=font)
        work_arr[:, :, :] = np.asarray(pil_img, dtype=np.uint8)
        notes.append(f"label:wcag={ratio:.2f}:adjusted={adjusted}")
        return spec.rasterize(bw, bh)

    @classmethod
    def _op_arrow(cls, work_arr: Any, op: dict[str, Any], bw: int, bh: int, notes: list[str]) -> Any:
        start = op.get("start") or op.get("from")
        end = op.get("end") or op.get("to")
        if not (isinstance(start, (list, tuple)) and isinstance(end, (list, tuple)) and len(start) >= 2 and len(end) >= 2):
            return np.zeros((bh, bw), dtype=bool)
        sx, sy = float(start[0]), float(start[1])
        ex, ey = float(end[0]), float(end[1])
        if max(sx, sy, ex, ey) <= 1.0001:
            sx, ex = sx * bw, ex * bw
            sy, ey = sy * bh, ey * bh
        pad = int(op.get("head_size", 14)) + int(op.get("width", 3)) + 4
        x0 = max(0, int(min(sx, ex)) - pad)
        y0 = max(0, int(min(sy, ey)) - pad)
        x1 = min(bw, int(max(sx, ex)) + pad)
        y1 = min(bh, int(max(sy, ey)) + pad)
        dw, dh = max(2, x1 - x0), max(2, y1 - y0)
        color, _, _ = ColorScience.enforce_wcag_text_color(op.get("color") or "#C62828", bg_rgb=(255, 255, 255), min_ratio=3.5)

        scale = 2
        patch = Image.fromarray(work_arr[y0:y1, x0:x1], mode="RGB").resize((dw * scale, dh * scale), Image.Resampling.LANCZOS)
        draw = ImageDraw.Draw(patch)
        p0 = ((sx - x0) * scale, (sy - y0) * scale)
        p1 = ((ex - x0) * scale, (ey - y0) * scale)
        w2 = max(2, int(op.get("width", 3)) * scale)
        draw.line([p0, p1], fill=color, width=w2)
        ang = math.atan2(p1[1] - p0[1], p1[0] - p0[0])
        hsz = float(op.get("head_size", 14)) * scale
        left_pt = (p1[0] - hsz * math.cos(ang - 0.45), p1[1] - hsz * math.sin(ang - 0.45))
        right_pt = (p1[0] - hsz * math.cos(ang + 0.45), p1[1] - hsz * math.sin(ang + 0.45))
        draw.polygon([p1, left_pt, right_pt], fill=color)
        work_arr[y0:y1, x0:x1] = np.asarray(patch.resize((dw, dh), Image.Resampling.LANCZOS), dtype=np.uint8)
        notes.append(f"arrow:({int(sx)},{int(sy)})->({int(ex)},{int(ey)})")
        return RegionSpec(bbox=[x0, y0, x1, y1]).rasterize(bw, bh)

    @classmethod
    def apply_ops(
        cls,
        base_path: Path,
        ops: list[dict[str, Any]],
        out_path: Path,
        reference_path: Path | None = None,
        protected_regions: list[Any] | None = None,
        prior_audit_paths: list[Path] | None = None,
        audit_out: Path | None = None,
    ) -> ContinuityMetrics:
        """Executes Path-B deterministic ops under strict protected + prior-audit mask lock."""
        cls.ensure_backends()
        base_img = cls.load_rgb_white(base_path)
        bw, bh = base_img.size
        ref_img = cls.load_rgb_white(reference_path) if (reference_path and reference_path.is_file()) else None

        base_arr = np.asarray(base_img, dtype=np.uint8)
        work_arr = base_arr.copy()

        prior_mask, prior_boxes = cls.load_prior_masks(prior_audit_paths or [], bw, bh)
        explicit_prot, prot_boxes = cls._parse_region_list(protected_regions, bw, bh)
        protected_mask = explicit_prot | prior_mask
        all_prot_boxes = prot_boxes + prior_boxes

        allowed_mask = np.zeros((bh, bw), dtype=bool)
        notes: list[str] = []

        dispatch = {
            "recolor": cls._op_recolor,
            "material": cls._op_material,
            "shape": cls._op_shape,
            "erase": cls._op_erase,
            "label": cls._op_label,
            "arrow": cls._op_arrow,
        }

        for op in ops:
            if not isinstance(op, dict):
                continue
            kind = str(op.get("op") or op.get("action") or op.get("type") or "").strip().lower()
            if kind == "transplant":
                m = cls._op_transplant(work_arr, op, ref_img, bw, bh, notes)
                allowed_mask |= m
            elif kind in dispatch:
                m = dispatch[kind](work_arr, op, bw, bh, notes)
                allowed_mask |= m
            else:
                notes.append(f"unsupported_raster_op:{kind}")

        effective_allowed = allowed_mask & (~protected_mask)
        # Hard mathematical lock: restore EVERY pixel outside effective_allowed bit-exact
        work_arr[~effective_allowed] = base_arr[~effective_allowed]

        cls.save_canonical_png(Image.fromarray(work_arr, mode="RGB"), out_path, dpi=300)
        return cls._evaluate_and_save_audit(
            base_arr=base_arr,
            out_arr=work_arr,
            effective_allowed=effective_allowed,
            protected_mask=protected_mask,
            prior_mask=prior_mask,
            protected_boxes=all_prot_boxes,
            shift_info=(0.0, 0.0, 1.0, 1.0),
            letterbox_trimmed=[0, 0, 0, 0],
            mode="apply_raster_ops",
            audit_out=audit_out,
            notes=notes,
        )
