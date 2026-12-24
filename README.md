# oss-fuzz-manager

Build, run, measure and compare OSS-Fuzz targets from one command line.

It wraps a local [oss-fuzz](https://github.com/google/oss-fuzz) checkout
without patching it: builds go through the checkout's own `infra/helper.py`,
replays through the `base-runner` image. What it adds is everything around
that — one coverage format, per-function queries, run-to-run comparison, and a
campaign loop an external tool can inject inputs into.

It is a **library first and a CLI second**. Every command is a thin shell over
a function that returns data, so anything you can do here you can do from
Python without scraping a terminal.

## Install

```bash
git clone <this repo> && cd oss-fuzz-manager
pip install -e .
```

Python 3.11+, docker, and a local oss-fuzz checkout.

## Configure a target

`ofm.toml` lives next to the code that reads it. Copy `ofm.example.toml`;
paths inside are relative to the file.

```toml
[target]
infra     = "../oss-fuzz"   # a local oss-fuzz checkout
project   = "libxml2"
fuzzer    = "xml"
engine    = "afl"
sanitizer = "address"
```

Every command takes `--config`, reads `$OFM_CONFIG`, or finds the nearest
`ofm.toml` by walking **up** from the working directory. A shell anywhere can
`export OFM_CONFIG=/abs/path/to/ofm.toml` once. Any setting is overridable by
an `OFM_*` variable or a flag, and `Target.load(discover=False)` turns the
walk off entirely.

The walk direction is the usual first stumble: if `ofm.toml` is *below* your
working directory, discovery will not find it and the command fails with
`target is underspecified`.

## Getting started

```bash
ofm projects --search xml       # what this checkout can build
ofm setup libxml2 --fuzzer xml  # both builds + the public corpus
ofm fuzzers                     # the harnesses it found
```

`ofm setup` does the most work in one step: builds the coverage binary,
stashes it, builds the campaign binary, lists the project's harnesses, and
downloads that target's public OSS-Fuzz corpus over plain HTTPS — no gcloud
login. A project with several harnesses asks you to pick one with `--fuzzer`;
`--write-config` leaves an `ofm.toml` behind.

---

## Commands

### Discovery

```bash
ofm projects [--search STR] [--limit N]     # projects in the checkout
ofm fuzzers [--project P]                   # harnesses in a project
ofm target [--digest DIR] [--json]          # resolved paths, symbols, campaign_cmd
```

`ofm target` is the one to run when something is wrong: it prints exactly
which binary, corpus and build directory the current config resolves to.

### Building

```bash
ofm setup [PROJECT] [--fuzzer F] [--corpus-dir D]
          [--skip-build] [--skip-corpus] [--force-build] [--write-config PATH]

ofm build [--only coverage|campaign] [--force] [--status]
```

`ofm build --status` reports what is on disk and when it was built, without
building anything.

### Corpora

```bash
ofm corpus pull --out DIR [--ossfuzz] [--url URL] [--gcloud GS_PATH]
                [--from PATH] [--keep-crashes] [--max-size BYTES]
ofm corpus stats DIR
ofm corpus min DIR --out DIR
```

`pull` flattens AFL sync layouts, drops `fuzzer_stats` and crash/hang junk,
and dedupes by content hash. `--ossfuzz` resolves the configured target and
fetches its public corpus; `--from` takes a local directory, zip, or finished
AFL session.

`min` is `afl-cmin` in a container. It refuses to return when a non-empty
corpus reduces to zero inputs — that outcome is always a configuration error,
never a result.

### Running

```bash
ofm run --run-dir DIR [--seconds N] [--tick N] [--campaign-out DIR]
        [--seeds DIR] [--foreign DIR] [--container-name NAME]

ofm status [--campaign-out DIR] [--inject-dir DIR]
```

`--tick N` snapshots coverage every N seconds into the run's timeline.
`--foreign` adds an AFL `-F` directory; `ofm status --inject-dir` then reports
which of the inputs offered there AFL actually took, matched by content hash
rather than filename (AFL renames what it imports, and the new name is what
says `+cov`).

### Measuring

```bash
ofm coverage --report-dir DIR [--corpus DIR]   # replay through the coverage build
ofm digest REPORT_DIR                          # (re)build digest.json
ofm tick --corpus DIR --out-dir DIR [--label L] [--title T]
ofm timeline DIR [--html] [--title T]
```

`coverage` defaults to the campaign queue. `tick` is `coverage` plus an append
to a timeline, which is what a long campaign wants.

### Asking questions

```bash
ofm query --digest DIR [--totals] [--dark] [--partial] [--top N] [--json]
          [--function NAME] [--line file.c:1234] [--vs OTHER_DIGEST]

ofm compare A B [--label-a L] [--label-b L] [--functions-only]
                [--limit N] [--html OUT]
```

```bash
ofm query --digest runs/a/tick_003 --function xmlParseStartTag2 \
          --vs runs/b/tick_003
```

```
xmlParseStartTag2
                                   A           B     delta
  lines covered                   594         565       +29
  pct                           97.1%       92.3%     +4.8 pp
  dark only in B: 8908-8914, 8918-8922, 8950-8956, 8958-8962, 8966-8970
```

---

## As a library

Orchestration — interleaving a campaign with some other input generator —
belongs to whatever is doing the orchestrating, and drives this package
directly:

```python
from ossfuzz_manager import Target
from ossfuzz_manager.campaign import Campaign, Injector
from ossfuzz_manager.coverage import Timeline, measure

with Campaign(target=Target.load(), ...).start() as campaign:
    digest = measure(target, campaign.queue_dir(), tick_dir)
    ...                                           # decide something
    Injector(inject_dir).inject_bytes(my_input)   # AFL imports it mid-run
```

**This package does not orchestrate, and never names a generator.**
`campaign/afl.py` runs AFL with `-F` directories and `campaign/inject.py`
offers inputs into one; who produces those inputs is none of its business. The
moment that changes, a plain `ofm run` acquires the dependencies of somebody's
LLM agent. [agent](../agent) is one such orchestrator, and it answers
campaign-level questions ("how many cycles, what was accepted") on its own
side for exactly this reason.

## Layout

```
utils/      log, docker             the ONE docker invoker        layer 0
config/     target.py               Target + derived paths        layer 1
coverage/   digest.py   the one digest writer + typed reader      layer 2
            replay.py   corpus -> profraw -> export -> digest
            timeline.py per-tick snapshots, growth, latest digest
            query.py    function/line/dark lookups and diffs
build/      builder.py  the two builds, the stash, status         layer 3
corpus/     pull.py     fetch, normalize, dedup                   layer 3
            inspect.py  stats, afl-cmin
report/     html.py     progress and comparison reports           layer 3
campaign/   afl.py      afl-fuzz with -F, fuzzer_stats            layer 4
            inject.py   offer inputs mid-run, verify what landed
cli/        main.py     argparse over the library                 layer 6
```

A package imports its own layer or below, never above;
`tests/layering_test.py` enforces it.

It is **target-agnostic by rule**. No project name, fuzzer name or source path
appears anywhere outside a `Target`. If you are writing `libxml2` into a
module, it belongs in `ofm.toml` instead.

## Why two builds

The campaign binary and the measurement binary are compiled differently and
cannot be the same file:

| | campaign | coverage |
|---|---|---|
| compiler | `afl-clang-fast` | plain `clang` |
| sanitizer | ASan | none |
| instrumentation | AFL edge bitmap | `-fprofile-instr-generate -fcoverage-mapping` |

Both land in the same `/out` mount during a build, so the coverage build is
made first and copied aside to `build/out_<project>_coverage/`. Every number
this tool reports comes from that copy. Never measure with the AFL build;
never fuzz with the coverage build.

## Tests

```bash
python -m ossfuzz_manager.tests
python -m ossfuzz_manager.tests.digest_test
```

`tests/golden/digest_golden.json` pins the digest output of twelve real
campaign artifacts by sha256. Those artifacts live outside the repo; the cases
skip when absent. If a change makes them fail, the change is wrong until
proven otherwise.

## For AI agents

Read [AGENTS.md](AGENTS.md) before changing anything — it carries the
invariants and the failure modes that are not visible from the code.
