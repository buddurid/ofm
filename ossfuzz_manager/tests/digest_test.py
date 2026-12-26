"""The digest writer: region folding rules, plus a characterization lock.

The synthetic cases run anywhere and pin the rules that are easy to get
wrong. The golden cases replay real llvm-cov artifacts from past campaigns
and assert the ported writer reproduces the pre-port output byte for byte;
they skip when those artifacts are not on this machine.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..coverage.digest import (Digest, _compress_ranges, build_digest,
                               expand_ranges, function_line_coverage)

GOLDEN = Path(__file__).parent / "golden" / "digest_golden.json"


def _region(start, end, count, *, kind=0, file_id=0, expanded_id=0):
    """One llvm-cov region row: [l0, c0, l1, c1, count, file, expanded, kind]."""
    return [start, 1, end, 1, count, file_id, expanded_id, kind]


def test_compress_and_expand() -> None:
    assert _compress_ranges([3, 4, 5, 9, 10]) == [[3, 5], [9, 10]]
    assert _compress_ranges([]) == []
    assert _compress_ranges([7]) == [[7]] or _compress_ranges([7]) == [[7, 7]]
    assert expand_ranges([[3, 5], [9, 10]]) == {3, 4, 5, 9, 10}
    assert expand_ranges(None) == set()
    print("  ranges round-trip OK")


def test_innermost_region_wins() -> None:
    """An executed function must not report every line covered.

    Every function carries an outer region spanning its whole body with the
    entry count. Taking the max count per line would mark all of them covered
    and report 100% for a function whose branches never ran — which is how a
    coverage tool ends up saying there is nothing left to fuzz.
    """
    fn = {"regions": [
        _region(10, 20, 5),     # whole body, entered 5 times
        _region(14, 16, 0),     # a branch inside it that never ran
    ]}
    total, covered, uncovered = function_line_coverage(fn)
    assert total == 11, total
    assert covered == 8, covered
    assert uncovered == [[14, 16]], uncovered
    print("  innermost region wins OK")


def test_non_code_regions_ignored() -> None:
    """Expansion/skipped/gap rows belong to the callee or to nothing."""
    base = _region(10, 12, 3)
    for kind in (1, 2, 3, 4):
        fn = {"regions": [base, _region(11, 11, 0, kind=kind)]}
        _total, _covered, uncovered = function_line_coverage(fn)
        assert uncovered == [], f"kind={kind} leaked into line coverage"
    # Same for rows attributed to another file or an expansion id.
    for extra in ({"file_id": 1}, {"expanded_id": 7}):
        fn = {"regions": [base, _region(11, 11, 0, **extra)]}
        _total, _covered, uncovered = function_line_coverage(fn)
        assert uncovered == [], f"{extra} leaked into line coverage"
    print("  non-code regions ignored OK")


def test_build_digest_shape(tmp: Path) -> None:
    """A synthetic two-function build: one dark, one partial."""
    summary = {"data": [{
        "totals": {"lines": {"covered": 8, "count": 20, "percent": 40.0},
                   "functions": {"covered": 1, "count": 2, "percent": 50.0}},
        "files": [
            {"filename": "/src/proj/live.c",
             "summary": {"lines": {"covered": 8, "count": 10, "percent": 80.0}}},
            {"filename": "/src/proj/never.c",
             "summary": {"lines": {"covered": 0, "count": 10, "percent": 0.0}}},
        ],
    }]}
    export = {"data": [{"functions": [
        {"name": "live_fn", "count": 4, "filenames": ["/src/proj/live.c"],
         "regions": [_region(1, 10, 4), _region(5, 6, 0)]},
        {"name": "dead_fn", "count": 0, "filenames": ["/src/proj/never.c"],
         "regions": [_region(1, 10, 0)]},
    ]}]}
    s, e = tmp / "summary.json", tmp / "export.json"
    s.write_text(json.dumps(summary))
    e.write_text(json.dumps(export))

    dig = build_digest(s, e, "demo")
    assert dig["target"] == "demo"
    assert dig["unreachable_files"] == ["proj/never.c"]
    # never.c has no covered lines at all, so dead_fn is out of scope for
    # this harness and must NOT be offered as a reachable dark target.
    assert dig["zero_cov_functions"] == ["dead_fn"]
    assert dig["dark_reachable_functions"] == []
    assert dig["partial_functions"] == ["live_fn"]

    parsed = Digest.from_dict(dig)
    live = parsed.function("live_fn")
    assert live is not None and live.lines_uncovered == 2
    assert live.dark_lines() == {5, 6}
    assert parsed.line_covered("proj/live.c", 5) is False
    assert parsed.line_covered("proj/live.c", 7) is True
    assert parsed.is_rich
    print("  synthetic digest shape OK")


def test_reachable_scope(tmp: Path) -> None:
    """Reachable totals drop the files this harness never executes.

    live.c is 8/10 and never.c is 0/10. Project-wide that is 8/20 = 40%,
    which says the campaign is failing; over the file the harness actually
    runs it is 8/10 = 80%, which says it is nearly done and only two lines
    are winnable. Both numbers must be present and must not be confused.
    """
    summary = {"data": [{
        "totals": {"lines": {"covered": 8, "count": 20, "percent": 40.0},
                   "functions": {"covered": 1, "count": 2, "percent": 50.0}},
        "files": [
            {"filename": "/src/proj/live.c",
             "summary": {"lines": {"covered": 8, "count": 10, "percent": 80.0}}},
            {"filename": "/src/proj/never.c",
             "summary": {"lines": {"covered": 0, "count": 10, "percent": 0.0}}},
        ],
    }]}
    export = {"data": [{"functions": [
        {"name": "live_fn", "count": 4, "filenames": ["/src/proj/live.c"],
         "regions": [_region(1, 10, 4), _region(5, 6, 0)]},
    ]}]}
    s, e = tmp / "rsummary.json", tmp / "rexport.json"
    s.write_text(json.dumps(summary))
    e.write_text(json.dumps(export))

    dig = build_digest(s, e, "demo")
    r = dig["reachable"]
    assert r["files"] == 1 and r["files_total"] == 2, r
    assert r["lines"] == {"covered": 8, "total": 10, "pct": 80.0}, r
    assert r["dark"] == 2, r

    parsed = Digest.from_dict(dig)
    assert parsed.pct() == 40.0            # project-wide, unchanged
    assert parsed.reachable_pct() == 80.0  # what the harness can touch
    assert parsed.reachable_dark() == 2
    assert parsed.reachable_file_set() == {"proj/live.c"}

    # A digest written before this field existed must recompute rather than
    # confidently report zero -- a silent zero is how this package lost an
    # hour of campaign time once already.
    legacy = dict(dig)
    legacy.pop("reachable")
    old_reader = Digest.from_dict(legacy)
    assert old_reader.reachable == {}
    assert old_reader.reachable_pct() == 80.0
    assert old_reader.reachable_dark() == 2
    assert old_reader.reachable_file_count() == 1   # not a confident 0
    assert parsed.reachable_file_count() == 1
    print("  reachable scope OK")


def test_golden_characterization() -> None:
    """The ported writer reproduces the pre-port output, byte for byte."""
    if not GOLDEN.is_file():
        print("  golden fixture missing — skipped")
        return
    fixture = json.loads(GOLDEN.read_text())
    import os
    env_root = os.environ.get("OFM_GOLDEN_ROOT")
    root = (Path(env_root).resolve() if env_root else
            (Path(__file__).resolve().parents[2]
             / fixture["project_root_hint"]).resolve())
    checked = 0
    for case in fixture["cases"]:
        artifacts = root / case["artifacts"]
        summary = artifacts / "report/linux/summary.json"
        export = artifacts / "functions_export.json"
        if not (summary.is_file() and export.is_file()):
            continue
        dig = build_digest(summary, export, case["fuzzer"])
        blob = json.dumps(dig, indent=1)
        got = hashlib.sha256(blob.encode()).hexdigest()
        assert got == case["sha256"], (
            f"{case['artifacts']}: digest changed\n"
            f"  expected sha256 {case['sha256']}\n"
            f"  got            {got}\n"
            f"  lines {dig['totals']['lines']['covered']} "
            f"(expected {case['lines_covered']}), "
            f"dark {len(dig['dark_reachable_functions'])} "
            f"(expected {case['dark_reachable']})"
        )
        checked += 1
    if checked:
        print(f"  golden characterization OK ({checked}/{len(fixture['cases'])} cases on disk)")
    else:
        print("  golden artifacts not on this machine — skipped")


def main() -> None:
    import tempfile

    test_compress_and_expand()
    test_innermost_region_wins()
    test_non_code_regions_ignored()
    with tempfile.TemporaryDirectory() as td:
        test_build_digest_shape(Path(td))
        test_reachable_scope(Path(td))
    test_golden_characterization()
    print("\nDIGEST TEST PASSED")


if __name__ == "__main__":
    main()
