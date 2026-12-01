"""All Power BI settings come from environment variables (.env).

Moving from the trial workspace to the real one = change POWERBI_WORKSPACE_ID
(and the tenant/client values). Nothing else.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[2]

# Always load Backend/.env, whatever directory uvicorn was started from.
load_dotenv(BACKEND_ROOT / ".env")


class PowerBIConfigError(RuntimeError):
    pass


def enabled() -> bool:
    """True when the real Power BI target should run.

    Explicit ASSUREBI_TARGET_MODE=POWERBI turns it on. If the variable is not
    set at all, it turns itself on as soon as tenant + workspace are filled in,
    so a missing/typo'd mode line can no longer silently fall back to the
    'local evaluation mode' stubs. Set ASSUREBI_TARGET_MODE=LOCAL to force stubs.
    """
    mode = os.getenv("ASSUREBI_TARGET_MODE", "").strip().upper()
    if mode == "POWERBI":
        return True
    if mode:  # LOCAL / anything else = explicit opt-out
        return False
    return bool((os.getenv("POWERBI_TENANT_ID") or "").strip()
                and (os.getenv("POWERBI_WORKSPACE_ID") or "").strip())


def status() -> dict:
    """Diagnostics for /v1/powerbi/status and the startup log (no secrets)."""
    missing = [n for n in ("POWERBI_TENANT_ID", "POWERBI_WORKSPACE_ID")
               if not (os.getenv(n) or "").strip()]
    return {
        "enabled": enabled(),
        "targetMode": (os.getenv("ASSUREBI_TARGET_MODE") or "").strip() or None,
        "envFile": str(BACKEND_ROOT / ".env"),
        "envFileExists": (BACKEND_ROOT / ".env").exists(),
        "missing": missing,
        "authMode": "service-principal" if _opt("POWERBI_CLIENT_SECRET") else "user-device-code",
        "ready": enabled() and not missing,
    }


def _req(name: str) -> str:
    v = (os.getenv(name) or "").strip()
    if not v or v.startswith("#"):
        raise PowerBIConfigError(f"Required environment variable '{name}' is not set.")
    return v


def _opt(name: str) -> Optional[str]:
    v = (os.getenv(name) or "").strip()
    if v.startswith("#"):  # "KEY=   # comment" is parsed by dotenv as the value "# comment"
        return None
    return v or None


def _int(name: str, default: int) -> int:
    raw = _opt(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise PowerBIConfigError(f"'{name}' must be an integer.") from exc
    if value <= 0:
        raise PowerBIConfigError(f"'{name}' must be greater than zero.")
    return value


@dataclass(frozen=True)
class Settings:
    tenant_id: str
    client_id: str
    client_secret: Optional[str]      # set -> service principal; unset -> device-code login
    workspace_id: str
    authority: str
    pbi_api: str
    fabric_api: str
    report_id_override: Optional[str]  # use an existing report instead of generating one
    oracle_file: Optional[Path]
    abs_tol: Optional[str]            # set -> tolerance counts as APPROVED
    rel_tol_pct: Optional[str]
    source_data_dir: Optional[Path]   # fallback when the DXP has no readable embedded data
    store_dir: Path
    max_embed_rows: int
    slice_max_card: int
    slices_per_table: int
    http_timeout: int
    poll_interval: int
    poll_timeout: int


def load_settings() -> Settings:
    oracle = _opt("ASSUREBI_ORACLE_FILE")
    src_dir = _opt("ASSUREBI_SOURCE_DATA_DIR")
    if src_dir:
        _p = Path(src_dir)
        if not _p.is_absolute():  # relative paths are relative to Backend/, not the cwd
            src_dir = str(BACKEND_ROOT / _p)
    elif (BACKEND_ROOT / "source_data").is_dir():
        src_dir = str(BACKEND_ROOT / "source_data")  # default drop-in folder
    return Settings(
        tenant_id=_req("POWERBI_TENANT_ID"),
        client_id=_opt("POWERBI_CLIENT_ID") or "04b07795-8ddb-461a-bbee-02f9e1bf7b46",
        client_secret=_opt("POWERBI_CLIENT_SECRET"),
        workspace_id=_req("POWERBI_WORKSPACE_ID"),
        authority=(_opt("POWERBI_AUTHORITY") or "https://login.microsoftonline.com").rstrip("/"),
        pbi_api=(_opt("POWERBI_API_BASE_URL") or "https://api.powerbi.com/v1.0/myorg").rstrip("/"),
        fabric_api=(_opt("FABRIC_API_BASE_URL") or "https://api.fabric.microsoft.com/v1").rstrip("/"),
        report_id_override=_opt("POWERBI_REPORT_ID"),
        oracle_file=Path(oracle) if oracle else None,
        abs_tol=_opt("ASSUREBI_ABS_TOL"),
        rel_tol_pct=_opt("ASSUREBI_REL_TOL_PCT"),
        source_data_dir=Path(src_dir) if src_dir else None,
        store_dir=Path(_opt("ASSUREBI_SOURCE_STORE") or str(BACKEND_ROOT / "source_store")),
        max_embed_rows=_int("ASSUREBI_MAX_EMBED_ROWS", 200000),
        slice_max_card=_int("ASSUREBI_SLICE_MAX_CARD", 25),
        slices_per_table=_int("ASSUREBI_SLICES_PER_TABLE", 2),
        http_timeout=_int("POWERBI_HTTP_TIMEOUT_SECONDS", 120),
        poll_interval=_int("POWERBI_POLL_INTERVAL_SECONDS", 3),
        poll_timeout=_int("POWERBI_POLL_TIMEOUT_SECONDS", 600),
    )
