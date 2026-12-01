#!/usr/bin/env python3
"""Audit the Main5 long replays and Fused-Pruned thread sweep and write paper tables."""

import argparse
from pathlib import Path

from compare_replay import csv_rows, digest
from experiment_replays import audit_paired_case
from generate_main5_paper import METHODS, REPORTS, pct, table_row
from revision_experiments import BUILD, LATENCY_CLOCK, LATENCY_SCOPE, ROOT, load_json
from run_main5_matched_static import SCOPE, recorded_files, summarize, verify_case
from run_matched_threads import DATASETS, PRUNED_ONLY, THREADS, summarize as summarize_threads


# UTC start/end, operation count.
LONG_REPLAYS = {
    "stackoverflow-2011-w90d-b7d": (1309996800, 1314835200, 1_032_105),
    "stackoverflow-2015-w90d-b7d": (1441238400, 1446076800, 1_798_179),
}
SCALE_METHODS = ("full-fused-pruned", "static-net-pruned", "static-pruned", "msp")
DISPLAY_DATASETS = {"amazon": "Amazon", "wikivote": "WikiVote"}


def compare_report(report, rows):
    if csv_rows(report) != [{key: str(value) for key, value in row.items()} for row in rows]:
        raise ValueError(f"{report}: differs from the audited replay files")


def audit_scale(results, checkpoints):
    plan = load_json(results / "protocol.json")
    methods = plan["methods"]
    runs = plan["timing_replays"]
    if (tuple(methods) != METHODS or runs != 3 or plan["threads"] != 1
            or plan["cpu"] not in plan["machine"]["affinity"] or plan["timer_scope"] != SCOPE
            or plan["smoke_only"]
            or tuple(case["dataset"] for case in plan["cases"]) != tuple(LONG_REPLAYS)):
        raise ValueError(f"{results}: expected both complete one-CPU long replays")

    reports = ([], [], [])
    for case in plan["cases"]:
        name = case["dataset"]
        start, end, operations = LONG_REPLAYS[name]
        counts = case["batch_operations"]
        if (case["scope"], case["start_utc"], case["end_utc"], case["window_days"],
                case["checkpoint_seconds"], len(counts), sum(counts)) != (
                "temporal", start, end, 90, 604_800, 8, operations):
            raise ValueError(f"{name}: unexpected replay schedule or size")
        path = checkpoints / name / "checkpoints.csv" if checkpoints else Path(case["checkpoints"])
        if digest(path) != case["checkpoints_sha256"]:
            raise ValueError(f"{path}: checkpoint metadata differs from the recorded input hash")
        case = dict(case, checkpoints=str(path))
        directory = results / name
        expected = dict(dataset=name, methods=methods, timing_replays=runs,
                        files=recorded_files(directory))
        if load_json(directory / "complete.json") != expected:
            raise ValueError(f"{directory}: replay hashes differ from the completion record")
        rows = summarize(directory, case, methods, runs, verify_case(directory, case, methods))
        for report, additions in zip(reports, rows, strict=True):
            report.extend(additions)
    for name, rows in zip(REPORTS, reports, strict=True):
        compare_report(results / name, rows)
    return {(row["dataset"], row["method"]): row for row in reports[0]}


def audit_threads(results):
    plan = load_json(results / "protocol.json")
    methods = tuple(plan["methods"])
    runs = plan["timing_replays"]
    names = [f"{dataset}-t{threads}" for dataset in DATASETS for threads in THREADS]
    affinity = plan["affinity"]
    if (methods != PRUNED_ONLY or runs != 3 or plan["test_mode"]
            or plan["thread_budgets"] != list(THREADS) or list(plan["cases"]) != names
            or plan["separate_timing_processes"] is not True
            or len(affinity) != max(THREADS) or len(set(affinity)) != len(affinity)
            or not set(affinity) <= set(plan["machine"]["affinity"])
            or plan["clock"] != LATENCY_CLOCK or plan["timer_scope"] != LATENCY_SCOPE):
        raise ValueError(f"{results}: expected the complete Fused-Pruned-only thread sweep")
    rows = []
    for dataset in DATASETS:
        first = plan["cases"][f"{dataset}-t1"]
        if first["dataset"] != dataset or first["batch_operations"] != [1000] * 200:
            raise ValueError(f"{dataset}: unexpected dataset or stream length")
        verified = None
        for threads in THREADS:
            name = f"{dataset}-t{threads}"
            case = plan["cases"][name]
            if case != (first | {"threads": threads}):
                raise ValueError(f"{name}: input differs from the one-thread replay")
            directory = results / name
            verified = audit_paired_case(directory, case, methods, runs, expected_traces=verified)
            rows.extend(summarize_threads(directory, case, methods, runs))
    one_thread = {row["dataset"]: row["mean_ms_per_batch"] for row in rows if row["threads"] == 1}
    for row in rows:
        row["speedup_vs_one_thread"] = one_thread[row["dataset"]] / row["mean_ms_per_batch"]
    compare_report(results / "summary.csv", rows)
    return {(row["dataset"], row["threads"]): row for row in rows}


def long_scale_table(summary):
    lines = [
        "% Generated by scripts/generate_main5_followups_paper.py",
        r"\begin{table}[t]",
        r"\centering",
        r"\caption{Weekly Stack Overflow replays with 90-day retention over",
        r"56 days. Latencies are mean seconds per checkpoint over three",
        r"one-thread replays. Closure is the mean share of live edges.}",
        r"\label{tab:main5-long-scale}",
        r"\footnotesize",
        r"\setlength{\tabcolsep}{1.5pt}",
        r"\begin{tabular*}{\columnwidth}{@{\extracolsep{\fill}}lrrrrrr@{}}",
        r"\toprule",
        r"Year & \shortstack[r]{Edges\\(M)} & Closure & \shortstack[r]{Fused-\\Pruned}",
        r"& \shortstack[r]{Static-Net-\\Pruned} & \shortstack[r]{Static-\\Pruned} & MSP \\",
        r"\midrule",
    ]
    for dataset in LONG_REPLAYS:
        row = summary[dataset, "full-fused-pruned"]
        means = [summary[dataset, method]["mean_ms_per_batch"] for method in SCALE_METHODS]
        best = min(summary[dataset, method]["mean_ms_per_batch"] for method in METHODS)
        cells = [dataset.split("-")[1], f"{row['mean_active_edges'] / 1_000_000:.3f}",
                 pct(row["regional_mean_coverage"])]
        for value in means:
            number = f"{value / 1000:.3f}"
            cells.append(rf"\textbf{{{number}}}" if value == best else number)
        lines.append(table_row(cells))
    return "\n".join((*lines, r"\bottomrule", r"\end{tabular*}", r"\end{table}", ""))


def thread_table(summary):
    lines = [
        "% Generated by scripts/generate_main5_followups_paper.py",
        r"\begin{table}[t]",
        r"\centering",
        r"\caption{Fused-Pruned latency (ms/batch) by thread count. Each",
        r"setting uses three fresh processes replaying 200 batches. P95 pools",
        r"all 600 timings. Bold marks the lowest mean for each dataset.}",
        r"\label{tab:main5-fused-pruned-threads}",
        r"\footnotesize",
        r"\setlength{\tabcolsep}{1.5pt}",
        r"\begin{tabular*}{\columnwidth}{@{\extracolsep{\fill}}lrrrrrr@{}}",
        r"\toprule",
        r"& \multicolumn{2}{c}{1 thread} & \multicolumn{2}{c}{4 threads}",
        r"& \multicolumn{2}{c}{8 threads} \\",
        r"\cmidrule(lr){2-3}\cmidrule(lr){4-5}\cmidrule(l){6-7}",
        r"Dataset & Mean & P95 & Mean & P95 & Mean & P95 \\",
        r"\midrule",
    ]
    for dataset in DATASETS:
        rows = [summary[dataset, threads] for threads in THREADS]
        best = min(row["mean_ms_per_batch"] for row in rows)
        cells = [DISPLAY_DATASETS[dataset]]
        for row in rows:
            average = row["mean_ms_per_batch"]
            number = f"{average:.2f}"
            cells.extend([rf"\textbf{{{number}}}" if average == best else number,
                          f"{row['pooled_p95_ms']:.2f}"])
        lines.append(table_row(cells))
    return "\n".join((*lines, r"\bottomrule", r"\end{tabular*}", r"\end{table}", ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", type=Path, default=BUILD / "vldb2027-main5-scale")
    parser.add_argument("--threads", type=Path, default=BUILD / "vldb2027-fused-pruned-threads")
    parser.add_argument("--checkpoints", type=Path, help="archive containing <workload>/checkpoints.csv")
    parser.add_argument("--tables", type=Path, default=ROOT / "paper/tables")
    args = parser.parse_args()
    try:
        outputs = {
            "tab_main5_long_scale.tex": long_scale_table(audit_scale(args.scale, args.checkpoints)),
            "tab_main5_fused_pruned_threads.tex": thread_table(audit_threads(args.threads)),
        }
        args.tables.mkdir(parents=True, exist_ok=True)
        for name, contents in outputs.items():
            path = args.tables / name
            path.write_text(contents)
            print(f"Wrote {path}")
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"ERROR: {error}\n")


if __name__ == "__main__":
    main()
