"""The two builds, and why they cannot be one.

A campaign binary and a measurement binary are compiled differently:

    campaign    afl-clang-fast + ASan, AFL's edge bitmap, no profiling
    coverage    plain clang, no sanitizer,
                -fprofile-instr-generate -fcoverage-mapping

helper.py writes both to the same `build/out/<project>` mount, so the second
build silently destroys the first. The coverage build is therefore made
first and copied aside; everything that measures reads the copy.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from ..config import Target
from ..utils import OfmError, log
from ..utils.docker import chown_to_host, helper
from .projects import built_targets

BUILD_TIMEOUT = 3 * 3600


@dataclass
class BuildStatus:
    """What is on disk right now, so nobody guesses."""

    afl: bool
    coverage: bool
    afl_dir: Path
    coverage_dir: Path
    afl_built_at: float | None = None
    coverage_built_at: float | None = None

    @property
    def ready(self) -> bool:
        return self.afl and self.coverage

    def describe(self) -> list[str]:
        import time

        def when(ts: float | None) -> str:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"

        return [
            f"campaign (afl + asan)  {'present' if self.afl else 'MISSING':8s} "
            f"{when(self.afl_built_at)}  {self.afl_dir}",
            f"coverage (clang, none) {'present' if self.coverage else 'MISSING':8s} "
            f"{when(self.coverage_built_at)}  {self.coverage_dir}",
        ]


def status(target: Target) -> BuildStatus:
    def mtime(path: Path) -> float | None:
        try:
            return path.stat().st_mtime
        except OSError:
            return None

    return BuildStatus(
        afl=target.has_afl_build(),
        coverage=target.has_coverage_build(),
        afl_dir=target.out_dir,
        coverage_dir=target.coverage_dir,
        afl_built_at=mtime(target.out_dir / target.fuzzer),
        coverage_built_at=mtime(target.coverage_binary),
    )


def _verify_built(target: Target, which: str) -> list[str]:
    """Confirm a build produced fuzz targets.

    `ofm setup` has to build before it can discover harnesses, so at this
    point `target.fuzzer` is often still empty. Checking for one named
    binary then compares against the empty string and reports a successful
    build as a failure -- which it did, after a full coverage build of
    libexif that had in fact produced two working targets.
    """
    names = [h.name for h in built_targets(target)]
    if not names:
        raise OfmError(
            f"{which} build produced no fuzz targets in {target.out_dir}"
        )
    if target.fuzzer and target.fuzzer not in names:
        raise OfmError(
            f"{which} build produced no {target.fuzzer!r} in "
            f"{target.out_dir}. It built: {', '.join(names)}"
        )
    return names


def build_coverage(target: Target) -> Path:
    """Build with SANITIZER=coverage and stash the result out of harm's way."""
    log("building coverage build (libfuzzer + sanitizer=coverage)")
    helper(
        target.infra,
        "build_fuzzers", "--mount_path", "/out",
        "--architecture", target.architecture,
        "--engine", "libfuzzer",
        "--sanitizer", "coverage",
        target.project,
        timeout=BUILD_TIMEOUT,
    )
    _verify_built(target, "coverage")
    log(f"stashing coverage build -> {target.coverage_dir}")
    if target.coverage_dir.exists():
        shutil.rmtree(target.coverage_dir)
    shutil.copytree(target.out_dir, target.coverage_dir, symlinks=True)
    chown_to_host(target.coverage_dir)
    return target.coverage_dir


def build_campaign(target: Target) -> Path:
    """Build the fuzzing binary with the target's engine and sanitizer."""
    log(f"building campaign build (engine={target.engine}, "
        f"sanitizer={target.sanitizer})")
    helper(
        target.infra,
        "build_fuzzers", "--mount_path", "/out",
        "--architecture", target.architecture,
        "--engine", target.engine,
        "--sanitizer", target.sanitizer,
        target.project,
        timeout=BUILD_TIMEOUT,
    )
    if target.engine == "afl" and not (target.out_dir / "afl-fuzz").is_file():
        raise OfmError(
            f"campaign build left no afl-fuzz in {target.out_dir}"
        )
    _verify_built(target, "campaign")
    return target.out_dir


def ensure_builds(target: Target, *, force: bool = False,
                  only: str | None = None) -> BuildStatus:
    """Build whatever is missing, in the only order that works.

    `only` is "coverage" or "campaign"; omitted means both. Order matters:
    the coverage build must be made and stashed before the campaign build
    overwrites the shared output directory.
    """
    if only not in (None, "coverage", "campaign"):
        raise OfmError(f"unknown build selection {only!r}")

    if only in (None, "coverage"):
        if force or not target.has_coverage_build():
            build_coverage(target)
        else:
            log("coverage build stash already present")

    if only in (None, "campaign"):
        if force or not target.has_afl_build():
            build_campaign(target)
        else:
            log("campaign build already present")

    return status(target)
