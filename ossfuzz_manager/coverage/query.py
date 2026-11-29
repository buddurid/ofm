"""Questions about a digest, answered as data.

Every one of these started life as a throwaway snippet typed into a shell to
answer "is this function covered, and in which run". Printing belongs to the
CLI; this module only returns structures.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..utils import OfmError
from .digest import Digest, FunctionCoverage, expand_ranges


def _ranges(lines: set[int]) -> list[list[int]]:
    out: list[list[int]] = []
    for line in sorted(lines):
        if out and line == out[-1][1] + 1:
            out[-1][1] = line
        else:
            out.append([line, line])
    return out


@dataclass
class FunctionReport:
    name: str
    file: str
    line: int
    count: int
    lines_covered: int
    lines_total: int
    pct: float
    reachable: bool
    dark_ranges: list[list[int]] = field(default_factory=list)

    @classmethod
    def of(cls, fn: FunctionCoverage) -> "FunctionReport":
        return cls(
            name=fn.name, file=fn.file, line=fn.line, count=fn.count,
            lines_covered=fn.lines_covered, lines_total=fn.lines_total,
            pct=fn.pct, reachable=fn.reachable,
            dark_ranges=fn.uncovered_ranges or (
                _ranges(fn.dark_lines()) if fn.is_dark else []),
        )


@dataclass
class FunctionDiff:
    """One function, measured in two digests."""

    name: str
    a: FunctionReport | None
    b: FunctionReport | None
    dark_only_in_a: list[list[int]] = field(default_factory=list)
    dark_only_in_b: list[list[int]] = field(default_factory=list)

    @property
    def delta_lines(self) -> int:
        return (self.a.lines_covered if self.a else 0) - \
               (self.b.lines_covered if self.b else 0)

    @property
    def delta_pct(self) -> float:
        return round((self.a.pct if self.a else 0.0) -
                     (self.b.pct if self.b else 0.0), 2)


def function_report(digest: Digest, name: str) -> FunctionReport:
    fn = digest.function(name)
    if fn is None:
        raise OfmError(
            f"no function named {name!r} in {digest.path or 'this digest'}. "
            "Names are as llvm-cov emits them; a static function may need "
            "its file prefix, e.g. parser.c:xmlParseStartTag2."
        )
    return FunctionReport.of(fn)


def compare_function(a: Digest, b: Digest, name: str) -> FunctionDiff:
    """Same function in two runs: who covered what the other did not."""
    fa, fb = a.function(name), b.function(name)
    if fa is None and fb is None:
        raise OfmError(f"no function named {name!r} in either digest")
    dark_a = fa.dark_lines() if fa else set()
    dark_b = fb.dark_lines() if fb else set()
    return FunctionDiff(
        name=name,
        a=FunctionReport.of(fa) if fa else None,
        b=FunctionReport.of(fb) if fb else None,
        # Dark in B but not in A means A reached lines B never did.
        dark_only_in_a=_ranges(dark_a - dark_b),
        dark_only_in_b=_ranges(dark_b - dark_a),
    )


def top_dark(digest: Digest, limit: int = 20, *, reachable_only: bool = True
             ) -> list[FunctionReport]:
    """Never-executed functions, biggest first."""
    names = (digest.dark_reachable_functions if reachable_only
             else digest.zero_cov_functions)
    by_name = {f.name: f for f in digest.functions}
    picked = [by_name[n] for n in names if n in by_name]
    picked.sort(key=lambda f: -f.lines_total)
    return [FunctionReport.of(f) for f in picked[:limit]]


def top_partial(digest: Digest, limit: int = 20) -> list[FunctionReport]:
    """Executed functions that still hold the most unexecuted lines.

    For a 600-line routine every input enters, these ranges ARE the dark
    code: "the function ran" is true of almost anything and proves nothing.
    """
    by_name = {f.name: f for f in digest.functions}
    picked = [by_name[n] for n in digest.partial_functions if n in by_name]
    picked.sort(key=lambda f: -f.lines_uncovered)
    return [FunctionReport.of(f) for f in picked[:limit]]


@dataclass
class DigestDiff:
    totals: dict
    functions_only_in_a: list[str]
    functions_only_in_b: list[str]
    changed: list[FunctionDiff]


def compare_digests(a: Digest, b: Digest, *, limit: int = 50) -> DigestDiff:
    """What one run reached that the other did not."""
    covered_a = {f.name for f in a.functions if f.count > 0}
    covered_b = {f.name for f in b.functions if f.count > 0}

    totals = {}
    for metric in ("lines", "functions", "branches", "regions"):
        if metric in a.totals or metric in b.totals:
            totals[metric] = {
                "a": a.covered(metric), "b": b.covered(metric),
                "delta": a.covered(metric) - b.covered(metric),
                "a_pct": a.pct(metric), "b_pct": b.pct(metric),
                "delta_pct": round(a.pct(metric) - b.pct(metric), 2),
            }

    # Functions both ran, but with different line coverage inside.
    shared = covered_a & covered_b
    by_b = {f.name: f for f in b.functions}
    changed: list[FunctionDiff] = []
    for fn in a.functions:
        if fn.name not in shared:
            continue
        other = by_b.get(fn.name)
        if other is None or fn.lines_covered == other.lines_covered:
            continue
        changed.append(compare_function(a, b, fn.name))
    changed.sort(key=lambda d: -abs(d.delta_lines))

    return DigestDiff(
        totals=totals,
        functions_only_in_a=sorted(covered_a - covered_b),
        functions_only_in_b=sorted(covered_b - covered_a),
        changed=changed[:limit],
    )


def line_status(digest: Digest, file: str, line: int) -> str:
    """'covered' | 'dark' | 'unknown' for one source line."""
    result = digest.line_covered(file, line)
    if result is None:
        return "unknown"
    return "covered" if result else "dark"
