"""Describe and shrink a corpus."""

from __future__ import annotations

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

    before = stats(corpus_dir)
    log(f"afl-cmin: {before.count:,} inputs -> {out_dir}")
    run(
        target.image_or_base_runner(),
        ["bash", "-c",
         f"/out/afl-cmin -i /in -o /minout -- /out/{target.fuzzer} 2>&1 | tail -5"],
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
    log(f"afl-cmin: {before.count:,} -> {after.count:,} inputs")
    return after
