# Surgical Raster/SVG Operators & 5-Layer Acyclic Provenance DAG

## 1. Deterministic Raster Operators & Hard Mask-Lock

Supported operators inside `/app/work/agent_overlay.json -> raster_ops` (pixel `[x0,y0,x1,y1]` or normalized `[0..1]` boxes):
- `transplant`: Cross-resolution region transfer from `reference.png`, with optional uniform border trim (`trim_src_margin`), destination background clear (`clear_dst_first`), aspect-preserving fit (`preserve_aspect: "auto" | "contain"`), and optional background tone matching (`match_bg`).
- `recolor`: Luminance-preserving chromatic shift toward `to_color` while keeping dark ink strokes (`preserve_dark_ink: true`).
- `material`: Procedural surface rendering (`metallic`, `brushed_metal`, `glossy`, `matte`, `ceramic`, `glass`, `wood`) preserving foreground ink.
- `shape`: 2x supersampled anti-aliased geometry (`rounded_rect`, `ellipse`, `circle`, `hexagon`, `pentagon`, `diamond`, `triangle`, `star`) with contrast-checked label.
- `erase`, `label` (WCAG >= 4.5:1 auto-contrast), and `arrow`.

Every raster output passes through `MaskLockEngine`: optional letterbox trim, coarse-to-fine NCC shift alignment (`+-12 px`), exact `(W, H)` 300 DPI white RGB normalization, hard subtraction of protected & prior-inherited masks, and bit-exact pixel locking outside edited ROIs (`SSIM=1.0`, `PSNR="inf"`, `MAE=0.0`, `outside_changed_pixels=0`, `protected_changed_pixels=0`, plus real `CIE76 ΔE` stats on changed target pixels).

## 2. Span-Preserving SVG Surgery

Allowed whitelist: `replace_text`, `set_attr` (safe visual attributes only: `fill`, `stroke`, `stroke-width`, `stroke-dasharray`, `opacity`, `font-size`, `font-weight`, `rx`, `ry`), `replace_style`, and `replace_node`. Structural deletes, resizes, canvas edits, `transform` mutations, and edits to `protected_ids` or their descendants are explicitly refused and logged under `refused_edits`.
- Untouched source slices stay byte-exact (`byte_preservation_ratio >= 0.98`, `deleted_nodes == 0`, `unexpected_mutations == 0`).
- Unmodified source is archived once as `parent_<ver>.svg` (omitted completely on raster cases).
- Preview rendering follows `cairosvg -> fitz -> rsvg-convert -> Pillow 2x` -> pure-stdlib PNG fallback.

## 3. Strict 5-Layer Acyclic Provenance DAG

Single forward pass with zero back-writes:
1. **Layer 1**: `figure.png`, `before_after.png` (and `figure-edited.svg`, `parent_<ver>.svg` for SVG).
2. **Layer 2**: `continuity_audit.json` (hashes Layer 1 only).
3. **Layer 3**: `version_manifest.json` (hashes Layer 1 + Layer 2 only).
4. **Layer 4**: 5-table Chinese `changes.md` (or `.json` per contract), locking Layer 1–3 exact byte counts & SHA-256 digests with item-by-item `forbidden_operations` evidence and zero raw `[]` literals.
5. **Layer 5**: Minified `/app/output/result.json` (`<= 7,300 B` for `path_object` contracts, `<= 18,500 B` globally), pure basename `parent_file`, modality-native `compliance_checks`, and polymorphic contract shapes (`path_object`, `flat_descriptor`, `envelope`).
