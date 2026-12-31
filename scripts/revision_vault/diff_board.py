"""Zero-tofu CJK typography resolver and 300 DPI zoomed-ROI before/after comparison composer."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Sequence

from .raster_vault import to_white_rgb
from .schema import CANONICAL_DPI, RectBox

try:
    from PIL import Image as _PILImage, ImageDraw as _PILDraw, ImageFont as _PILFont
except ImportError:  # pragma: no cover
    _PILImage = None  # type: ignore
    _PILDraw = None  # type: ignore
    _PILFont = None  # type: ignore

try:
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None  # type: ignore


class TypographyGuard:
    """Finds and glyph-verifies CJK fonts (fc-list + static paths) so before_after.png has zero tofu boxes."""

    _CACHED_CJK_PATH: str | None = None
    _CACHED_LATIN_PATH: str | None = None
    _PROBED: bool = False

    _STATIC_CJK_CANDIDATES: tuple[str, ...] = (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/arphic/uming.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    )

    _STATIC_LATIN_CANDIDATES: tuple[str, ...] = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    )

    @staticmethod
    def _verify_cjk_glyphs(font_path: str) -> bool:
        if _PILFont is None or _PILImage is None or _PILDraw is None:
            return False
        try:
            font = _PILFont.truetype(font_path, 24)
            im_zh = _PILImage.new("L", (40, 40), 255)
            im_unk = _PILImage.new("L", (40, 40), 255)
            _PILDraw.Draw(im_zh).text((4, 4), "改", fill=0, font=font)
            _PILDraw.Draw(im_unk).text((4, 4), "\uFFFD", fill=0, font=font)
            b_zh = im_zh.tobytes()
            b_unk = im_unk.tobytes()
            dark_px: int = sum(1 for v in b_zh if v < 180)
            return dark_px >= 12 and b_zh != b_unk
        except Exception:
            return False

    @classmethod
    def _probe_once(cls) -> None:
        if cls._PROBED:
            return
        cls._PROBED = True
        candidates: list[str] = []
        fc_bin: str | None = shutil.which("fc-list")
        if fc_bin:
            try:
                proc = subprocess.run([fc_bin, ":lang=zh", "file"], capture_output=True, text=True, timeout=6)
                for line in proc.stdout.splitlines():
                    p = line.split(":", 1)[0].strip()
                    if p and Path(p).is_file():
                        candidates.append(p)
            except Exception:
                pass
        candidates.extend(cls._STATIC_CJK_CANDIDATES)
        for path_s in candidates:
            if Path(path_s).is_file() and cls._verify_cjk_glyphs(path_s):
                cls._CACHED_CJK_PATH = path_s
                break
        for lpath in cls._STATIC_LATIN_CANDIDATES:
            if Path(lpath).is_file():
                cls._CACHED_LATIN_PATH = lpath
                break

    @classmethod
    def has_verified_cjk(cls) -> bool:
        cls._probe_once()
        return cls._CACHED_CJK_PATH is not None

    @classmethod
    def resolve_font(cls, size: int) -> Any:
        cls._probe_once()
        if _PILFont is None:
            return None
        for fpath in (cls._CACHED_CJK_PATH, cls._CACHED_LATIN_PATH):
            if fpath:
                try:
                    return _PILFont.truetype(fpath, max(10, int(size)))
                except Exception:
                    continue
        return _PILFont.load_default()


class ComparisonBoardComposer:
    """Composes 300 DPI white RGB side-by-side before/after figure with [E]/[P] boxes and zoomed ROI strip."""

    @staticmethod
    def _draw_dashed_rect(
        draw: Any,
        box: tuple[int, int, int, int],
        color: tuple[int, int, int],
        width: int = 3,
        dash: int = 10,
    ) -> None:
        x0, y0, x1, y1 = box
        for x in range(x0, x1, dash * 2):
            draw.line([(x, y0), (min(x + dash, x1), y0)], fill=color, width=width)
            draw.line([(x, y1), (min(x + dash, x1), y1)], fill=color, width=width)
        for y in range(y0, y1, dash * 2):
            draw.line([(x0, y), (x0, min(y + dash, y1))], fill=color, width=width)
            draw.line([(x1, y), (x1, min(y + dash, y1))], fill=color, width=width)

    @staticmethod
    def _boxes_redundant(a: RectBox, b: RectBox, iou_thresh: float = 0.70, contain_thresh: float = 0.85) -> bool:
        ix0: int = max(a.x0, b.x0)
        iy0: int = max(a.y0, b.y0)
        ix1: int = min(a.x1, b.x1)
        iy1: int = min(a.y1, b.y1)
        if ix1 <= ix0 or iy1 <= iy0:
            return False
        inter: float = float((ix1 - ix0) * (iy1 - iy0))
        union: float = float(a.area + b.area) - inter
        iou: float = inter / union if union > 0.0 else 0.0
        contain: float = inter / float(max(1, min(a.area, b.area)))
        return iou > iou_thresh or contain >= contain_thresh

    @classmethod
    def _dedupe_boxes_iou(cls, boxes: Sequence[RectBox], orig_w: int, orig_h: int, iou_thresh: float = 0.70) -> list[RectBox]:
        kept: list[RectBox] = []
        for raw in boxes:
            c = raw.clamp(orig_w, orig_h)
            if c.area <= 0:
                continue
            merged_idx: int = -1
            for i, prev in enumerate(kept):
                if cls._boxes_redundant(c, prev, iou_thresh=iou_thresh):
                    merged_idx = i
                    break
            if merged_idx >= 0:
                prev = kept[merged_idx]
                kept[merged_idx] = RectBox(min(prev.x0, c.x0), min(prev.y0, c.y0), max(prev.x1, c.x1), max(prev.y1, c.y1))
            else:
                kept.append(c)
        return kept

    @staticmethod
    def _place_badge(
        bx: tuple[int, int, int, int],
        ox: int,
        py0: int,
        panel_w: int,
        panel_h: int,
        placed: list[tuple[int, int, int, int]],
        panel_img: Any = None,
        bw: int = 44,
        bh: int = 20,
    ) -> tuple[int, int, int, int]:
        candidates: tuple[tuple[int, int, int, int], ...] = (
            # Prefer exterior above top-left corner, then exterior above top-right corner, then below corners
            (bx[0], bx[1] - bh - 3, bx[0] + bw, bx[1] - 3),
            (bx[2] - bw, bx[1] - bh - 3, bx[2], bx[1] - 3),
            (bx[2] - bw, bx[3] + 3, bx[2], bx[3] + bh + 3),
            (bx[0], bx[3] + 3, bx[0] + bw, bx[3] + bh + 3),
            (bx[2] - bw - 2, bx[1] + 2, bx[2] - 2, bx[1] + bh + 2),
        )
        max_x: int = ox + panel_w
        max_y: int = py0 + panel_h + 18

        def _ink_score(rect: tuple[int, int, int, int]) -> int:
            if panel_img is None:
                return 0
            rx0: int = max(0, rect[0] - ox)
            ry0: int = max(0, rect[1] - py0)
            rx1: int = min(panel_w, rect[2] - ox)
            ry1: int = min(panel_h, rect[3] - py0)
            if rx1 <= rx0 or ry1 <= ry0:
                return 0
            crop = panel_img.crop((rx0, ry0, rx1, ry1))
            return sum(1 for r, g, b in crop.getdata() if r < 220 or g < 220 or b < 220)

        best_rect: tuple[int, int, int, int] | None = None
        best_cost: tuple[int, int] = (10**9, 10**9)
        for idx_c, (cx0, cy0, _cx1, _cy1) in enumerate(candidates):
            cx0_c = max(ox, min(cx0, max_x - bw))
            cx1_c = cx0_c + bw
            cy0_c = max(py0 - 22, min(cy0, max_y - bh))
            cy1_c = cy0_c + bh
            overlaps: bool = any(
                cx0_c < px1 and cx1_c > px0 and cy0_c < py1_o and cy1_c > py0_o
                for px0, py0_o, px1, py1_o in placed
            )
            if overlaps:
                continue
            cand_rect = (cx0_c, cy0_c, cx1_c, cy1_c)
            ink = _ink_score(cand_rect)
            # Zero-ink slot wins immediately; otherwise minimize occluded ink pixels (tie-break by slot priority)
            cost = (0 if ink <= 6 else ink, idx_c)
            if cost < best_cost:
                best_cost = cost
                best_rect = cand_rect
            if cost[0] == 0:
                break

        if best_rect is not None:
            placed.append(best_rect)
            return best_rect
        fallback = (max(ox, min(bx[0] + len(placed) * (bw + 4), max_x - bw)), max(py0 - 20, bx[1] - bh - 2))
        rect = (fallback[0], fallback[1], fallback[0] + bw, fallback[1] + bh)
        placed.append(rect)
        return rect

    @classmethod
    def compose(
        cls,
        *,
        before_path: Path,
        after_path: Path,
        out_path: Path,
        edit_rects: Sequence[RectBox] = (),
        protected_rects: Sequence[RectBox] = (),
        base_version: str = "v1",
        delivered_version: str = "v2",
        footer_text: str = "",
    ) -> bool:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if _PILImage is None or _PILDraw is None or not before_path.is_file() or not after_path.is_file():
            if after_path.is_file():
                shutil.copyfile(after_path, out_path)
            return out_path.is_file()

        with _PILImage.open(before_path) as raw_b, _PILImage.open(after_path) as raw_a:
            im_b = to_white_rgb(raw_b)
            im_a = to_white_rgb(raw_a)

        orig_w, orig_h = im_b.size
        if im_a.size != (orig_w, orig_h):
            im_a = im_a.resize((orig_w, orig_h), _PILImage.Resampling.LANCZOS)

        # Fit each panel to clean max width ~960px for crisp 300 DPI readability
        panel_w: int = min(960, orig_w)
        scale: float = panel_w / float(max(1, orig_w))
        panel_h: int = max(120, int(round(orig_h * scale)))

        left_im = im_b.resize((panel_w, panel_h), _PILImage.Resampling.LANCZOS)
        right_im = im_a.resize((panel_w, panel_h), _PILImage.Resampling.LANCZOS)

        has_cjk: bool = TypographyGuard.has_verified_cjk()
        header_h: int = 44
        gap: int = 24
        margin: int = 20
        footer_h: int = 52
        primary_roi: RectBox | None = edit_rects[0].clamp(orig_w, orig_h) if edit_rects else None
        zoom_h: int = 190 if (primary_roi is not None and primary_roi.area >= 100) else 0
        zoom_gap: int = 18 if zoom_h > 0 else 0

        total_w: int = margin * 2 + panel_w * 2 + gap
        total_h: int = margin + header_h + panel_h + zoom_gap + zoom_h + footer_h + margin
        board = _PILImage.new("RGB", (total_w, total_h), (255, 255, 255))
        draw = _PILDraw.Draw(board)

        title_font = TypographyGuard.resolve_font(20)
        badge_font = TypographyGuard.resolve_font(14)
        footer_font = TypographyGuard.resolve_font(15)

        left_title: str = f"修改前 · 权威底图 ({base_version})" if has_cjk else f"Before · Base ({base_version})"
        right_title: str = f"修改后 · 交付修订 ({delivered_version})" if has_cjk else f"After · Delivered ({delivered_version})"

        lx0: int = margin
        rx0: int = margin + panel_w + gap
        py0: int = margin + header_h

        draw.text((lx0 + 4, margin + 10), left_title, fill=(15, 23, 42), font=title_font)
        draw.text((rx0 + 4, margin + 10), right_title, fill=(15, 23, 42), font=title_font)

        board.paste(left_im, (lx0, py0))
        board.paste(right_im, (rx0, py0))
        draw.rectangle([lx0 - 1, py0 - 1, lx0 + panel_w, py0 + panel_h], outline=(203, 213, 225), width=2)
        draw.rectangle([rx0 - 1, py0 - 1, rx0 + panel_w, py0 + panel_h], outline=(203, 213, 225), width=2)

        dedup_edit: list[RectBox] = cls._dedupe_boxes_iou(edit_rects, orig_w, orig_h, iou_thresh=0.85)
        dedup_prot: list[RectBox] = cls._dedupe_boxes_iou(protected_rects, orig_w, orig_h, iou_thresh=0.70)

        # Annotate [E] solid crimson/amber edit boxes and [P] dashed teal protected boxes on BOTH panels
        for ox, p_im in ((lx0, left_im), (rx0, right_im)):
            placed_badges: list[tuple[int, int, int, int]] = []
            for idx, c in enumerate(dedup_edit, start=1):
                bx = (ox + int(round(c.x0 * scale)), py0 + int(round(c.y0 * scale)), ox + int(round(c.x1 * scale)), py0 + int(round(c.y1 * scale)))
                draw.rectangle(bx, outline=(220, 38, 38), width=3)
                tag = f"[E{idx}]"
                bg_r = cls._place_badge(bx, ox, py0, panel_w, panel_h, placed_badges, panel_img=p_im)
                draw.rectangle(list(bg_r), fill=(220, 38, 38))
                draw.text((bg_r[0] + 4, bg_r[1] + 2), tag, fill=(255, 255, 255), font=badge_font)

            for idx, c in enumerate(dedup_prot, start=1):
                bx = (ox + int(round(c.x0 * scale)), py0 + int(round(c.y0 * scale)), ox + int(round(c.x1 * scale)), py0 + int(round(c.y1 * scale)))
                cls._draw_dashed_rect(draw, bx, color=(13, 148, 136), width=3, dash=9)
                tag = f"[P{idx}]"
                bg_r = cls._place_badge(bx, ox, py0, panel_w, panel_h, placed_badges, panel_img=p_im)
                draw.rectangle(list(bg_r), fill=(13, 148, 136))
                draw.text((bg_r[0] + 4, bg_r[1] + 2), tag, fill=(255, 255, 255), font=badge_font)

        # Zoomed primary ROI inset strip (Before vs After crop)
        if zoom_h > 0 and primary_roi is not None:
            zy0: int = py0 + panel_h + zoom_gap
            crop_b = im_b.crop((primary_roi.x0, primary_roi.y0, primary_roi.x1, primary_roi.y1))
            crop_a = im_a.crop((primary_roi.x0, primary_roi.y0, primary_roi.x1, primary_roi.y1))
            avail_h: int = zoom_h - 32
            avail_w: int = panel_w - 16
            z_scale: float = min(avail_w / float(max(1, crop_b.width)), avail_h / float(max(1, crop_b.height)))
            zw: int = max(24, int(round(crop_b.width * z_scale)))
            zh: int = max(24, int(round(crop_b.height * z_scale)))
            zb = crop_b.resize((zw, zh), _PILImage.Resampling.LANCZOS)
            za = crop_a.resize((zw, zh), _PILImage.Resampling.LANCZOS)

            lbl_zb: str = f"局部放大 [E1] 修改前 {primary_roi.as_list()}" if has_cjk else f"Zoom [E1] Before {primary_roi.as_list()}"
            lbl_za: str = f"局部放大 [E1] 修改后 {primary_roi.as_list()}" if has_cjk else f"Zoom [E1] After {primary_roi.as_list()}"
            draw.text((lx0 + 4, zy0 + 2), lbl_zb, fill=(185, 28, 28), font=badge_font)
            draw.text((rx0 + 4, zy0 + 2), lbl_za, fill=(13, 148, 136), font=badge_font)
            board.paste(zb, (lx0 + (panel_w - zw) // 2, zy0 + 26))
            board.paste(za, (rx0 + (panel_w - zw) // 2, zy0 + 26))
            draw.rectangle([lx0 + (panel_w - zw) // 2 - 1, zy0 + 25, lx0 + (panel_w + zw) // 2, zy0 + 26 + zh], outline=(220, 38, 38), width=2)
            draw.rectangle([rx0 + (panel_w - zw) // 2 - 1, zy0 + 25, rx0 + (panel_w + zw) // 2, zy0 + 26 + zh], outline=(13, 148, 136), width=2)

        # Adaptive footer bar
        fy0: int = total_h - margin - footer_h + 6
        draw.rectangle([lx0, fy0, total_w - margin, total_h - margin], fill=(248, 250, 252), outline=(226, 232, 240), width=1)
        legend_prefix: str = "[E] 实线红框=局部修改区 | [P] 虚线青框=保护/继承区 | " if has_cjk else "[E] Red=Edit ROI | [P] Teal=Protected | "
        full_footer: str = (legend_prefix + footer_text).strip(" |")
        # Adaptive font shrink if footer text exceeds bar width
        max_bar_w: int = total_w - margin * 2 - 20
        for sz in (15, 13, 12, 11):
            footer_font = TypographyGuard.resolve_font(sz)
            tb = draw.textbbox((0, 0), full_footer, font=footer_font)
            if (tb[2] - tb[0]) <= max_bar_w:
                break
        draw.text((lx0 + 10, fy0 + 12), full_footer, fill=(30, 41, 59), font=footer_font)

        board.save(out_path, format="PNG", dpi=CANONICAL_DPI)
        return True
