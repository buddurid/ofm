"""Run afl-fuzz, and let things join the campaign while it runs.

The campaign is started with `-M main` and two foreign-corpus directories:

    -F <pulled>   the corpus we resumed from, imported into the live queue
    -F <inject>   a directory anything may drop inputs into, mid-run

`-F` is the whole reason an external generator can contribute at all. AFL
re-reads foreign directories during the run via `read_foreign_testcases()`
-> `save_if_interesting()`, so an input dropped there is picked up, judged on
AFL's own edge measure, and queued if it earns it. No restart, no `-i`.
"""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Target
from ..utils import OfmError, log
from ..utils.docker import Mount, chown_to_host

#: AFL needs its calibration pass to settle before `fuzzer_stats` means
#: anything. Reading it earlier reports absurd exec rates and an empty queue.
WARMUP_SEC = 180

AFL_ENV = {
    "FUZZING_ENGINE": "afl",
    "SANITIZER": "address",
    "AFL_I_DONT_CARE_ABOUT_MISSING_CRASHES": "1",
    "AFL_SKIP_CPUFREQ": "1",
    "AFL_TRY_AFFINITY": "1",
    "AFL_FAST_CAL": "1",
    "AFL_CMPLOG_ONLY_NEW": "1",
    "AFL_FORKSRV_INIT_TMOUT": "30000",
    "AFL_IGNORE_PROBLEMS": "1",
    "AFL_IGNORE_UNKNOWN_ENVS": "1",
    # Import from the foreign dirs before mutating, so a contributed input
    # is tried while it is still news.
    "AFL_IMPORT_FIRST": "1",
    "ASAN_OPTIONS": "abort_on_error=1:symbolize=0:detect_odr_violation=0",
    # AFL aborts outright on custom MSAN_OPTIONS without exit_code=86.
    "MSAN_OPTIONS": "exit_code=86:symbolize=0",
    "UBSAN_OPTIONS": "symbolize=0",
}

STAT_KEYS = ("execs_done", "execs_per_sec", "corpus_count", "corpus_imported",
             "edges_found", "saved_crashes", "saved_hangs", "cycles_done",
             "max_depth", "pending_favs")


def read_stats(target: Target, campaign_out: Path, instance: str = "main") -> dict:
    """Parse `fuzzer_stats`, tolerating the file not being readable yet."""
    path = Path(campaign_out) / instance / "fuzzer_stats"
    stats: dict[str, str] = {}
    try:
        text = path.read_text(errors="replace")
    except OSError:
        return stats
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if key in STAT_KEYS:
            stats[key] = value
    return stats


@dataclass
class Campaign:
    """A running afl-fuzz container."""

    target: Target
    campaign_out: Path
    seed_dir: Path
    inject_dir: Path
    foreign_dirs: list[Path] = field(default_factory=list)
    container_name: str = "ofm_campaign"
    seconds: int = 3600
    timeout_ms: str = "5000+"
    log_path: Path | None = None
    process: subprocess.Popen | None = None
    started_at: float | None = None

    # ---------------------------------------------------------------- #

    def queue_dir(self, instance: str = "main") -> Path:
        return self.campaign_out / instance / "queue"

    def _command(self) -> list[str]:
        out_mnt = self.target.out_dir
        dict_path = out_mnt / f"{self.target.fuzzer}.dict"
        dict_arg = f"-x /out/{self.target.fuzzer}.dict " if dict_path.is_file() else ""
        if not dict_arg:
            log(f"no dictionary at {dict_path}; running without -x")

        mounts = [
            Mount(out_mnt, "/out"),
            Mount(self.seed_dir, "/in", ro=True),
            Mount(self.inject_dir, "/inject"),
            Mount(self.campaign_out, "/out_afl"),
        ]
        foreign_args = ["-F", "/inject"]
        for index, extra in enumerate(self.foreign_dirs):
            dest = f"/foreign_{index}"
            mounts.insert(-1, Mount(extra, dest, ro=True))
            foreign_args = ["-F", dest, *foreign_args]

        cmd = ["docker", "run", "--rm", "--name", self.container_name]
        for key, value in AFL_ENV.items():
            cmd += ["-e", f"{key}={value}"]
        for mount in mounts:
            cmd += ["-v", mount.as_arg()]
        inner = (
            "cd /out && rm -rf /out_afl/main && "
            f"/out/afl-fuzz -M main -i /in -o /out_afl {' '.join(foreign_args)} "
            f"-t {self.timeout_ms} {dict_arg}"
            f"-V {self.seconds} -- /out/{self.target.fuzzer}"
        )
        cmd += [self.target.image_or_base_runner(), "bash", "-c", inner]
        return cmd

    def start(self, *, warmup: int = WARMUP_SEC) -> "Campaign":
        # Starting twice launches a second container under the same --name,
        # which docker refuses; the failed Popen then replaces the live one,
        # so `finished` reads True immediately, the loop exits, and stop()
        # leaves the real container fuzzing with nobody reading it. Entering
        # an already-started campaign as a context manager is the obvious way
        # to do that by accident.
        if self.process is not None:
            return self
        if not self.target.has_afl_build():
            raise OfmError(
                f"no campaign build in {self.target.out_dir} — run `ofm build`"
            )
        for directory in (self.campaign_out, self.inject_dir, self.seed_dir):
            Path(directory).mkdir(parents=True, exist_ok=True)
        if not any(Path(self.seed_dir).iterdir()):
            raise OfmError(
                f"seed dir {self.seed_dir} is empty — AFL needs at least one "
                "input in -i (the resumed corpus goes in via -F instead)"
            )

        log(f"starting afl-fuzz for {self.seconds}s "
            f"({len(self.foreign_dirs) + 1} foreign dir(s))")
        handle = open(self.log_path or (self.campaign_out / "campaign.log"), "wb")
        self.process = subprocess.Popen(self._command(), stdout=handle,
                                        stderr=subprocess.STDOUT)
        self.started_at = time.time()
        if warmup:
            time.sleep(warmup)
        return self

    # ---------------------------------------------------------------- #

    @property
    def finished(self) -> bool:
        """True once the fuzzer is gone.

        Checked against the container, not our Popen: the two can disagree,
        and believing the handle has already ended one campaign fourteen
        minutes into an hour.
        """
        if self.process is None:
            return False
        if self.process.poll() is None:
            return False
        return not self.running()

    def elapsed(self) -> float:
        return time.time() - self.started_at if self.started_at else 0.0

    def remaining(self) -> float:
        return max(0.0, self.seconds - self.elapsed())

    def stats(self) -> dict:
        return read_stats(self.target, self.campaign_out)

    def chown(self) -> None:
        """AFL writes root-owned 0700 dirs; make the queue readable again."""
        chown_to_host(self.campaign_out)

    def running(self) -> bool:
        """Is the CONTAINER alive? Not the same as our Popen being alive."""
        proc = subprocess.run(
            ["docker", "ps", "--filter", f"name=^{self.container_name}$",
             "--format", "{{.Names}}"],
            capture_output=True, text=True)
        return self.container_name in (proc.stdout or "")

    def stop(self) -> None:
        """Kill the container, then reap our handle on it.

        The container is addressed by name rather than through the Popen:
        afl-fuzz outlives a dead client handle perfectly happily, and a stop
        that only looked at the handle left an hour-long fuzzing container
        running with nothing attached to it.
        """
        if self.running():
            subprocess.run(["docker", "kill", self.container_name],
                           capture_output=True)
        if self.process and self.process.poll() is None:
            try:
                self.process.wait(timeout=60)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.chown()

    def __enter__(self) -> "Campaign":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
