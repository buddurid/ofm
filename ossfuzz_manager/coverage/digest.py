"""digest.json: the one coverage format this project speaks.

There used to be two writers. One emitted per-function line counts,
uncovered ranges and the dark/partial target pools; the other emitted only
name/count/file/line. Whichever ran last decided what a consumer saw, and a
consumer that needed the rich fields got empty lists with no error. That cost
a full campaign before anyone noticed.

There is now exactly one writer, `build_digest`, and one reader, `Digest`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..utils import OfmError

# llvm-cov region kinds: 0=code, 1=expansion, 2=skipped, 3=gap, 4=branch.
# Only code regions carry line attribution; the rest either belong to the
# callee (expansion) or are not executable at all (skipped/gap).
_REGION_CODE = 0

#: How many partially-covered functions the digest keeps, biggest gap first.
PARTIAL_LIMIT = 400


def _rel(path: str) -> str:
    """Trim compiler-absolute paths down to something stable/readable."""
    marker = "/src/"
    if marker in path:
        return path.split(marker, 1)[1]
    return path


def short_name(name: str) -> str:
    """`parser.c:xmlParseStartTag2` -> `xmlParseStartTag2`.

    llvm-cov prefixes static functions with their file. The prefix matters
    for identity (two files may define the same static name) but not for
    matching what a human or a call graph calls the function.
    """
    return name.split(":", 1)[-1] if ":" in name else name


def _compress_ranges(lines: list[int]) -> list[list[int]]:
    """[3,4,5,9,10] -> [[3,5],[9,10]]. Keeps the digest small and readable."""
    ranges: list[list[int]] = []
    for line in lines:
        if ranges and line == ranges[-1][1] + 1:
            ranges[-1][1] = line
        else:
            ranges.append([line, line])
    return ranges


def expand_ranges(ranges: list[list[int]] | None) -> set[int]:
    """Inverse of `_compress_ranges`, for comparing two digests line by line."""
    out: set[int] = set()
    for pair in ranges or []:
        if len(pair) == 2:
            out.update(range(pair[0], pair[1] + 1))
    return out


def function_line_coverage(fn: dict) -> tuple[int, int, list[list[int]]]:
    """Per-function line coverage: (total, covered, uncovered_ranges).

    "Function never executed" is too coarse a target for a 500-line parser
    routine that is 60% covered: a caller needs to know WHICH lines inside it
    never run, so it can read exactly those and work out what gates them.
    llvm-cov exports this as per-region counts; we fold regions down to lines.
    """
    usable = []
    for region in fn.get("regions") or []:
        if len(region) < 8:
            continue
        line_start, _c0, line_end, _c1, count, file_id, expanded_id, kind = region[:8]
        if kind != _REGION_CODE or expanded_id or file_id:
            continue
        if line_end < line_start or line_end - line_start > 10000:
            continue
        usable.append((line_start, line_end, count))

    # Innermost region wins. Every function has an outermost region spanning
    # its whole body with the function's own entry count, so taking the max
    # (or any outer-region count) marks every line of an executed function as
    # covered and silently reports 100% for all of them. Writing the widest
    # regions first and letting narrower ones overwrite reproduces llvm-cov's
    # own rule: the most specific region covering a line decides it.
    usable.sort(key=lambda r: r[1] - r[0], reverse=True)
    counts: dict[int, int] = {}
    for line_start, line_end, count in usable:
        for line in range(line_start, line_end + 1):
            counts[line] = count
    if not counts:
        return 0, 0, []
    uncovered = sorted(line for line, count in counts.items() if count == 0)
    return len(counts), len(counts) - len(uncovered), _compress_ranges(uncovered)


def build_digest(summary_path: Path, export_path: Path, fuzzer: str) -> dict:
    """Fold `llvm-cov report` + `llvm-cov export` into one digest dict."""
    summary_path = Path(summary_path)
    export_path = Path(export_path)
    if not summary_path.is_file():
        raise OfmError(f"missing llvm-cov summary: {summary_path}")

    summary = json.loads(summary_path.read_text())["data"][0]
    export = (json.loads(export_path.read_text())["data"][0]
              if export_path.is_file() else {})

    totals = {}
    for metric, val in summary.get("totals", {}).items():
        if isinstance(val, dict) and "covered" in val and "count" in val:
            count = val["count"]
            totals[metric] = {
                "covered": val["covered"],
                "total": count,
                "pct": round(100.0 * val["covered"] / count, 2) if count else 0.0,
            }

    files = []
    for f in summary.get("files", []):
        ls = f.get("summary", {}).get("lines", {})
        if not ls:
            continue
        files.append({
            "file": _rel(f["filename"]),
            "lines_covered": ls.get("covered", 0),
            "lines_total": ls.get("count", 0),
            "pct": round(ls.get("percent", 0.0), 2),
        })
    files.sort(key=lambda x: -(x["lines_total"] - x["lines_covered"]))

    # A file with zero covered lines is not a hard target — it is a subsystem
    # this harness never calls at all. Offering those as targets sends a
    # caller after code no input to THIS harness can reach; they need their
    # own fuzz target. Separating them is what makes the dark numbers mean
    # something.
    unreachable_files = {f["file"] for f in files if f["lines_covered"] == 0}

    functions = []
    for fn in export.get("functions", []):
        filenames = fn.get("filenames") or ["?"]
        regions = fn.get("regions") or []
        start_line = regions[0][0] if regions else 0
        lines_total, lines_covered, uncovered = function_line_coverage(fn)
        rel_file = _rel(filenames[0])
        entry = {
            "name": fn.get("name", "?"),
            "count": fn.get("count", 0),
            "file": rel_file,
            "line": start_line,
            "lines_total": lines_total,
            "lines_covered": lines_covered,
            "lines_uncovered": lines_total - lines_covered,
            "pct": round(100.0 * lines_covered / lines_total, 1) if lines_total else 0.0,
            "reachable": rel_file not in unreachable_files,
        }
        if uncovered and entry["count"] > 0:
            # Only for partially covered functions: for a never-executed one
            # every line is uncovered and the ranges say nothing extra.
            entry["uncovered_ranges"] = uncovered
        functions.append(entry)
    functions.sort(key=lambda x: -x["count"])

    # The prime targets: functions this harness DOES reach, that still have
    # substantial unexecuted code inside them, biggest gap first.
    partial = sorted(
        (f for f in functions
         if f["count"] > 0 and f["lines_uncovered"] > 0 and f["reachable"]),
        key=lambda f: -f["lines_uncovered"])

    return {
        "target": fuzzer,
        "totals": totals,
        "files": files,
        "unreachable_files": sorted(unreachable_files),
        "functions": functions,
        "zero_cov_functions": [f["name"] for f in functions if f["count"] == 0],
        # Never-executed functions in files the harness demonstrably reaches:
        # these are dark code that is actually in scope.
        "dark_reachable_functions": [f["name"] for f in functions
                                     if f["count"] == 0 and f["reachable"]],
        "partial_functions": [f["name"] for f in partial[:PARTIAL_LIMIT]],
    }


# ---------------------------------------------------------------------- #
# reading
# ---------------------------------------------------------------------- #

@dataclass(frozen=True)
class FunctionCoverage:
    name: str
    count: int
    file: str
    line: int
    lines_total: int
    lines_covered: int
    lines_uncovered: int
    pct: float
    reachable: bool
    uncovered_ranges: list[list[int]] = field(default_factory=list)

    @property
    def short_name(self) -> str:
        return short_name(self.name)

    @property
    def is_dark(self) -> bool:
        """Never executed by this corpus."""
        return self.count == 0

    def dark_lines(self) -> set[int]:
        """Line numbers inside this function that never ran.

        A never-executed function carries no ranges in the digest (every line
        is dark and saying so would double its size), so they are derived
        from its extent instead.
        """
        if self.uncovered_ranges:
            return expand_ranges(self.uncovered_ranges)
        if self.is_dark and self.lines_total:
            return set(range(self.line, self.line + self.lines_total))
        return set()

    def render_ranges(self, limit: int = 12) -> str:
        parts = [str(a) if a == b else f"{a}-{b}"
                 for a, b in (self.uncovered_ranges or [])[:limit]]
        extra = len(self.uncovered_ranges or []) - limit
        if extra > 0:
            parts.append(f"+{extra} more")
        return ", ".join(parts)


@dataclass
class Digest:
    """A parsed digest.json, with the lookups every consumer kept rewriting."""

    target: str
    totals: dict
    files: list[dict]
    functions: list[FunctionCoverage]
    unreachable_files: list[str] = field(default_factory=list)
    zero_cov_functions: list[str] = field(default_factory=list)
    dark_reachable_functions: list[str] = field(default_factory=list)
    partial_functions: list[str] = field(default_factory=list)
    path: Path | None = None

    # -- construction ------------------------------------------------- #

    @classmethod
    def from_dict(cls, data: dict, path: Path | None = None) -> "Digest":
        functions = [
            FunctionCoverage(
                name=f.get("name", "?"),
                count=int(f.get("count", 0)),
                file=f.get("file", "?"),
                line=int(f.get("line", 0)),
                lines_total=int(f.get("lines_total", 0)),
                lines_covered=int(f.get("lines_covered", 0)),
                lines_uncovered=int(f.get("lines_uncovered", 0)),
                pct=float(f.get("pct", 0.0)),
                reachable=bool(f.get("reachable", True)),
                uncovered_ranges=f.get("uncovered_ranges") or [],
            )
            for f in data.get("functions", [])
        ]
        return cls(
            target=data.get("target", "?"),
            totals=data.get("totals", {}),
            files=data.get("files", []),
            functions=functions,
            unreachable_files=data.get("unreachable_files", []),
            zero_cov_functions=data.get("zero_cov_functions", []),
            dark_reachable_functions=data.get("dark_reachable_functions", []),
            partial_functions=data.get("partial_functions", []),
            path=path,
        )

    @classmethod
    def load(cls, path: str | Path, *, allow_thin: bool = False) -> "Digest":
        """Load a digest.json, or a directory containing one.

        A digest written by the old thin writer parses fine and then reports
        every function as 0/0 lines, which reads as "measured, found
        nothing" rather than "never measured". That is how a campaign spent
        an hour selecting targets from empty pools. Refuse it here, at the
        boundary, where the message can say what to do about it.
        """
        path = Path(path)
        if path.is_dir():
            path = path / "digest.json"
        if not path.is_file():
            raise OfmError(f"no digest.json at {path}")
        digest = cls.from_dict(json.loads(path.read_text()), path=path)
        if not digest.functions:
            raise OfmError(f"{path} holds no function coverage — stale or truncated")
        if not digest.is_rich and not allow_thin:
            raise OfmError(
                f"{path} is a thin digest: it carries function names but no "
                "line coverage, uncovered ranges or target pools. Regenerate "
                "it with `ofm digest` against the same report directory, or "
                "pass allow_thin=True if totals alone are all you need."
            )
        return digest

    @property
    def is_rich(self) -> bool:
        """False for digests written by the old thin writer.

        Kept so a consumer can fail loudly on an old file instead of quietly
        treating "no targets" as "nothing left to do".
        """
        return bool(self.dark_reachable_functions or self.partial_functions)

    # -- lookups ------------------------------------------------------- #

    def pct(self, metric: str = "lines") -> float:
        return float(self.totals.get(metric, {}).get("pct", 0.0))

    def covered(self, metric: str = "lines") -> int:
        return int(self.totals.get(metric, {}).get("covered", 0))

    def total(self, metric: str = "lines") -> int:
        return int(self.totals.get(metric, {}).get("total", 0))

    def function(self, name: str) -> FunctionCoverage | None:
        """Exact name, then unique short-name match."""
        for fn in self.functions:
            if fn.name == name:
                return fn
        matches = [fn for fn in self.functions if fn.short_name == name]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise OfmError(
                f"{name} is ambiguous — {len(matches)} functions match: "
                + ", ".join(sorted(f.name for f in matches)[:6])
            )
        return None

    def functions_in(self, file: str) -> list[FunctionCoverage]:
        return [fn for fn in self.functions if fn.file == file or fn.file.endswith("/" + file)]

    def line_covered(self, file: str, line: int) -> bool | None:
        """True/False, or None when no function in the digest owns that line."""
        owner = None
        for fn in self.functions_in(file):
            if fn.line <= line <= fn.line + max(fn.lines_total, 1):
                owner = fn
                break
        if owner is None:
            return None
        return line not in owner.dark_lines()
