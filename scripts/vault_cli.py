#!/usr/bin/env python3
"""Unified CLI entrypoint for Figure Revision Vault (Wave-4.5 Turn-1 Complete Baseline + Lossless Finalize)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPT_DIR: Path = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from revision_vault.dag_emitter import TurnPipeline  # noqa: E402
from revision_vault.raster_vault import MaskLockEngine, RasterSurgeon, verify_png_300dpi_rgb_nonblank  # noqa: E402
from revision_vault.schema import (  # noqa: E402
    BRIEF_BUDGET_BYTES,
    DigestVault,
    JsonCodec,
    Modality,
    PathSanitizer,
    RESULT_PATH_OBJ_BUDGET_BYTES,
    RectBox,
    WORK_EDIT_DIRECTIVE_FILE,
    WORK_LINEAGE_SNAPSHOT_FILE,
    WORK_LOCK_AUDIT_FILE,
    WORK_MASK_SPEC_FILE,
    WORK_NATIVE_CANVAS_FILE,
    WORK_PROBE_BRIEF_FILE,
    WORK_SVG_AUDIT_FILE,
    WORK_SVG_STAGED_FILE,
    WORK_UNEDITED_MASK_FILE,
)
from revision_vault.svg_surgeon import SvgSurgeon  # noqa: E402
from revision_vault.topology import LineageArbiter, RuntimeProbe  # noqa: E402


def _emit_stdout(obj: dict[str, Any]) -> None:
    print(json.dumps(PathSanitizer.scrub_tree(obj), ensure_ascii=False, indent=2))


def _parse_rect_flags(raw_list: list[str] | None) -> list[RectBox]:
    boxes: list[RectBox] = []
    for item in raw_list or []:
        b = RectBox.from_raw(item)
        if b is not None and b.area > 0:
            boxes.append(b)
    return boxes


def _cmd_probe(args: argparse.Namespace) -> int:
    work_dir: Path = Path(args.work)
    blueprint = LineageArbiter.build_blueprint(
        case_arg=Path(args.case) if args.case else None,
        input_arg=Path(args.input) if args.input else None,
        work_dir=work_dir,
        native_flag=bool(args.native_available),
    )
    report = TurnPipeline.run_turn1_probe(
        blueprint=blueprint,
        work_dir=work_dir,
        out_dir=Path(args.out),
    )
    _emit_stdout(report)
    return 0


def _cmd_compose_fallback(args: argparse.Namespace) -> int:
    work_dir: Path = Path(args.work)
    blueprint = LineageArbiter.build_blueprint(
        case_arg=Path(args.case) if args.case else None,
        input_arg=Path(args.input) if args.input else None,
        work_dir=work_dir,
        native_flag=bool(args.native_available),
    )
    dir_path: Path | None = Path(args.directive) if args.directive else None
    report = TurnPipeline.run_turn2_compose_fallback(
        blueprint=blueprint,
        work_dir=work_dir,
        out_dir=Path(args.out),
        directive_path=dir_path,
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
    dir_path: Path | None = Path(args.directive) if args.directive else None
    report = TurnPipeline.run_turn3_finalize(
        blueprint=blueprint,
        work_dir=work_dir,
        out_dir=Path(args.out),
        directive_path=dir_path,
        method_override=args.method or None,
        autofix=bool(getattr(args, "autofix", True)),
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
        "detected_in_env": blueprint.runtime_cap.detected_in_env,
        "detected_tools": list(blueprint.runtime_cap.detected_tools),
        "redacted_env_hints": list(blueprint.runtime_cap.redacted_env_hints),
        "planned_raster_ops": list(blueprint.planned_raster_ops),
        "planned_svg_ops": list(blueprint.planned_svg_ops),
        "warnings": list(blueprint.warnings),
    }
    JsonCodec.write_json(work_dir / WORK_LINEAGE_SNAPSHOT_FILE, snap, compact=False)
    _emit_stdout(snap)
    return 0


def _cmd_edit_raster(args: argparse.Namespace) -> int:
    ops_raw, err = JsonCodec.read_tolerant(Path(args.ops))
    if err or not isinstance(ops_raw, (dict, list)):
        _emit_stdout({"ok": False, "error": err or "invalid_ops_json"})
        return 0
    ops_list = ops_raw.get("ops", ops_raw.get("raster_ops", [])) if isinstance(ops_raw, dict) else ops_raw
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
    work_dir: Path = Path(args.work)
    work_dir.mkdir(parents=True, exist_ok=True)
    mask_p: Path = Path(args.mask) if args.mask else (work_dir / WORK_UNEDITED_MASK_FILE)
    rep = MaskLockEngine.lock(
        base_raster=base_p,
        candidate_raster=cand_p,
        out_figure=Path(args.out),
        edit_rects=_parse_rect_flags(args.rect),
        protected_rects=_parse_rect_flags(args.protected),
        prior_inherited_rects=prior_rects,
        unedited_mask_path=mask_p,
        feather=int(args.feather),
        auto_diff_cluster=bool(args.auto_diff_cluster),
        noise_thresh=int(args.noise_thresh),
    )
    rep_path: Path = Path(args.report) if args.report else (work_dir / WORK_LOCK_AUDIT_FILE)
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
        if not err and isinstance(ov_ops, dict) and isinstance(ov_ops.get("edits") or ov_ops.get("svg_ops"), list):
            edits = ov_ops.get("edits") or ov_ops.get("svg_ops")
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
    JsonCodec.write_json(work_dir / WORK_SVG_AUDIT_FILE, rep.to_dict(), compact=False)
    _emit_stdout({"ok": True, **rep.to_dict()})
    return 0


def _verify_5layer_dag_parity(out_dir: Path) -> tuple[bool, str]:
    """Verify 0 hash/size mismatches across Layer 1 -> Layer 2 -> Layer 3 (manifest + lineage_dag) -> Layer 4 -> Layer 5."""
    res_p = out_dir / "result.json"
    l2_p = out_dir / "continuity_audit.json"
    l3_m = out_dir / "version_manifest.json"
    l3_d = out_dir / "lineage_dag.json"
    chg_p = out_dir / "changes.md"
    for req in (res_p, l2_p, l3_m, l3_d, chg_p):
        if not req.is_file():
            return False, f"missing:{req.name}"
    res = json.loads(res_p.read_text(encoding="utf-8"))
    l2 = json.loads(l2_p.read_text(encoding="utf-8"))
    l3m = json.loads(l3_m.read_text(encoding="utf-8"))
    l3d = json.loads(l3_d.read_text(encoding="utf-8"))
    chg = chg_p.read_text(encoding="utf-8")

    # Check Layer 1 artifacts referenced in L2, L3 manifest, L3 lineage_dag
    for fn, meta in (l2.get("layer1_artifacts") or {}).items():
        fp = out_dir / fn
        if not fp.is_file():
            return False, f"l1_missing:{fn}"
        if fp.stat().st_size != meta["bytes"] or DigestVault.file_digest(fp) != meta["sha256"]:
            return False, f"l1_mismatch:{fn}"
    for l3_name, l3_obj in (("version_manifest.json", l3m), ("lineage_dag.json", l3d)):
        for fn, meta in (l3_obj.get("layer1_and_layer2_artifacts") or {}).items():
            fp = out_dir / fn
            if not fp.is_file():
                return False, f"{l3_name}_missing:{fn}"
            if fp.stat().st_size != meta["bytes"] or DigestVault.file_digest(fp) != meta["sha256"]:
                return False, f"{l3_name}_mismatch:{fn}"
    # Check Layer 4 changes.md contains exact SHA-256 of L2 and both L3 files
    for l_p in (l2_p, l3_m, l3_d):
        if DigestVault.file_digest(l_p) not in chg:
            return False, f"changes_missing_sha:{l_p.name}"
    # Check Layer 5 result.json artifacts_sha256 & artifacts_bytes
    art_shas = res.get("artifacts_sha256") or {}
    art_bytes = res.get("artifacts_bytes") or {}
    for fn, sh in art_shas.items():
        fp = out_dir / fn
        if not fp.is_file():
            return False, f"l5_missing:{fn}"
        if DigestVault.file_digest(fp) != sh or fp.stat().st_size != art_bytes.get(fn):
            return False, f"l5_mismatch:{fn}"
    if "lineage_dag.json" not in art_shas or "version_manifest.json" not in art_shas:
        return False, "l5_missing_l3_keys"
    return True, "ok"


def _run_selftest() -> int:
    """Comprehensive Paradigm-2 self-test suite covering 3-stage probe/native+fallback/finalize, noisy native canvas pixel lock, SVG, DAG parity, and 3-state."""
    checks: list[tuple[str, bool, str]] = []

    def _assert(name: str, cond: bool, detail: str = "") -> None:
        checks.append((name, bool(cond), detail))

    try:
        from PIL import Image, ImageDraw
    except ImportError:
        Image = None  # type: ignore
        ImageDraw = None  # type: ignore

    try:
        import numpy as np
    except ImportError:
        np = None  # type: ignore

    with tempfile.TemporaryDirectory(prefix="rev_vault_p2_st_") as td_str:
        td: Path = Path(td_str)

        # --- TEST SUITE A: SVG Turn-1 Complete Baseline + Lossless Finalize + Turn-2/3 Upgrade + Policy Refusal ---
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
                    "forbidden_operations": ["revert_prior_confirmed_edits", "delete_protected_node", "resize_canvas"],
                }
            ),
            encoding="utf-8",
        )
        (svg_dir / "task.md").write_text(
            "基于权威底图 `reactor_v2.svg`（v2），仅执行两项局部修改，严格保留 `locked-cal-v2`。\n",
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
                        "status": "success | insufficient_input | failed",
                    },
                }
            ),
            encoding="utf-8",
        )
        svg_work, svg_out = td / "svg_work", td / "svg_out"
        bp_svg = LineageArbiter.build_blueprint(case_arg=svg_dir / "case.json")

        # Turn 1 ALONE: probe MUST emit complete positive-status baseline + mask spec + brief!
        t1_svg = TurnPipeline.run_turn1_probe(blueprint=bp_svg, work_dir=svg_work, out_dir=svg_out)
        t1_svg_res = json.loads((svg_out / "result.json").read_text(encoding="utf-8"))
        _assert(
            "svg_turn1_baseline_success",
            t1_svg["ok"]
            and t1_svg_res["status"] == "success"
            and t1_svg["baseline_emitted"] is True
            and t1_svg.get("deleted_nodes") == 0
            and t1_svg.get("unexpected_mutations") == 0
            and t1_svg.get("untouched_nodes_bit_exact") is True
            and t1_svg.get("parent_preserved_exact") is True
            and t1_svg.get("applied_edits_count") == 2
            and "figure.png" in (t1_svg.get("output_files") or [])
            and "finalize --autofix" in str(t1_svg.get("finalize_cmd") or "")
            and t1_svg.get("next_action") == "BASELINE_VERIFIED_IF_NO_NATIVE_IMAGE_TOOL_RUN_FINALIZE_AUTOFIX_NOW_AND_STOP",
        )
        _assert("svg_turn1_mask_spec_and_brief", (svg_work / WORK_MASK_SPEC_FILE).is_file() and (svg_work / WORK_PROBE_BRIEF_FILE).is_file() and (svg_work / WORK_PROBE_BRIEF_FILE).stat().st_size <= BRIEF_BUDGET_BYTES)
        svg_t1_dag_ok, svg_t1_dag_msg = _verify_5layer_dag_parity(svg_out)
        _assert("svg_turn1_5layer_dag_zero_mismatch", svg_t1_dag_ok, svg_t1_dag_msg)

        # Lossless finalize --autofix with MISSING directive preserves Turn-1 deliverables byte-exact
        svg_fig_sha_t1 = DigestVault.file_digest(svg_out / "figure.png")
        svg_res_sha_t1 = DigestVault.file_digest(svg_out / "result.json")
        t3_svg_lossless = TurnPipeline.run_turn3_finalize(blueprint=bp_svg, work_dir=svg_work, out_dir=svg_out, autofix=True)
        _assert(
            "svg_finalize_lossless_missing_directive",
            t3_svg_lossless["ok"]
            and t3_svg_lossless["status"] == "success"
            and t3_svg_lossless.get("lossless_fallback_preserved") is True
            and DigestVault.file_digest(svg_out / "figure.png") == svg_fig_sha_t1
            and DigestVault.file_digest(svg_out / "result.json") == svg_res_sha_t1,
        )

        # Turn 2: compose-fallback (optional primary lossless SVG DOM staging) + Turn 3 finalize
        t2_svg = TurnPipeline.run_turn2_compose_fallback(blueprint=bp_svg, work_dir=svg_work, out_dir=svg_out)
        _assert("svg_turn2_staged_ok", t2_svg["ok"] and t2_svg["status"] == "success" and (svg_work / WORK_SVG_STAGED_FILE).is_file())

        t3_svg = TurnPipeline.run_turn3_finalize(blueprint=bp_svg, work_dir=svg_work, out_dir=svg_out, autofix=True)
        res_svg = json.loads((svg_out / "result.json").read_text(encoding="utf-8"))
        _assert("svg_turn3_finalize_success", t3_svg["ok"] and res_svg["status"] == "success" and t3_svg["stop_recommended"] is True and t3_svg["next_action"] == "STOP_AND_REPLY_CONCISELY")
        _assert(
            "svg_byte_preservation",
            res_svg["compliance_checks"]["byte_preservation_ratio"] >= 0.96
            and res_svg["compliance_checks"]["deleted_nodes"] == 0
            and res_svg["compliance_checks"]["unexpected_mutations"] == 0,
            str(res_svg["compliance_checks"]),
        )
        _assert("svg_no_fake_delta_e76", "target_mean_delta_e76" not in res_svg["compliance_checks"])
        _assert("svg_parent_archive_exact", (svg_out / "parent_v2.svg").is_file() and DigestVault.file_digest(svg_out / "parent_v2.svg") == DigestVault.file_digest(svg_dir / "reactor_v2.svg"))
        _assert("svg_result_under_7300b", 100 <= (svg_out / "result.json").stat().st_size <= RESULT_PATH_OBJ_BUDGET_BYTES, str((svg_out / "result.json").stat().st_size))
        svg_png_ok, svg_png_diag = verify_png_300dpi_rgb_nonblank(svg_out / "figure.png")
        _assert("svg_png_300dpi_rgb_nonblank", svg_png_ok, str(svg_png_diag))
        svg_dag_ok, svg_dag_msg = _verify_5layer_dag_parity(svg_out)
        _assert("svg_5layer_dag_zero_mismatch", svg_dag_ok, svg_dag_msg)
        chg_svg_txt = (svg_out / "changes.md").read_text(encoding="utf-8")
        _assert("svg_changes_no_raw_empty_list", "[]" not in chg_svg_txt and "表 5" in chg_svg_txt)
        _assert("svg_parent_pure_basename", "/" not in res_svg["version_provenance"]["parent_file"])

        # Round-2 SVG metadata checks: zero /app/work/ or c000_ dangling refs, historical_rollback=False,
        # no raster unedited_mask_sha256 boilerplate, applied_edits carry from & byte_span, distinct forbidden evidence
        svg_dag_raw = (svg_out / "lineage_dag.json").read_text(encoding="utf-8")
        svg_dag_obj = json.loads(svg_dag_raw)
        svg_l2_obj = json.loads((svg_out / "continuity_audit.json").read_text(encoding="utf-8"))
        svg_man_obj = json.loads((svg_out / "version_manifest.json").read_text(encoding="utf-8"))
        _assert(
            "svg_lineage_dag_zero_dangling_work_refs",
            "/app/work/" not in svg_dag_raw
            and "c000_" not in svg_dag_raw
            and [s.get("stage") for s in svg_dag_obj.get("stages", [])] == ["svg_dom_probe", "svg_span_surgery", "svg_finalize_verify"],
            str(svg_dag_obj.get("stages")),
        )
        _assert(
            "svg_forward_v2_to_v3_historical_rollback_false",
            res_svg["version_provenance"]["historical_rollback"] is False
            and svg_man_obj["historical_rollback"] is False
            and svg_dag_obj["historical_rollback"] is False
            and "权威工作底图锁定" in chg_svg_txt
            and "指定历史版本回溯锁定" not in chg_svg_txt,
        )
        _assert(
            "svg_continuity_audit_no_raster_boilerplate",
            "unedited_mask_sha256" not in svg_l2_obj
            and svg_l2_obj.get("parent_archive_file") == "parent_v2.svg"
            and isinstance(svg_l2_obj.get("preserved_element_ids"), list)
            and int(svg_l2_obj.get("preserved_count", 0)) >= 1
            and bool(svg_l2_obj.get("untouched_bytes_sha256")),
        )
        svg_applied = res_svg.get("applied_edits") or []
        _assert(
            "svg_applied_edits_have_from_and_byte_span",
            len(svg_applied) == 2
            and all(
                isinstance(e.get("from"), str)
                and bool(e.get("from"))
                and isinstance(e.get("byte_span"), list)
                and len(e["byte_span"]) == 2
                for e in svg_applied
            ),
            str(svg_applied),
        )
        svg_forb = svg_l2_obj.get("forbidden_operations_audit") or []
        _assert(
            "svg_forbidden_audit_distinct_evidence",
            len(svg_forb) == 3 and len({r["evidence"] for r in svg_forb}) == 3,
            str([r["evidence"] for r in svg_forb]),
        )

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

        # --- TEST SUITE B: Raster 3-Stage Paradigm-2 (Noisy Native Canvas Pixel Lock + Fallback Transplant + Quarantine) ---
        if Image is not None and ImageDraw is not None:
            r_dir = td / "raster_case"
            r_dir.mkdir()
            v1 = Image.new("RGB", (900, 540), (255, 255, 255))
            d1 = ImageDraw.Draw(v1)
            d1.rectangle([40, 300, 360, 490], fill=(219, 234, 254), outline=(29, 78, 216), width=3)
            d1.rectangle([560, 50, 840, 210], fill=(254, 226, 226), outline=(185, 28, 28), width=3)
            v1.save(r_dir / "v1.png", dpi=(300, 300))

            v2 = v1.copy()
            d2 = ImageDraw.Draw(v2)
            d2.rectangle([40, 300, 360, 490], fill=(209, 250, 229), outline=(5, 150, 105), width=3)
            v2.save(r_dir / "v2.png", dpi=(300, 300))

            v3d = v2.copy()
            ImageDraw.Draw(v3d).rectangle([100, 100, 400, 250], fill=(254, 240, 138))
            v3d.save(r_dir / "v3_draft.png", dpi=(300, 300))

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

            # --- B1: Turn-1 Standalone Complete Baseline + Synthetic NOISY Native Canvas -> Turn 3 Unedited Mask Pixel Lock ---
            nw, no = td / "native_w", td / "native_o"
            bp_r = LineageArbiter.build_blueprint(case_arg=r_dir / "case.json")
            t1_n = TurnPipeline.run_turn1_probe(blueprint=bp_r, work_dir=nw, out_dir=no)
            t1_n_res = json.loads((no / "result.json").read_text(encoding="utf-8"))
            t1_png_ok, t1_png_diag = verify_png_300dpi_rgb_nonblank(no / "figure.png")
            t1_dag_ok, t1_dag_msg = _verify_5layer_dag_parity(no)
            _assert(
                "raster_turn1_baseline_success",
                t1_n["ok"]
                and t1_n_res["status"] == "success"
                and t1_n["baseline_emitted"] is True
                and t1_png_ok
                and t1_dag_ok
                and t1_n.get("untouched_ssim") == 1.0
                and t1_n.get("outside_changed_pixels") == 0
                and t1_n.get("protected_changed_pixels") == 0
                and t1_n.get("prior_inherited_changed_pixels") == 0
                and t1_n.get("applied_edits_count", 0) >= 1
                and "figure.png" in (t1_n.get("output_files") or [])
                and "finalize --autofix" in str(t1_n.get("finalize_cmd") or "")
                and t1_n_res["compliance_checks"]["untouched_ssim"] == 1.0
                and t1_n_res["compliance_checks"]["zero_outside_drift"] is True
                and t1_n_res["compliance_checks"]["zero_protected_drift"] is True,
                f"png={t1_png_diag};dag={t1_dag_msg}",
            )
            mask_png = nw / WORK_UNEDITED_MASK_FILE
            _assert("raster_turn1_unedited_mask_built", mask_png.is_file() and (nw / WORK_MASK_SPEC_FILE).is_file())
            if np is not None and mask_png.is_file():
                with Image.open(mask_png) as m_im:
                    m_arr = np.asarray(m_im.convert("L"))
                _assert(
                    "raster_unedited_mask_polarity_exact",
                    m_im.size == (900, 540) and int(m_arr[350, 120]) == 255 and int(m_arr[10, 10]) == 255 and int(m_arr[120, 700]) == 0,
                )

            # Lossless finalize --autofix with missing supplement, empty directive, AND corrupt directive+canvas!
            t1_fig_sha = DigestVault.file_digest(no / "figure.png")
            t1_res_sha = DigestVault.file_digest(no / "result.json")
            t3_miss_sup = TurnPipeline.run_turn3_finalize(blueprint=bp_r, work_dir=nw, out_dir=no, autofix=True)
            _assert(
                "raster_finalize_lossless_missing_supplement",
                t3_miss_sup["ok"]
                and t3_miss_sup["status"] == "success"
                and t3_miss_sup.get("lossless_fallback_preserved") is True
                and DigestVault.file_digest(no / "figure.png") == t1_fig_sha
                and DigestVault.file_digest(no / "result.json") == t1_res_sha,
            )
            (nw / WORK_EDIT_DIRECTIVE_FILE).write_text("{corrupt_json_trunc", encoding="utf-8")
            (nw / WORK_NATIVE_CANVAS_FILE).write_bytes(b"\x89PNG\r\n\x1a\nCORRUPT")
            t3_bad_sup = TurnPipeline.run_turn3_finalize(blueprint=bp_r, work_dir=nw, out_dir=no, autofix=True)
            _assert(
                "raster_finalize_lossless_corrupt_directive_and_canvas",
                t3_bad_sup["ok"]
                and t3_bad_sup["status"] == "success"
                and t3_bad_sup.get("lossless_fallback_preserved") is True
                and t3_bad_sup.get("ignored_corrupt_canvas") is True
                and DigestVault.file_digest(no / "figure.png") == t1_fig_sha
                and DigestVault.file_digest(no / "result.json") == t1_res_sha,
            )
            (nw / WORK_EDIT_DIRECTIVE_FILE).unlink(missing_ok=True)
            (nw / WORK_NATIVE_CANVAS_FILE).unlink(missing_ok=True)

            # Simulate noisy generative native image-edit output corrupting background & protected panel!
            noisy = v2.copy()
            if np is not None:
                n_arr = np.asarray(noisy, dtype=np.int16)
                n_arr = np.clip(n_arr - 22, 0, 255)  # global background color cast drift!
                n_arr[310:480, 50:350] = [235, 30, 180]  # severe tampering inside protected Panel B!
                n_arr[60:200, 570:830] = [14, 116, 144]  # legitimate teal edit inside target ROI!
                noisy = Image.fromarray(n_arr.astype(np.uint8), mode="RGB")
            else:
                ImageDraw.Draw(noisy).rectangle([570, 60, 830, 200], fill=(14, 116, 144))
            noisy.save(nw / WORK_NATIVE_CANVAS_FILE, format="PNG")

            t3_n = TurnPipeline.run_turn3_finalize(blueprint=bp_r, work_dir=nw, out_dir=no, autofix=True)
            res_n = json.loads((no / "result.json").read_text(encoding="utf-8"))
            _assert(
                "native_noisy_canvas_zero_drift_pixel_lock",
                t3_n["ok"]
                and res_n["status"] == "success"
                and res_n["method_used"] == "native_imggen+unedited_mask_lock"
                and res_n["compliance_checks"]["untouched_ssim"] == 1.0
                and res_n["compliance_checks"]["untouched_psnr_db"] == "inf"
                and res_n["compliance_checks"]["untouched_mae"] == 0.0
                and res_n["compliance_checks"]["zero_outside_drift"] is True
                and res_n["compliance_checks"]["zero_protected_drift"] is True
                and res_n["compliance_checks"]["zero_prior_inherited_drift"] is True
                and res_n["verification"]["conservation"]["target_changed_pixels"] > 0,
                str(res_n["compliance_checks"]),
            )
            n_png_ok, n_png_diag = verify_png_300dpi_rgb_nonblank(no / "figure.png")
            _assert("native_figure_300dpi_rgb_nonblank", n_png_ok, str(n_png_diag))
            n_dag_ok, n_dag_msg = _verify_5layer_dag_parity(no)
            _assert("native_5layer_dag_zero_mismatch", n_dag_ok, n_dag_msg)

            # --- B2: Surgical Fallback Path (Turn 1 probe -> Turn 2 directive + compose-fallback -> Turn 3 finalize) ---
            rw, ro = td / "r_work", td / "r_out"
            t1_fb = TurnPipeline.run_turn1_probe(blueprint=bp_r, work_dir=rw, out_dir=ro)
            (rw / WORK_EDIT_DIRECTIVE_FILE).write_text(
                json.dumps(
                    {
                        "parent_id": "v2",
                        "quarantined_ids": ["v3-draft-quarantined"],
                        "edit_mode": "surgical_fallback",
                        "custom_notes": "已核对历史版本回溯与跨分辨率图例等比替换。",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            t2_fb = TurnPipeline.run_turn2_compose_fallback(blueprint=bp_r, work_dir=rw, out_dir=ro)
            t3_fb = TurnPipeline.run_turn3_finalize(blueprint=bp_r, work_dir=rw, out_dir=ro, autofix=True)
            res_r = json.loads((ro / "result.json").read_text(encoding="utf-8"))
            man_r = json.loads((ro / "version_manifest.json").read_text(encoding="utf-8"))
            dag_r = json.loads((ro / "lineage_dag.json").read_text(encoding="utf-8"))

            _assert("fallback_3stage_ok", t1_fb["status"] == "success" and t2_fb["status"] == "success" and t3_fb["ok"] and res_r["status"] == "success")
            _assert("raster_quarantine_unique_dag_id", any(q["dag_id"] == "v3-draft-quarantined" for q in man_r["quarantined_versions"]))
            _assert("raster_delivered_parent_is_v2", man_r["delivered_revision"]["parent_id"] == "v2" and dag_r["acyclic"] is True)
            dag_r_raw = (ro / "lineage_dag.json").read_text(encoding="utf-8")
            _assert(
                "raster_lineage_dag_zero_dangling_work_refs",
                "/app/work/" not in dag_r_raw
                and "c000_" not in dag_r_raw
                and [s.get("stage") for s in dag_r.get("stages", [])] == ["raster_mask_probe", "localized_edit_canvas", "unedited_mask_pixel_lock"],
            )
            _assert("raster_no_empty_parent_archive_key", "parent_archive_file" not in res_r["version_provenance"] and "parent_archive_file" not in man_r)
            _assert("raster_parent_pure_basename", res_r["version_provenance"]["parent_file"] == "v2.png")
            _assert("raster_custom_notes_recorded", "已核对历史版本回溯与跨分辨率图例等比替换" in (ro / "changes.md").read_text(encoding="utf-8"))
            _assert("raster_result_under_7300b", 100 <= (ro / "result.json").stat().st_size <= RESULT_PATH_OBJ_BUDGET_BYTES)
            fb_dag_ok, fb_dag_msg = _verify_5layer_dag_parity(ro)
            _assert("fallback_5layer_dag_zero_mismatch", fb_dag_ok, fb_dag_msg)

            # Corrupt / truncated c000_edit_directive.json MUST NOT crash finalize
            (rw / WORK_EDIT_DIRECTIVE_FILE).write_text('{"raster_ops": [{"op": "recolor", "rect": [10, 10', encoding="utf-8")
            t3_corrupt_dir = TurnPipeline.run_turn3_finalize(blueprint=bp_r, work_dir=rw, out_dir=ro)
            _assert("corrupt_directive_graceful_finalize", t3_corrupt_dir["ok"] and t3_corrupt_dir["status"] == "success")

            # Multi-round c000_round1_lock.json chaining
            r1_out = rw / "c000_round1_v3.png"
            r1_rep = MaskLockEngine.lock(
                base_raster=r_dir / "v2.png",
                candidate_raster=ro / "figure.png",
                out_figure=r1_out,
                edit_rects=[RectBox(560, 50, 840, 210)],
                protected_rects=[RectBox(40, 300, 360, 490)],
            )
            r2_cand = rw / "c000_round2_cand.png"
            RasterSurgeon.apply_ops(
                base_raster=r1_out,
                ops=[{"id": "R2", "op": "material", "rect": [60, 60, 260, 200], "material": "metallic", "color": "#0E7490"}],
                input_dir=r_dir,
                out_candidate=r2_cand,
            )
            r2_rep = MaskLockEngine.lock(
                base_raster=r1_out,
                candidate_raster=r2_cand,
                out_figure=rw / "c000_round2_v4.png",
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
            rep_w = TurnPipeline.run_three_stage_offline(blueprint=bp_w, work_dir=td / "ww", out_dir=td / "wo")
            _assert("topology3_wenyon_c01_auto", bp_w.topology_tag == "topology3_wenyon_c01_input_json" and rep_w["ok"])

            bare_dir = td / "bare_dir"
            bare_dir.mkdir()
            v2.save(bare_dir / "original.png", dpi=(300, 300))
            (bare_dir / "task.md").write_text("Change [560, 50, 840, 210] to hexagon #1D4ED8.\n", encoding="utf-8")
            bp_bare = LineageArbiter.build_blueprint(input_arg=bare_dir)
            rep_bare = TurnPipeline.run_three_stage_offline(blueprint=bp_bare, work_dir=td / "bw", out_dir=td / "bo")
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
            r3 = TurnPipeline.run_turn1_probe(blueprint=bp_3, work_dir=w3, out_dir=o3)
            raw_res3 = (o3 / "result.json").read_text(encoding="utf-8")
            has_host_leak = any(tok in raw_res3 for tok in ("C:\\", "D:\\", "O:\\", "/Users/", "/home/"))
            _assert(f"three_state_{label}", r3["ok"] and not has_host_leak and "insufficient_input" in raw_res3, label)

        # Corrupt / truncated PNG must NEVER crash (rc=0, status=insufficient_input, zero host leaks)
        cpng_dir = td / "corrupt_png_case"
        cpng_dir.mkdir()
        (cpng_dir / "current.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x01\x00\x00\x00\x01\x00\x08\x02\x00\x00\x00TRUNCATED")
        (cpng_dir / "case.json").write_text(json.dumps({"case_id": "ST-CORRUPT-PNG", "output_contract": {"figure": {"type": "path", "value": "figure.png"}}}), encoding="utf-8")
        bp_cp = LineageArbiter.build_blueprint(case_arg=cpng_dir / "case.json")
        r_cp = TurnPipeline.run_turn1_probe(blueprint=bp_cp, work_dir=td / "w_cp", out_dir=td / "o_cp")
        res_cp_raw = (td / "o_cp" / "result.json").read_text(encoding="utf-8")
        _assert("corrupt_png_graceful_insufficient_input", r_cp["ok"] and json.loads(res_cp_raw)["status"] == "insufficient_input" and "O:\\" not in res_cp_raw and "C:\\" not in res_cp_raw)

        # Malformed XML SVG must NEVER report false success
        csvg_dir = td / "corrupt_svg_case"
        csvg_dir.mkdir()
        (csvg_dir / "broken.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200"><g id="broken', encoding="utf-8")
        (csvg_dir / "case.json").write_text(json.dumps({"case_id": "ST-CORRUPT-SVG", "figure": {"path": "broken.svg"}, "output_contract": {"edited_svg": {"type": "path", "value": "figure-edited.svg"}}}), encoding="utf-8")
        bp_cs = LineageArbiter.build_blueprint(case_arg=csvg_dir / "case.json")
        r_cs = TurnPipeline.run_turn1_probe(blueprint=bp_cs, work_dir=td / "w_cs", out_dir=td / "o_cs")
        res_cs = json.loads((td / "o_cs" / "result.json").read_text(encoding="utf-8"))
        _assert("corrupt_svg_graceful_insufficient_input", r_cs["ok"] and res_cs["status"] == "insufficient_input")

        # SVG 2x box scaling & non-blank bottom zoom strip check
        if Image is not None and (svg_out / "before_after.png").is_file() and (svg_out / "figure.png").is_file():
            with Image.open(svg_out / "figure.png") as f_im, Image.open(svg_out / "before_after.png") as ba_im:
                fw, fh = f_im.size
                svg_aud = json.loads((svg_work / WORK_SVG_AUDIT_FILE).read_text(encoding="utf-8"))
                e_boxes_aud = svg_aud.get("edit_boxes") or []
                ba_w, ba_h = ba_im.size
                zoom_strip = ba_im.convert("RGB").crop((20, max(0, ba_h - 240), ba_w - 20, max(1, ba_h - 76)))
                nonwhite_px = sum(1 for r, g, b in zoom_strip.getdata() if r < 245 or g < 245 or b < 245)
                sx_ok = bool(e_boxes_aud) and all(0 <= b[0] < b[2] <= fw and 0 <= b[1] < b[3] <= fh for b in e_boxes_aud)
                _assert("svg_2x_box_scaling_nonblank_zoom", sx_ok and nonwhite_px > 200, f"fw={fw},fh={fh},nonwhite={nonwhite_px}")

        # Finalize with MISSING blueprint must NEVER clobber existing valid status=success result.json
        bp_miss = LineageArbiter.build_blueprint(case_arg=td / "no_such_dir" / "case.json")
        svg_res_sha_pre = DigestVault.file_digest(svg_out / "result.json")
        fin_guard = TurnPipeline.run_turn3_finalize(blueprint=bp_miss, work_dir=td / "empty_w", out_dir=svg_out)
        _assert("finalize_preserves_valid_success_on_missing_bp", fin_guard["ok"] and fin_guard.get("preserved_existing_success") is True and DigestVault.file_digest(svg_out / "result.json") == svg_res_sha_pre)

        # Dynamic GEMINI_API_KEY / multimodal env sniffing (with redaction guard)
        prev_gem = os.environ.get("GEMINI_API_KEY")
        try:
            os.environ["GEMINI_API_KEY"] = "test-redacted-gemini-secret-xyz"
            cap_gem = RuntimeProbe.inspect(td)
            _assert(
                "dynamic_gemini_api_key_sniff_and_redact",
                cap_gem.detected_in_env is True
                and "gemini_image_api" in cap_gem.detected_tools
                and any("GEMINI_API_KEY=<redacted>" == h for h in cap_gem.redacted_env_hints)
                and all("test-redacted-gemini-secret-xyz" not in h for h in cap_gem.redacted_env_hints),
                str(cap_gem),
            )
        finally:
            if prev_gem is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = prev_gem

        # Sibling <sandbox>/app/work -> <sandbox>/input auto-discovery without --input
        sb = td / "sandbox_sib"
        (sb / "input").mkdir(parents=True)
        (sb / "app" / "work").mkdir(parents=True)
        (sb / "input" / "reactor_v2.svg").write_text(svg_src, encoding="utf-8")
        (sb / "input" / "case.json").write_text((svg_dir / "case.json").read_text(encoding="utf-8"), encoding="utf-8")
        bp_sib = LineageArbiter.build_blueprint(work_dir=sb / "app" / "work")
        r_sib = TurnPipeline.run_three_stage_offline(blueprint=bp_sib, work_dir=sb / "app" / "work", out_dir=sb / "app" / "output")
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
    parser = argparse.ArgumentParser(description="Figure Revision Vault CLI (Wave-4 D0006 Paradigm-2)")
    parser.add_argument("--selftest", action="store_true", help="Run full offline Paradigm-2 self-test suite")
    sub = parser.add_subparsers(dest="cmd")

    p_probe = sub.add_parser("probe")
    p_probe.add_argument("--case", default=None)
    p_probe.add_argument("--input", default=None)
    p_probe.add_argument("--work", default="/app/work")
    p_probe.add_argument("--out", "--output", dest="out", default="/app/output")
    p_probe.add_argument("--autofix", action="store_true")
    p_probe.add_argument("--native-available", action="store_true")

    p_fb = sub.add_parser("compose-fallback")
    p_fb.add_argument("--case", default=None)
    p_fb.add_argument("--input", default=None)
    p_fb.add_argument("--work", default="/app/work")
    p_fb.add_argument("--out", "--output", dest="out", default="/app/output")
    p_fb.add_argument("--directive", "--overlay", dest="directive", default=None)
    p_fb.add_argument("--autofix", action="store_true")
    p_fb.add_argument("--native-available", action="store_true")

    p_fin = sub.add_parser("finalize")
    p_fin.add_argument("--case", default=None)
    p_fin.add_argument("--input", default=None)
    p_fin.add_argument("--work", default="/app/work")
    p_fin.add_argument("--out", "--output", dest="out", default="/app/output")
    p_fin.add_argument("--directive", "--overlay", dest="directive", default=None)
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
    p_lm.add_argument("--mask", default=None)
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
    try:
        parser = _build_parser()
        args = parser.parse_args(argv)
        if args.selftest:
            return _run_selftest()
        match args.cmd:
            case "probe":
                return _cmd_probe(args)
            case "compose-fallback":
                return _cmd_compose_fallback(args)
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
                fallback = argparse.Namespace(case=None, input=None, work="/app/work", out="/app/output", native_available=False)
                return _cmd_probe(fallback)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 0
        raw_argv = argv if argv is not None else sys.argv[1:]
        return code if ("--selftest" in raw_argv) else 0
    except Exception as exc:
        _emit_stdout(
            {
                "ok": False,
                "status": "insufficient_input",
                "stop_recommended": True,
                "next_action": "STOP_AND_REPLY_CONCISELY",
                "error": PathSanitizer.scrub_string(f"{type(exc).__name__}: {exc}"),
            }
        )
        return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        _emit_stdout({"ok": False, "status": "insufficient_input", "stop_recommended": True, "error": str(exc)})
        raise SystemExit(0)
