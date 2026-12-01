"""File layout for one Desktop run: desktop_runs/<run_id>/..."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Optional

from app.desktop.settings import runs_dir


def _safe(run_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", run_id or ""):
        raise ValueError("Invalid run id.")
    return run_id


def run_dir(run_id: str) -> Path:
    d = runs_dir() / _safe(run_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def write_json(run_id: str, name: str, data: Any) -> Path:
    p = run_dir(run_id) / name
    p.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    return p


def read_json(run_id: str, name: str) -> Optional[Any]:
    p = run_dir(run_id) / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def package_path(run_id: str) -> Path:
    return run_dir(run_id) / "package.zip"


def has_package(run_id: str) -> bool:
    return package_path(run_id).exists() and (run_dir(run_id) / "plan.json").exists()


def has_results(run_id: str) -> bool:
    return (run_dir(run_id) / "results.json").exists()
