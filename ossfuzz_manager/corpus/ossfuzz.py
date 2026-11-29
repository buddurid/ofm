"""Fetch the public corpus OSS-Fuzz keeps for a fuzz target.

ClusterFuzz publishes each target's accumulated corpus as a single zip,
readable over plain HTTPS with no credentials:

    https://storage.googleapis.com/{project}-backup.clusterfuzz-external
        .appspot.com/corpus/libFuzzer/{target}/public.zip

The one wrinkle is `{target}`: some projects name their targets with the
project as a prefix (`libxml2_xml`) and some do not (`libpng_read_fuzzer`).
Rather than guess, both spellings are probed and whichever answers is used.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..utils import OfmError, log
from .pull import PullResult, pull

BUCKET = "{project}-backup.clusterfuzz-external.appspot.com"
PUBLIC_ZIP = "https://storage.googleapis.com/{bucket}/corpus/libFuzzer/{target}/public.zip"


def candidate_names(project: str, fuzzer: str) -> list[str]:
    """The spellings ClusterFuzz might use for this target, best first."""
    names = []
    if not fuzzer.startswith(f"{project}_"):
        names.append(f"{project}_{fuzzer}")
    names.append(fuzzer)
    return names


def _head(url: str, timeout: int = 30) -> tuple[int, int]:
    """(status, content-length). curl keeps this dependency-free."""
    proc = subprocess.run(
        ["curl", "-s", "-I", "--max-time", str(timeout),
         "-o", "/dev/null", "-w", "%{http_code} %{size_header}", url],
        capture_output=True, text=True)
    parts = (proc.stdout or "").split()
    try:
        return int(parts[0]), int(parts[1])
    except (IndexError, ValueError):
        return 0, 0


@dataclass
class CorpusSource:
    url: str
    target_name: str


def find_public_corpus(project: str, fuzzer: str) -> CorpusSource | None:
    """The first spelling whose public zip exists, or None."""
    bucket = BUCKET.format(project=project)
    for name in candidate_names(project, fuzzer):
        url = PUBLIC_ZIP.format(bucket=bucket, target=name)
        status, _ = _head(url)
        if status == 200:
            return CorpusSource(url=url, target_name=name)
        log(f"no public corpus as {name!r} (HTTP {status})")
    return None


def fetch_public_corpus(project: str, fuzzer: str, out_dir: Path,
                        **options) -> PullResult:
    """Download and normalize a target's public corpus into `out_dir`."""
    source = find_public_corpus(project, fuzzer)
    if source is None:
        raise OfmError(
            f"no public corpus for {project}/{fuzzer}. Tried "
            + ", ".join(candidate_names(project, fuzzer))
            + ". Some projects publish nothing; pull from another source "
              "with `ofm corpus pull --url/--from`, or start from seeds in "
              "the project's own repository."
        )
    log(f"public corpus: {source.target_name}")
    return pull(out_dir, url=source.url, **options)
