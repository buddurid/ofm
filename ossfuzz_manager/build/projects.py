"""What targets exist, and what harnesses each one has.

An oss-fuzz checkout holds well over a thousand projects, each with one or
more fuzz targets. Neither list is written down anywhere convenient, so both
are derived here: projects from the checkout's directory listing, harnesses
from the built output when it exists and from the build script when it does
not.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..config import Target
from ..utils import OfmError

#: Every fuzz target links the libFuzzer entry point, whatever engine it was
#: built with. oss-fuzz's own runner identifies targets the same way.
FUZZ_TARGET_MAGIC = b"LLVMFuzzerTestOneInput"

#: Things that live in $OUT and are not fuzz targets.
NOT_TARGETS = {"llvm-symbolizer", "jazzer_agent_deploy.jar", "jazzer_driver"}
NOT_TARGET_SUFFIXES = {".so", ".a", ".o", ".dict", ".options", ".txt", ".jar",
                       ".json", ".zip", ".class", ".pyc", ".dll", ".py"}


def projects_dir(infra: Path) -> Path:
    path = Path(infra) / "projects"
    if not path.is_dir():
        raise OfmError(f"no projects/ under {infra} — not an oss-fuzz checkout")
    return path


def list_projects(infra: Path, search: str | None = None) -> list[str]:
    """Project names in the checkout, optionally filtered by substring."""
    names = sorted(p.name for p in projects_dir(infra).iterdir()
                   if p.is_dir() and not p.name.startswith("."))
    if search:
        needle = search.lower()
        names = [n for n in names if needle in n.lower()]
    return names


def project_exists(infra: Path, project: str) -> bool:
    return (projects_dir(infra) / project).is_dir()


def _is_fuzz_target(path: Path) -> bool:
    if path.name in NOT_TARGETS or path.suffix.lower() in NOT_TARGET_SUFFIXES:
        return False
    if path.name.startswith(("afl-", "llvm-", "dummy_", "libclang")):
        return False
    try:
        if not path.is_file() or not path.stat().st_mode & 0o111:
            return False
        with path.open("rb") as handle:
            # The symbol lands in the first few MB of any real target; this
            # avoids reading a 200MB binary to answer a listing.
            return FUZZ_TARGET_MAGIC in handle.read(16 << 20)
    except OSError:
        return False


def _from_build_script(infra: Path, project: str) -> list[str]:
    """Best-effort guess at target names before anything has been built.

    build.sh almost always copies or links each target into $OUT by name.
    This is a hint for `ofm fuzzers` on an unbuilt project, never a source
    of truth — the labelled output says as much.
    """
    import re

    script = projects_dir(infra) / project / "build.sh"
    try:
        text = script.read_text(errors="replace")
    except OSError:
        # Plenty of projects keep their build script upstream and ship only
        # a Dockerfile. For those, nothing short of building can answer the
        # question, and pretending otherwise would be worse than silence.
        return []
    found: set[str] = set()
    for pattern in (r"\$OUT/([A-Za-z0-9_.-]+)", r"\$\{OUT\}/([A-Za-z0-9_.-]+)",
                    r"-o\s+\$OUT/([A-Za-z0-9_.-]+)"):
        for name in re.findall(pattern, text):
            if "." in name or name.startswith("$"):
                continue
            found.add(name)
    return sorted(found)


@dataclass
class Harness:
    name: str
    built: bool
    dictionary: bool = False
    options: bool = False
    size: int = 0

    def describe(self) -> str:
        extras = []
        if self.dictionary:
            extras.append("dict")
        if self.options:
            extras.append("options")
        where = f"{self.size / 1e6:.1f} MB" if self.built else "not built"
        return f"{self.name:36s} {where:>12s}  {' '.join(extras)}"


def built_targets(target: Target, project: str | None = None) -> list[Harness]:
    """Fuzz targets actually present in the build output. No guessing.

    Build verification uses this: falling back to a guess there would let a
    failed build look like a successful one.
    """
    project = project or target.project
    out_dir = target.build_root / "out" / project
    harnesses: list[Harness] = []
    if out_dir.is_dir():
        for path in sorted(out_dir.iterdir()):
            if not _is_fuzz_target(path):
                continue
            harnesses.append(Harness(
                name=path.name, built=True,
                dictionary=(out_dir / f"{path.name}.dict").is_file(),
                options=(out_dir / f"{path.name}.options").is_file(),
                size=path.stat().st_size))
    return harnesses


def list_fuzzers(target: Target, project: str | None = None) -> list[Harness]:
    """Harnesses for a project: from the build when present, else guessed."""
    project = project or target.project
    harnesses = built_targets(target, project)
    if harnesses:
        return harnesses
    if not project_exists(target.infra, project):
        raise OfmError(
            f"no project {project!r} in {projects_dir(target.infra)}. "
            "Try `ofm projects --search <text>`."
        )
    return [Harness(name=n, built=False) for n in _from_build_script(target.infra, project)]
