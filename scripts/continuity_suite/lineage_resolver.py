#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Authoritative version lineage resolution, rollback precedence, and runtime discovery."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

try:
    from PIL import Image
except ImportError:  # pragma: no cover - stdlib fallback handles PNG/JPEG headers
    Image = None  # type: ignore[assignment]

try:
    import yaml  # type: ignore[import-untyped]
except ImportError:
    yaml = None


# ---------------------------------------------------------------------------
# Immutable / structured records
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VersionEntry:
    """Single node inside a figure's version lineage graph."""

    version_id: str
    file_path: str
    parent_id: str | None = None
    state: str = "unknown"  # confirmed | active | draft | rejected | archived | unknown
    round_index: int = 0
    note: str = ""
    confirmed_edits: tuple[str, ...] = ()
    protected_zones: tuple[dict[str, Any], ...] = ()
    sha256: str = ""
    exists: bool = False


@dataclass(frozen=True)
class AssetDescriptor:
    """Physical attributes of a raster or vector figure asset on disk."""

    role: str  # base | reference | candidate | svg_base
    path: str
    modality: str  # raster | svg | unknown
    width: int
    height: int
    mode: str
    dpi_x: float
    dpi_y: float
    byte_size: int
    sha256: str


@dataclass(frozen=True)
class CrossResolutionBridge:
    """Coordinate transform bridging reference asset space and base canvas space."""

    base_width: int
    base_height: int
    ref_width: int
    ref_height: int
    scale_x: float
    scale_y: float
    aspect_delta: float
    same_aspect: bool

    def ref_box_to_base(self, box: list[float]) -> list[int]:
        x0, y0, x1, y1 = box
        return [
            max(0, min(self.base_width, int(round(x0 * self.scale_x)))),
            max(0, min(self.base_height, int(round(y0 * self.scale_y)))),
            max(0, min(self.base_width, int(round(x1 * self.scale_x)))),
            max(0, min(self.base_height, int(round(y1 * self.scale_y)))),
        ]

    def base_box_to_ref(self, box: list[float]) -> list[int]:
        if self.scale_x <= 0 or self.scale_y <= 0:
            return [0, 0, self.ref_width, self.ref_height]
        x0, y0, x1, y1 = box
        return [
            max(0, min(self.ref_width, int(round(x0 / self.scale_x)))),
            max(0, min(self.ref_height, int(round(y0 / self.scale_y)))),
            max(0, min(self.ref_width, int(round(x1 / self.scale_x)))),
            max(0, min(self.ref_height, int(round(y1 / self.scale_y)))),
        ]


@dataclass
class RuntimeDiscovery:
    """Zero-blindfold, secret-redacted inventory of container tools and image-gen signals."""

    native_imggen_detected: bool = False
    agent_tool_check_required: bool = True
    native_signals: list[str] = field(default_factory=list)
    yaml_scanned: list[str] = field(default_factory=list)
    common_entries: list[str] = field(default_factory=list)
    relevant_env_keys: list[str] = field(default_factory=list)
    python_libs: dict[str, bool] = field(default_factory=dict)
    cli_binaries: dict[str, bool] = field(default_factory=dict)


@dataclass
class LineageBundle:
    """Resolved input contract, version decision, spatial scope, and runtime capability."""

    case_id: str
    title: str
    modality: str  # raster | svg | missing
    selected_version: str
    rollback_triggered: bool
    rollback_reason: str
    base_asset: AssetDescriptor | None
    reference_asset: AssetDescriptor | None
    versions: list[VersionEntry] = field(default_factory=list)
    confirmed_prior_edits: list[str] = field(default_factory=list)
    protected_regions: list[dict[str, Any]] = field(default_factory=list)
    protected_ids: list[str] = field(default_factory=list)
    target_regions: list[dict[str, Any]] = field(default_factory=list)
    capability_scope: dict[str, Any] = field(default_factory=dict)
    output_contract: dict[str, Any] = field(default_factory=dict)
    task_text: str = ""
    cross_res: CrossResolutionBridge | None = None
    runtime: RuntimeDiscovery = field(default_factory=RuntimeDiscovery)
    recommended_path: str = "insufficient_input"
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["task_excerpt"] = self.task_text[:800]
        payload.pop("task_text", None)
        return payload


# ---------------------------------------------------------------------------
# Hashing and asset inspection helpers
# ---------------------------------------------------------------------------


def compute_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def sanitize_display_path(raw: str | Path | None, prefix: str = "") -> str:
    """Returns sandbox-safe path without host drive letters or local temp directories."""
    if not raw:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    if s.startswith(("/input/", "/app/output/", "/app/work/", "/skills/")):
        return s
    name = Path(s).name
    return f"{prefix}/{name}" if prefix else name


class AssetInspector:
    """Reads raster/SVG dimensions and metadata safely with pure-stdlib fallbacks."""

    RASTER_EXTS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp"}

    @classmethod
    def inspect(cls, path: Path, role: str) -> AssetDescriptor | None:
        if not path.is_file():
            return None
        byte_size = path.stat().st_size
        if byte_size <= 0:
            return None
        sha = compute_file_sha256(path)
        ext = path.suffix.lower()

        if ext == ".svg":
            w, h = cls._read_svg_dimensions(path)
            return AssetDescriptor(
                role=role,
                path=str(path),
                modality="svg",
                width=w,
                height=h,
                mode="SVG",
                dpi_x=300.0,
                dpi_y=300.0,
                byte_size=byte_size,
                sha256=sha,
            )

        if ext in cls.RASTER_EXTS:
            w, h, mode, dx, dy = cls._read_raster_dimensions(path)
            if w <= 0 or h <= 0:
                return None
            return AssetDescriptor(
                role=role,
                path=str(path),
                modality="raster",
                width=w,
                height=h,
                mode=mode,
                dpi_x=dx,
                dpi_y=dy,
                byte_size=byte_size,
                sha256=sha,
            )

        return None

    @staticmethod
    def _read_svg_dimensions(path: Path) -> tuple[int, int]:
        try:
            root = ET.fromstring(path.read_text(encoding="utf-8", errors="replace"))
        except ET.ParseError:
            return (0, 0)
        vb = (root.attrib.get("viewBox") or "").replace(",", " ").split()
        if len(vb) == 4:
            try:
                return (max(1, int(round(float(vb[2])))), max(1, int(round(float(vb[3])))))
            except ValueError:
                pass

        def _parse_len(raw: str | None) -> int:
            if not raw:
                return 0
            m = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", raw)
            return max(0, int(round(float(m.group(1))))) if m else 0

        w = _parse_len(root.attrib.get("width"))
        h = _parse_len(root.attrib.get("height"))
        return (w or 1000, h or 700)

    @classmethod
    def _read_raster_dimensions(cls, path: Path) -> tuple[int, int, str, float, float]:
        if Image is not None:
            try:
                with Image.open(path) as img:
                    w, h = img.size
                    mode = str(img.mode)
                    dpi_val = img.info.get("dpi")
                    if isinstance(dpi_val, (tuple, list)) and len(dpi_val) >= 2:
                        dx, dy = float(dpi_val[0]), float(dpi_val[1])
                    else:
                        dx, dy = 96.0, 96.0
                    return (int(w), int(h), mode, dx, dy)
            except Exception:
                return (0, 0, "CORRUPT", 0.0, 0.0)
        # Pure-stdlib PNG header parser fallback
        head = path.read_bytes()[:64]
        if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
            w, h = struct.unpack(">II", head[16:24])
            return (int(w), int(h), "RGB", 96.0, 96.0)
        return (0, 0, "UNKNOWN", 0.0, 0.0)


# ---------------------------------------------------------------------------
# Redacted runtime resource probe (never exposes secret values)
# ---------------------------------------------------------------------------


class RuntimeResourceScanner:
    """Probes Harbor environment manifests, common helpers, and safe env key names."""

    YAML_CANDIDATES = (
        Path("/app/environment/resources.yaml"),
        Path("/environment/resources.yaml"),
        Path("/input/environment/resources.yaml"),
        Path("/workspace/environment/resources.yaml"),
    )
    COMMON_DIRS = (
        Path("/app/environment/common"),
        Path("/environment/common"),
        Path("/workspace/environment/common"),
    )
    IMGGEN_PATTERN = re.compile(
        r"(image[_\-\s]?(?:gen|edit|model|api|tool)|generate_image|edit_image|"
        r"inpaint|seedream|imagen|dall[\-\s]?e|gpt-image|gemini[\w\-.]*image|"
        r"qwen[\w\-.]*image|wanx|flux|nano[\-_]?banana|multimodal[_\-]?image)",
        re.IGNORECASE,
    )
    ENV_KEY_PATTERN = re.compile(
        r"(IMAGE|IMG|IMGGEN|VISION|EDIT|GENAI|GEMINI|OPENAI|FLUX|SEEDREAM|DALLE|WANX|QWEN|MODEL|API_BASE|ENDPOINT)",
        re.IGNORECASE,
    )
    SECRET_SCRUB_RE = re.compile(
        r"(?i)((?:api[_\-]?key|token|secret|password|authorization|bearer)\s*[:=]\s*)([^\s'\",;]+)"
    )

    @classmethod
    def scan(
        cls,
        extra_yaml_paths: list[Path] | None = None,
        extra_common_dirs: list[Path] | None = None,
        native_hint: bool = False,
    ) -> RuntimeDiscovery:
        report = RuntimeDiscovery()
        if native_hint:
            report.native_imggen_detected = True
            report.native_signals.append("caller_flag:native_available")

        yamls = list(cls.YAML_CANDIDATES) + list(extra_yaml_paths or [])
        seen_paths: set[str] = set()
        for yp in yamls:
            key = str(yp)
            if key in seen_paths or not yp.is_file():
                continue
            seen_paths.add(key)
            report.yaml_scanned.append(key)
            try:
                raw_txt = yp.read_text(encoding="utf-8", errors="replace")[:32768]
            except OSError:
                continue
            scrubbed = cls._scrub_secrets(raw_txt)
            for match in cls.IMGGEN_PATTERN.finditer(scrubbed):
                sig = f"yaml:{yp.name}:{match.group(0).lower()}"
                if sig not in report.native_signals:
                    report.native_signals.append(sig)
                    report.native_imggen_detected = True

        commons = list(cls.COMMON_DIRS) + list(extra_common_dirs or [])
        seen_common: set[str] = set()
        for cdir in commons:
            if not cdir.is_dir():
                continue
            for item in sorted(cdir.iterdir())[:40]:
                label = f"{cdir.as_posix()}/{item.name}"
                if label in seen_common:
                    continue
                seen_common.add(label)
                report.common_entries.append(label)
                if cls.IMGGEN_PATTERN.search(item.name):
                    sig = f"common_file:{item.name}"
                    if sig not in report.native_signals:
                        report.native_signals.append(sig)
                        report.native_imggen_detected = True
                elif item.is_file() and item.suffix.lower() in {".py", ".yaml", ".yml", ".json", ".md", ".sh"}:
                    try:
                        snippet = cls._scrub_secrets(item.read_text(encoding="utf-8", errors="replace")[:8192])
                    except OSError:
                        snippet = ""
                    hit = cls.IMGGEN_PATTERN.search(snippet)
                    if hit:
                        sig = f"common_ref:{item.name}:{hit.group(0).lower()}"
                        if sig not in report.native_signals:
                            report.native_signals.append(sig)
                            report.native_imggen_detected = True

        # Only inspect environment variable NAMES — never read values!
        for env_key in sorted(os.environ.keys()):
            if cls.ENV_KEY_PATTERN.search(env_key):
                report.relevant_env_keys.append(env_key)
                if re.search(r"(IMGGEN|IMAGE_GEN|IMAGE_EDIT|SEEDREAM|DALLE|FLUX|WANX|IMAGEN)", env_key, re.I):
                    sig = f"env_name:{env_key}"
                    if sig not in report.native_signals:
                        report.native_signals.append(sig)
                        report.native_imggen_detected = True

        report.python_libs = cls._probe_python_libs()
        report.cli_binaries = {
            cmd: bool(shutil.which(cmd))
            for cmd in ("rsvg-convert", "inkscape", "gs", "magick", "convert")
        }
        return report

    @classmethod
    def _scrub_secrets(cls, text: str) -> str:
        return cls.SECRET_SCRUB_RE.sub(r"\1<REDACTED>", text)

    @staticmethod
    def _probe_python_libs() -> dict[str, bool]:
        libs: dict[str, bool] = {}
        for mod_name in ("PIL", "numpy", "scipy", "matplotlib", "cairosvg", "fitz", "cv2"):
            try:
                __import__(mod_name)
                libs[mod_name] = True
            except ImportError:
                libs[mod_name] = False
        return libs


# ---------------------------------------------------------------------------
# Lineage resolver & multi-schema version parser
# ---------------------------------------------------------------------------


class LineageResolver:
    """Resolves authoritative base image, historical rollback intent, and protected scope."""

    ROLLBACK_PATTERNS = (
        re.compile(
            r"(?:回退|退回|回到|恢复至|恢复到|切回)[^\n。.;；]{0,26}?(v\d+(?:\.\d+)?|[A-Za-z0-9_\-]+\.(?:png|jpg|jpeg|svg))",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?:基于历史版本|以历史版本|以已确认版本|基于已确认版本|基于|以)\s*(?:已确认(?:版本|底图)?\s*)?(v\d+(?:\.\d+)?|[A-Za-z0-9_\-]+\.(?:png|jpg|jpeg|svg))\s*(?:作为底图|为底图|底图|版本|继续|进行修改|重新修改)?",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?:revert|rollback|roll\s+back|restore|switch\s+back)[^\n.;]{0,28}?\b(v\d+(?:\.\d+)?|[A-Za-z0-9_\-]+\.(?:png|jpg|jpeg|svg))\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?:use\s+base\s+version|based\s+on\s+version|base\s+on)\s+(v\d+(?:\.\d+)?|[A-Za-z0-9_\-]+\.(?:png|jpg|jpeg|svg))",
            re.IGNORECASE,
        ),
    )
    DONOR_CONTEXT_RE = re.compile(
        r"(?:从|提取|复制|替换自|参考|borrow\s+from|copy\s+from|reference)\s*[^\n。.;]{0,20}(?:reference\.png|历史版本|参考图)",
        re.IGNORECASE,
    )
    DRAFT_STATES = {"draft", "rejected", "unconfirmed", "abandoned", "failed", "superseded", "temp"}
    CONFIRMED_STATES = {"confirmed", "approved", "accepted", "locked", "active", "current", "final"}

    def __init__(self, input_dir: Path, case_path: Path | None = None, native_hint: bool = False) -> None:
        self.input_dir = input_dir
        self.case_path = case_path
        self.native_hint = native_hint

    def resolve(self) -> LineageBundle:
        warnings: list[str] = []
        case_data, c_warn = self._load_case_json()
        warnings.extend(c_warn)

        case_id = str(case_data.get("case_id") or case_data.get("id") or "unknown-case")
        title = str(case_data.get("title") or case_data.get("name") or "")
        output_contract = case_data.get("output_contract")
        if not isinstance(output_contract, dict):
            output_contract = {}

        task_text = self._load_task_text(case_data)
        cap_scope = self._load_capability_scope(case_data)
        raw_versions = self._load_versions_payload(case_data)

        versions, meta_selected, meta_protected, meta_edits, meta_prot_ids = self._parse_version_entries(raw_versions)
        rollback_vid, rollback_reason = self._detect_explicit_rollback(task_text, versions)

        base_path, ref_path, selected_vid, rollback_triggered, rb_msg = self._select_base_and_reference(
            versions=versions,
            meta_selected=meta_selected,
            rollback_vid=rollback_vid,
            rollback_reason=rollback_reason,
            case_data=case_data,
            task_text=task_text,
            warnings=warnings,
        )

        base_asset = AssetInspector.inspect(base_path, "base") if base_path else None
        ref_asset = AssetInspector.inspect(ref_path, "reference") if ref_path else None
        if base_path and base_asset is None:
            warnings.append(f"unreadable_or_corrupt_base:{base_path.name}")

        cross_res = self._build_cross_res(base_asset, ref_asset)
        protected_regions = self._collect_regions(
            meta_protected,
            case_data.get("protected_regions"),
            cap_scope.get("protected_regions"),
            cap_scope.get("forbidden_regions"),
        )
        protected_ids = self._collect_id_list(
            meta_prot_ids,
            case_data.get("protected_ids"),
            case_data.get("locked_ids"),
            case_data.get("protected_nodes"),
            cap_scope.get("protected_ids"),
            cap_scope.get("locked_ids"),
            cap_scope.get("protected_nodes"),
        )
        target_regions = self._collect_regions(
            case_data.get("target_regions"),
            case_data.get("edit_regions"),
            cap_scope.get("allowed_regions"),
        )

        confirmed_edits = list(meta_edits)
        for v in versions:
            if v.state in self.CONFIRMED_STATES:
                for note in v.confirmed_edits:
                    if note and note not in confirmed_edits:
                        confirmed_edits.append(note)

        extra_yamls = [self.input_dir / "environment" / "resources.yaml"]
        runtime = RuntimeResourceScanner.scan(extra_yaml_paths=extra_yamls, native_hint=self.native_hint)

        modality = base_asset.modality if base_asset is not None else "missing"
        recommended_path = self._choose_recommended_path(modality, runtime, ref_asset, task_text)

        return LineageBundle(
            case_id=case_id,
            title=title,
            modality=modality,
            selected_version=selected_vid,
            rollback_triggered=rollback_triggered,
            rollback_reason=rb_msg,
            base_asset=base_asset,
            reference_asset=ref_asset,
            versions=versions,
            confirmed_prior_edits=confirmed_edits,
            protected_regions=protected_regions,
            protected_ids=protected_ids,
            target_regions=target_regions,
            capability_scope=cap_scope,
            output_contract=output_contract,
            task_text=task_text,
            cross_res=cross_res,
            runtime=runtime,
            recommended_path=recommended_path,
            warnings=warnings,
        )

    def _load_case_json(self) -> tuple[dict[str, Any], list[str]]:
        warns: list[str] = []
        candidates: list[Path] = []
        if self.case_path is not None:
            candidates.append(self.case_path)
        candidates.append(self.input_dir / "case.json")
        for path in candidates:
            if path.is_file():
                try:
                    obj = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(obj, dict):
                        return obj, warns
                    warns.append(f"case_json_not_object:{path.name}")
                    return {}, warns
                except Exception as exc:
                    warns.append(f"case_json_parse_error:{type(exc).__name__}")
                    return {}, warns
        warns.append("case_json_missing")
        return {}, warns

    def _resolve_input_ref(self, raw_path: str | None) -> Path | None:
        if not raw_path or not isinstance(raw_path, str):
            return None
        cleaned = raw_path.strip()
        if not cleaned:
            return None
        direct = Path(cleaned)
        if direct.is_file():
            return direct
        rel = self.input_dir / cleaned
        if rel.is_file():
            return rel
        by_name = self.input_dir / Path(cleaned).name
        if by_name.is_file():
            return by_name
        return None

    def _load_task_text(self, case_data: dict[str, Any]) -> str:
        chunks: list[str] = []
        for field_name in ("task_file", "instruction_file"):
            p = self._resolve_input_ref(case_data.get(field_name))
            if p and p.is_file():
                chunks.append(p.read_text(encoding="utf-8", errors="replace"))
        if not chunks:
            default_md = self.input_dir / "task.md"
            if default_md.is_file():
                chunks.append(default_md.read_text(encoding="utf-8", errors="replace"))
        for key in ("task_instruction", "prompt", "instruction", "description"):
            val = case_data.get(key)
            if isinstance(val, str) and val.strip():
                chunks.append(val.strip())
        return "\n\n".join(chunks).strip()

    def _load_capability_scope(self, case_data: dict[str, Any]) -> dict[str, Any]:
        scope_val = case_data.get("capability_scope")
        if isinstance(scope_val, dict):
            return scope_val
        p = self._resolve_input_ref(scope_val if isinstance(scope_val, str) else "capability_scope.json")
        if p and p.is_file():
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(obj, dict):
                    return obj
            except Exception:
                return {}
        return {}

    def _load_versions_payload(self, case_data: dict[str, Any]) -> Any:
        if isinstance(case_data.get("versions"), (dict, list)):
            return case_data["versions"]
        for cand in ("versions.json", "version_history.json", "lineage.json"):
            p = self._resolve_input_ref(cand)
            if p and p.is_file():
                try:
                    return json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    return None
        for entry in case_data.get("input_files") or []:
            raw = entry.get("path") if isinstance(entry, dict) else str(entry)
            if "version" in Path(raw).name.lower() and raw.lower().endswith(".json"):
                p = self._resolve_input_ref(raw)
                if p and p.is_file():
                    try:
                        return json.loads(p.read_text(encoding="utf-8"))
                    except Exception:
                        return None
        return None

    @staticmethod
    def _collect_id_list(*sources: Any) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for src in sources:
            if isinstance(src, str):
                items = [s.strip() for s in src.split(",")]
            elif isinstance(src, (list, tuple, set)):
                items = [str(x).strip() for x in src]
            else:
                continue
            for item in items:
                clean = item.lstrip("#")
                if clean and clean not in seen:
                    seen.add(clean)
                    out.append(clean)
        return out

    def _parse_version_entries(
        self, payload: Any
    ) -> tuple[list[VersionEntry], str, list[dict[str, Any]], list[str], list[str]]:
        entries: list[VersionEntry] = []
        meta_selected = ""
        meta_protected: list[dict[str, Any]] = []
        meta_edits: list[str] = []
        meta_prot_ids: list[str] = []

        if payload is None:
            return entries, meta_selected, meta_protected, meta_edits, meta_prot_ids

        raw_items: list[tuple[str, Any]] = []
        if isinstance(payload, list):
            for idx, item in enumerate(payload, start=1):
                if isinstance(item, dict):
                    vid = str(item.get("version") or item.get("version_id") or item.get("id") or f"v{idx}")
                    raw_items.append((vid, item))
        elif isinstance(payload, dict):
            for key in ("selected_version", "target_base_version", "base_version", "current_version", "active_version", "latest_confirmed"):
                val = payload.get(key)
                if isinstance(val, str) and val.strip() and not meta_selected:
                    meta_selected = val.strip()
            if isinstance(payload.get("protected_regions"), list):
                meta_protected.extend(r for r in payload["protected_regions"] if isinstance(r, dict))
            if isinstance(payload.get("confirmed_edits"), list):
                meta_edits.extend(str(x) for x in payload["confirmed_edits"] if str(x).strip())
            meta_prot_ids.extend(
                self._collect_id_list(
                    payload.get("protected_ids"),
                    payload.get("locked_ids"),
                    payload.get("immutable_ids"),
                    payload.get("protected_nodes"),
                )
            )

            container = None
            for list_key in ("versions", "history", "lineage", "items", "rounds"):
                if isinstance(payload.get(list_key), (list, dict)):
                    container = payload[list_key]
                    break
            if isinstance(container, list):
                for idx, item in enumerate(container, start=1):
                    if isinstance(item, dict):
                        vid = str(item.get("version") or item.get("version_id") or item.get("id") or f"v{idx}")
                        raw_items.append((vid, item))
            elif isinstance(container, dict):
                for vid, val in container.items():
                    raw_items.append((str(vid), val))
            else:
                # Handle flat schema: {"current_version": "v2", "current_image": "fig_v2.png", "reference_image": "..."}
                flat_base_keys = ("current_image", "base_image", "current_file", "base_file", "active_image", "file", "path", "image")
                flat_ref_keys = ("reference_image", "reference_file", "ref_image", "donor_image", "historical_image", "previous_image")
                consumed_flat: set[str] = set()
                for fk in flat_base_keys:
                    fv = payload.get(fk)
                    if isinstance(fv, str) and fv.strip():
                        bound_vid = meta_selected or "v1"
                        raw_items.append((bound_vid, {"file": fv.strip(), "status": "active", "is_current": True}))
                        consumed_flat.add(fk)
                        break
                for rk in flat_ref_keys:
                    rv = payload.get(rk)
                    if isinstance(rv, str) and rv.strip():
                        ref_vid = str(payload.get("reference_version") or "reference")
                        raw_items.append((ref_vid, {"file": rv.strip(), "status": "confirmed", "note": "reference_donor"}))
                        consumed_flat.add(rk)
                        break

                skip_keys = {
                    "selected_version", "target_base_version", "base_version", "current_version",
                    "active_version", "latest_confirmed", "reference_version", "parent_version",
                    "protected_regions", "protected_ids", "locked_ids", "immutable_ids", "protected_nodes",
                    "confirmed_edits", "notes", "schema", "case_id", "round",
                } | consumed_flat | set(flat_base_keys) | set(flat_ref_keys)
                for k, v in payload.items():
                    if k in skip_keys:
                        continue
                    if isinstance(v, (str, dict)):
                        raw_items.append((str(k), v))

        for idx, (vid, item) in enumerate(raw_items, start=1):
            if isinstance(item, str):
                resolved = self._resolve_input_ref(item)
                state = "active" if vid.lower() in {"current", "base", "active"} else "confirmed"
                entries.append(
                    VersionEntry(
                        version_id=vid,
                        file_path=str(resolved) if resolved else item,
                        state=state,
                        round_index=idx,
                        sha256=compute_file_sha256(resolved) if resolved else "",
                        exists=bool(resolved),
                    )
                )
            elif isinstance(item, dict):
                raw_fp = (
                    item.get("file")
                    or item.get("path")
                    or item.get("image")
                    or item.get("asset")
                    or item.get("filename")
                    or ""
                )
                resolved = self._resolve_input_ref(str(raw_fp))
                raw_state = str(item.get("status") or item.get("state") or "").strip().lower()
                if not raw_state:
                    if item.get("rejected"):
                        raw_state = "rejected"
                    elif item.get("draft"):
                        raw_state = "draft"
                    elif item.get("is_current") or item.get("selected"):
                        raw_state = "active"
                    elif item.get("confirmed") is True:
                        raw_state = "confirmed"
                    else:
                        raw_state = "confirmed"
                if (item.get("is_current") or item.get("selected")) and not meta_selected:
                    meta_selected = vid
                edits_raw = item.get("confirmed_edits") or item.get("changes") or item.get("edits") or []
                if isinstance(edits_raw, str):
                    edits_tuple = (edits_raw,)
                elif isinstance(edits_raw, list):
                    edits_tuple = tuple(str(e) for e in edits_raw if str(e).strip())
                else:
                    edits_tuple = ()
                pzones = tuple(z for z in (item.get("protected_regions") or []) if isinstance(z, dict))
                meta_prot_ids.extend(
                    self._collect_id_list(item.get("protected_ids"), item.get("locked_ids"), item.get("protected_nodes"))
                )
                entries.append(
                    VersionEntry(
                        version_id=vid,
                        file_path=str(resolved) if resolved else str(raw_fp),
                        parent_id=str(item["parent"]) if item.get("parent") else None,
                        state=raw_state,
                        round_index=int(item.get("round") or idx),
                        note=str(item.get("note") or item.get("summary") or item.get("description") or ""),
                        confirmed_edits=edits_tuple,
                        protected_zones=pzones,
                        sha256=compute_file_sha256(resolved) if resolved else "",
                        exists=bool(resolved),
                    )
                )
                meta_protected.extend(pzones)
        return entries, meta_selected, meta_protected, meta_edits, self._collect_id_list(meta_prot_ids)

    @staticmethod
    def _clean_reason_text(raw: str) -> str:
        """Removes control characters and raw markdown punctuation from reason snippets."""
        cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", raw or "")
        cleaned = re.sub(r"[*`#：:）()（）]+", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned[:48]

    def _detect_explicit_rollback(
        self, task_text: str, versions: list[VersionEntry]
    ) -> tuple[str, str]:
        if not task_text:
            return ("", "")
        vid_map = {v.version_id.lower(): v.version_id for v in versions}
        file_map = {Path(v.file_path).name.lower(): v.version_id for v in versions if v.file_path}
        for pat in self.ROLLBACK_PATTERNS:
            for m in pat.finditer(task_text):
                token = m.group(1).strip().lower()
                # Guard against misreading "从历史版本 reference.png 提取图例" as full-canvas rollback
                window = task_text[max(0, m.start() - 18) : min(len(task_text), m.end() + 26)]
                if "提取" in window or "图例来源" in window or "参考图" in window:
                    continue
                snippet = self._clean_reason_text(m.group(0))
                if token in vid_map:
                    return (vid_map[token], snippet)
                if token in file_map:
                    return (file_map[token], snippet)
                if re.match(r"^v\d+", token):
                    return (token, snippet)
        return ("", "")

    def _select_base_and_reference(
        self,
        versions: list[VersionEntry],
        meta_selected: str,
        rollback_vid: str,
        rollback_reason: str,
        case_data: dict[str, Any],
        task_text: str,
        warnings: list[str],
    ) -> tuple[Path | None, Path | None, str, bool, str]:
        base_path: Path | None = None
        ref_path: Path | None = None
        selected_vid = "v1"
        rollback_triggered = False
        rb_msg = ""

        by_vid = {v.version_id.lower(): v for v in versions}

        # Priority 1: Explicit task version pin / rollback directive
        latest_non_draft = [v for v in versions if v.exists and v.state not in self.DRAFT_STATES]
        latest_vid = ""
        if latest_non_draft:
            act = [v for v in latest_non_draft if v.state in {"active", "current"} or v.version_id.lower() == "current"]
            latest_vid = (act[-1] if act else sorted(latest_non_draft, key=lambda x: x.round_index)[-1]).version_id.lower()

        if rollback_vid:
            hit = by_vid.get(rollback_vid.lower())
            is_true_rollback = bool(
                re.search(r"(回退|回到|退回|切回|恢复|历史版本|revert|rollback|roll\s+back|restore)", rollback_reason, re.I)
                or (latest_vid and rollback_vid.lower() != latest_vid)
                or (len(versions) > 1 and any(v.state in self.DRAFT_STATES for v in versions))
            )
            if hit and hit.exists:
                base_path = Path(hit.file_path)
                selected_vid = hit.version_id
                rollback_triggered = is_true_rollback
            else:
                # Try direct filename match in input_dir (e.g., v2.png / figure_v2.png / v2.svg)
                for cand_name in (
                    f"{rollback_vid}.png",
                    f"figure_{rollback_vid}.png",
                    f"{rollback_vid}.svg",
                    f"figure_{rollback_vid}.svg",
                ):
                    p = self.input_dir / cand_name
                    if p.is_file():
                        base_path = p
                        selected_vid = rollback_vid
                        rollback_triggered = is_true_rollback
                        break
            if base_path is not None:
                prefix = "explicit_rollback_to" if rollback_triggered else "confirmed_base_version"
                rb_msg = f"{prefix}:{selected_vid} ({base_path.name})"

        # Priority 2: Explicit selected/base/current version from versions.json (skipping draft/rejected)
        if base_path is None and meta_selected:
            hit = by_vid.get(meta_selected.lower())
            if hit and hit.exists and hit.state not in self.DRAFT_STATES:
                base_path = Path(hit.file_path)
                selected_vid = hit.version_id

        # Priority 3: Latest confirmed/active version in versions.json (never draft/rejected!)
        if base_path is None and versions:
            confirmed = [v for v in versions if v.exists and v.state not in self.DRAFT_STATES]
            if confirmed:
                # Prefer explicit "current" / "active" state; otherwise highest round_index
                active_hits = [v for v in confirmed if v.state in {"active", "current"} or v.version_id.lower() == "current"]
                chosen = active_hits[-1] if active_hits else sorted(confirmed, key=lambda x: x.round_index)[-1]
                base_path = Path(chosen.file_path)
                selected_vid = chosen.version_id

        # Priority 4: Standard G03 filenames in input_dir (current.png > base.png > figure.png > *.png / *.svg)
        if base_path is None and self.input_dir.is_dir():
            preferred_names = (
                "current.png", "base.png", "figure.png", "source.png", "input.png",
                "current.svg", "base.svg", "figure.svg",
            )
            for pname in preferred_names:
                cand = self.input_dir / pname
                if cand.is_file():
                    base_path = cand
                    selected_vid = cand.stem
                    break
            if base_path is None:
                # Avoid picking reference.png or draft/rejected files as base when other images exist
                all_media = sorted(
                    p for p in self.input_dir.iterdir()
                    if p.is_file() and p.suffix.lower() in (AssetInspector.RASTER_EXTS | {".svg"})
                )
                non_ref = [
                    p for p in all_media
                    if "reference" not in p.name.lower()
                    and "draft" not in p.name.lower()
                    and "rejected" not in p.name.lower()
                ]
                pool = non_ref or [p for p in all_media if "reference" not in p.name.lower()] or all_media
                if pool:
                    base_path = pool[-1]
                    selected_vid = base_path.stem

        # Discover reference / historical donor asset
        ref_candidates = ("reference.png", "ref.png", "donor.png", "legend_ref.png", "reference.jpg", "reference.svg")
        for rname in ref_candidates:
            cand = self.input_dir / rname
            if cand.is_file() and (base_path is None or cand.resolve() != base_path.resolve()):
                ref_path = cand
                break
        if ref_path is None:
            for v in versions:
                if v.exists and base_path is not None and Path(v.file_path).resolve() != base_path.resolve():
                    if any(tag in v.version_id.lower() or tag in v.note.lower() for tag in ("ref", "hist", "donor", "source", "图例")):
                        ref_path = Path(v.file_path)
                        break
        if ref_path is None and self.input_dir.is_dir() and base_path is not None:
            # Check case_data input_files for a second image
            for entry in case_data.get("input_files") or []:
                raw = entry.get("path") if isinstance(entry, dict) else str(entry)
                p = self._resolve_input_ref(raw)
                if (
                    p
                    and p.suffix.lower() in AssetInspector.RASTER_EXTS
                    and p.resolve() != base_path.resolve()
                ):
                    ref_path = p
                    break

        if base_path is None:
            warnings.append("no_authoritative_base_asset_found")
        return base_path, ref_path, selected_vid, rollback_triggered, rb_msg

    @staticmethod
    def _build_cross_res(
        base_asset: AssetDescriptor | None, ref_asset: AssetDescriptor | None
    ) -> CrossResolutionBridge | None:
        if (
            base_asset is None
            or ref_asset is None
            or base_asset.modality != "raster"
            or ref_asset.modality != "raster"
            or ref_asset.width <= 0
            or ref_asset.height <= 0
        ):
            return None
        sx = base_asset.width / float(ref_asset.width)
        sy = base_asset.height / float(ref_asset.height)
        ar_base = base_asset.width / float(max(1, base_asset.height))
        ar_ref = ref_asset.width / float(max(1, ref_asset.height))
        delta = abs(ar_base - ar_ref) / max(1e-6, ar_base)
        return CrossResolutionBridge(
            base_width=base_asset.width,
            base_height=base_asset.height,
            ref_width=ref_asset.width,
            ref_height=ref_asset.height,
            scale_x=round(sx, 6),
            scale_y=round(sy, 6),
            aspect_delta=round(delta, 6),
            same_aspect=(delta <= 0.03),
        )

    @staticmethod
    def _collect_regions(*sources: Any) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        for src in sources:
            if not isinstance(src, list):
                continue
            for item in src:
                if isinstance(item, dict):
                    collected.append(item)
                elif isinstance(item, (list, tuple)) and len(item) == 4:
                    collected.append({"bbox": [float(v) for v in item]})
        return collected

    @staticmethod
    def _choose_recommended_path(
        modality: str,
        runtime: RuntimeDiscovery,
        ref_asset: AssetDescriptor | None,
        task_text: str,
    ) -> str:
        if modality == "missing":
            return "insufficient_input"
        if modality == "svg":
            return "svg_surgical"
        # For raster: if native image-gen/edit is detected, Path A is primary;
        # exact cross-res legend transplant can run Path B directly or Path A + lock-continuity.
        if runtime.native_imggen_detected:
            return "path_a_native_edit"
        if ref_asset is not None and re.search(r"(图例|legend|transplant|替换素材|复制)", task_text, re.I):
            return "path_b_raster_ops"
        return "path_a_if_tool_else_path_b"


# ---------------------------------------------------------------------------
# Path-A Continuity Brief Composer
# ---------------------------------------------------------------------------


class ContinuityBriefComposer:
    """Writes /app/work/continuity_brief.md guiding native image-edit models with strict guardrails."""

    @staticmethod
    def write_brief(bundle: LineageBundle, out_path: Path) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        base_line = "NONE (missing input)"
        base_safe = sanitize_display_path(bundle.base_asset.path, prefix="input") if bundle.base_asset else ""
        ref_safe = sanitize_display_path(bundle.reference_asset.path, prefix="input") if bundle.reference_asset else ""
        if bundle.base_asset:
            b = bundle.base_asset
            base_line = (
                f"`{base_safe}` | version=`{bundle.selected_version}` | "
                f"{b.width}x{b.height} ({b.mode}, {int(round(b.dpi_x))} DPI) | sha256=`{b.sha256[:12]}`"
            )
        ref_line = "None"
        if bundle.reference_asset:
            r = bundle.reference_asset
            ref_line = f"`{ref_safe}` | {r.width}x{r.height} ({r.mode}) | sha256=`{r.sha256[:12]}`"
            if bundle.cross_res:
                cr = bundle.cross_res
                ref_line += f" | scale_to_base=({cr.scale_x:.3f}, {cr.scale_y:.3f})"

        prior_lines = (
            "\n".join(f"- {item}" for item in bundle.confirmed_prior_edits)
            if bundle.confirmed_prior_edits
            else "- (No prior confirmed edits recorded in versions.json; inspect task.md for round context.)"
        )
        prot_lines = (
            "\n".join(f"- `{json.dumps(z, ensure_ascii=False)}`" for z in bundle.protected_regions)
            if bundle.protected_regions
            else "- All pixels outside the specified target edit ROI are strictly protected."
        )
        prot_ids_line = (
            ", ".join(f"`{pid}`" for pid in bundle.protected_ids)
            if bundle.protected_ids
            else "(none declared)"
        )
        task_excerpt = (bundle.task_text or "(empty task instructions)")[:1500]

        base_ref_txt = base_safe or "base image"
        donor_clause = (
            f" (using `{ref_safe}` as donor visual reference when replacing a historical legend or component)"
            if bundle.reference_asset
            else ""
        )

        content = f"""# Continuity-Locked Local Edit Brief

## 1. Authoritative Version & Asset Anchor
- **Case ID**: `{bundle.case_id}` ({bundle.title or 'Scientific Figure Local Edit'})
- **Authoritative Base**: {base_line}
- **Historical Rollback**: `{bundle.rollback_triggered}` ({bundle.rollback_reason or 'normal latest confirmed lineage'})
- **Reference / Donor Asset**: {ref_line}
- **Recommended Execution Path**: `{bundle.recommended_path}` (native_signals=`{len(bundle.runtime.native_signals)}`)

## 2. Task Scope Excerpt
```text
{task_excerpt}
```

## 3. Immutable Protected Regions, Element IDs & Inherited Confirmed Edits
### Confirmed Prior Edits (MUST survive bit-for-bit)
{prior_lines}

### Protected Element / Layer IDs
- {prot_ids_line}

### Protected Regions (ZERO pixel drift permitted)
{prot_lines}

## 4. Four-Part Native Image-Edit Prompt Blueprint (Path A)
1. **Canvas & Identity Lock**: Keep the exact layout, aspect ratio, pure-white background, axis ticks, typography, scientific data curves, and all non-target panels from `{base_ref_txt}` completely unchanged.
2. **Targeted Surgical Change**: Modify ONLY the specified target object/legend/region according to the task instructions{donor_clause}.
3. **Negative Drift Guardrails**: Do NOT add decorative borders, letterbox margins, shadows outside the target, altered fonts, altered colors in protected regions, or fabricated experimental details.
4. **Mandatory Post-Edit Pixel Lock**: Immediately run `scripts/lineage_guard_cli.py lock-continuity --base <base> --candidate <edited> --out /app/output/figure.png` (with `--protected` and `--prior-audit` when applicable) so `outside_changed_pixels == 0`, `protected_changed_pixels == 0`, `untouched_ssim == 1.0`, and `untouched_mae == 0.0`.
"""
        out_path.write_text(content, encoding="utf-8")
        return out_path
