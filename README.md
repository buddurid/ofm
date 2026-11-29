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

One file per target, `ofm.toml`:

```toml
[target]
infra        = "../libxml2/oss-fuzz-infra"   # path to the oss-fuzz checkout
project      = "libxml2"
fuzzer       = "xml"
engine       = "afl"
sanitizer    = "address"
architecture = "x86_64"
language     = "c"
```

Every setting can be overridden by an `OFM_*` environment variable or a
command-line flag. Nothing else in the package names a project or a fuzzer.

## Use it

```bash
ofm build                     # coverage build (stashed) + AFL/ASan build
ofm corpus pull --gcloud gs://...      # seeds
ofm run --seconds 3600 --tick 900      # campaign, coverage snapshot every 15 min

ofm query --totals                     # 19.49% lines, 22.73% functions, ...
ofm query --function xmlParseStartTag2 # 97.1%, dark ranges 8975-8979, ...
ofm query --dark --top 20              # biggest never-executed reachable functions

ofm compare runs/A runs/B              # what one run reached and the other didn't
ofm timeline runs/A --watch            # live per-tick progress
```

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
