"""
app/comparator.py  -  drop-in replacement.

Three-way comparison: Spotfire (source) vs Power BI (target) vs approved ORACLE.

  source = target = oracle          -> PASS
  source = oracle, target differs   -> FAIL          MIGRATION_DEFECT
  target = oracle, source differs   -> INCONCLUSIVE  POSSIBLE_SOURCE_DEFECT
  source = target, both != oracle   -> FAIL          LEGACY_DEFECT_COPIED
  all three differ                  -> BLOCKED       NEEDS_BUSINESS_REVIEW

No approved oracle -> PARITY mode (source vs target only, strict default
tolerance). Parity can FAIL or be INCONCLUSIVE, but it can NEVER be PASS.
Default tolerance is never certifiable and is never widened automatically.

Entry points
  classify_verdict(source, target, tolerance_pct, **flags)  legacy 2-way shim,
        same signature/return as the old file -> (status, abs_diff, rel_diff_pct)
  classify_three_way(source, target, oracle, abs_tol, rel_tol_pct, ...)  dict
  compare_metric(src, tgt, oracle=None, abs_tol=None, rel_tol_pct=None, ...) dict
  compare_datasets(source_rows, target_rows, key_fields, value_field,
                   oracle_rows=None, abs_tol=None, rel_tol_pct=None, ...)  list
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Optional

PASS, FAIL, BLOCKED, INCONCLUSIVE, SKIPPED = (
    "PASS", "FAIL", "BLOCKED", "INCONCLUSIVE", "SKIPPED",
)
NON_PASSING = {FAIL, BLOCKED, INCONCLUSIVE, SKIPPED}

NUMERIC_KINDS = {"ZERO", "VALUE"}
NULL_KINDS = {"NULL", "EMPTY_STRING"}

# Strict, UNAPPROVED fallback used only when the user supplies no tolerance.
DEFAULT_ABS_TOL = "0.01"
DEFAULT_REL_TOL_PCT = "0"
APPROVED = "APPROVED"
DEFAULT_UNAPPROVED = "DEFAULT_UNAPPROVED"


# ----------------------------------------------------------------- numbers --
def to_decimal(value: Any) -> Optional[Decimal]:
    """Finite Decimal or None. Never raises, never uses float arithmetic."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return parsed if parsed.is_finite() else None


def parse_tolerance(abs_tol: Any, rel_tol_pct: Any):
    """(abs_tol, rel_tol_pct) as Decimals, or None if invalid/negative."""
    a, r = to_decimal(abs_tol), to_decimal(rel_tol_pct)
    if a is None or r is None or a < 0 or r < 0:
        return None
    return a, r


def values_match(expected: Decimal, actual: Decimal,
                 abs_tol: Decimal, rel_tol_pct: Decimal) -> bool:
    """No rounding before comparison."""
    limit = max(abs_tol, abs(expected) * rel_tol_pct / Decimal(100))
    return abs(expected - actual) <= limit


def matches(expected: Any, actual: Any,
            abs_tol: Any = DEFAULT_ABS_TOL,
            rel_tol_pct: Any = DEFAULT_REL_TOL_PCT) -> bool:
    """rel_tol_pct is a PERCENT (0.1 = 0.1%). Bad input -> False, no crash."""
    tol = parse_tolerance(abs_tol, rel_tol_pct)
    e, a = to_decimal(expected), to_decimal(actual)
    if tol is None or e is None or a is None:
        return False
    return values_match(e, a, *tol)


# ------------------------------------------------------------ value kinds --
def classify_value_kind(row: dict, field: str) -> str:
    """MISSING_FIELD | NULL | EMPTY_STRING | ZERO | VALUE | INVALID."""
    if field not in row:
        return "MISSING_FIELD"
    value = row[field]
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "INVALID"
    if isinstance(value, str) and value.strip() == "":
        return "EMPTY_STRING"
    parsed = to_decimal(value)
    if parsed is None:
        return "INVALID"
    return "ZERO" if parsed == 0 else "VALUE"


# --------------------------------------------------------------- helpers --
def _decide(s_ok: bool, t_ok: bool, st_ok: bool):
    if s_ok and t_ok:
        return PASS, "MATCH_ALL", "Source, target and oracle agree."
    if s_ok:
        return (FAIL, "MIGRATION_DEFECT",
                "Source matches the oracle but the target differs.")
    if t_ok:
        return (INCONCLUSIVE, "POSSIBLE_SOURCE_DEFECT",
                "Target matches the oracle but the legacy source differs. "
                "The business owner must confirm before this can pass.")
    if st_ok:
        return (FAIL, "LEGACY_DEFECT_COPIED",
                "Source and target match each other but both differ from "
                "the oracle. A legacy defect was copied forward.")
    return (BLOCKED, "NEEDS_BUSINESS_REVIEW",
            "Source, target and oracle all differ.")


def _parity(ok: bool):
    if ok:
        return (INCONCLUSIVE, "PARITY_MATCH_UNVERIFIED",
                "No approved oracle: source and target agree, but that is not "
                "proof of correctness. Needs human review.")
    return (FAIL, "PARITY_MISMATCH",
            "No approved oracle: source and target differ.")


def _diffs(reference: Optional[Decimal], target: Optional[Decimal]):
    """Absolute and relative (% of reference) difference. A zero reference
    with a non-zero difference is 100%, never silently 0%."""
    if reference is None or target is None:
        return 0.0, 0.0
    diff = abs(target - reference)
    if reference != 0:
        rel = diff / abs(reference) * Decimal(100)
    else:
        rel = Decimal(100) if diff != 0 else Decimal(0)
    return float(diff), float(rel)


def _out(status, classification, reason, ref=None, tgt=None, **extra):
    a, r = _diffs(ref, tgt)
    return {"status": status, "classification": classification,
            "reason": reason, "absoluteDiff": a, "relativeDiffPct": r, **extra}


def _gate(is_skipped, is_truncated, is_access_denied, is_missing_logic):
    """Incomplete evidence can never pass. Returns a result dict or None."""
    if is_skipped:
        return _out(SKIPPED, "TEST_NOT_EXECUTED",
                    "The test was not executed (no execution route).")
    if is_truncated:
        return _out(INCONCLUSIVE, "RESULT_TRUNCATED",
                    "The result was truncated before completion.")
    if is_access_denied:
        return _out(BLOCKED, "ACCESS_DENIED",
                    "Access was denied while reading a result.")
    if is_missing_logic:
        return _out(BLOCKED, "TARGET_LOGIC_MISSING",
                    "The target has no implementation for this metric.")
    return None


def _resolve_tolerance(abs_tol, rel_tol_pct):
    """-> (tol_tuple_or_None, tolerance_source). Blank both -> strict default
    (UNAPPROVED). One blank -> that one is 0. Invalid -> (None, APPROVED)."""
    if abs_tol is None and rel_tol_pct is None:
        return parse_tolerance(DEFAULT_ABS_TOL, DEFAULT_REL_TOL_PCT), DEFAULT_UNAPPROVED
    a = "0" if abs_tol is None else abs_tol
    r = "0" if rel_tol_pct is None else rel_tol_pct
    return parse_tolerance(a, r), APPROVED


def _cap_default(status, cls, reason, tol_source):
    """A PASS on the unapproved default tolerance is not certifiable."""
    if status == PASS and tol_source == DEFAULT_UNAPPROVED:
        return (INCONCLUSIVE, "DEFAULT_TOLERANCE_NOT_APPROVED",
                "All values agree, but only under the unapproved default "
                "tolerance. The KPI owner must approve a tolerance.")
    return status, cls, reason


# ------------------------------------------------- single metric: 3-way API --
def classify_three_way(
    source: Any, target: Any, oracle: Any,
    abs_tol: Any, rel_tol_pct: Any,
    *,
    oracle_approved: bool = True,
    is_skipped: bool = False,
    is_missing_logic: bool = False,
    is_truncated: bool = False,
    is_access_denied: bool = False,
) -> dict[str, Any]:
    gated = _gate(is_skipped, is_truncated, is_access_denied, is_missing_logic)
    if gated:
        return gated
    tol = parse_tolerance(abs_tol, rel_tol_pct)
    if tol is None:
        return _out(BLOCKED, "INVALID_TOLERANCE",
                    "Tolerance is missing, negative or not numeric.")
    s, t, o = to_decimal(source), to_decimal(target), to_decimal(oracle)
    if s is None or t is None:
        return _out(BLOCKED, "RESULT_MISSING",
                    "A source or target value is missing or not numeric.")
    if o is None or not oracle_approved:
        return _out(BLOCKED, "ORACLE_MISSING",
                    "No approved oracle value exists.", s, t)
    status, cls, reason = _decide(values_match(o, s, *tol),
                                  values_match(o, t, *tol),
                                  values_match(s, t, *tol))
    return _out(status, cls, reason, o, t)


# --------------------------------------------- single metric: smart wrapper --
def compare_metric(
    source: Any, target: Any, oracle: Any = None,
    abs_tol: Any = None, rel_tol_pct: Any = None,
    *,
    oracle_approved: bool = False,
    is_skipped: bool = False,
    is_missing_logic: bool = False,
    is_truncated: bool = False,
    is_access_denied: bool = False,
) -> dict[str, Any]:
    """Approved oracle -> three-way. Otherwise parity only (never PASS).
    Blank tolerance -> strict default, labelled DEFAULT_UNAPPROVED."""
    gated = _gate(is_skipped, is_truncated, is_access_denied, is_missing_logic)
    tol, tol_source = _resolve_tolerance(abs_tol, rel_tol_pct)
    if gated:
        return {**gated, "tolerance_source": tol_source, "mode": "N/A"}
    if tol is None:
        return {**_out(BLOCKED, "INVALID_TOLERANCE",
                       "Tolerance is negative or not numeric."),
                "tolerance_source": tol_source, "mode": "N/A"}
    s, t = to_decimal(source), to_decimal(target)
    if s is None or t is None:
        return {**_out(BLOCKED, "RESULT_MISSING",
                       "A source or target value is missing or not numeric."),
                "tolerance_source": tol_source, "mode": "N/A"}

    o = to_decimal(oracle)
    if o is not None and oracle_approved:
        status, cls, reason = _decide(values_match(o, s, *tol),
                                      values_match(o, t, *tol),
                                      values_match(s, t, *tol))
        status, cls, reason = _cap_default(status, cls, reason, tol_source)
        return {**_out(status, cls, reason, o, t),
                "tolerance_source": tol_source, "mode": "THREE_WAY"}

    status, cls, reason = _parity(values_match(s, t, *tol))
    return {**_out(status, cls, reason, s, t),
            "tolerance_source": tol_source, "mode": "PARITY_ONLY"}


# ------------------------------------------------ LEGACY shim (old fixture) --
def classify_verdict(
    source_value, target_value, tolerance_pct,
    is_skipped: bool = False,
    is_missing_logic: bool = False,
    is_truncated: bool = False,
    is_access_denied: bool = False,
    is_approximate: bool = False,
):
    """Legacy 2-way entry point (no oracle). Same signature and return type as
    the old file: (status, abs_diff, rel_diff_pct). tolerance_pct is a percent.
    is_approximate is accepted so old callers don't crash, but is IGNORED.
    A match is parity only, so it returns INCONCLUSIVE, never PASS."""
    if is_skipped:
        return SKIPPED, 0.0, 0.0
    if is_truncated:
        return INCONCLUSIVE, 0.0, 0.0
    if is_missing_logic or is_access_denied:
        return BLOCKED, 0.0, 0.0
    s, t = to_decimal(source_value), to_decimal(target_value)
    tol = parse_tolerance("0", tolerance_pct)
    if s is None or t is None or tol is None:
        return BLOCKED, 0.0, 0.0
    abs_d, rel_d = _diffs(s, t)
    if values_match(s, t, *tol):
        return INCONCLUSIVE, abs_d, rel_d
    return FAIL, abs_d, rel_d


# ------------------------------------------------------------ duplicate keys --
def find_duplicate_keys(rows: list, key_fields: list) -> set:
    """Keys appearing more than once (grain violation). Rows with a missing or
    blank key field are also reported, because they cannot be matched."""
    seen: dict = {}
    duplicates: set = set()
    for row in rows:
        key = tuple(row.get(f) for f in key_fields)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 1 or any(k is None or k == "" for k in key):
            duplicates.add(key)
    return duplicates


# -------------------------------------------------------- dataset-level API --
def compare_datasets(
    source_rows: list,
    target_rows: list,
    key_fields: list,
    value_field: str,
    oracle_rows: Optional[list] = None,
    abs_tol: Any = None,
    rel_tol_pct: Any = None,
    *,
    null_policy_approved: bool = False,
    results_complete: bool = True,
) -> list[dict[str, Any]]:
    """
    Row-by-row comparison keyed by key_fields. First four arguments keep the
    OLD order, so existing callers still work.

    oracle_rows given  -> three-way. None -> parity only (never PASS).
    abs_tol/rel_tol_pct both None -> strict default, DEFAULT_UNAPPROVED
    (a would-be PASS becomes INCONCLUSIVE).
    results_complete=False -> every row INCONCLUSIVE.
    null_policy_approved: a NULL/EMPTY match passes only under an approved
    null policy; otherwise it is INCONCLUSIVE.
    """
    oracle_mode = oracle_rows is not None
    tol, tol_source = _resolve_tolerance(abs_tol, rel_tol_pct)
    mode = "THREE_WAY" if oracle_mode else "PARITY_ONLY"

    def blanket(status, cls, reason):
        keys = {tuple(r.get(f) for f in key_fields)
                for r in (source_rows + target_rows + (oracle_rows or []))}
        return [{"key": dict(zip(key_fields, k)), "source_value": None,
                 "target_value": None, "oracle_value": None,
                 "verdict": status, "classification": cls, "reason": reason,
                 "tolerance_source": tol_source, "mode": mode}
                for k in sorted(keys, key=lambda k: [str(x) for x in k])]

    if tol is None:
        return blanket(BLOCKED, "INVALID_TOLERANCE",
                       "Tolerance is negative or not numeric.")
    if not results_complete:
        return blanket(INCONCLUSIVE, "RESULT_TRUNCATED",
                       "A result set was incomplete; nothing can pass.")

    sets = {"source": source_rows, "target": target_rows}
    if oracle_mode:
        sets["oracle"] = oracle_rows
    dups = {n: find_duplicate_keys(r, key_fields) for n, r in sets.items()}

    def lookup(rows):
        d: dict = {}
        for row in rows:
            d.setdefault(tuple(row.get(f) for f in key_fields), row)
        return d

    look = {n: lookup(r) for n, r in sets.items()}
    all_keys = set().union(*[set(l) for l in look.values()])
    results: list[dict[str, Any]] = []

    for key in sorted(all_keys, key=lambda k: [str(x) for x in k]):
        base = {"key": dict(zip(key_fields, key)), "source_value": None,
                "target_value": None, "oracle_value": None,
                "tolerance_source": tol_source, "mode": mode}

        def emit(verdict, cls, reason, **extra):
            results.append({**base, **extra, "verdict": verdict,
                            "classification": cls, "reason": reason})

        if any(key in dups[n] for n in sets):
            emit(BLOCKED, "GRAIN_VIOLATION",
                 "Duplicate or blank key - grain violated, cannot safely compare.")
            continue

        src, tgt = look["source"].get(key), look["target"].get(key)
        orc = look["oracle"].get(key) if oracle_mode else None

        if src is None or tgt is None:
            emit(FAIL, "ROW_MISSING",
                 "Row missing on source or target - missing and extra rows fail.")
            continue
        if oracle_mode and orc is None:
            emit(BLOCKED, "ORACLE_MISSING",
                 "No approved oracle row exists for this key.")
            continue

        rows3 = (src, tgt, orc) if oracle_mode else (src, tgt)
        kinds = [classify_value_kind(r, value_field) for r in rows3]
        vals = [r.get(value_field) for r in rows3]
        shown = {"source_value": vals[0], "target_value": vals[1]}
        if oracle_mode:
            shown["oracle_value"] = vals[2]

        if "MISSING_FIELD" in kinds:
            emit(FAIL, "SCHEMA_FIELD_MISSING",
                 f"Kinds are {kinds}; the value field is absent on at least "
                 "one side - a missing field is a schema failure.", **shown)
            continue
        if "INVALID" in kinds:
            emit(BLOCKED, "INVALID_VALUE",
                 f"Kinds are {kinds}; a non-numeric value cannot be compared.",
                 **shown)
            continue
        if all(k in NUMERIC_KINDS for k in kinds):
            d = [to_decimal(v) for v in vals]
            if oracle_mode:
                s, t, o = d
                status, cls, reason = _decide(values_match(o, s, *tol),
                                              values_match(o, t, *tol),
                                              values_match(s, t, *tol))
                status, cls, reason = _cap_default(status, cls, reason, tol_source)
            else:
                status, cls, reason = _parity(values_match(d[0], d[1], *tol))
            emit(status, cls, reason, **shown)
            continue

        # At least one side NULL / EMPTY_STRING: compare by kind.
        if oracle_mode:
            status, cls, reason = _decide(kinds[0] == kinds[2],
                                          kinds[1] == kinds[2],
                                          kinds[0] == kinds[1])
        else:
            status, cls, reason = _parity(kinds[0] == kinds[1])

        if status == PASS and kinds[0] in NULL_KINDS and not null_policy_approved:
            status, cls, reason = (
                INCONCLUSIVE, "NULL_POLICY_NOT_APPROVED",
                f"All sides are {kinds[0]}, but no approved null policy exists.")
        else:
            reason = f"{reason} (kinds: {', '.join(kinds)})"
        emit(status, cls, reason, **shown)

    return results