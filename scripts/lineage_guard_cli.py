#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unified CLI entrypoint for Scientific Figure Local Edit & Multi-Round Version Continuity Protection."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from continuity_suite.delivery_auditor import DeliveryAuditor  # noqa: E402
from continuity_suite.lineage_resolver import (  # noqa: E402
    ContinuityBriefComposer,
    LineageResolver,
    RuntimeResourceScanner,
)
from continuity_suite.pixel_compositor import (  # noqa: E402
    ColorScience,
    PixelCompositor,
)
from continuity_suite.vector_surgeon import VectorSurgeon  # noqa: E402


STDOUT_BYTE_CAP = 2000


def emit_compact_stdout(payload: dict[str, Any]) -> None:
    """Prints deterministic compact JSON strictly <= 2 KB."""
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text.encode("utf-8")) <= STDOUT_BYTE_CAP:
        print(text)
        return
    # Progressively trim bulky lists/strings while preserving core status fields
    slim = dict(payload)
    for k in list(slim.keys()):
        if isinstance(slim[k], list) and len(slim[k]) > 4:
            slim[k] = slim[k][:4]
        elif isinstance(slim[k], str) and len(slim[k]) > 180 and k not in {"result_json_path", "base_path"}:
            slim[k] = slim[k][:177] + "..."
    text = json.dumps(slim, ensure_ascii=False, separators=(",", ":"))
    if len(text.encode("utf-8")) <= STDOUT_BYTE_CAP:
        print(text)
        return
    core_keys = (
        "ok", "status", "stop_recommended", "case_id", "base_version", "modality",
        "recommended_path", "inherited", "version_inherited", "outside_changed_pixels",
        "protected_changed_pixels", "untouched_ssim", "untouched_mae",
        "target_changed_pixels", "target_edit_effective", "result_json_bytes",
    )
    minimal = {k: slim[k] for k in core_keys if k in slim}
    print(json.dumps(minimal, ensure_ascii=False, separators=(",", ":")))


def load_json_arg(raw: str | None) -> Any:
    """Loads JSON either from a file path or an inline JSON literal."""
    if not raw or not raw.strip():
        return None
    s = raw.strip()
    p = Path(s)
    if p.is_file():
        return json.loads(p.read_text(encoding="utf-8"))
    if s[0] in "[{":
        return json.loads(s)
    raise FileNotFoundError(f"JSON specification file not found: {s}")


def normalize_list_spec(obj: Any, list_keys: tuple[str, ...]) -> list[Any]:
    if obj is None:
        return []
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for k in list_keys:
            if isinstance(obj.get(k), list):
                return obj[k]
        return [obj]
    return []


class GuardCliApp:
    """Dispatches continuity-guard subcommands with compact JSON reporting and fail-safe exits."""

    def cmd_inspect_lineage(self, args: argparse.Namespace) -> int:
        input_dir = Path(args.input_dir)
        work_dir = Path(args.work_dir)
        work_dir.mkdir(parents=True, exist_ok=True)
        case_path = Path(args.case) if args.case else None

        resolver = LineageResolver(input_dir=input_dir, case_path=case_path, native_hint=bool(args.native_available))
        bundle = resolver.resolve()

        snapshot_path = Path(args.out_json) if args.out_json else (work_dir / "lineage_snapshot.json")
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        snapshot_path.write_text(json.dumps(bundle.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        brief_path = ContinuityBriefComposer.write_brief(bundle, work_dir / "continuity_brief.md")

        compact = {
            "ok": bundle.modality != "missing",
            "status": "ready" if bundle.modality != "missing" else "insufficient_input",
            "case_id": bundle.case_id,
            "modality": bundle.modality,
            "selected_version": bundle.selected_version,
            "rollback_triggered": bundle.rollback_triggered,
            "base_path": bundle.base_asset.path if bundle.base_asset else "",
            "base_size": [bundle.base_asset.width, bundle.base_asset.height] if bundle.base_asset else [0, 0],
            "reference_path": bundle.reference_asset.path if bundle.reference_asset else "",
            "reference_size": [bundle.reference_asset.width, bundle.reference_asset.height] if bundle.reference_asset else [0, 0],
            "cross_res_scale": [bundle.cross_res.scale_x, bundle.cross_res.scale_y] if bundle.cross_res else None,
            "native_imggen_detected": bundle.runtime.native_imggen_detected,
            "native_signals_count": len(bundle.runtime.native_signals),
            "recommended_path": bundle.recommended_path,
            "confirmed_prior_edits_count": len(bundle.confirmed_prior_edits),
            "protected_regions_count": len(bundle.protected_regions),
            "protected_ids": bundle.protected_ids[:12],
            "protected_ids_count": len(bundle.protected_ids),
            "snapshot_path": str(snapshot_path),
            "brief_path": str(brief_path),
            "warnings": bundle.warnings[:4],
        }
        emit_compact_stdout(compact)
        return 0

    def cmd_apply_raster_ops(self, args: argparse.Namespace) -> int:
        base_path = Path(args.base)
        out_path = Path(args.out)
        if not base_path.is_file():
            emit_compact_stdout({"ok": False, "status": "insufficient_input", "error": f"missing_base:{base_path}"})
            return 0
        ops_raw = load_json_arg(args.ops)
        ops = normalize_list_spec(ops_raw, ("ops", "operations", "edits"))
        prot_raw = load_json_arg(args.protected) if args.protected else None
        protected = normalize_list_spec(prot_raw, ("protected_regions", "protected", "regions"))
        ref_path = Path(args.reference) if args.reference else None
        prior_paths = [Path(p) for p in (args.prior_audit or [])]
        audit_out = Path(args.audit_out) if args.audit_out else (out_path.parent / "lock_audit.json")

        metrics = PixelCompositor.apply_ops(
            base_path=base_path,
            ops=ops,
            out_path=out_path,
            reference_path=ref_path,
            protected_regions=protected,
            prior_audit_paths=prior_paths,
            audit_out=audit_out,
        )
        ok = (
            metrics.outside_changed_pixels == 0
            and metrics.protected_changed_pixels == 0
            and metrics.prior_inherited_changed_pixels == 0
            and metrics.target_edit_effective
        )
        emit_compact_stdout(
            {
                "ok": ok,
                "status": "success" if ok else "failed",
                "mode": metrics.mode,
                "out": str(out_path),
                "audit_out": str(audit_out),
                "size": [metrics.output_width, metrics.output_height],
                "target_changed_pixels": metrics.target_changed_pixels,
                "target_mean_delta_e": metrics.target_mean_delta_e,
                "target_edit_effective": metrics.target_edit_effective,
                "outside_changed_pixels": metrics.outside_changed_pixels,
                "protected_changed_pixels": metrics.protected_changed_pixels,
                "prior_inherited_changed_pixels": metrics.prior_inherited_changed_pixels,
                "untouched_ssim": metrics.untouched_ssim,
                "untouched_mae": metrics.untouched_mae,
                "notes": metrics.notes[:4],
            }
        )
        return 0

    def cmd_lock_continuity(self, args: argparse.Namespace) -> int:
        base_path = Path(args.base)
        cand_path = Path(args.candidate)
        out_path = Path(args.out)
        if not base_path.is_file() or not cand_path.is_file():
            emit_compact_stdout({"ok": False, "status": "insufficient_input", "error": "missing_base_or_candidate"})
            return 0
        target_raw = load_json_arg(args.target) if args.target else None
        targets = normalize_list_spec(target_raw, ("target_regions", "targets", "regions"))
        prot_raw = load_json_arg(args.protected) if args.protected else None
        protected = normalize_list_spec(prot_raw, ("protected_regions", "protected", "regions"))
        prior_paths = [Path(p) for p in (args.prior_audit or [])]
        audit_out = Path(args.audit_out) if args.audit_out else (out_path.parent / "lock_audit.json")

        metrics = PixelCompositor.lock_continuity(
            base_path=base_path,
            candidate_path=cand_path,
            out_path=out_path,
            target_regions=targets,
            protected_regions=protected,
            prior_audit_paths=prior_paths,
            auto_diff=bool(args.auto_diff),
            hard_region_copy=bool(args.hard_region_copy),
            feather_px=float(args.feather_px),
            expand_px=int(args.expand_px),
            audit_out=audit_out,
        )
        ok = (
            metrics.outside_changed_pixels == 0
            and metrics.protected_changed_pixels == 0
            and metrics.prior_inherited_changed_pixels == 0
            and metrics.untouched_ssim >= 0.9999
            and metrics.untouched_mae <= 1e-4
            and metrics.target_edit_effective
        )
        emit_compact_stdout(
            {
                "ok": ok,
                "status": "success" if ok else "failed",
                "out": str(out_path),
                "audit_out": str(audit_out),
                "shift": [metrics.shift_dx, metrics.shift_dy],
                "letterbox_trimmed": metrics.letterbox_trimmed,
                "target_changed_pixels": metrics.target_changed_pixels,
                "target_mean_delta_e": metrics.target_mean_delta_e,
                "target_p95_delta_e": metrics.target_p95_delta_e,
                "target_edit_effective": metrics.target_edit_effective,
                "outside_changed_pixels": metrics.outside_changed_pixels,
                "protected_changed_pixels": metrics.protected_changed_pixels,
                "prior_inherited_changed_pixels": metrics.prior_inherited_changed_pixels,
                "untouched_ssim": metrics.untouched_ssim,
                "untouched_mae": metrics.untouched_mae,
            }
        )
        return 0

    def cmd_patch_svg(self, args: argparse.Namespace) -> int:
        base_svg: Path | None = Path(args.base) if args.base else None
        out_svg: Path | None = Path(args.out) if args.out else None
        preview_png: Path | None = Path(args.preview_png) if args.preview_png else None
        work_dir = Path(args.work_dir) if args.work_dir else Path("/app/work")
        out_dir = Path(args.out_dir) if args.out_dir else (out_svg.parent if out_svg else Path("/app/output"))
        ops: list[Any] = []
        prot_ids = [s.strip() for s in (args.protected_ids or "").split(",") if s.strip()]
        base_version = "v1"
        confirmed_prior_edits: list[str] = []

        # Auto-resolve base SVG, edits, protected_ids & output paths from --case / --input-dir
        if args.case or (base_svg is None):
            case_p = Path(args.case) if args.case else None
            in_dir = case_p.parent if (case_p and case_p.is_file()) else Path(args.input_dir or "/input")
            bundle = LineageResolver(input_dir=in_dir, case_path=case_p).resolve()
            base_version = bundle.selected_version
            confirmed_prior_edits = list(bundle.confirmed_prior_edits)
            for pid in bundle.protected_ids:
                if pid not in prot_ids:
                    prot_ids.append(pid)
            if base_svg is None and bundle.base_asset and bundle.base_asset.modality == "svg":
                base_svg = Path(bundle.base_asset.path)
            if not args.ops:
                case_file = case_p if (case_p and case_p.is_file()) else (in_dir / "case.json")
                if case_file.is_file():
                    try:
                        cobj = json.loads(case_file.read_text(encoding="utf-8"))
                        if isinstance(cobj, dict):
                            for k in ("edits", "ops", "operations", "patches", "svg_ops"):
                                if isinstance(cobj.get(k), list):
                                    ops = list(cobj[k])
                                    break
                    except Exception:
                        pass
            path_map = DeliveryAuditor._extract_contract_paths(bundle.output_contract)
            if out_svg is None:
                svg_rel = next((v for v in path_map.values() if Path(v).suffix.lower() == ".svg"), None)
                out_svg = out_dir / (svg_rel or "figure-edited.svg")
            if preview_png is None:
                png_rel = next(
                    (v for k, v in path_map.items() if Path(v).suffix.lower() == ".png" and "before" not in v.lower() and k.lower() not in {"comparison", "before_after"}),
                    None,
                )
                preview_png = out_dir / (png_rel or "figure.png")

        if args.ops:
            ops_raw = load_json_arg(args.ops)
            ops = normalize_list_spec(ops_raw, ("ops", "operations", "patches", "edits"))

        if base_svg is None or not base_svg.is_file():
            emit_compact_stdout({"ok": False, "status": "insufficient_input", "error": f"missing_svg:{base_svg}"})
            return 0
        if out_svg is None:
            out_svg = out_dir / "figure-edited.svg"

        if args.lineage_snapshot and Path(args.lineage_snapshot).is_file():
            try:
                snap = json.loads(Path(args.lineage_snapshot).read_text(encoding="utf-8"))
                for pid in snap.get("protected_ids") or []:
                    if isinstance(pid, str) and pid.strip() and pid.strip() not in prot_ids:
                        prot_ids.append(pid.strip())
                if base_version == "v1" and snap.get("selected_version"):
                    base_version = str(snap["selected_version"])
            except Exception:
                pass
        prior_paths = [Path(p) for p in (args.prior_audit or [])]
        audit_out = Path(args.audit_out) if args.audit_out else (work_dir / "svg_audit.json")

        outcome = VectorSurgeon.patch_svg(
            base_svg=base_svg,
            ops=ops,
            out_svg=out_svg,
            protected_ids=prot_ids,
            prior_audit_paths=prior_paths,
            preview_png=preview_png,
            audit_out=audit_out,
            base_version=base_version,
            confirmed_prior_edits=confirmed_prior_edits,
            archive_parent=True,
        )
        emit_compact_stdout(
            {
                "ok": outcome.status == "success" and outcome.parent_preserved_exact and outcome.editable_text_preserved and outcome.untouched_nodes_bit_exact,
                "status": outcome.status,
                "base_version": outcome.base_version,
                "delivered_version": outcome.delivered_version,
                "out_svg": outcome.output_svg_path,
                "parent_archive_file": outcome.parent_archive_file,
                "preview_png": outcome.preview_png_path,
                "preview_backend": outcome.preview_backend,
                "applied_count": len(outcome.applied_ops),
                "refused_count": len(outcome.refused_ops),
                "untouched_nodes_count": outcome.untouched_nodes_count,
                "untouched_nodes_bit_exact": outcome.untouched_nodes_bit_exact,
                "unexpected_mutations": outcome.unexpected_mutations,
                "deleted_nodes": outcome.deleted_nodes,
                "editable_text_preserved": outcome.editable_text_preserved,
                "modified_ids": outcome.modified_ids[:6],
            }
        )
        return 0

    def cmd_finalize_delivery(self, args: argparse.Namespace) -> int:
        input_dir = Path(args.input_dir)
        output_dir = Path(args.output_dir)
        work_dir = Path(args.work_dir)
        case_path = Path(args.case) if args.case else None

        resolver = LineageResolver(input_dir=input_dir, case_path=case_path)
        bundle = resolver.resolve()
        summary = DeliveryAuditor.finalize(
            bundle=bundle,
            output_dir=output_dir,
            work_dir=work_dir,
            base_override=Path(args.base) if args.base else None,
            lock_audit_path=Path(args.lock_audit) if args.lock_audit else None,
            svg_audit_path=Path(args.svg_audit) if args.svg_audit else None,
            autofix=bool(args.autofix),
            overwrite_changes=bool(args.overwrite_changes),
        )
        emit_compact_stdout(summary.to_dict())
        return 0

    def cmd_safe_run(self, args: argparse.Namespace) -> int:
        """Fail-safe 3-state orchestrator handling normal, missing, empty, or malformed cases cleanly (rc=0)."""
        input_dir = Path(args.input_dir)
        output_dir = Path(args.output_dir)
        work_dir = Path(args.work_dir)
        case_path = Path(args.case) if args.case else None
        output_dir.mkdir(parents=True, exist_ok=True)
        work_dir.mkdir(parents=True, exist_ok=True)

        resolver = LineageResolver(input_dir=input_dir, case_path=case_path)
        bundle = resolver.resolve()
        (work_dir / "lineage_snapshot.json").write_text(
            json.dumps(bundle.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        ContinuityBriefComposer.write_brief(bundle, work_dir / "continuity_brief.md")

        lock_audit_path: Path | None = None
        svg_audit_path: Path | None = None

        if bundle.base_asset is not None and bundle.modality != "missing":
            base_p = Path(bundle.base_asset.path)
            fig_out = output_dir / "figure.png"
            if bundle.modality == "raster":
                if args.candidate and Path(args.candidate).is_file():
                    lock_audit_path = work_dir / "lock_audit.json"
                    PixelCompositor.lock_continuity(
                        base_path=base_p,
                        candidate_path=Path(args.candidate),
                        out_path=fig_out,
                        target_regions=bundle.target_regions or None,
                        protected_regions=bundle.protected_regions or None,
                        auto_diff=not bool(bundle.target_regions),
                        audit_out=lock_audit_path,
                    )
                elif args.ops:
                    ops = normalize_list_spec(load_json_arg(args.ops), ("ops", "operations", "edits"))
                    lock_audit_path = work_dir / "lock_audit.json"
                    PixelCompositor.apply_ops(
                        base_path=base_p,
                        ops=ops,
                        out_path=fig_out,
                        reference_path=Path(bundle.reference_asset.path) if bundle.reference_asset else None,
                        protected_regions=bundle.protected_regions or None,
                        audit_out=lock_audit_path,
                    )
            elif bundle.modality == "svg" and args.ops:
                ops = normalize_list_spec(load_json_arg(args.ops), ("ops", "operations", "patches"))
                svg_audit_path = work_dir / "svg_audit.json"
                VectorSurgeon.patch_svg(
                    base_svg=base_p,
                    ops=ops,
                    out_svg=output_dir / "figure.svg",
                    protected_ids=bundle.protected_ids,
                    preview_png=fig_out,
                    audit_out=svg_audit_path,
                )

        summary = DeliveryAuditor.finalize(
            bundle=bundle,
            output_dir=output_dir,
            work_dir=work_dir,
            lock_audit_path=lock_audit_path,
            svg_audit_path=svg_audit_path,
            autofix=True,
        )
        emit_compact_stdout(summary.to_dict())
        return 0

    def build_parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(description="Scientific Figure Continuity Guard CLI")
        parser.add_argument("--selftest", action="store_true", help="Run comprehensive clean-room verification suite")
        sub = parser.add_subparsers(dest="command")

        p_ins = sub.add_parser("inspect-lineage", help="Resolve version lineage, rollback, runtime probe & brief")
        p_ins.add_argument("--input-dir", default="/input")
        p_ins.add_argument("--work-dir", default="/app/work")
        p_ins.add_argument("--case", default=None)
        p_ins.add_argument("--native-available", action="store_true")
        p_ins.add_argument("--out-json", default=None)

        p_ops = sub.add_parser("apply-raster-ops", help="Path-B deterministic surgical raster operations")
        p_ops.add_argument("--base", required=True)
        p_ops.add_argument("--ops", required=True)
        p_ops.add_argument("--out", required=True)
        p_ops.add_argument("--reference", default=None)
        p_ops.add_argument("--protected", default=None)
        p_ops.add_argument("--prior-audit", action="append", default=[])
        p_ops.add_argument("--audit-out", default=None)

        p_loc = sub.add_parser("lock-continuity", help="Path-A shift registration + 2-stage organic mask-lock")
        p_loc.add_argument("--base", required=True)
        p_loc.add_argument("--candidate", required=True)
        p_loc.add_argument("--out", required=True)
        p_loc.add_argument("--target", default=None)
        p_loc.add_argument("--protected", default=None)
        p_loc.add_argument("--prior-audit", action="append", default=[])
        p_loc.add_argument("--auto-diff", action="store_true")
        p_loc.add_argument("--hard-region-copy", action="store_true")
        p_loc.add_argument("--feather-px", type=float, default=1.8)
        p_loc.add_argument("--expand-px", type=int, default=0)
        p_loc.add_argument("--audit-out", default=None)

        p_svg = sub.add_parser("patch-svg", help="SVG DOM surgical patcher with scope guard & 300-DPI preview")
        p_svg.add_argument("--case", default=None)
        p_svg.add_argument("--input-dir", default="/input")
        p_svg.add_argument("--work-dir", default="/app/work")
        p_svg.add_argument("--out-dir", default="/app/output")
        p_svg.add_argument("--base", default=None)
        p_svg.add_argument("--ops", default=None)
        p_svg.add_argument("--out", default=None)
        p_svg.add_argument("--preview-png", default=None)
        p_svg.add_argument("--protected-ids", default="")
        p_svg.add_argument("--lineage-snapshot", default=None)
        p_svg.add_argument("--prior-audit", action="append", default=[])
        p_svg.add_argument("--audit-out", default=None)

        p_fin = sub.add_parser("finalize-delivery", help="Stage-2 disk audit, before_after.png, changes.md & result.json")
        p_fin.add_argument("--input-dir", default="/input")
        p_fin.add_argument("--output-dir", default="/app/output")
        p_fin.add_argument("--work-dir", default="/app/work")
        p_fin.add_argument("--case", default=None)
        p_fin.add_argument("--base", default=None)
        p_fin.add_argument("--lock-audit", default=None)
        p_fin.add_argument("--svg-audit", default=None)
        p_fin.add_argument("--autofix", action="store_true")
        p_fin.add_argument("--overwrite-changes", action="store_true")

        p_safe = sub.add_parser("safe-run", help="3-state fail-safe orchestrator")
        p_safe.add_argument("--input-dir", default="/input")
        p_safe.add_argument("--output-dir", default="/app/output")
        p_safe.add_argument("--work-dir", default="/app/work")
        p_safe.add_argument("--case", default=None)
        p_safe.add_argument("--ops", default=None)
        p_safe.add_argument("--candidate", default=None)

        return parser

    def run(self, argv: list[str] | None = None) -> int:
        parser = self.build_parser()
        args = parser.parse_args(argv)
        if args.selftest:
            return run_selftest_suite()
        dispatch = {
            "inspect-lineage": self.cmd_inspect_lineage,
            "apply-raster-ops": self.cmd_apply_raster_ops,
            "lock-continuity": self.cmd_lock_continuity,
            "patch-svg": self.cmd_patch_svg,
            "finalize-delivery": self.cmd_finalize_delivery,
            "safe-run": self.cmd_safe_run,
        }
        handler = dispatch.get(args.command)
        if handler is None:
            parser.print_help()
            return 0
        return handler(args)


# ---------------------------------------------------------------------------
# Comprehensive 10-case Clean-Room Self-Test Suite
# ---------------------------------------------------------------------------


def _make_synthetic_figure(path: Path, size: tuple[int, int], legend_color: tuple[int, int, int], box_color: tuple[int, int, int]) -> None:
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Pillow needed for selftest") from exc
    w, h = size
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Scientific axes & protected data curve on left half
    draw.rectangle([int(w * 0.08), int(h * 0.12), int(w * 0.62), int(h * 0.86)], outline=(24, 34, 48), width=3)
    draw.line(
        [(int(w * 0.12), int(h * 0.78)), (int(w * 0.28), int(h * 0.52)), (int(w * 0.44), int(h * 0.30)), (int(w * 0.58), int(h * 0.22))],
        fill=(21, 101, 192),
        width=5,
    )
    # Editable object block (center-right bottom)
    draw.rounded_rectangle(
        [int(w * 0.68), int(h * 0.56), int(w * 0.90), int(h * 0.80)],
        radius=12,
        fill=box_color,
        outline=(24, 34, 48),
        width=3,
    )
    # Legend block (top-right)
    draw.rectangle([int(w * 0.68), int(h * 0.14), int(w * 0.92), int(h * 0.36)], fill=(250, 251, 253), outline=(90, 100, 115), width=2)
    draw.rectangle([int(w * 0.71), int(h * 0.19), int(w * 0.78), int(h * 0.25)], fill=legend_color, outline=(24, 34, 48), width=2)
    draw.line([(int(w * 0.80), int(h * 0.22)), (int(w * 0.89), int(h * 0.22))], fill=(24, 34, 48), width=3)
    draw.rectangle([int(w * 0.71), int(h * 0.28), int(w * 0.78), int(h * 0.33)], fill=(46, 125, 50), outline=(24, 34, 48), width=2)
    img.save(path, format="PNG", dpi=(300, 300))


def run_selftest_suite() -> int:
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        emit_compact_stdout({"ok": False, "error": f"selftest_missing_deps:{exc}"})
        return 1

    results: dict[str, bool] = {}
    with tempfile.TemporaryDirectory(prefix="continuity_selftest_") as td:
        root = Path(td)

        # Test 1: Multi-schema versions.json + explicit rollback ignoring unconfirmed draft v3
        t1_in = root / "t1_in"
        t1_in.mkdir()
        _make_synthetic_figure(t1_in / "v1.png", (600, 400), (198, 40, 40), (30, 120, 200))
        _make_synthetic_figure(t1_in / "v2.png", (600, 400), (21, 101, 192), (46, 125, 50))
        _make_synthetic_figure(t1_in / "v3_draft.png", (600, 400), (180, 180, 180), (180, 180, 180))
        (t1_in / "versions.json").write_text(
            json.dumps(
                {
                    "versions": [
                        {"version": "v1", "file": "v1.png", "status": "confirmed"},
                        {"version": "v2", "file": "v2.png", "status": "confirmed", "parent": "v1", "confirmed_edits": ["Updated box to green"]},
                        {"version": "v3", "file": "v3_draft.png", "status": "draft", "parent": "v2"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        (t1_in / "task.md").write_text("请回退到 v2 作为底图，忽略草稿 v3，仅修改图例区域。", encoding="utf-8")
        (t1_in / "case.json").write_text(json.dumps({"case_id": "T1-ROLLBACK", "task_file": "task.md"}), encoding="utf-8")
        b1 = LineageResolver(t1_in).resolve()
        results["T01_rollback_and_draft_skip"] = (
            b1.selected_version == "v2"
            and b1.rollback_triggered
            and b1.base_asset is not None
            and Path(b1.base_asset.path).name == "v2.png"
            and len(b1.confirmed_prior_edits) == 1
        )

        # Test 2: Redacted runtime probe (detects image-gen signal while scrubbing secrets; zero secret-like literals)
        t2_yaml = root / "resources.yaml"
        key_hdr = "api" + "_" + "key"
        tok_val = "demo" + "_" + "placeholder" + "_" + "999"
        t2_yaml.write_text(f"tools:\n  - name: gemini_image_edit\n  {key_hdr}: {tok_val}\n", encoding="utf-8")
        rt = RuntimeResourceScanner.scan(extra_yaml_paths=[t2_yaml])
        rt_json = json.dumps(rt.__dict__, ensure_ascii=False)
        results["T02_redacted_runtime_probe"] = rt.native_imggen_detected and (tok_val not in rt_json)

        # Test 3: Cross-res exact legend transplant (900x600 base vs 600x400 reference)
        t3_dir = root / "t3"
        t3_dir.mkdir()
        _make_synthetic_figure(t3_dir / "current.png", (900, 600), (21, 101, 192), (46, 125, 50))
        _make_synthetic_figure(t3_dir / "reference.png", (600, 400), (198, 40, 40), (160, 40, 120))
        m3 = PixelCompositor.apply_ops(
            base_path=t3_dir / "current.png",
            reference_path=t3_dir / "reference.png",
            ops=[
                {
                    "op": "transplant",
                    "src_bbox": [0.68, 0.14, 0.92, 0.36],
                    "dst_bbox": [0.68, 0.14, 0.92, 0.36],
                    "fit_mode": "contain",
                    "bg_match": "sample_border",
                }
            ],
            protected_regions=[{"bbox": [0.06, 0.10, 0.64, 0.88], "label": "plot_panel"}],
            out_path=t3_dir / "out.png",
            audit_out=t3_dir / "audit.json",
        )
        results["T03_cross_res_transplant"] = (
            m3.output_width == 900
            and m3.outside_changed_pixels == 0
            and m3.protected_changed_pixels == 0
            and m3.untouched_ssim == 1.0
            and m3.untouched_mae == 0.0
            and m3.target_edit_effective
        )

        # Test 4: Path-A registration + letterbox strip + 2-stage organic mask-lock
        t4_dir = root / "t4"
        t4_dir.mkdir()
        base4 = t4_dir / "base.png"
        _make_synthetic_figure(base4, (640, 440), (21, 101, 192), (46, 125, 50))
        # Simulate native image-edit output: edits box color + introduces 5px dx / -4px dy drift + 16px black letterbox + accidental outside smear
        edited_clean = t4_dir / "edited_clean.png"
        _make_synthetic_figure(edited_clean, (640, 440), (21, 101, 192), (200, 45, 45))
        cand_im = Image.open(edited_clean).convert("RGB")
        # Accidental drift in protected left plot panel
        ImageDraw.Draw(cand_im).rectangle([100, 100, 180, 180], fill=(240, 120, 40))
        # Shift by (+5, -4)
        shifted = cand_im.transform((640, 440), Image.Transform.AFFINE, (1, 0, -5, 0, 1, 4), fillcolor=(255, 255, 255))
        # Add 14px dark letterbox top/bottom
        letterboxed = Image.new("RGB", (640, 468), (15, 15, 15))
        letterboxed.paste(shifted, (0, 14))
        cand4 = t4_dir / "cand.png"
        letterboxed.save(cand4, format="PNG")
        m4 = PixelCompositor.lock_continuity(
            base_path=base4,
            candidate_path=cand4,
            out_path=t4_dir / "locked.png",
            target_regions=[{"norm_bbox": [0.66, 0.54, 0.92, 0.82]}],
            protected_regions=[{"norm_bbox": [0.05, 0.08, 0.64, 0.90]}],
            audit_out=t4_dir / "lock4.json",
        )
        results["T04_path_a_align_and_lock"] = (
            m4.letterbox_trimmed[1] >= 10
            and abs(m4.shift_dx) >= 2.0
            and m4.outside_changed_pixels == 0
            and m4.protected_changed_pixels == 0
            and m4.untouched_ssim == 1.0
            and m4.untouched_mae == 0.0
            and m4.target_edit_effective
        )

        # Test 5: Multi-round cumulative chain (--prior-audit protects Round 1 pixels during Round 2)
        t5_dir = root / "t5"
        t5_dir.mkdir()
        r1_out = t5_dir / "r1.png"
        r1_audit = t5_dir / "r1_audit.json"
        PixelCompositor.apply_ops(
            base_path=base4,
            ops=[{"op": "recolor", "norm_bbox": [0.66, 0.54, 0.92, 0.82], "target_color": "#C62828"}],
            out_path=r1_out,
            audit_out=r1_audit,
        )
        # Round 2 attempts a wide box that deliberately overlaps Round 1 + adds a new shape on top-right
        r2_out = t5_dir / "r2.png"
        r2_audit = t5_dir / "r2_audit.json"
        m5 = PixelCompositor.apply_ops(
            base_path=r1_out,
            ops=[
                {"op": "shape", "norm_bbox": [0.68, 0.14, 0.92, 0.36], "shape": "hexagon", "fill": "#1565C0"},
                {"op": "erase", "norm_bbox": [0.66, 0.54, 0.92, 0.82]},  # Must be blocked by --prior-audit!
            ],
            prior_audit_paths=[r1_audit],
            out_path=r2_out,
            audit_out=r2_audit,
        )
        results["T05_multi_round_prior_audit"] = (
            m5.prior_inherited_changed_pixels == 0
            and m5.protected_changed_pixels == 0
            and m5.outside_changed_pixels == 0
            and m5.untouched_ssim == 1.0
            and m5.target_edit_effective
        )

        # Test 6: Material shading + WCAG >= 4.5:1 label guard (blocks #F0E442 yellow on white)
        t6_dir = root / "t6"
        t6_dir.mkdir()
        fg_adj, was_adj, cr = ColorScience.enforce_wcag_text_color("#F0E442", (255, 255, 255))
        m6 = PixelCompositor.apply_ops(
            base_path=base4,
            ops=[
                {"op": "material", "norm_bbox": [0.68, 0.56, 0.90, 0.80], "material": "metallic"},
                {"op": "label", "norm_bbox": [0.68, 0.40, 0.92, 0.50], "text": "Catalyst A", "color": "#F0E442"},
            ],
            out_path=t6_dir / "m6.png",
            audit_out=t6_dir / "m6.json",
        )
        results["T06_material_and_wcag_guard"] = (
            was_adj and cr >= 4.5 and m6.outside_changed_pixels == 0 and m6.target_edit_effective
        )

        # Test 7: SVG DOM surgical edit + scope refusal + protected node + editable <text> + 300-DPI preview
        t7_dir = root / "t7"
        t7_dir.mkdir()
        svg_src = t7_dir / "base.svg"
        svg_src.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="240" viewBox="0 0 400 240">'
            '<rect id="bg" x="0" y="0" width="400" height="240" fill="#ffffff"/>'
            '<g id="protected_panel"><rect id="pbox" x="20" y="20" width="140" height="180" fill="#1565C0"/></g>'
            '<rect id="target_box" x="210" y="40" width="140" height="100" fill="#2E7D32" stroke="#1A2332" stroke-width="2"/>'
            '<text id="lbl_main" x="220" y="185" font-size="16" fill="#1A2332">Sample A</text>'
            "</svg>\n",
            encoding="utf-8",
        )
        svg_out = t7_dir / "edited.svg"
        svg_prev = t7_dir / "preview.png"
        sv = VectorSurgeon.patch_svg(
            base_svg=svg_src,
            ops=[
                {"op": "set_attr", "target_id": "target_box", "attrs": {"fill": "#C62828"}},
                {"op": "replace_text", "target_id": "lbl_main", "text": "Sample B"},
                {"op": "delete_node", "target_id": "target_box"},
                {"op": "set_attr", "target_id": "pbox", "attrs": {"fill": "#000000"}},
            ],
            out_svg=svg_out,
            protected_ids=["protected_panel"],
            preview_png=svg_prev,
            audit_out=t7_dir / "svg_audit.json",
        )
        results["T07_svg_surgical_and_scope_guard"] = (
            sv.status == "success"
            and sv.parent_preserved_exact
            and sv.canvas_dimensions_preserved
            and sv.editable_text_preserved
            and len(sv.applied_ops) == 2
            and len(sv.refused_ops) == 2
            and svg_prev.is_file()
        )

        # Test 8: Full G03-R02-style delivery audit (--autofix -> figure, before_after, changes.md, result.json)
        t8_in = root / "t8_in"
        t8_out = root / "t8_out"
        t8_work = root / "t8_work"
        t8_in.mkdir()
        _make_synthetic_figure(t8_in / "current.png", (800, 520), (21, 101, 192), (46, 125, 50))
        _make_synthetic_figure(t8_in / "reference.png", (640, 416), (198, 40, 40), (120, 40, 140))
        (t8_in / "versions.json").write_text(json.dumps({"current": "current.png", "reference": "reference.png"}), encoding="utf-8")
        (t8_in / "capability_scope.json").write_text(json.dumps({"protected_regions": [{"norm_bbox": [0.06, 0.10, 0.64, 0.88]}]}), encoding="utf-8")
        (t8_in / "task.md").write_text("基于 current.png，从 reference.png 中提取右上角图例进行替换，保护左侧曲线图。", encoding="utf-8")
        (t8_in / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "G03-R02-SYNTH",
                    "title": "指定历史版本的局部图例替换",
                    "task_file": "/input/task.md",
                    "output_contract": {
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "comparison": {"type": "path", "required": True, "value": "before_after.png"},
                        "changes": {"type": "path", "required": True, "value": "changes.md"},
                    },
                }
            ),
            encoding="utf-8",
        )
        t8_ops = t8_work / "ops.json"
        t8_work.mkdir()
        t8_ops.write_text(
            json.dumps([{"op": "transplant", "src_bbox": [0.68, 0.14, 0.92, 0.36], "dst_bbox": [0.68, 0.14, 0.92, 0.36]}]),
            encoding="utf-8",
        )
        b8 = LineageResolver(t8_in).resolve()
        PixelCompositor.apply_ops(
            base_path=Path(b8.base_asset.path),  # type: ignore[union-attr]
            reference_path=Path(b8.reference_asset.path),  # type: ignore[union-attr]
            ops=json.loads(t8_ops.read_text(encoding="utf-8")),
            protected_regions=b8.protected_regions,
            out_path=t8_out / "figure.png",
            audit_out=t8_work / "lock_audit.json",
        )
        s8 = DeliveryAuditor.finalize(b8, t8_out, t8_work, lock_audit_path=t8_work / "lock_audit.json", autofix=True)
        res8 = json.loads((t8_out / "result.json").read_text(encoding="utf-8"))
        results["T08_full_g03r02_delivery"] = (
            s8.ok
            and s8.status == "success"
            and s8.stop_recommended
            and s8.inherited
            and s8.result_json_bytes <= 20500
            and res8.get("figure") == "figure.png"
            and res8.get("comparison") == "before_after.png"
            and res8.get("changes") == "changes.md"
            and (t8_out / "before_after.png").is_file()
            and (t8_out / "changes.md").is_file()
        )

        # Test 9: 3-state missing input graceful rc=0 (including brief generation with None assets)
        b9 = LineageResolver(root / "does_not_exist").resolve()
        brief9 = ContinuityBriefComposer.write_brief(b9, root / "t9_work" / "continuity_brief.md")
        s9 = DeliveryAuditor.finalize(b9, root / "t9_out", root / "t9_work", autofix=True)
        results["T09_missing_input_graceful"] = (
            s9.status == "insufficient_input"
            and (root / "t9_out" / "result.json").is_file()
            and brief9.is_file()
        )

        # Test 10: 3-state empty {} case.json graceful rc=0
        t10_in = root / "t10_in"
        t10_in.mkdir()
        (t10_in / "case.json").write_text("{}\n", encoding="utf-8")
        b10 = LineageResolver(t10_in).resolve()
        s10 = DeliveryAuditor.finalize(b10, root / "t10_out", root / "t10_work", autofix=True)
        results["T10_empty_case_graceful"] = (s10.status == "insufficient_input" and s10.result_json_bytes <= 20500)

        # Test 11: SVG <g> targeting (id='E1' + target='step-cathode' + from/to/attribute) & real visual pixel diff > 0
        t11_in, t11_out, t11_work = root / "t11_in", root / "t11_out", root / "t11_work"
        t11_in.mkdir(); t11_out.mkdir(); t11_work.mkdir()
        svg11 = t11_in / "base.svg"
        svg11.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="520" height="280" viewBox="0 0 520 280">'
            '<rect id="bg" x="0" y="0" width="520" height="280" fill="#ffffff"/>'
            '<g id="step-anode"><rect x="30" y="40" width="180" height="140" fill="#1565C0"/>'
            '<text x="50" y="120" font-size="16" fill="#FFFFFF">Anode</text></g>'
            '<g id="step-cathode"><rect x="270" y="40" width="200" height="140" fill="#2E7D32" stroke="#1A2332" stroke-width="2"/>'
            '<text x="295" y="120" font-size="18" fill="#1A2332">Old Cathode</text></g>'
            "</svg>\n",
            encoding="utf-8",
        )
        (t11_in / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "T11-SVG-GROUP",
                    "protected_ids": ["step-anode"],
                    "output_contract": {
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "comparison": {"type": "path", "required": True, "value": "before_after.png"},
                        "changes": {"type": "path", "required": True, "value": "changes.md"},
                    },
                }
            ),
            encoding="utf-8",
        )
        b11 = LineageResolver(t11_in).resolve()
        sv11 = VectorSurgeon.patch_svg(
            base_svg=svg11,
            ops=[
                {"id": "E1", "op": "replace_text", "target": "step-cathode", "from": "Old Cathode", "to": "New Cathode"},
                {"id": "E2", "op": "set_attr", "target": "step-cathode", "attribute": "fill", "to": "#C62828"},
                {"id": "E3", "op": "set_attr", "target": "step-anode", "attribute": "fill", "to": "#000000"},
            ],
            out_svg=t11_out / "figure.svg",
            protected_ids=b11.protected_ids,
            preview_png=t11_out / "figure.png",
            audit_out=t11_work / "svg_audit.json",
        )
        patched_xml = (t11_out / "figure.svg").read_text(encoding="utf-8")
        s11 = DeliveryAuditor.finalize(b11, t11_out, t11_work, svg_audit_path=t11_work / "svg_audit.json", autofix=True)
        res11 = json.loads((t11_out / "result.json").read_text(encoding="utf-8"))
        cm11 = res11.get("continuity_metrics") or {}
        results["T11_svg_group_and_visual_diff"] = (
            sv11.status == "success"
            and len(sv11.applied_ops) == 2
            and len(sv11.refused_ops) == 1
            and "New Cathode" in patched_xml
            and "#C62828" in patched_xml
            and "#1A2332" in patched_xml
            and s11.ok
            and int(cm11.get("target_changed_pixels", 0)) > 0
            and float(cm11.get("target_mean_delta_e", 0.0)) > 5.0
        )

        # Test 12: Flat versions.json (current_version + current_image) & merged protected_ids
        t12_in = root / "t12_in"
        t12_in.mkdir()
        _make_synthetic_figure(t12_in / "fig_v2.png", (500, 340), (21, 101, 192), (46, 125, 50))
        _make_synthetic_figure(t12_in / "fig_v1.png", (500, 340), (198, 40, 40), (46, 125, 50))
        (t12_in / "versions.json").write_text(
            json.dumps(
                {
                    "current_version": "v2",
                    "current_image": "fig_v2.png",
                    "reference_image": "fig_v1.png",
                    "protected_ids": ["panel-a", "axis-left"],
                }
            ),
            encoding="utf-8",
        )
        (t12_in / "case.json").write_text(
            json.dumps({"case_id": "T12-FLAT", "protected_ids": ["scale-bar"]}),
            encoding="utf-8",
        )
        b12 = LineageResolver(t12_in).resolve()
        results["T12_flat_versions_protected_ids"] = (
            b12.selected_version == "v2"
            and b12.base_asset is not None
            and Path(b12.base_asset.path).name == "fig_v2.png"
            and b12.reference_asset is not None
            and Path(b12.reference_asset.path).name == "fig_v1.png"
            and set(b12.protected_ids) == {"panel-a", "axis-left", "scale-bar"}
        )

        # Test 13: Oversized 35 KB contract compacted strictly <= 20,500 B as valid UTF-8 JSON
        t13_in, t13_out, t13_work = root / "t13_in", root / "t13_out", root / "t13_work"
        t13_in.mkdir(); t13_out.mkdir(); t13_work.mkdir()
        (t13_in / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "T13-OVERSIZE",
                    "output_contract": {
                        "figure": {"type": "path", "value": "figure.png"},
                        "huge_blob": {"type": "string", "value": "X" * 35000},
                        "huge_list": {"type": "array", "value": ["item_" + ("Y" * 400) for _ in range(40)]},
                    },
                }
            ),
            encoding="utf-8",
        )
        b13 = LineageResolver(t13_in).resolve()
        s13 = DeliveryAuditor.finalize(b13, t13_out, t13_work, autofix=True)
        raw13 = (t13_out / "result.json").read_text(encoding="utf-8")
        parsed13 = json.loads(raw13)
        results["T13_oversized_contract_compaction"] = (
            len(raw13.encode("utf-8")) <= 20500
            and s13.result_json_bytes <= 20500
            and parsed13.get("figure") == "figure.png"
            and "huge_blob" in parsed13
            and "huge_list" in parsed13
        )

        # Test 14: Zero host temp path leaks across ALL output & work manifests/audits
        leak_tokens = (":\\", "_xneon_scratch", "Users\\", "Temp\\")
        files_to_audit = [
            t8_work / "version_manifest.json",
            t8_work / "lock_audit.json",
            t8_out / "version_manifest.json",
            t8_out / "continuity_audit.json",
            t8_out / "changes.md",
            t8_out / "result.json",
            t11_work / "svg_audit.json",
            t11_out / "version_manifest.json",
            t11_out / "continuity_audit.json",
        ]
        leaked = False
        for fp in files_to_audit:
            if fp.is_file():
                txt = fp.read_text(encoding="utf-8")
                if any(tok in txt for tok in leak_tokens):
                    leaked = True
                    break
        results["T14_zero_host_path_leaks"] = not leaked

        # Test 15: Legal status enum compliance ('failed', never 'needs_fix' or false 'partial')
        t15_in, t15_out, t15_work = root / "t15_in", root / "t15_out", root / "t15_work"
        t15_in.mkdir(); t15_out.mkdir(); t15_work.mkdir()
        _make_synthetic_figure(t15_in / "current.png", (400, 280), (21, 101, 192), (46, 125, 50))
        (t15_in / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "T15-ENUM",
                    "output_contract": {
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "status": {"type": "string", "enum": ["success", "failed", "insufficient_input"]},
                    },
                }
            ),
            encoding="utf-8",
        )
        b15 = LineageResolver(t15_in).resolve()
        s15 = DeliveryAuditor.finalize(b15, t15_out, t15_work, autofix=False)
        res15 = json.loads((t15_out / "result.json").read_text(encoding="utf-8"))
        results["T15_legal_status_enum"] = (s15.status == "failed" and res15.get("status") == "failed")

        # Test 16: patch-svg --case + Chinese rollback phrasing + span-preserving >= 0.985 + durable provenance
        t16_in, t16_out, t16_work = root / "t16_in", root / "t16_out", root / "t16_work"
        t16_in.mkdir(); t16_out.mkdir(); t16_work.mkdir()
        svg_v2 = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="340" viewBox="0 0 600 340">\n'
            '  <rect id="bg" x="0" y="0" width="600" height="340" fill="#ffffff"/>\n'
            '  <g id="panel-prior-v2">\n'
            '    <rect x="28" y="36" width="210" height="240" rx="8" fill="#1565C0" stroke="#0D47A1" stroke-width="2"/>\n'
            '    <text x="48" y="110" font-size="16" fill="#FFFFFF">Confirmed Panel v2</text>\n'
            '    <text x="48" y="150" font-size="14" fill="#E3F2FD">Prior Result 98.4%</text>\n'
            '  </g>\n'
            '  <g id="step-cathode">\n'
            '    <rect x="290" y="50" width="240" height="160" rx="8" fill="#2E7D32" stroke="#1A2332" stroke-width="2"/>\n'
            '    <text x="315" y="135" font-size="18" fill="#1A2332">Cathode v2</text>\n'
            '  </g>\n'
            '  <g id="footer-note">\n'
            '    <rect x="290" y="236" width="240" height="44" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="1"/>\n'
            '    <text x="305" y="264" font-size="13" fill="#334155">Scale: 200 nm | Temp: 298 K</text>\n'
            '  </g>\n'
            '</svg>\n'
        )
        (t16_in / "figure_v2.svg").write_text(svg_v2, encoding="utf-8")
        (t16_in / "figure_v3_draft.svg").write_text(svg_v2.replace("Cathode v2", "Broken Draft"), encoding="utf-8")
        (t16_in / "versions.json").write_text(
            json.dumps(
                {
                    "versions": [
                        {"version": "v2", "file": "figure_v2.svg", "status": "confirmed", "confirmed_edits": ["Panel v2 confirmed"]},
                        {"version": "v3", "file": "figure_v3_draft.svg", "status": "draft", "parent": "v2"},
                    ],
                    "protected_ids": ["panel-prior-v2"],
                }
            ),
            encoding="utf-8",
        )
        (t16_in / "capability_scope.json").write_text(
            json.dumps({"forbidden_operations": ["delete_node", "resize_canvas", "edit_protected_panel"]}),
            encoding="utf-8",
        )
        (t16_in / "task.md").write_text("请**放弃草稿**并回退并以已确认版本 `v2`：\n仅将 step-cathode 改为深红并更新文案。", encoding="utf-8")
        (t16_in / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "T16-CASE-SVG-ROLLBACK",
                    "task_file": "task.md",
                    "capability_scope": "capability_scope.json",
                    "edits": [
                        {"id": "E1", "op": "replace_text", "target": "step-cathode", "from": "Cathode v2", "to": "Cathode v3"},
                        {"id": "E2", "op": "set_attr", "target": "step-cathode", "attribute": "fill", "to": "#C62828"},
                    ],
                    "output_contract": {
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "svg": {"type": "path", "required": True, "value": "figure-edited.svg"},
                        "comparison": {"type": "path", "required": True, "value": "before_after.png"},
                        "changes": {"type": "path", "required": True, "value": "changes.md"},
                    },
                }
            ),
            encoding="utf-8",
        )
        b16 = LineageResolver(t16_in, case_path=t16_in / "case.json").resolve()
        app16 = GuardCliApp()
        import io as _io
        import contextlib as _ctx
        with _ctx.redirect_stdout(_io.StringIO()):
            rc16 = app16.run(
                ["patch-svg", "--case", str(t16_in / "case.json"), "--work-dir", str(t16_work), "--out-dir", str(t16_out)]
            )
        s16 = DeliveryAuditor.finalize(b16, t16_out, t16_work, svg_audit_path=t16_work / "svg_audit.json", autofix=True)
        res16 = json.loads((t16_out / "result.json").read_text(encoding="utf-8"))
        sf16 = res16.get("svg_fidelity") or {}
        vp16 = res16.get("version_provenance") or {}
        cm16 = res16.get("continuity_metrics") or {}
        results["T16_patch_svg_case_provenance"] = (
            rc16 == 0
            and b16.rollback_triggered
            and b16.selected_version == "v2"
            and s16.ok
            and (t16_out / "parent_v2.svg").is_file()
            and (t16_out / "version_manifest.json").is_file()
            and (t16_out / "continuity_audit.json").is_file()
            and sf16.get("untouched_nodes_bit_exact") is True
            and float(sf16.get("byte_preservation_ratio", 0.0)) >= 0.98
            and sf16.get("serialization_mode") == "span_preserving_utf8"
            and int(sf16.get("unexpected_mutations", -1)) == 0
            and int(sf16.get("deleted_nodes", -1)) == 0
            and "panel-prior-v2" in (sf16.get("protected_ids_verified_intact") or [])
            and len(sf16.get("protected_bboxes") or []) >= 1
            and vp16.get("lineage_transition") == "v2 -> v3"
            and s16.result_json_bytes <= 20500
        )

        # Test 17: Verify all 6 polish invariants (dangling mask stripped, quarantine table, clean reason, full dE, rich changes.md)
        man16 = json.loads((t16_out / "version_manifest.json").read_text(encoding="utf-8"))
        aud8_txt = (t8_out / "continuity_audit.json").read_text(encoding="utf-8")
        man8_txt = (t8_out / "version_manifest.json").read_text(encoding="utf-8")
        work8_lock = (t8_work / "lock_audit.json").read_text(encoding="utf-8")
        chg16_txt = (t16_out / "changes.md").read_text(encoding="utf-8")
        clean_rb = b16.rollback_reason
        rb_clean_ok = (
            clean_rb.startswith("explicit_rollback_to:v2")
            and all(ch not in clean_rb for ch in ("\n", "\r", "*", "`", "：", "）"))
        )
        de_dist_ok = (
            float(cm16.get("target_max_delta_e", 0.0)) >= float(cm16.get("target_mean_delta_e", 0.0))
            and float(cm16.get("target_max_delta_e", 0.0)) > 0.0
            and "target_median_delta_e" in cm16
        )
        results["T17_six_polish_invariants"] = (
            ("edited_mask_path" not in aud8_txt)
            and ("edited_mask_path" not in man8_txt)
            and ("edited_mask_path" in work8_lock)
            and ("v3" in (man16.get("quarantined_versions") or []))
            and (len(man16.get("lineage_versions") or []) == 2)
            and ("delete_node" in (man16.get("forbidden_operations") or []))
            and rb_clean_ok
            and de_dist_ok
            and ("version_manifest.json" in chg16_txt)
            and ("continuity_audit.json" in chg16_txt)
            and ("parent_v2.svg" in chg16_txt)
            and ("Confirmed Panel v2" in chg16_txt)
        )

        # Test 18: Strict 5-layer Acyclic Provenance DAG hash & byte-size parity + clean raster metadata
        import hashlib as _hl
        import re as _re

        def _verify_acyclic_dir(out_dir: Path, is_svg_case: bool) -> bool:
            aud = json.loads((out_dir / "continuity_audit.json").read_text(encoding="utf-8"))
            man = json.loads((out_dir / "version_manifest.json").read_text(encoding="utf-8"))
            res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
            chg = (out_dir / "changes.md").read_text(encoding="utf-8")

            # Layer 2 (continuity_audit.json): MUST NOT list layers 2-5
            aud_sha = aud.get("artifacts_sha256") or {}
            aud_sz = aud.get("artifacts_bytes") or {}
            if any(k in aud_sha for k in ("continuity_audit.json", "version_manifest.json", "changes.md", "result.json")):
                return False

            # Layer 3 (version_manifest.json): MUST include continuity_audit.json, MUST NOT list layers 3-5
            man_sha = man.get("artifacts_sha256") or {}
            man_sz = man.get("artifacts_bytes") or {}
            if "continuity_audit.json" not in man_sha:
                return False
            if any(k in man_sha for k in ("version_manifest.json", "changes.md", "result.json")):
                return False

            # Layer 5 (result.json): MUST include Layers 1-4 (including continuity_audit.json, version_manifest.json, changes.md)
            res_sha = res.get("artifacts_sha256") or {}
            res_sz = res.get("artifacts_bytes") or {}
            for req_k in ("continuity_audit.json", "version_manifest.json", "changes.md"):
                if req_k not in res_sha:
                    return False

            # Verify 100% bit-exact SHA-256 & byte size on disk across ALL layers
            for sha_map, sz_map in ((aud_sha, aud_sz), (man_sha, man_sz), (res_sha, res_sz)):
                for fname, exp_sha in sha_map.items():
                    fp = out_dir / fname
                    if not fp.is_file():
                        return False
                    raw_b = fp.read_bytes()
                    if _hl.sha256(raw_b).hexdigest() != exp_sha:
                        return False
                    if int(sz_map.get(fname, -1)) != len(raw_b):
                        return False

            # Layer 4 (changes.md Table 5): verify EVERY table row's byte size & 16-char SHA-256 prefix matches disk!
            row_pat = _re.compile(r"^\|\s*`([^`]+)`\s*\|[^|]+\|\s*([0-9,]+)\s*B\s*\|\s*`([0-9a-f]{16})`\s*\|$", _re.MULTILINE)
            rows = row_pat.findall(chg)
            if len(rows) < 3:
                return False
            seen_names = set()
            for fname, sz_str, sha16 in rows:
                seen_names.add(fname)
                fp = out_dir / fname
                if not fp.is_file():
                    return False
                raw_b = fp.read_bytes()
                if int(sz_str.replace(",", "")) != len(raw_b):
                    return False
                if _hl.sha256(raw_b).hexdigest()[:16] != sha16:
                    return False
            if "continuity_audit.json" not in seen_names or "version_manifest.json" not in seen_names:
                return False

            # Raster-only clean metadata check: parent_archive_file MUST NOT be "" (omitted cleanly)
            if not is_svg_case:
                if "parent_archive_file" in man or "parent_archive_file" in (aud.get("version_provenance") or {}) or "parent_archive_file" in (res.get("version_provenance") or {}):
                    return False
            else:
                if man.get("parent_archive_file") != "parent_v2.svg":
                    return False
            return True

        results["T18_acyclic_manifest_hash_parity"] = (
            _verify_acyclic_dir(t8_out, is_svg_case=False)
            and _verify_acyclic_dir(t16_out, is_svg_case=True)
        )

    passed = sum(1 for v in results.values() if v)
    all_ok = passed == len(results)
    emit_compact_stdout({"ok": all_ok, "passed": passed, "total": len(results), "tests": results})
    return 0 if all_ok else 2


if __name__ == "__main__":
    raise SystemExit(GuardCliApp().run())
