#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Clean-room continuity-guard toolkit for scientific figure local edits."""
from __future__ import annotations

__version__ = "2.1.0"

from .lineage_resolver import (
    AssetDescriptor,
    ContinuityBriefComposer,
    CrossResolutionBridge,
    LineageBundle,
    LineageResolver,
    RuntimeDiscovery,
    VersionEntry,
)
from .pixel_compositor import (
    ColorScience,
    ContinuityMetrics,
    PixelCompositor,
    RegionSpec,
    RegistrationEngine,
)
from .vector_surgeon import (
    SvgPatchOutcome,
    VectorSurgeon,
)
from .delivery_auditor import (
    AuditSummary,
    ComparisonPanelBuilder,
    DeliveryAuditor,
    FontCatalog,
)

__all__ = [
    "__version__",
    "AssetDescriptor",
    "AuditSummary",
    "ColorScience",
    "ComparisonPanelBuilder",
    "ContinuityBriefComposer",
    "ContinuityMetrics",
    "CrossResolutionBridge",
    "DeliveryAuditor",
    "FontCatalog",
    "LineageBundle",
    "LineageResolver",
    "PixelCompositor",
    "RegionSpec",
    "RegistrationEngine",
    "RuntimeDiscovery",
    "SvgPatchOutcome",
    "VectorSurgeon",
    "VersionEntry",
]
