"""Discovering projects and harnesses, and naming public corpora."""

from __future__ import annotations

import os
from pathlib import Path

from ..build.builder import _verify_built
from ..build.projects import (FUZZ_TARGET_MAGIC, Harness, _from_build_script,
                              built_targets, list_fuzzers, list_projects,
                              project_exists)
from ..build.provision import choose_fuzzer, default_corpus_dir, write_config
from ..build.sources import resolve
from ..config import Target
from ..corpus.inspect import cmin_argv
from ..corpus.ossfuzz import candidate_names
from ..utils import OfmError


def _checkout(root: Path) -> Path:
    """A miniature oss-fuzz checkout with two projects, one of them built."""
    infra = root / "oss-fuzz"
    (infra / "infra").mkdir(parents=True)
    (infra / "infra" / "helper.py").write_text("# stand-in\n")
    for name in ("demo", "other"):
        (infra / "projects" / name).mkdir(parents=True)
    (infra / "projects" / "demo" / "build.sh").write_text(
        "#!/bin/bash\n"
        "$CC $CFLAGS parse.c -o $OUT/parse_fuzzer $LIB_FUZZING_ENGINE\n"
        "cp seeds.zip $OUT/parse_fuzzer_seed_corpus.zip\n"
        "for b in $OUT/$name; do echo skip; done\n"
    )

    out = infra / "build" / "out" / "demo"
    out.mkdir(parents=True)
    # A real target: executable, carries the libFuzzer entry point.
    target = out / "parse_fuzzer"
    target.write_bytes(b"\x7fELF" + b"\x00" * 64 + FUZZ_TARGET_MAGIC + b"\x00" * 16)
    target.chmod(0o755)
    (out / "parse_fuzzer.dict").write_text("kw=\"a\"\n")
    # Things that live beside it and are not targets.
    lib = out / "libthing.so"
    lib.write_bytes(b"\x7fELF" + FUZZ_TARGET_MAGIC)
    lib.chmod(0o755)
    tool = out / "afl-fuzz"
    tool.write_bytes(b"\x7fELF" + FUZZ_TARGET_MAGIC)
    tool.chmod(0o755)
    helper = out / "helper"           # executable, but not a fuzz target
    helper.write_bytes(b"\x7fELF" + b"\x00" * 32)
    helper.chmod(0o755)
    return infra


def main(tmp: Path) -> None:
    infra = _checkout(tmp)
    target = Target.load(discover=False, infra=str(infra),
                         project="demo", fuzzer="parse_fuzzer")

    assert list_projects(infra) == ["demo", "other"]
    assert list_projects(infra, "oth") == ["other"]
    assert project_exists(infra, "demo") and not project_exists(infra, "nope")
    print("  project listing OK")

    harnesses = list_fuzzers(target)
    assert [h.name for h in harnesses] == ["parse_fuzzer"], harnesses
    assert harnesses[0].built and harnesses[0].dictionary
    print("  harness detection OK (shared libs and afl tools excluded)")

    # An unbuilt project falls back to the build script, as a labelled guess.
    guessed = _from_build_script(infra, "demo")
    assert "parse_fuzzer" in guessed, guessed
    assert not any(g.startswith("$") for g in guessed), guessed
    unbuilt = Target.load(discover=False, infra=str(infra),
                          project="other", fuzzer="x")
    assert list_fuzzers(unbuilt) == [], "no build.sh means no guess"
    print("  build-script fallback OK")

    # Choosing a harness
    assert choose_fuzzer(target, harnesses) == "parse_fuzzer"
    blank = Target.load(discover=False, require_fuzzer=False,
                        infra=str(infra), project="demo")
    assert choose_fuzzer(blank, harnesses) == "parse_fuzzer"   # only one
    many = harnesses + [Harness(name="other_fuzzer", built=True)]
    try:
        choose_fuzzer(blank, many)
    except OfmError as exc:
        assert "Pass --fuzzer" in str(exc), exc
    else:
        raise AssertionError("an ambiguous choice should be handed back")
    try:
        choose_fuzzer(Target.load(discover=False, infra=str(infra),
                                  project="demo", fuzzer="ghost"), harnesses)
    except OfmError as exc:
        assert "no harness named" in str(exc), exc
    else:
        raise AssertionError("an unknown harness should be refused")
    print("  harness choice OK")

    # Verification before a harness is chosen. `ofm setup` must build first
    # in order to discover harnesses, so the fuzzer is still empty here; a
    # check for one named binary compared against "" and reported a build
    # that had produced two working targets as a failure.
    _verify_built(blank, "coverage")
    assert [h.name for h in built_targets(blank)] == ["parse_fuzzer"]
    try:
        _verify_built(Target.load(discover=False, infra=str(infra),
                                  project="demo", fuzzer="ghost"), "coverage")
    except OfmError as exc:
        assert "It built: parse_fuzzer" in str(exc), exc
    else:
        raise AssertionError("a missing named target should be refused")
    empty = Target.load(discover=False, require_fuzzer=False,
                        infra=str(infra), project="other")
    try:
        _verify_built(empty, "coverage")
    except OfmError as exc:
        assert "produced no fuzz targets" in str(exc), exc
    else:
        raise AssertionError("a build with no targets should be refused")
    print("  build verification OK (fuzzer known or not)")

    # ClusterFuzz spells some targets with the project as a prefix.
    assert candidate_names("libxml2", "xml") == ["libxml2_xml", "xml"]
    assert candidate_names("libpng", "libpng_read_fuzzer") == ["libpng_read_fuzzer"]
    print("  corpus name candidates OK")

    assert default_corpus_dir(target) == Path("corpus/demo_parse_fuzzer")

    nested = tmp / "cfg"
    nested.mkdir()
    written = write_config(target, nested / "ofm.toml")
    text = written.read_text()
    # The checkout is not below the config dir, so the path is absolute
    # rather than a chain of `..` that merely happens to resolve.
    assert f'infra        = "{infra}"' in text, text
    assert 'fuzzer       = "parse_fuzzer"' in text
    reloaded = Target.load(written)
    assert reloaded.project == "demo" and reloaded.fuzzer == "parse_fuzzer"
    print("  config round-trip OK")

    # How a target is fed is ofm's knowledge, not a caller's guess. Every
    # OSS-Fuzz target is a libFuzzer-style harness and takes its input as a
    # file path in argv; a command assembled without "@@" silently pipes to
    # a stdin nobody reads, and every tool downstream then measures nothing.
    resolved = resolve(target)
    assert resolved.campaign_cmd.split()[-1] == "@@", resolved.campaign_cmd
    assert resolved.campaign_cmd.startswith(str(resolved.campaign_binary))
    script = cmin_argv(target)[-1]
    assert f"/out/{target.fuzzer} @@" in script, script
    print("  target command carries the @@ placeholder OK")

    print("\nPROJECTS TEST PASSED")


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        main(Path(td))
