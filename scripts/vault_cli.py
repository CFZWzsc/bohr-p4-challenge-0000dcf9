#!/usr/bin/env python3
"""Unified CLI entrypoint for Figure Revision Vault (Wave-3 D0005 Turn-1 Deterministic)."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPT_DIR: Path = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from revision_vault.dag_emitter import TurnPipeline  # noqa: E402
from revision_vault.raster_vault import MaskLockEngine, RasterSurgeon  # noqa: E402
from revision_vault.schema import (  # noqa: E402
    BRIEF_BUDGET_BYTES,
    DigestVault,
    JsonCodec,
    Modality,
    PathSanitizer,
    RESULT_PATH_OBJ_BUDGET_BYTES,
    RectBox,
)
from revision_vault.svg_surgeon import SvgSurgeon  # noqa: E402
from revision_vault.topology import LineageArbiter  # noqa: E402


def _emit_stdout(obj: dict[str, Any]) -> None:
    print(json.dumps(PathSanitizer.scrub_tree(obj), ensure_ascii=False, indent=2))


def _parse_rect_flags(raw_list: list[str] | None) -> list[RectBox]:
    boxes: list[RectBox] = []
    for item in raw_list or []:
        b = RectBox.from_raw(item)
        if b is not None and b.area > 0:
            boxes.append(b)
    return boxes


def _cmd_run_all(args: argparse.Namespace) -> int:
    work_dir: Path = Path(args.work)
    blueprint = LineageArbiter.build_blueprint(
        case_arg=Path(args.case) if args.case else None,
        input_arg=Path(args.input) if args.input else None,
        work_dir=work_dir,
        native_flag=bool(args.native_available),
    )
    report = TurnPipeline.run_turn1_complete(
        blueprint=blueprint,
        work_dir=work_dir,
        out_dir=Path(args.out),
    )
    _emit_stdout(report)
    return 0


def _cmd_finalize(args: argparse.Namespace) -> int:
    work_dir: Path = Path(args.work)
    blueprint = LineageArbiter.build_blueprint(
        case_arg=Path(args.case) if args.case else None,
        input_arg=Path(args.input) if args.input else None,
        work_dir=work_dir,
        native_flag=bool(args.native_available),
    )
    ov_path: Path | None = Path(args.overlay) if args.overlay else None
    report = TurnPipeline.finalize_with_overlay(
        blueprint=blueprint,
        work_dir=work_dir,
        out_dir=Path(args.out),
        overlay_path=ov_path,
        method_override=args.method or None,
    )
    _emit_stdout(report)
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    work_dir: Path = Path(args.work)
    blueprint = LineageArbiter.build_blueprint(
        case_arg=Path(args.case) if args.case else None,
        input_arg=Path(args.input) if args.input else None,
        work_dir=work_dir,
        native_flag=bool(args.native_available),
    )
    work_dir.mkdir(parents=True, exist_ok=True)
    snap: dict[str, Any] = {
        "ok": True,
        "case_id": blueprint.case_id,
        "title": blueprint.title,
        "topology": blueprint.topology_tag,
        "modality": blueprint.modality.value,
        "base_version": blueprint.base_version,
        "base_file": PathSanitizer.pure_name(blueprint.base_svg or blueprint.base_raster),
        "base_size": list(blueprint.base_size),
        "reference_file": PathSanitizer.pure_name(blueprint.reference_raster),
        "reference_size": list(blueprint.reference_size),
        "historical_rollback": blueprint.historical_rollback,
        "quarantined": [{"dag_id": q.dag_id, "file": q.filename, "reason": q.reason} for q in blueprint.quarantined],
        "protected_regions": [r.as_list() for r in blueprint.protected_regions],
        "inferred_prior_regions": [r.as_list() for r in blueprint.inferred_prior_regions],
        "protected_ids": list(blueprint.protected_ids),
        "native_imggen_ready": blueprint.runtime_cap.native_imggen_ready,
        "planned_raster_ops": list(blueprint.planned_raster_ops),
        "planned_svg_ops": list(blueprint.planned_svg_ops),
        "warnings": list(blueprint.warnings),
    }
    JsonCodec.write_json(work_dir / "lineage_snapshot.json", snap, compact=False)
    _emit_stdout(snap)
    return 0


def _cmd_edit_raster(args: argparse.Namespace) -> int:
    ops_raw, err = JsonCodec.read_tolerant(Path(args.ops))
    if err or not isinstance(ops_raw, (dict, list)):
        _emit_stdout({"ok": False, "error": err or "invalid_ops_json"})
        return 0
    ops_list = ops_raw.get("ops", []) if isinstance(ops_raw, dict) else ops_raw
    base_p: Path = Path(args.base)
    if not base_p.is_file():
        _emit_stdout({"ok": False, "error": "missing_base_image"})
        return 0
    edit_rects, applied = RasterSurgeon.apply_ops(
        base_raster=base_p,
        ops=ops_list,
        input_dir=Path(args.input_dir) if args.input_dir else base_p.parent,
        out_candidate=Path(args.out),
    )
    _emit_stdout(
        {
            "ok": True,
            "applied_count": len(applied),
            "edit_rects": [r.as_list() for r in edit_rects],
            "out": PathSanitizer.pure_name(args.out),
        }
    )
    return 0


def _cmd_lock_mask(args: argparse.Namespace) -> int:
    base_p: Path = Path(args.base)
    cand_p: Path = Path(args.candidate)
    if not base_p.is_file() or not cand_p.is_file():
        _emit_stdout({"ok": False, "error": "missing_base_or_candidate"})
        return 0
    prior_rects: list[RectBox] = []
    for pa in args.prior_audit or []:
        loaded, err = JsonCodec.read_tolerant(Path(pa))
        if not err and isinstance(loaded, dict):
            for rr in loaded.get("edit_rects") or []:
                b = RectBox.from_raw(rr)
                if b is not None and b.area > 0:
                    prior_rects.append(b)
    rep = MaskLockEngine.lock(
        base_raster=base_p,
        candidate_raster=cand_p,
        out_figure=Path(args.out),
        edit_rects=_parse_rect_flags(args.rect),
        protected_rects=_parse_rect_flags(args.protected),
        prior_inherited_rects=prior_rects,
        feather=int(args.feather),
        auto_diff_cluster=bool(args.auto_diff_cluster),
        noise_thresh=int(args.noise_thresh),
    )
    work_dir: Path = Path(args.work)
    work_dir.mkdir(parents=True, exist_ok=True)
    rep_path: Path = Path(args.report) if args.report else (work_dir / "pixel_lock_audit.json")
    JsonCodec.write_json(rep_path, rep.to_dict(), compact=False)
    _emit_stdout({"ok": True, **rep.to_dict()})
    return 0


def _cmd_edit_svg(args: argparse.Namespace) -> int:
    blueprint = LineageArbiter.build_blueprint(
        case_arg=Path(args.case) if args.case else None,
        input_arg=Path(args.input) if args.input else None,
        work_dir=Path(args.work),
    )
    if blueprint.base_svg is None or not blueprint.base_svg.is_file():
        _emit_stdout({"ok": False, "error": "missing_base_svg"})
        return 0
    edits = list(blueprint.planned_svg_ops)
    if args.ops:
        ov_ops, err = JsonCodec.read_tolerant(Path(args.ops))
        if not err and isinstance(ov_ops, dict) and isinstance(ov_ops.get("edits"), list):
            edits = ov_ops["edits"]
        elif not err and isinstance(ov_ops, list):
            edits = ov_ops
    rep = SvgSurgeon.execute(
        source_svg=blueprint.base_svg,
        parent_version=blueprint.base_version,
        edits=edits,
        protected_ids=blueprint.protected_ids,
        allowed_ops=blueprint.allowed_operations,
        out_dir=Path(args.out),
    )
    work_dir: Path = Path(args.work)
    work_dir.mkdir(parents=True, exist_ok=True)
    JsonCodec.write_json(work_dir / "svg_surgery_audit.json", rep.to_dict(), compact=False)
    _emit_stdout({"ok": True, **rep.to_dict()})
    return 0


def _run_selftest() -> int:
    """Comprehensive self-test suite (>= 24 assertions) covering Turn-1 standalone, 4 topologies, SVG, Raster, overlays & 3-state."""
    checks: list[tuple[str, bool, str]] = []

    def _assert(name: str, cond: bool, detail: str = "") -> None:
        checks.append((name, bool(cond), detail))

    try:
        from PIL import Image, ImageDraw
    except ImportError:
        Image = None  # type: ignore
        ImageDraw = None  # type: ignore

    with tempfile.TemporaryDirectory(prefix="rev_vault_st_") as td_str:
        td: Path = Path(td_str)

        # --- TEST SUITE A: SVG Turn-1 Standalone + Policy Refusal + 5-Layer Acyclic DAG ---
        svg_dir: Path = td / "svg_case"
        svg_dir.mkdir()
        svg_src = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 480" width="800" height="480">\n'
            '  <rect id="bg" x="0" y="0" width="800" height="480" fill="#FFFFFF"/>\n'
            '  <g id="reactor-zone">\n'
            '    <rect id="cat-bed" x="80" y="90" width="240" height="120" rx="12" fill="#FEE2E2" stroke="#B91C1C" stroke-width="2"/>\n'
            '    <text id="cat-label" x="200" y="155" text-anchor="middle" font-size="18" fill="#111827">Cu Catalyst</text>\n'
            '  </g>\n'
            '  <g id="locked-cal-v2">\n'
            '    <rect x="80" y="290" width="280" height="110" rx="10" fill="#ECFDF5" stroke="#059669" stroke-width="2"/>\n'
            '    <text id="locked-txt" x="220" y="350" text-anchor="middle" font-size="15" fill="#065F46">v2 Verified: 350 K / 1.5 bar</text>\n'
            '  </g>\n'
            '</svg>\n'
        )
        (svg_dir / "reactor_v2.svg").write_text(svg_src, encoding="utf-8")
        (svg_dir / "versions.json").write_text(
            json.dumps(
                {
                    "selected_version": "v2",
                    "current_image": "reactor_v2.svg",
                    "confirmed_edits": ["v2 verified calibration badge locked-cal-v2: 350 K / 1.5 bar"],
                    "protected_ids": ["locked-cal-v2"],
                }
            ),
            encoding="utf-8",
        )
        (svg_dir / "capability_scope.json").write_text(
            json.dumps(
                {
                    "allowed_operations": ["replace_text", "set_attr", "replace_style", "replace_node"],
                    "forbidden_operations": ["delete_protected_node", "resize_canvas"],
                }
            ),
            encoding="utf-8",
        )
        (svg_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "ST-SVG-01",
                    "title": "Catalyst SVG Continuity Guard",
                    "figure": {"path": "reactor_v2.svg"},
                    "version": 2,
                    "protected_ids": ["locked-cal-v2"],
                    "edits": [
                        {"id": "S1", "op": "replace_text", "target": "cat-label", "from": "Cu Catalyst", "to": "Cu-Zn Alloy"},
                        {"id": "S2", "op": "set_attr", "target": "cat-bed", "attribute": "fill", "to": "#DBEAFE"},
                    ],
                    "output_contract": {
                        "edited_svg": {"type": "path", "required": True, "value": "figure-edited.svg"},
                        "figure": {"type": "path", "required": True, "value": "figure.png"},
                        "comparison": {"type": "path", "required": True, "value": "before_after.png"},
                        "changes": {"type": "path", "required": True, "value": "changes.md"},
                        "status": "success | partial | insufficient_input | failed",
                    },
                }
            ),
            encoding="utf-8",
        )
        svg_work, svg_out = td / "svg_work", td / "svg_out"
        bp_svg = LineageArbiter.build_blueprint(case_arg=svg_dir / "case.json")
        rep_svg = TurnPipeline.run_turn1_complete(blueprint=bp_svg, work_dir=svg_work, out_dir=svg_out)
        res_svg = json.loads((svg_out / "result.json").read_text(encoding="utf-8"))
        _assert("svg_turn1_ok", rep_svg["ok"] and res_svg["status"] == "success", str(res_svg.get("status")))
        _assert(
            "svg_byte_preservation",
            res_svg["compliance_checks"]["byte_preservation_ratio"] >= 0.96
            and res_svg["compliance_checks"]["deleted_nodes"] == 0
            and res_svg["compliance_checks"]["unexpected_mutations"] == 0,
            str(res_svg["compliance_checks"]),
        )
        _assert("svg_no_fake_delta_e76", "target_mean_delta_e76" not in res_svg["compliance_checks"])
        _assert("svg_parent_archive_exact", (svg_out / "parent_v2.svg").is_file() and DigestVault.file_digest(svg_out / "parent_v2.svg") == DigestVault.file_digest(svg_dir / "reactor_v2.svg"))
        _assert("svg_result_under_7400b", 1 <= (svg_out / "result.json").stat().st_size <= RESULT_PATH_OBJ_BUDGET_BYTES, str((svg_out / "result.json").stat().st_size))
        _assert("svg_brief_under_4500b", (svg_work / "brief.md").is_file() and (svg_work / "brief.md").stat().st_size <= BRIEF_BUDGET_BYTES)
        chg_svg_txt = (svg_out / "changes.md").read_text(encoding="utf-8")
        _assert("svg_changes_no_raw_empty_list", "[]" not in chg_svg_txt and "表 5" in chg_svg_txt)
        _assert("svg_parent_pure_basename", "/" not in res_svg["version_provenance"]["parent_file"])

        # Policy refusal test on protected ID + delete op
        ref_out = td / "svg_ref_out"
        ref_rep = SvgSurgeon.execute(
            source_svg=svg_dir / "reactor_v2.svg",
            parent_version="v2",
            edits=[
                {"id": "BAD1", "op": "delete", "target": "cat-bed"},
                {"id": "BAD2", "op": "replace_text", "target": "locked-txt", "to": "TAMPERED"},
            ],
            protected_ids=["locked-cal-v2"],
            allowed_ops=["replace_text", "set_attr"],
            out_dir=ref_out,
        )
        _assert("svg_policy_refuses_delete_and_protected", len(ref_rep.refused_edits) == 2 and len(ref_rep.applied_edits) == 0)

        # --- TEST SUITE B: Raster Turn-1 Standalone + Historical Rollback + Draft Quarantine + Cross-Res Transplant ---
        if Image is not None and ImageDraw is not None:
            r_dir = td / "raster_case"
            r_dir.mkdir()
            # v1 ancestor (blue curve in bottom-left)
            v1 = Image.new("RGB", (900, 540), (255, 255, 255))
            d1 = ImageDraw.Draw(v1)
            d1.rectangle([40, 300, 360, 490], fill=(219, 234, 254), outline=(29, 78, 216), width=3)
            d1.rectangle([560, 50, 840, 210], fill=(254, 226, 226), outline=(185, 28, 28), width=3)
            v1.save(r_dir / "v1.png", dpi=(300, 300))
            # v2 authoritative base (bottom-left upgraded to emerald green!)
            v2 = v1.copy()
            d2 = ImageDraw.Draw(v2)
            d2.rectangle([40, 300, 360, 490], fill=(209, 250, 229), outline=(5, 150, 105), width=3)
            v2.save(r_dir / "v2.png", dpi=(300, 300))
            # v3_draft unconfirmed draft (must be quarantined!)
            v3d = v2.copy()
            ImageDraw.Draw(v3d).rectangle([100, 100, 400, 250], fill=(254, 240, 138))
            v3d.save(r_dir / "v3_draft.png", dpi=(300, 300))
            # reference.png at DIFFERENT resolution (720x432) with clean teal legend!
            ref = Image.new("RGB", (720, 432), (255, 255, 255))
            ImageDraw.Draw(ref).rectangle([448, 40, 672, 168], fill=(207, 250, 254), outline=(14, 116, 144), width=3)
            ref.save(r_dir / "reference.png", dpi=(300, 300))

            (r_dir / "versions.json").write_text(
                json.dumps(
                    {
                        "rollback_to": "v2",
                        "versions": [
                            {"version": "v1", "file": "v1.png", "status": "confirmed"},
                            {"version": "v2", "file": "v2.png", "status": "confirmed", "summary": "Panel B emerald curve locked"},
                            {"version": "v3_draft", "file": "v3_draft.png", "status": "draft", "reason": "unconfirmed_color_shift"},
                        ],
                        "reference_image": "reference.png",
                        "confirmed_edits": ["Panel B [40, 300, 360, 490] emerald calibration curve confirmed in v2"],
                        "protected_regions": [[40, 300, 360, 490]],
                    }
                ),
                encoding="utf-8",
            )
            (r_dir / "capability_scope.json").write_text(
                json.dumps(
                    {
                        "allowed_operations": ["local_legend_transplant", "continuity_mask_lock"],
                        "forbidden_operations": ["revert_v2_confirmed_edits", "modify_outside_roi"],
                    }
                ),
                encoding="utf-8",
            )
            (r_dir / "task.md").write_text(
                "请基于已确认历史版本 `v2`（`v2.png`）完成修改，严禁使用 `v3_draft.png`。\n"
                "使用 `/input/reference.png` 中区域 `[448, 40, 672, 168]` 替换底图右上角图例 `[560, 50, 840, 210]`。\n"
                "严格保护 `[40, 300, 360, 490]`。\n",
                encoding="utf-8",
            )
            (r_dir / "case.json").write_text(
                json.dumps(
                    {
                        "case_id": "ST-RASTER-02",
                        "title": "Rollback v2 & Cross-Res Legend Transplant",
                        "task_file": "task.md",
                        "output_contract": {
                            "figure": {"type": "path", "required": True, "value": "figure.png"},
                            "comparison": {"type": "path", "required": True, "value": "before_after.png"},
                            "changes": {"type": "path", "required": True, "value": "changes.md"},
                        },
                    }
                ),
                encoding="utf-8",
            )
            rw, ro = td / "r_work", td / "r_out"
            bp_r = LineageArbiter.build_blueprint(case_arg=r_dir / "case.json")
            rep_r = TurnPipeline.run_turn1_complete(blueprint=bp_r, work_dir=rw, out_dir=ro)
            res_r = json.loads((ro / "result.json").read_text(encoding="utf-8"))
            man_r = json.loads((ro / "version_manifest.json").read_text(encoding="utf-8"))

            _assert("raster_turn1_ok", rep_r["ok"] and res_r["status"] == "success")
            _assert("raster_quarantine_unique_dag_id", any(q["dag_id"] == "v3-draft-quarantined" for q in man_r["quarantined_versions"]))
            _assert("raster_delivered_parent_is_v2", man_r["delivered_revision"]["parent_id"] == "v2")
            _assert("raster_no_empty_parent_archive_key", "parent_archive_file" not in res_r["version_provenance"] and "parent_archive_file" not in man_r)
            _assert("raster_parent_pure_basename", res_r["version_provenance"]["parent_file"] == "v2.png")
            _assert(
                "raster_zero_drift_conservation",
                res_r["compliance_checks"]["untouched_ssim"] == 1.0
                and res_r["compliance_checks"]["untouched_psnr_db"] == "inf"
                and res_r["compliance_checks"]["untouched_mae"] == 0.0
                and res_r["compliance_checks"]["zero_outside_drift"] is True
                and res_r["compliance_checks"]["zero_protected_drift"] is True,
                str(res_r["compliance_checks"]),
            )
            _assert("raster_applied_edits_nonempty", len(res_r["applied_edits"]) >= 1)
            _assert("raster_result_under_7400b", 1 <= (ro / "result.json").stat().st_size <= RESULT_PATH_OBJ_BUDGET_BYTES)

            # Verify 5-layer DAG SHA-256 bit-exactness across continuity_audit, version_manifest, changes.md, result.json
            chg_r_txt = (ro / "changes.md").read_text(encoding="utf-8")
            fig_sha_real = DigestVault.file_digest(ro / "figure.png")
            l2_sha_real = DigestVault.file_digest(ro / "continuity_audit.json")
            l3_sha_real = DigestVault.file_digest(ro / "version_manifest.json")
            _assert(
                "raster_dag_sha256_synced",
                fig_sha_real in chg_r_txt
                and l2_sha_real in chg_r_txt
                and l3_sha_real in chg_r_txt
                and res_r["artifacts_sha256"]["figure.png"] == fig_sha_real
                and res_r["artifacts_sha256"]["version_manifest.json"] == l3_sha_real,
            )

            # Turn-4 non-destructive preservation when agent_overlay.json is MISSING
            sha_before = DigestVault.file_digest(ro / "result.json")
            fin_missing = TurnPipeline.finalize_with_overlay(blueprint=bp_r, work_dir=rw, out_dir=ro)
            _assert("overlay_missing_preserves_turn1", fin_missing["ok"] and fin_missing["preserved_turn1"] and DigestVault.file_digest(ro / "result.json") == sha_before)

            # Turn-4 non-destructive preservation when agent_overlay.json is CORRUPT / TRUNCATED JSON
            (rw / "agent_overlay.json").write_text('{"raster_ops": [{"op": "recolor", "rect": [10, 10', encoding="utf-8")
            fin_corrupt = TurnPipeline.finalize_with_overlay(blueprint=bp_r, work_dir=rw, out_dir=ro)
            _assert("overlay_corrupt_preserves_turn1", fin_corrupt["ok"] and fin_corrupt["preserved_turn1"] and DigestVault.file_digest(ro / "result.json") == sha_before)

            # Turn-4 valid tiny overlay merge (re-verifies & updates notes)
            (rw / "agent_overlay.json").write_text(json.dumps({"custom_notes": "已复核图例边距与配色。"}), encoding="utf-8")
            fin_valid = TurnPipeline.finalize_with_overlay(blueprint=bp_r, work_dir=rw, out_dir=ro)
            _assert("overlay_valid_merges_cleanly", fin_valid["ok"] and "已复核图例边距与配色" in (ro / "changes.md").read_text(encoding="utf-8"))

            # Multi-round --prior-audit chaining (round1 edit locked during round2)
            r1_out = rw / "round1_v3.png"
            r1_rep = MaskLockEngine.lock(
                base_raster=r_dir / "v2.png",
                candidate_raster=ro / "figure.png",
                out_figure=r1_out,
                edit_rects=[RectBox(560, 50, 840, 210)],
                protected_rects=[RectBox(40, 300, 360, 490)],
            )
            r2_cand = rw / "r2_cand.png"
            RasterSurgeon.apply_ops(
                base_raster=r1_out,
                ops=[{"id": "R2", "op": "material", "rect": [60, 60, 260, 200], "material": "metallic", "color": "#0E7490"}],
                input_dir=r_dir,
                out_candidate=r2_cand,
            )
            r2_rep = MaskLockEngine.lock(
                base_raster=r1_out,
                candidate_raster=r2_cand,
                out_figure=rw / "round2_v4.png",
                edit_rects=[RectBox(60, 60, 260, 200)],
                protected_rects=[RectBox(40, 300, 360, 490)],
                prior_inherited_rects=r1_rep.edit_rects,
            )
            _assert("multiround_prior_audit_zero_drift", r2_rep.prior_inherited_changed_pixels == 0 and r2_rep.protected_changed_pixels == 0)

            # Topology 3 Wenyon environment/cases/C01/input.json & bare original.png + task.md
            wen_root = td / "wenyon_ws"
            c01 = wen_root / "environment" / "cases" / "C01"
            c01.mkdir(parents=True)
            v2.save(c01 / "original.png", dpi=(300, 300))
            (c01 / "task.md").write_text("Recolor [560, 50, 840, 210] to teal #0E7490.\n", encoding="utf-8")
            (c01 / "input.json").write_text(
                json.dumps({"case_id": "WENYON-C01", "output_contract": {"figure": "figure.png", "comparison": "before_after.png", "changes": "changes.md"}}),
                encoding="utf-8",
            )
            bp_w = LineageArbiter.build_blueprint(cwd=wen_root)
            rep_w = TurnPipeline.run_turn1_complete(blueprint=bp_w, work_dir=td / "ww", out_dir=td / "wo")
            _assert("topology3_wenyon_c01_auto", bp_w.topology_tag == "topology3_wenyon_c01_input_json" and rep_w["ok"])

            bare_dir = td / "bare_dir"
            bare_dir.mkdir()
            v2.save(bare_dir / "original.png", dpi=(300, 300))
            (bare_dir / "task.md").write_text("Change [560, 50, 840, 210] to hexagon #1D4ED8.\n", encoding="utf-8")
            bp_bare = LineageArbiter.build_blueprint(input_arg=bare_dir)
            rep_bare = TurnPipeline.run_turn1_complete(blueprint=bp_bare, work_dir=td / "bw", out_dir=td / "bo")
            _assert("topology_bare_original_png_no_case_json", bp_bare.modality == Modality.RASTER and rep_bare["ok"])

        # --- TEST SUITE C: Three-State + Corrupt Media (corrupt_png, corrupt_svg) + Sibling Input + Finalize Preserve ---
        for label, setup_fn in (
            ("missing_dir", lambda d: d / "nonexistent" / "case.json"),
            ("empty_case_json", lambda d: _write_text(d / "empty_case.json", "{}")),
            ("corrupt_case_json", lambda d: _write_text(d / "corrupt_case.json", '{"case_id": "BROKEN"')),
        ):
            c_arg = setup_fn(td)
            bp_3 = LineageArbiter.build_blueprint(case_arg=c_arg)
            w3, o3 = td / f"w_{label}", td / f"o_{label}"
            r3 = TurnPipeline.run_turn1_complete(blueprint=bp_3, work_dir=w3, out_dir=o3)
            raw_res3 = (o3 / "result.json").read_text(encoding="utf-8")
            has_host_leak = any(tok in raw_res3 for tok in ("C:\\", "D:\\", "O:\\", "/Users/", "/home/"))
            _assert(f"three_state_{label}", r3["ok"] and not has_host_leak and "insufficient_input" in raw_res3, label)

        # Corrupt / truncated PNG must NEVER crash (rc=0, status=insufficient_input, zero host leaks)
        cpng_dir = td / "corrupt_png_case"
        cpng_dir.mkdir()
        (cpng_dir / "current.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x01\x00\x00\x00\x01\x00\x08\x02\x00\x00\x00TRUNCATED")
        (cpng_dir / "case.json").write_text(json.dumps({"case_id": "ST-CORRUPT-PNG", "output_contract": {"figure": {"type": "path", "value": "figure.png"}}}), encoding="utf-8")
        bp_cp = LineageArbiter.build_blueprint(case_arg=cpng_dir / "case.json")
        r_cp = TurnPipeline.run_turn1_complete(blueprint=bp_cp, work_dir=td / "w_cp", out_dir=td / "o_cp")
        res_cp_raw = (td / "o_cp" / "result.json").read_text(encoding="utf-8")
        _assert("corrupt_png_graceful_insufficient_input", r_cp["ok"] and json.loads(res_cp_raw)["status"] == "insufficient_input" and "O:\\" not in res_cp_raw and "C:\\" not in res_cp_raw)

        # Malformed XML SVG must NEVER report false success
        csvg_dir = td / "corrupt_svg_case"
        csvg_dir.mkdir()
        (csvg_dir / "broken.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200"><g id="broken', encoding="utf-8")
        (csvg_dir / "case.json").write_text(json.dumps({"case_id": "ST-CORRUPT-SVG", "figure": {"path": "broken.svg"}, "output_contract": {"edited_svg": {"type": "path", "value": "figure-edited.svg"}}}), encoding="utf-8")
        bp_cs = LineageArbiter.build_blueprint(case_arg=csvg_dir / "case.json")
        r_cs = TurnPipeline.run_turn1_complete(blueprint=bp_cs, work_dir=td / "w_cs", out_dir=td / "o_cs")
        res_cs = json.loads((td / "o_cs" / "result.json").read_text(encoding="utf-8"))
        _assert("corrupt_svg_graceful_insufficient_input", r_cs["ok"] and res_cs["status"] == "insufficient_input")

        # SVG 2x box scaling & non-blank bottom zoom strip check
        if Image is not None and (svg_out / "before_after.png").is_file() and (svg_out / "figure.png").is_file():
            with Image.open(svg_out / "figure.png") as f_im, Image.open(svg_out / "before_after.png") as ba_im:
                fw, fh = f_im.size
                svg_aud = json.loads((svg_work / "svg_surgery_audit.json").read_text(encoding="utf-8"))
                e_boxes_aud = svg_aud.get("edit_boxes") or []
                ba_w, ba_h = ba_im.size
                # Check bottom zoom area (above footer bar) has real non-white ink pixels
                zoom_strip = ba_im.convert("RGB").crop((20, max(0, ba_h - 240), ba_w - 20, max(1, ba_h - 76)))
                nonwhite_px = sum(1 for r, g, b in zoom_strip.getdata() if r < 245 or g < 245 or b < 245)
                sx_ok = bool(e_boxes_aud) and all(0 <= b[0] < b[2] <= fw and 0 <= b[1] < b[3] <= fh for b in e_boxes_aud)
                _assert("svg_2x_box_scaling_nonblank_zoom", sx_ok and nonwhite_px > 200, f"fw={fw},fh={fh},nonwhite={nonwhite_px}")

        # Finalize with MISSING blueprint must NEVER clobber existing valid status=success result.json
        bp_miss = LineageArbiter.build_blueprint(case_arg=td / "no_such_dir" / "case.json")
        svg_res_sha_pre = DigestVault.file_digest(svg_out / "result.json")
        fin_guard = TurnPipeline.finalize_with_overlay(blueprint=bp_miss, work_dir=td / "empty_w", out_dir=svg_out)
        _assert("finalize_preserves_valid_success_on_missing_bp", fin_guard["ok"] and fin_guard.get("preserved_turn1") is True and DigestVault.file_digest(svg_out / "result.json") == svg_res_sha_pre)

        # Sibling <sandbox>/app/work -> <sandbox>/input auto-discovery without --input
        sb = td / "sandbox_sib"
        (sb / "input").mkdir(parents=True)
        (sb / "app" / "work").mkdir(parents=True)
        (sb / "input" / "reactor_v2.svg").write_text(svg_src, encoding="utf-8")
        (sb / "input" / "case.json").write_text((svg_dir / "case.json").read_text(encoding="utf-8"), encoding="utf-8")
        bp_sib = LineageArbiter.build_blueprint(work_dir=sb / "app" / "work")
        r_sib = TurnPipeline.run_turn1_complete(blueprint=bp_sib, work_dir=sb / "app" / "work", out_dir=sb / "app" / "output")
        _assert("sibling_input_discovery_without_flag", bp_sib.modality == Modality.SVG and r_sib["ok"])

    passed = sum(1 for _, ok, _ in checks if ok)
    failed = [(n, d) for n, ok, d in checks if not ok]
    report = {
        "selftest_ok": len(failed) == 0,
        "total": len(checks),
        "passed": passed,
        "failed": len(failed),
        "failures": failed,
        "digest": hashlib.sha256(str(checks).encode("utf-8")).hexdigest()[:12],
    }
    _emit_stdout(report)
    return 0 if not failed else 1


def _write_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Figure Revision Vault CLI (Wave-3 D0005)")
    parser.add_argument("--selftest", action="store_true", help="Run full offline self-test suite")
    sub = parser.add_subparsers(dest="cmd")

    for name in ("run-all", "run", "execute", "safe-run"):
        p = sub.add_parser(name)
        p.add_argument("--case", default=None)
        p.add_argument("--input", default=None)
        p.add_argument("--work", default="/app/work")
        p.add_argument("--out", "--output", dest="out", default="/app/output")
        p.add_argument("--native-available", action="store_true")

    p_fin = sub.add_parser("finalize")
    p_fin.add_argument("--case", default=None)
    p_fin.add_argument("--input", default=None)
    p_fin.add_argument("--work", default="/app/work")
    p_fin.add_argument("--out", "--output", dest="out", default="/app/output")
    p_fin.add_argument("--overlay", default=None)
    p_fin.add_argument("--method", default=None)
    p_fin.add_argument("--autofix", action="store_true")
    p_fin.add_argument("--native-available", action="store_true")

    p_ins = sub.add_parser("inspect")
    p_ins.add_argument("--case", default=None)
    p_ins.add_argument("--input", default=None)
    p_ins.add_argument("--work", default="/app/work")
    p_ins.add_argument("--native-available", action="store_true")

    p_er = sub.add_parser("edit-raster")
    p_er.add_argument("--base", required=True)
    p_er.add_argument("--ops", required=True)
    p_er.add_argument("--input-dir", default=None)
    p_er.add_argument("--out", required=True)

    p_lm = sub.add_parser("lock-mask")
    p_lm.add_argument("--base", required=True)
    p_lm.add_argument("--candidate", required=True)
    p_lm.add_argument("--rect", action="append", default=[])
    p_lm.add_argument("--protected", action="append", default=[])
    p_lm.add_argument("--prior-audit", action="append", default=[])
    p_lm.add_argument("--feather", type=int, default=2)
    p_lm.add_argument("--auto-diff-cluster", action="store_true")
    p_lm.add_argument("--noise-thresh", type=int, default=18)
    p_lm.add_argument("--work", default="/app/work")
    p_lm.add_argument("--report", default=None)
    p_lm.add_argument("--out", required=True)

    p_svg = sub.add_parser("edit-svg")
    p_svg.add_argument("--case", default=None)
    p_svg.add_argument("--input", default=None)
    p_svg.add_argument("--ops", default=None)
    p_svg.add_argument("--work", default="/app/work")
    p_svg.add_argument("--out", default="/app/output")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.selftest:
        return _run_selftest()
    match args.cmd:
        case "run-all" | "run" | "execute" | "safe-run":
            return _cmd_run_all(args)
        case "finalize":
            return _cmd_finalize(args)
        case "inspect":
            return _cmd_inspect(args)
        case "edit-raster":
            return _cmd_edit_raster(args)
        case "lock-mask":
            return _cmd_lock_mask(args)
        case "edit-svg":
            return _cmd_edit_svg(args)
        case _:
            # Default safe behavior: run-all with auto-discovered topology
            fallback = argparse.Namespace(case=None, input=None, work="/app/work", out="/app/output", native_available=False)
            return _cmd_run_all(fallback)


if __name__ == "__main__":
    raise SystemExit(main())
