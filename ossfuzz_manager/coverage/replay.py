"""Run a corpus through the coverage build and turn it into a digest.

The chain is always the same:

    base-runner `coverage`  ->  .profraw  ->  llvm-profdata merge  ->  .profdata
    llvm-cov export         ->  functions_export.json
    llvm-cov report         ->  report/linux/summary.json
    build_digest            ->  digest.json

Only the corpus changes. A campaign tick, a before/after comparison and a
one-off question about a single directory are the same call with different
arguments.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..config import Target
from ..utils import OfmError, log
from ..utils.docker import Mount, chown_to_host, run
from .digest import Digest, build_digest

#: Replaying a large corpus through an instrumented build is slow; this is a
#: ceiling that catches a hang, not an expectation.
REPLAY_TIMEOUT = 4 * 3600
EXPORT_TIMEOUT = 1800


def replay_corpus(target: Target, corpus_dir: Path, report_dir: Path,
                  *, read_only: bool = True) -> Path:
    """Execute every input in `corpus_dir` under the coverage build."""
    corpus_dir = Path(corpus_dir).resolve()
    report_dir = Path(report_dir).resolve()
    if not target.has_coverage_build():
        raise OfmError(
            f"no coverage build at {target.coverage_dir} — run `ofm build` first"
        )
    if not corpus_dir.is_dir():
        raise OfmError(f"corpus dir does not exist: {corpus_dir}")
    report_dir.mkdir(parents=True, exist_ok=True)

    log(f"replaying {corpus_dir} through the coverage build")
    run(
        target.image_or_base_runner(),
        ["coverage", target.fuzzer],
        env={
            # The coverage script is written for libFuzzer's driver; the AFL
            # engine never enters this path, so these stay fixed regardless
            # of how the campaign binary was built.
            "FUZZING_ENGINE": "libfuzzer",
            "HELPER": "True",
            "FUZZING_LANGUAGE": target.language,
            "PROJECT": target.project,
            "SANITIZER": "coverage",
            "COVERAGE_EXTRA_ARGS": "",
            "ARCHITECTURE": target.architecture,
            "COVERAGE_OUTPUT_DIR": "/coverage_report",
        },
        mounts=[
            Mount(target.coverage_dir, "/out"),
            Mount(corpus_dir, f"/corpus/{target.fuzzer}", ro=read_only),
            Mount(report_dir, "/coverage_report"),
        ],
        timeout=REPLAY_TIMEOUT,
    )
    chown_to_host(report_dir)
    return report_dir


def export_functions(target: Target, report_dir: Path) -> Path:
    """`llvm-cov export` for the profdata in `report_dir`, if it is stale."""
    report_dir = Path(report_dir).resolve()
    profdata = report_dir / "dumps" / f"{target.fuzzer}.profdata"
    if not profdata.is_file():
        raise OfmError(f"no profdata under {report_dir} — replay first")

    export_path = report_dir / "functions_export.json"
    if (export_path.is_file()
            and export_path.stat().st_mtime >= profdata.stat().st_mtime):
        return export_path

    log("exporting function-level coverage (llvm-cov export)")
    inner = (
        "cd /out && "
        f"shared=$(coverage_helper shared_libs -build-dir=/out "
        f"-object=/out/{target.fuzzer} || true) && "
        f"llvm-cov export -instr-profile=/coverage_report/dumps/{target.fuzzer}.profdata "
        f"-object=/out/{target.fuzzer} $shared > /coverage_report/functions_export.json"
    )
    run(
        target.image_or_base_runner(),
        ["bash", "-c", inner],
        mounts=[Mount(target.coverage_dir, "/out"),
                Mount(report_dir, "/coverage_report")],
        timeout=EXPORT_TIMEOUT,
    )
    chown_to_host(report_dir)
    return export_path


def digest_report(target: Target, report_dir: Path, *, write: bool = True) -> Digest:
    """Turn an existing llvm-cov report directory into a digest."""
    report_dir = Path(report_dir).resolve()
    summary = report_dir / "report" / "linux" / "summary.json"
    if not summary.is_file():
        raise OfmError(f"no llvm-cov summary under {report_dir} — replay first")
    export = export_functions(target, report_dir)
    data = build_digest(summary, export, target.fuzzer)
    if write:
        (report_dir / "digest.json").write_text(json.dumps(data, indent=1))
    return Digest.from_dict(data, path=report_dir / "digest.json")


def measure(target: Target, corpus_dir: Path, report_dir: Path) -> Digest:
    """Replay a corpus and return its coverage. The whole pipeline, one call."""
    replay_corpus(target, corpus_dir, report_dir)
    return digest_report(target, report_dir)
