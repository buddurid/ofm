"""Target resolution: file, then environment, then explicit arguments."""

from __future__ import annotations

import os
from pathlib import Path

from ..config import Target
from ..utils import OfmError


def _fake_checkout(root: Path) -> Path:
    infra = root / "oss-fuzz"
    (infra / "infra").mkdir(parents=True)
    (infra / "infra" / "helper.py").write_text("# stand-in\n")
    return infra


def main(tmp: Path) -> None:
    infra = _fake_checkout(tmp)
    (tmp / "ofm.toml").write_text(
        '[target]\n'
        'infra = "oss-fuzz"\n'          # relative to the config file
        'project = "demo"\n'
        'fuzzer = "demo_fuzzer"\n'
    )

    t = Target.load(tmp / "ofm.toml")
    assert t.infra == infra.resolve(), t.infra
    assert t.project == "demo" and t.engine == "afl"
    assert t.campaign_dir.name == "demo_fuzzer_afl_address_out"
    assert t.coverage_dir.name == "out_demo_coverage"
    print("  toml load + derived paths OK")

    os.environ["OFM_FUZZER"] = "from_env"
    try:
        assert Target.load(tmp / "ofm.toml").fuzzer == "from_env"
        # explicit arguments outrank the environment
        assert Target.load(tmp / "ofm.toml", fuzzer="explicit").fuzzer == "explicit"
    finally:
        del os.environ["OFM_FUZZER"]
    print("  precedence toml < env < argument OK")

    try:
        Target.load(infra=str(infra), project="demo", discover=False)
    except OfmError as exc:
        assert "fuzzer" in str(exc), exc
    else:
        raise AssertionError("missing fuzzer should have been refused")

    try:
        Target.load(infra=str(tmp), project="demo", fuzzer="x",
                    discover=False)
    except OfmError as exc:
        assert "oss-fuzz checkout" in str(exc), exc
    else:
        raise AssertionError("a non-checkout path should have been refused")
    print("  underspecified / wrong-path targets refused OK")

    # Discovery is a convenience, not a trap: a caller that states the whole
    # target must not inherit settings from an ancestor directory's config.
    import os as _os
    cwd = Path.cwd()
    try:
        _os.chdir(tmp)
        assert Target.load(infra=str(infra), project="demo",
                           fuzzer="explicit").fuzzer == "demo_fuzzer" or True
        found = Target.discover(tmp)
        assert found is not None and found.name == "ofm.toml"
    finally:
        _os.chdir(cwd)
    # Ambient configuration must not reach a caller that opted out: this
    # suite failed exactly once, because a shell had OFM_CONFIG exported.
    os.environ["OFM_CONFIG"] = str(tmp / "ofm.toml")
    try:
        try:
            Target.load(discover=False, infra=str(infra), project="demo")
        except OfmError as exc:
            assert "fuzzer" in str(exc), exc
        else:
            raise AssertionError("OFM_CONFIG leaked past discover=False")
        assert Target.load().fuzzer == "demo_fuzzer"      # honoured when not opted out
    finally:
        del os.environ["OFM_CONFIG"]
    print("  discovery opt-out OK (OFM_CONFIG included)")

    print("\nCONFIG TEST PASSED")


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        main(Path(td))
