"""Coverage over the life of a campaign, one snapshot per tick.

Tick 0 is the corpus the campaign started from, so every later number is
stated as a gain against the thing we actually inherited rather than against
zero. Snapshots are appended to `timeline.json`; nothing is ever recomputed,
so a timeline survives a crashed campaign.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..utils import log
from .digest import Digest

METRICS = ("functions", "lines", "branches")


def count_inputs(directory: Path) -> int:
    """Entries in a corpus dir, or -1 when it cannot be read.

    AFL's docker output is root-owned and mode 0700. Counting is best-effort
    on purpose: a tick that cannot count the queue is still a valid coverage
    measurement, and -1 says "unknown" rather than lying with 0.
    """
    try:
        return len(list(Path(directory).glob("*")))
    except OSError:
        return -1


@dataclass
class Snapshot:
    tick: int
    time: str
    label: str
    queue: int
    functions: int = 0
    functions_total: int = 0
    functions_pct: float = 0.0
    lines: int = 0
    lines_total: int = 0
    lines_pct: float = 0.0
    branches: int = 0
    branches_total: int = 0
    branches_pct: float = 0.0
    gained_functions: int | None = None
    gained_lines: int | None = None
    gained_branches: int | None = None

    @classmethod
    def of(cls, digest: Digest, tick: int, queue: int, label: str,
           baseline: Digest | None = None) -> "Snapshot":
        snap = cls(tick=tick, time=time.strftime("%H:%M:%S"),
                   label=label, queue=queue)
        for metric in METRICS:
            setattr(snap, metric, digest.covered(metric))
            setattr(snap, f"{metric}_total", digest.total(metric))
            setattr(snap, f"{metric}_pct", digest.pct(metric))
            if baseline is not None:
                setattr(snap, f"gained_{metric}",
                        digest.covered(metric) - baseline.covered(metric))
        return snap

    def as_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass
class Timeline:
    """The snapshots for one campaign, backed by `<dir>/timeline.json`."""

    directory: Path
    snapshots: list[dict] = field(default_factory=list)

    @classmethod
    def load(cls, directory: str | Path) -> "Timeline":
        directory = Path(directory)
        path = directory / "timeline.json"
        data = json.loads(path.read_text()) if path.is_file() else []
        return cls(directory=directory, snapshots=data)

    @property
    def path(self) -> Path:
        return self.directory / "timeline.json"

    @property
    def next_tick(self) -> int:
        return len(self.snapshots)

    def tick_dir(self, tick: int | None = None) -> Path:
        tick = self.next_tick if tick is None else tick
        if tick == 0:
            return self.directory / "tick_000_baseline"
        return self.directory / f"tick_{tick:03d}"

    def baseline(self) -> Digest | None:
        path = self.directory / "tick_000_baseline" / "digest.json"
        return Digest.load(path) if path.is_file() else None

    def latest_digest_dir(self) -> Path | None:
        """The freshest tick that actually carries a digest.

        A campaign hands this to whatever picks targets. Left to a static
        path, cycle after cycle reads a snapshot of some other corpus taken
        at some other time — which looks like working software and silently
        selects from nothing.
        """
        candidates = [d for d in self.directory.glob("tick_*")
                      if (d / "digest.json").is_file()]
        if not candidates:
            return None
        return max(candidates, key=lambda d: (d / "digest.json").stat().st_mtime)

    def append(self, snapshot: Snapshot) -> Snapshot:
        self.snapshots.append(snapshot.as_dict())
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.snapshots, indent=1))
        return snapshot

    def growth_pct(self, metric: str = "lines") -> float | None:
        """Percent growth between the last two ticks, or None if too short.

        A campaign still climbing steeply does not need help; one that has
        flattened is where an external generator is worth its cost.
        """
        if len(self.snapshots) < 2:
            return None
        previous = self.snapshots[-2].get(metric, 0)
        current = self.snapshots[-1].get(metric, 0)
        if not previous:
            return None
        return (current - previous) / previous * 100.0

    def gained_functions(self, digest: Digest) -> list[str]:
        """Function names covered now that the baseline never reached."""
        base = self.baseline()
        if base is None:
            return []
        now = {f.name for f in digest.functions if f.count > 0}
        before = {f.name for f in base.functions if f.count > 0}
        return sorted(now - before)

    def log_last(self) -> None:
        if not self.snapshots:
            return
        s = self.snapshots[-1]
        log(f"tick {s['tick']}: {s['lines']:,} lines ({s['lines_pct']}%), "
            f"{s['functions']:,} functions, queue {s['queue']:,}"
            + (f", +{s['gained_lines']} lines vs baseline"
               if s.get("gained_lines") is not None else ""))
