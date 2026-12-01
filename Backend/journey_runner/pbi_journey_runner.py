from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Locator,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

# ---------------------------------------------------------------------------
# PATH SETUP
# ---------------------------------------------------------------------------

CURRENT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = CURRENT_DIR.parent

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.journey_executor import (  # noqa: E402
    compare_journey_steps,
    summarize_journey,
)

# ---------------------------------------------------------------------------
# CONSTANTS
# ---------------------------------------------------------------------------

DEFAULT_AUTH_FILE = CURRENT_DIR / "playwright_auth.json"
DEFAULT_OUTPUT_DIR = CURRENT_DIR / "output"

# One displayed number: optional "(" or "-", optional currency, digits with
# thousands commas, optional decimals / exponent, optional K/M/B/T suffix,
# optional "%" and closing ")". Parsed with Decimal only (never float).
NUMBER_PATTERN = re.compile(
    r"(?P<open>\()?\s*(?P<neg>-)?\s*[$\u20ac\u00a3\u00a5\u20b9]?\s*"
    r"(?P<num>\d[\d,]*(?:\.\d+)?(?:[eE][+-]?\d+)?|\.\d+)"
    r"\s*(?P<suffix>bn|mn|[KkMmBbTt])?(?![A-Za-z])"
    r"\s*(?P<pct>%)?\s*(?P<close>\))?"
)

SUFFIX_MULTIPLIER = {
    "k": Decimal(10) ** 3,
    "m": Decimal(10) ** 6,
    "mn": Decimal(10) ** 6,
    "b": Decimal(10) ** 9,
    "bn": Decimal(10) ** 9,
    "t": Decimal(10) ** 12,
}

# Identity-provider hosts / paths. We match on the parsed host and path, NOT on
# substrings of the whole URL, so a report whose name contains "login" is not
# mistaken for a sign-in page.
AUTH_HOSTS = (
    "login.microsoftonline.com",
    "login.microsoft.com",
    "login.live.com",
    "login.windows.net",
    "sts.windows.net",
    "b2clogin.com",
)
AUTH_PATH_MARKERS = ("/singlesignon", "/oauth2/", "/signin", "/adfs/ls")

# ---------------------------------------------------------------------------
# GENERAL HELPERS
# ---------------------------------------------------------------------------


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"JSON file not found: {path}")

    with path.open("r", encoding="utf-8") as file:
        return json.load(file)


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=2, ensure_ascii=False)


def safe_filename(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value)


# ---------------------------------------------------------------------------
# PLAYWRIGHT LOCATORS
# ---------------------------------------------------------------------------


def build_locator(page: Page, locator_config: dict[str, Any]) -> Locator:
    """
    Converts our locator contract into a Playwright Locator.
    Supported: role, text, css, label
    """

    by = locator_config.get("by")
    value = locator_config.get("value")
    exact = locator_config.get("exact", False)

    if not by:
        raise ValueError("Locator is missing 'by'.")

    if value is None:
        raise ValueError("Locator is missing 'value'.")

    if by == "role":
        role = locator_config.get("role")
        if not role:
            raise ValueError("Role locator is missing 'role'.")
        return page.get_by_role(role, name=value, exact=exact)

    if by == "text":
        return page.get_by_text(value, exact=exact)

    if by == "css":
        return page.locator(value)

    if by == "label":
        return page.get_by_label(value, exact=exact)

    raise ValueError(f"Unsupported locator type: {by}")


_HAS_TEXT_CSS = re.compile(r"""^visual-container:has-text\((["'])(.*)\1\)$""")


def _narrow_ambiguous(page: Page, locator: Locator, locator_config: dict[str, Any]) -> Locator | None:
    """
    `visual-container:has-text("Revenue")` is a SUBSTRING match, so on a real
    report it also hits "Net Revenue". When that happens, keep only the
    container that holds an element whose text is EXACTLY the requested name.
    Returns the narrowed locator when it resolves to exactly one element.
    """

    if locator_config.get("by") != "css":
        return None

    match = _HAS_TEXT_CSS.match(str(locator_config.get("value", "")).strip())
    if not match:
        return None

    title = match.group(2).replace('\\"', '"').replace("\\'", "'")

    try:
        narrowed = locator.filter(has=page.get_by_text(title, exact=True))
        if narrowed.count() == 1:
            return narrowed
    except Exception:
        pass

    return None


def find_unique(
    page: Page,
    locator_config: dict[str, Any],
    timeout_ms: int = 10000,
) -> Locator:
    """
    Finds exactly one visible element. We intentionally do not silently
    select the first element when multiple elements match; the only
    narrowing allowed is the exact-title rule in _narrow_ambiguous().
    """

    locator = build_locator(page, locator_config)

    # wait_for() is strict in Playwright and raises its own error when more
    # than one element matches, which would hide our ambiguity message.
    # Wait on .first, then count.
    locator.first.wait_for(state="visible", timeout=timeout_ms)

    count = locator.count()

    if count == 0:
        raise RuntimeError(f"Locator found no elements: {locator_config}")

    if count > 1:
        narrowed = _narrow_ambiguous(page, locator, locator_config)

        if narrowed is None:
            raise RuntimeError(
                f"Locator is ambiguous ({count} elements): {locator_config}"
            )

        return narrowed

    return locator


# ---------------------------------------------------------------------------
# TEXT / METRIC EXTRACTION
# ---------------------------------------------------------------------------


def read_text(locator: Locator) -> str:
    """Reads text/accessibility information from an element."""

    try:
        text = locator.inner_text(timeout=5000)
        if text:
            return text.strip()
    except Exception:
        pass

    try:
        aria_label = locator.get_attribute("aria-label")
        if aria_label:
            return aria_label.strip()
    except Exception:
        pass

    try:
        text_content = locator.text_content(timeout=5000)
        if text_content:
            return text_content.strip()
    except Exception:
        pass

    return ""


def _normalise_text(text: str) -> str:
    return (
        text.replace("\u2212", "-")   # unicode minus
        .replace("\u00a0", " ")       # non-breaking space
        .replace("\u202f", " ")       # narrow no-break space
        .replace("\u200e", "")
        .replace("\u200f", "")
    )


def _decimal_to_string(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _parse_number_token(match: re.Match[str]) -> str | None:
    """Convert one NUMBER_PATTERN match to a plain decimal string."""

    try:
        value = Decimal(match.group("num").replace(",", ""))
    except InvalidOperation:
        return None

    suffix = match.group("suffix")
    if suffix:
        value *= SUFFIX_MULTIPLIER[suffix.lower()]

    negative = bool(match.group("neg")) or (
        bool(match.group("open")) and bool(match.group("close"))
    )
    if negative:
        value = -value

    return _decimal_to_string(value)


def extract_number(text: str, value_regex: str | None = None) -> str | None:
    """
    Extract the displayed numeric value as a plain decimal STRING (no float).

    1. If value_regex is configured and matches, its capture group is used
       exactly as before (so a config like "([0-9,]+)" on "95.6M" still
       yields 95.6; the unit is declared in the expected file).
    2. Otherwise the LAST number in the text is used. Power BI cards render
       "<title> <value>", and titles can contain digits ("Q3 Revenue"), so
       the last token is the value. Handles 1.2M / 3.4K / 1.2bn suffixes,
       (1,234) negatives, 1.5E+7, currency symbols and unicode minus.
       A percentage is returned as shown (95% -> "95"), not divided by 100.
    """

    if not text:
        return None

    text = _normalise_text(text)

    if value_regex:
        match = re.search(value_regex, text, flags=re.IGNORECASE)
        if match:
            raw = match.group(1) if match.groups() else match.group(0)
            if raw is not None:
                cleaned = raw.replace(",", "").strip()
                try:
                    return _decimal_to_string(Decimal(cleaned))
                except InvalidOperation:
                    pass

    tokens = list(NUMBER_PATTERN.finditer(text))
    if not tokens:
        return None

    return _parse_number_token(tokens[-1])


def read_metric(
    page: Page,
    metric_config: dict[str, Any],
    timeout_ms: int = 10000,
    stable_reads: int = 2,
    poll_ms: int = 400,
) -> dict[str, Any]:
    """
    Power BI visuals render asynchronously, so a card can briefly show
    "(Blank)" or a previous value. Poll until the extracted value is the same
    on `stable_reads` consecutive reads, or until the timeout. If it never
    stabilises, the last value read is returned and the step stays honest
    about it (value may be None -> comparator BLOCKED, never a false PASS).
    """

    metric_id = metric_config.get("metric_id")
    if not metric_id:
        raise ValueError("Metric is missing metric_id.")

    read_config = metric_config.get("read")
    if not read_config:
        raise ValueError(f"Metric '{metric_id}' is missing read configuration.")

    locator = find_unique(page, read_config, timeout_ms=timeout_ms)
    value_regex = metric_config.get("value_regex")

    deadline = time.monotonic() + timeout_ms / 1000
    raw_text = ""
    value: str | None = None
    previous: str | None = None
    streak = 0

    while True:
        raw_text = read_text(locator)
        value = extract_number(raw_text, value_regex=value_regex)

        if value is not None and value == previous:
            streak += 1
        else:
            streak = 1 if value is not None else 0

        previous = value

        if value is not None and streak >= stable_reads:
            break

        if time.monotonic() >= deadline:
            break

        page.wait_for_timeout(poll_ms)

    return {
        "metric_id": metric_id,
        "raw_text": raw_text,
        "value": value,
        "stable": value is not None and streak >= stable_reads,
        "captured_at": utc_now(),
    }


# ---------------------------------------------------------------------------
# STATE CAPTURE
# ---------------------------------------------------------------------------


def capture_state(
    page: Page,
    state_config: dict[str, Any] | None,
    timeout_ms: int = 10000,
) -> dict[str, Any]:

    if not state_config:
        return {"captured": False, "value": None, "error": None}

    try:
        locator = find_unique(page, state_config, timeout_ms=timeout_ms)
        text = read_text(locator)
        return {"captured": True, "value": text, "error": None}

    except Exception as exc:
        return {
            "captured": False,
            "value": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


# ---------------------------------------------------------------------------
# REPORT / AUTHENTICATION DETECTION
# ---------------------------------------------------------------------------


def is_authentication_page(page: Page) -> bool:
    try:
        parsed = urlparse(page.url)
    except Exception:
        return False

    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()

    if any(host == h or host.endswith("." + h) or host.endswith(h) for h in AUTH_HOSTS):
        return True

    return any(marker in path for marker in AUTH_PATH_MARKERS)


def wait_until_signed_in(page: Page, max_wait_ms: int = 45000) -> bool:
    """
    Power BI first lands on https://app.powerbi.com/singleSignOn?ru=... and,
    when the saved session is valid, redirects to the report a few seconds
    later. That page is transitional, so wait for it to finish instead of
    declaring failure on first sight. If the session is NOT valid the browser
    ends up on a Microsoft sign-in page and stays there, and this returns
    False once the wait expires.
    """

    deadline = time.monotonic() + max_wait_ms / 1000

    while time.monotonic() < deadline:
        if not is_authentication_page(page):
            return True
        page.wait_for_timeout(1000)

    return not is_authentication_page(page)


def wait_for_report(
    page: Page,
    report_url: str,
    settle_ms: int,
    timeout_ms: int,
) -> dict[str, Any]:
    """
    Power BI signs in through several transitional pages (singleSignOn, then
    a Microsoft authorize URL, then app.powerbi.com/signin) before the report
    appears. Poll until a report visual is visible. A sign-in page only counts
    as a failure if the browser STAYS on one for AUTH_GRACE_S seconds.
    """

    AUTH_GRACE_S = 30
    overall_s = max(timeout_ms / 1000 * 6, 90)

    print()
    print("Opening Power BI report...")
    print(f"Requested URL: {report_url}")

    page.goto(report_url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(settle_ms)

    print(f"Current URL  : {page.url}")

    deadline = time.monotonic() + overall_s
    auth_since: float | None = None
    last_host_path = None

    while time.monotonic() < deadline:
        parsed = urlparse(page.url)
        host_path = f"{parsed.hostname}{parsed.path}"

        if host_path != last_host_path:
            print(f"  ... now at {host_path}")
            last_host_path = host_path

        if is_authentication_page(page):
            if auth_since is None:
                auth_since = time.monotonic()
            elif time.monotonic() - auth_since > AUTH_GRACE_S:
                print(f"Stayed on a sign-in page for {AUTH_GRACE_S}s: {page.url[:120]}")
                return {
                    "ready": False,
                    "reason": "AUTHENTICATION_REQUIRED",
                    "url": page.url,
                }
        else:
            auth_since = None

            try:
                if page.locator("visual-container").first.is_visible():
                    page.wait_for_timeout(settle_ms)
                    print(f"Report rendered. URL: {page.url[:120]}")
                    return {"ready": True, "reason": None, "url": page.url}
            except Exception:
                pass

        page.wait_for_timeout(1000)

    if is_authentication_page(page):
        return {
            "ready": False,
            "reason": "AUTHENTICATION_REQUIRED",
            "url": page.url,
        }

    return {
        "ready": False,
        "reason": "REPORT_NOT_RENDERED",
        "url": page.url,
    }
# ---------------------------------------------------------------------------
# ACTION EXECUTION
# ---------------------------------------------------------------------------


def execute_action(
    page: Page,
    action_config: dict[str, Any] | None,
    timeout_ms: int = 10000,
) -> dict[str, Any]:

    if not action_config:
        return {"executed": True, "operation": None, "error": None}

    operation = action_config.get("op")
    if not operation:
        raise ValueError("Action is missing 'op'.")

    if operation == "click":
        target = action_config.get("target")
        if not target:
            raise ValueError("Click action is missing 'target'.")

        locator = find_unique(page, target, timeout_ms=timeout_ms)
        locator.click(timeout=timeout_ms)

        return {"executed": True, "operation": "click", "error": None}

    if operation == "navigate":
        url = action_config.get("url")
        if not url:
            raise ValueError("Navigate action is missing 'url'.")

        page.goto(url, wait_until="domcontentloaded", timeout=60000)

        return {"executed": True, "operation": "navigate", "error": None}

    if operation == "wait":
        milliseconds = int(action_config.get("milliseconds", 1000))
        page.wait_for_timeout(milliseconds)

        return {"executed": True, "operation": "wait", "error": None}

    raise ValueError(f"Unsupported journey operation: {operation}")


# ---------------------------------------------------------------------------
# STEP CAPTURE
# ---------------------------------------------------------------------------


def capture_step(
    page: Page,
    config_step: dict[str, Any],
    settle_ms: int,
    timeout_ms: int = 10000,
) -> dict[str, Any]:
    """
    Executes and captures one configured journey step.

    Config tells Playwright what to DO.
    Expected values come exclusively from journey_expected.json.
    """

    step_number = config_step.get("step_number")
    if step_number is None:
        raise ValueError("Journey step is missing step_number.")

    started_at = utc_now()
    start_time = time.perf_counter()

    actual_step: dict[str, Any] = {
        "step_number": step_number,
        "action_type": config_step.get("action_type", "unknown"),
        "requested_action": config_step.get("requested_action", ""),
        "captured_at": started_at,
        "observed_state": None,
        "state_capture": None,
        "metrics": [],
        "execution": None,
        "timing_ms": None,
        "duration_ms": None,
    }

    if config_step.get("role"):
        actual_step["role"] = config_step["role"]

    try:
        # 1. Execute action
        actual_step["execution"] = execute_action(
            page,
            config_step.get("action"),
            timeout_ms=timeout_ms,
        )

        # 2. Wait for visual update
        if settle_ms > 0:
            page.wait_for_timeout(settle_ms)

        # 3. Capture state
        state_result = capture_state(
            page,
            config_step.get("state_read"),
            timeout_ms=timeout_ms,
        )
        actual_step["state_capture"] = state_result
        actual_step["observed_state"] = state_result.get("value")

        # 4. Capture metrics
        metric_results: list[dict[str, Any]] = []

        for metric_config in config_step.get("metrics", []):
            try:
                metric_results.append(
                    read_metric(page, metric_config, timeout_ms=timeout_ms)
                )
            except Exception as exc:
                metric_results.append(
                    {
                        "metric_id": metric_config.get("metric_id"),
                        "raw_text": None,
                        "value": None,
                        "captured_at": utc_now(),
                        "capture_error": f"{type(exc).__name__}: {exc}",
                    }
                )

        actual_step["metrics"] = metric_results

    except PlaywrightTimeoutError as exc:
        actual_step["execution"] = {
            "executed": False,
            "operation": None,
            "error": f"PlaywrightTimeoutError: {exc}",
        }

    except Exception as exc:
        actual_step["execution"] = {
            "executed": False,
            "operation": None,
            "error": f"{type(exc).__name__}: {exc}",
        }

    finally:
        elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
        actual_step["timing_ms"] = elapsed_ms
        actual_step["duration_ms"] = elapsed_ms

    return actual_step


# ---------------------------------------------------------------------------
# REPORT INSPECTION
# ---------------------------------------------------------------------------


def _collect_role(page: Page, role: str, limit: int) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []

    try:
        locators = page.get_by_role(role)

        for index in range(min(locators.count(), limit)):
            locator = locators.nth(index)
            items.append(
                {
                    "text": read_text(locator),
                    "aria_label": locator.get_attribute("aria-label"),
                }
            )
    except Exception:
        pass

    return items


def inspect_report(page: Page) -> dict[str, Any]:

    result: dict[str, Any] = {
        "url": page.url,
        "title": None,
        "authentication_page": is_authentication_page(page),
        "comboboxes": _collect_role(page, "combobox", 100),
        "buttons": _collect_role(page, "button", 100),
        "treeitems": _collect_role(page, "treeitem", 200),
        "groups": _collect_role(page, "group", 200),
    }

    try:
        result["title"] = page.title()
    except Exception:
        pass

    return result


# ---------------------------------------------------------------------------
# CONTRACT VALIDATION
# ---------------------------------------------------------------------------


def _validate_steps(steps: Any, label: str) -> None:
    if not isinstance(steps, list) or not steps:
        raise ValueError(f"{label} steps must be a non-empty list.")

    seen: set[int] = set()

    for step in steps:
        step_number = step.get("step_number")

        if not isinstance(step_number, int):
            raise ValueError(f"Every {label} step must have an integer step_number.")

        if step_number in seen:
            raise ValueError(f"Duplicate {label} step_number: {step_number}")

        seen.add(step_number)


def validate_config(config: dict[str, Any]) -> None:
    if not config.get("report_url"):
        raise ValueError("journey_config is missing report_url.")

    if not config.get("journey"):
        raise ValueError("journey_config is missing journey.")

    _validate_steps(config.get("steps"), "config")


def validate_expected(expected: dict[str, Any]) -> None:
    if not expected.get("journey_id"):
        raise ValueError("journey_expected.json is missing journey_id.")

    _validate_steps(expected.get("steps"), "expected")


# ---------------------------------------------------------------------------
# AUTHENTICATION
# ---------------------------------------------------------------------------


def launch_context(
    playwright: Playwright,
    headless: bool,
    auth_file: Path,
) -> tuple[Browser, BrowserContext, Page]:

    print()
    print("Launching Playwright...")
    print(f"Headless : {headless}")
    print(f"Auth state: {auth_file}" if auth_file.exists() else "Auth state: NOT FOUND")

    # Start Chromium maximized; viewport=None uses the real window size.
    browser = playwright.chromium.launch(
        headless=headless,
        args=["--start-maximized"],
    )

    context_kwargs: dict[str, Any] = {"viewport": None}

    if auth_file.exists():
        context_kwargs["storage_state"] = str(auth_file)

    context = browser.new_context(**context_kwargs)
    page = context.new_page()

    return browser, context, page


def login(report_url: str, auth_file: Path) -> None:
    """
    Interactive login. A visible browser opens, the user completes the
    Power BI login, and the authentication state is saved.
    """

    auth_file.parent.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=False,
            args=["--start-maximized"],
        )
        context = browser.new_context(viewport=None)
        page = context.new_page()

        print()
        print("=" * 70)
        print("ASSUREBI POWER BI LOGIN")
        print("=" * 70)
        print("A visible browser will open.")
        print("Complete the Microsoft/Power BI login.")
        print("Wait until the actual Power BI report is visible.")
        print("=" * 70)

        page.goto(report_url, wait_until="domcontentloaded", timeout=60000)

        print()
        print(f"Current URL: {page.url}")

        input("\nPress ENTER only after the Power BI report is fully visible...")

        context.storage_state(path=str(auth_file))

        print()
        print("Authentication state saved:")
        print(auth_file)

        browser.close()


# ---------------------------------------------------------------------------
# REPORTING  (source / target / oracle / status / reason)
# ---------------------------------------------------------------------------


def print_journey_report(step_results: list[dict[str, Any]]) -> None:
    print()
    print("=" * 70)
    print("STEP-BY-STEP COMPARISON")
    print("=" * 70)

    for step in step_results:
        print()
        print(
            f"[STEP {step['step_number']}] "
            f"{step.get('requested_action')}  ->  {step['status']}"
        )

        behavior = step.get("behavior", {})
        print(f"  Behavior : {behavior.get('status')}")
        print(f"    Expected state : {behavior.get('expected_state')}")
        print(f"    Actual state   : {behavior.get('actual_state')}")
        print(f"    Reason         : {behavior.get('reason')}")

        for metric in step.get("metrics", []):
            print(
                f"  Metric   : {metric.get('metric_name')}  ->  "
                f"{metric.get('status')}"
            )
            print(f"    Spotfire (source) : {metric.get('spotfire_value')}")
            print(f"    Power BI (target) : {metric.get('powerbi_value')}")
            print(f"    Oracle (expected) : {metric.get('oracle_value')}")
            print(f"    Classification    : {metric.get('classification')}")
            print(f"    Reason            : {metric.get('reason')}")

        if not step.get("metrics"):
            print(f"  Reason   : {step.get('reason')}")


def save_report_csv(path: Path, step_results: list[dict[str, Any]]) -> None:
    fields = [
        "step_number",
        "requested_action",
        "step_status",
        "behavior_status",
        "expected_state",
        "actual_state",
        "metric_id",
        "spotfire_value",
        "powerbi_value",
        "oracle_value",
        "metric_status",
        "classification",
        "reason",
    ]

    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()

        for step in step_results:
            behavior = step.get("behavior", {})

            base = {
                "step_number": step["step_number"],
                "requested_action": step.get("requested_action"),
                "step_status": step["status"],
                "behavior_status": behavior.get("status"),
                "expected_state": behavior.get("expected_state"),
                "actual_state": behavior.get("actual_state"),
            }

            for metric in step.get("metrics") or [{}]:
                writer.writerow(
                    {
                        **base,
                        "metric_id": metric.get("metric_id"),
                        "spotfire_value": metric.get("spotfire_value"),
                        "powerbi_value": metric.get("powerbi_value"),
                        "oracle_value": metric.get("oracle_value"),
                        "metric_status": metric.get("status"),
                        "classification": metric.get("classification"),
                        "reason": metric.get("reason") or step.get("reason"),
                    }
                )


# ---------------------------------------------------------------------------
# RUN JOURNEY
# ---------------------------------------------------------------------------


def _build_result(
    *,
    run_id: str,
    journey_id: str,
    expected: dict[str, Any],
    config: dict[str, Any],
    report_url: str,
    started_at: str,
    verdict: dict[str, Any],
    expected_path: Path,
    actual_path: Path,
    steps: list[dict[str, Any]],
    run_output_dir: Path,
    blocked_reason: str | None = None,
) -> dict[str, Any]:

    journey_meta = config.get("journey", {})

    result: dict[str, Any] = {
        "run_id": run_id,
        "journey_id": journey_id,
        "name": expected.get("name", journey_meta.get("name")),
        "persona": expected.get("persona", journey_meta.get("persona")),
        "report_url": report_url,
        "started_at": started_at,
        "finished_at": utc_now(),
        "verdict": verdict,
        "expected_source": str(expected_path),
        "actual_source": str(actual_path),
        "steps": steps,
        "evidence_dir": str(run_output_dir),
    }

    if blocked_reason:
        result["blocked_reason"] = blocked_reason

    return result


def run_journey(
    config_path: Path,
    expected_path: Path,
    auth_file: Path,
    output_dir: Path,
    headless: bool = True,
    timeout_ms: int = 10000,
) -> dict[str, Any]:

    config = load_json(config_path)
    expected = load_json(expected_path)

    validate_config(config)
    validate_expected(expected)

    report_url = config["report_url"]
    settle_ms = int(config.get("settle_ms", 3000))
    config_steps = config["steps"]

    # Expected values come ONLY from journey_expected.json
    expected_steps = expected["steps"]

    actual_steps: list[dict[str, Any]] = []

    run_id = expected.get("run_id", f"journey-run-{int(time.time())}")
    journey_id = expected["journey_id"]

    timestamp = safe_filename(datetime.now().strftime("%Y%m%d_%H%M%S"))

    run_output_dir = output_dir / f"{safe_filename(run_id)}_{timestamp}"
    run_output_dir.mkdir(parents=True, exist_ok=True)

    screenshots_dir = run_output_dir / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    started_at = utc_now()

    authentication_blocked = False
    authentication_reason = None

    with sync_playwright() as playwright:
        browser: Browser | None = None
        context: BrowserContext | None = None
        page: Page | None = None

        try:
            browser, context, page = launch_context(
                playwright,
                headless=headless,
                auth_file=auth_file,
            )

            print()
            print("=" * 70)
            print("ASSUREBI JOURNEY REPLAY")
            print("=" * 70)
            print(f"Run ID       : {run_id}")
            print(f"Journey ID   : {journey_id}")
            print(f"Report URL   : {report_url}")
            print(f"Headless     : {headless}")
            print(f"Auth file    : {auth_file}")
            print("=" * 70)

            report_status = wait_for_report(
                page,
                report_url,
                settle_ms=settle_ms,
                timeout_ms=timeout_ms,
            )

            if not report_status["ready"]:
                authentication_blocked = True
                authentication_reason = report_status.get("reason")

                print()
                print("AUTHENTICATION / REPORT LOAD PROBLEM")
                print(f"Reason: {authentication_reason}")
                print(f"URL   : {report_status.get('url')}")
                print()
                print(
                    "The journey steps will NOT be executed because the "
                    "Power BI report is not available."
                )

            else:
                print()
                print("Power BI report is available.")

                for config_step in config_steps:
                    step_number = config_step["step_number"]

                    print()
                    print(
                        f"[STEP {step_number}] "
                        f"{config_step.get('requested_action', '')}"
                    )

                    actual_step = capture_step(
                        page,
                        config_step,
                        settle_ms=settle_ms,
                        timeout_ms=timeout_ms,
                    )
                    actual_steps.append(actual_step)

                    # Screenshot evidence
                    screenshot_path = screenshots_dir / f"step_{step_number:02d}.png"

                    try:
                        page.screenshot(path=str(screenshot_path), full_page=True)
                        actual_step["screenshot"] = str(screenshot_path)
                    except Exception as exc:
                        actual_step["screenshot_error"] = (
                            f"{type(exc).__name__}: {exc}"
                        )

                    # Quick capture log (comparison report is printed later)
                    print(f"  Observed state : {actual_step.get('observed_state')}")

                    for metric in actual_step.get("metrics", []):
                        print(f"  {metric.get('metric_id')}: {metric.get('value')}")

                    execution = actual_step.get("execution") or {}

                    if execution.get("executed") is False:
                        print(f"  Execution error: {execution.get('error')}")

        finally:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass

            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # AUTHENTICATION BLOCKED
    # ------------------------------------------------------------------

    if authentication_blocked:
        actual_payload = {
            "run_id": run_id,
            "journey_id": journey_id,
            "captured_at": utc_now(),
            "report_url": report_url,
            "status": "BLOCKED",
            "blocked_reason": authentication_reason,
            "steps": [],
        }

        actual_path = run_output_dir / "actual.json"
        save_json(actual_path, actual_payload)

        verdict = {
            "total_steps": len(config_steps),
            "passed_steps": 0,
            "failed_steps": 0,
            "blocked_steps": len(config_steps),
            "inconclusive_steps": 0,
            "status": "BLOCKED",
        }

        result = _build_result(
            run_id=run_id,
            journey_id=journey_id,
            expected=expected,
            config=config,
            report_url=report_url,
            started_at=started_at,
            verdict=verdict,
            expected_path=expected_path,
            actual_path=actual_path,
            steps=[],
            run_output_dir=run_output_dir,
            blocked_reason=authentication_reason,
        )

        result_path = run_output_dir / "journey_result.json"
        save_json(result_path, result)

        print()
        print("=" * 70)
        print("JOURNEY RESULT")
        print("=" * 70)
        print(f"Verdict      : {verdict}")
        print(f"Reason       : {authentication_reason}")
        print(f"Actual JSON  : {actual_path}")
        print(f"Result JSON  : {result_path}")
        print(f"Evidence     : {run_output_dir}")
        print("=" * 70)

        return result

    # ------------------------------------------------------------------
    # SAVE ACTUAL OBSERVATIONS
    # ------------------------------------------------------------------

    actual_payload = {
        "run_id": run_id,
        "journey_id": journey_id,
        "captured_at": utc_now(),
        "report_url": report_url,
        "status": "EXECUTED",
        "steps": actual_steps,
    }

    actual_path = run_output_dir / "actual.json"
    save_json(actual_path, actual_payload)

    # ------------------------------------------------------------------
    # COMPARE EXPECTED VS ACTUAL
    # ------------------------------------------------------------------

    comparison = compare_journey_steps(
        expected_steps=expected_steps,
        target_steps=actual_steps,
    )

    journey_verdict = summarize_journey(comparison)

    # Detailed per-step / per-metric report
    print_journey_report(comparison)

    csv_path = run_output_dir / "journey_report.csv"
    save_report_csv(csv_path, comparison)

    result = _build_result(
        run_id=run_id,
        journey_id=journey_id,
        expected=expected,
        config=config,
        report_url=report_url,
        started_at=started_at,
        verdict=journey_verdict,
        expected_path=expected_path,
        actual_path=actual_path,
        steps=comparison,
        run_output_dir=run_output_dir,
    )

    result_path = run_output_dir / "journey_result.json"
    save_json(result_path, result)

    # ------------------------------------------------------------------
    # SUMMARY
    # ------------------------------------------------------------------

    print()
    print("=" * 70)
    print("JOURNEY RESULT")
    print("=" * 70)
    print(f"Verdict      : {journey_verdict}")
    print(f"Actual JSON  : {actual_path}")
    print(f"Result JSON  : {result_path}")
    print(f"Report CSV   : {csv_path}")
    print(f"Evidence     : {run_output_dir}")
    print("=" * 70)

    return result


# ---------------------------------------------------------------------------
# INSPECT COMMAND
# ---------------------------------------------------------------------------


def inspect_command(
    report_url: str,
    auth_file: Path,
    output_file: Path,
    headless: bool = True,
) -> None:

    with sync_playwright() as playwright:
        browser, context, page = launch_context(
            playwright,
            headless=headless,
            auth_file=auth_file,
        )

        try:
            print()
            print("Opening report for inspection...")

            status = wait_for_report(
                page,
                report_url,
                settle_ms=5000,
                timeout_ms=10000,
            )

            result = inspect_report(page)
            result["report_status"] = status

            save_json(output_file, result)

            print()
            print(f"Inspection saved to:\n{output_file}")
            print()
            print(json.dumps(result, indent=2, ensure_ascii=False))

        finally:
            context.close()
            browser.close()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:

    parser = argparse.ArgumentParser(
        description="AssureBI Power BI Journey Runner"
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # LOGIN
    login_parser = subparsers.add_parser(
        "login",
        help="Create/save Playwright authentication state.",
    )
    login_parser.add_argument(
        "--config", required=True, help="Path to journey_config.mock.json"
    )
    login_parser.add_argument(
        "--auth", default=str(DEFAULT_AUTH_FILE), help="Authentication state file."
    )

    # INSPECT
    inspect_parser = subparsers.add_parser(
        "inspect",
        help="Inspect accessible Power BI controls.",
    )
    inspect_parser.add_argument(
        "--config", required=True, help="Path to journey_config.mock.json"
    )
    inspect_parser.add_argument(
        "--auth", default=str(DEFAULT_AUTH_FILE), help="Authentication state file."
    )
    inspect_parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT_DIR / "inspection.json"),
        help="Inspection output JSON.",
    )
    inspect_parser.add_argument(
        "--headed", action="store_true", help="Run browser visibly."
    )

    # RUN
    run_parser = subparsers.add_parser(
        "run",
        help="Execute and validate a Power BI journey.",
    )
    run_parser.add_argument(
        "--config", required=True, help="Path to journey_config.mock.json"
    )
    run_parser.add_argument(
        "--expected", required=True, help="Path to journey_expected.json"
    )
    run_parser.add_argument(
        "--auth", default=str(DEFAULT_AUTH_FILE), help="Authentication state file."
    )
    run_parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Directory for journey evidence.",
    )
    run_parser.add_argument(
        "--headed", action="store_true", help="Run browser visibly."
    )
    run_parser.add_argument(
        "--timeout-ms",
        type=int,
        default=10000,
        help="Playwright locator timeout.",
    )

    return parser


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------


def main() -> None:

    parser = build_parser()
    args = parser.parse_args()

    if args.command == "login":
        config = load_json(Path(args.config))
        validate_config(config)

        login(
            report_url=config["report_url"],
            auth_file=Path(args.auth),
        )
        return

    if args.command == "inspect":
        config = load_json(Path(args.config))
        validate_config(config)

        inspect_command(
            report_url=config["report_url"],
            auth_file=Path(args.auth),
            output_file=Path(args.output),
            headless=not args.headed,
        )
        return

    if args.command == "run":
        result = run_journey(
            config_path=Path(args.config),
            expected_path=Path(args.expected),
            auth_file=Path(args.auth),
            output_dir=Path(args.output_dir),
            headless=not args.headed,
            timeout_ms=args.timeout_ms,
        )

        if not result:
            raise RuntimeError("Journey returned no result.")

        return


if __name__ == "__main__":
    main()