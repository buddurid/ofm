"""`ofm` — the command line over the library.

Every subcommand resolves a Target the same way (config file, then OFM_*
environment, then flags) and then calls one library function. This layer
formats; it does not decide.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .. import __version__
from ..build import (Provisioned, default_corpus_dir, ensure_builds,
                     list_fuzzers, list_projects, resolve, setup,
                     status as build_status)
from ..campaign import Campaign, imported_inputs, read_stats
from ..config import Target
from ..corpus import (fetch_public_corpus, minimize, pull,
                      stats as corpus_stats)
from ..coverage import (Digest, Snapshot, Timeline, compare_digests,
                        compare_function, count_inputs, digest_report,
                        function_report, line_status, measure, top_dark,
                        top_partial)
from ..report import render_compare, render_progress
from ..utils import OfmError

TARGET_FLAGS = ("infra", "project", "fuzzer", "engine", "sanitizer",
                "architecture", "language")


HELP_FOR = {
    "project": "project in the oss-fuzz checkout",
    "fuzzer": "harness within the project",
}


def add_target_flags(parser: argparse.ArgumentParser,
                     visible: tuple[str, ...] = ()) -> None:
    """Target overrides. Most are plumbing; `visible` ones get real help."""
    parser.add_argument("--config", help="path to ofm.toml "
                                         "(default: $OFM_CONFIG or nearest)")
    for flag in TARGET_FLAGS:
        parser.add_argument(
            f"--{flag}",
            help=HELP_FOR[flag] if flag in visible else argparse.SUPPRESS)


def resolve_target(args) -> Target:
    return Target.load(getattr(args, "config", None),
                       **{f: getattr(args, f, None) for f in TARGET_FLAGS})


def _print(*lines) -> None:
    for line in lines:
        print(line)


def _ranges_str(ranges, limit: int = 8) -> str:
    parts = [str(a) if a == b else f"{a}-{b}" for a, b in (ranges or [])[:limit]]
    extra = len(ranges or []) - limit
    if extra > 0:
        parts.append(f"+{extra} more")
    return ", ".join(parts) or "none"


# ---------------------------------------------------------------------- #
# commands
# ---------------------------------------------------------------------- #

def cmd_target(args) -> int:
    """Everything derivable about the configured target.

    A consumer should need to know a project and a harness name; where the
    source sits, which file holds the entry point and what the project's
    symbols look like are all lookups. This is how another tool asks.
    """
    target = resolve_target(args)
    functions = None
    if args.digest:
        functions = [f.name for f in Digest.load(args.digest).functions]
    resolved = resolve(target, functions)
    if args.json:
        print(json.dumps(resolved.as_dict(), indent=2))
        return 0
    _print(*resolved.describe())
    missing = [k for k in ("source_dir", "harness_file")
               if resolved.as_dict()[k] is None]
    if missing:
        _print("", "  " + ", ".join(missing) + " not found — the build may "
                   "have been cleaned, or the source lives elsewhere.")
    return 0


def cmd_build(args) -> int:
    target = resolve_target(args)
    if args.status:
        _print(*build_status(target).describe())
        return 0
    result = ensure_builds(target, force=args.force, only=args.only)
    _print(*result.describe())
    return 0 if result.ready else 1


def cmd_projects(args) -> int:
    """What this oss-fuzz checkout can build."""
    target = Target.load(args.config, require_fuzzer=False)
    names = list_projects(target.infra, args.search)
    if not names:
        _print(f"no project matches {args.search!r}")
        return 1
    shown = names[:args.limit]
    for name in shown:
        _print(f"  {name}")
    _print("", f"{len(shown)} shown of {len(names)} matching"
               + ("" if args.search else f" ({len(names)} in the checkout)"))
    return 0


def cmd_fuzzers(args) -> int:
    """The harnesses a project has, and whether they are built."""
    target = Target.load(args.config, require_fuzzer=False,
                         project=args.project)
    harnesses = list_fuzzers(target, project=args.project or target.project)
    project = args.project or target.project
    if not harnesses:
        _print(
            f"{project} is not built here, and its harness names cannot be "
            "read off disk.",
            "",
            "  Many projects keep their build script upstream, so the only "
            "way to know is to build:",
            f"    ofm setup {project} --skip-corpus",
            "",
            "  After that this command lists them from the built output.")
        return 1
    built = [h for h in harnesses if h.built]
    for harness in harnesses:
        _print("  " + harness.describe())
    if not built:
        _print("", "  (not built yet — names inferred from build.sh, "
                   "treat as a hint)")
    return 0


def cmd_setup(args) -> int:
    """From a project name to something ready to fuzz."""
    # Read the config as it stands BEFORE applying the project override, so
    # we can tell whether the configured fuzzer belongs to the project being
    # set up. Carrying a fuzzer across projects names a harness that usually
    # does not exist there -- and silently fuzzes the wrong thing when it does.
    configured = Target.load(args.config, require_fuzzer=False)
    project = args.project_arg or args.project or configured.project
    fuzzer = args.fuzzer or (configured.fuzzer
                             if project == configured.project else "")
    if not project:
        raise OfmError("name a project: `ofm setup <project>`")
    target = Target(infra=configured.infra, project=project, fuzzer=fuzzer,
                    engine=configured.engine, sanitizer=configured.sanitizer,
                    architecture=configured.architecture,
                    language=configured.language)
    result: Provisioned = setup(
        target,
        corpus_dir=Path(args.corpus_dir) if args.corpus_dir else None,
        skip_build=args.skip_build, skip_corpus=args.skip_corpus,
        force_build=args.force_build,
        config_path=Path(args.write_config) if args.write_config else None)
    _print(*result.describe(), *result.next_steps())
    return 0


def cmd_corpus(args) -> int:
    if args.corpus_cmd == "pull":
        if args.ossfuzz:
            target = resolve_target(args)
            result = fetch_public_corpus(target.project, target.fuzzer,
                                         Path(args.out),
                                         max_size=args.max_size)
            _print(result.describe())
            return 0
        result = pull(Path(args.out), url=args.url, gcloud=args.gcloud,
                      source=Path(args.source) if args.source else None,
                      keep_crashes=args.keep_crashes, max_size=args.max_size)
        _print(result.describe())
        return 0
    if args.corpus_cmd == "stats":
        _print(*corpus_stats(Path(args.dir)).describe())
        return 0
    target = resolve_target(args)
    after = minimize(target, Path(args.dir), Path(args.out))
    _print(*after.describe())
    return 0


def cmd_coverage(args) -> int:
    target = resolve_target(args)
    corpus = Path(args.corpus) if args.corpus else target.queue_dir()
    digest = measure(target, corpus, Path(args.report_dir))
    _print(f"{digest.covered():,}/{digest.total():,} lines ({digest.pct()}%), "
           f"{digest.covered('functions'):,} functions")
    _print(f"reachable: {digest.reachable_covered():,}/"
           f"{digest.reachable_total():,} lines ({digest.reachable_pct()}%) "
           f"over {digest.reachable_file_count()} files "
           f"-- {digest.reachable_dark():,} dark lines still winnable")
    _print(f"digest -> {digest.path}")
    return 0


def cmd_digest(args) -> int:
    target = resolve_target(args)
    digest = digest_report(target, Path(args.report_dir))
    _print(f"digest -> {digest.path}  ({digest.pct()}% lines project-wide, "
           f"{digest.reachable_pct()}% reachable, "
           f"{len(digest.dark_reachable_functions)} dark reachable)")
    return 0


def cmd_run(args) -> int:
    target = resolve_target(args)
    run_dir = Path(args.run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    campaign_out = Path(args.campaign_out) if args.campaign_out else run_dir / "afl_out"
    seed_dir = Path(args.seeds) if args.seeds else run_dir / "in_seed"
    seed_dir.mkdir(parents=True, exist_ok=True)
    if not any(seed_dir.iterdir()):
        (seed_dir / "seed").write_bytes(b"\n")

    foreign = [Path(p) for p in (args.foreign or [])]
    campaign = Campaign(
        target=target, campaign_out=campaign_out, seed_dir=seed_dir,
        inject_dir=run_dir / "inject", foreign_dirs=foreign,
        container_name=args.container_name, seconds=args.seconds,
        log_path=run_dir / "campaign.log",
    )
    timeline = Timeline.load(run_dir / "tick_report")

    import time

    with campaign:
        next_tick = time.time() + args.tick if args.tick else None
        while not campaign.finished and campaign.remaining() > 0:
            time.sleep(5)
            if next_tick and time.time() >= next_tick:
                _tick(target, campaign, timeline, label=f"t+{int(campaign.elapsed())}s")
                next_tick = time.time() + args.tick
    campaign.chown()
    stats = read_stats(target, campaign_out)
    _print("campaign finished: " + "  ".join(f"{k}={v}" for k, v in stats.items()))
    if args.tick:
        _tick(target, campaign, timeline, label="final")
    return 0


def _tick(target: Target, campaign: Campaign, timeline: Timeline,
          label: str) -> Snapshot:
    """One coverage snapshot of the live queue."""
    campaign.chown()
    queue = campaign.queue_dir()
    tick = timeline.next_tick
    digest = measure(target, queue, timeline.tick_dir(tick))
    snap = timeline.append(
        Snapshot.of(digest, tick, count_inputs(queue), label, timeline.baseline()))
    timeline.log_last()
    render_progress(timeline.snapshots, timeline.directory / "progress.html",
                    f"{target.project}/{target.fuzzer} coverage progress")
    return snap


def cmd_tick(args) -> int:
    target = resolve_target(args)
    timeline = Timeline.load(Path(args.out_dir))
    corpus = Path(args.corpus)
    tick = timeline.next_tick
    digest = measure(target, corpus, timeline.tick_dir(tick))
    timeline.append(Snapshot.of(digest, tick, count_inputs(corpus),
                                args.label or f"tick {tick}", timeline.baseline()))
    timeline.log_last()
    render_progress(timeline.snapshots, timeline.directory / "progress.html",
                    args.title)
    return 0


def cmd_timeline(args) -> int:
    timeline = Timeline.load(Path(args.dir))
    if not timeline.snapshots:
        _print(f"no timeline at {args.dir}")
        return 1
    if args.html:
        out = render_progress(timeline.snapshots,
                              timeline.directory / "progress.html", args.title)
        _print(f"report -> {out}")
        return 0
    header = f"{'tick':>4}  {'time':8}  {'queue':>8}  {'lines':>9}  {'pct':>6}  {'fns':>6}  gained"
    _print(header, "-" * len(header))
    for snap in timeline.snapshots:
        gained = (f"+{snap.get('gained_lines', 0):,} ln / "
                  f"+{snap.get('gained_functions', 0)} fn")
        _print(f"{snap['tick']:>4}  {snap['time']:8}  {snap['queue']:>8,}  "
               f"{snap['lines']:>9,}  {snap['lines_pct']:>5}%  "
               f"{snap['functions']:>6,}  {gained}")
    return 0


def cmd_query(args) -> int:
    digest = Digest.load(args.digest, allow_thin=args.totals)
    other = Digest.load(args.vs) if args.vs else None

    if args.json:
        payload = _query_payload(digest, other, args)
        print(json.dumps(payload, indent=2, default=lambda o: o.__dict__))
        return 0

    if args.totals:
        for metric in ("lines", "functions", "branches", "regions"):
            if metric in digest.totals:
                t = digest.totals[metric]
                _print(f"  {metric:10s} {t['covered']:>8,} / {t['total']:>8,}  "
                       f"{t['pct']:>6}%")
        return 0

    if args.function:
        if other is None:
            report = function_report(digest, args.function)
            _print(f"{report.name}",
                   f"  {report.file}:{report.line}",
                   f"  {report.lines_covered:,}/{report.lines_total:,} lines "
                   f"({report.pct}%)   executions: {report.count:,}",
                   f"  reachable: {'yes' if report.reachable else 'no'}",
                   f"  dark ranges: {_ranges_str(report.dark_ranges)}")
            return 0
        diff = compare_function(digest, other, args.function)
        _print(f"{args.function}",
               f"{'':24s}{'A':>12}{'B':>12}{'delta':>10}",
               f"  lines covered{'':10s}"
               f"{(diff.a.lines_covered if diff.a else 0):>12,}"
               f"{(diff.b.lines_covered if diff.b else 0):>12,}"
               f"{diff.delta_lines:>+10,}",
               f"  pct{'':20s}{(diff.a.pct if diff.a else 0):>11}%"
               f"{(diff.b.pct if diff.b else 0):>11}%{diff.delta_pct:>+9} pp",
               f"  dark only in A: {_ranges_str(diff.dark_only_in_a)}",
               f"  dark only in B: {_ranges_str(diff.dark_only_in_b)}")
        return 0

    if args.line:
        file, _, line = args.line.rpartition(":")
        if not file or not line.isdigit():
            raise OfmError("--line takes file.c:1234")
        _print(f"  A: {line_status(digest, file, int(line))}")
        if other is not None:
            _print(f"  B: {line_status(other, file, int(line))}")
        return 0

    if args.dark or args.partial:
        reports = (top_dark(digest, args.top) if args.dark
                   else top_partial(digest, args.top))
        kind = "never executed" if args.dark else "dark lines inside"
        _print(f"  top {len(reports)} by {kind}:")
        for report in reports:
            dark = report.lines_total - report.lines_covered
            _print(f"    {report.name:44s} {dark:>5,} dark  "
                   f"{report.pct:>5}%  {report.file}:{report.line}")
        return 0

    raise OfmError("nothing asked: use --totals, --function, --line, "
                   "--dark or --partial")


def _query_payload(digest: Digest, other: Digest | None, args) -> dict:
    if args.function:
        if other is None:
            return function_report(digest, args.function).__dict__
        return compare_function(digest, other, args.function).__dict__
    if args.dark:
        return {"dark": [r.__dict__ for r in top_dark(digest, args.top)]}
    if args.partial:
        return {"partial": [r.__dict__ for r in top_partial(digest, args.top)]}
    return {"totals": digest.totals, "reachable": digest.reachable}


def cmd_compare(args) -> int:
    a = Digest.load(args.a)
    b = Digest.load(args.b)
    diff = compare_digests(a, b, limit=args.limit)

    if args.html:
        out = render_compare(a, b, diff, Path(args.html),
                             label_a=args.label_a, label_b=args.label_b)
        _print(f"report -> {out}")
        return 0

    _print(f"{'metric':12s}{args.label_a:>14}{args.label_b:>14}{'delta':>12}")
    for metric, d in diff.totals.items():
        _print(f"{metric:12s}{d['a']:>14,}{d['b']:>14,}{d['delta']:>+12,}"
               f"   ({d['delta_pct']:+} pp)")
    _print("",
           f"functions only in {args.label_a}: {len(diff.functions_only_in_a)}",
           f"functions only in {args.label_b}: {len(diff.functions_only_in_b)}")
    if args.functions_only:
        for name in diff.functions_only_in_a:
            _print(f"  A  {name}")
        for name in diff.functions_only_in_b:
            _print(f"  B  {name}")
        return 0
    if diff.changed:
        _print("", "same function, different coverage inside:")
        for d in diff.changed[:args.limit]:
            _print(f"  {d.name:44s}{d.delta_lines:>+6} lines  "
                   f"(dark only in {args.label_b}: "
                   f"{_ranges_str(d.dark_only_in_b, 3)})")
    return 0



def cmd_status(args) -> int:
    target = resolve_target(args)
    campaign_out = Path(args.campaign_out) if args.campaign_out else target.campaign_dir
    stats = read_stats(target, campaign_out)
    if not stats:
        _print(f"no readable fuzzer_stats under {campaign_out}")
        return 1
    for key, value in stats.items():
        _print(f"  {key:18s} {value}")
    if args.inject_dir:
        pairs = imported_inputs(Path(campaign_out) / "main" / "queue",
                                Path(args.inject_dir))
        _print("", f"  injected inputs in queue: {len(pairs)}")
        for offered, queued in pairs[:20]:
            _print(f"    {offered} -> {queued}")
    return 0


# ---------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ofm", description="Build, run, measure and compare OSS-Fuzz targets")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("projects", help="list projects in the oss-fuzz checkout")
    add_target_flags(p)
    p.add_argument("--search", help="substring filter")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_projects)

    p = sub.add_parser("fuzzers", help="list a project's harnesses")
    add_target_flags(p, visible=("project",))
    p.set_defaults(func=cmd_fuzzers)

    p = sub.add_parser("setup",
                       help="build a project and fetch its public corpus")
    add_target_flags(p, visible=("fuzzer",))
    p.add_argument("project_arg", nargs="?", metavar="PROJECT",
                   help="project to set up (default: the configured one)")
    p.add_argument("--corpus-dir")
    p.add_argument("--skip-build", action="store_true")
    p.add_argument("--skip-corpus", action="store_true")
    p.add_argument("--force-build", action="store_true")
    p.add_argument("--write-config", help="write an ofm.toml for this target")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("target",
                       help="resolved paths and symbols for the target")
    add_target_flags(p, visible=("project", "fuzzer"))
    p.add_argument("--digest", help="digest to read symbol prefixes from")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_target)

    p = sub.add_parser("build", help="build the campaign and coverage binaries")
    add_target_flags(p)
    p.add_argument("--only", choices=["coverage", "campaign"])
    p.add_argument("--force", action="store_true")
    p.add_argument("--status", action="store_true", help="report, do not build")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("corpus", help="fetch, inspect and minimize corpora")
    csub = p.add_subparsers(dest="corpus_cmd", required=True)
    q = csub.add_parser("pull")
    # --ossfuzz resolves a target to know which public corpus to fetch, so
    # this subcommand needs the target flags like any other.
    add_target_flags(q, visible=("project", "fuzzer"))
    q.add_argument("--out", required=True)
    q.add_argument("--url")
    q.add_argument("--gcloud")
    q.add_argument("--from", dest="source")
    q.add_argument("--keep-crashes", action="store_true")
    q.add_argument("--max-size", type=int, default=1 << 20)
    q.add_argument("--ossfuzz", action="store_true",
                   help="fetch the configured target's public OSS-Fuzz corpus")
    q = csub.add_parser("stats")
    q.add_argument("dir")
    q = csub.add_parser("min")
    add_target_flags(q)
    q.add_argument("dir")
    q.add_argument("--out", required=True)
    p.set_defaults(func=cmd_corpus)

    p = sub.add_parser("run", help="run a campaign")
    add_target_flags(p)
    p.add_argument("--seconds", type=int, default=3600)
    p.add_argument("--tick", type=int, default=0,
                   help="seconds between coverage snapshots (0 = none)")
    p.add_argument("--run-dir", required=True)
    p.add_argument("--campaign-out")
    p.add_argument("--seeds", help="AFL -i dir (one input is enough)")
    p.add_argument("--foreign", action="append",
                   help="extra -F dir, e.g. the corpus being resumed from")
    p.add_argument("--container-name", default="ofm_campaign")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("coverage", help="replay a corpus through the coverage build")
    add_target_flags(p)
    p.add_argument("--corpus", help="default: the campaign queue")
    p.add_argument("--report-dir", required=True)
    p.set_defaults(func=cmd_coverage)

    p = sub.add_parser("digest", help="(re)build digest.json for a report dir")
    add_target_flags(p)
    p.add_argument("report_dir")
    p.set_defaults(func=cmd_digest)

    p = sub.add_parser("tick", help="snapshot a corpus into a timeline")
    add_target_flags(p)
    p.add_argument("--corpus", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--label", default="")
    p.add_argument("--title", default="Coverage progress")
    p.set_defaults(func=cmd_tick)

    p = sub.add_parser("timeline", help="show a campaign's timeline")
    p.add_argument("dir")
    p.add_argument("--html", action="store_true")
    p.add_argument("--title", default="Coverage progress")
    p.set_defaults(func=cmd_timeline)

    p = sub.add_parser("query", help="ask a digest about functions and lines")
    p.add_argument("--digest", required=True, help="digest.json or its directory")
    p.add_argument("--vs", help="second digest to compare against")
    p.add_argument("--function")
    p.add_argument("--line", help="file.c:1234")
    p.add_argument("--dark", action="store_true")
    p.add_argument("--partial", action="store_true")
    p.add_argument("--totals", action="store_true")
    p.add_argument("--top", type=int, default=20)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_query)

    p = sub.add_parser("compare", help="compare two digests")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--label-a", default="A")
    p.add_argument("--label-b", default="B")
    p.add_argument("--functions-only", action="store_true")
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--html")
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("status", help="read a running campaign's counters")
    add_target_flags(p)
    p.add_argument("--campaign-out")
    p.add_argument("--inject-dir", help="also report which injected inputs landed")
    p.set_defaults(func=cmd_status)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except OfmError as exc:
        print(f"[ofm] {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n[ofm] interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
