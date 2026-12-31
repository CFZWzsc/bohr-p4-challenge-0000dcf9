# Unedited Mask Pixel Lock, Surgical Operators & 5-Layer Multi-Turn DAG

## 1. Turn-1 Unedited Pixel Lock Mask & Turn-3 Deterministic Compositing

Step 1 (`probe`) constructs `/app/work/c000_unedited_mask.png` (`L`-mode, exact parent `(W, H)`, 300 DPI) alongside `/app/work/c000_mask_spec.json`, AND immediately emits a verified 300 DPI `#FFFFFF` pure RGB baseline (`/app/output/figure.png`, `before_after.png`, 5-layer lineage DAG, and complete `result.json` with `status="success"`):
- `255` = **LOCKED** (every pixel outside the editable ROI, plus every pixel in `protected_rects`, `inferred_prior_regions`, and chained `prior_audits`).
- `0` = **EDITABLE** (strictly inside target `editable_rects` and strictly outside all protected/prior zones).

In Step 3 (`finalize --autofix`), `MaskLockEngine` takes `/app/work/c000_native_canvas.png` (whether produced by a generative native image-editing tool or by `compose-fallback`), trims any generative letterbox bars, runs error-gated NCC shift alignment (`+-12 px`), and **restores original authoritative parent pixels byte-exact over every locked pixel**. If optional Step 2 files (`/app/work/c000_native_canvas.png` or `/app/work/c000_edit_directive.json`) are missing, empty, or malformed, `finalize --autofix` preserves Step 1's verified `status="success"` outputs intact and exits `rc=0`. Even if a generative tool introduced global color drift or tampered with protected panels, final output mathematically achieves `untouched_ssim == 1.0`, `untouched_psnr_db == "inf"`, `untouched_mae == 0.0`, `outside_changed_pixels == 0`, `protected_changed_pixels == 0`, and `prior_inherited_changed_pixels == 0`, verified as `300 DPI`, `#FFFFFF` pure RGB (no alpha), non-blank `figure.png`.

## 2. Surgical Fallback Raster Operators (`compose-fallback`)

Supported operators inside `/app/work/c000_edit_directive.json -> raster_ops` (pixel `[x0,y0,x1,y1]` or normalized `[0..1]` boxes):
- `transplant`: Cross-resolution region transfer from `reference.png` with uniform border trim (`trim_src_margin`), destination background clear (`clear_dst_first`), aspect-preserving fit (`preserve_aspect: "auto" | "contain"`), and optional background tone matching (`match_bg`).
- `recolor`: Luminance-preserving chromatic shift toward `to_color` while keeping dark ink strokes (`preserve_dark_ink: true`).
- `material`: Procedural surface shading (`metallic`, `brushed_metal`, `glossy`, `matte`, `ceramic`, `glass`, `wood`) preserving dark ink.
- `shape`: 2x supersampled anti-aliased geometry (`rounded_rect`, `ellipse`, `circle`, `hexagon`, `pentagon`, `diamond`, `triangle`, `star`) with WCAG contrast-checked label.
- `erase`, `label` (WCAG >= 4.5:1 auto-contrast), and `arrow`.

## 3. Lossless Span-Preserving SVG Surgery (Primary Vector Path)

Allowed whitelist: `replace_text`, `set_attr` (safe visual attributes only: `fill`, `stroke`, `stroke-width`, `stroke-dasharray`, `opacity`, `font-size`, `font-weight`, `rx`, `ry`), `replace_style`, and `replace_node`. Structural deletions, canvas resizes, `transform` mutations, and edits to `protected_ids` or their descendants are explicitly refused and logged under `refused_edits`.
- Untouched source slices stay byte-exact (`byte_preservation_ratio >= 0.98`, `deleted_nodes == 0`, `unexpected_mutations == 0`).
- Unmodified source is archived once as `parent_<ver>.svg` (omitted completely on raster cases).
- Preview rendering follows `cairosvg -> fitz -> rsvg-convert -> Pillow 2x` -> pure-stdlib PNG fallback, with 2x viewBox-to-PNG coordinate scaling for aligned `before_after.png` boxes and zoomed ROI strip.

## 4. Strict 5-Layer Acyclic Multi-Turn Provenance DAG

Single forward pass with zero circular writes:
1. **Layer 1**: `figure.png` (300 DPI `#FFFFFF` RGB non-blank), `before_after.png` (and `figure-edited.svg`, `parent_<ver>.svg` for SVG).
2. **Layer 2**: `continuity_audit.json` (hashes Layer 1 only + unedited mask digest).
3. **Layer 3**: `version_manifest.json` and `lineage_dag.json` (both hash Layer 1 + Layer 2 only -> 0 hash/size mismatches).
4. **Layer 4**: 5-table Chinese `changes.md` (or `.json` per contract), locking exact byte sizes & full SHA-256 digests of Layer 1–3 with item-by-item `forbidden_operations` verification and zero raw `[]` literals.
5. **Layer 5**: Compact `/app/output/result.json` with `status="success"` (`<= 7,300 B` for `path_object` contracts, `<= 18,500 B` globally), pure basename `parent_file`, modality-native `compliance_checks`, and zero null contract keys.
