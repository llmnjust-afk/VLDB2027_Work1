#!/usr/bin/env python3
"""Rebuild the long-replay and thread-scaling reports from archived records."""

import argparse
from pathlib import Path

from audit_main5_matched_archive import rebuild
from compare_star_resident import write_summary
from experiment_replays import audit_paired_case
from revision_experiments import load_json
from run_matched_threads import DATASETS, PRUNED_ONLY, THREADS, summarize


SCALE = "vldb2027-main5-scale"
THREAD_RUN = "vldb2027-fused-pruned-threads"
SCALE_DATASETS = ("stackoverflow-2011-w90d-b7d", "stackoverflow-2015-w90d-b7d")


def audit_threads(results, output):
    plan = load_json(results / "protocol.json")
    methods, runs = plan["methods"], plan["timing_replays"]
    cases = plan["cases"]
    names = [f"{dataset}-t{threads}" for dataset in DATASETS for threads in THREADS]
    if (tuple(methods) != PRUNED_ONLY or runs != 3 or list(cases) != names
            or tuple(plan["thread_budgets"]) != THREADS or plan["test_mode"]
            or not plan["separate_timing_processes"]):
        raise ValueError("expected the six formal Fused-Pruned thread configurations")
    build = load_json(results / "build-manifest.json")
    if build["binary_sha256"] != plan["binary_sha256"]:
        raise ValueError("thread build record disagrees with the run protocol")
    status = load_json(results / "status.json")
    if status != {name: {"state": "verified"} for name in names}:
        raise ValueError("thread audit statuses are incomplete")

    rows = []
    dataset_traces = {}
    for name, case in cases.items():
        dataset = case["dataset"]
        if case["batch_operations"] != [1000] * 200 or name != f"{dataset}-t{case['threads']}":
            raise ValueError(f"{name}: thread count or batch boundaries disagree")
        if case != (cases[f"{dataset}-t1"] | {"threads": case["threads"]}):
            raise ValueError(f"{name}: input changes between thread configurations")
        directory = results / name
        traces = audit_paired_case(directory, case, methods, runs)
        if traces != dataset_traces.setdefault(dataset, traces):
            raise ValueError(f"{name}: verified replay changes between thread counts")
        rows.extend(summarize(directory, case, methods, runs))
    reference = {row["dataset"]: row["mean_ms_per_batch"] for row in rows if row["threads"] == 1}
    for row in rows:
        row["speedup_vs_one_thread"] = reference[row["dataset"]] / row["mean_ms_per_batch"]
    output.mkdir(parents=True, exist_ok=True)
    write_summary(output, rows)
    if (output / "summary.csv").read_bytes() != (results / "summary.csv").read_bytes():
        raise ValueError("rebuilt thread summary differs from the archived report")
    print(f"THREAD ARCHIVE AUDIT OK: {len(rows)} configurations, {len(rows) * runs} timing replays")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True, type=Path, help="extracted Main5 follow-up evidence folder")
    parser.add_argument("--output", required=True, type=Path, help="directory for rebuilt CSV files")
    args = parser.parse_args()
    if args.output.resolve() == args.results.resolve():
        parser.error("--output must differ from the archive evidence directory")
    try:
        rebuild(args.results / SCALE, args.output / SCALE, datasets=SCALE_DATASETS)
        audit_threads(args.results / THREAD_RUN, args.output / THREAD_RUN)
    except (OSError, KeyError, ValueError) as error:
        parser.exit(1, f"ERROR: {error}\n")


if __name__ == "__main__":
    main()
