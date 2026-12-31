---
name: figure-revision-vault
description: Scientific figure local revision and multi-round lineage vault with Turn-1 verified 300 DPI RGB baseline emission, native image-editing priority, deterministic unedited-mask pixel lock, and lossless finalize fallback. Reconstructs version DAGs, quarantines rejected drafts, locks untouched and protected pixels byte-exact (SSIM=1.0, PSNR=inf, MAE=0.0), preserves lossless SVG DOM spans, and emits verified figures, comparisons, 5-layer lineage logs, and result.json.
---

# Figure Revision Vault — Fast 2–3 Step Guide

Executes localized scientific figure revisions across raster (`PNG`/`JPG`/`TIFF`/`WEBP`) and vector (`SVG`) figures with verified pixel/DOM conservation.
Write final summaries in clear Chinese while keeping technical symbols, units, and labels verbatim.

## Fast-Convergence Protocol (`<= 8` Turns)

1. **Step 1 — Immediate First Action (`probe`)**:
   - Run Step 1 immediately after reading this guide (skip browsing `SUBMISSION.md` or `references/*`).
   - Emits verified 300 DPI `#FFFFFF` pure RGB `figure.png`, `before_after.png`, edited `.svg` (for SVG), 5-layer lineage logs, complete `/app/output/result.json` (`status="success"`), conservation metrics in stdout, and `/app/work/c000_probe_brief.md`.
2. **Step 2 — Optional Native Edit or Refinement**:
   - Read `/app/work/c000_probe_brief.md` **only** if you have a native image-editing tool (`edit_image`/`generate_image`) or `GEMINI_API_KEY` for raster local edits, or need custom Chinese notes in `/app/work/c000_edit_directive.json` (`<= 8.5 KB`).
   - When Step 1 stdout already reports `status="success"`, `png_300dpi_rgb_nonblank_ok=true`, and verified conservation metrics with no native image tool available (or completed SVG edits), go directly to Step 3 without redundant manual pixel/XML check scripts.
3. **Step 3 — Lock & Immediate Stop (`finalize --autofix`)**:
   - Run Step 3 below; as soon as stdout reports `"ok": true` and `"stop_recommended": true`, **stop all tool calls immediately** and reply concisely in Chinese.

## Step 1 — Probe, Mask Build & Verified Baseline

```bash
python3 -B /skills/weekly-skill/scripts/vault_cli.py probe --input /input --work /app/work --out /app/output
```

Step 1 performs these verified actions in one pass:
- **4-Topology Input Discovery**: Checks explicit `--input`/`--case`, `/input/case.json`, `/input/input.json`, Wenyon `environment/cases/C01/input.json`, bare media folders, and sibling `input` fallback.
- **Strict Media Validation**: Verifies PIL raster decodability and SVG XML well-formedness before editing.
- **Lineage & Draft Quarantine**: Parses `versions.json`, `capability_scope.json`, and `task.md`; isolates rejected/unconfirmed drafts under unique DAG IDs (e.g., `v3-draft-quarantined`) and links the new revision to the authoritative parent (e.g., `v2`).
- **Dynamic Multimodal Sniffing**: Checks `environment/resources.yaml` and multimodal env vars (`GEMINI_API_KEY`, `GOOGLE_API_KEY`, `OPENAI_API_KEY`, `BOHR_IMGGEN_*`, `IMAGE_GEN_*`) with full secret redaction.
- **Unedited Pixel Mask & Verified Baseline**: Builds `/app/work/c000_unedited_mask.png` (`255`=locked, `0`=editable), `/app/work/c000_mask_spec.json`, `/app/work/c000_probe_brief.md` (`<= 4.5 KB`), and complete `/app/output/*` deliverables (`status="success"`), printing exact conservation metrics and `finalize_cmd` directly in stdout.

## Step 2 — Optional Native Image Edit or Directive Refinement

Use Step 2 only when upgrading the verified Step 1 baseline:

### Branch A — Raster with Native Image Tool (Priority #1)
When the session exposes a native image tool (`edit_image`, `generate_image`, `inpaint`, or active multimodal API):
1. Read `/app/work/c000_probe_brief.md` and run the native tool on the authoritative parent (supplying `/input/reference.png` for legend replacement) targeting **only** the editable ROI.
2. Save output to `/app/work/c000_native_canvas.png`, then run **Step 3 (`finalize --autofix`)**.

### Branch B — Optional Directive Refinement (Raster or SVG)
Only when adding domain Chinese `custom_notes` or refining `raster_ops` / `svg_ops` / `protected_rects` (`<= 8.5 KB`):

```json
{
  "parent_id": "v2",
  "quarantined_ids": ["v3-draft-quarantined"],
  "edit_mode": "surgical_fallback",
  "raster_ops": [
    {"id": "R1", "op": "transplant", "src": "/input/reference.png", "src_rect": [632, 66, 904, 237], "dst_rect": [790, 82, 1130, 296], "clear_dst_first": true, "preserve_aspect": "auto"}
  ],
  "protected_rects": [[60, 63, 756, 623]],
  "custom_notes": "已锁定权威底图 v2 并隔离草稿，完成局部修改。"
}
```

Optionally stage via `compose-fallback`, then run Step 3:

```bash
python3 -B /skills/weekly-skill/scripts/vault_cli.py compose-fallback --input /input --work /app/work --out /app/output
```

For SVG inputs, lossless span-preserving DOM surgery (`replace_text`, `set_attr`, `replace_style`, `replace_node`) is already applied in Step 1.

## Step 3 — Pixel Lock & Lossless Finalization

```bash
python3 -B /skills/weekly-skill/scripts/vault_cli.py finalize --autofix --input /input --work /app/work --out /app/output
```

- **Deterministic Unedited Mask Pixel Lock**: Restores byte-exact authoritative parent pixels over every locked/protected/prior pixel in `/app/work/c000_native_canvas.png`, guaranteeing `untouched_ssim == 1.0`, `untouched_psnr_db == "inf"`, `untouched_mae == 0.0`, and `0 px` outside/protected/prior drift.
- **100% Lossless Fallback**: If `/app/work/c000_native_canvas.png` or `/app/work/c000_edit_directive.json` is missing, empty, or malformed, `finalize --autofix` keeps Step 1's verified `status="success"` deliverables intact and exits `rc=0`.
- **5-Layer Acyclic Exports & Immediate Stop**: Confirms 300 DPI `#FFFFFF` pure RGB `figure.png`, `before_after.png`, `continuity_audit.json`, `version_manifest.json`, `lineage_dag.json`, 5-table Chinese `changes.md`, and `/app/output/result.json`. Upon `"ok": true` and `"stop_recommended": true`, stop all tool calls and reply concisely in Chinese.

## Scientific Integrity & Safety

- Never fabricate experimental data curves, microscopy details, or unrequested labels; refuse structural deletions, canvas resizes, transforms, or mutations to protected IDs/regions.
- Missing inputs, empty `{}`, malformed JSON, truncated PNGs, or broken SVG XML exit cleanly (`rc=0`, `status="insufficient_input"`) with zero fabricated files and zero host-path leaks.
- Always invoke `/skills/weekly-skill/scripts/vault_cli.py` with explicit `--input /input --work /app/work --out /app/output` and let the CLI generate `/app/output/result.json`.
