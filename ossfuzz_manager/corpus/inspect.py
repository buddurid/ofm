"""Describe and shrink a corpus."""

from __future__ import annotations

import shutil
import statistics
from dataclasses import dataclass
from pathlib import Path

from ..config import Target
from ..utils import OfmError, log
from ..utils.docker import Mount, chown_to_host, run

CMIN_TIMEOUT = 2400


@dataclass
class CorpusStats:
    directory: Path
    count: int
    total_bytes: int
    smallest: int
    largest: int
    median: int
    unreadable: int

    def describe(self) -> list[str]:
        if not self.count:
            return [f"{self.directory}: empty"]
        return [
            f"{self.directory}",
            f"  inputs      {self.count:,}",
            f"  total size  {self.total_bytes / 1e6:.1f} MB",
            f"  size        min {self.smallest:,}  median {self.median:,}  "
            f"max {self.largest:,} bytes",
        ] + ([f"  unreadable  {self.unreadable:,}"] if self.unreadable else [])


def stats(directory: Path) -> CorpusStats:
    directory = Path(directory)
    sizes: list[int] = []
    unreadable = 0
    for path in directory.glob("*"):
        if not path.is_file():
            continue
        try:
            sizes.append(path.stat().st_size)
        except OSError:
            unreadable += 1
    if not sizes:
        return CorpusStats(directory, 0, 0, 0, 0, 0, unreadable)
    return CorpusStats(
        directory=directory,
        count=len(sizes),
        total_bytes=sum(sizes),
        smallest=min(sizes),
        largest=max(sizes),
        median=int(statistics.median(sizes)),
        unreadable=unreadable,
    )


def cmin_argv(target: Target) -> list[str]:
    """The in-container afl-cmin command for `target`.

    Two things here are not obvious and both cost a campaign to learn:

    The "@@" is required. Without it afl-cmin pipes each input to stdin,
    which a libFuzzer-style harness never reads, and it reports "no
    instrumentation output detected".

    afl-cmin refuses an output directory that already exists -- even an
    empty one -- and a docker -v mount always creates its target. So it
    writes into a subdirectory it makes itself and the results are moved up
    afterwards. minimize() calls chown_to_host() once the container is gone,
    which is what makes the root-owned results readable from the host.
    """
    inner = "/minout/.cmin"
    return ["bash", "-c",
            f"rm -rf {inner} && "
            f"/out/afl-cmin -i /in -o {inner} -- /out/{target.fuzzer} @@; "
            f"rc=$?; "
            f"if [ -d {inner} ]; then "
            f"  find {inner} -maxdepth 1 -type f -exec mv -t /minout {{}} + || true; "
            f"  rm -rf {inner}; "
            f"fi; "
            f"exit $rc"]


def minimize(target: Target, corpus_dir: Path, out_dir: Path,
             *, timeout: int = CMIN_TIMEOUT) -> CorpusStats:
    """afl-cmin: the same edge coverage, far fewer inputs.

    Run against a live AFL queue this typically cuts it by a quarter to a
    third with no coverage loss. A caller that then has to reason about, or
    mutate, every input pays for that difference directly.
    """
    corpus_dir = Path(corpus_dir).resolve()
    out_dir = Path(out_dir).resolve()
    if not corpus_dir.is_dir():
        raise OfmError(f"corpus dir does not exist: {corpus_dir}")
    if not target.has_afl_build():
        raise OfmError(
            f"afl-cmin needs the campaign build in {target.out_dir} — "
            "run `ofm build` first"
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    # Stale results would otherwise be counted as this run's output, and a
    # failed minimize would look like a successful one.
    for path in out_dir.glob("*"):
        if path.is_file():
            path.unlink()
        else:
            shutil.rmtree(path, ignore_errors=True)

    before = stats(corpus_dir)
    log(f"afl-cmin: {before.count:,} inputs -> {out_dir}")
    # No pipe to `tail`: a pipeline reports the LAST command's status, so
    # piping here handed run(check=True) tail's rc=0 and afl-cmin's failure
    # went unnoticed -- it printed "no instrumentation output detected",
    # exited 1, and this function cheerfully logged "0 inputs" as a result.
    run(
        target.image_or_base_runner(),
        cmin_argv(target),
        env={"AFL_SKIP_BIN_CHECK": "1",
             "ASAN_OPTIONS": "detect_leaks=0:symbolize=0",
             "MSAN_OPTIONS": "exit_code=86:symbolize=0",
             "UBSAN_OPTIONS": "symbolize=0"},
        mounts=[Mount(target.out_dir, "/out"),
                Mount(corpus_dir, "/in", ro=True),
                Mount(out_dir, "/minout")],
        timeout=timeout,
    )
    chown_to_host(out_dir)
    after = stats(out_dir)
    if before.count and not after.count:
        # Minimization that keeps nothing is never a legitimate answer: a
        # corpus with coverage cannot reduce to the empty set. This means the
        # target produced no instrumentation -- wrong build, uninstrumented
        # binary, or the input never reached it -- not that the inputs were
        # redundant.
        raise OfmError(
            f"afl-cmin kept 0 of {before.count:,} inputs. The target produced "
            f"no coverage for any of them, which is a configuration error, not "
            f"a result. Check that {target.out_dir / target.fuzzer} is the "
            f"instrumented campaign build (`ofm build`)."
        )
    log(f"afl-cmin: {before.count:,} -> {after.count:,} inputs")
    return after
