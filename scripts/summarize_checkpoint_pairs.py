"""Compare Fused-Pruned and the fastest full-graph or dynamic baseline by checkpoint."""
import argparse
import csv
import hashlib
import io
import json
from math import ceil
from pathlib import Path
from statistics import mean, median

METHOD = "full-fused-pruned"
BASELINES = {
    "static": "Static", "static-net": "Static-Net", "msp": "MSP",
    "static-pruned": "Static-Pruned", "static-net-pruned": "Static-Net-Pruned",
    "star-resident": "Star", "luo-edge": "Luo-Edge",
}
CASES = [
    ("matched", "amazon", "Amazon"),
    ("matched", "askubuntu-365d", "Ask Ubuntu"),
    ("matched", "stackoverflow-b1d", "SO 2015 daily"),
    ("matched", "stackoverflow-b14d", "SO 2015 14-day"),
    ("matched", "stackoverflow-2014-heldout-b1d", "SO 2014 daily"),
    ("matched", "stackoverflow-2014-heldout-b14d", "SO 2014 14-day"),
    ("wiki", "wikitalk-2007-w7d-b1d", "WikiTalk"),
    ("scale", "stackoverflow-2011-w90d-b7d", "SO 2011 weekly"),
    ("scale", "stackoverflow-2015-w90d-b7d", "SO 2015 weekly"),
]


def load_timings(case, method, hashes):
    timings = []
    for repetition in range(3):
        name = f"{method}.timing.{repetition}.batches.csv"
        data = (case / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != hashes[name]:
            raise ValueError(f"checksum mismatch for {case / name}")
        rows = list(csv.DictReader(io.StringIO(data.decode())))
        if [int(row["batch"]) for row in rows] != list(range(1, len(rows) + 1)):
            raise ValueError(f"unexpected batch order in {case / name}")
        timings.append([float(row["elapsed_us"]) / 1000 for row in rows])
    return timings


def summarize(root, case_id, label):
    case = root / case_id
    record = json.loads((case / "complete.json").read_text())
    if record["dataset"] != case_id or record["timing_replays"] != 3:
        raise ValueError(f"wrong replay protocol for {case_id}")
    with (root / "summary.csv").open() as infile:
        official = {r["method"]: r for r in csv.DictReader(infile) if r["dataset"] == case_id}
    series = {}
    means = {}
    for method in [METHOD, *BASELINES]:
        runs = load_timings(case, method, record["files"])
        meta = official[method]
        n = int(meta["verified_batches"])
        if not n or n != int(meta["batches"]) or any(len(run) != n for run in runs):
            raise ValueError(f"incomplete timing or verification for {case_id}/{method}")
        means[method] = mean(map(mean, runs))
        if abs(means[method] - float(meta["mean_ms_per_batch"])) > 1e-6:
            raise ValueError(f"raw mean differs from summary for {case_id}/{method}")
        series[method] = list(map(median, zip(*runs)))
    fastest = min(BASELINES, key=means.get)
    differences = sorted(b - f for b, f in zip(series[fastest], series[METHOD]))
    n = len(differences)
    return dict(dataset=case_id, label=label, baseline=BASELINES[fastest], checkpoints=n,
                fp_faster=sum(value > 0 for value in differences),
                ties=sum(value == 0 for value in differences),
                p25_ms=differences[ceil(0.25*n)-1], median_ms=median(differences),
                p75_ms=differences[ceil(0.75*n)-1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("matched", "wiki", "scale", "csv", "tex"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    rows = [summarize(getattr(args, key), case, label) for key, case, label in CASES]
    with args.csv.open("w") as outfile:
        writer = csv.DictWriter(outfile, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    lines = [r"\begin{table}[tb]\centering\footnotesize",
             r"\caption{Checkpoint variation against the fastest full-graph or resident dynamic baseline for each complete replay. A positive difference favors Fused-Pruned. The last two columns give the median and interquartile range in ms across checkpoints.}",
             r"\label{tab:checkpoint-pairs}",
             r"\setlength{\tabcolsep}{1.5pt}\begin{tabular*}{\columnwidth}{@{\extracolsep{\fill}}llrrr@{}}",
             r"\toprule Workload & Baseline & Wins/total & Median & Middle 50\% \\ \midrule"]
    for r in rows:
        interval = f"${r['p25_ms']:.1f},{r['p75_ms']:.1f}$"
        lines.append(f"{r['label']} & {r['baseline']} & {r['fp_faster']}/{r['checkpoints']} & "
                     f"${r['median_ms']:.1f}$ & {interval} " + r"\\")
    lines.extend([r"\bottomrule\end{tabular*}", r"\end{table}"])
    args.tex.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
