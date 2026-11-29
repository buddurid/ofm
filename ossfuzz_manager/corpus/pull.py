"""Get real-world seeds into a directory, whatever shape they arrive in.

Sources differ (a public zip, a GCS bucket, somebody's old AFL output tree)
but the destination never does: a flat directory of deduplicated inputs named
by content hash. Everything downstream can then assume that shape.
"""

from __future__ import annotations

import hashlib
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from ..utils import OfmError, log

#: Files that turn up next to inputs and are never inputs themselves.
SKIP_NAMES = {
    "fuzzer_stats", "plot_data", "README", "README.txt", ".gitkeep",
    "state", "auto_dict.txt", ".cur_input", "cmdline", "afl_options.txt",
}
SKIP_SUFFIXES = {".log", ".txt", ".py", ".md", ".options", ".dict",
                 ".json", ".gcda", ".profraw", ".profdata"}
CRASH_DIRS = {"crashes", "crash", "hangs", "hang"}

DEFAULT_MAX_SIZE = 1 << 20
DEFAULT_MAX_FILES = 1_000_000


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class PullResult:
    out_dir: Path
    imported: int
    duplicates: int
    rejected: int

    def describe(self) -> str:
        return (f"{self.imported:,} inputs -> {self.out_dir} "
                f"({self.duplicates:,} duplicates, {self.rejected:,} rejected)")


def looks_like_input(path: Path) -> bool:
    """A fuzz input is a non-empty blob that is not build or run metadata."""
    if path.name in SKIP_NAMES:
        return False
    # AFL names queue entries `id:000123,...`, which have no suffix at all;
    # anything else carrying a text-ish suffix is tooling output.
    if not path.name.startswith("id:") and path.suffix.lower() in SKIP_SUFFIXES:
        return False
    try:
        return path.stat().st_size > 0
    except OSError:
        return False


def collect(root: Path) -> list[Path]:
    """Every file under `root`, flattening AFL sync layouts and mixed trees."""
    return [p for p in sorted(Path(root).rglob("*")) if p.is_file()]


def import_files(sources: list[Path], out_dir: Path, *,
                 max_size: int = DEFAULT_MAX_SIZE,
                 keep_crashes: bool = False,
                 max_files: int = DEFAULT_MAX_FILES) -> PullResult:
    """Copy normalized, deduplicated inputs into `out_dir`."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    seen: set[str] = set()
    imported = duplicates = rejected = 0

    for src in sources:
        if imported >= max_files:
            break
        if not looks_like_input(src):
            rejected += 1
            continue
        if not keep_crashes and src.parent.name.lower() in CRASH_DIRS:
            rejected += 1
            continue
        try:
            data = src.read_bytes()
        except OSError:
            rejected += 1
            continue
        if len(data) > max_size:
            rejected += 1
            continue
        digest = sha256(data)
        if digest in seen:
            duplicates += 1
            continue
        seen.add(digest)
        dest = out_dir / digest[:16]
        if dest.exists():
            duplicates += 1
            continue
        dest.write_bytes(data)
        imported += 1

    return PullResult(out_dir, imported, duplicates, rejected)


def _unzip(zip_path: Path, work: Path) -> list[Path]:
    dest = work / zip_path.stem
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(dest)
    return collect(dest)


def _fetch_url(url: str, work: Path) -> list[Path]:
    zip_path = work / "download.zip"
    log(f"downloading {url}")
    proc = subprocess.run(["curl", "-fsSL", "-o", str(zip_path), url])
    if proc.returncode != 0:
        raise OfmError(f"download failed (curl rc={proc.returncode}): {url}")
    return _unzip(zip_path, work)


def _fetch_gcloud(gs_path: str, work: Path) -> list[Path]:
    dest = work / "gcloud_corpus"
    dest.mkdir(parents=True, exist_ok=True)
    log(f"gcloud storage cp -r {gs_path}")
    proc = subprocess.run(["gcloud", "storage", "cp", "-r", gs_path, str(dest)])
    if proc.returncode != 0:
        raise OfmError(
            f"gcloud copy failed (rc={proc.returncode}). The OSS-Fuzz corpus "
            "buckets need `gcloud auth login` first."
        )
    sources = collect(dest)
    # Buckets often hold zipped shards rather than loose inputs.
    for shard in list(dest.rglob("*.zip")):
        sources.extend(_unzip(shard, work / "gcloud_unzip"))
    return sources


def pull(out_dir: Path, *, url: str | None = None, gcloud: str | None = None,
         source: Path | None = None, **options) -> PullResult:
    """Fetch from exactly one source and normalize into `out_dir`."""
    chosen = [name for name, value in
              (("url", url), ("gcloud", gcloud), ("from", source)) if value]
    if len(chosen) != 1:
        raise OfmError(
            "pull needs exactly one source: --url, --gcloud or --from "
            f"(got {', '.join(chosen) or 'none'})"
        )

    with tempfile.TemporaryDirectory(prefix="ofm-pull-") as tmp:
        work = Path(tmp)
        if url:
            sources = _fetch_url(url, work)
        elif gcloud:
            sources = _fetch_gcloud(gcloud, work)
        else:
            src = Path(source)
            if not src.exists():
                raise OfmError(f"source does not exist: {src}")
            sources = (_unzip(src, work) if src.is_file()
                       else collect(src))
        result = import_files(sources, out_dir, **options)

    log(result.describe())
    return result
