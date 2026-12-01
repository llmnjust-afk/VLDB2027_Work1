#!/usr/bin/env python3
"""Re-audit the formal Main5 replay logs and regenerate Tables 3, 12, and 13."""

import argparse
from pathlib import Path
from statistics import mean, stdev

from compare_replay import csv_rows, digest
from revision_experiments import BUILD, ROOT, load_json
from run_main5_matched_static import CORE, DYNAMIC, SCOPE, recorded_files, summarize, verify_case
from run_unified_dynamic import checkpoint_rows


METHODS = (*CORE, *DYNAMIC, "msp")
TABLE_ORDER = (*CORE[:4], "msp", *CORE[4:], *DYNAMIC)
LABELS = {
    "static-pruned": "Static-Pruned",
    "static-net-pruned": "Static-Net-Pruned",
    "full-fused-pruned": "Fused-Pruned",
    "star-resident": "Resident Star",
    "luo-edge": "Luo-Edge",
    "msp": "MSP",
}
GROUPS = (
    ("Generated updates", (("amazon", "Amazon"),)),
    ("Timestamp replays", (
        ("askubuntu-365d", "Ask Ubuntu, daily"),
        ("stackoverflow-b1d", "Stack Overflow 2015, daily"),
        ("stackoverflow-b14d", "Stack Overflow 2015, 14-day"),
        ("stackoverflow-2014-heldout-b1d", "Stack Overflow 2014, daily"),
        ("stackoverflow-2014-heldout-b14d", "Stack Overflow 2014, 14-day"),
    )),
)
REPORTS = ("summary.csv", "timing_replays.csv", "pruning_profile.csv")
CADENCES = ("stackoverflow-b1d", "stackoverflow-b14d")
DAILY = ("stackoverflow-b1d", "stackoverflow-2014-heldout-b1d")
# Scope, retention days, checkpoint days, checkpoints, and ordered operations.
WORKLOADS = {
    "amazon": ("full", None, None, 200, 200_000),
    "askubuntu-365d": ("temporal", 365, 1, 28, 14_499),
    "stackoverflow-b1d": ("temporal", 7, 1, 112, 3_706_570),
    "stackoverflow-b14d": ("temporal", 7, 14, 8, 3_706_570),
    "stackoverflow-2014-heldout-b1d": ("temporal", 7, 1, 168, 5_085_642),
    "stackoverflow-2014-heldout-b14d": ("temporal", 7, 14, 12, 5_085_642),
}


def audit(results, checkpoint_archive):
    plan = load_json(results / "protocol.json")
    runs = plan["timing_replays"]
    methods = plan["methods"]
    if (tuple(methods) != METHODS or runs != 3 or plan["threads"] != 1
            or plan["cpu"] not in plan["machine"]["affinity"]
            or plan["timer_scope"] != SCOPE or plan["smoke_only"]):
        raise ValueError(f"{results}: expected the complete matched single-CPU experiment")
    cases = {case["dataset"]: case for case in plan["cases"]}
    if len(plan["cases"]) != len(WORKLOADS) or cases.keys() != WORKLOADS.keys():
        raise ValueError(f"{results}: workloads differ from the manuscript protocol")
    for daily, fortnightly in (CADENCES, ("stackoverflow-2014-heldout-b1d",
                                          "stackoverflow-2014-heldout-b14d")):
        for key in ("graph_sha256", "start_utc", "end_utc", "raw_sha256"):
            if cases[daily][key] != cases[fortnightly][key]:
                raise ValueError(f"{daily} and {fortnightly} differ in {key}")

    all_rows = [[] for _ in REPORTS]
    checkpoints = {}
    for name, case in cases.items():
        scope, retention, cadence, batches, operations = WORKLOADS[name]
        counts = case["batch_operations"]
        cadence_s = cadence * 86_400 if cadence else None
        if (case["scope"], case.get("window_days"), case.get("checkpoint_seconds"),
            len(counts), sum(counts)) != (scope, retention, cadence_s, batches, operations):
            raise ValueError(f"{name}: unexpected replay size or schedule")
        if cadence:
            path = (checkpoint_archive / name / "checkpoints.csv" if checkpoint_archive
                    else Path(case["checkpoints"]))
            if digest(path) != case["checkpoints_sha256"]:
                raise ValueError(f"{path}: checkpoint archive differs from the experiment input")
            case = dict(case, checkpoints=str(path))
            checkpoints[name] = checkpoint_rows(case)

        directory = results / name
        expected = dict(dataset=name, methods=methods, timing_replays=runs, files=recorded_files(directory))
        if load_json(directory / "complete.json") != expected:
            raise ValueError(f"{directory}: replay files differ from the completion record")
        computed = summarize(directory, case, methods, runs, verify_case(directory, case, methods))
        for collected, rows in zip(all_rows, computed, strict=True):
            collected.extend(rows)
    for name, rows in zip(REPORTS, all_rows, strict=True):
        if csv_rows(results / name) != [{key: str(value) for key, value in row.items()} for row in rows]:
            raise ValueError(f"{results / name}: differs from the audited replay files")
    summary = {(row["dataset"], row["method"]): row for row in all_rows[0]}
    replays = {(dataset, method): [] for dataset, method in summary}
    for row in all_rows[1]:
        replays[row["dataset"], row["method"]].append(row["maintenance_s"])
    return summary, replays, checkpoints


def pct(share):
    return f"{share:.2%}".replace("%", r"\%")


def table_row(cells):
    return " & ".join(cells) + r" \\"


def main_table(summary, *, groups=GROUPS, seven_day_replays="Stack Overflow"):
    lines = [
        "% Generated by scripts/generate_main5_paper.py",
        r"\begin{table*}[t]",
        r"\centering",
        r"\caption{Mean maintenance time in ms per checkpoint over three complete replays",
        r"per method on one pinned logical CPU. Closure is the mean fraction of",
        rf"live edges in Fused-Pruned's region. Retention is 7 days for {seven_day_replays}",
        r"and 365 days for Ask Ubuntu. Bold marks the lowest mean in each row.}",
        r"\label{tab:main-results}",
        r"\small",
        r"\setlength{\tabcolsep}{1.5pt}",
        r"\begin{tabular*}{\textwidth}{@{\extracolsep{\fill}}lrrrrrrrrrrrr@{}}",
        r"\toprule",
        r" & & & & \multicolumn{5}{c}{Whole-graph recomputation}"
        r" & \multicolumn{2}{c}{Regional} & \multicolumn{2}{c}{Resident dynamic} \\",
        r"\cmidrule(lr){5-9}\cmidrule(lr){10-11}\cmidrule(l){12-13}",
        r"Workload & Batches & Events & Closure & Static & Static-Net"
        r" & \shortstack[r]{Static-\\Pruned} & \shortstack[r]{Static-Net-\\Pruned} & MSP & Fused"
        r" & \shortstack[r]{Fused-\\Pruned} & Star & Luo-Edge \\",
    ]
    for heading, members in groups:
        lines.extend((r"\midrule", rf"\multicolumn{{13}}{{@{{}}l}}{{\emph{{{heading}}}}} \\"))
        for dataset, label in members:
            row = summary[dataset, "full-fused-pruned"]
            cells = [label, f"{row['batches']:,}", f"{row['operations']:,}",
                     pct(row["regional_mean_coverage"])]
            means = [summary[dataset, method]["mean_ms_per_batch"] for method in TABLE_ORDER]
            for value in means:
                number = f"{value:,.2f}"
                cells.append(rf"\textbf{{{number}}}" if value == min(means) else number)
            lines.append(table_row(cells))
    return "\n".join((*lines, r"\bottomrule", r"\end{tabular*}", r"\end{table*}", ""))


def net_cancellation(rows):
    ordered = sum(int(row["operations"]) for row in rows)
    net = sum(int(row["net_insertions"]) + int(row["net_deletions"]) for row in rows)
    return pct(1 - net / ordered)


def cadence_table(summary, replays, checkpoints):
    rows = [summary[dataset, "full-fused-pruned"] for dataset in CADENCES]
    best = {dataset: min(mean(replays[dataset, method]) for method in METHODS)
            for dataset in CADENCES}
    lines = [
        "% Generated by scripts/generate_main5_paper.py",
        r"\begin{table*}[t]",
        r"\noindent\begin{minipage}[t]{\columnwidth}",
        r"\centering",
        r"\caption{Stack Overflow over 112 days at two cadences.",
        r"Total maintenance time is in seconds (mean $\pm$ sample SD",
        r"over three replays). Bold marks the lowest mean.}",
        r"\label{tab:checkpoint-cadence}",
        r"\footnotesize",
        r"\setlength{\tabcolsep}{2pt}",
        r"\begin{tabular*}{\columnwidth}{@{\extracolsep{\fill}}lrr@{}}",
        r"\toprule",
        r" & Daily & Every 14 days \\",
        r"\midrule",
        table_row(["Checkpoints", *(str(row["batches"]) for row in rows)]),
        table_row(["Net cancellation", *(net_cancellation(checkpoints[name]) for name in CADENCES)]),
        table_row(["Mean closure share", *(pct(row["regional_mean_coverage"]) for row in rows)]),
        r"\midrule",
    ]
    for method, label in LABELS.items():
        cells = [label]
        for dataset in CADENCES:
            durations = replays[dataset, method]
            center = mean(durations)
            number = f"{center:.2f}"
            if center == best[dataset]:
                number = rf"\mathbf{{{number}}}"
            cells.append("$" + rf"{number} \pm {stdev(durations):.2f}" + "$")
        lines.append(table_row(cells))
    return "\n".join((*lines, r"\bottomrule", r"\end{tabular*}",
                      r"\end{minipage}\hfill", r"\begin{minipage}[t]{\columnwidth}",
                      r"\input{tables/tab_main5_resources}", r"\end{minipage}", r"\end{table*}", ""))


def resource_table(summary):
    lines = [
        "% Generated by scripts/generate_main5_paper.py",
        r"\centering",
        r"\caption{Daily Stack Overflow replays. P95 pools checkpoint times",
        r"in ms, and RSS is peak process memory in MiB. Total averages",
        r"construction plus maintenance time in seconds over three replays.}",
        r"\label{tab:main4-heldout}",
        r"\footnotesize",
        r"\setlength{\tabcolsep}{1.5pt}",
        r"\begin{tabular*}{\columnwidth}{@{\extracolsep{\fill}}lrrrrrr@{}}",
        r"\toprule",
        r" & \multicolumn{3}{c}{2015 (112 days)} & \multicolumn{3}{c}{2014 (168 days)} \\",
        r"\cmidrule(lr){2-4}\cmidrule(l){5-7}",
        r"Method & P95 & RSS & Total & P95 & RSS & Total \\",
        r"\midrule",
    ]
    for method, label in LABELS.items():
        cells = [label]
        for dataset in DAILY:
            row = summary[dataset, method]
            cells.extend([f"{row['pooled_p95_ms']:.2f}", str(row["peak_process_rss_mib"]),
                          f"{row['mean_build_plus_maintenance_s']:.2f}"])
        lines.append(table_row(cells))
    return "\n".join((*lines, r"\bottomrule", r"\end{tabular*}", ""))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=BUILD / "vldb2027-main5-matched-static")
    parser.add_argument("--tables", type=Path, default=ROOT / "paper/tables")
    parser.add_argument("--checkpoints", type=Path, help="archive containing <workload>/checkpoints.csv")
    args = parser.parse_args()
    summary, replays, checkpoints = audit(args.results, args.checkpoints)
    outputs = {
        "tab_main5_matched_static.tex": main_table(summary),
        "tab_main5_checkpoint_cadence.tex": cadence_table(summary, replays, checkpoints),
        "tab_main5_resources.tex": resource_table(summary),
    }
    args.tables.mkdir(parents=True, exist_ok=True)
    for name, contents in outputs.items():
        (args.tables / name).write_text(contents)
        print(f"Wrote {args.tables / name}")


if __name__ == "__main__":
    main()
