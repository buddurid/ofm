# oss-fuzz-manager

Build, run, measure and compare OSS-Fuzz targets from one command line.

It wraps a local [oss-fuzz](https://github.com/google/oss-fuzz) checkout
without patching it: builds go through the checkout's own `infra/helper.py`,
replays go through the `base-runner` image. What it adds is everything around
that — a single coverage format, per-function queries, run-to-run comparison,
and a campaign loop an external agent can inject inputs into.

## Install

```bash
git clone <this repo> && cd oss-fuzz-manager
pip install -e .
```

Needs Python 3.11+, docker, and a local oss-fuzz checkout.

## Configure a target

`ofm.toml` lives in this project, next to the code that reads it. Copy
`ofm.example.toml` and edit; paths inside are relative to the file:

```toml
[target]
infra        = "../oss-fuzz"   # a local oss-fuzz checkout
project      = "myproject"
fuzzer       = "myfuzzer"
engine       = "afl"
sanitizer    = "address"
```

Commands take `--config`, read `OFM_CONFIG`, or find the nearest `ofm.toml`
by walking up from the working directory — so a shell anywhere can
`export OFM_CONFIG=/path/to/oss-fuzz-manager/ofm.toml` once. Any setting can
also be overridden by an `OFM_*` variable or a flag, and
`Target.load(discover=False)` turns the walk off entirely.

## Use it

Start from a project name and let it do the rest:

```bash
ofm projects --search png          # what this checkout can build
ofm setup libpng                   # build both binaries, fetch the public corpus
ofm fuzzers                        # the harnesses it found
```

`ofm setup` builds the coverage binary, stashes it, builds the campaign
binary, lists the project's harnesses, and downloads that target's public
OSS-Fuzz corpus over plain HTTPS — no gcloud login. A project with several
harnesses asks you to pick one with `--fuzzer`; `--write-config` leaves an
`ofm.toml` behind.

Then the rest:

```bash
ofm build --status                 # what is on disk, built when
ofm corpus stats corpus/libpng_libpng_read_fuzzer
ofm corpus min  corpus/... --out corpus/min

ofm run --run-dir runs/a --seconds 3600 --tick 900 --foreign corpus/...
ofm status --campaign-out runs/a/afl_out

ofm coverage --corpus runs/a/afl_out/main/queue --report-dir runs/a/cov
ofm digest runs/a/cov
ofm timeline runs/a/tick_report
```

`ofm run` fuzzes and snapshots; it does not decide when anything else
should happen. Orchestration — interleaving a campaign with some other tool
that generates inputs — belongs to whatever is doing the orchestrating, and
it drives this package as a library:

```python
from ossfuzz_manager import Target
from ossfuzz_manager.campaign import Campaign, Injector
from ossfuzz_manager.coverage import Timeline, measure

with Campaign(target=Target.load(), ...).start() as campaign:
    digest = measure(target, campaign.queue_dir(), tick_dir)
    ...                                  # decide something
    Injector(inject_dir).inject_bytes(my_input)   # AFL imports it mid-run
```

Asking a digest questions:Asking a digest questions:

```bash
ofm query --digest runs/a/tick_003 --totals
ofm query --digest runs/a/tick_003 --function xmlParseStartTag2
ofm query --digest runs/a/tick_003 --dark --top 20
ofm query --digest runs/a/tick_003 --vs runs/b/tick_003 \
          --function xmlParseStartTag2
```

```
xmlParseStartTag2
                                   A           B     delta
  lines covered                   594         565       +29
  pct                           97.1%       92.3%     +4.8 pp
  dark only in B: 8908-8914, 8918-8922, 8950-8956, 8958-8962, 8966-8970
```

Comparing two whole runs:

```bash
ofm compare runs/a/tick_003 runs/b/tick_003 --label-a agent --label-b control
ofm compare runs/a/tick_003 runs/b/tick_003 --html out.html
```

Injecting into a live campaign is what `-F` is for; the `Injector` in
`campaign/` writes there and `ofm status --inject-dir` reports which inputs
AFL actually took.

## Why two builds

A campaign binary and a measurement binary are compiled differently and
cannot be the same file:

| | campaign | coverage |
|---|---|---|
| compiler | `afl-clang-fast` | plain `clang` |
| sanitizer | ASan | none |
| instrumentation | AFL edge bitmap | `-fprofile-instr-generate -fcoverage-mapping` |

Both land in the same `/out` mount, so the coverage build is made first and
copied aside to `build/out_<project>_coverage/`. Every number this tool
reports comes from that copy.

## Tests

```bash
python -m ossfuzz_manager.tests
```

Includes a characterization suite that replays real llvm-cov artifacts and
asserts the digest is reproduced byte for byte.

## For AI agents

Read [AGENTS.md](AGENTS.md) before changing anything — it carries the
invariants and the failure modes that are not visible from the code.
