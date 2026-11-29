"""Run every test in this package: `python -m ossfuzz_manager.tests`."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from . import (campaign_test, config_test, digest_test,
               layering_test, projects_test, query_test)


def main() -> int:
    failures = []
    print("=== digest ===")
    try:
        digest_test.main()
    except Exception as exc:                       # noqa: BLE001 - reported below
        failures.append(("digest", exc))
        print(f"  FAILED: {exc}")

    print("\n=== config ===")
    try:
        with tempfile.TemporaryDirectory() as td:
            config_test.main(Path(td))
    except Exception as exc:                       # noqa: BLE001
        failures.append(("config", exc))
        print(f"  FAILED: {exc}")

    print("\n=== query ===")
    try:
        with tempfile.TemporaryDirectory() as td:
            query_test.main(Path(td))
    except Exception as exc:                       # noqa: BLE001
        failures.append(("query", exc))
        print(f"  FAILED: {exc}")

    print("\n=== campaign ===")
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            infra = root / "oss-fuzz"
            (infra / "infra").mkdir(parents=True)
            (infra / "infra" / "helper.py").write_text("#\n")
            campaign_test.main(root, infra)
    except Exception as exc:                       # noqa: BLE001
        failures.append(("campaign", exc))
        print(f"  FAILED: {exc}")

    print("\n=== projects ===")
    try:
        with tempfile.TemporaryDirectory() as td:
            projects_test.main(Path(td))
    except Exception as exc:                       # noqa: BLE001
        failures.append(("projects", exc))
        print(f"  FAILED: {exc}")

    print("\n=== layering ===")
    try:
        layering_test.main()
    except Exception as exc:                       # noqa: BLE001
        failures.append(("layering", exc))
        print(f"  FAILED: {exc}")

    print()
    if failures:
        print(f"{len(failures)} SUITE(S) FAILED: " + ", ".join(n for n, _ in failures))
        return 1
    print("ALL SUITES PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
