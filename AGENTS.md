# Working on oss-fuzz-manager

Read this before changing code. It records the things that are expensive to
rediscover — each one cost a wasted fuzzing campaign at least once.

## What this package is

A wrapper around a local oss-fuzz checkout: build the two binaries, run an
AFL campaign, replay corpora through llvm-cov, and answer questions about the
result. It is a library first and a CLI second; the CLI is a thin shell over
functions that return data.

It is **target-agnostic by rule**. No project name, fuzzer name, source path
or harness detail appears anywhere outside a `Target`. If you find yourself
writing `libxml2` or `xml` into a module, you are in the wrong place — it
belongs in `ofm.toml`.

## Layout, and the layering rule

```
utils/      log.py, docker.py            the ONE docker invoker    layer 0
config/     target.py                    Target + derived paths    layer 1
coverage/   digest.py  the one writer + typed reader              layer 2
            replay.py  corpus -> profraw -> export -> digest
            timeline.py per-tick snapshots, growth, latest digest
            query.py   function/line/dark lookups and diffs
build/      builder.py the two builds, the stash, status           layer 3
corpus/     pull.py    fetch + normalize + dedup                   layer 3
            inspect.py stats, afl-cmin
report/     html.py    progress, comparison and campaign reports   layer 3
campaign/   afl.py       afl-fuzz with -F, fuzzer_stats            layer 4
            inject.py    offer inputs mid-run, verify what landed
            generator.py the external-tool contract
            driver.py    the campaign loop
cli/        main.py    argparse over the library                   layer 6
```

A package may import its own layer or below, never above.
`tests/layering_test.py` enforces this and will fail the suite.

This is not taste. The bug that motivated the rule: a second digest writer
grew inside the tick path because that code could not conveniently call the
first one. The two drifted, the thin one won, and an agent spent a full hour
selecting targets from empty lists without a single error being raised.

## Invariants

**One digest writer.** `coverage.digest.build_digest` is the only function
that may produce a `digest.json`. If you need a different shape, add fields
to it — do not write a second producer. `Digest.is_rich` exists so a reader
can refuse a stale file loudly instead of treating "no targets" as "nothing
left to do".

**Innermost region wins.** When folding llvm-cov regions down to lines, the
narrowest region covering a line decides it. Every function has an outer
region spanning its whole body carrying the entry count, so taking a max (or
any outer count) marks every line of an executed function as covered and
reports a confident 100% for code that never ran. `tests/digest_test.py`
pins this.

**Two builds, never one.** The campaign binary is `afl-clang-fast` + ASan
with an edge bitmap; the measurement binary is plain clang with
`-fprofile-instr-generate -fcoverage-mapping` and no sanitizer. Both land in
the same `/out` mount during build, so the coverage build is made first and
copied aside. Never measure with the AFL build; never fuzz with the coverage
build.

**Containers write as root.** Anything bind-mounted into docker comes back
root-owned. Call `utils.docker.chown_to_host` after, or the next step reads
an empty directory and reports zero inputs rather than a permission error.

**Digest.json is a contract.** Consumers outside this repo read it. Adding a
field is fine; renaming or removing one is a breaking change, and the golden
fixture will tell you the moment output shifts.

## Tests

```bash
python -m ossfuzz_manager.tests          # all suites
python -m ossfuzz_manager.tests.digest_test
```

`tests/golden/digest_golden.json` pins the digest output of twelve real
campaign artifacts by sha256. Those artifacts live outside the repo; the
cases skip when they are absent, and look under `<repo>/..` or
`$OFM_GOLDEN_ROOT`. **If a change makes them fail, the change is wrong until
proven otherwise** — regenerate the fixture only when you intend the format
to move, and say so in the commit.

Every suite is a plain script with a `main()`. No pytest dependency; the
runner is `tests/__main__.py`.

## Writing code here

- Explain *why* in comments, not *what*. The non-obvious reasoning is the
  part worth keeping; the mechanics are readable from the code.
- Raise `OfmError` with a message that says what to do next. These surface
  directly to a user who may not know the internals.
- Prefer returning data over printing it. The CLI prints; the library does
  not.
- A function that shells out belongs in `utils/docker.py`. There is one
  invoker and one image constant on purpose.

## Scope: this package does not orchestrate

It builds, fuzzes, measures and compares. It does not decide *when* to do
those things in relation to anything else. A campaign that interleaves
fuzzing with some other input generator is orchestration, and it belongs to
the orchestrator, which imports this package as a library.

The rule that falls out of that, and the one worth defending: **nothing
here may import, name or assume a particular generator.** `campaign/afl.py`
runs AFL with `-F` directories and `campaign/inject.py` offers inputs into
one; who produces those inputs is none of this package's business. The
moment that changes, a plain `ofm run` acquires the dependencies of
somebody's LLM agent.

## No-signal is an error, never a result

Every OSS-Fuzz target is a libFuzzer-style harness and takes its input as a
**file path in argv**. Nothing here may hand a caller a bare binary path and
leave it to assemble the command: `resolve()` returns `campaign_cmd`, with
the `@@` placeholder already in it, and `cmin_argv()` carries it too. A
command built without `@@` pipes every input to a stdin the harness never
reads — afl-showmap then times out at 5s apiece and returns empty maps, and
afl-cmin reports "no instrumentation output detected".

That failure is invisible in the numbers, so the placeholder alone is not
the safeguard. The safeguard is that **a tool which measures nothing must
raise**: `minimize()` refuses to return when a non-empty corpus reduces to
zero inputs, whatever the exit code said. A corpus with coverage cannot
minimize to the empty set, so that outcome only ever means a configuration
error — wrong build, uninstrumented binary, input never delivered.

Keep both properties. They cost one campaign to learn: three cycles of
thirteen minutes each measuring nothing, reported as zeroes.

Two related traps, both of which this code has hit:

- **Never pipe a command whose status you check.** A shell pipeline reports
  the *last* command's status, so `afl-cmin ... | tail -5` handed
  `run(check=True)` tail's `rc=0`. `cmin_argv()` ends with `exit $rc`.
- **afl-cmin refuses an output directory that already exists**, even an
  empty one, and a docker `-v` mount always creates its target. It writes
  into a subdirectory it makes itself; results are moved up afterwards.

## Known-wrong, not yet fixed

- **Line-to-function attribution.** Mapping replayed line numbers back onto
  function names has produced at least one "unlocked" claim that the
  campaign-wide replay contradicted. Treat a per-input replay result as a
  hint, not proof, until this is nailed down.
- **Cost-blind acceptance.** Nothing considers how expensive an accepted
  input is to execute. A seed that triples a target's runtime can cost more
  throughput than the coverage it adds.
