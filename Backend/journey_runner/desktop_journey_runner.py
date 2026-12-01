"""Stand-in for pbi_journey_runner.py in Desktop mode (same CLI, no browser).

The replay stage has already compared the agent's DAX journey results and written
the result file named in the config ("desktop_result_file"). This script publishes
it where generate_journeys_for_run() looks for journey_result.json, so the existing
persistence stores it unchanged.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["run"])
    ap.add_argument("--config", required=True)
    ap.add_argument("--expected", required=True)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--timeout-ms", default="0")
    ap.add_argument("--auth")
    a = ap.parse_args()
    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    src = Path(cfg["desktop_result_file"])
    if not src.exists():
        print(f"Desktop journey result not found: {src}", file=sys.stderr)
        return 2
    exp = json.loads(Path(a.expected).read_text(encoding="utf-8"))
    out = Path(a.output_dir) / f"{exp.get('run_id', 'run')}_{datetime.now():%Y%m%d_%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, out / "journey_result.json")
    print(f"Result JSON: {out / 'journey_result.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
