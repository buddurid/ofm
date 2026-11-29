"""An external tool that reads coverage and writes candidate inputs.

This package never imports the generator and knows nothing about it beyond a
command line, a working directory and a handful of environment variables. A
coverage-guided LLM agent, a grammar fuzzer or a shell script that copies
files are all the same thing from here: something that is handed the current
coverage and a corpus, and leaves inputs in a directory.

Keeping it at arm's length is deliberate. The moment this module imports a
particular generator, that generator's dependencies become this package's
dependencies, and a campaign can no longer run without it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..utils import OfmError, load_env_file, log

#: Placeholders a generator's env values may use. Everything the generator
#: needs to find its way around is expressed here, so nothing has to be
#: hard-coded on either side.
PLACEHOLDERS = ("run_dir", "digest_dir", "corpus_dir", "output_dir",
                "queue_dir", "cycle", "python")


@dataclass
class GeneratorResult:
    cycle: int
    returncode: int
    duration_sec: float
    report: dict = field(default_factory=dict)
    log_path: Path | None = None
    timed_out: bool = False

    @property
    def accepted(self):
        for key in ("accepted", "accepted_this_cycle", "num_accepted"):
            if key in self.report:
                return self.report[key]
        return None

    @property
    def summary(self) -> str:
        return str(self.report.get("summary", ""))[:200]


@dataclass
class Generator:
    """How to invoke the thing that produces inputs."""

    command: list[str]
    cwd: Path | None = None
    env: dict[str, str] = field(default_factory=dict)
    env_file: Path | None = None
    cap_sec: int = 1200
    #: JSON the generator writes after each run, relative to the run dir.
    report_file: str = "cycle_report.json"
    #: Where the generator leaves inputs, relative to the run dir.
    output_dir: str = "accepted"
    #: Optional one-off command run before the first cycle, with the same
    #: environment. For a generator that wants to study the target once
    #: rather than at the start of every cycle.
    setup_command: list[str] = field(default_factory=list)
    setup_cap_sec: int = 1800

    @classmethod
    def from_toml(cls, path: str | Path) -> "Generator | None":
        """Read a `[generator]` section, if the config has one."""
        import tomllib

        path = Path(path)
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
        section = raw.get("generator")
        if not section:
            return None
        command = section.get("command")
        if not command:
            raise OfmError(f"{path}: [generator] needs a command list")
        base = path.parent
        cwd = section.get("cwd")
        env_file = section.get("env_file")
        return cls(
            command=list(command),
            cwd=(base / cwd).resolve() if cwd else None,
            env=dict(section.get("env") or {}),
            env_file=(base / env_file).resolve() if env_file else None,
            cap_sec=int(section.get("cap_sec", 1200)),
            report_file=section.get("report_file", "cycle_report.json"),
            output_dir=section.get("output_dir", "accepted"),
            setup_command=list(section.get("setup_command") or []),
            setup_cap_sec=int(section.get("setup_cap_sec", 1800)),
        )

    # ---------------------------------------------------------------- #

    def build_env(self, context: dict) -> dict[str, str]:
        """Process environment, then the env file, then our substitutions.

        Order matters: values computed for this cycle must win over a stale
        copy of the same name in the file or the ambient environment.
        """
        context = {"python": sys.executable, **context}
        env = dict(os.environ)
        if self.env_file:
            env.update(load_env_file(self.env_file))
        for key, template in self.env.items():
            try:
                env[key] = str(template).format(**context)
            except KeyError as exc:
                raise OfmError(
                    f"generator env {key}={template!r} uses unknown "
                    f"placeholder {exc}; known: {', '.join(PLACEHOLDERS)}"
                ) from exc
        for key in PLACEHOLDERS:
            env[f"OFM_{key.upper()}"] = str(context.get(key, ""))
        return env

    def resolve(self, argv: list[str], context: dict) -> list[str]:
        """Fill {placeholders} in a command line.

        {python} is the interpreter ofm itself is running under, which is
        how a generator written in Python finds the environment its
        dependencies are installed in without a hard-coded path to someone's
        virtualenv.
        """
        context = {"python": sys.executable, **context}
        out = []
        for arg in argv:
            try:
                out.append(str(arg).format(**context))
            except KeyError as exc:
                raise OfmError(
                    f"generator command {arg!r} uses unknown placeholder "
                    f"{exc}; known: {', '.join(PLACEHOLDERS)}"
                ) from exc
        return out

    def run(self, cycle: int, run_dir: Path, context: dict) -> GeneratorResult:
        run_dir = Path(run_dir)
        log_path = run_dir / f"generator_cycle_{cycle:02d}.log"
        report_path = run_dir / self.report_file
        # A stale report from a previous cycle must not be read as this
        # cycle's result if this one dies before writing.
        report_path.unlink(missing_ok=True)

        env = self.build_env(context)
        started = time.time()
        timed_out = False
        proc = subprocess.Popen(
            self.resolve(self.command, context), cwd=self.cwd, env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            out, err = proc.communicate(timeout=self.cap_sec)
            rc = proc.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            rc = -9
            # SIGTERM first: a well-behaved generator finalizes and writes
            # whatever it already has. SIGKILL only if it ignores that.
            proc.terminate()
            try:
                out, err = proc.communicate(timeout=90)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, err = proc.communicate()
            err = (err or "") + f"\n[ofm] generator capped at {self.cap_sec}s\n"
        log_path.write_text((out or "") + "\n---STDERR---\n" + (err or ""))

        report = {}
        if report_path.is_file():
            try:
                report = json.loads(report_path.read_text())
            except (OSError, json.JSONDecodeError):
                log(f"cycle {cycle}: generator report is unreadable")
        return GeneratorResult(
            cycle=cycle, returncode=rc, duration_sec=round(time.time() - started, 1),
            report=report, log_path=log_path, timed_out=timed_out)

    def setup(self, run_dir: Path, context: dict) -> int | None:
        """Run `setup_command` once, if there is one. Failure is not fatal."""
        if not self.setup_command:
            return None
        log("generator setup")
        env = self.build_env(context)
        try:
            proc = subprocess.run(
                self.resolve(self.setup_command, context), cwd=self.cwd, env=env,
                capture_output=True, text=True, timeout=self.setup_cap_sec)
        except subprocess.TimeoutExpired:
            log("generator setup timed out; continuing without it")
            return -9
        (Path(run_dir) / "generator_setup.log").write_text(
            (proc.stdout or "") + "\n---STDERR---\n" + (proc.stderr or ""))
        if proc.returncode != 0:
            log(f"generator setup rc={proc.returncode}; continuing anyway")
        return proc.returncode
