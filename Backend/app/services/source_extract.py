"""Pick the right extractor for an uploaded source file.

.dxp          -> Spotfire (existing extractor, unchanged)
.twb / .twbx  -> Tableau
"""
from __future__ import annotations

from typing import Any

SPOTFIRE_EXTS = (".dxp",)
TABLEAU_EXTS = (".twb", ".twbx")
SUPPORTED_EXTS = SPOTFIRE_EXTS + TABLEAU_EXTS


class UnsupportedSourceFile(ValueError):
    """The uploaded file type is not a supported BI source."""


def detect_platform(filename: str) -> str:
    low = (filename or "").lower()
    if low.endswith(SPOTFIRE_EXTS):
        return "spotfire"
    if low.endswith(TABLEAU_EXTS):
        return "tableau"
    raise UnsupportedSourceFile(
        f"Unsupported file type for '{filename}'. Upload a Spotfire .dxp or a Tableau .twb/.twbx."
    )


def extract_source_metadata(file_bytes: bytes, filename: str) -> tuple[str, list[dict[str, Any]]]:
    """-> (platform, items). Items use the canonical inventory dict shape."""
    platform = detect_platform(filename)
    if platform == "tableau":
        from app.services.tableau_service import extract_twb_metadata
        return platform, extract_twb_metadata(file_bytes, filename)
    from app.services.upload_service import extract_dxp_metadata
    return platform, extract_dxp_metadata(file_bytes, filename)
