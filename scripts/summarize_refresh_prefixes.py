#!/usr/bin/env python3
"""Compare construction plus measured maintenance through every daily checkpoint."""
import argparse
import csv
import hashlib
import json
import math
from itertools import accumulate, product
from pathlib import Path
from statistics import mean

from summarize_checkpoint_pairs import load_timings

CASES = (("matched", "stackoverflow-b1d", 112),
         ("matched", "stackoverflow-2014-heldout-b1d", 168),
         ("wiki", "wikitalk-2007-w7d-b1d", 56))


def prefix_curves(directory, method, batches, hashes):
    curves = []
    for trial, times in enumerate(load_timings(directory, method, hashes)):
        path = directory / f"{method}.timing.{trial}.runs.csv"
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != hashes[path.name]:
            raise ValueError(f"{path}: checksum mismatch")
        record, = csv.DictReader(data.decode().splitlines())
        startup = float(record["build_s"])
        if (len(times) != batches or int(record["nbatches"]) != batches
                or not all(math.isfinite(value) and value >= 0 for value in (startup, *times))):
            raise ValueError(f"{directory}/{method}: unexpected count or timing")
        curve = list(accumulate((ms / 1000 for ms in times), initial=startup))
        if abs(curve[-1] - startup - float(record["total_maint_s"])) > 2e-6:
            raise ValueError(f"{path}: batch timings differ from the replay total")
        curves.append(curve)
    return curves


def sustained(first, second):
    """First published checkpoint with a strict lead through the final checkpoint."""
    if first[-1] >= second[-1]:
        return None
    return 1 + max((k for k in range(1, len(first)) if first[k] >= second[k]), default=0)


def summarize(root, case, batches):
    directory = root / case
    record = json.loads((directory / "complete.json").read_text())
    if (record["dataset"], record["timing_replays"]) != (case, 3):
        raise ValueError(f"{directory}: unexpected replay protocol")
    regional = prefix_curves(directory, "full-fused-pruned", batches, record["files"])
    global_ = prefix_curves(directory, "static-pruned", batches, record["files"])
    mean_regional = list(map(mean, zip(*regional)))
    mean_global = list(map(mean, zip(*global_)))
    crossings = [sustained(a, b) for a, b in product(regional, global_)]
    finite = [k for k in crossings if k is not None]
    return dict(case=case, checkpoints=batches, mean_fp_init_s=mean_regional[0],
                mean_static_pruned_init_s=mean_global[0], mean_fp_total_s=mean_regional[-1],
                mean_static_pruned_total_s=mean_global[-1],
                mean_curve_first_sustained_lead=sustained(mean_regional, mean_global),
                mean_curve_faster_prefixes=sum(a < b for a, b in zip(mean_regional[1:], mean_global[1:])),
                **{f"paired_replay_{i}_first_lead": sustained(a, b)
                   for i, (a, b) in enumerate(zip(regional, global_))},
                all_pairings_with_sustained_lead=len(finite),
                all_pairings_min_first_lead=min(finite, default=None),
                all_pairings_max_first_lead=max(finite, default=None))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("matched", "wiki", "csv"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    rows = [summarize(getattr(args, source), case, count) for source, case, count in CASES]
    with args.csv.open("w", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
