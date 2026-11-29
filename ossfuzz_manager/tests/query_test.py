"""Querying and comparing digests, on synthetic data so it runs anywhere."""

from __future__ import annotations

from pathlib import Path

from ..coverage.digest import Digest
from ..coverage.query import (compare_digests, compare_function,
                              function_report, line_status, top_dark,
                              top_partial)
from ..report import render_compare
from ..utils import OfmError


def _digest(covered_extra: bool) -> Digest:
    """Two runs of the same build; one reached three more lines in `big`."""
    dark = [[20, 22], [30, 31]] if not covered_extra else [[30, 31]]
    return Digest.from_dict({
        "target": "demo",
        "totals": {
            "lines": {"covered": 103 if covered_extra else 100,
                      "total": 200, "pct": 51.5 if covered_extra else 50.0},
            "functions": {"covered": 2, "total": 3, "pct": 66.67},
        },
        "files": [{"file": "a.c", "lines_covered": 100, "lines_total": 150}],
        "unreachable_files": ["never.c"],
        "functions": [
            {"name": "big", "count": 50, "file": "a.c", "line": 10,
             "lines_total": 40, "lines_covered": 35 if covered_extra else 32,
             "lines_uncovered": 5 if covered_extra else 8,
             "pct": 87.5 if covered_extra else 80.0,
             "reachable": True, "uncovered_ranges": dark},
            {"name": "small", "count": 3, "file": "a.c", "line": 60,
             "lines_total": 10, "lines_covered": 10, "lines_uncovered": 0,
             "pct": 100.0, "reachable": True},
            {"name": "unreached", "count": 0, "file": "a.c", "line": 80,
             "lines_total": 25, "lines_covered": 0, "lines_uncovered": 25,
             "pct": 0.0, "reachable": True},
        ],
        "zero_cov_functions": ["unreached"],
        "dark_reachable_functions": ["unreached"],
        "partial_functions": ["big"],
    })


def main(tmp: Path) -> None:
    a, b = _digest(True), _digest(False)

    report = function_report(a, "big")
    assert report.pct == 87.5 and report.dark_ranges == [[30, 31]]
    print("  function_report OK")

    try:
        function_report(a, "nope")
    except OfmError as exc:
        assert "no function named" in str(exc)
    else:
        raise AssertionError("unknown function should raise")
    print("  unknown function refused OK")

    diff = compare_function(a, b, "big")
    assert diff.delta_lines == 3, diff.delta_lines
    # B never reached 20-22; A did. Nothing is dark only in A.
    assert diff.dark_only_in_b == [[20, 22]], diff.dark_only_in_b
    assert diff.dark_only_in_a == [], diff.dark_only_in_a
    print("  compare_function OK")

    assert [r.name for r in top_dark(a, 5)] == ["unreached"]
    assert [r.name for r in top_partial(a, 5)] == ["big"]
    print("  top_dark / top_partial OK")

    assert line_status(a, "a.c", 31) == "dark"
    assert line_status(a, "a.c", 21) == "covered"
    assert line_status(a, "zzz.c", 1) == "unknown"
    print("  line_status OK")

    whole = compare_digests(a, b)
    assert whole.totals["lines"]["delta"] == 3
    assert whole.functions_only_in_a == [] and whole.functions_only_in_b == []
    assert [d.name for d in whole.changed] == ["big"]
    print("  compare_digests OK")

    out = render_compare(a, b, whole, tmp / "compare.html",
                         label_a="agent", label_b="control")
    html = out.read_text()
    assert "agent" in html and "big" in html and html.startswith("<!doctype")
    print("  html report renders OK")

    print("\nQUERY TEST PASSED")


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        main(Path(td))
