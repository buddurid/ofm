"""Hand inputs to a campaign that is already running.

Writing into the `-F` directory is the whole mechanism. AFL decides whether
an input earns a queue slot; this module only makes sure each one is offered
exactly once and that what happened to it can be checked afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..corpus.pull import sha256
from ..utils import log


@dataclass
class Injector:
    """Tracks what has already been offered, so nothing is injected twice."""

    inject_dir: Path
    mirror_dir: Path | None = None
    seen: set[str] = field(default_factory=set)
    prefix: str = "ofm"

    def __post_init__(self) -> None:
        Path(self.inject_dir).mkdir(parents=True, exist_ok=True)
        if self.mirror_dir:
            Path(self.mirror_dir).mkdir(parents=True, exist_ok=True)

    def inject_bytes(self, data: bytes) -> str | None:
        """Offer one input. Returns its name, or None if already offered."""
        digest = sha256(data)
        if digest in self.seen:
            return None
        self.seen.add(digest)
        name = f"{self.prefix}_{digest[:16]}.bin"
        (Path(self.inject_dir) / name).write_bytes(data)
        if self.mirror_dir:
            # A copy outside the sync dir, so the set an external tool
            # reasons about survives AFL doing whatever it likes to -F.
            (Path(self.mirror_dir) / name).write_bytes(data)
        return name

    def inject_dir_contents(self, source: Path) -> int:
        """Offer every file in `source`; returns how many were new."""
        source = Path(source)
        if not source.is_dir():
            return 0
        injected = 0
        for path in sorted(source.iterdir()):
            if not path.is_file():
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            if self.inject_bytes(data):
                injected += 1
        if injected:
            log(f"injected {injected} input(s) into {self.inject_dir}")
        return injected


def imported_inputs(queue_dir: Path, inject_dir: Path) -> list[tuple[str, str]]:
    """Which injected inputs AFL actually took, by content.

    AFL renames what it imports (`id:004577,sync:inject_1,src:...,+cov`), so
    matching on filename proves nothing. Hashing both sides does, and the
    queue entry's own name then says whether AFL judged it new coverage.
    """
    offered: dict[str, str] = {}
    for path in Path(inject_dir).glob("*"):
        if path.is_file():
            try:
                offered[sha256(path.read_bytes())] = path.name
            except OSError:
                continue
    if not offered:
        return []

    found: list[tuple[str, str]] = []
    try:
        entries = sorted(Path(queue_dir).glob("*"))
    except OSError:
        return []
    for path in entries:
        if not path.is_file():
            continue
        try:
            digest = sha256(path.read_bytes())
        except OSError:
            continue
        if digest in offered:
            found.append((offered[digest], path.name))
    return found
