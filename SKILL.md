---
name: figure-revision-vault
description: Turn-1 deterministic scientific figure local revision and multi-round lineage vault. Auto-discovers Harbor/Wenyon topologies, locks authoritative parent versions while quarantining drafts, executes surgical raster or span-preserving SVG edits with exact pixel/node conservation, and immediately emits 300 DPI white RGB figures, zoomed comparisons, 5-table audit logs, and contract-aligned result.json.
---

# Figure Revision Vault — Turn-1 Deterministic Operating Guide

This skill manages localized edits (color, surface finish, geometry, cross-resolution legend replacement, SVG text/attribute updates) and strict cross-round version continuity for scientific figures across both raster (PNG/JPG/TIFF/WEBP) and vector (SVG) inputs. All user-facing reports and `changes.md` records are written in clear Chinese while preserving original technical symbols, units, and labels verbatim.

## 4-Turn Deterministic Harbor Protocol

| Turn | Required Action | Output Guarantee |
|---|---|---|
| **Turn 1** | Run `/skills/weekly-skill/scripts/vault_cli.py run-all` | **100% standalone complete**: immediately produces `figure.png` (300 DPI white RGB), `before_after.png`, SVG deliverables (when applicable), `continuity_audit.json`, `version_manifest.json`, `changes.md`, minified `/app/output/result.json`, and compact `/app/work/brief.md` (`<= 4.5 KB`). |
| **Turn 2** | Call `read_file` on `/app/work/brief.md` (and `/input/task.md` if needed) | Inspects resolved topology, authoritative parent version, quarantined drafts, native image-edit readiness, and Turn-1 conservation numbers. |
| **Turn 3** | **Optional**: write ONE tiny `/app/work/agent_overlay.json` (`<= 2.5 KB`) | Refines ROI boxes, raster/SVG ops, custom Chinese notes, or registers `/app/work/native_candidate.png` from a native image-editing tool. **Skip if Turn-1 already matches the request.** |
| **Turn 4** | Run `/skills/weekly-skill/scripts/vault_cli.py finalize --autofix` | Non-destructively merges a valid overlay and re-syncs all 5 DAG hashes + `result.json`; if the overlay is absent, empty, or truncated, preserves Turn-1 deliverables intact (`rc=0`). |

## Strict Efficiency Rules

- **Single Entrypoint**: Invoke only `/skills/weekly-skill/scripts/vault_cli.py` with explicit `--input /input`. Do not browse `/skills/weekly-skill` with `ls`/`find`/`grep`/`cat` and never read or grep `scripts/*.py` source files (converge in 2–4 turns).
- **No Full JSON Authoring**: Turn-1 CLI writes complete minified `/app/output/result.json` automatically; never hand-write `result.json` or oversized planning files.
- **Stop Immediately on Green**: Once `run-all` (when no refinement is needed) or `finalize --autofix` reports `"ok": true` and `"stop_recommended": true`, stop all tool calls and reply with a concise Chinese delivery summary.

## Turn 1: Standalone Complete Execution (`run-all`)

Execute one standalone command first (add `--native-available` if the active session exposes a native image-editing tool):

```bash
python3 -B /skills/weekly-skill/scripts/vault_cli.py run-all --input /input --work /app/work --out /app/output
```

`run-all` automatically handles:
1. **4-Topology Input Discovery**: Checks `/input/case.json`, `/input/input.json`, Wenyon `environment/cases/C01/input.json` (plus bare `/input/original.png` + `/input/task.md`), and explicit `--case`/`--input` flags.
2. **Lineage Arbitration & Draft Quarantine**: Honors `versions.json` (`rollback_to`, `selected_version`, `current_version`, `versions`/`history`) and `task.md` rollback rules; isolates rejected/unconfirmed drafts under unique DAG IDs (`v3-draft-quarantined`) while linking `delivered_revision.parent_id` directly to the authoritative parent (e.g., `v2`).
3. **Turn-1 Surgical Execution**:
   - **SVG inputs**: Runs span-preserving byte-slice patching (`replace_text`, `set_attr`, `replace_style`, `replace_node`), blocks deletions/resizes/transforms/protected IDs, archives unmodified `parent_<ver>.svg`, verifies `byte_preservation_ratio >= 0.98`, `deleted_nodes == 0`, `unexpected_mutations == 0`, and renders 300 DPI white RGB previews with pixel-scaled comparison boxes.
   - **Raster inputs**: Parses target ROIs, reference legend transplants, recolor/material/shape edits, and protected regions (including automatic ancestor-vs-base diff detection for prior confirmed edits), applies surgical edits, and locks untouched/protected pixels mathematically (`SSIM=1.0`, `PSNR="inf"`, `MAE=0.0`, `outside_changed_pixels=0`, `protected_changed_pixels=0`).
4. **Immediate 5-Layer Acyclic DAG**: Emits Layer 1 media/SVG -> Layer 2 `continuity_audit.json` -> Layer 3 `version_manifest.json` -> Layer 4 5-table `changes.md` -> Layer 5 minified `/app/output/result.json` (`<= 7.3 KB` for `path_object` contracts, `<= 18.5 KB` globally) plus `/app/work/brief.md`.

## Turn 2: Review Compact Brief

Read `/app/work/brief.md` via `read_file`. Check four items:
- Does `Authoritative Base` match the requested parent version and exclude quarantined drafts?
- Are `applied_edits`, ROI coordinates, and protected regions aligned with `/input/task.md`?
- Is `Native Image-Gen Ready` true and would photorealistic material/3D re-rendering benefit from a native image-editing tool?
- Are all Turn-1 metrics already green (`ok=true`, zero outside/protected drift, `target_px > 0`)?

## Turn 3 (Optional): Tiny Refinement Overlay (`<= 2,500 B`)

Only if Turn-2 review reveals a needed coordinate, color, SVG op, note refinement, or native image-edit enhancement:
- If using a native image-editing tool: pass the authoritative parent (and `reference.png` when replacing a legend), state exact edit region plus all protected regions, save output to `/app/work/native_candidate.png`, and set `"native_candidate": "/app/work/native_candidate.png"` in the overlay.
- Write ONE compact `/app/work/agent_overlay.json` (`<= 2,500 B`; full operator schema in `assets/overlay_schema.json`):

```json
{
  "method": "transplant+mask_lock",
  "native_candidate": null,
  "raster_ops": [
    {"id": "R1", "op": "transplant", "src": "/input/reference.png", "src_rect": [448, 40, 672, 168], "dst_rect": [560, 50, 840, 210], "clear_dst_first": true, "preserve_aspect": "auto"}
  ],
  "protected_rects": [[40, 300, 360, 490]],
  "custom_notes": "已核对历史版本回溯与图例等比替换效果。"
}
```

## Turn 4: Non-Destructive Finalization (`finalize --autofix`)

```bash
python3 -B /skills/weekly-skill/scripts/vault_cli.py finalize --input /input --work /app/work --out /app/output --autofix
```

- Valid `/app/work/agent_overlay.json`: re-executes surgery/registration/mask-lock, updates all 5 acyclic DAG layers, and refreshes SHA-256 digests and minified `result.json`.
- Missing, empty, or malformed overlay: keeps Turn-1 complete outputs intact and returns `"ok": true`, `"preserved_turn1": true`, `rc=0`.
- Multi-round raster edits (`v2 -> v3 -> v4`): pass prior lock reports via `"prior_audits"` in the overlay or `--prior-audit` in `lock-mask` to lock previous round changes permanently.

## Integrity Boundaries & Fallback Safety

- **No Scientific Fabrication**: Never invent missing data curves, microscopy textures, or unprovided experimental labels; refuse structural deletions, canvas resizes, or edits to protected IDs explicitly.
- **Three-State Fault Tolerance**: Missing directories, empty `{}`, corrupt JSON, or missing base media always exit cleanly with `rc=0`, writing honest `status: "insufficient_input"` to `/app/output/result.json` with zero fabricated figures and zero host-path leakage.
- Consult `references/lineage_and_quarantine.md` and `references/surgical_edit_and_dag.md` only for uncommon edge schemas.
