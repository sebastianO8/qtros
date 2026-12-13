"""Fail if any regression test has disappeared (PI ruling 2026-11-05).

Tests marked ``@pytest.mark.regression`` encode empirical lessons and are append-only. This
script collects them with pytest and compares their node IDs against the committed
baseline in ``tests/regression_baseline.txt``. Comparing IDs rather than a count means a
deleted lesson cannot be hidden by adding an unrelated test, and a renamed one shows up as
missing until the PI approves the rename.

Usage:
    python scripts/check_regression_tests.py            # check; exit 1 if any are missing
    python scripts/check_regression_tests.py --append   # add new regression tests to the baseline

``--append`` only ever adds lines. Removing a line from the baseline is a PI decision made
by hand, in its own commit.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "tests" / "regression_baseline.txt"


def collected() -> set[str]:
    """Return the node IDs of every test carrying the regression marker."""
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-m",
            "regression",
            "-p",
            "no:cacheprovider",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode not in (0, 5):  # 5 = nothing collected, reported below as missing
        print(result.stdout + result.stderr)
        raise SystemExit("pytest collection failed; regression tests could not be listed")
    return {line.strip() for line in result.stdout.splitlines() if "::" in line}


def baseline() -> list[str]:
    """Return the committed node IDs, ignoring blank lines and comments."""
    lines = BASELINE.read_text(encoding="utf-8").splitlines() if BASELINE.exists() else []
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def main() -> int:
    """Compare collected regression tests against the baseline."""
    current, expected = collected(), baseline()
    missing = [node for node in expected if node not in current]
    new = sorted(current - set(expected))

    if "--append" in sys.argv[1:] and new:
        with BASELINE.open("a", encoding="utf-8") as handle:
            handle.writelines(f"{node}\n" for node in new)
        print(f"Appended {len(new)} regression test(s) to {BASELINE.relative_to(ROOT)}.")
        expected, new = baseline(), []

    if missing:
        print(f"{len(missing)} regression test(s) from the baseline are gone:\n")
        for node in missing:
            print(f"  MISSING  {node}")
        print(
            "\nRegression tests are append-only. Restore them, or get a PI ruling to retire them."
        )
        return 1
    for node in new:
        print(f"  NEW (not yet in baseline; run with --append)  {node}")
    print(f"All {len(expected)} baseline regression tests are present ({len(current)} collected).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
