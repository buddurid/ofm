"""Take a project name and leave a target ready to fuzz.

Everything between "I want to fuzz libpng" and a running campaign is
mechanical: check the project exists, build the two binaries in the only
order that works, find out what harnesses it has, fetch the public corpus
for the one chosen. Doing it by hand is four commands and three chances to
point something at the wrong directory.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..config import Target
from ..corpus import PullResult, fetch_public_corpus
from ..utils import OfmError, log
from .builder import BuildStatus, ensure_builds, status
from .projects import Harness, list_fuzzers, project_exists


@dataclass
class Provisioned:
    target: Target
    builds: BuildStatus
    harnesses: list[Harness] = field(default_factory=list)
    corpus_dir: Path | None = None
    corpus: PullResult | None = None
    config_path: Path | None = None

    def describe(self) -> list[str]:
        lines = [f"project     {self.target.project}",
                 f"fuzzer      {self.target.fuzzer}",
                 *(f"            {line}" for line in self.builds.describe())]
        if self.harnesses:
            names = ", ".join(h.name for h in self.harnesses)
            lines.append(f"harnesses   {len(self.harnesses)}: {names}")
        if self.corpus:
            lines.append(f"corpus      {self.corpus.describe()}")
        elif self.corpus_dir:
            lines.append(f"corpus      skipped ({self.corpus_dir})")
        if self.config_path:
            lines.append(f"config      {self.config_path}")
        return lines

    def next_steps(self) -> list[str]:
        return [
            "",
            "next:",
            f"  ofm coverage --corpus {self.corpus_dir} --report-dir /tmp/{self.target.fuzzer}_probe",
            f"  ofm query --digest /tmp/{self.target.fuzzer}_probe --dark --top 10",
        ]


def default_corpus_dir(target: Target, base: Path | None = None) -> Path:
    base = Path(base) if base else Path("corpus")
    return base / f"{target.project}_{target.fuzzer}"


def choose_fuzzer(target: Target, harnesses: list[Harness]) -> str:
    """Pick a harness when the caller did not name one.

    One harness means there is no choice to make. More than one is a
    decision with real consequences -- different harnesses reach different
    code and need different input formats -- so it is handed back to the
    caller rather than guessed.
    """
    if target.fuzzer:
        names = [h.name for h in harnesses]
        if harnesses and target.fuzzer not in names:
            raise OfmError(
                f"{target.project} has no harness named {target.fuzzer!r}. "
                f"Available: {', '.join(names)}"
            )
        return target.fuzzer
    if len(harnesses) == 1:
        log(f"only one harness; using {harnesses[0].name}")
        return harnesses[0].name
    if not harnesses:
        raise OfmError(
            f"{target.project} has not been built here, so its harnesses "
            "are unknown. Build it first:\n"
            f"    ofm setup {target.project} --skip-corpus\n"
            "then `ofm fuzzers` lists them."
        )
    raise OfmError(
        f"{target.project} has {len(harnesses)} harnesses: "
        + ", ".join(h.name for h in harnesses)
        + ". Pass --fuzzer to choose one."
    )


def write_config(target: Target, path: Path) -> Path:
    """Write a target config. Only the [target] table; comments are ours."""
    path = Path(path)
    try:
        # Relative only when the checkout really is below the config, so a
        # pair of directories can move together. Anything else is written
        # absolute rather than as a chain of `..` that happens to resolve.
        infra_value = str(target.infra.relative_to(path.parent.resolve()))
    except ValueError:
        infra_value = str(target.infra)
    path.write_text(
        "# Written by `ofm setup`. Paths are relative to this file.\n\n"
        "[target]\n"
        f'infra        = "{infra_value}"\n'
        f'project      = "{target.project}"\n'
        f'fuzzer       = "{target.fuzzer}"\n'
        f'engine       = "{target.engine}"\n'
        f'sanitizer    = "{target.sanitizer}"\n'
        f'architecture = "{target.architecture}"\n'
        f'language     = "{target.language}"\n')
    return path


def setup(target: Target, *, corpus_dir: Path | None = None,
          skip_build: bool = False, skip_corpus: bool = False,
          force_build: bool = False, config_path: Path | None = None,
          max_corpus_size: int = 1 << 20) -> Provisioned:
    """Build, discover harnesses, fetch a corpus. Idempotent."""
    if not project_exists(target.infra, target.project):
        raise OfmError(
            f"no project {target.project!r} in {target.infra}/projects. "
            "Try `ofm projects --search <text>`."
        )

    if skip_build:
        builds = status(target)
        log("skipping build")
    else:
        # Both builds, coverage first: they share an output directory and
        # the second overwrites the first.
        builds = ensure_builds(target, force=force_build)

    harnesses = list_fuzzers(target)
    fuzzer = choose_fuzzer(target, harnesses)
    if fuzzer != target.fuzzer:
        target = Target(infra=target.infra, project=target.project,
                        fuzzer=fuzzer, engine=target.engine,
                        sanitizer=target.sanitizer,
                        architecture=target.architecture,
                        language=target.language)

    result = Provisioned(target=target, builds=builds, harnesses=harnesses)
    result.corpus_dir = Path(corpus_dir) if corpus_dir else default_corpus_dir(target)
    if not skip_corpus:
        result.corpus = fetch_public_corpus(
            target.project, target.fuzzer, result.corpus_dir,
            max_size=max_corpus_size)
    if config_path:
        result.config_path = write_config(target, config_path)
    return result
