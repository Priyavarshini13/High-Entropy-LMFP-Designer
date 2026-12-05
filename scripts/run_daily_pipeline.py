"""
Standalone CLI runner for the HE-LMFP Daily Continuous Learning & Knowledge Pipeline.
Intended for scheduled Cron Jobs (Render Cron / GitHub Actions) or manual execution.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# Load local .env if present
_env_file = PROJECT_ROOT / ".env"
if _env_file.is_file():
    for _line in _env_file.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            import os
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

from models.ml.pipeline import run_daily_pipeline


def main() -> int:
    parser = argparse.ArgumentParser(description="Run HE-LMFP Daily Continuous Learning & Knowledge Pipeline.")
    parser.add_argument("--trigger", default="scheduled_daily", help="Trigger mode label (default: scheduled_daily)")
    parser.add_argument(
        "--auto-activate",
        action="store_true",
        help="Auto-activate candidate ONLY if all evaluation gates and storage verification pass.",
    )
    args = parser.parse_args()

    res = run_daily_pipeline(
        trigger_mode=args.trigger,
        auto_activate_if_eligible=True if args.auto_activate else None,
    )
    print(json.dumps(res, indent=2, default=str))
    return 0 if res.get("status") in ("completed", "skipped_locked") else 1


if __name__ == "__main__":
    raise SystemExit(main())
