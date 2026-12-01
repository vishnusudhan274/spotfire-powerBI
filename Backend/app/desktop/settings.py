"""Desktop-mode settings. No tenant / workspace / credentials are needed.

Returns the same Settings dataclass the rest of the code (source_data, queries,
model_builder, oracle handling) already understands, with placeholder Power BI
fields that Desktop mode never uses.
"""
from __future__ import annotations

import os
from pathlib import Path

from app.powerbi import config as cfg
from app.powerbi.config import BACKEND_ROOT, Settings, _int, _opt

MODE = "DESKTOP"


def enabled() -> bool:
    return (os.getenv("ASSUREBI_TARGET_MODE") or "").strip().upper() == MODE


def runs_dir() -> Path:
    return Path(_opt("ASSUREBI_DESKTOP_RUNS_DIR") or str(BACKEND_ROOT / "desktop_runs"))


def public_url() -> str:
    """Address the agent on the Desktop machine uses to reach this backend."""
    return (_opt("ASSUREBI_PUBLIC_URL") or "http://127.0.0.1:8000").rstrip("/")


def include_visuals() -> bool:
    return (_opt("ASSUREBI_DESKTOP_VISUALS") or "1").strip() not in ("0", "false", "no")


def kpi_cards_mode() -> str:
    """Where the validation KPI cards go in the Power BI report (ASSUREBI_DESKTOP_KPI_CARDS):
    page  = on their own last page 'Validation' (default; the Spotfire pages stay clean)
    strip = a row of cards on top of the first Spotfire page (one dashboard)
    none  = no cards"""
    v = (_opt("ASSUREBI_DESKTOP_KPI_CARDS") or "page").strip().lower()
    return v if v in ("page", "strip", "none") else "page"


def load_settings() -> Settings:
    oracle = _opt("ASSUREBI_ORACLE_FILE")
    src_dir = _opt("ASSUREBI_SOURCE_DATA_DIR")
    if src_dir:
        p = Path(src_dir)
        if not p.is_absolute():
            src_dir = str(BACKEND_ROOT / p)
    elif (BACKEND_ROOT / "source_data").is_dir():
        src_dir = str(BACKEND_ROOT / "source_data")
    return Settings(
        tenant_id="desktop", client_id="desktop", client_secret=None, workspace_id="desktop",
        authority="", pbi_api="", fabric_api="", report_id_override=None,
        oracle_file=Path(oracle) if oracle else None,
        abs_tol=_opt("ASSUREBI_ABS_TOL"), rel_tol_pct=_opt("ASSUREBI_REL_TOL_PCT"),
        source_data_dir=Path(src_dir) if src_dir else None,
        store_dir=Path(_opt("ASSUREBI_SOURCE_STORE") or str(BACKEND_ROOT / "source_store")),
        max_embed_rows=_int("ASSUREBI_MAX_EMBED_ROWS", 200000),
        slice_max_card=_int("ASSUREBI_SLICE_MAX_CARD", 25),
        slices_per_table=_int("ASSUREBI_SLICES_PER_TABLE", 2),
        http_timeout=120, poll_interval=3, poll_timeout=600,
    )
