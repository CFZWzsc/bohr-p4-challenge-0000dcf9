# 4-Topology Discovery, Lineage Arbitration & Draft Quarantine

## 1. Input Topology Discovery Priority

`scripts/vault_cli.py run-all` locates inputs deterministically in this exact precedence order:
1. Explicit `--case <file>` or `--input <file_or_dir>` flags.
2. Standard Harbor contract path `/input/case.json`.
3. Alternate contract filename `/input/input.json`.
4. Wenyon case layout `environment/cases/C01/input.json` (or first matching `environment/cases/*/input.json`), plus bare media directories containing `/input/original.png` + `/input/task.md` + optional `versions.json` even without `case.json`.

## 2. Authoritative Parent Resolution & Quarantine DAG IDs

`versions.json` is accepted in list, keyed-dict, `history`, `rollback_to`, `selected_version`, `authoritative_version`, or `current_version` schemas, cross-checked against rollback statements inside `task.md`:
- Entries marked `draft`, `rejected`, `abandoned`, `unconfirmed`, or files explicitly forbidden by `task.md` (or newer than an explicitly selected rollback base like `v2`) are isolated under unique non-colliding DAG IDs (for example `v3-draft-quarantined`).
- `delivered_revision.parent_id` always links strictly to the authoritative parent (such as `"v2"`), never to a quarantined draft.
- When both an ancestor raster (`v1.png`) and the authoritative parent (`v2.png`) exist at matching resolution, pixel differencing automatically detects prior confirmed regions (`inferred_prior_regions`) and locks them against accidental rollback unless explicitly targeted by the current edit.

## 3. Redacted Runtime Capability Check

Environment probing inspects `environment/resources.yaml` while redacting secrets and explicitly excluding non-credential path variables (`ANTIGRAVITY_*`, `*_DIR`, `*_PATH`, `*_HOME`, `*_ROOT`, `*_BIN`, `*_CACHE`, `*_SCRATCH`, `TEMP`, `TMP`).

## 4. Multi-Round Cumulative Locking

When chaining multiple raster revisions (`v2 -> v3 -> v4`), save each intermediate lock report (e.g., `/app/work/round1_lock.json`) and list it under `prior_audits` in `/app/work/agent_overlay.json` (or pass `--prior-audit` to `lock-mask`). Every prior round's `edit_rects` is permanently locked with `prior_inherited_changed_pixels == 0`.
