"""The generator contract: how a campaign hands work to an outside tool."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from ..campaign.generator import Generator
from ..utils import OfmError


def main(tmp: Path) -> None:
    run_dir = tmp / "run"
    run_dir.mkdir()
    (tmp / "gen.env").write_text(
        "FROM_FILE=file_value       # trailing comment must not survive\n"
        "OVERRIDDEN=from_file\n"
    )

    # A generator that records its environment and writes a report.
    script = tmp / "fake_generator.py"
    script.write_text(
        "import json, os, sys\n"
        "out = os.environ['OUT_DIR']\n"
        "open(os.path.join(out, 'input.bin'), 'wb').write(b'hello')\n"
        "json.dump({'accepted': 1, 'summary': 'made one input',\n"
        "           'saw': {k: os.environ.get(k, '') for k in\n"
        "                   ('DIGEST', 'OUT_DIR', 'FROM_FILE', 'OVERRIDDEN',\n"
        "                    'OFM_CYCLE', 'OFM_QUEUE_DIR')}},\n"
        "          open(sys.argv[1], 'w'))\n"
    )
    out_dir = run_dir / "accepted"
    out_dir.mkdir()
    report = run_dir / "cycle_report.json"

    gen = Generator(
        command=[sys.executable, str(script), str(report)],
        env={"DIGEST": "{digest_dir}", "OUT_DIR": "{output_dir}",
             "OVERRIDDEN": "cycle_{cycle}"},
        env_file=tmp / "gen.env",
        cap_sec=60,
    )
    context = {"run_dir": run_dir, "digest_dir": tmp / "tick_003",
               "corpus_dir": tmp / "corpus", "output_dir": out_dir,
               "queue_dir": tmp / "queue", "cycle": 2}
    result = gen.run(2, run_dir, context)

    assert result.returncode == 0, result.returncode
    assert result.accepted == 1 and not result.timed_out
    saw = result.report["saw"]
    assert saw["DIGEST"].endswith("tick_003"), saw["DIGEST"]
    assert saw["OUT_DIR"] == str(out_dir)
    # The env file is read, and its inline comment is not part of the value.
    assert saw["FROM_FILE"] == "file_value", repr(saw["FROM_FILE"])
    # Values computed for this cycle outrank the file's copy of the name.
    assert saw["OVERRIDDEN"] == "cycle_2", saw["OVERRIDDEN"]
    # Generic names are always present, whether or not the config uses them.
    assert saw["OFM_CYCLE"] == "2" and saw["OFM_QUEUE_DIR"].endswith("queue")
    assert (out_dir / "input.bin").read_bytes() == b"hello"
    print("  env substitution, dotenv precedence and report OK")

    # A stale report must not be read as a fresh cycle's result.
    report.write_text(json.dumps({"accepted": 999}))
    crash = Generator(command=[sys.executable, "-c", "raise SystemExit(3)"],
                      cap_sec=60)
    failed = crash.run(3, run_dir, context)
    assert failed.returncode == 3 and failed.report == {}, failed.report
    print("  stale report discarded OK")

    slow = Generator(command=[sys.executable, "-c",
                              "import time; time.sleep(30)"], cap_sec=1)
    capped = slow.run(4, run_dir, context)
    assert capped.timed_out and capped.returncode == -9
    assert "capped at 1s" in capped.log_path.read_text()
    print("  cap enforced OK")

    bad = Generator(command=["true"], env={"X": "{nope}"})
    try:
        bad.build_env(context)
    except OfmError as exc:
        assert "unknown placeholder" in str(exc), exc
    else:
        raise AssertionError("an unknown placeholder should be refused")
    print("  unknown placeholder refused OK")

    (tmp / "ofm.toml").write_text(
        '[target]\ninfra = "x"\nproject = "p"\nfuzzer = "f"\n'
        '[generator]\ncommand = ["echo", "hi"]\ncwd = "."\ncap_sec = 42\n'
    )
    loaded = Generator.from_toml(tmp / "ofm.toml")
    assert loaded is not None and loaded.cap_sec == 42
    assert loaded.cwd == tmp.resolve()
    (tmp / "no_gen.toml").write_text('[target]\ninfra = "x"\n')
    assert Generator.from_toml(tmp / "no_gen.toml") is None
    print("  toml [generator] section OK")

    print("\nGENERATOR TEST PASSED")


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        main(Path(td))
