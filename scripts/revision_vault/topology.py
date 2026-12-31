"""Four-topology input discovery, lineage arbitration, draft quarantine, and Turn-1 intent parser."""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Mapping, Sequence

from .schema import (
    AncestorArtifact,
    CaseBlueprint,
    ContractBinding,
    ContractShape,
    DigestVault,
    JsonCodec,
    Modality,
    PathSanitizer,
    QuarantinedArtifact,
    RectBox,
    RuntimeCapability,
    WORK_RUN_STATE_FILE,
    dedupe_ordered,
    filter_rects_not_overlapping,
    format_quarantine_dag_id,
    parse_version_number,
)

try:
    from PIL import Image as _PILImage
except ImportError:  # pragma: no cover
    _PILImage = None  # type: ignore

try:
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None  # type: ignore


RASTER_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"})
SVG_EXTS: frozenset[str] = frozenset({".svg"})

_CONTRACT_ROLE_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("figure", ("figure", "edited_figure", "output_figure", "image", "edited_image", "figure_png", "output_image")),
    ("comparison", ("comparison", "before_after", "diff_image", "compare", "comparison_image")),
    ("changes", ("changes", "change_log", "changelog", "edit_record", "record", "report", "changes_md", "changes_log")),
    ("edited_svg", ("edited_svg", "figure_svg", "svg", "output_svg", "vector_figure")),
)

_COLOR_LEXICON: dict[str, str] = {
    "teal": "#0E7490",
    "cyan": "#0891B2",
    "emerald": "#059669",
    "green": "#15803D",
    "blue": "#1D4ED8",
    "navy": "#1E3A8A",
    "indigo": "#4338CA",
    "purple": "#7C3AED",
    "violet": "#6D28D9",
    "crimson": "#B91C1C",
    "red": "#DC2626",
    "amber": "#D97706",
    "gold": "#B4821E",
    "orange": "#EA580C",
    "slate": "#475569",
    "gray": "#64748B",
    "grey": "#64748B",
    "青色": "#0E7490",
    "蓝绿": "#0E7490",
    "翠绿": "#059669",
    "绿色": "#15803D",
    "深蓝": "#1E3A8A",
    "蓝色": "#1D4ED8",
    "浅蓝": "#DBEAFE",
    "红色": "#DC2626",
    "深红": "#B91C1C",
    "紫色": "#7C3AED",
    "金色": "#B4821E",
    "琥珀": "#D97706",
    "橙色": "#EA580C",
    "灰色": "#64748B",
}

_MATERIAL_LEXICON: tuple[tuple[str, str], ...] = (
    ("brushed_metal", "brushed_metal"),
    ("拉丝金属", "brushed_metal"),
    ("metallic", "metallic"),
    ("金属", "metallic"),
    ("ceramic", "ceramic"),
    ("陶瓷", "ceramic"),
    ("glass", "glass"),
    ("玻璃", "glass"),
    ("glossy", "glossy"),
    ("光泽", "glossy"),
    ("高光", "glossy"),
    ("matte", "matte"),
    ("磨砂", "matte"),
    ("哑光", "matte"),
    ("wood", "wood"),
    ("木质", "wood"),
)

_SHAPE_LEXICON: tuple[tuple[str, str], ...] = (
    ("rounded_rect", "rounded_rect"),
    ("圆角矩形", "rounded_rect"),
    ("hexagon", "hexagon"),
    ("六边形", "hexagon"),
    ("diamond", "diamond"),
    ("菱形", "diamond"),
    ("triangle", "triangle"),
    ("三角形", "triangle"),
    ("ellipse", "ellipse"),
    ("椭圆", "ellipse"),
    ("circle", "circle"),
    ("圆形", "circle"),
    ("star", "star"),
    ("星形", "star"),
)

_EXCLUDED_ENV_PREFIXES: tuple[str, ...] = ("ANTIGRAVITY_", "CONDA_", "VSCODE_", "WINDIR", "SYSTEM")
_EXCLUDED_ENV_SUFFIXES: tuple[str, ...] = ("_DIR", "_PATH", "_HOME", "_ROOT", "_BIN", "_CACHE", "_SCRATCH", "_EXE")

_MULTIMODAL_ENV_PROVIDERS: tuple[tuple[str, str], ...] = (
    ("GEMINI_API_KEY", "gemini_image_api"),
    ("GOOGLE_API_KEY", "gemini_image_api"),
    ("GEMINI_IMAGE_MODEL", "gemini_image_api"),
    ("OPENAI_API_KEY", "openai_image_api"),
    ("BOHR_IMGGEN_API_KEY", "bohr_imggen_api"),
    ("BOHR_IMGGEN_URL", "bohr_imggen_api"),
    ("BOHR_IMGGEN_MODEL", "bohr_imggen_api"),
    ("IMAGE_GEN_ENABLED", "image_gen_env"),
    ("IMAGE_GEN_API_KEY", "image_gen_api"),
    ("IMAGE_GEN_MODEL", "image_gen_api"),
    ("IMGGEN_API_KEY", "imggen_api"),
    ("IMGGEN_MODEL", "imggen_api"),
    ("GENAI_API_KEY", "genai_image_api"),
    ("DASHSCOPE_API_KEY", "dashscope_image_api"),
    ("FAL_KEY", "fal_image_api"),
    ("REPLICATE_API_TOKEN", "replicate_image_api"),
)
_FALSY_ENV_VALUES: frozenset[str] = frozenset({"", "0", "false", "no", "off", "disabled", "none"})


class RuntimeProbe:
    """Redacted inspection of environment/resources.yaml and dynamic multimodal/image-gen env capabilities."""

    @staticmethod
    def _is_env_excluded(name: str) -> bool:
        upper: str = name.upper()
        if upper in {"PATH", "TEMP", "TMP", "PWD", "OLDPWD", "HOME", "USERPROFILE", "PYTHONPATH"}:
            return True
        if any(upper.startswith(pref) for pref in _EXCLUDED_ENV_PREFIXES):
            return True
        if any(upper.endswith(suf) for suf in _EXCLUDED_ENV_SUFFIXES):
            return True
        return False

    @classmethod
    def inspect(cls, input_dir: Path, *, native_flag: bool = False) -> RuntimeCapability:
        yaml_candidates: tuple[Path, ...] = (
            Path("/app/environment/resources.yaml"),
            input_dir / "environment" / "resources.yaml",
            input_dir.parent / "environment" / "resources.yaml",
            Path.cwd() / "environment" / "resources.yaml",
        )
        excerpts: list[str] = []
        detected_tools: list[str] = []
        imggen_tokens: tuple[str, ...] = (
            "image_edit",
            "image_gen",
            "image_generation",
            "generate_image",
            "edit_image",
            "inpaint",
            "imagen",
            "gemini",
            "flux",
            "nano_banana",
            "nanobanana",
            "gpt-image",
            "dall-e",
            "seedream",
        )

        for ypath in yaml_candidates:
            if not ypath.is_file():
                continue
            try:
                raw_lines: list[str] = ypath.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for line in raw_lines[:40]:
                stripped: str = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if re.search(r"(token|secret|password|key\s*:)", stripped, re.I):
                    continue
                excerpts.append(PathSanitizer.scrub_string(stripped)[:120])
                low_line: str = stripped.lower()
                for tok in imggen_tokens:
                    if tok in low_line:
                        detected_tools.append(tok)
            break

        env_hints: list[str] = []
        seen_env_keys: set[str] = set()
        for env_key, provider_tag in _MULTIMODAL_ENV_PROVIDERS:
            raw_val: str = os.environ.get(env_key, "").strip()
            if not raw_val or raw_val.lower() in _FALSY_ENV_VALUES:
                continue
            seen_env_keys.add(env_key)
            env_hints.append(f"{env_key}=<redacted>")
            detected_tools.append(provider_tag)

        for k in sorted(os.environ):
            if cls._is_env_excluded(k):
                continue
            ku: str = k.upper()
            if ku in seen_env_keys:
                continue
            val_s: str = os.environ.get(k, "").strip()
            if not val_s or val_s.lower() in _FALSY_ENV_VALUES:
                continue
            if any(
                marker in ku
                for marker in ("IMGGEN", "IMAGE_GEN", "IMAGE_MODEL", "IMAGE_EDIT", "VISION_EDIT", "GENAI_IMAGE", "BOHR_IMGGEN")
            ):
                seen_env_keys.add(ku)
                env_hints.append(f"{k}=<redacted>")
                detected_tools.append("env_image_provider")

        native_ready: bool = bool(native_flag or detected_tools or env_hints)
        return RuntimeCapability(
            detected_in_env=native_ready,
            detected_tools=dedupe_ordered(detected_tools),
            resources_excerpt=tuple(excerpts[:12]),
            redacted_env_hints=tuple(dedupe_ordered(env_hints)[:10]),
        )


class TopologyResolver:
    """Resolves all 4 Harbor/Wenyon input topologies cleanly without swallowing errors."""

    @classmethod
    def locate(
        cls,
        *,
        case_arg: Path | None = None,
        input_arg: Path | None = None,
        cwd: Path | None = None,
        work_dir: Path | None = None,
    ) -> tuple[Path, Path | None, str, list[str]]:
        warnings: list[str] = []
        base_cwd: Path = cwd if cwd is not None else Path.cwd()

        # Topology 4: explicit CLI flag (--case or --input)
        explicit: Path | None = case_arg or input_arg
        if explicit is not None:
            if explicit.is_file():
                return explicit.parent, explicit, "explicit_flag_file", warnings
            if explicit.is_dir():
                for fname in ("case.json", "input.json"):
                    cand: Path = explicit / fname
                    if cand.is_file():
                        return explicit, cand, f"explicit_flag_dir:{fname}", warnings
                return explicit, None, "explicit_flag_bare_dir", warnings
            warnings.append(f"explicit_input_missing:{PathSanitizer.pure_name(explicit)}")
            return explicit.parent if explicit.parent.is_dir() else base_cwd, explicit, "explicit_missing", warnings

        # Persisted Turn-1 probe state inside work_dir (enables Turn 2/3 without repeating --input)
        if work_dir is not None:
            st_file: Path = work_dir / WORK_RUN_STATE_FILE
            if st_file.is_file():
                st_data, st_err = JsonCodec.read_tolerant(st_file)
                if st_err is None and isinstance(st_data, dict):
                    st_case = Path(str(st_data["case_file"])) if st_data.get("case_file") else None
                    st_dir = Path(str(st_data["input_dir"])) if st_data.get("input_dir") else None
                    if st_case is not None and st_case.is_file():
                        return st_case.parent, st_case, "persisted_probe_state_case", warnings
                    if st_dir is not None and st_dir.is_dir():
                        for fname in ("case.json", "input.json"):
                            c_hit = st_dir / fname
                            if c_hit.is_file():
                                return st_dir, c_hit, f"persisted_probe_state:{fname}", warnings
                        return st_dir, None, "persisted_probe_state_dir", warnings

        # Topology 1: /input/case.json
        t1: Path = Path("/input/case.json")
        if t1.is_file():
            return t1.parent, t1, "topology1_input_case_json", warnings

        # Topology 2: /input/input.json
        t2: Path = Path("/input/input.json")
        if t2.is_file():
            return t2.parent, t2, "topology2_input_input_json", warnings

        # Topology 3a: Wenyon environment/cases/C01/input.json (or any C*/input.json|case.json)
        wenyon_roots: tuple[Path, ...] = (
            base_cwd / "environment" / "cases",
            Path("/app/environment/cases"),
            Path("/input/environment/cases"),
        )
        for wroot in wenyon_roots:
            if not wroot.is_dir():
                continue
            preferred: Path = wroot / "C01" / "input.json"
            if preferred.is_file():
                return preferred.parent, preferred, "topology3_wenyon_c01_input_json", warnings
            for sub in sorted(wroot.iterdir()):
                if not sub.is_dir():
                    continue
                for fname in ("input.json", "case.json"):
                    hit: Path = sub / fname
                    if hit.is_file():
                        return hit.parent, hit, f"topology3_wenyon_{sub.name}_{fname}", warnings

        # Topology 3b: bare /input with original.png / current.png / *.svg + task.md (no case.json)
        inp_dir: Path = Path("/input")
        if inp_dir.is_dir():
            has_media: bool = any(
                p.is_file() and p.suffix.lower() in (RASTER_EXTS | SVG_EXTS)
                for p in inp_dir.iterdir()
            )
            if has_media or (inp_dir / "task.md").is_file() or (inp_dir / "versions.json").is_file():
                return inp_dir, None, "topology3_bare_input_dir", warnings

        # Topology 3c: sibling input directory next to harness work_dir (e.g. <sandbox>/app/work -> <sandbox>/input)
        if work_dir is not None:
            resolved_w: Path = work_dir.resolve()
            sib_candidates: list[Path] = []
            if len(resolved_w.parents) >= 2:
                sib_candidates.append(resolved_w.parents[1] / "input")
            if len(resolved_w.parents) >= 1:
                sib_candidates.append(resolved_w.parents[0] / "input")
            for sib in sib_candidates:
                if not sib.is_dir():
                    continue
                for fname in ("case.json", "input.json"):
                    c_hit = sib / fname
                    if c_hit.is_file():
                        return sib, c_hit, f"topology3_sibling_input:{fname}", warnings
                has_sib_media: bool = any(
                    p.is_file() and p.suffix.lower() in (RASTER_EXTS | SVG_EXTS)
                    for p in sib.iterdir()
                )
                if has_sib_media or (sib / "task.md").is_file() or (sib / "versions.json").is_file():
                    return sib, None, "topology3_sibling_bare_input", warnings

        warnings.append("no_input_topology_found")
        return inp_dir if inp_dir.is_dir() else base_cwd, None, "missing_topology", warnings


class ContractInspector:
    """Classifies polymorphic output_contract schemas (path_object, flat_descriptor, envelope)."""

    @classmethod
    def classify_role(cls, key: str, filename: str) -> str:
        low_k: str = key.lower()
        low_f: str = filename.lower()
        for role, aliases in _CONTRACT_ROLE_ALIASES:
            if low_k in aliases:
                return role
        if low_f.endswith(".svg"):
            return "edited_svg"
        if "before" in low_f or "after" in low_f or "compare" in low_f:
            return "comparison"
        if low_f.endswith((".md", ".txt")) or "change" in low_f:
            return "changes"
        if low_f.endswith(tuple(RASTER_EXTS)):
            return "figure"
        return "other"

    @classmethod
    def extract_bindings(cls, contract: Mapping[str, Any]) -> tuple[ContractBinding, ...]:
        bindings: list[ContractBinding] = []
        for ck, spec in contract.items():
            match spec:
                case {"type": "path", "value": str() as val} if val.strip():
                    fname = PathSanitizer.pure_name(val)
                    bindings.append(
                        ContractBinding(
                            key=ck,
                            filename=fname,
                            shape=ContractShape.PATH_OBJ,
                            required=bool(spec.get("required", True)),
                            role=cls.classify_role(ck, fname),
                        )
                    )
                case {"type": "path"}:
                    default_f = cls._default_filename_for_key(ck)
                    bindings.append(
                        ContractBinding(
                            key=ck,
                            filename=default_f,
                            shape=ContractShape.PATH_OBJ,
                            required=bool(spec.get("required", True)),
                            role=cls.classify_role(ck, default_f),
                        )
                    )
                case str() as flat_val:
                    low_v = flat_val.strip().lower()
                    if any(low_v.endswith(ext) for ext in (".png", ".svg", ".md", ".json", ".pdf", ".jpg")):
                        fname = PathSanitizer.pure_name(flat_val)
                        bindings.append(
                            ContractBinding(
                                key=ck,
                                filename=fname,
                                shape=ContractShape.FLAT_STR,
                                required=True,
                                role=cls.classify_role(ck, fname),
                            )
                        )
                    elif low_v in {"path", "file", "filepath", "image_path", "png_path", "svg_path", "md_path"}:
                        fname = cls._default_filename_for_key(ck)
                        bindings.append(
                            ContractBinding(
                                key=ck,
                                filename=fname,
                                shape=ContractShape.FLAT_STR,
                                required=True,
                                role=cls.classify_role(ck, fname),
                            )
                        )
                case {"properties": dict() as props}:
                    for sub_k, sub_spec in props.items():
                        if isinstance(sub_spec, dict) and sub_spec.get("type") == "path":
                            fname = PathSanitizer.pure_name(sub_spec.get("value") or cls._default_filename_for_key(sub_k))
                            bindings.append(
                                ContractBinding(
                                    key=sub_k,
                                    filename=fname,
                                    shape=ContractShape.ENVELOPE,
                                    required=bool(sub_spec.get("required", True)),
                                    role=cls.classify_role(sub_k, fname),
                                )
                            )
                case _:
                    continue
        return tuple(bindings)

    @staticmethod
    def _default_filename_for_key(key: str) -> str:
        low: str = key.lower()
        if any(tok in low for tok in ("compare", "before", "diff")):
            return "before_after.png"
        if any(tok in low for tok in ("change", "record", "log", "report")):
            return "changes.md"
        if "svg" in low:
            return "figure-edited.svg"
        return "figure.png"


class LineageArbiter:
    """Arbitrates authoritative parent version, quarantines drafts, and extracts Turn-1 edit plans."""

    @staticmethod
    def _validate_media(path: Path | None, *, is_svg: bool) -> tuple[bool, str | None]:
        if path is None or not path.is_file():
            return False, "missing_media_file"
        try:
            if path.stat().st_size == 0:
                return False, f"empty_media_file:{path.name}"
        except OSError:
            return False, f"unreadable_media_stat:{path.name}"
        if is_svg:
            try:
                raw_svg: str = path.read_text(encoding="utf-8", errors="strict")
                root = ET.fromstring(raw_svg)
            except (OSError, UnicodeDecodeError, ET.ParseError):
                return False, f"corrupt_svg_xml:{path.name}"
            if not root.tag.split("}")[-1].lower().endswith("svg"):
                return False, f"invalid_svg_root:{path.name}"
            return True, None
        if _PILImage is not None:
            try:
                with _PILImage.open(path) as im:
                    im.load()
                    if im.width <= 0 or im.height <= 0:
                        return False, f"zero_dim_raster:{path.name}"
                return True, None
            except Exception:
                return False, f"corrupt_raster_image:{path.name}"
        w, h = LineageArbiter._read_image_size(path)
        return (True, None) if (w > 0 and h > 0) else (False, f"corrupt_raster_header:{path.name}")

    @staticmethod
    def _read_image_size(path: Path | None) -> tuple[int, int]:
        if path is None or not path.is_file():
            return (0, 0)
        if path.suffix.lower() in SVG_EXTS:
            try:
                head: str = path.read_text(encoding="utf-8", errors="replace")[:2048]
            except OSError:
                return (0, 0)
            vb = re.search(r'viewBox\s*=\s*["\']\s*[\d.\-]+\s+[\d.\-]+\s+([\d.]+)\s+([\d.]+)', head)
            if vb:
                return (max(1, int(round(float(vb.group(1))))), max(1, int(round(float(vb.group(2))))))
            mw = re.search(r'\bwidth\s*=\s*["\']\s*([\d.]+)', head)
            mh = re.search(r'\bheight\s*=\s*["\']\s*([\d.]+)', head)
            if mw and mh:
                return (max(1, int(round(float(mw.group(1))))), max(1, int(round(float(mh.group(1))))))
            return (960, 600)
        if _PILImage is not None:
            try:
                with _PILImage.open(path) as im:
                    im.load()
                    return (int(im.width), int(im.height))
            except Exception:
                return (0, 0)
        # Stdlib PNG header fallback (IHDR bytes 16..24)
        try:
            sig: bytes = path.read_bytes()[:24]
            if len(sig) >= 24 and sig[:8] == b"\x89PNG\r\n\x1a\n":
                w: int = int.from_bytes(sig[16:20], "big")
                h: int = int.from_bytes(sig[20:24], "big")
                return (w, h)
        except OSError:
            pass
        return (0, 0)

    @staticmethod
    def _infer_prior_diffs(ancestors: Sequence[AncestorArtifact], base_raster: Path | None) -> tuple[RectBox, ...]:
        if base_raster is None or not base_raster.is_file() or _PILImage is None or _np is None:
            return ()
        for anc in reversed(ancestors):
            if not anc.path.is_file() or anc.path.suffix.lower() not in RASTER_EXTS:
                continue
            try:
                with _PILImage.open(anc.path) as a_im, _PILImage.open(base_raster) as b_im:
                    if a_im.size != b_im.size:
                        continue
                    arr_a = _np.asarray(a_im.convert("RGB"), dtype=_np.int16)
                    arr_b = _np.asarray(b_im.convert("RGB"), dtype=_np.int16)
            except Exception:
                continue
            diff_mask = _np.abs(arr_a - arr_b).max(axis=2) > 12
            if not bool(diff_mask.any()):
                continue
            ys, xs = _np.where(diff_mask)
            h_img, w_img = diff_mask.shape
            # Partition into coarse grid clusters so disconnected prior edits don't merge into full canvas
            pad: int = 4
            box = RectBox(
                max(0, int(xs.min()) - pad),
                max(0, int(ys.min()) - pad),
                min(w_img, int(xs.max()) + 1 + pad),
                min(h_img, int(ys.max()) + 1 + pad),
            )
            if box.area < int(0.65 * w_img * h_img):
                return (box,)
            # Split by quadrants if wide spread
            found: list[RectBox] = []
            mid_x, mid_y = w_img // 2, h_img // 2
            for qx0, qy0, qx1, qy1 in (
                (0, 0, mid_x, mid_y),
                (mid_x, 0, w_img, mid_y),
                (0, mid_y, mid_x, h_img),
                (mid_x, mid_y, w_img, h_img),
            ):
                sub = diff_mask[qy0:qy1, qx0:qx1]
                if int(sub.sum()) >= 40:
                    sy, sx = _np.where(sub)
                    found.append(
                        RectBox(
                            max(0, qx0 + int(sx.min()) - pad),
                            max(0, qy0 + int(sy.min()) - pad),
                            min(w_img, qx0 + int(sx.max()) + 1 + pad),
                            min(h_img, qy0 + int(sy.max()) + 1 + pad),
                        )
                    )
            return tuple(found)
        return ()

    @classmethod
    def _resolve_local_file(cls, input_dir: Path, raw: Any) -> Path | None:
        if not raw or not isinstance(raw, str):
            return None
        cleaned: str = raw.strip()
        if not cleaned:
            return None
        direct: Path = Path(cleaned)
        if direct.is_file():
            return direct
        rel: Path = input_dir / PathSanitizer.pure_name(cleaned)
        if rel.is_file():
            return rel
        rel2: Path = input_dir / cleaned.lstrip("/\\")
        return rel2 if rel2.is_file() else None

    @classmethod
    def _extract_task_rollback(cls, task_text: str) -> tuple[str | None, set[str]]:
        selected: str | None = None
        for pat in (
            r"(?:基于|选用|锁定|回退[至到]|沿用|使用)[^。\n]{0,24}?(?:版本\s*)?`?(v\d+)`?",
            r"(?:based\s+on|rollback\s+to|selected\s+version|authoritative\s+base|use\s+version)\s*[:=]?\s*`?(v\d+)`?",
        ):
            m = re.search(pat, task_text, re.I)
            if m:
                selected = m.group(1).lower()
                break
        forbidden_files: set[str] = set()
        for pat in (
            r"(?:严禁使用|不要使用|切勿使用|禁用|废弃|隔离)[^。\n]{0,36}?`?([\w.\-]+\.(?:png|jpg|jpeg|svg|webp))`?",
            r"(?:do\s+not\s+use|never\s+use|ignore\s+draft|quarantine)[^.\n]{0,36}?`?([\w.\-]+\.(?:png|jpg|jpeg|svg|webp))`?",
        ):
            for hit in re.finditer(pat, task_text, re.I):
                forbidden_files.add(PathSanitizer.pure_name(hit.group(1)).lower())
        return selected, forbidden_files

    @classmethod
    def _collect_media_files(cls, input_dir: Path) -> tuple[list[Path], list[Path]]:
        if not input_dir.is_dir():
            return [], []
        rasters: list[Path] = []
        svgs: list[Path] = []
        for entry in sorted(input_dir.iterdir()):
            if not entry.is_file():
                continue
            ext: str = entry.suffix.lower()
            if ext in RASTER_EXTS:
                rasters.append(entry)
            elif ext in SVG_EXTS:
                svgs.append(entry)
        return rasters, svgs

    @classmethod
    def _detect_quadrant_roi(
        cls,
        base_raster: Path | None,
        task_text: str,
        protected: Sequence[RectBox],
        base_size: tuple[int, int],
    ) -> RectBox:
        w, h = base_size if base_size[0] > 0 else (1200, 700)
        low: str = task_text.lower()
        # Pick quadrant from task cues
        if any(k in low for k in ("右下", "bottom-right", "lower-right", "lower right", "bottom right")):
            qbox = RectBox(int(w * 0.56), int(h * 0.56), int(w * 0.96), int(h * 0.94))
        elif any(k in low for k in ("右上", "top-right", "upper-right", "upper right", "top right", "legend", "图例")):
            qbox = RectBox(int(w * 0.58), int(h * 0.06), int(w * 0.96), int(h * 0.42))
        elif any(k in low for k in ("左下", "bottom-left", "lower-left", "lower left", "bottom left")):
            qbox = RectBox(int(w * 0.04), int(h * 0.56), int(w * 0.44), int(h * 0.94))
        elif any(k in low for k in ("左上", "top-left", "upper-left", "upper left", "top left")):
            qbox = RectBox(int(w * 0.04), int(h * 0.06), int(w * 0.44), int(h * 0.44))
        else:
            qbox = RectBox(int(w * 0.56), int(h * 0.08), int(w * 0.94), int(h * 0.42))

        # Refine to non-white foreground content inside quadrant if PIL+numpy available
        if base_raster and base_raster.is_file() and _PILImage is not None and _np is not None:
            try:
                with _PILImage.open(base_raster) as im:
                    arr = _np.asarray(im.convert("RGB"), dtype=_np.int16)
                crop = arr[qbox.y0 : qbox.y1, qbox.x0 : qbox.x1]
                bg = _np.median(_np.concatenate([crop[0, :], crop[-1, :], crop[:, 0], crop[:, -1]], axis=0), axis=0)
                fg = _np.abs(crop - bg).max(axis=2) > 18
                if int(fg.sum()) >= 60:
                    ys, xs = _np.where(fg)
                    pad = 6
                    refined = RectBox(
                        max(qbox.x0, qbox.x0 + int(xs.min()) - pad),
                        max(qbox.y0, qbox.y0 + int(ys.min()) - pad),
                        min(qbox.x1, qbox.x0 + int(xs.max()) + 1 + pad),
                        min(qbox.y1, qbox.y0 + int(ys.max()) + 1 + pad),
                    )
                    if not any(refined.intersects(p) for p in protected):
                        return refined
            except Exception:
                pass

        # Ensure non-overlap with protected boxes
        if any(qbox.intersects(p) for p in protected):
            for alt in (
                RectBox(int(w * 0.58), int(h * 0.06), int(w * 0.95), int(h * 0.40)),
                RectBox(int(w * 0.58), int(h * 0.58), int(w * 0.95), int(h * 0.94)),
                RectBox(int(w * 0.05), int(h * 0.06), int(w * 0.42), int(h * 0.40)),
                RectBox(int(w * 0.05), int(h * 0.58), int(w * 0.42), int(h * 0.94)),
            ):
                if not any(alt.intersects(p) for p in protected):
                    return alt
        return qbox

    @classmethod
    def _extract_raster_ops(
        cls,
        case_data: Mapping[str, Any],
        task_text: str,
        base_raster: Path | None,
        base_size: tuple[int, int],
        ref_raster: Path | None,
        ref_size: tuple[int, int],
        protected: Sequence[RectBox],
        declared_targets: Sequence[RectBox] = (),
    ) -> tuple[dict[str, Any], ...]:
        # 1. Explicit ops inside case.json
        for field_name in ("raster_ops", "ops", "local_ops"):
            explicit = case_data.get(field_name)
            if isinstance(explicit, list) and explicit:
                return tuple(dict(item) for item in explicit if isinstance(item, dict))

        if base_raster is None or base_size[0] <= 0:
            return ()

        w, h = base_size
        rw, rh = ref_size if ref_size[0] > 0 else (w, h)
        low: str = task_text.lower()

        # Find all bracketed 4-number coordinates using sentence/clause-bounded context (no cross-line bleed!)
        coord_matches = list(
            re.finditer(
                r"\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]",
                task_text,
            )
        )
        src_box: RectBox | None = None
        dst_box: RectBox | None = None
        prev_end: int = 0
        for m in coord_matches:
            line_start: int = task_text.rfind("\n", 0, m.start()) + 1
            line_end_raw: int = task_text.find("\n", m.end())
            line_end: int = len(task_text) if line_end_raw < 0 else line_end_raw
            line_txt: str = task_text[line_start:line_end].lower()

            seg_start: int = max(line_start, prev_end)
            seg_before: str = task_text[seg_start : m.start()].lower()
            seg_after: str = task_text[m.end() : min(line_end, m.end() + 28)].lower()
            prev_end = m.end()

            is_prot_line: bool = any(
                tok in line_txt[: max(0, m.start() - line_start)]
                for tok in ("保护", "保留", "protected", "preserve", "immutable", "严禁修改", "不得改动")
            ) and not any(tok in seg_before for tok in ("替换", "修改", "replace", "transplant", "recolor", "改为"))

            is_ref_seg: bool = ref_raster is not None and any(
                tok in seg_before for tok in ("reference", "参考图", "源区域", "来源", "提取区域", "from ")
            ) and not any(tok in seg_before for tok in ("替换底图", "目标区域", "旧图例", "底图"))

            vals = [float(m.group(i)) for i in range(1, 5)]
            cw, ch = (rw, rh) if is_ref_seg else (w, h)
            box = RectBox.from_raw(vals, canvas_w=cw, canvas_h=ch)
            if box is None or box.area == 0:
                continue
            if is_prot_line or any(tok in seg_before for tok in ("保护", "保留", "protected", "preserve")):
                continue
            if is_ref_seg and src_box is None:
                src_box = box
                continue
            if any(box == p or box.intersects(p) for p in protected):
                continue
            if dst_box is None and not any(tok in seg_after for tok in ("保持原样", "不得修改")):
                dst_box = box

        # Detect transplant intent when reference.png exists
        fallback_target: RectBox | None = declared_targets[0] if declared_targets else None
        wants_transplant: bool = ref_raster is not None and (
            src_box is not None
            or any(tok in low for tok in ("transplant", "replace", "legend", "替换", "移植", "图例", "reference.png", "参考图"))
        )
        if wants_transplant and ref_raster is not None:
            final_dst: RectBox = dst_box or fallback_target or cls._detect_quadrant_roi(base_raster, task_text, protected, base_size)
            final_src: RectBox = src_box or final_dst.scale_to((w, h), (rw, rh))
            return (
                {
                    "id": "R1",
                    "op": "transplant",
                    "src": str(ref_raster),
                    "src_name": ref_raster.name,
                    "src_rect": final_src.as_list(),
                    "dst_rect": final_dst.as_list(),
                    "trim_src_margin": True,
                    "clear_dst_first": True,
                    "preserve_aspect": "auto",
                    "match_bg": False,
                },
            )

        # Detect material / shape / recolor / erase / label / arrow from task text
        roi: RectBox = dst_box or fallback_target or cls._detect_quadrant_roi(base_raster, task_text, protected, base_size)
        hex_colors: list[str] = re.findall(r"#[0-9A-Fa-f]{6}\b", task_text)
        target_color: str | None = hex_colors[0] if hex_colors else None
        if target_color is None:
            for kw, hx in _COLOR_LEXICON.items():
                if kw in low:
                    target_color = hx
                    break

        for kw, mat_name in _MATERIAL_LEXICON:
            if kw in low:
                return (
                    {
                        "id": "R1",
                        "op": "material",
                        "rect": roi.as_list(),
                        "material": mat_name,
                        "color": target_color or "#0E7490",
                        "preserve_dark_ink": True,
                    },
                )

        for kw, shp_name in _SHAPE_LEXICON:
            if kw in low:
                return (
                    {
                        "id": "R1",
                        "op": "shape",
                        "shape": shp_name,
                        "rect": roi.as_list(),
                        "fill": target_color or "#DBEAFE",
                        "outline": "#1E3A8A",
                        "width": 3,
                    },
                )

        if any(tok in low for tok in ("erase", "擦除", "清除文字", "去除水印")):
            return ({"id": "R1", "op": "erase", "rect": roi.as_list(), "bg": "auto"},)

        return (
            {
                "id": "R1",
                "op": "recolor",
                "rect": roi.as_list(),
                "to_color": target_color or "#0E7490",
                "tolerance": 92,
                "preserve_dark_ink": True,
            },
        )

    @classmethod
    def _extract_svg_ops(cls, case_data: Mapping[str, Any], task_text: str) -> tuple[dict[str, Any], ...]:
        raw_edits = case_data.get("edits") or case_data.get("svg_ops") or case_data.get("operations")
        if isinstance(raw_edits, list) and raw_edits:
            return tuple(dict(item) for item in raw_edits if isinstance(item, dict))
        # Lightweight deterministic parse from task.md when edits aren't in case.json
        parsed: list[dict[str, Any]] = []
        idx: int = 1
        for m in re.finditer(
            r"(?:id\s*[:=]\s*['\"`]?([\w\-]+)['\"`]?|节点\s*`?([\w\-]+)`?)[^。\n]{0,40}?(?:改为|替换为|replace\s+with)\s*['\"`“]([^'\"`”\n]+)['\"`”]",
            task_text,
            re.I,
        ):
            tid: str = m.group(1) or m.group(2)
            new_v: str = m.group(3).strip()
            if tid and new_v:
                op_kind = "set_attr" if re.match(r"^#[0-9a-fA-F]{3,8}$", new_v) else "replace_text"
                item: dict[str, Any] = {"id": f"S{idx}", "op": op_kind, "target": tid, "to": new_v}
                if op_kind == "set_attr":
                    item["attribute"] = "fill"
                parsed.append(item)
                idx += 1
        return tuple(parsed)

    @classmethod
    def build_blueprint(
        cls,
        *,
        case_arg: Path | None = None,
        input_arg: Path | None = None,
        cwd: Path | None = None,
        work_dir: Path | None = None,
        native_flag: bool = False,
    ) -> CaseBlueprint:
        input_dir, case_file, topo_tag, warnings = TopologyResolver.locate(
            case_arg=case_arg, input_arg=input_arg, cwd=cwd, work_dir=work_dir
        )
        case_data: dict[str, Any] = {}
        if case_file is not None:
            loaded, err = JsonCodec.read_tolerant(case_file)
            if err:
                warnings.append(err)
            elif isinstance(loaded, dict):
                case_data = loaded
            else:
                warnings.append("case_json_not_object")

        case_id: str = str(case_data.get("case_id") or case_data.get("id") or input_dir.name or "unnamed-case")
        title: str = str(case_data.get("title") or case_data.get("name") or "科研插图局部修改与连续版本保护")

        # Load task.md
        task_text: str = str(case_data.get("task_instruction") or case_data.get("instruction") or "")
        task_path: Path | None = cls._resolve_local_file(input_dir, case_data.get("task_file")) or (input_dir / "task.md")
        if task_path is not None and task_path.is_file():
            try:
                file_task: str = task_path.read_text(encoding="utf-8", errors="replace").strip()
                if file_task:
                    task_text = file_task
            except OSError:
                warnings.append("unreadable_task_md")

        # Load versions.json
        versions_data: dict[str, Any] = {}
        v_path: Path = input_dir / "versions.json"
        if v_path.is_file():
            v_loaded, v_err = JsonCodec.read_tolerant(v_path)
            if v_err:
                warnings.append(v_err)
            elif isinstance(v_loaded, dict):
                versions_data = v_loaded
            elif isinstance(v_loaded, list):
                versions_data = {"versions": v_loaded}

        # Load capability_scope.json
        cap_data: dict[str, Any] = {}
        cap_path: Path | None = cls._resolve_local_file(input_dir, case_data.get("capability_scope")) or (
            input_dir / "capability_scope.json"
        )
        if cap_path is not None and cap_path.is_file():
            c_loaded, c_err = JsonCodec.read_tolerant(cap_path)
            if c_err:
                warnings.append(c_err)
            elif isinstance(c_loaded, dict):
                cap_data = c_loaded

        allowed_ops: tuple[str, ...] = dedupe_ordered(
            list(cap_data.get("allowed_operations") or []) + list(case_data.get("allowed_ops") or [])
        )
        forbidden_ops: tuple[str, ...] = dedupe_ordered(
            list(cap_data.get("forbidden_operations") or []) + list(case_data.get("forbidden_ops") or [])
        )

        # Enumerate media in input_dir
        rasters, svgs = cls._collect_media_files(input_dir)
        task_sel_ver, task_forbid_files = cls._extract_task_rollback(task_text)

        # Determine selected base version & quarantine drafts
        sel_ver_raw: Any = (
            versions_data.get("rollback_to")
            or versions_data.get("selected_version")
            or versions_data.get("authoritative_version")
            or versions_data.get("base_version")
            or versions_data.get("current_version")
            or case_data.get("base_version")
            or (f"v{case_data['version']}" if case_data.get("version") is not None else None)
            or task_sel_ver
        )
        selected_ver: str = str(sel_ver_raw).strip() if sel_ver_raw else ""
        if selected_ver and selected_ver.isdigit():
            selected_ver = f"v{selected_ver}"
        if task_sel_ver and (not selected_ver or "draft" in selected_ver.lower()):
            selected_ver = task_sel_ver

        # Scan versions ledger entries (list or dict)
        ledger_entries: list[dict[str, Any]] = []
        raw_hist = versions_data.get("versions") or versions_data.get("history")
        if isinstance(raw_hist, list):
            ledger_entries = [e for e in raw_hist if isinstance(e, dict)]
        elif isinstance(raw_hist, dict):
            for vk, vv in raw_hist.items():
                if isinstance(vv, dict):
                    ledger_entries.append({"version": vk, **vv})
                elif isinstance(vv, str):
                    ledger_entries.append({"version": vk, "file": vv})

        quarantined_list: list[QuarantinedArtifact] = []
        quarantined_names: set[str] = set(task_forbid_files)
        confirmed_prior: list[str] = [
            str(item).strip()
            for item in (versions_data.get("confirmed_edits") or [])
            if str(item).strip()
        ]
        selected_file: Path | None = None
        has_explicit_rollback_cue: bool = bool(
            re.search(r"(?:回退|回溯|rollback|revert|废弃草稿|严禁使用)", task_text, re.I)
        )
        historical_rollback: bool = bool(
            versions_data.get("rollback_to") or (has_explicit_rollback_cue and bool(task_forbid_files))
        )

        # Check explicit figure path in case.json
        fig_spec = case_data.get("figure")
        if isinstance(fig_spec, dict) and fig_spec.get("path"):
            cand_fig = cls._resolve_local_file(input_dir, fig_spec["path"])
            if cand_fig is not None:
                selected_file = cand_fig
        elif isinstance(fig_spec, str):
            cand_fig = cls._resolve_local_file(input_dir, fig_spec)
            if cand_fig is not None:
                selected_file = cand_fig

        # Inspect ledger entries for selected base vs quarantined drafts
        for entry in ledger_entries:
            ver_lbl: str = str(entry.get("version") or entry.get("id") or "").strip()
            f_path: Path | None = cls._resolve_local_file(
                input_dir, entry.get("file") or entry.get("image") or entry.get("path")
            )
            st_low: str = str(entry.get("status") or "").strip().lower()
            is_bad: bool = (
                st_low in {"draft", "rejected", "abandoned", "unconfirmed", "quarantined", "superseded"}
                or (f_path is not None and f_path.name.lower() in quarantined_names)
                or ("draft" in ver_lbl.lower())
            )
            if is_bad and f_path is not None:
                quarantined_names.add(f_path.name.lower())
                quarantined_list.append(
                    QuarantinedArtifact(
                        dag_id=format_quarantine_dag_id(ver_lbl or f_path.stem),
                        version_label=ver_lbl or f_path.stem,
                        filename=f_path.name,
                        sha256=DigestVault.file_digest(f_path),
                        reason=str(entry.get("reason") or f"status={st_low or 'unconfirmed_draft'}"),
                    )
                )
                historical_rollback = True
                continue
            if selected_ver and ver_lbl.lower() == selected_ver.lower() and f_path is not None:
                selected_file = f_path
            for ce in entry.get("confirmed_edits") or []:
                if str(ce).strip():
                    confirmed_prior.append(str(ce).strip())
            if isinstance(entry.get("summary"), str) and entry["summary"].strip() and st_low in {"confirmed", "approved", "selected"}:
                confirmed_prior.append(f"{ver_lbl}: {entry['summary'].strip()}")

        # Direct current_image / base_image keys in versions.json
        if selected_file is None:
            for key in ("authoritative_image", "selected_image", "base_image", "current_image"):
                cand = cls._resolve_local_file(input_dir, versions_data.get(key))
                if cand is not None and cand.name.lower() not in quarantined_names:
                    selected_file = cand
                    break

        # Match selected_ver filename (e.g. v2.png or v2.svg) if still unresolved
        if selected_file is None and selected_ver:
            for p in svgs + rasters:
                if p.name.lower() in quarantined_names:
                    continue
                if p.stem.lower() == selected_ver.lower() or p.stem.lower().endswith(f"_{selected_ver.lower()}"):
                    selected_file = p
                    break

        # Reference raster detection
        ref_raster: Path | None = None
        for rkey in ("reference_image", "reference_figure", "reference"):
            cand_ref = cls._resolve_local_file(input_dir, versions_data.get(rkey) or case_data.get(rkey))
            if cand_ref is not None and cand_ref.suffix.lower() in RASTER_EXTS:
                ref_raster = cand_ref
                break
        if ref_raster is None:
            for rp in rasters:
                if "reference" in rp.stem.lower() or rp.stem.lower() in {"ref", "legend_ref"}:
                    ref_raster = rp
                    break

        # Quarantine any on-disk *_draft* / forbidden / newer-than-selected files not yet quarantined
        sel_num: int = parse_version_number(selected_ver) if selected_ver else 0
        already_q_files: set[str] = {q.filename.lower() for q in quarantined_list}
        for media in svgs + rasters:
            mlow: str = media.name.lower()
            if ref_raster is not None and media.resolve() == ref_raster.resolve():
                continue
            if selected_file is not None and media.resolve() == selected_file.resolve():
                continue
            m_ver = re.search(r"(?:^|[_\-])v(\d+)", media.stem, re.I)
            is_newer_superseded: bool = bool(sel_num > 0 and m_ver and int(m_ver.group(1)) > sel_num)
            is_explicit_bad: bool = (
                mlow in quarantined_names
                or "draft" in media.stem.lower()
                or "reject" in media.stem.lower()
                or is_newer_superseded
            )
            if is_explicit_bad and mlow not in already_q_files:
                already_q_files.add(mlow)
                quarantined_names.add(mlow)
                ver_tag: str = f"v{m_ver.group(1)}_draft" if m_ver else (
                    f"v{sel_num + 1}_draft" if sel_num > 0 else media.stem
                )
                quarantined_list.append(
                    QuarantinedArtifact(
                        dag_id=format_quarantine_dag_id(ver_tag),
                        version_label=media.stem,
                        filename=media.name,
                        sha256=DigestVault.file_digest(media),
                        reason="superseded_or_unconfirmed_draft",
                    )
                )
                historical_rollback = True

        # Fallback authoritative base selection if still None
        if selected_file is None:
            eligible_svgs = [s for s in svgs if s.name.lower() not in quarantined_names]
            eligible_rasters = [
                r
                for r in rasters
                if r.name.lower() not in quarantined_names
                and (ref_raster is None or r.resolve() != ref_raster.resolve())
            ]
            if eligible_svgs:
                selected_file = eligible_svgs[-1]
            elif eligible_rasters:
                # Prefer current.png, original.png, or highest non-quarantined vN.png
                by_name = {r.name.lower(): r for r in eligible_rasters}
                selected_file = (
                    by_name.get("current.png")
                    or by_name.get("original.png")
                    or eligible_rasters[-1]
                )

        # Resolve modality & validate media decodability/well-formedness strictly
        base_svg: Path | None = None
        base_raster: Path | None = None
        if selected_file is not None:
            if selected_file.suffix.lower() in SVG_EXTS:
                ok_media, media_err = cls._validate_media(selected_file, is_svg=True)
                if ok_media:
                    base_svg = selected_file
                    modality = Modality.SVG
                else:
                    warnings.append(media_err or "corrupt_svg_xml")
                    modality = Modality.MISSING
            else:
                ok_media, media_err = cls._validate_media(selected_file, is_svg=False)
                if ok_media:
                    base_raster = selected_file
                    modality = Modality.RASTER
                else:
                    warnings.append(media_err or "corrupt_raster_image")
                    modality = Modality.MISSING
        else:
            modality = Modality.MISSING

        if ref_raster is not None:
            ok_ref, ref_err = cls._validate_media(ref_raster, is_svg=False)
            if not ok_ref:
                warnings.append(ref_err or "corrupt_reference_raster")
                ref_raster = None

        if not selected_ver:
            if selected_file is not None:
                mv = re.search(r"v(\d+)", selected_file.stem, re.I)
                selected_ver = f"v{mv.group(1)}" if mv else "v1"
            else:
                selected_ver = "v1"

        base_size: tuple[int, int] = cls._read_image_size(base_svg or base_raster)
        if modality == Modality.RASTER and (base_size[0] <= 0 or base_size[1] <= 0):
            warnings.append("zero_dimension_base_raster")
            base_raster = None
            modality = Modality.MISSING
        ref_size: tuple[int, int] = cls._read_image_size(ref_raster)

        # Collect ancestor files (older vK files strictly below selected_ver)
        cur_num: int = parse_version_number(selected_ver)
        ancestors: list[AncestorArtifact] = []
        for media in svgs + rasters:
            if selected_file is not None and media.resolve() == selected_file.resolve():
                continue
            if ref_raster is not None and media.resolve() == ref_raster.resolve():
                continue
            if media.name.lower() in quarantined_names:
                continue
            mv = re.search(r"(?:^|[_\-])v(\d+)", media.stem, re.I)
            if mv and int(mv.group(1)) < cur_num:
                ancestors.append(
                    AncestorArtifact(
                        version_label=f"v{mv.group(1)}",
                        filename=media.name,
                        sha256=DigestVault.file_digest(media),
                        path=media,
                    )
                )

        # Protected regions & IDs (from versions.json, selected ledger entry, capability_scope.json, case.json, task.md)
        entry_prot_regions: list[Any] = []
        for entry in ledger_entries:
            ver_lbl = str(entry.get("version") or entry.get("id") or "").strip()
            if (selected_ver and ver_lbl.lower() == selected_ver.lower()) or bool(entry.get("is_current")):
                entry_prot_regions.extend(list(entry.get("protected_regions") or []))

        raw_prot_regions: list[Any] = (
            list(versions_data.get("protected_regions") or [])
            + entry_prot_regions
            + list(cap_data.get("protected_regions") or [])
            + list(case_data.get("protected_regions") or [])
        )
        # Also pick up bracketed coordinates adjacent to "保护" / "preserve" / "protected" in task.md
        for m in re.finditer(
            r"(?:保护|保留|protected|preserve|confirmed)[^。\n]{0,36}?\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]",
            task_text,
            re.I,
        ):
            raw_prot_regions.append([float(m.group(i)) for i in range(1, 5)])
        prot_boxes: list[RectBox] = []
        for rp in raw_prot_regions:
            box = RectBox.from_raw(rp, canvas_w=base_size[0], canvas_h=base_size[1])
            if box is not None and box.area > 0 and box not in prot_boxes:
                prot_boxes.append(box)

        declared_targets: list[RectBox] = []
        for rt in list(cap_data.get("target_regions") or []) + list(case_data.get("target_regions") or []):
            tbox = RectBox.from_raw(rt, canvas_w=base_size[0], canvas_h=base_size[1])
            if tbox is not None and tbox.area > 0 and tbox not in declared_targets:
                declared_targets.append(tbox)

        # Also record explicit parent_image from versions.json if not yet in ancestors
        parent_img_cand = cls._resolve_local_file(input_dir, versions_data.get("parent_image"))
        if parent_img_cand is not None and parent_img_cand.is_file():
            if not any(a.path.resolve() == parent_img_cand.resolve() for a in ancestors):
                if selected_file is None or parent_img_cand.resolve() != selected_file.resolve():
                    ancestors.append(
                        AncestorArtifact(
                            version_label=f"v{max(1, cur_num - 1)}",
                            filename=parent_img_cand.name,
                            sha256=DigestVault.file_digest(parent_img_cand),
                            path=parent_img_cand,
                        )
                    )

        prot_ids: tuple[str, ...] = dedupe_ordered(
            list(versions_data.get("protected_ids") or [])
            + list(cap_data.get("protected_ids") or [])
            + list(case_data.get("protected_ids") or [])
        )

        # Infer prior edit regions by diffing ancestor vs base raster
        inferred_prior = cls._infer_prior_diffs(ancestors, base_raster)

        # Output contract & bindings
        raw_contract = case_data.get("output_contract")
        output_contract: dict[str, Any] = dict(raw_contract) if isinstance(raw_contract, dict) else {}
        bindings = ContractInspector.extract_bindings(output_contract)

        # Plan Turn-1 deterministic ops
        planned_raster: tuple[dict[str, Any], ...] = ()
        planned_svg: tuple[dict[str, Any], ...] = ()
        match modality:
            case Modality.SVG:
                planned_svg = cls._extract_svg_ops(case_data, task_text)
            case Modality.RASTER | Modality.HYBRID:
                planned_raster = cls._extract_raster_ops(
                    case_data,
                    task_text,
                    base_raster,
                    base_size,
                    ref_raster,
                    ref_size,
                    prot_boxes,
                    declared_targets,
                )
            case Modality.MISSING:
                warnings.append("missing_authoritative_base_media")

        # Exclude target edit boxes from inferred prior regions so they never block explicit edit targets
        edit_boxes_for_filter: list[RectBox] = []
        for op in planned_raster:
            b = RectBox.from_raw(op.get("dst_rect") or op.get("rect"), canvas_w=base_size[0], canvas_h=base_size[1])
            if b is not None:
                edit_boxes_for_filter.append(b)
        safe_inferred = filter_rects_not_overlapping(inferred_prior, edit_boxes_for_filter)

        runtime_cap = RuntimeProbe.inspect(input_dir, native_flag=native_flag)

        return CaseBlueprint(
            case_id=case_id,
            title=title,
            topology_tag=topo_tag,
            input_dir=input_dir,
            case_file=case_file,
            modality=modality,
            base_version=selected_ver,
            base_raster=base_raster,
            base_svg=base_svg,
            base_size=base_size,
            reference_raster=ref_raster,
            reference_size=ref_size,
            historical_rollback=historical_rollback,
            ancestors=tuple(ancestors),
            quarantined=tuple(quarantined_list),
            confirmed_prior_edits=dedupe_ordered(confirmed_prior),
            protected_regions=tuple(prot_boxes),
            inferred_prior_regions=safe_inferred,
            protected_ids=prot_ids,
            allowed_operations=allowed_ops,
            forbidden_operations=forbidden_ops,
            planned_raster_ops=planned_raster,
            planned_svg_ops=planned_svg,
            output_contract=output_contract,
            contract_bindings=bindings,
            task_text=task_text,
            runtime_cap=runtime_cap,
            warnings=dedupe_ordered(warnings),
        )
