#!/usr/bin/env python3
"""Rebuild the formal Main5 reports from archived traces, without graphs or executables."""

import argparse
from pathlib import Path

from compare_replay import digest
from compare_star_resident import write_summary
from revision_experiments import load_json
from run_main5_matched_static import CASES, CORE, DYNAMIC, SCOPE, recorded_files, summarize, verify_case

REPORTS = ("summary.csv", "timing_replays.csv", "pruning_profile.csv")


def rebuild(results, output, *, datasets=CASES):
    plan = load_json(results / "protocol.json")
    methods, runs = plan["methods"], plan["timing_replays"]
    if (tuple(methods) != (*CORE, *DYNAMIC, "msp")
            or runs != 3 or plan["threads"] != 1 or plan["timer_scope"] != SCOPE
            or plan["smoke_only"] or tuple(case["dataset"] for case in plan["cases"]) != datasets):
        raise ValueError("expected the registered formal single-thread workloads and nine methods")

    reports = ([], [], [])
    for case in plan["cases"]:
        dataset = case["dataset"]
        directory = results / dataset
        marker = load_json(directory / "complete.json")
        expected = dict(dataset=dataset, methods=methods, timing_replays=runs, files=recorded_files(directory))
        if marker != expected:
            raise ValueError(f"{dataset}: trace hashes disagree with the recorded completion marker")

        relocated = dict(case)
        for key, filename in (("checkpoints", "checkpoints.csv"), ("input_manifest", "manifest.json")):
            if key in case:
                path = results / "inputs" / dataset / filename
                if digest(path) != case[f"{key}_sha256"]:
                    raise ValueError(f"{dataset}: copied {key} disagrees with the recorded input hash")
                relocated[key] = str(path)

        verified = verify_case(directory, relocated, methods)
        rows = summarize(directory, relocated, methods, runs, verified)
        for report, additions in zip(reports, rows, strict=True):
            report.extend(additions)
        print(f"AUDIT OK {dataset}: {len(case['batch_operations'])} verified checkpoints")

    output.mkdir(parents=True, exist_ok=True)
    for name, rows in zip(REPORTS, reports, strict=True):
        write_summary(output, rows, filename=name)
        if (output / name).read_bytes() != (results / name).read_bytes():
            raise ValueError(f"{name}: rebuilt report differs from the archived report")
    print(f"ARCHIVE AUDIT OK: {len(reports[0])} method summaries, {len(reports[1])} timing replays, "
          f"{len(reports[2])} profiles")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True, type=Path, help="extracted formal evidence directory")
    parser.add_argument("--output", required=True, type=Path, help="directory for rebuilt CSV files")
    args = parser.parse_args()
    if args.output.resolve() == args.results.resolve():
        parser.error("--output must differ from the archive evidence directory")
    try:
        rebuild(args.results, args.output)
    except (OSError, KeyError, ValueError) as error:
        parser.exit(1, f"ERROR: {error}\n")


if __name__ == "__main__":
    main()
