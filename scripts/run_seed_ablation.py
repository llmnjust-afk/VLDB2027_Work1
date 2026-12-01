#!/usr/bin/env python3
"""Compare exact two-snapshot seeds and final-graph endpoint seeds."""

import argparse
import fcntl
from math import isfinite
import os
from pathlib import Path
from statistics import mean, stdev
import subprocess
import tempfile
from time import perf_counter

from compare_replay import csv_rows, digest
from compare_star_resident import audit_replay, run_logged, write_summary
from revision_experiments import BUILD, ROOT, load_json, machine, write_json, write_stream
from run_main5_matched_static import INPUT_KEYS, THREAD_ENV, recorded_files, registered_cases, source_hashes
from run_review_controls import FLAGS
from run_unified_dynamic import SCOPE, checkpoint_rows, first_batches, percentile


CASES = ("stackoverflow-b1d", "wikitalk-2007-w7d-b1d")
METHODS = ("fused-pruned", "fused-pruned-endpoints")
PROFILE_SCOPE = (
    "seed_us includes pre-update witness or endpoint collection and post-update construction "
    "of distinct live seeds; graph mutations, coalescing and closure expansion excluded"
)
FIXTURE_SEEDS = {METHODS[0]: (1, 0, 4, 0), METHODS[1]: (3, 0, 4, 0)}
FIXTURE_REGIONS = {METHODS[0]: (1, 0, 5, 0), METHODS[1]: (4, 0, 5, 0)}


def fixture(output):
    graph = output / "inputs/seed-fixture.graph"
    rows = "0 0\n1 1\n2 2\n3 3\n4 4\n0 1\n0 2\n1 2\n0 3\n0 4\n3 4\n"
    if graph.exists():
        if graph.read_text() != rows:
            raise ValueError(f"saved fixture graph differs from planned fixture: {graph}")
    else:
        graph.parent.mkdir(exist_ok=True)
        graph.write_text(rows)
    stream = output / "inputs/seed-fixture.stream"
    batches = [[b"D 0 1", b"D 0 2"], [b"I 0 1", b"D 0 1"],
               [b"I 0 1", b"I 0 2", b"D 0 3"], []]
    write_stream(stream, batches)
    return dict(dataset="seed-fixture", scope="fixture", graph=str(graph), stream=str(stream),
                graph_sha256=digest(graph), stream_sha256=digest(stream),
                batch_operations=[len(batch) for batch in batches])


def workloads(args, output):
    builtins = [case for case in args.cases if case == CASES[0]]
    prepared = [(CASES[1], BUILD / "vldb2027-main5-wikitalk-inputs", "7")] if CASES[1] in args.cases else []
    cases = registered_cases(builtins, prepared, output, False)
    for case in cases:
        if case["dataset"] == CASES[1] and (
            case["start_utc"], case["end_utc"], case["checkpoint_seconds"],
            len(case["batch_operations"]), sum(case["batch_operations"]),
        ) != (1167609600, 1172448000, 86400, 56, 507216):
            raise ValueError("WikiTalk input does not match its registered independent-domain replay")
    if args.smoke_only:
        return [fixture(output), *(first_batches(case, output) for case in cases)]
    return cases


def fingerprints():
    path = Path(__file__).resolve()
    return source_hashes(()) | {str(path.relative_to(ROOT)): digest(path)}


def setup(args, output, binary):
    identity, hardware = machine()
    cpu = identity["affinity"][0] if args.cpu is None else args.cpu
    if cpu not in identity["affinity"]:
        raise ValueError(f"CPU {cpu} is outside the allowed set {identity['affinity']}")
    os.sched_setaffinity(0, {cpu})
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("OMP_", "GOMP_", "KMP_"))} | THREAD_ENV
    plan = dict(machine=identity, cpu=cpu, threads=1, methods=list(METHODS),
                timer_scope=SCOPE, profile_scope=PROFILE_SCOPE,
                timing_replays=args.runs or (1 if args.smoke_only else 3),
                smoke_only=args.smoke_only, cases=workloads(args, output), sources=fingerprints(),
                flags=list(FLAGS), environment=THREAD_ENV,
                compiler=subprocess.check_output(["g++", "--version"], text=True, env=env).splitlines()[0])
    protocol = output / "protocol.json"
    if protocol.is_file():
        recorded = load_json(protocol)
        if {key: value for key, value in recorded.items() if key != "binary_sha256"} != plan:
            raise ValueError("inputs, host, source or timing protocol changed; choose a new --output")
        return recorded, env
    binary.parent.mkdir(exist_ok=True)
    run_logged(["g++", *FLAGS, "src/main.cpp", "-o", binary],
               binary.parent / "batchtruss.build.log", binary.parent / "batchtruss.build.stderr", env=env)
    if fingerprints() != plan["sources"]:
        raise ValueError("sources changed during compilation; retry with fresh --output")
    usage = subprocess.run([binary], capture_output=True, text=True, env=env).stderr
    if METHODS[1] not in usage or "--seed-csv" not in usage:
        raise ValueError("build does not expose the endpoint seed control and seed diagnostics")
    (output / "hardware.txt").write_text(hardware)
    plan["binary_sha256"] = digest(binary)
    write_json(protocol, plan)
    return plan, env


def replay(directory, case, method, tag, binary, env):
    prefix = directory / f"{method}.{tag}"
    command = [binary, "batch", "--ablate", method, "--threads", "1", "--runs", "1",
               "--graph", case["graph"], "--stream", case["stream"], "--dataset", case["dataset"],
               "--batch-csv", f"{prefix}.batches.csv"]
    command += ["--check-every", "1"] if tag == "verify" else ["--timing-only"]
    if tag == "profile":
        command += ["--phase-csv", f"{prefix}.phases.csv", "--seed-csv", f"{prefix}.seeds.csv"]
    wall = run_logged(command, Path(f"{prefix}.runs.csv"), Path(f"{prefix}.stderr"), env=env)
    print(f"{case['dataset']} {method} {tag}: {wall:.2f} s wall", flush=True)


def audit_batch(directory, case, method, tag):
    prefix = directory / f"{method}.{tag}"
    trace, latency = audit_replay(directory, method, tag, case["batch_operations"], tag == "verify")
    run, = csv_rows(Path(f"{prefix}.runs.csv"))
    if (run["dataset"], run["method"], run["ablate"]) != (case["dataset"], "batch", method):
        raise ValueError(f"{prefix}: replay workload or ablation differs from the protocol")
    rows = csv_rows(Path(f"{prefix}.batches.csv"))
    regions = [int(row["region_edges"]) for row in rows]
    if any(min(entry) < 0 or not 0 <= size <= entry[2]
           for entry, size in zip(trace, regions, strict=True)):
        raise ValueError(f"{prefix}: invalid mutation count or regional closure size")
    return trace, regions, latency, rows, run


def verify(directory, case):
    verified = {method: audit_batch(directory, case, method, "verify")[:2] for method in METHODS}
    exact_trace, exact_regions = verified[METHODS[0]]
    endpoints_trace, endpoints_regions = verified[METHODS[1]]
    if exact_trace != endpoints_trace or any(exact > endpoint for exact, endpoint in
                                             zip(exact_regions, endpoints_regions, strict=True)):
        raise ValueError(f"{directory}: net mutations or region containment disagree")
    checkpoints = checkpoint_rows(case)
    if checkpoints is not None:
        expected = [(int(row["net_deletions"]), int(row["net_insertions"]), int(row["active_edges"]))
                    for row in checkpoints]
        if exact_trace != expected:
            raise ValueError(f"{directory}: verification differs from prepared temporal checkpoints")
    return verified


def profile(directory, case, method, verified):
    prefix = directory / f"{method}.profile"
    trace, regions, latency, batches, _ = audit_batch(directory, case, method, "profile")
    if (trace, regions) != verified:
        raise ValueError(f"{prefix}: profile replay differs from verification")
    seeds = csv_rows(Path(f"{prefix}.seeds.csv"))
    phases = csv_rows(Path(f"{prefix}.phases.csv"))
    order = [("0", str(batch)) for batch in range(1, len(trace) + 1)]
    if any([(row["run"], row["batch"]) for row in rows] != order for rows in (seeds, phases)):
        raise ValueError(f"{prefix}: missing or out-of-order profile checkpoints")
    records = []
    for size, batch, seed, phase in zip(regions, batches, seeds, phases, strict=True):
        count, region_edges = int(seed["seed_edges"]), int(seed["region_edges"])
        seed_us, closure_us, peel_us = float(seed["seed_us"]), float(phase["closure_us"]), float(phase["peel_us"])
        if (not 0 <= count <= region_edges or region_edges != size
                or any(not isfinite(value) or value < 0 for value in (seed_us, closure_us, peel_us))):
            raise ValueError(f"{prefix}: invalid seed or phase diagnostics at batch {seed['batch']}")
        records.append(dict(
            dataset=case["dataset"], scope=case["scope"], method=method, batch=int(seed["batch"]),
            raw_ops=int(batch["raw_ops"]), active_edges=int(batch["final_m"]), seed_edges=count,
            region_edges=region_edges, seed_ms=seed_us / 1000, closure_ms=closure_us / 1000,
            peel_ms=peel_us / 1000, profiled_ms=float(batch["elapsed_us"]) / 1000,
        ))
    if case["scope"] == "fixture" and (
            tuple(row["seed_edges"] for row in records) != FIXTURE_SEEDS[method]
            or tuple(regions) != FIXTURE_REGIONS[method]):
        raise ValueError(f"{prefix}: synthetic deletion, cancellation or mixed-batch counts disagree")
    return records, latency


def summarize(directory, case, runs, verified):
    summaries, trials, profiles = [], [], []
    batch_means = {}
    for method in METHODS:
        trial_means, timings = [], []
        for repetition in range(runs):
            tag = f"timing.{repetition}"
            trace, regions, latency, rows, _ = audit_batch(directory, case, method, tag)
            if (trace, regions) != verified[method]:
                raise ValueError(f"{directory}/{method}: timing replay differs from verification")
            trial_means.append(latency)
            timings.append([float(row["elapsed_us"]) / 1000 for row in rows])
            trials.append(dict(dataset=case["dataset"], scope=case["scope"], method=method,
                               repetition=repetition, mean_ms_per_batch=latency))
        batch_means[method] = [mean(samples) for samples in zip(*timings, strict=True)]
        profile_rows, profile_latency = profile(directory, case, method, verified[method])
        profiles.append(profile_rows)
        summaries.append(dict(
            dataset=case["dataset"], scope=case["scope"], method=method, threads=1,
            batches=len(profile_rows), operations=sum(case["batch_operations"]), timing_replays=runs,
            mean_seed_edges=mean(row["seed_edges"] for row in profile_rows),
            mean_region_edges=mean(row["region_edges"] for row in profile_rows),
            mean_region_coverage=mean(row["region_edges"] / row["active_edges"]
                                      if row["active_edges"] else 0 for row in profile_rows),
            mean_seed_ms=mean(row["seed_ms"] for row in profile_rows),
            mean_closure_ms=mean(row["closure_ms"] for row in profile_rows),
            mean_peel_ms=mean(row["peel_ms"] for row in profile_rows),
            mean_profiled_ms_per_batch=profile_latency, mean_ms_per_batch=mean(trial_means),
            replay_mean_sd_ms=stdev(trial_means) if runs > 1 else "",
            pooled_p95_ms=percentile([value for trial in timings for value in trial], .95),
        ))
    pairs = []
    for exact, endpoint, exact_ms, endpoint_ms in zip(
            *profiles, batch_means[METHODS[0]], batch_means[METHODS[1]], strict=True):
        if exact["seed_edges"] > endpoint["seed_edges"]:
            raise ValueError(f"{directory}: endpoint seeds smaller at batch {exact['batch']}")
        pair = dict(dataset=case["dataset"], scope=case["scope"], batch=exact["batch"],
                    raw_ops=exact["raw_ops"], active_edges=exact["active_edges"])
        for label, row, latency in (("exact", exact, exact_ms), ("endpoints", endpoint, endpoint_ms)):
            for field in ("seed_edges", "region_edges", "seed_ms", "closure_ms", "peel_ms"):
                pair[f"{label}_{field}"] = row[field]
            pair[f"{label}_mean_ms_per_batch"] = latency
        pairs.append(pair)
    return summaries, trials, [row for group in profiles for row in group], pairs


def run_case(output, case, runs, binary, env, check_only):
    for key in INPUT_KEYS:
        if key in case and digest(Path(case[key])) != case[f"{key}_sha256"]:
            raise ValueError(f"{case['dataset']}: recorded {key} has changed")
    directory = output / case["dataset"]
    marker = directory / "complete.json"
    expected = dict(dataset=case["dataset"], methods=list(METHODS), timing_replays=runs)
    if marker.is_file() or check_only:
        if not marker.is_file():
            raise ValueError(f"{directory}: missing completion record")
        if load_json(marker) != (expected | {"files": recorded_files(directory)}):
            raise ValueError(f"{directory}: raw files or configuration differ from the completion record")
        result = summarize(directory, case, runs, verify(directory, case))
    else:
        if directory.exists():
            failed = output / "failed"
            failed.mkdir(exist_ok=True)
            archived = Path(tempfile.mkdtemp(prefix=f"{directory.name}.", dir=failed)) / directory.name
            directory.rename(archived)
            print(f"Archived incomplete seed ablation {archived}", flush=True)
        directory.mkdir()
        started = perf_counter()
        for method in METHODS:
            replay(directory, case, method, "verify", binary, env)
        verified = verify(directory, case)
        for repetition in range(runs):
            for method in METHODS if repetition % 2 == 0 else METHODS[::-1]:
                replay(directory, case, method, f"timing.{repetition}", binary, env)
        for method in METHODS:
            replay(directory, case, method, "profile", binary, env)
        result = summarize(directory, case, runs, verified)
        write_json(marker, expected | {"files": recorded_files(directory)})
        print(f"Finished {case['dataset']} in {perf_counter() - started:.1f} s wall", flush=True)
    print(f"AUDIT OK {case['dataset']}: {len(case['batch_operations'])} exact checkpoints; "
          f"{runs} timed replays per method", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--smoke-only", action="store_true", help="fixture and three complete batches of each workload")
    mode.add_argument("--check-only", action="store_true", help="audit completed output and regenerate CSV reports")
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(CASES))
    parser.add_argument("--runs", type=int, help="fresh timing processes per method (default: 3; smoke: 1)")
    parser.add_argument("--cpu", type=int, help="single logical CPU (default: first allowed)")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if (args.runs is not None and args.runs < 1) or len(set(args.cases)) != len(args.cases):
        parser.error("use positive --runs and distinct --cases")
    if args.check_only and args.output is None:
        parser.error("--check-only requires --output")
    name = "vldb2027-seed-ablation" + ("-smoke" if args.smoke_only else "")
    output = (args.output or BUILD / name).resolve()
    binary = output / "build/batchtruss"
    if not args.check_only:
        output.mkdir(parents=True, exist_ok=True)
    with (output / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan, env = (load_json(output / "protocol.json"), None) if args.check_only else setup(args, output, binary)
        runs = plan["timing_replays"]
        if (tuple(plan["methods"]) != METHODS or runs < 1 or plan["threads"] != 1 or not plan["cases"]
                or plan["timer_scope"] != SCOPE or plan["profile_scope"] != PROFILE_SCOPE
                or digest(binary) != plan["binary_sha256"]):
            raise ValueError("saved build or seed ablation protocol differs")
        print(f"Run directory: {output} | {plan['machine']['host']} | CPU {plan['cpu']}", flush=True)
        reports = {"summary.csv": [], "timing_replays.csv": [], "seed_profiles.csv": [], "paired_batches.csv": []}
        for case in plan["cases"]:
            for rows, result in zip(reports.values(), run_case(output, case, runs, binary, env, args.check_only), strict=True):
                rows.extend(result)
        for filename, rows in reports.items():
            write_summary(output, rows, filename=filename)
    print(f"ALL SEED ABLATION AUDITS OK: {output}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"ERROR: {error}") from error
