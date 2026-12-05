"""Fail when a module is not covered well enough.

Usage: python scripts/check_coverage.py coverage.json

Every module under custom_components/devialet/ must be above 95%,
and config_flow.py must be at 100%.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

PACKAGE = "custom_components/devialet/"
MINIMUM = 95.0
CONFIG_FLOW = "config_flow.py"


def find_offenders(files: dict[str, dict]) -> list[str]:
    """Return one line for each module that is not covered well enough."""
    offenders = []
    found = False
    for path, info in sorted(files.items()):
        path = path.replace("\\", "/")
        if PACKAGE not in path:
            continue
        found = True
        percent = info["summary"]["percent_covered"]
        name = path.rsplit(PACKAGE, 1)[1]
        if name == CONFIG_FLOW and percent < 100.0:
            offenders.append(f"{name}: {percent:.1f}% (must be 100%)")
        elif percent <= MINIMUM:
            offenders.append(f"{name}: {percent:.1f}% (must be above {MINIMUM:g}%)")
    if not found:
        offenders.append(f"no module under {PACKAGE} found in the report")
    return offenders


def main(argv: list[str]) -> int:
    """Check the coverage report named on the command line."""
    if len(argv) != 2:
        print(__doc__)
        return 2
    report = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    offenders = find_offenders(report["files"])
    if offenders:
        print("Coverage too low:")
        for line in offenders:
            print(f"  {line}")
        return 1
    print("Every module is covered well enough.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
