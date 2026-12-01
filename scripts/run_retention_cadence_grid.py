#!/usr/bin/env python3
"""Compare the six matched full-graph and regional controls on one Stack Overflow interval."""

import argparse
from datetime import date, datetime, timezone
from pathlib import Path
import subprocess
import sys

from compare_replay import digest
from prepare_large_temporal_replay import RAW_SHA256
from revision_experiments import BUILD, ROOT, load_json
from run_adaptive_comparison import operation_digest
from run_main5_matched_static import CORE
from run_temporal_windows import DAY, STACK_OVERFLOW
from run_unified_dynamic import temporal_case


START = date(2015, 1, 29)
START_UTC = int(datetime(START.year, START.month, START.day, tzinfo=timezone.utc).timestamp())
DAYS = 112


def run(script, *args):
    subprocess.run([sys.executable, "-B", str(ROOT / "scripts" / script), *map(str, args)],
                   cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="validate the raw source and available inputs, without running jobs")
    mode.add_argument("--smoke-only", action="store_true", help="test the fixture and one complete daily batch at seven-day retention")
    mode.add_argument("--check-only", action="store_true", help="audit an already complete nine-cell experiment")
    parser.add_argument("--cpu", type=int, help="pin all cells to this logical CPU (default: first allowed)")
    parser.add_argument("--output", type=Path, default=BUILD / "vldb2027-retention-cadence-grid")
    args = parser.parse_args()
    output = args.output.resolve()
    if not args.check_only and digest(STACK_OVERFLOW) != RAW_SHA256:
        raise ValueError(f"wrong Stack Overflow raw digest: {STACK_OVERFLOW}")

    prepared = []
    expected = {}
    for window in (7, 30, 90):
        fingerprints = set()
        for interval in (1, 7, 14):
            if args.smoke_only and (window, interval) != (7, 1):
                continue
            name = f"stackoverflow-w{window}d-b{interval}d"
            directory = output / "inputs" / name
            legacy = BUILD / f"vldb2027-stackoverflow-holdout-112d-b{interval}d"
            if window == 7 and interval in (1, 14) and (legacy / "inputs/manifest.json").is_file():
                directory = legacy
            manifest = directory / "inputs/manifest.json"
            print(f"{name}: {DAYS // interval} checkpoints; {directory}", flush=True)
            if not manifest.is_file():
                if args.plan:
                    print("  prepare from registered SNAP interactions")
                    continue
                if args.check_only:
                    raise ValueError(f"missing prepared input: {manifest}")
                run("prepare_large_temporal_replay.py", "--start-date", START.isoformat(),
                    "--replay-days", DAYS, "--retention-days", window, "--checkpoint-days", interval,
                    "--output", directory)
            case = temporal_case(name, directory, window)
            if (case["raw_sha256"], case["start_utc"], case["end_utc"], case["checkpoint_seconds"]) != (
                    RAW_SHA256, START_UTC, START_UTC + DAYS * DAY, interval * DAY):
                raise ValueError(f"unexpected source or replay interval: {manifest}")
            # Removing only batch headers must recover identical event sequences at fixed retention.
            fingerprints.add((case["graph_sha256"], operation_digest(Path(case["stream"]))))
            if len(fingerprints) != 1:
                raise ValueError(f"{window}-day cadences differ in initial graph or ordered events")
            prepared.extend(["--prepared", name, directory, str(window)])
            expected[name] = case
    if args.plan:
        print("PLAN OK; formal output will be", output / "results")
        return
    target = output / ("smoke" if args.smoke_only else "results")
    if not args.check_only:
        runs = ["--smoke-only", "--runs", "1"] if args.smoke_only else ["--runs", "3"]
        cpu_args = [] if args.cpu is None else ["--cpu", args.cpu]
        run("run_main5_matched_static.py", *cpu_args, "--output", target, *runs, *prepared)
    protocol = load_json(target / "protocol.json")
    names = list(expected)
    if args.smoke_only:
        names.insert(0, "adaptive-switch")
    expected_cpu = protocol["machine"]["affinity"][0] if args.cpu is None and not args.check_only else args.cpu
    if (protocol["cpu"] not in protocol["machine"]["affinity"]
            or (expected_cpu is not None and protocol["cpu"] != expected_cpu)
            or tuple(protocol["methods"]) != CORE or
            [case["dataset"] for case in protocol["cases"]] != names or
            protocol["smoke_only"] != args.smoke_only or protocol["timing_replays"] != (1 if args.smoke_only else 3)):
        raise ValueError(f"saved run does not cover the requested grid: {target}")
    if not args.smoke_only and any(case != expected[case["dataset"]] for case in protocol["cases"]):
        raise ValueError(f"saved replay inputs differ from the verified grid: {target}")
    run("run_main5_matched_static.py", "--check-only", "--output", target)
    print("SMOKE COMPLETE" if args.smoke_only else "GRID COMPLETE", target / "summary.csv", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"ERROR: {error}") from error
