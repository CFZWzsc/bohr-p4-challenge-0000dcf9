# 4-Topology Discovery, Lineage Arbitration & Draft Quarantine

## 1. Input Topology Discovery Priority

`/skills/weekly-skill/scripts/vault_cli.py probe` locates inputs deterministically in this exact precedence order:
1. Explicit `--case <file>` or `--input <file_or_dir>` flags.
2. Persisted Turn-1 probe state `/app/work/c000_run_state.json`.
3. Standard Harbor contract path `/input/case.json`.
4. Alternate contract filename `/input/input.json`.
5. Wenyon case layout `environment/cases/C01/input.json` (or first matching `environment/cases/*/input.json`), bare media directories containing `/input/original.png` + `/input/task.md`, and sibling `<sandbox>/input` fallback next to `work_dir`.

Media decodability is verified strictly before planning: truncated/corrupt rasters (PIL load failure) and malformed SVG XML exit cleanly with `rc=0` and `status="insufficient_input"`.

## 2. Authoritative Parent Resolution & Quarantine DAG IDs

`versions.json` is accepted in list, keyed-dict, `history`, `rollback_to`, `selected_version`, `authoritative_version`, or `current_version` schemas, cross-checked against `capability_scope.json` and rollback statements inside `task.md`:
- Entries marked `draft`, `rejected`, `abandoned`, `unconfirmed`, or files explicitly forbidden by `task.md` (or newer than an explicitly selected rollback base like `v2`) are isolated under unique non-colliding DAG IDs (for example `v3-draft-quarantined`).
- `delivered_revision.parent_id` always links strictly to the authoritative parent (such as `"v2"`), never to a quarantined draft.
- When both an ancestor raster (`v1.png`) and the authoritative parent (`v2.png` / `current.png`) exist at matching resolution, pixel differencing automatically detects prior confirmed regions (`inferred_prior_regions`) and locks them inside `/app/work/c000_unedited_mask.png` unless explicitly targeted by the current edit.

## 3. Dynamic Runtime Capability Probe

Environment probing inspects `environment/resources.yaml`, live session flags, and multimodal/image-generation API environment variables (`GEMINI_API_KEY`, `GOOGLE_API_KEY`, `OPENAI_API_KEY`, `BOHR_IMGGEN_*`, `IMAGE_GEN_*`, etc.) while redacting all secret values and excluding non-credential path variables (`ANTIGRAVITY_*`, `*_DIR`, `*_PATH`, `*_HOME`, `*_ROOT`, `*_BIN`, `*_CACHE`, `*_SCRATCH`, `TEMP`, `TMP`). Step 1 already emits a verified 300 DPI RGB baseline (`status="success"`), while Step 2 prioritizes any native image-editing tool exposed in the active runtime and Step 3 (`finalize --autofix`) applies lossless composite-lock fallback.

## 4. Multi-Round Cumulative Locking

When chaining multiple raster revisions (`v2 -> v3 -> v4`), save each intermediate lock report (e.g., `/app/work/c000_round1_lock.json`) and list it under `prior_audits` in `/app/work/c000_edit_directive.json` (or pass `--prior-audit` to `lock-mask`). Every prior round's `edit_rects` is permanently locked inside `/app/work/c000_unedited_mask.png` with `prior_inherited_changed_pixels == 0`.
