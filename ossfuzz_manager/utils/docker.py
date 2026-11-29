"""The single place this package talks to docker.

Before the port there were four hand-rolled `docker run` invocations across
the scripts, each with its own copy of the base-runner image name, its own
mount spelling and its own idea of what to do with a non-zero exit. They
drifted, and the drift was invisible until a campaign had already burned an
hour. One invoker, one image constant, one error type.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .log import OfmError, log

BASE_RUNNER = "gcr.io/oss-fuzz-base/base-runner"
BASE_BUILDER = "gcr.io/oss-fuzz-base/base-builder"


@dataclass(frozen=True)
class Mount:
    """A host path bound into the container."""

    host: Path
    dest: str
    ro: bool = False

    def as_arg(self) -> str:
        suffix = ":ro" if self.ro else ""
        return f"{Path(self.host).resolve()}:{self.dest}{suffix}"


def run(
    image: str,
    argv: list[str],
    *,
    mounts: tuple[Mount, ...] | list[Mount] = (),
    env: dict[str, str] | None = None,
    name: str | None = None,
    tty: bool = False,
    timeout: int | None = None,
    capture: bool = True,
    check: bool = True,
) -> subprocess.CompletedProcess:
    """`docker run --rm` with the arguments assembled in one known order."""
    cmd: list[str] = ["docker", "run", "--rm"]
    if name:
        cmd += ["--name", name]
    if tty:
        cmd.append("-t")
    for key, value in (env or {}).items():
        cmd += ["-e", f"{key}={value}"]
    for mount in mounts:
        cmd += ["-v", mount.as_arg()]
    cmd.append(image)
    cmd += argv

    proc = subprocess.run(
        cmd,
        capture_output=capture,
        text=True if capture else None,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        tail = ""
        if capture:
            tail = ((proc.stdout or "")[-400:] + (proc.stderr or "")[-400:]).strip()
        raise OfmError(
            f"docker run {image} {' '.join(argv[:3])}... failed "
            f"(rc={proc.returncode}){': ' + tail if tail else ''}"
        )
    return proc


def chown_to_host(host_dir: Path, *, timeout: int = 120) -> None:
    """Give root-owned container output back to the host user.

    AFL and the coverage replay both write as root into bind mounts. Without
    this the next step cannot even list the queue, which shows up as a
    confusing "0 inputs" rather than a permission error.
    """
    host_dir = Path(host_dir)
    if not host_dir.is_dir():
        return
    run(
        BASE_RUNNER,
        ["chown", "-R", f"{os.getuid()}:{os.getgid()}", "/fix"],
        mounts=[Mount(host_dir, "/fix")],
        timeout=timeout,
        check=False,
    )


def helper(infra: Path, *args: str, timeout: int | None = None) -> None:
    """Call the oss-fuzz checkout's own infra/helper.py.

    Builds go through helper.py rather than a hand-written docker command so
    that the image names, build args and mount layout stay whatever the
    upstream checkout says they are. oss-fuzz sources are never patched.
    """
    import sys

    infra = Path(infra).resolve()
    if not (infra / "infra" / "helper.py").is_file():
        raise OfmError(f"no infra/helper.py under {infra}")
    log("helper: " + " ".join(args))
    proc = subprocess.run(
        [sys.executable, "infra/helper.py", *args],
        cwd=infra,
        input=b"y\n",
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise OfmError(f"helper {' '.join(args)} failed (rc={proc.returncode})")
