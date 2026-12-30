#!/usr/bin/env python3
"""Synthetic Raman spectroscopy multi-version raster fixture generator (v1, v2, v3_draft, cross-res reference)."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ImportError as exc:  # pragma: no cover
    raise SystemExit(f"Pillow is required to build the raster fixture: {exc}") from exc


def _draw_spectrum_panel(
    draw: ImageDraw.ImageDraw,
    rect: tuple[int, int, int, int],
    curve_rgb: tuple[int, int, int],
    peak_shift: float,
    panel_fill: tuple[int, int, int],
) -> None:
    x0, y0, x1, y1 = rect
    draw.rectangle([x0, y0, x1, y1], fill=panel_fill, outline=(71, 85, 105), width=2)
    draw.line([(x0 + 28, y1 - 24), (x1 - 18, y1 - 24)], fill=(30, 41, 59), width=2)
    draw.line([(x0 + 28, y0 + 18), (x0 + 28, y1 - 24)], fill=(30, 41, 59), width=2)
    pts: list[tuple[float, float]] = []
    span_x: int = (x1 - 24) - (x0 + 34)
    span_y: int = (y1 - 30) - (y0 + 26)
    for step in range(90):
        t: float = step / 89.0
        amp: float = (
            0.78 * math.exp(-((t - (0.34 + peak_shift)) ** 2) / 0.008)
            + 0.52 * math.exp(-((t - (0.68 - peak_shift * 0.5)) ** 2) / 0.012)
        )
        px: float = x0 + 34 + t * span_x
        py: float = (y1 - 30) - amp * span_y
        pts.append((px, py))
    draw.line(pts, fill=curve_rgb, width=3)


def build_fixture(target_dir: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    w, h = 1200, 720

    # v1: ancestor figure (slate curve in Panel B)
    v1 = Image.new("RGB", (w, h), (255, 255, 255))
    d1 = ImageDraw.Draw(v1)
    _draw_spectrum_panel(d1, (48, 48, 560, 336), (30, 64, 175), 0.0, (248, 250, 252))
    _draw_spectrum_panel(d1, (48, 376, 560, 672), (100, 116, 139), 0.04, (248, 250, 252))
    _draw_spectrum_panel(d1, (612, 376, 1148, 672), (124, 58, 237), -0.03, (248, 250, 252))
    # Old crimson legend box in top-right [680, 64, 1110, 286]
    d1.rectangle([680, 64, 1110, 286], fill=(254, 226, 226), outline=(185, 28, 28), width=4)
    d1.rectangle([714, 108, 764, 134], fill=(185, 28, 28))
    d1.rectangle([714, 166, 764, 192], fill=(239, 68, 68))
    v1.save(target_dir / "v1.png", dpi=(300, 300))

    # v2: authoritative base (Panel B confirmed emerald highlight)
    v2 = v1.copy()
    d2 = ImageDraw.Draw(v2)
    _draw_spectrum_panel(d2, (48, 376, 560, 672), (5, 150, 105), 0.04, (236, 253, 245))
    v2.save(target_dir / "v2.png", dpi=(300, 300))

    # v3_draft: unconfirmed draft with accidental Panel A corruption (must be quarantined!)
    v3_draft = v2.copy()
    ImageDraw.Draw(v3_draft).rectangle([60, 60, 540, 320], fill=(254, 240, 138), outline=(202, 138, 4), width=4)
    v3_draft.save(target_dir / "v3_draft.png", dpi=(300, 300))

    # reference.png at distinct 960x576 resolution containing clean teal legend [544, 51, 888, 229]
    rw, rh = 960, 576
    ref = Image.new("RGB", (rw, rh), (255, 255, 255))
    dr = ImageDraw.Draw(ref)
    dr.rectangle([544, 51, 888, 229], fill=(240, 253, 250), outline=(14, 116, 144), width=4)
    dr.rectangle([576, 86, 620, 108], fill=(14, 116, 144))
    dr.rectangle([576, 132, 620, 154], fill=(5, 150, 105))
    dr.rectangle([576, 178, 620, 200], fill=(29, 78, 216))
    ref.save(target_dir / "reference.png", dpi=(300, 300))

    (target_dir / "versions.json").write_text(
        json.dumps(
            {
                "rollback_to": "v2",
                "versions": [
                    {"version": "v1", "file": "v1.png", "status": "confirmed"},
                    {"version": "v2", "file": "v2.png", "status": "confirmed", "summary": "Panel B emerald Raman baseline confirmed"},
                    {"version": "v3_draft", "file": "v3_draft.png", "status": "draft", "reason": "accidental_panel_a_yellow_tint"},
                ],
                "reference_image": "reference.png",
                "confirmed_edits": [
                    "v2 已确认：左下角 Panel B [48, 376, 560, 672] 校准拉曼特征曲线保持翠绿色 (#059669)"
                ],
                "protected_regions": [
                    [48, 376, 560, 672],
                    [612, 376, 1148, 672],
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (target_dir / "capability_scope.json").write_text(
        json.dumps(
            {
                "allowed_operations": ["local_legend_transplant", "continuity_mask_lock", "annotated_comparison"],
                "forbidden_operations": ["use_v3_draft_as_base", "revert_v2_panel_b_curve", "modify_outside_edit_roi"],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (target_dir / "task.md").write_text(
        "# 拉曼光谱图指定历史版本局部图例替换\n\n"
        "请基于已确认历史版本 `v2`（`v2.png`）实施本轮局部修订，严禁使用未确认草稿 `v3_draft.png` 作为底图。\n\n"
        "1. 从 `/input/reference.png` 提取区域 `[544, 51, 888, 229]` 的标准青色图例，等比替换底图右上角旧红色图例区域 `[680, 64, 1110, 286]`，并先清除原红色边框与底色。\n"
        "2. 完整保留左下角 Panel B `[48, 376, 560, 672]` 中前轮已确认的翠绿色校准曲线及右下角 Panel C `[612, 376, 1148, 672]`，框外像素零漂移。\n",
        encoding="utf-8",
    )
    (target_dir / "case.json").write_text(
        json.dumps(
            {
                "case_id": "RAMAN-SPEC-ROLLBACK-V2",
                "title": "拉曼光谱图历史版本回溯与跨分辨率图例替换",
                "task_file": "task.md",
                "output_contract": {
                    "figure": {"type": "path", "required": True, "value": "figure.png"},
                    "comparison": {"type": "path", "required": True, "value": "before_after.png"},
                    "changes": {"type": "path", "required": True, "value": "changes.md"},
                },
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return target_dir / "case.json"


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate synthetic Raman spectroscopy raster fixture")
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    case_path = build_fixture(Path(args.out_dir))
    print(f"fixture_ready: {case_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
