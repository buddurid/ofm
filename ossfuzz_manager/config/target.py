"""What target we are working on, and where its files live.

Nothing in this package names a project, a fuzzer or a source tree. A Target
carries all of it, loaded from a TOML file, the environment, or explicit
keyword arguments, in that order of increasing precedence. Pointing the tools
at a different codebase is a new TOML file and nothing else.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

from ..utils import OfmError

CONFIG_NAMES = ("ofm.toml", "oss-fuzz-manager.toml")

_ENV_PREFIX = "OFM_"
_FIELDS = ("infra", "project", "fuzzer", "engine", "sanitizer",
           "architecture", "language")


@dataclass(frozen=True)
class Target:
    """One OSS-Fuzz project/fuzzer pair inside a local oss-fuzz checkout."""

    infra: Path
    project: str
    fuzzer: str
    engine: str = "afl"
    sanitizer: str = "address"
    architecture: str = "x86_64"
    language: str = "c"

    # ---------------------------------------------------------------- #
    # construction
    # ---------------------------------------------------------------- #

    @classmethod
    def load(cls, path: str | Path | None = None, *, discover: bool = True,
             require_fuzzer: bool = True, **overrides) -> "Target":
        """TOML (or discovered TOML) <- environment <- explicit overrides.

        `discover=False` turns off the walk up the directory tree. A caller
        that means "exactly these settings" gets exactly these settings,
        rather than silently inheriting a config file from some ancestor
        directory it never looked in.
        """
        data: dict = {}
        # OFM_CONFIG lets a workspace point at a config inside a project
        # without keeping a copy of it at the workspace root. Like the walk
        # up the tree it is *ambient* configuration, so discover=False turns
        # it off too: a caller that states the whole target must not pick up
        # a file it never named.
        env_path = os.environ.get(_ENV_PREFIX + "CONFIG") if discover else None
        toml_path = (Path(path) if path
                     else Path(env_path) if env_path
                     else (cls.discover() if discover else None))
        if toml_path is not None:
            data.update(cls._from_toml(toml_path))
        data.update(cls._from_env())
        data.update({k: v for k, v in overrides.items() if v not in (None, "")})

        required = ("infra", "project", "fuzzer") if require_fuzzer else ("infra",)
        missing = [f for f in required if not data.get(f)]
        if missing:
            raise OfmError(
                "target is underspecified: missing " + ", ".join(missing)
                + f". Set them in {CONFIG_NAMES[0]}, in {_ENV_PREFIX}* "
                "environment variables, or as flags."
            )
        known = {k: v for k, v in data.items() if k in _FIELDS}
        # Discovery commands run before a harness has been chosen.
        known.setdefault("project", "")
        known.setdefault("fuzzer", "")
        known["infra"] = Path(known["infra"]).expanduser().resolve()
        target = cls(**known)
        target.validate()
        return target

    @staticmethod
    def discover(start: Path | None = None) -> Path | None:
        """Nearest config file, walking up from `start` (default: cwd)."""
        here = (start or Path.cwd()).resolve()
        for directory in (here, *here.parents):
            for name in CONFIG_NAMES:
                candidate = directory / name
                if candidate.is_file():
                    return candidate
        return None

    @staticmethod
    def _from_toml(path: Path) -> dict:
        if not path.is_file():
            raise OfmError(f"config file not found: {path}")
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
        section = raw.get("target", raw)
        data = {k: v for k, v in section.items() if k in _FIELDS}
        if data.get("infra"):
            # Relative paths in a config file mean "relative to the file",
            # not to whatever directory the command happened to run from.
            data["infra"] = str((path.parent / str(data["infra"])).resolve())
        return data

    @staticmethod
    def _from_env() -> dict:
        out = {}
        for field in _FIELDS:
            value = os.environ.get(_ENV_PREFIX + field.upper())
            if value:
                out[field] = value
        return out

    def validate(self) -> None:
        if not (self.infra / "infra" / "helper.py").is_file():
            raise OfmError(
                f"{self.infra} does not look like an oss-fuzz checkout "
                "(no infra/helper.py)"
            )

    # ---------------------------------------------------------------- #
    # derived paths
    # ---------------------------------------------------------------- #

    @property
    def build_root(self) -> Path:
        return self.infra / "build"

    @property
    def out_dir(self) -> Path:
        """Where helper.py puts the most recent build (AFL/ASan, normally)."""
        return self.build_root / "out" / self.project

    @property
    def coverage_dir(self) -> Path:
        """The stashed clang coverage build.

        Both builds land in the same /out mount, so the second overwrites the
        first. The coverage build is therefore copied aside the moment it is
        made, and every measurement runs against this copy.
        """
        return self.build_root / f"out_{self.project}_coverage"

    @property
    def coverage_binary(self) -> Path:
        return self.coverage_dir / self.fuzzer

    @property
    def campaign_dir(self) -> Path:
        return self.out_dir / f"{self.fuzzer}_{self.engine}_{self.sanitizer}_out"

    def queue_dir(self, instance: str = "default") -> Path:
        """AFL's queue for one instance ('default' for helper.py, '-M' name otherwise)."""
        return self.campaign_dir / instance / "queue"

    def fuzzer_stats(self, instance: str = "default") -> Path:
        return self.campaign_dir / instance / "fuzzer_stats"

    def has_afl_build(self) -> bool:
        return (self.out_dir / "afl-fuzz").is_file() and (self.out_dir / self.fuzzer).is_file()

    def has_coverage_build(self) -> bool:
        return self.coverage_binary.is_file()

    def builder_tag(self) -> str | None:
        """The base-builder tag this project's Dockerfile builds FROM.

        None when it uses the default. Read from the checkout rather than
        guessed, because it is the project that decides.
        """
        dockerfile = self.infra / "projects" / self.project / "Dockerfile"
        try:
            text = dockerfile.read_text()
        except OSError:
            return None
        for line in text.splitlines():
            line = line.strip()
            if not line.upper().startswith("FROM "):
                continue
            image = line.split()[1]
            if "base-builder" in image and ":" in image:
                tag = image.rsplit(":", 1)[1]
                return None if tag == "latest" else tag
        return None

    def image_or_base_runner(self) -> str:
        """Image to run this target's own binaries in.

        base-runner carries the AFL tools the build copied into /out plus a
        loader -- but only when its Ubuntu release matches the one the
        project was BUILT on. A project whose Dockerfile says
        `base-builder:ubuntu-24-04` links against glibc 2.39, and none of
        its binaries will start in the 20.04 runner.

        Neither failure names the cause, which is why this is worth doing
        properly. afl-cmin reads an empty map size from a target that never
        started and dies on `int(b'')`; the coverage replay reports
        "GLIBC_2.38 not found" and then "no .profdata" as though the corpus
        were at fault. Both look like a broken corpus, not a wrong image.
        """
        from ..utils.docker import BASE_RUNNER

        tag = self.builder_tag()
        return f"{BASE_RUNNER}:{tag}" if tag else BASE_RUNNER

    def as_dict(self) -> dict:
        data = asdict(self)
        data["infra"] = str(self.infra)
        return data
