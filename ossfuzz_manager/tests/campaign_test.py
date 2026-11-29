"""Campaign lifecycle: starting once, and knowing when it has stopped.

No docker here — the Campaign is driven with its process handle and its
container check stubbed, because what went wrong was the bookkeeping around
them, not the fuzzing.
"""

from __future__ import annotations

from pathlib import Path

from ..campaign.afl import Campaign
from ..config import Target


class _FakeProc:
    def __init__(self, alive: bool = True):
        self._alive = alive
        self.killed = False
        self.waited = False

    def poll(self):
        return None if self._alive else 0

    def wait(self, timeout=None):
        self.waited = True
        self._alive = False
        return 0

    def kill(self):
        self.killed = True
        self._alive = False


def _campaign(tmp: Path, infra: Path) -> Campaign:
    target = Target.load(discover=False, infra=str(infra), project="demo",
                         fuzzer="demo_fuzzer")
    seed = tmp / "in"
    seed.mkdir(exist_ok=True)
    (seed / "seed").write_bytes(b"x")
    return Campaign(target=target, campaign_out=tmp / "out", seed_dir=seed,
                    inject_dir=tmp / "inject", container_name="ofm_test",
                    seconds=3600)


def main(tmp: Path, infra: Path) -> None:
    campaign = _campaign(tmp, infra)

    # Starting twice must not launch a second container. It used to: the
    # second docker run was refused for reusing --name, its dead Popen
    # replaced the live one, and the campaign reported itself finished
    # fourteen minutes into an hour while the real container fuzzed on.
    started = []
    campaign.process = _FakeProc(alive=True)
    campaign.started_at = 1.0
    before = campaign.process
    campaign.start(warmup=0)
    assert campaign.process is before, "start() relaunched a running campaign"
    with campaign as entered:
        assert entered.process is before, "__enter__ relaunched it"
    print("  start is idempotent OK")

    # `finished` asks the container, not the handle.
    calls = []
    campaign.running = lambda: calls.append("checked") or False   # type: ignore
    campaign.process = _FakeProc(alive=True)
    assert not campaign.finished, "a live handle means running"
    campaign.process = _FakeProc(alive=False)
    assert campaign.finished, "dead handle + dead container means finished"
    campaign.running = lambda: True                               # type: ignore
    assert not campaign.finished, (
        "a dead handle with the container still up is NOT finished")
    print("  finished follows the container OK")

    # stop() kills the container even when our handle is already dead,
    # which is exactly the case that orphaned an hour-long run.
    killed = []
    campaign.running = lambda: True                               # type: ignore
    campaign.process = _FakeProc(alive=False)
    import subprocess as sp

    real_run = sp.run
    sp.run = lambda argv, **kw: killed.append(argv) or real_run(["true"])  # type: ignore
    try:
        campaign.stop()
    finally:
        sp.run = real_run
    assert any("kill" in argv for argv in killed), killed
    print("  stop kills an orphaned container OK")

    print("\nCAMPAIGN TEST PASSED")


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        fake_infra = root / "oss-fuzz"
        (fake_infra / "infra").mkdir(parents=True)
        (fake_infra / "infra" / "helper.py").write_text("#\n")
        main(root, fake_infra)
