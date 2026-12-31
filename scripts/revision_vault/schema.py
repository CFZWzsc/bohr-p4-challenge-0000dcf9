"""Immutable domain value objects, enums, JSON codec, and path sanitizer."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


MAX_INPUT_JSON_BYTES: int = 16 * 1024 * 1024
CANONICAL_DPI: tuple[float, float] = (300.0, 300.0)
RESULT_HARD_LIMIT_BYTES: int = 18_500
RESULT_PATH_OBJ_BUDGET_BYTES: int = 7_300
BRIEF_BUDGET_BYTES: int = 4_450
DIRECTIVE_BUDGET_BYTES: int = 8_500

WORK_RUN_STATE_FILE: str = "c000_run_state.json"
WORK_MASK_SPEC_FILE: str = "c000_mask_spec.json"
WORK_UNEDITED_MASK_FILE: str = "c000_unedited_mask.png"
WORK_PROBE_BRIEF_FILE: str = "c000_probe_brief.md"
WORK_EDIT_DIRECTIVE_FILE: str = "c000_edit_directive.json"
WORK_BASELINE_CANVAS_FILE: str = "c000_baseline_canvas.png"
WORK_NATIVE_CANVAS_FILE: str = "c000_native_canvas.png"
WORK_SVG_STAGED_FILE: str = "c000_svg_staged.svg"
WORK_SVG_PREVIEW_FILE: str = "c000_svg_parent_preview.png"
WORK_LOCK_AUDIT_FILE: str = "c000_lock_audit.json"
WORK_SVG_AUDIT_FILE: str = "c000_svg_audit.json"
WORK_LINEAGE_SNAPSHOT_FILE: str = "c000_lineage_snapshot.json"
WORK_ROUND_LOCK_GLOB: str = "c000_round*_lock.json"


class Modality(str, Enum):
    RASTER = "raster"
    SVG = "svg"
    HYBRID = "hybrid"
    MISSING = "missing"


class ContractShape(str, Enum):
    PATH_OBJ = "path_object"
    FLAT_STR = "flat_descriptor"
    ENVELOPE = "envelope"


class RevisionRole(str, Enum):
    ANCESTOR = "ancestor"
    AUTHORITATIVE_BASE = "authoritative_base"
    QUARANTINED_DRAFT = "quarantined_draft"
    INTERMEDIATE_ROUND = "intermediate_round"
    DELIVERED_REVISION = "delivered_revision"


class RasterOpKind(str, Enum):
    TRANSPLANT = "transplant"
    RECOLOR = "recolor"
    MATERIAL = "material"
    SHAPE = "shape"
    ERASE = "erase"
    LABEL = "label"
    ARROW = "arrow"


class SvgOpKind(str, Enum):
    REPLACE_TEXT = "replace_text"
    SET_ATTR = "set_attr"
    REPLACE_STYLE = "replace_style"
    REPLACE_NODE = "replace_node"


@dataclass(frozen=True, slots=True)
class RectBox:
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def width(self) -> int:
        return max(0, self.x1 - self.x0)

    @property
    def height(self) -> int:
        return max(0, self.y1 - self.y0)

    @property
    def area(self) -> int:
        return self.width * self.height

    def as_list(self) -> list[int]:
        return [self.x0, self.y0, self.x1, self.y1]

    def clamp(self, canvas_w: int, canvas_h: int) -> RectBox:
        lo_x: int = max(0, min(self.x0, self.x1))
        hi_x: int = min(canvas_w, max(self.x0, self.x1))
        lo_y: int = max(0, min(self.y0, self.y1))
        hi_y: int = min(canvas_h, max(self.y0, self.y1))
        return RectBox(lo_x, lo_y, hi_x, hi_y)

    def scale_to(self, src_size: tuple[int, int], dst_size: tuple[int, int]) -> RectBox:
        sw: int = max(1, src_size[0])
        sh: int = max(1, src_size[1])
        dw: int = max(1, dst_size[0])
        dh: int = max(1, dst_size[1])
        sx: float = dw / float(sw)
        sy: float = dh / float(sh)
        return RectBox(
            int(round(self.x0 * sx)),
            int(round(self.y0 * sy)),
            int(round(self.x1 * sx)),
            int(round(self.y1 * sy)),
        ).clamp(dw, dh)

    def intersects(self, other: RectBox) -> bool:
        return (
            self.x0 < other.x1
            and self.x1 > other.x0
            and self.y0 < other.y1
            and self.y1 > other.y0
        )

    @classmethod
    def from_raw(
        cls,
        raw: Any,
        canvas_w: int = 0,
        canvas_h: int = 0,
    ) -> RectBox | None:
        coords: list[float] | None = None
        match raw:
            case [a, b, c, d] | (a, b, c, d):
                try:
                    coords = [float(a), float(b), float(c), float(d)]
                except (TypeError, ValueError):
                    return None
            case {"x0": a, "y0": b, "x1": c, "y1": d}:
                try:
                    coords = [float(a), float(b), float(c), float(d)]
                except (TypeError, ValueError):
                    return None
            case {"x": a, "y": b, "w": w, "h": h}:
                try:
                    coords = [float(a), float(b), float(a) + float(w), float(b) + float(h)]
                except (TypeError, ValueError):
                    return None
            case {"rect": inner} | {"bbox": inner} | {"box": inner} | {"norm_bbox": inner}:
                return cls.from_raw(inner, canvas_w=canvas_w, canvas_h=canvas_h)
            case str() as txt:
                nums: list[str] = re.findall(r"-?\d+(?:\.\d+)?", txt)
                if len(nums) >= 4:
                    coords = [float(n) for n in nums[:4]]
            case _:
                return None

        if not coords:
            return None
        is_normalized: bool = (
            canvas_w > 0
            and canvas_h > 0
            and all(0.0 <= v <= 1.0001 for v in coords)
            and (coords[2] - coords[0] <= 1.0001)
            and (coords[3] - coords[1] <= 1.0001)
        )
        if is_normalized:
            box = cls(
                int(round(coords[0] * canvas_w)),
                int(round(coords[1] * canvas_h)),
                int(round(coords[2] * canvas_w)),
                int(round(coords[3] * canvas_h)),
            )
        else:
            box = cls(
                int(round(coords[0])),
                int(round(coords[1])),
                int(round(coords[2])),
                int(round(coords[3])),
            )
        return box.clamp(canvas_w, canvas_h) if (canvas_w > 0 and canvas_h > 0) else box


@dataclass(frozen=True, slots=True)
class AncestorArtifact:
    version_label: str
    filename: str
    sha256: str
    path: Path


@dataclass(frozen=True, slots=True)
class QuarantinedArtifact:
    dag_id: str
    version_label: str
    filename: str
    sha256: str
    reason: str


@dataclass(frozen=True, slots=True)
class RuntimeCapability:
    detected_in_env: bool = False
    detected_tools: tuple[str, ...] = ()
    resources_excerpt: tuple[str, ...] = ()
    redacted_env_hints: tuple[str, ...] = ()

    @property
    def native_imggen_ready(self) -> bool:
        return self.detected_in_env


@dataclass(frozen=True, slots=True)
class UneditedMaskSpec:
    case_id: str
    modality: str
    base_version: str
    base_file: str
    base_size: tuple[int, int]
    editable_rects: tuple[RectBox, ...] = ()
    protected_rects: tuple[RectBox, ...] = ()
    prior_inherited_rects: tuple[RectBox, ...] = ()
    protected_ids: tuple[str, ...] = ()
    mask_png_file: str | None = None
    mask_sha256: str = ""
    locked_pixels: int = 0
    editable_pixels: int = 0
    locked_ratio: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "revision_vault.c000_mask_spec.v4",
            "case_id": self.case_id,
            "modality": self.modality,
            "base_version": self.base_version,
            "base_file": self.base_file,
            "base_size": list(self.base_size),
            "editable_rects": [r.as_list() for r in self.editable_rects],
            "protected_rects": [r.as_list() for r in self.protected_rects],
            "prior_inherited_rects": [r.as_list() for r in self.prior_inherited_rects],
            "protected_ids": list(self.protected_ids),
            "unedited_mask_png": self.mask_png_file,
            "unedited_mask_sha256": self.mask_sha256,
            "locked_pixels": self.locked_pixels,
            "editable_pixels": self.editable_pixels,
            "locked_ratio": round(self.locked_ratio, 6),
        }


@dataclass(frozen=True, slots=True)
class ContractBinding:
    key: str
    filename: str
    shape: ContractShape
    required: bool
    role: str


@dataclass(frozen=True, slots=True)
class CaseBlueprint:
    case_id: str
    title: str
    topology_tag: str
    input_dir: Path
    case_file: Path | None
    modality: Modality
    base_version: str
    base_raster: Path | None
    base_svg: Path | None
    base_size: tuple[int, int]
    reference_raster: Path | None
    reference_size: tuple[int, int]
    historical_rollback: bool
    ancestors: tuple[AncestorArtifact, ...] = ()
    quarantined: tuple[QuarantinedArtifact, ...] = ()
    confirmed_prior_edits: tuple[str, ...] = ()
    protected_regions: tuple[RectBox, ...] = ()
    inferred_prior_regions: tuple[RectBox, ...] = ()
    protected_ids: tuple[str, ...] = ()
    allowed_operations: tuple[str, ...] = ()
    forbidden_operations: tuple[str, ...] = ()
    planned_raster_ops: tuple[dict[str, Any], ...] = ()
    planned_svg_ops: tuple[dict[str, Any], ...] = ()
    output_contract: Mapping[str, Any] = field(default_factory=dict)
    contract_bindings: tuple[ContractBinding, ...] = ()
    task_text: str = ""
    runtime_cap: RuntimeCapability = field(default_factory=RuntimeCapability)
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RasterLockReport:
    base_size: tuple[int, int]
    output_size: tuple[int, int]
    output_mode: str
    dpi: tuple[float, float]
    exact_size_matched: bool
    letterbox_trimmed: bool
    alignment_shift: tuple[int, int]
    edit_rects: tuple[RectBox, ...]
    protected_rects: tuple[RectBox, ...]
    prior_inherited_rects: tuple[RectBox, ...]
    target_changed_pixels: int
    outside_changed_pixels: int
    protected_changed_pixels: int
    prior_inherited_changed_pixels: int
    untouched_ssim: float
    untouched_psnr_db: str | float
    untouched_mae: float
    target_mean_delta_e76: float
    target_p50_delta_e76: float
    target_p95_delta_e76: float
    lock_mode: str
    output_sha256: str
    measured_from_disk: bool = False
    applied_ops: tuple[dict[str, Any], ...] = ()
    unedited_mask_sha256: str = ""
    nonblank_rgb_300dpi: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_size": list(self.base_size),
            "output_size": list(self.output_size),
            "output_mode": self.output_mode,
            "dpi": [round(self.dpi[0], 1), round(self.dpi[1], 1)],
            "exact_size_matched": self.exact_size_matched,
            "letterbox_trimmed": self.letterbox_trimmed,
            "alignment_shift": list(self.alignment_shift),
            "edit_rects": [r.as_list() for r in self.edit_rects],
            "protected_rects": [r.as_list() for r in self.protected_rects],
            "prior_inherited_rects": [r.as_list() for r in self.prior_inherited_rects],
            "target_changed_pixels": self.target_changed_pixels,
            "outside_changed_pixels": self.outside_changed_pixels,
            "protected_changed_pixels": self.protected_changed_pixels,
            "prior_inherited_changed_pixels": self.prior_inherited_changed_pixels,
            "untouched_ssim": round(self.untouched_ssim, 6),
            "untouched_psnr_db": self.untouched_psnr_db,
            "untouched_mae": round(self.untouched_mae, 6),
            "target_mean_delta_e76": round(self.target_mean_delta_e76, 3),
            "target_p50_delta_e76": round(self.target_p50_delta_e76, 3),
            "target_p95_delta_e76": round(self.target_p95_delta_e76, 3),
            "lock_mode": self.lock_mode,
            "sha256": self.output_sha256,
            "unedited_mask_sha256": self.unedited_mask_sha256,
            "nonblank_rgb_300dpi": self.nonblank_rgb_300dpi,
            "measured_from_disk": self.measured_from_disk,
            "applied_ops": list(self.applied_ops),
        }


@dataclass(frozen=True, slots=True)
class SvgSurgeryReport:
    parent_version: str
    delivered_version: str
    parent_archive_file: str
    edited_svg_file: str
    parent_sha256: str
    edited_sha256: str
    applied_edits: tuple[dict[str, Any], ...]
    refused_edits: tuple[dict[str, Any], ...]
    changed_element_ids: tuple[str, ...]
    removed_elements: tuple[str, ...]
    unexpected_mutations: tuple[str, ...]
    byte_preservation_ratio: float
    untouched_bytes_sha256: str
    untouched_nodes_before_sha256: str
    untouched_nodes_after_sha256: str
    untouched_nodes_bit_exact: bool
    parent_preserved_exact: bool
    raster_backend: str
    preserved_element_ids: tuple[str, ...] = ()
    protected_node_snapshots: tuple[str, ...] = ()
    edit_boxes: tuple[RectBox, ...] = ()
    protected_boxes: tuple[RectBox, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "modality": Modality.SVG.value,
            "parent_version": self.parent_version,
            "delivered_version": self.delivered_version,
            "new_version": self.delivered_version,
            "parent_archive_file": self.parent_archive_file,
            "edited_svg": self.edited_svg_file,
            "parent_sha256": self.parent_sha256,
            "edited_sha256": self.edited_sha256,
            "applied_edits": list(self.applied_edits),
            "refused_edits": list(self.refused_edits),
            "changed_element_ids": list(self.changed_element_ids),
            "preserved_element_ids": list(self.preserved_element_ids),
            "preserved_count": len(self.preserved_element_ids),
            "deleted_nodes": len(self.removed_elements),
            "unexpected_mutations": len(self.unexpected_mutations),
            "byte_preservation_ratio": round(self.byte_preservation_ratio, 6),
            "untouched_bytes_sha256": self.untouched_bytes_sha256,
            "untouched_nodes_before_sha256": self.untouched_nodes_before_sha256,
            "untouched_nodes_after_sha256": self.untouched_nodes_after_sha256,
            "untouched_nodes_bit_exact": self.untouched_nodes_bit_exact,
            "parent_preserved_exact": self.parent_preserved_exact,
            "raster_backend": self.raster_backend,
            "diff_report": {
                "changed_element_ids": list(self.changed_element_ids),
                "preserved_element_ids": list(self.preserved_element_ids),
                "preserved_count": len(self.preserved_element_ids),
                "removed": list(self.removed_elements),
                "unexpected_mutations": list(self.unexpected_mutations),
                "byte_preservation_ratio": round(self.byte_preservation_ratio, 6),
                "untouched_bytes_sha256": self.untouched_bytes_sha256,
                "untouched_nodes_before_sha256": self.untouched_nodes_before_sha256,
                "untouched_nodes_after_sha256": self.untouched_nodes_after_sha256,
            },
            "version_record": {
                "parent_version": self.parent_version,
                "delivered_version": self.delivered_version,
                "parent_archive_file": self.parent_archive_file,
                "parent_sha256": self.parent_sha256,
                "edited_sha256": self.edited_sha256,
                "parent_preserved_exact": self.parent_preserved_exact,
            },
            "unchanged_element_hash": self.untouched_nodes_after_sha256,
            "edit_boxes": [b.as_list() for b in self.edit_boxes],
            "protected_boxes": [b.as_list() for b in self.protected_boxes],
        }


class DigestVault:
    """Stateless SHA-256 helpers."""

    @staticmethod
    def bytes_digest(raw: bytes) -> str:
        return hashlib.sha256(raw).hexdigest()

    @staticmethod
    def text_digest(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @staticmethod
    def file_digest(path: Path) -> str:
        hasher = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(65536):
                hasher.update(chunk)
        return hasher.hexdigest()


class PathSanitizer:
    """Scrubs host paths and enforces pure basenames for provenance records."""

    _WIN_DRIVE_RE: re.Pattern[str] = re.compile(r"[A-Za-z]:\\[^\s\"'`<>|]+")
    _UNIX_HOME_RE: re.Pattern[str] = re.compile(r"/(?:Users|home|mnt|private/var)/[^\s\"'`<>|]+")
    _TEMP_HOST_RE: re.Pattern[str] = re.compile(r"(?:_xneon_scratch|AppData\\Local\\Temp)[^\s\"'`<>|]*", re.I)

    @classmethod
    def pure_name(cls, raw: Path | str | None) -> str:
        if raw is None:
            return ""
        text: str = str(raw).strip().replace("\\", "/")
        if not text:
            return ""
        parts: list[str] = [seg for seg in text.split("/") if seg]
        return parts[-1] if parts else ""

    @classmethod
    def scrub_string(cls, text: str) -> str:
        cleaned: str = cls._WIN_DRIVE_RE.sub(lambda m: cls.pure_name(m.group(0)), text)
        cleaned = cls._UNIX_HOME_RE.sub(lambda m: cls.pure_name(m.group(0)), cleaned)
        cleaned = cls._TEMP_HOST_RE.sub("workspace", cleaned)
        return cleaned

    @classmethod
    def scrub_tree(cls, node: Any) -> Any:
        match node:
            case str():
                return cls.scrub_string(node)
            case Path():
                return cls.pure_name(node)
            case dict():
                return {str(k): cls.scrub_tree(v) for k, v in node.items()}
            case list():
                return [cls.scrub_tree(item) for item in node]
            case tuple():
                return [cls.scrub_tree(item) for item in node]
            case _:
                return node


class JsonCodec:
    """Three-state tolerant JSON reader and compact writer."""

    @staticmethod
    def read_tolerant(path: Path) -> tuple[Any, str | None]:
        if not path.is_file():
            return None, f"missing_file:{path.name}"
        try:
            size_b: int = path.stat().st_size
        except OSError:
            return None, f"unreadable_stat:{path.name}"
        if size_b == 0:
            return None, f"empty_file:{path.name}"
        if size_b > MAX_INPUT_JSON_BYTES:
            return None, f"oversized_json:{path.name}:{size_b}"
        try:
            raw_txt: str = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None, f"io_error:{path.name}"
        if not raw_txt:
            return None, f"blank_json:{path.name}"
        try:
            parsed: Any = json.loads(raw_txt)
        except json.JSONDecodeError as err:
            return None, f"corrupt_json:{path.name}:line_{err.lineno}"
        return parsed, None

    @staticmethod
    def write_json(path: Path, payload: Any, *, compact: bool = True) -> int:
        path.parent.mkdir(parents=True, exist_ok=True)
        sanitized: Any = PathSanitizer.scrub_tree(payload)
        encoded: str = (
            json.dumps(sanitized, ensure_ascii=False, separators=(",", ":"))
            if compact
            else json.dumps(sanitized, ensure_ascii=False, indent=2)
        ) + "\n"
        raw: bytes = encoded.encode("utf-8")
        path.write_bytes(raw)
        return len(raw)


def dedupe_ordered(items: Iterable[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    ordered: list[str] = []
    for elem in items:
        norm: str = str(elem).strip()
        if norm and norm not in seen:
            seen.add(norm)
            ordered.append(norm)
    return tuple(ordered)


def parse_version_number(label: str) -> int:
    hit = re.search(r"(\d+)", label or "")
    return int(hit.group(1)) if hit else 1


def format_quarantine_dag_id(stem_or_ver: str) -> str:
    slug: str = re.sub(r"[^a-zA-Z0-9]+", "-", (stem_or_ver or "draft").strip().lower()).strip("-")
    if not slug:
        slug = "draft"
    if slug.endswith("-quarantined"):
        return slug
    if "draft" in slug or "reject" in slug or "abandon" in slug:
        return f"{slug}-quarantined"
    return f"{slug}-draft-quarantined"


def filter_rects_not_overlapping(
    candidates: Sequence[RectBox],
    excluded: Sequence[RectBox],
) -> tuple[RectBox, ...]:
    return tuple(
        box
        for box in candidates
        if box.area > 0 and not any(box.intersects(ex) for ex in excluded)
    )
