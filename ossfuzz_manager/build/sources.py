"""Find the target's source and harness on disk.

An oss-fuzz build clones the project into `$SRC` and that mount survives on
the host, so after `ofm setup` the source is already there — alongside the
engines' own checkouts, which have to be told apart from it.

This exists so that a consumer needs to know only a project and a harness
name. Everything else about where the code lives is a lookup, not a setting
someone has to keep in step by hand.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from ..config import Target
from ..utils import OfmError

#: Checkouts the oss-fuzz image makes for itself, never the target's source.
ENGINE_DIRS = {"aflplusplus", "honggfuzz", "libfuzzer", "fuzztest",
               "centipede", "afl", "llvm-project"}

HARNESS_MAGIC = "LLVMFuzzerTestOneInput"
HARNESS_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".C", ".c++"}

#: Deep trees make an exhaustive walk slow for no benefit; harnesses live
#: near the top of a project or in an obvious fuzz/ or test/ directory.
MAX_DEPTH = 6


def source_root(target: Target) -> Path | None:
    """The `$SRC` mount the build left behind, if it is still there."""
    root = target.out_dir / "src"
    return root if root.is_dir() else None


def find_source_dir(target: Target) -> Path | None:
    """The project's own checkout inside `$SRC`."""
    root = source_root(target)
    if root is None:
        return None
    exact = root / target.project
    if exact.is_dir():
        return exact
    candidates = [d for d in root.iterdir()
                  if d.is_dir() and d.name.lower() not in ENGINE_DIRS
                  and not d.name.startswith(".")]
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    # Prefer a directory whose name shares a stem with the project, then the
    # one holding the most source files.
    named = [d for d in candidates
             if target.project.lower().replace("-", "") in
             d.name.lower().replace("-", "")]
    pool = named or candidates

    def source_count(directory: Path) -> int:
        try:
            return sum(1 for p in directory.rglob("*")
                       if p.suffix in HARNESS_SUFFIXES or p.suffix == ".h")
        except OSError:
            return 0

    return max(pool, key=source_count)


def _harness_candidates(root: Path) -> list[Path]:
    found: list[Path] = []
    root_depth = len(root.parts)
    for path in root.rglob("*"):
        if len(path.parts) - root_depth > MAX_DEPTH:
            continue
        if path.suffix not in HARNESS_SUFFIXES or not path.is_file():
            continue
        if any(part.lower() in ENGINE_DIRS for part in path.parts):
            continue
        try:
            if HARNESS_MAGIC in path.read_text(errors="replace"):
                found.append(path)
        except OSError:
            continue
    return found


def find_harness(target: Target) -> Path | None:
    """The source file holding this fuzzer's entry point.

    A project with several harnesses has several files carrying
    LLVMFuzzerTestOneInput, so the fuzzer's own name breaks the tie: it is
    what the build script names the binary after, and in practice the file
    is named for it too (`exif_loader_fuzzer.cc`, `fuzz/xml.c`).
    """
    root = source_root(target)
    if root is None:
        return None
    candidates = _harness_candidates(root)
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]

    name = target.fuzzer.lower()
    stem_exact = [p for p in candidates if p.stem.lower() == name]
    if stem_exact:
        return stem_exact[0]
    # `xml` should match `fuzz/xml.c` but not `xmlSomethingElse_fuzzer.c`
    # ahead of it, so longer shared stems win.
    scored = [(len(p.stem), p) for p in candidates
              if p.stem.lower() in name or name in p.stem.lower()]
    if scored:
        return max(scored, key=lambda t: t[0])[1]
    return None


_SYMBOL_RE = re.compile(r"^([a-z][a-z0-9]{1,7})_?[A-Z_]")


def symbol_prefixes(target: Target, functions: list[str] | None = None,
                    limit: int = 4) -> list[str]:
    """Lowercase prefixes the project's own symbols share.

    Used to tell the target's code apart from libc and runtime symbols in
    coverage output. Derived from the function names in a digest when one is
    available, since that is evidence rather than a guess.
    """
    if functions:
        counts: dict[str, int] = {}
        for name in functions:
            bare = name.split(":", 1)[-1]
            match = _SYMBOL_RE.match(bare)
            if match:
                counts[match.group(1)] = counts.get(match.group(1), 0) + 1
        ranked = sorted(counts.items(), key=lambda kv: -kv[1])
        picked = [prefix for prefix, count in ranked if count >= 5][:limit]
        if picked:
            return picked
    # Fall back to the project name with common packaging noise removed.
    stem = target.project.lower().replace("-", "").replace("_", "")
    for prefix in ("lib", "py", "go", "rust"):
        if stem.startswith(prefix) and len(stem) > len(prefix) + 2:
            stem = stem[len(prefix):]
            break
    return [stem]


@dataclass
class ResolvedTarget:
    """Everything a consumer needs that is not simply the project name.

    `campaign_cmd` is the binary plus the AFL "@@" placeholder, and it exists
    so that no consumer has to decide how this target is fed. OSS-Fuzz
    guarantees every target in $OUT is a libFuzzer-style harness, and both
    libFuzzer's driver and aflpp_driver take the input as a file path in
    argv -- never on stdin. Handing out a bare binary path invites a caller
    to build the command itself and omit the placeholder, at which point
    afl-showmap and afl-cmin silently pipe to a stdin nobody reads: every
    input then times out and reports no coverage at all.
    """

    project: str
    fuzzer: str
    campaign_binary: Path
    campaign_cmd: str
    coverage_binary: Path
    campaign_dir: Path
    coverage_dir: Path
    source_dir: Path | None
    harness_file: Path | None
    symbol_prefixes: list[str]

    def as_dict(self) -> dict:
        return {
            "project": self.project,
            "fuzzer": self.fuzzer,
            "campaign_binary": str(self.campaign_binary),
            "campaign_cmd": self.campaign_cmd,
            "coverage_binary": str(self.coverage_binary),
            "campaign_dir": str(self.campaign_dir),
            "coverage_dir": str(self.coverage_dir),
            "source_dir": str(self.source_dir) if self.source_dir else None,
            "harness_file": str(self.harness_file) if self.harness_file else None,
            "symbol_prefixes": self.symbol_prefixes,
        }

    def describe(self) -> list[str]:
        return [f"  {key:18s} {value}"
                for key, value in self.as_dict().items()]


def resolve(target: Target, functions: list[str] | None = None) -> ResolvedTarget:
    """Everything derivable about a target, in one call."""
    if not target.fuzzer:
        raise OfmError("resolve needs a fuzzer: pass --fuzzer")
    return ResolvedTarget(
        project=target.project,
        fuzzer=target.fuzzer,
        campaign_binary=target.out_dir / target.fuzzer,
        campaign_cmd=f"{target.out_dir / target.fuzzer} @@",
        coverage_binary=target.coverage_binary,
        campaign_dir=target.out_dir,
        coverage_dir=target.coverage_dir,
        source_dir=find_source_dir(target),
        harness_file=find_harness(target),
        symbol_prefixes=symbol_prefixes(target, functions),
    )
