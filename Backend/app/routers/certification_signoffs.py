"""
Certification sign-offs (Stage 7, Part 3).

A self-contained FastAPI router. It does not change any existing backend file
except for one line that includes the router (see below).

The "gate" id used here is the id of a workflow STAGE (stages 1 to 5), so each
stage is signed off once per run.

  GET  /v1/projects/{project_id}/apps/{application_id}/certification/signoffs?run_id=...
       -> list every sign-off recorded for that run

  POST /v1/projects/{project_id}/apps/{application_id}/certification/gates/{gate_id}/signoff?run_id=...
       -> record the sign-off of one stage

Rules enforced here
-------------------
  * Role comes from the X-User-Role header (same demo auth as release).
    Allowed to sign: "reviewer", "business_owner".
    Not allowed: "admin", "release_manager", "engineer", "reader".
    Change SIGNING_ROLES below if your organisation differs.
  * Signer name is required (2 to 100 characters), comment is required
    (5 to 500 characters).
  * One sign-off per stage per run. A second request with the same
    Idempotency-Key returns the saved record (safe retry). A second request
    with a different key returns 409.
  * The stage status and score at the moment of signing are stored, so the
    page can mark a sign-off outdated if the stage result changes later.

Storage
-------
  A JSON file (default: certification_signoffs.json in the folder the backend
  is started from, or the path in the SIGNOFF_STORE_PATH environment variable).
  This is fine for a demo. For production, move it into your database.

How to plug it in (one line, where your other routers are included)
-------------------------------------------------------------------
  from app import certification_signoffs          # adjust the import path
  app.include_router(certification_signoffs.router, prefix="/api")   # use the SAME prefix as your other /v1 routers

  The frontend calls  /api/v1/projects/...  so the final URL must match that.

Optional server-side enforcement (recommended)
----------------------------------------------
  In your existing release route, before recording the release, add:

      from app.certification_signoffs import unsigned_gate_ids
      missing = unsigned_gate_ids(project_id, application_id, run_id, stage_ids)
      if missing:
          raise HTTPException(409, detail="Stages are not signed off.")

  where stage_ids is the list of ids of stages 1 to 5.
  Without these lines the page blocks release in the browser only.
"""

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, Field

router = APIRouter(tags=["certification-signoffs"])

STORE_PATH = os.environ.get("SIGNOFF_STORE_PATH", "certification_signoffs.json")
SIGNING_ROLES = {"reviewer", "business_owner"}

_lock = threading.Lock()


class SignoffRequest(BaseModel):
    signedBy: str = Field(..., min_length=2, max_length=100)
    comment: str = Field(..., min_length=5, max_length=500)
    gateStatus: Optional[str] = Field(default=None, max_length=20)
    scorePct: Optional[float] = None


def _key(project_id: str, application_id: str, run_id: str, gate_id: str) -> str:
    return f"{project_id}|{application_id}|{run_id}|{gate_id}"


def _load() -> Dict[str, dict]:
    if not os.path.exists(STORE_PATH):
        return {}
    try:
        with open(STORE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: Dict[str, dict]) -> None:
    folder = os.path.dirname(os.path.abspath(STORE_PATH)) or "."
    fd, tmp_path = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, STORE_PATH)  # atomic replace
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _public(record: dict) -> dict:
    """The record as sent to the browser (no internal fields)."""
    return {k: v for k, v in record.items() if not k.startswith("_")}


def unsigned_gate_ids(
    project_id: str,
    application_id: str,
    run_id: str,
    mandatory_gate_ids: List[str],
) -> List[str]:
    """Return the ids of mandatory gates (stages) that have no sign-off yet."""
    with _lock:
        store = _load()
    return [
        gate_id
        for gate_id in mandatory_gate_ids
        if _key(project_id, application_id, run_id, gate_id) not in store
    ]


@router.get(
    "/v1/projects/{project_id}/apps/{application_id}/certification/signoffs"
)
def list_signoffs(
    project_id: str,
    application_id: str,
    run_id: str = Query(..., min_length=1),
):
    prefix = f"{project_id}|{application_id}|{run_id}|"
    with _lock:
        store = _load()
    items = [_public(v) for k, v in store.items() if k.startswith(prefix)]
    items.sort(key=lambda r: r.get("signedAt", ""))
    return {"runId": run_id, "signoffs": items}


@router.post(
    "/v1/projects/{project_id}/apps/{application_id}/certification/gates/{gate_id}/signoff"
)
def sign_off_gate(
    project_id: str,
    application_id: str,
    gate_id: str,
    body: SignoffRequest,
    run_id: str = Query(..., min_length=1),
    x_user_role: Optional[str] = Header(default=None),
    idempotency_key: Optional[str] = Header(default=None),
):
    role = (x_user_role or "").strip().lower()
    if role not in SIGNING_ROLES:
        raise HTTPException(
            status_code=403,
            detail=f"Role '{role or 'none'}' is not allowed to sign off a gate.",
        )

    signed_by = body.signedBy.strip()
    comment = body.comment.strip()
    if len(signed_by) < 2 or len(comment) < 5:
        raise HTTPException(
            status_code=422,
            detail="Signer name and comment are required.",
        )

    key = _key(project_id, application_id, run_id, gate_id)

    with _lock:
        store = _load()
        existing = store.get(key)

        if existing is not None:
            same_request = (
                idempotency_key is not None
                and existing.get("_idempotencyKey") == idempotency_key
            )
            if same_request:
                return _public(existing)  # safe retry of the same click
            raise HTTPException(
                status_code=409,
                detail="This gate has already been signed off for this run.",
            )

        record = {
            "gateId": gate_id,
            "signedBy": signed_by,
            "role": role,
            "comment": comment,
            "signedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "gateStatus": body.gateStatus,
            "scorePct": body.scorePct,
            "_idempotencyKey": idempotency_key,
        }
        store[key] = record
        _save(store)

    return _public(record)