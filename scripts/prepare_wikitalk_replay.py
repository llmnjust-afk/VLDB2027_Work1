#!/usr/bin/env python3
"""Prepare the fixed WikiTalk replay from the SNAP timestamp archive."""

import argparse
from datetime import datetime, timezone
import fcntl
from pathlib import Path

from compare_replay import digest
from revision_experiments import ROOT, load_json, write_json
from run_temporal_windows import DAY, experiment_case, prepare, workload_stats


DATASET = "wikitalk"
SOURCE = "https://snap.stanford.edu/data/wiki-talk-temporal.html"
DOWNLOAD = "https://snap.stanford.edu/data/wiki-talk-temporal.txt.gz"
RAW = ROOT / "data/wiki-talk-temporal.txt.gz"
OUTPUT = ROOT / ".build/vldb2027-main5-wikitalk-inputs"
START = int(datetime(2007, 1, 1, tzinfo=timezone.utc).timestamp())
DAYS = 56
END = START + DAYS * DAY
WINDOW = 7


def protocol(raw, raw_sha256):
    return {
        "dataset": "Wikipedia WikiTalk Temporal",
        "dataset_key": DATASET,
        "dataset_source": SOURCE,
        "dataset_file_url": DOWNLOAD,
        "raw": str(raw),
        "raw_sha256": raw_sha256,
        "start_utc": START,
        "end_utc": END,
        "projection_end_utc": END,
        "step_seconds": DAY,
        "window_days": [WINDOW],
        "edge_window_interval": "(t-w,t]",
        "checkpoint_interval": "(t-1d,t]",
    }


def describe(output, plan, raw=None):
    prepared = prepare(output, raw, END, plan)
    case, checkpoints, _ = experiment_case(
        prepared, WINDOW, END, dataset=DATASET, start=START, step=DAY,
    )
    stats = workload_stats(case, checkpoints)
    if not stats["ordered_deletions"] or not stats["ordered_insertions"]:
        raise ValueError("the fixed WikiTalk replay must contain insertions and expirations")
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=RAW)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--check-only", action="store_true",
                        help="verify prepared-file checksums and checkpoint statistics")
    args = parser.parse_args()
    output = args.output.resolve()
    protocol_path = output / "protocol.json"
    report_path = output / "workloads.json"
    if not args.check_only:
        output.mkdir(parents=True, exist_ok=True)

    with (output / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.check_only:
            plan = load_json(protocol_path)
            if plan != protocol(Path(plan["raw"]), plan["raw_sha256"]):
                raise ValueError("saved protocol differs from the fixed WikiTalk replay")
            stats = describe(output, plan)
            if load_json(report_path) != [stats]:
                raise ValueError("saved workload statistics differ from verified checkpoints")
        else:
            raw = args.raw.resolve()
            if not raw.is_file():
                raise ValueError(f"WikiTalk data required at {raw}. SNAP: {DOWNLOAD}")
            plan = protocol(raw, digest(raw))
            if protocol_path.exists() and load_json(protocol_path) != plan:
                raise ValueError(f"input has changed; choose a new output directory instead of {output}")
            stats = describe(output, plan, raw)
            write_json(protocol_path, plan)
            write_json(report_path, [stats])

    print(f"WikiTalk input SHA-256 {plan['raw_sha256']}", flush=True)
    print(f"{stats['batches']} verified daily checkpoints, {stats['operations']:,} transitions, "
          f"{stats['mean_active_edges']:,.0f} mean active edges, "
          f"{stats['mean_active_triangles']:,.0f} mean active triangles", flush=True)
    print(f"REPORT {report_path}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError) as error:
        raise SystemExit(f"ERROR: {error}") from error
