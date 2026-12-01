#!/usr/bin/env python3
"""Recompute the published phase-cost table from the hash-checked profile replays."""
import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path
from statistics import mean


ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ("Amazon", "matched-static", "amazon", 200),
    ("Ask Ubuntu, daily", "matched-static", "askubuntu-365d", 28),
    ("SO 2015, daily", "matched-static", "stackoverflow-b1d", 112),
    ("SO 2015, 14-day", "matched-static", "stackoverflow-b14d", 8),
    ("SO 2014, daily", "matched-static", "stackoverflow-2014-heldout-b1d", 168),
    ("SO 2014, 14-day", "matched-static", "stackoverflow-2014-heldout-b14d", 12),
    ("WikiTalk, daily", "wikitalk", "wikitalk-2007-w7d-b1d", 56),
    ("SO 2011, weekly", "scale", "stackoverflow-2011-w90d-b7d", 8),
    ("SO 2015, weekly", "scale", "stackoverflow-2015-w90d-b7d", 8),
)


def read_profile(path, batches, hashes):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != hashes[path.name]:
        raise ValueError(f"Profile differs from complete.json: {path}")
    rows = list(csv.DictReader(data.decode().splitlines()))
    observed = [(row["run"], int(row["batch"])) for row in rows]
    if observed != [("0", checkpoint) for checkpoint in range(1, batches + 1)]:
        raise ValueError(f"Unexpected checkpoints in {path}")
    return rows


def phase_means(root):
    for workload, suite, case, batches in CASES:
        directory = root / f"vldb2027-main5-{suite}" / case
        manifest = json.loads((directory / "complete.json").read_text())
        if manifest["dataset"] != case:
            raise ValueError(f"Dataset mismatch in {directory}/complete.json")
        phases = {}
        scans = {}
        for method in ("full-fused-pruned", "static-net-pruned"):
            prefix = f"{method}.profile"
            phases[method] = read_profile(directory / f"{prefix}.phases.csv", batches, manifest["files"])
            counts = read_profile(directory / f"{prefix}.scans.csv", batches, manifest["files"])
            scans[method] = sum(int(row["scanned_edges"]) for row in counts)
        regional = phases["full-fused-pruned"]
        global_counts = phases["static-net-pruned"]
        witness = mean(float(row["witness_us"]) for row in regional) / 1000
        discovery = mean(float(row["closure_us"]) for row in regional) / 1000
        count = mean(float(row["recount_us"]) for row in global_counts) / 1000
        regional_peel = mean(float(row["peel_us"]) for row in regional) / 1000
        global_peel = mean(float(row["peel_us"]) for row in global_counts) / 1000
        residual_share = 100 * scans["full-fused-pruned"] / scans["static-net-pruned"]
        yield workload, witness, discovery, count, regional_peel, global_peel, residual_share


def table_rows(means):
    lines = []
    for workload, witness, discovery, count, regional_peel, global_peel, residual_share in means:
        if workload == "SO 2011, weekly":
            lines.append(r"\midrule")
            lines.append(r"\multicolumn{6}{@{}l}{\emph{90-day retention}}\\")
        values = " & ".join(f"{value:,.2f}" for value in (witness, discovery, count))
        lines.append(f"{workload} & {values} & ${global_peel - regional_peel:.2f}$ & {residual_share:.2f}" + r"\\")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-root", type=Path, default=ROOT / ".build",
                        help="parent of the three vldb2027-main5-* result directories")
    parser.add_argument("--table", type=Path,
                        help="also verify the manuscript table (default without --emit: paper/sections/review-cost.tex)")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--emit-rows", action="store_true", help="print the verified TeX data rows")
    output.add_argument("--emit-balances", action="store_true", help="print the matched phase means and differences as CSV")
    args = parser.parse_args()
    means = list(phase_means(args.runs_root))
    expected = table_rows(means)
    table = args.table
    if table is None and not (args.emit_rows or args.emit_balances):
        table = ROOT / "paper/sections/review-cost.tex"
    if table is not None:
        source = table.read_text()
        start = source.index(r"\midrule", source.index(r"\label{tab:phase-costs}")) + len(r"\midrule")
        end = source.index(r"\bottomrule", start)
        if source[start:end].strip() != expected:
            raise ValueError(f"{table}: data rows differ from the recorded profiles")
    if args.emit_rows:
        print(expected)
    if args.emit_balances:
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow(("workload", "witness_ms", "discovery_ms", "global_count_ms",
                         "regional_peel_ms", "global_peel_ms", "extra_preparation_ms", "peel_saved_ms"))
        for workload, w, cr, cg, pr, pg, _ in means:
            writer.writerow((workload, w, cr, cg, pr, pg, w + cr - cg, pg - pr))
    if table is not None:
        print(f"Verified phase-cost table: {table}", file=sys.stderr)
    print("Computed phase costs and 9 peel-time differences from 36 verified profile files.", file=sys.stderr)


if __name__ == "__main__":
    main()
