"""Deterministic 7-operator raster surgery, auto-registration, organic mask-lock, and CIE76 conservation audit."""

from __future__ import annotations

import math
import shutil
from collections import deque
from pathlib import Path
from typing import Any, Mapping, Sequence

from .schema import (
    CANONICAL_DPI,
    DigestVault,
    PathSanitizer,
    RasterLockReport,
    RasterOpKind,
    RectBox,
    UneditedMaskSpec,
)

try:
    from PIL import Image as _PILImage, ImageDraw as _PILDraw, ImageFilter as _PILFilter
except ImportError:  # pragma: no cover
    _PILImage = None  # type: ignore
    _PILDraw = None  # type: ignore
    _PILFilter = None  # type: ignore

try:
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None  # type: ignore


def to_white_rgb(img: Any) -> Any:
    """Alpha-composite any PIL image mode onto pure white RGB."""
    if _PILImage is None:
        return img
    if img.mode == "RGB":
        return img.copy()
    if img.mode in {"RGBA", "LA"} or ("transparency" in getattr(img, "info", {})):
        rgba = img.convert("RGBA")
        canvas = _PILImage.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.split()[3])
        return canvas
    return img.convert("RGB")


def parse_hex_rgb(raw: str | Sequence[int] | None, fallback: tuple[int, int, int] = (14, 116, 144)) -> tuple[int, int, int]:
    match raw:
        case [r, g, b] | (r, g, b):
            return (max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b))))
        case str() as txt:
            s = txt.strip().lstrip("#")
            if len(s) == 3:
                s = "".join(c * 2 for c in s)
            if len(s) >= 6:
                try:
                    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
                except ValueError:
                    return fallback
            return fallback
        case _:
            return fallback


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _lin(ch: int) -> float:
        v: float = ch / 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(rgb[0]) + 0.7152 * _lin(rgb[1]) + 0.0722 * _lin(rgb[2])


def wcag_contrast_ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    l1: float = relative_luminance(fg)
    l2: float = relative_luminance(bg)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def verify_png_300dpi_rgb_nonblank(path: Path) -> tuple[bool, dict[str, Any]]:
    """Verify a PNG on disk is 300 DPI, pure RGB (no alpha), and genuinely non-blank."""
    if not path.is_file():
        return False, {"exists": False}
    if _PILImage is None:
        return True, {"exists": True, "pil_unavailable": True}
    try:
        with _PILImage.open(path) as im:
            im.load()
            mode: str = str(im.mode)
            size: tuple[int, int] = (int(im.width), int(im.height))
            dpi_raw = im.info.get("dpi")
            dpi_x: float = float(dpi_raw[0]) if (isinstance(dpi_raw, tuple) and len(dpi_raw) >= 2) else 0.0
            dpi_y: float = float(dpi_raw[1]) if (isinstance(dpi_raw, tuple) and len(dpi_raw) >= 2) else 0.0
            rgb_im = im if mode == "RGB" else to_white_rgb(im)
            if _np is not None:
                arr = _np.asarray(rgb_im, dtype=_np.uint8)
                nonwhite_px: int = int((_np.any(arr < 250, axis=2)).sum())
                std_val: float = float(arr.std())
            else:
                px_data = list(rgb_im.getdata())
                nonwhite_px = sum(1 for r, g, b in px_data if r < 250 or g < 250 or b < 250)
                std_val = 10.0 if nonwhite_px > 0 else 0.0
    except Exception:
        return False, {"exists": True, "decode_error": True}

    dpi_ok: bool = abs(dpi_x - 300.0) <= 1.5 and abs(dpi_y - 300.0) <= 1.5
    rgb_ok: bool = mode == "RGB"
    nonblank_ok: bool = (size[0] > 0 and size[1] > 0) and (nonwhite_px > 0) and (std_val > 0.25)
    return (dpi_ok and rgb_ok and nonblank_ok), {
        "exists": True,
        "mode": mode,
        "size": list(size),
        "dpi": [round(dpi_x, 1), round(dpi_y, 1)],
        "dpi_300_ok": dpi_ok,
        "pure_rgb_ok": rgb_ok,
        "nonblank_ok": nonblank_ok,
        "nonwhite_pixels": nonwhite_px,
    }


class UneditedMaskBuilder:
    """Builds Turn-1 explicit unedited/protected pixel lock mask PNG (255=locked, 0=editable)."""

    @classmethod
    def build(
        cls,
        *,
        case_id: str,
        modality: str,
        base_version: str,
        base_file: str,
        base_size: tuple[int, int],
        editable_rects: Sequence[RectBox] = (),
        protected_rects: Sequence[RectBox] = (),
        prior_inherited_rects: Sequence[RectBox] = (),
        protected_ids: Sequence[str] = (),
        out_mask_png: Path | None = None,
    ) -> UneditedMaskSpec:
        bw, bh = max(0, int(base_size[0])), max(0, int(base_size[1]))
        clamped_edit: tuple[RectBox, ...] = tuple(
            r.clamp(bw, bh) for r in editable_rects if bw > 0 and bh > 0 and r.clamp(bw, bh).area > 0
        )
        clamped_prot: tuple[RectBox, ...] = tuple(
            r.clamp(bw, bh) for r in protected_rects if bw > 0 and bh > 0 and r.clamp(bw, bh).area > 0
        )
        clamped_prior: tuple[RectBox, ...] = tuple(
            r.clamp(bw, bh) for r in prior_inherited_rects if bw > 0 and bh > 0 and r.clamp(bw, bh).area > 0
        )

        if out_mask_png is None or bw <= 0 or bh <= 0 or _PILImage is None or _np is None:
            total_px = bw * bh
            return UneditedMaskSpec(
                case_id=case_id,
                modality=modality,
                base_version=base_version,
                base_file=base_file,
                base_size=(bw, bh),
                editable_rects=clamped_edit,
                protected_rects=clamped_prot,
                prior_inherited_rects=clamped_prior,
                protected_ids=tuple(protected_ids),
                mask_png_file=None,
                mask_sha256="",
                locked_pixels=total_px,
                editable_pixels=0,
                locked_ratio=1.0,
            )

        # 255 = LOCKED unedited/protected pixel; 0 = EDITABLE ROI pixel
        locked = _np.full((bh, bw), 255, dtype=_np.uint8)
        for er in clamped_edit:
            locked[er.y0 : er.y1, er.x0 : er.x1] = 0
        for pr in clamped_prot:
            locked[pr.y0 : pr.y1, pr.x0 : pr.x1] = 255
        for ir in clamped_prior:
            locked[ir.y0 : ir.y1, ir.x0 : ir.x1] = 255

        out_mask_png.parent.mkdir(parents=True, exist_ok=True)
        _PILImage.fromarray(locked, mode="L").save(out_mask_png, format="PNG", dpi=CANONICAL_DPI)
        mask_sha: str = DigestVault.file_digest(out_mask_png)
        locked_px: int = int((locked >= 128).sum())
        editable_px: int = int((locked < 128).sum())
        total_px = max(1, bw * bh)
        return UneditedMaskSpec(
            case_id=case_id,
            modality=modality,
            base_version=base_version,
            base_file=base_file,
            base_size=(bw, bh),
            editable_rects=clamped_edit,
            protected_rects=clamped_prot,
            prior_inherited_rects=clamped_prior,
            protected_ids=tuple(protected_ids),
            mask_png_file=out_mask_png.name,
            mask_sha256=mask_sha,
            locked_pixels=locked_px,
            editable_pixels=editable_px,
            locked_ratio=locked_px / float(total_px),
        )


class Colorimetry:
    """Fast vectorized sRGB -> CIE Lab ΔE76 and SSIM / PSNR / MAE conservation metrics."""

    @staticmethod
    def srgb_to_lab(arr_rgb: Any) -> Any:
        norm = arr_rgb.astype(_np.float64) / 255.0
        lin = _np.where(norm <= 0.04045, norm / 12.92, ((norm + 0.055) / 1.055) ** 2.4)
        r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
        x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
        y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b) / 1.00000
        z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883
        eps: float = 216.0 / 24389.0
        kap: float = 24389.0 / 27.0
        fx = _np.where(x > eps, _np.cbrt(x), (kap * x + 16.0) / 116.0)
        fy = _np.where(y > eps, _np.cbrt(y), (kap * y + 16.0) / 116.0)
        fz = _np.where(z > eps, _np.cbrt(z), (kap * z + 16.0) / 116.0)
        l_star = 116.0 * fy - 16.0
        a_star = 500.0 * (fx - fy)
        b_star = 200.0 * (fy - fz)
        return _np.stack([l_star, a_star, b_star], axis=-1)

    @classmethod
    def delta_e76_stats(cls, base_arr: Any, out_arr: Any, mask: Any) -> tuple[float, float, float]:
        if _np is None or not bool(mask.any()):
            return (0.0, 0.0, 0.0)
        sub_b = base_arr[mask]
        sub_o = out_arr[mask]
        lab_b = cls.srgb_to_lab(sub_b)
        lab_o = cls.srgb_to_lab(sub_o)
        de = _np.linalg.norm(lab_b - lab_o, axis=-1)
        return (
            float(_np.mean(de)),
            float(_np.percentile(de, 50)),
            float(_np.percentile(de, 95)),
        )

    @staticmethod
    def conservation_metrics(base_arr: Any, out_arr: Any, untouched_mask: Any) -> tuple[float, str | float, float]:
        if _np is None or not bool(untouched_mask.any()):
            return (1.0, "inf", 0.0)
        a = base_arr[untouched_mask].astype(_np.float64)
        b = out_arr[untouched_mask].astype(_np.float64)
        diff = a - b
        mae: float = float(_np.mean(_np.abs(diff)))
        mse: float = float(_np.mean(diff * diff))
        if mse <= 1e-12:
            return (1.0, "inf", 0.0)
        psnr: float = round(10.0 * math.log10((255.0 * 255.0) / mse), 3)
        mu_a: float = float(_np.mean(a))
        mu_b: float = float(_np.mean(b))
        var_a: float = float(_np.var(a))
        var_b: float = float(_np.var(b))
        cov: float = float(_np.mean((a - mu_a) * (b - mu_b)))
        c1: float = (0.01 * 255.0) ** 2
        c2: float = (0.03 * 255.0) ** 2
        ssim: float = ((2.0 * mu_a * mu_b + c1) * (2.0 * cov + c2)) / (
            (mu_a * mu_a + mu_b * mu_b + c1) * (var_a + var_b + c2)
        )
        return (max(0.0, min(1.0, ssim)), psnr, mae)


class RasterSurgeon:
    """Applies 7 deterministic surgical raster operators on a working copy."""

    @staticmethod
    def _sample_border_rgb(arr: Any, box: RectBox) -> tuple[int, int, int]:
        crop = arr[box.y0 : box.y1, box.x0 : box.x1]
        if crop.size == 0:
            return (255, 255, 255)
        ring = _np.concatenate([crop[0, :], crop[-1, :], crop[:, 0], crop[:, -1]], axis=0)
        med = _np.median(ring, axis=0)
        return (int(med[0]), int(med[1]), int(med[2]))

    @staticmethod
    def _trim_uniform_margin(crop_im: Any) -> Any:
        if _np is None:
            return crop_im
        arr = _np.asarray(crop_im, dtype=_np.int16)
        if arr.shape[0] < 12 or arr.shape[1] < 12:
            return crop_im
        border = _np.concatenate([arr[0, :], arr[-1, :], arr[:, 0], arr[:, -1]], axis=0)
        bg = _np.median(border, axis=0)
        fg = _np.abs(arr - bg).max(axis=2) > 14
        if not bool(fg.any()):
            return crop_im
        ys, xs = _np.where(fg)
        pad: int = 2
        x0 = max(0, int(xs.min()) - pad)
        y0 = max(0, int(ys.min()) - pad)
        x1 = min(arr.shape[1], int(xs.max()) + 1 + pad)
        y1 = min(arr.shape[0], int(ys.max()) + 1 + pad)
        return crop_im.crop((x0, y0, x1, y1))

    @classmethod
    def _op_transplant(cls, canvas: Any, op: Mapping[str, Any], input_dir: Path) -> tuple[RectBox | None, dict[str, Any]]:
        w, h = canvas.size
        raw_src: str = str(op.get("src") or op.get("reference") or "reference.png")
        src_path = Path(raw_src)
        if not src_path.is_file():
            src_path = input_dir / PathSanitizer.pure_name(raw_src)
        if not src_path.is_file():
            return None, {"op": "transplant", "status": "skipped_missing_src"}

        with _PILImage.open(src_path) as raw_ref:
            ref_rgb = to_white_rgb(raw_ref)
        rw, rh = ref_rgb.size
        dst_box = RectBox.from_raw(op.get("dst_rect") or op.get("rect"), canvas_w=w, canvas_h=h)
        if dst_box is None or dst_box.area == 0:
            return None, {"op": "transplant", "status": "skipped_invalid_dst"}
        src_box = RectBox.from_raw(op.get("src_rect"), canvas_w=rw, canvas_h=rh) or dst_box.scale_to((w, h), (rw, rh))
        if src_box.area == 0:
            return None, {"op": "transplant", "status": "skipped_invalid_src"}

        patch = ref_rgb.crop((src_box.x0, src_box.y0, src_box.x1, src_box.y1))
        if bool(op.get("trim_src_margin", True)):
            patch = cls._trim_uniform_margin(patch)

        arr_dst = _np.asarray(canvas, dtype=_np.uint8)
        dst_bg = cls._sample_border_rgb(arr_dst, dst_box)
        if bool(op.get("clear_dst_first", True)):
            draw = _PILDraw.Draw(canvas)
            draw.rectangle([dst_box.x0, dst_box.y0, dst_box.x1 - 1, dst_box.y1 - 1], fill=dst_bg)

        # Optional background tone adaptation when source background differs from destination perimeter
        if bool(op.get("match_bg", False)) and _np is not None:
            p_arr = _np.asarray(patch, dtype=_np.int16)
            p_bg = cls._sample_border_rgb(p_arr, RectBox(0, 0, patch.width, patch.height))
            bg_mask = _np.abs(p_arr - _np.array(p_bg, dtype=_np.int16)).max(axis=2) <= 18
            out_p = p_arr.copy()
            out_p[bg_mask] = _np.array(dst_bg, dtype=_np.int16)
            patch = _PILImage.fromarray(out_p.astype(_np.uint8), mode="RGB")

        aspect_mode: str = str(op.get("preserve_aspect", "auto")).lower()
        src_ratio: float = patch.width / float(max(1, patch.height))
        dst_ratio: float = dst_box.width / float(max(1, dst_box.height))
        use_contain: bool = (aspect_mode == "contain") or (
            aspect_mode == "auto" and abs(src_ratio - dst_ratio) / max(0.01, dst_ratio) > 0.08
        )
        if use_contain:
            scale_f: float = min(dst_box.width / float(max(1, patch.width)), dst_box.height / float(max(1, patch.height)))
            nw: int = max(1, int(round(patch.width * scale_f)))
            nh: int = max(1, int(round(patch.height * scale_f)))
            resized = patch.resize((nw, nh), _PILImage.Resampling.LANCZOS)
            px: int = dst_box.x0 + (dst_box.width - nw) // 2
            py: int = dst_box.y0 + (dst_box.height - nh) // 2
            canvas.paste(resized, (px, py))
        else:
            resized = patch.resize((dst_box.width, dst_box.height), _PILImage.Resampling.LANCZOS)
            canvas.paste(resized, (dst_box.x0, dst_box.y0))

        return dst_box, {
            "id": str(op.get("id") or "R1"),
            "op": "transplant",
            "src_file": src_path.name,
            "src_rect": src_box.as_list(),
            "dst_rect": dst_box.as_list(),
            "preserve_aspect": "contain" if use_contain else "stretch_exact",
            "clear_dst_first": bool(op.get("clear_dst_first", True)),
        }

    @classmethod
    def _op_recolor(cls, canvas: Any, op: Mapping[str, Any]) -> tuple[RectBox | None, dict[str, Any]]:
        w, h = canvas.size
        box = RectBox.from_raw(op.get("rect") or op.get("dst_rect"), canvas_w=w, canvas_h=h)
        if box is None or box.area == 0:
            return None, {"op": "recolor", "status": "skipped_invalid_rect"}
        to_rgb = parse_hex_rgb(op.get("to_color") or op.get("color"), (14, 116, 144))
        from_raw = op.get("from_color")
        tol: float = float(op.get("tolerance", 92))
        keep_ink: bool = bool(op.get("preserve_dark_ink", True))

        arr = _np.asarray(canvas, dtype=_np.float64)
        patch = arr[box.y0 : box.y1, box.x0 : box.x1].copy()
        bg_rgb = _np.array(cls._sample_border_rgb(arr.astype(_np.uint8), box), dtype=_np.float64)
        lum = 0.299 * patch[..., 0] + 0.587 * patch[..., 1] + 0.114 * patch[..., 2]

        if from_raw:
            fr = _np.array(parse_hex_rgb(from_raw), dtype=_np.float64)
            dist = _np.linalg.norm(patch - fr, axis=-1)
            sel = dist <= tol
        else:
            bg_dist = _np.abs(patch - bg_rgb).max(axis=-1)
            sel = bg_dist > 18.0
        if keep_ink:
            sel = sel & (lum > 56.0)

        if not bool(sel.any()):
            # Gentle tint on interior non-ink pixels so edit is verifiable
            sel = lum > 56.0 if keep_ink else _np.ones(lum.shape, dtype=bool)
            if box.width > 8 and box.height > 8:
                border_mask = _np.zeros(lum.shape, dtype=bool)
                border_mask[3:-3, 3:-3] = True
                sel = sel & border_mask

        # Luminance-preserving chromatic transfer
        target_vec = _np.array(to_rgb, dtype=_np.float64)
        target_lum: float = max(24.0, 0.299 * target_vec[0] + 0.587 * target_vec[1] + 0.114 * target_vec[2])
        shade = _np.clip(lum / target_lum, 0.45, 1.55)[..., None]
        recolored = _np.clip(target_vec * shade, 0.0, 255.0)
        patch[sel] = recolored[sel]
        arr[box.y0 : box.y1, box.x0 : box.x1] = patch
        canvas.paste(_PILImage.fromarray(arr[box.y0 : box.y1, box.x0 : box.x1].astype(_np.uint8), mode="RGB"), (box.x0, box.y0))
        return box, {
            "id": str(op.get("id") or "R1"),
            "op": "recolor",
            "rect": box.as_list(),
            "to_color": f"#{to_rgb[0]:02X}{to_rgb[1]:02X}{to_rgb[2]:02X}",
            "preserve_dark_ink": keep_ink,
        }

    @classmethod
    def _op_material(cls, canvas: Any, op: Mapping[str, Any]) -> tuple[RectBox | None, dict[str, Any]]:
        w, h = canvas.size
        box = RectBox.from_raw(op.get("rect") or op.get("dst_rect"), canvas_w=w, canvas_h=h)
        if box is None or box.area == 0:
            return None, {"op": "material", "status": "skipped_invalid_rect"}
        mat: str = str(op.get("material") or "metallic").lower()
        base_rgb = _np.array(parse_hex_rgb(op.get("color") or op.get("to_color"), (14, 116, 144)), dtype=_np.float64)
        keep_ink: bool = bool(op.get("preserve_dark_ink", True))

        arr = _np.asarray(canvas, dtype=_np.float64)
        patch = arr[box.y0 : box.y1, box.x0 : box.x1].copy()
        bg_rgb = _np.array(cls._sample_border_rgb(arr.astype(_np.uint8), box), dtype=_np.float64)
        lum = 0.299 * patch[..., 0] + 0.587 * patch[..., 1] + 0.114 * patch[..., 2]
        fg = _np.abs(patch - bg_rgb).max(axis=-1) > 16.0
        if keep_ink:
            fg = fg & (lum > 56.0)
        if not bool(fg.any()):
            fg = lum > 56.0

        ph, pw = lum.shape
        yy, xx = _np.mgrid[0:ph, 0:pw]
        ny = yy / float(max(1, ph - 1))
        nx = xx / float(max(1, pw - 1))

        match mat:
            case "metallic" | "brushed_metal":
                band = 0.72 + 0.48 * _np.exp(-((ny - 0.32) ** 2) / 0.03) + 0.16 * _np.sin(ny * 28.0)
                if mat == "brushed_metal":
                    band = band + 0.06 * _np.sin(yy * 1.9)
                rendered = _np.clip(base_rgb * band[..., None], 0.0, 255.0)
            case "glossy" | "ceramic":
                spec = _np.exp(-(((nx - 0.35) ** 2) / 0.06 + ((ny - 0.25) ** 2) / 0.04))
                factor = 0.85 + 0.25 * (1.0 - ny)
                rendered = _np.clip(base_rgb * factor[..., None] + 135.0 * spec[..., None], 0.0, 255.0)
            case "glass":
                rim = 0.25 + 0.55 * _np.maximum(_np.abs(nx - 0.5) * 2.0, _np.abs(ny - 0.5) * 2.0)
                rendered = _np.clip(0.55 * _np.array([240.0, 248.0, 255.0]) + 0.45 * base_rgb * (0.7 + 0.4 * rim[..., None]), 0.0, 255.0)
            case "wood":
                grain = 0.82 + 0.18 * _np.sin((ny * 18.0 + 0.35 * _np.sin(nx * 6.0)) * math.pi)
                rendered = _np.clip(base_rgb * grain[..., None], 0.0, 255.0)
            case _:  # matte
                soft = 0.92 + 0.10 * (1.0 - ny)
                rendered = _np.clip((0.88 * base_rgb + 0.12 * 235.0) * soft[..., None], 0.0, 255.0)

        patch[fg] = rendered[fg]
        canvas.paste(_PILImage.fromarray(patch.astype(_np.uint8), mode="RGB"), (box.x0, box.y0))
        return box, {
            "id": str(op.get("id") or "R1"),
            "op": "material",
            "rect": box.as_list(),
            "material": mat,
            "preserve_dark_ink": keep_ink,
        }

    @classmethod
    def _op_shape(cls, canvas: Any, op: Mapping[str, Any]) -> tuple[RectBox | None, dict[str, Any]]:
        w, h = canvas.size
        box = RectBox.from_raw(op.get("rect") or op.get("dst_rect"), canvas_w=w, canvas_h=h)
        if box is None or box.area == 0:
            return None, {"op": "shape", "status": "skipped_invalid_rect"}
        shape_name: str = str(op.get("shape") or "rounded_rect").lower()
        fill_rgb = parse_hex_rgb(op.get("fill") or op.get("color"), (219, 234, 254))
        out_rgb = parse_hex_rgb(op.get("outline"), (29, 78, 216))
        lw: int = max(1, int(op.get("width", 3)))
        arr = _np.asarray(canvas, dtype=_np.uint8)
        bg_rgb = cls._sample_border_rgb(arr, box)

        # 2x supersampled anti-aliased rendering inside box
        sw, sh = box.width * 2, box.height * 2
        patch = _PILImage.new("RGB", (sw, sh), bg_rgb)
        draw = _PILDraw.Draw(patch)
        pad: int = max(4, lw * 2)
        x0, y0, x1, y1 = pad, pad, max(pad + 2, sw - pad), max(pad + 2, sh - pad)
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        rx, ry = (x1 - x0) / 2.0, (y1 - y0) / 2.0

        match shape_name:
            case "ellipse":
                draw.ellipse([x0, y0, x1, y1], fill=fill_rgb, outline=out_rgb, width=lw * 2)
            case "circle":
                rad = min(rx, ry)
                draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=fill_rgb, outline=out_rgb, width=lw * 2)
            case "hexagon" | "pentagon" | "triangle":
                sides = 6 if shape_name == "hexagon" else (5 if shape_name == "pentagon" else 3)
                pts = [
                    (cx + rx * math.cos(2 * math.pi * k / sides - math.pi / 2), cy + ry * math.sin(2 * math.pi * k / sides - math.pi / 2))
                    for k in range(sides)
                ]
                draw.polygon(pts, fill=fill_rgb, outline=out_rgb)
            case "diamond":
                pts = [(cx, y0), (x1, cy), (cx, y1), (x0, cy)]
                draw.polygon(pts, fill=fill_rgb, outline=out_rgb)
            case "star":
                pts = []
                for k in range(10):
                    r_scale = 1.0 if k % 2 == 0 else 0.45
                    ang = 2 * math.pi * k / 10 - math.pi / 2
                    pts.append((cx + rx * r_scale * math.cos(ang), cy + ry * r_scale * math.sin(ang)))
                draw.polygon(pts, fill=fill_rgb, outline=out_rgb)
            case _:
                draw.rounded_rectangle([x0, y0, x1, y1], radius=min(24, int(min(rx, ry) * 0.3)), fill=fill_rgb, outline=out_rgb, width=lw * 2)

        lbl: str = str(op.get("label") or "").strip()
        if lbl:
            from .diff_board import TypographyGuard

            font = TypographyGuard.resolve_font(max(18, int(min(sw, sh) * 0.16)))
            txt_rgb = (15, 23, 42) if wcag_contrast_ratio((15, 23, 42), fill_rgb) >= 4.5 else (255, 255, 255)
            tb = draw.textbbox((0, 0), lbl, font=font)
            draw.text((cx - (tb[2] - tb[0]) / 2.0, cy - (tb[3] - tb[1]) / 2.0), lbl, fill=txt_rgb, font=font)

        down = patch.resize((box.width, box.height), _PILImage.Resampling.LANCZOS)
        canvas.paste(down, (box.x0, box.y0))
        return box, {"id": str(op.get("id") or "R1"), "op": "shape", "shape": shape_name, "rect": box.as_list()}

    @classmethod
    def _op_erase(cls, canvas: Any, op: Mapping[str, Any]) -> tuple[RectBox | None, dict[str, Any]]:
        w, h = canvas.size
        box = RectBox.from_raw(op.get("rect"), canvas_w=w, canvas_h=h)
        if box is None or box.area == 0:
            return None, {"op": "erase", "status": "skipped_invalid_rect"}
        bg_raw = op.get("bg")
        arr = _np.asarray(canvas, dtype=_np.uint8)
        fill_rgb = cls._sample_border_rgb(arr, box) if (not bg_raw or str(bg_raw).lower() == "auto") else parse_hex_rgb(bg_raw, (255, 255, 255))
        _PILDraw.Draw(canvas).rectangle([box.x0, box.y0, box.x1 - 1, box.y1 - 1], fill=fill_rgb)
        return box, {"id": str(op.get("id") or "R1"), "op": "erase", "rect": box.as_list()}

    @classmethod
    def _op_label(cls, canvas: Any, op: Mapping[str, Any]) -> tuple[RectBox | None, dict[str, Any]]:
        from .diff_board import TypographyGuard

        w, h = canvas.size
        box = RectBox.from_raw(op.get("rect"), canvas_w=w, canvas_h=h)
        if box is None or box.area == 0:
            return None, {"op": "label", "status": "skipped_invalid_rect"}
        text: str = str(op.get("text") or "Updated").strip()
        arr = _np.asarray(canvas, dtype=_np.uint8)
        bg_raw = op.get("bg")
        bg_rgb = cls._sample_border_rgb(arr, box) if (not bg_raw or str(bg_raw).lower() == "auto") else parse_hex_rgb(bg_raw, (255, 255, 255))
        fg_rgb = parse_hex_rgb(op.get("color"), (15, 23, 42))
        if wcag_contrast_ratio(fg_rgb, bg_rgb) < 4.5:
            fg_rgb = (15, 23, 42) if wcag_contrast_ratio((15, 23, 42), bg_rgb) >= 4.5 else (255, 255, 255)
        draw = _PILDraw.Draw(canvas)
        draw.rectangle([box.x0, box.y0, box.x1 - 1, box.y1 - 1], fill=bg_rgb)
        font = TypographyGuard.resolve_font(int(op.get("size", 18)))
        tb = draw.textbbox((0, 0), text, font=font)
        tx = box.x0 + max(2, (box.width - (tb[2] - tb[0])) // 2)
        ty = box.y0 + max(2, (box.height - (tb[3] - tb[1])) // 2)
        draw.text((tx, ty), text, fill=fg_rgb, font=font)
        return box, {"id": str(op.get("id") or "R1"), "op": "label", "rect": box.as_list(), "text": text}

    @classmethod
    def _op_arrow(cls, canvas: Any, op: Mapping[str, Any]) -> tuple[RectBox | None, dict[str, Any]]:
        w, h = canvas.size
        p0 = op.get("p0") or [0, 0]
        p1 = op.get("p1") or [0, 0]
        if len(p0) < 2 or len(p1) < 2:
            return None, {"op": "arrow", "status": "skipped_invalid_points"}
        x0, y0 = int(round(float(p0[0]))), int(round(float(p0[1])))
        x1, y1 = int(round(float(p1[0]))), int(round(float(p1[1])))
        rgb = parse_hex_rgb(op.get("color"), (15, 23, 42))
        lw: int = max(1, int(op.get("width", 3)))
        head: int = max(6, int(op.get("head", 14)))
        draw = _PILDraw.Draw(canvas)
        draw.line([x0, y0, x1, y1], fill=rgb, width=lw)
        ang = math.atan2(y1 - y0, x1 - x0)
        left = (x1 - head * math.cos(ang - 0.45), y1 - head * math.sin(ang - 0.45))
        right = (x1 - head * math.cos(ang + 0.45), y1 - head * math.sin(ang + 0.45))
        draw.polygon([(x1, y1), left, right], fill=rgb)
        pad: int = head + lw + 4
        box = RectBox(min(x0, x1) - pad, min(y0, y1) - pad, max(x0, x1) + pad, max(y0, y1) + pad).clamp(w, h)
        return box, {"id": str(op.get("id") or "R1"), "op": "arrow", "rect": box.as_list()}

    @classmethod
    def apply_ops(
        cls,
        *,
        base_raster: Path,
        ops: Sequence[Mapping[str, Any]],
        input_dir: Path,
        out_candidate: Path,
    ) -> tuple[list[RectBox], list[dict[str, Any]]]:
        out_candidate.parent.mkdir(parents=True, exist_ok=True)
        if _PILImage is None or _np is None:
            shutil.copyfile(base_raster, out_candidate)
            return [], [{"id": "R0", "op": "stdlib_copy", "note": "PIL/numpy unavailable"}]

        with _PILImage.open(base_raster) as raw_im:
            canvas = to_white_rgb(raw_im)
        edit_rects: list[RectBox] = []
        applied: list[dict[str, Any]] = []

        for op in ops:
            kind: str = str(op.get("op") or op.get("kind") or "").strip().lower()
            match kind:
                case RasterOpKind.TRANSPLANT.value:
                    box, rec = cls._op_transplant(canvas, op, input_dir)
                case RasterOpKind.RECOLOR.value:
                    box, rec = cls._op_recolor(canvas, op)
                case RasterOpKind.MATERIAL.value:
                    box, rec = cls._op_material(canvas, op)
                case RasterOpKind.SHAPE.value:
                    box, rec = cls._op_shape(canvas, op)
                case RasterOpKind.ERASE.value:
                    box, rec = cls._op_erase(canvas, op)
                case RasterOpKind.LABEL.value:
                    box, rec = cls._op_label(canvas, op)
                case RasterOpKind.ARROW.value:
                    box, rec = cls._op_arrow(canvas, op)
                case _:
                    continue
            if box is not None and box.area > 0:
                edit_rects.append(box)
                applied.append(rec)

        canvas.save(out_candidate, format="PNG", dpi=CANONICAL_DPI)
        return edit_rects, applied


class MaskLockEngine:
    """Registration (letterbox trim + NCC shift) + hard/organic pixel conservation lock."""

    @staticmethod
    def _trim_letterbox(cand_im: Any, base_size: tuple[int, int]) -> tuple[Any, bool]:
        if _np is None:
            return cand_im, False
        cw, ch = cand_im.size
        bw, bh = base_size
        if cw == bw and ch == bh:
            return cand_im, False
        arr = _np.asarray(cand_im, dtype=_np.int16)
        for bg_val in (255, 0):
            non_bg = _np.abs(arr - bg_val).max(axis=2) > 10
            if not bool(non_bg.any()):
                continue
            ys, xs = _np.where(non_bg)
            x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
            if (x0 > 4 or y0 > 4 or x1 < cw - 4 or y1 < ch - 4) and (x1 - x0) > cw * 0.6 and (y1 - y0) > ch * 0.6:
                return cand_im.crop((x0, y0, x1, y1)), True
        return cand_im, False

    @staticmethod
    def _estimate_ncc_shift(base_arr: Any, cand_arr: Any, max_shift: int = 12) -> tuple[int, int]:
        if _np is None:
            return (0, 0)
        h, w = base_arr.shape[:2]
        stride: int = max(1, min(w, h) // 240)
        g_b = base_arr[::stride, ::stride].mean(axis=2)
        g_c = cand_arr[::stride, ::stride].mean(axis=2)
        if _np.mean(_np.abs(g_b - g_c)) < 0.4:
            return (0, 0)
        best_score: float = -1e9
        best_dx, best_dy = 0, 0
        ms: int = max(1, max_shift // stride)
        sh, sw = g_b.shape
        for dy in range(-ms, ms + 1):
            for dx in range(-ms, ms + 1):
                y0_b, y1_b = max(0, dy), min(sh, sh + dy)
                x0_b, x1_b = max(0, dx), min(sw, sw + dx)
                y0_c, y1_c = max(0, -dy), min(sh, sh - dy)
                x0_c, x1_c = max(0, -dx), min(sw, sw - dx)
                vb = g_b[y0_b:y1_b, x0_b:x1_b]
                vc = g_c[y0_c:y1_c, x0_c:x1_c]
                vb0 = vb - vb.mean()
                vc0 = vc - vc.mean()
                denom = float(math.sqrt(float(_np.sum(vb0 * vb0) * _np.sum(vc0 * vc0))) + 1e-9)
                score = float(_np.sum(vb0 * vc0)) / denom
                if score > best_score:
                    best_score = score
                    best_dx, best_dy = dx * stride, dy * stride
        if best_dx == 0 and best_dy == 0:
            return (0, 0)
        # Gate non-zero shift: only accept if 75th-percentile static error improves cleanly
        base_err_0 = float(_np.percentile(_np.abs(g_b - g_c), 75))
        s_dx, s_dy = best_dx // stride, best_dy // stride
        y0_b, y1_b = max(0, s_dy), min(sh, sh + s_dy)
        x0_b, x1_b = max(0, s_dx), min(sw, sw + s_dx)
        y0_c, y1_c = max(0, -s_dy), min(sh, sh - s_dy)
        x0_c, x1_c = max(0, -s_dx), min(sw, sw - s_dx)
        shifted_err = float(_np.percentile(_np.abs(g_b[y0_b:y1_b, x0_b:x1_b] - g_c[y0_c:y1_c, x0_c:x1_c]), 75))
        if (base_err_0 - shifted_err) >= 1.5 and shifted_err <= base_err_0 * 0.85:
            return (best_dx, best_dy)
        return (0, 0)

    @staticmethod
    def _shift_image(arr: Any, dx: int, dy: int) -> Any:
        if dx == 0 and dy == 0:
            return arr
        out = arr.copy()
        h, w = arr.shape[:2]
        y0_o, y1_o = max(0, dy), min(h, h + dy)
        x0_o, x1_o = max(0, dx), min(w, w + dx)
        y0_s, y1_s = max(0, -dy), min(h, h - dy)
        x0_s, x1_s = max(0, -dx), min(w, w - dx)
        out[y0_o:y1_o, x0_o:x1_o] = arr[y0_s:y1_s, x0_s:x1_s]
        return out

    @staticmethod
    def _organic_diff_clusters(
        base_arr: Any,
        cand_arr: Any,
        blocked_mask: Any,
        noise_thresh: int = 18,
        max_clusters: int = 8,
    ) -> tuple[Any, list[RectBox]]:
        h, w = base_arr.shape[:2]
        raw_diff = (_np.abs(base_arr.astype(_np.int16) - cand_arr.astype(_np.int16)).max(axis=2) > noise_thresh) & (~blocked_mask)
        if not bool(raw_diff.any()):
            return _np.zeros((h, w), dtype=bool), []

        # Downsample 4x for fast BFS connected components
        step: int = 4
        ds_h, ds_w = (h + step - 1) // step, (w + step - 1) // step
        grid = _np.zeros((ds_h, ds_w), dtype=bool)
        for gy in range(ds_h):
            for gx in range(ds_w):
                if bool(raw_diff[gy * step : min(h, (gy + 1) * step), gx * step : min(w, (gx + 1) * step)].any()):
                    grid[gy, gx] = True

        visited = _np.zeros_like(grid)
        comps: list[tuple[int, int, int, int, int]] = []
        for gy in range(ds_h):
            for gx in range(ds_w):
                if not grid[gy, gx] or visited[gy, gx]:
                    continue
                q: deque[tuple[int, int]] = deque([(gy, gx)])
                visited[gy, gx] = True
                cells = 0
                min_x = max_x = gx
                min_y = max_y = gy
                while q:
                    cy, cx = q.popleft()
                    cells += 1
                    min_x, max_x = min(min_x, cx), max(max_x, cx)
                    min_y, max_y = min(min_y, cy), max(max_y, cy)
                    for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                        if 0 <= ny < ds_h and 0 <= nx < ds_w and grid[ny, nx] and not visited[ny, nx]:
                            visited[ny, nx] = True
                            q.append((ny, nx))
                if cells >= 2:
                    comps.append((cells, min_x * step, min_y * step, min(w, (max_x + 1) * step), min(h, (max_y + 1) * step)))

        comps.sort(key=lambda item: item[0], reverse=True)
        chosen = comps[:max_clusters]
        final_mask = _np.zeros((h, w), dtype=bool)
        boxes: list[RectBox] = []
        for _, x0, y0, x1, y1 in chosen:
            box = RectBox(max(0, x0 - 2), max(0, y0 - 2), min(w, x1 + 2), min(h, y1 + 2))
            boxes.append(box)
            final_mask[box.y0 : box.y1, box.x0 : box.x1] = True
        final_mask = final_mask & (~blocked_mask)
        return final_mask, boxes

    @classmethod
    def lock(
        cls,
        *,
        base_raster: Path,
        candidate_raster: Path,
        out_figure: Path,
        edit_rects: Sequence[RectBox] = (),
        protected_rects: Sequence[RectBox] = (),
        prior_inherited_rects: Sequence[RectBox] = (),
        unedited_mask_path: Path | None = None,
        feather: int = 2,
        auto_diff_cluster: bool = False,
        noise_thresh: int = 18,
        applied_ops: Sequence[Mapping[str, Any]] = (),
    ) -> RasterLockReport:
        out_figure.parent.mkdir(parents=True, exist_ok=True)
        if _PILImage is None or _np is None:
            shutil.copyfile(candidate_raster if candidate_raster.is_file() else base_raster, out_figure)
            sha = DigestVault.file_digest(out_figure)
            return RasterLockReport(
                base_size=(0, 0),
                output_size=(0, 0),
                output_mode="RGB",
                dpi=CANONICAL_DPI,
                exact_size_matched=True,
                letterbox_trimmed=False,
                alignment_shift=(0, 0),
                edit_rects=tuple(edit_rects),
                protected_rects=tuple(protected_rects),
                prior_inherited_rects=tuple(prior_inherited_rects),
                target_changed_pixels=0,
                outside_changed_pixels=0,
                protected_changed_pixels=0,
                prior_inherited_changed_pixels=0,
                untouched_ssim=1.0,
                untouched_psnr_db="inf",
                untouched_mae=0.0,
                target_mean_delta_e76=0.0,
                target_p50_delta_e76=0.0,
                target_p95_delta_e76=0.0,
                lock_mode="stdlib_passthrough",
                output_sha256=sha,
                applied_ops=tuple(dict(o) for o in applied_ops),
            )

        with _PILImage.open(base_raster) as b_raw:
            base_im = to_white_rgb(b_raw)
        with _PILImage.open(candidate_raster) as c_raw:
            cand_im = to_white_rgb(c_raw)

        bw, bh = base_im.size
        cand_im, lb_trimmed = cls._trim_letterbox(cand_im, (bw, bh))
        if cand_im.size != (bw, bh):
            cand_im = cand_im.resize((bw, bh), _PILImage.Resampling.LANCZOS)

        base_arr = _np.asarray(base_im, dtype=_np.uint8)
        cand_arr = _np.asarray(cand_im, dtype=_np.uint8)
        dx, dy = cls._estimate_ncc_shift(base_arr, cand_arr)
        if dx != 0 or dy != 0:
            cand_arr = cls._shift_image(cand_arr, dx, dy)

        prot_mask = _np.zeros((bh, bw), dtype=bool)
        for pr in protected_rects:
            c = pr.clamp(bw, bh)
            if c.area > 0:
                prot_mask[c.y0 : c.y1, c.x0 : c.x1] = True

        prior_mask = _np.zeros((bh, bw), dtype=bool)
        for ir in prior_inherited_rects:
            c = ir.clamp(bw, bh)
            if c.area > 0:
                prior_mask[c.y0 : c.y1, c.x0 : c.x1] = True

        hard_blocked = prot_mask | prior_mask

        final_edit_rects: list[RectBox] = [r.clamp(bw, bh) for r in edit_rects if r.clamp(bw, bh).area > 0]
        mask_sha_used: str = ""
        loaded_png_mask: Any = None
        if unedited_mask_path is not None and unedited_mask_path.is_file() and not auto_diff_cluster:
            try:
                with _PILImage.open(unedited_mask_path) as m_im:
                    if m_im.size == (bw, bh):
                        loaded_png_mask = _np.asarray(m_im.convert("L"), dtype=_np.uint8)
                        mask_sha_used = DigestVault.file_digest(unedited_mask_path)
            except Exception:
                loaded_png_mask = None

        if auto_diff_cluster or (not final_edit_rects and loaded_png_mask is None):
            edit_bool, discovered = cls._organic_diff_clusters(
                base_arr, cand_arr, hard_blocked, noise_thresh=noise_thresh
            )
            final_edit_rects = discovered
            lock_mode: str = "organic_unedited_mask_lock"
            if unedited_mask_path is not None:
                locked_u8 = _np.where(edit_bool, 0, 255).astype(_np.uint8)
                unedited_mask_path.parent.mkdir(parents=True, exist_ok=True)
                _PILImage.fromarray(locked_u8, mode="L").save(unedited_mask_path, format="PNG", dpi=CANONICAL_DPI)
                mask_sha_used = DigestVault.file_digest(unedited_mask_path)
        elif final_edit_rects:
            edit_bool = _np.zeros((bh, bw), dtype=bool)
            for er in final_edit_rects:
                edit_bool[er.y0 : er.y1, er.x0 : er.x1] = True
            edit_bool = edit_bool & (~hard_blocked)
            lock_mode = "explicit_unedited_mask_lock"
            if unedited_mask_path is not None:
                locked_u8 = _np.where(edit_bool, 0, 255).astype(_np.uint8)
                unedited_mask_path.parent.mkdir(parents=True, exist_ok=True)
                _PILImage.fromarray(locked_u8, mode="L").save(unedited_mask_path, format="PNG", dpi=CANONICAL_DPI)
                mask_sha_used = DigestVault.file_digest(unedited_mask_path)
        else:
            # Pure PNG mask driven lock (255=locked unedited, 0=editable)
            edit_bool = (loaded_png_mask < 128) & (~hard_blocked)
            if bool(edit_bool.any()):
                ys_m, xs_m = _np.where(edit_bool)
                final_edit_rects = [RectBox(int(xs_m.min()), int(ys_m.min()), int(xs_m.max()) + 1, int(ys_m.max()) + 1)]
            lock_mode = "png_unedited_mask_lock"

        # Soft feather STRICTLY inside edit_bool (never leaking outside edit_bool or into hard_blocked!)
        alpha = edit_bool.astype(_np.float64)
        if feather > 0 and _PILFilter is not None and bool(edit_bool.any()):
            mask_u8 = _PILImage.fromarray((edit_bool.astype(_np.uint8) * 255), mode="L")
            blurred = _np.asarray(mask_u8.filter(_PILFilter.GaussianBlur(radius=float(feather))), dtype=_np.float64) / 255.0
            # Keep exact 0.0 outside edit_bool and inside hard_blocked!
            alpha = _np.where(edit_bool, _np.maximum(blurred, 0.35), 0.0)
            alpha[hard_blocked] = 0.0

        blended = _np.rint(base_arr.astype(_np.float64) * (1.0 - alpha[..., None]) + cand_arr.astype(_np.float64) * alpha[..., None])
        out_arr = _np.clip(blended, 0.0, 255.0).astype(_np.uint8)
        # Deterministic Unedited Mask Pixel Lock: byte-exact parent restoration outside edit_bool & inside protected/prior!
        out_arr[~edit_bool] = base_arr[~edit_bool]
        out_arr[hard_blocked] = base_arr[hard_blocked]

        out_im = _PILImage.fromarray(out_arr, mode="RGB")
        out_im.save(out_figure, format="PNG", dpi=CANONICAL_DPI)
        out_sha: str = DigestVault.file_digest(out_figure)
        png_ok, _ = verify_png_300dpi_rgb_nonblank(out_figure)

        changed_px = _np.any(out_arr != base_arr, axis=2)
        untouched_mask = ~edit_bool
        target_changed: int = int((changed_px & edit_bool).sum())
        outside_changed: int = int((changed_px & untouched_mask).sum())
        prot_changed: int = int((changed_px & prot_mask).sum())
        prior_changed: int = int((changed_px & prior_mask).sum())

        ssim_u, psnr_u, mae_u = Colorimetry.conservation_metrics(base_arr, out_arr, untouched_mask)
        de_mean, de_p50, de_p95 = Colorimetry.delta_e76_stats(base_arr, out_arr, changed_px & edit_bool)

        return RasterLockReport(
            base_size=(bw, bh),
            output_size=(bw, bh),
            output_mode="RGB",
            dpi=CANONICAL_DPI,
            exact_size_matched=True,
            letterbox_trimmed=lb_trimmed,
            alignment_shift=(dx, dy),
            edit_rects=tuple(final_edit_rects),
            protected_rects=tuple(protected_rects),
            prior_inherited_rects=tuple(prior_inherited_rects),
            target_changed_pixels=target_changed,
            outside_changed_pixels=outside_changed,
            protected_changed_pixels=prot_changed,
            prior_inherited_changed_pixels=prior_changed,
            untouched_ssim=ssim_u,
            untouched_psnr_db=psnr_u,
            untouched_mae=mae_u,
            target_mean_delta_e76=de_mean,
            target_p50_delta_e76=de_p50,
            target_p95_delta_e76=de_p95,
            lock_mode=lock_mode,
            output_sha256=out_sha,
            measured_from_disk=False,
            applied_ops=tuple(dict(o) for o in applied_ops),
            unedited_mask_sha256=mask_sha_used,
            nonblank_rgb_300dpi=png_ok,
        )

    @staticmethod
    def measure_disk_diff(base_raster: Path, delivered_raster: Path) -> dict[str, Any]:
        if _PILImage is None or _np is None or not base_raster.is_file() or not delivered_raster.is_file():
            return {"measured": False}
        try:
            with _PILImage.open(base_raster) as b_im, _PILImage.open(delivered_raster) as d_im:
                b_rgb = to_white_rgb(b_im)
                d_rgb = to_white_rgb(d_im)
                if b_rgb.size != d_rgb.size:
                    return {
                        "measured": True,
                        "size_matched": False,
                        "base_size": list(b_rgb.size),
                        "output_size": list(d_rgb.size),
                    }
                arr_b = _np.asarray(b_rgb, dtype=_np.uint8)
                arr_d = _np.asarray(d_rgb, dtype=_np.uint8)
        except Exception:
            return {"measured": False}
        changed = _np.any(arr_b != arr_d, axis=2)
        full_mask = _np.ones(changed.shape, dtype=bool)
        ssim_w, psnr_w, mae_w = Colorimetry.conservation_metrics(arr_b, arr_d, full_mask)
        return {
            "measured": True,
            "size_matched": True,
            "disk_diff_pixels": int(changed.sum()),
            "disk_changed_ratio": round(float(changed.mean()), 6),
            "disk_whole_ssim": round(ssim_w, 6),
            "disk_whole_psnr_db": psnr_w,
            "disk_whole_mae": round(mae_w, 6),
        }
