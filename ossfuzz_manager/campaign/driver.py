"""Run a campaign, and let a generator contribute to it on a timer.

One AFL process runs for the whole duration. On each slot the loop takes a
coverage snapshot, hands the freshest digest to the generator, and offers
whatever it produced back to the live queue through `-F`. Leave the
generator out and the same loop is a control arm: identical clock, identical
snapshots, no contributions.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Target
from ..corpus import minimize
from ..coverage import Snapshot, Timeline, count_inputs, measure
from ..report import render_progress
from ..utils import OfmError, log
from .afl import Campaign, read_stats
from .generator import Generator, GeneratorResult
from .inject import Injector, imported_inputs


@dataclass
class CycleRecord:
    cycle: int
    time: str
    status: str
    injected: int = 0
    accepted: object = None
    duration_sec: float = 0.0
    queue: object = None
    imported_delta: object = None
    edges_delta: object = None
    summary: str = ""


@dataclass
class CampaignResult:
    run_dir: Path
    timeline: Timeline
    cycles: list[CycleRecord] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    injected_total: int = 0
    imported: list = field(default_factory=list)

    def describe(self) -> list[str]:
        lines = [f"run dir      {self.run_dir}",
                 f"cycles       {len(self.cycles)}",
                 f"injected     {self.injected_total}",
                 f"imported     {len(self.imported)} of those reached the queue"]
        if self.stats:
            lines.append("counters     " + "  ".join(
                f"{k}={v}" for k, v in self.stats.items()))
        return lines


def _int(stats: dict, key: str):
    try:
        return int(stats.get(key, ""))
    except (TypeError, ValueError):
        return None


def run_campaign(
    target: Target,
    run_dir: Path,
    *,
    seconds: int = 3600,
    cycle_interval: int = 900,
    generator: Generator | None = None,
    seeds: Path | None = None,
    foreign_dirs: list[Path] | None = None,
    container_name: str = "ofm_campaign",
    skip_growth_pct: float = 0.0,
    warmup: int = 180,
    tick: bool = True,
) -> CampaignResult:
    run_dir = Path(run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    campaign_out = run_dir / "afl_out"
    inject_dir = run_dir / "inject"
    corpus_dir = run_dir / "corpus"
    seed_dir = Path(seeds) if seeds else run_dir / "in_seed"
    seed_dir.mkdir(parents=True, exist_ok=True)
    if not any(seed_dir.iterdir()):
        # AFL needs something in -i; the real corpus arrives through -F.
        (seed_dir / "seed").write_bytes(b"\n")

    output_dir = run_dir / (generator.output_dir if generator else "accepted")
    output_dir.mkdir(parents=True, exist_ok=True)
    timeline = Timeline.load(run_dir / "tick_report")
    injector = Injector(inject_dir=inject_dir, mirror_dir=corpus_dir)
    result = CampaignResult(run_dir=run_dir, timeline=timeline)

    campaign = Campaign(
        target=target, campaign_out=campaign_out, seed_dir=seed_dir,
        inject_dir=inject_dir, foreign_dirs=[Path(p) for p in (foreign_dirs or [])],
        container_name=container_name, seconds=seconds,
        log_path=run_dir / "campaign.log")

    def take_tick(label: str) -> Snapshot | None:
        if not tick:
            return None
        campaign.chown()
        queue = campaign.queue_dir()
        if not queue.is_dir():
            log(f"no queue at {queue} yet; skipping tick")
            return None
        index = timeline.next_tick
        digest = measure(target, queue, timeline.tick_dir(index))
        snap = timeline.append(Snapshot.of(
            digest, index, count_inputs(queue), label, timeline.baseline()))
        render_progress(timeline.snapshots,
                        timeline.directory / "progress.html",
                        f"{target.project}/{target.fuzzer} coverage progress")
        timeline.log_last()
        return snap

    with campaign.start(warmup=warmup):
        # Baseline BEFORE the first cycle. Snapshots otherwise exist only
        # after a cycle has run, so cycle 1 would have no coverage of its own
        # and would have to fall back to some static file naming a different
        # corpus from another day.
        if tick:
            log("baseline tick (before the first cycle)")
            take_tick("baseline")

        if generator is not None:
            generator.setup(run_dir, {
                "run_dir": run_dir,
                "digest_dir": timeline.latest_digest_dir() or "",
                "corpus_dir": corpus_dir, "output_dir": output_dir,
                "queue_dir": campaign.queue_dir(), "cycle": 0})

        prev_stats = read_stats(target, campaign_out)
        slot = 0
        while True:
            slot += 1
            deadline = slot * cycle_interval
            while campaign.elapsed() < deadline and not campaign.finished:
                time.sleep(5)
            if campaign.finished or campaign.remaining() <= 0:
                log("campaign finished")
                break

            if generator is None:
                log(f"=== slot {slot}: control arm, no generator ===")
                take_tick(f"slot {slot}")
                result.cycles.append(CycleRecord(
                    cycle=slot, time=time.strftime("%H:%M"), status="control"))
                continue

            # A cycle that cannot finish before the campaign ends produces
            # inputs nothing will ever fuzz. Running it anyway burns the
            # generator's budget and writes a record that looks like work.
            if campaign.remaining() < generator.cap_sec * 0.5:
                log(f"=== slot {slot}: SKIPPED — only "
                    f"{campaign.remaining():.0f}s left, less than half the "
                    f"generator's {generator.cap_sec}s cap ===")
                result.cycles.append(CycleRecord(
                    cycle=slot, time=time.strftime("%H:%M"),
                    status="skipped: campaign ending"))
                break

            growth = timeline.growth_pct("branches")
            if skip_growth_pct > 0 and growth is not None and growth > skip_growth_pct:
                log(f"=== slot {slot}: SKIPPED — coverage grew "
                    f"{growth:.2f}% > {skip_growth_pct:.2f}%; letting AFL work ===")
                result.cycles.append(CycleRecord(
                    cycle=slot, time=time.strftime("%H:%M"),
                    status=f"skipped: still growing ({growth:.2f}%)"))
                take_tick(f"slot {slot} (skipped)")
                continue

            log(f"=== slot {slot}: generator cycle ==="
                + (f" (growth {growth:.2f}%)" if growth is not None else ""))
            campaign.chown()
            try:
                minimize(target, campaign.queue_dir(), corpus_dir)
            except OfmError as exc:
                log(f"minimize failed ({exc}); using the queue as-is")
                corpus_dir = campaign.queue_dir()

            digest_dir = timeline.latest_digest_dir()
            if digest_dir is None:
                log("no coverage digest yet; the generator will have no targets")
            context = {
                "run_dir": run_dir, "digest_dir": digest_dir or "",
                "corpus_dir": corpus_dir, "output_dir": output_dir,
                "queue_dir": campaign.queue_dir(), "cycle": slot,
            }
            outcome: GeneratorResult = generator.run(slot, run_dir, context)
            injected = injector.inject_dir_contents(output_dir)
            result.injected_total += injected

            campaign.chown()
            stats = read_stats(target, campaign_out)
            record = CycleRecord(
                cycle=slot, time=time.strftime("%H:%M"),
                status=("timed out" if outcome.timed_out else f"rc={outcome.returncode}"),
                injected=injected, accepted=outcome.accepted,
                duration_sec=outcome.duration_sec,
                queue=_int(stats, "corpus_count"),
                summary=outcome.summary)
            for key, attr in (("corpus_imported", "imported_delta"),
                              ("edges_found", "edges_delta")):
                now, before = _int(stats, key), _int(prev_stats, key)
                if now is not None and before is not None:
                    setattr(record, attr, now - before)
            prev_stats = stats or prev_stats
            result.cycles.append(record)
            log(f"slot {slot}: injected={injected} accepted={outcome.accepted} "
                f"queue={record.queue} imported_delta={record.imported_delta}")
            take_tick(f"after cycle {slot}")

    campaign.chown()
    if tick:
        take_tick("final")
    result.stats = read_stats(target, campaign_out)
    result.imported = imported_inputs(campaign.queue_dir(), inject_dir)
    log(f"injected {result.injected_total}, "
        f"{len(result.imported)} reached the queue")
    return result
