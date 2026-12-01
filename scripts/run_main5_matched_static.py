#!/usr/bin/env python3
"""Audit matched full-graph and regional truss replays on registered workloads."""

import argparse
import fcntl
import math
import os
from pathlib import Path
from statistics import mean, stdev
import subprocess
import tempfile
from time import perf_counter

from compare_replay import csv_rows, digest
from compare_star_resident import audit_replay, run_logged, write_summary
from revision_experiments import BUILD, ROOT, load_json, machine, write_json
from run_adaptive_comparison import operation_digest
from run_review_controls import FLAGS
from run_unified_dynamic import (
    SCOPE, checkpoint_rows, configured_cases, fingerprint, first_batches, percentile, replay,
    switch_fixture,
)

CASES = (
    "stackoverflow-b1d", "stackoverflow-b14d", "amazon", "askubuntu-365d",
    "stackoverflow-2014-heldout-b1d", "stackoverflow-2014-heldout-b14d",
)
CORE = ("static", "static-net", "static-pruned", "static-net-pruned", "full-fused", "full-fused-pruned")
REGIONAL = {"full-fused": "fused", "full-fused-pruned": "fused-pruned"}
DYNAMIC = ("star-resident", "luo-edge")
ORDERED = {"static", "static-pruned", "msp"}
UNPRUNED = {"static", "static-net", "full-fused"}
PHASES = ("coalesce_us", "witness_us", "apply_us", "closure_us", "recount_us", "peel_us")
INPUT_KEYS = ("graph", "stream", "checkpoints", "source_stream", "input_manifest")
THREAD_ENV = {"OMP_NUM_THREADS": "1", "OMP_DYNAMIC": "FALSE", "OMP_THREAD_LIMIT": "1", "LC_ALL": "C"}


def registered_cases(names, extra_cases, output, smoke):
    builtins = [name for name in names if "-2014-heldout-" not in name]
    archive = BUILD / "vldb2027-main3-adaptive-online" / "prepared"
    prepared = [(name, archive / name.replace("heldout", "test"), "7")
                for name in names if name not in builtins]
    options = argparse.Namespace(cases=builtins, prepared=[*prepared, *extra_cases], smoke_only=False)
    cases = {case["dataset"]: case for case in configured_cases(options, output)}
    heldout = [cases[name] for name in CASES[-2:] if name in names]
    if len(heldout) == 2:
        daily, fortnightly = heldout
        if (daily["graph_sha256"] != fortnightly["graph_sha256"]
                or operation_digest(Path(daily["stream"])) != operation_digest(Path(fortnightly["stream"]))):
            raise ValueError("2014 holdout schedules do not share an initial graph and ordered events")
    ordered = [cases[name] for name in names] + [cases[name] for name, _, _ in extra_cases]
    if smoke:
        prefixes = [first_batches(dict(case, batch_operations=case["batch_operations"][:1]), output)
                    for case in ordered]
        return [switch_fixture(output), *prefixes]
    return ordered


def msp_source(args):
    checksums = args.msp_source_checksums or ROOT / "provenance/msp-measured-source.sha256"
    return args.msp_root.resolve(), checksums.resolve()


def source_hashes(methods):
    files = [Path(__file__), ROOT / "Makefile", ROOT / "scripts/summarize_replay.py", ROOT / "src/msp_baseline.cpp"]
    if "star-resident" in methods:
        files.extend(path for path in (ROOT / "baselines/star-resident").rglob("*") if path.is_file())
    return fingerprint() | {str(path.relative_to(ROOT)): digest(path) for path in files}


def build(output, plan, env):
    directory = output / "build"
    directory.mkdir(exist_ok=True)
    print(f"Building matched replay tools in {directory}", flush=True)
    if "msp" in plan["methods"]:
        # Build in a fresh directory so no previous MSP objects or root binaries are used.
        source = Path(tempfile.mkdtemp(prefix="msp.", dir=directory))
        (source / "Makefile").symlink_to(ROOT / "Makefile")
        (source / "src").symlink_to(ROOT / "src", target_is_directory=True)
        compiler = [
            "make", "-C", source, "CXX=g++", "CC=gcc", "CXXFLAGS=" + " ".join(FLAGS),
            f"MSP={plan['msp_source']}", "batchtruss-msp",
        ]
    else:
        compiler = ["g++", *FLAGS, "src/main.cpp", "-o", directory / "full"]
    run_logged(compiler, directory / "full.build.log", directory / "full.build.stderr", env=env)
    if "msp" in plan["methods"]:
        (source / "batchtruss-msp").replace(directory / "full")
    if "star-resident" in plan["methods"]:
        run_logged(
            ["python3", "-B", "scripts/build_star_resident.py", "--star-root", plan["star_root"],
             "--output", directory, "--cxx", "g++"],
            directory / "star-resident.build.log", directory / "star-resident.build.stderr", env=env,
        )
        run_logged(
            ["g++", *FLAGS, "src/luo_edge_replay.cpp", "-o", directory / "luo-edge"],
            directory / "luo-edge.build.log", directory / "luo-edge.build.stderr", env=env,
        )
    help_text = subprocess.run([directory / "full"], env=env, capture_output=True, text=True).stderr
    if any(mode not in help_text for mode in ("static-pruned", "static-net-pruned", "fused-pruned")):
        raise ValueError("build does not advertise the main5 matched controls")


def binary_paths(output, methods):
    return {method: output / "build" / method for method in ("full", *DYNAMIC)
            if method == "full" or method in methods}


def setup(args, output):
    identity, hardware = machine()
    cpu = args.cpu if args.cpu is not None else identity["affinity"][0]
    if cpu not in identity["affinity"]:
        raise ValueError(f"CPU {cpu} is outside the allowed set {identity['affinity']}")
    os.sched_setaffinity(0, {cpu})
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("OMP_", "GOMP_", "KMP_"))} | THREAD_ENV
    methods = list(CORE)
    if args.include_dynamic:
        methods.extend(DYNAMIC)
    if args.include_msp:
        methods.append("msp")
    plan = dict(
        machine=identity, cpu=cpu, threads=1, methods=methods, timer_scope=SCOPE,
        timing_replays=args.runs or (1 if args.smoke_only else 3), smoke_only=args.smoke_only,
        cases=registered_cases(args.cases, args.prepared, output, args.smoke_only),
        sources=source_hashes(methods), flags=list(FLAGS), environment=THREAD_ENV,
        compiler=subprocess.check_output(["g++", "--version"], text=True, env=env).splitlines()[0],
    )
    if args.include_dynamic:
        plan["star_root"] = str(args.star_root.resolve())
    if args.include_msp:
        source, checksums = msp_source(args)
        subprocess.run(["sha256sum", "--check", "--strict", "--quiet", checksums],
                       cwd=source, check=True, env=env)
        plan.update(msp_source=str(source), msp_source_checksums=str(checksums),
                    msp_source_checksums_sha256=digest(checksums),
                    c_compiler=subprocess.check_output(["gcc", "--version"], text=True, env=env).splitlines()[0])
    protocol = output / "protocol.json"
    if protocol.is_file():
        recorded = load_json(protocol)
        if {key: value for key, value in recorded.items() if key != "binary_sha256"} != plan:
            raise ValueError("inputs, host, source or timing protocol changed; choose a new --output")
        return recorded, env
    build(output, plan, env)
    if source_hashes(methods) != plan["sources"]:
        raise ValueError("sources changed during compilation; retry with fresh --output")
    (output / "hardware.txt").write_text(hardware)
    plan["binary_sha256"] = {method: digest(path) for method, path in binary_paths(output, methods).items()}
    write_json(protocol, plan)
    return plan, env


def audit_batch_logs(directory, case, method, tag):
    prefix = directory / f"{method}.{tag}"
    trace, latency = audit_replay(directory, method, tag, case["batch_operations"], tag == "verify")
    run, = csv_rows(Path(f"{prefix}.runs.csv"))
    expected = ("batch", REGIONAL[method]) if method in REGIONAL else (method, "-")
    if run["dataset"] != case["dataset"] or (run["method"], run.get("ablate", "-")) != expected:
        raise ValueError(f"{prefix}: workload or method disagrees with the protocol")
    batches = csv_rows(Path(f"{prefix}.batches.csv"))
    if any(min(entry) < 0 for entry in trace):
        raise ValueError(f"{prefix}: negative mutation or active-edge count")
    regions = [int(row["region_edges"]) for row in batches] if method in REGIONAL else []
    if regions and any(not 0 <= region <= entry[2] for region, entry in zip(regions, trace, strict=True)):
        raise ValueError(f"{prefix}: invalid regional closure size")
    return trace, regions, latency, batches, run


def verify_case(directory, case, methods):
    verified = {method: audit_batch_logs(directory, case, method, "verify") for method in methods}
    checkpoints = checkpoint_rows(case)
    if checkpoints is None:
        oracle = {"ordered": verified["static"][0], "net": verified["static-net"][0]}
    else:
        oracle = {
            scope: [(int(row[f"{scope}_deletions"]), int(row[f"{scope}_insertions"]),
                     int(row["active_edges"])) for row in checkpoints] for scope in ("ordered", "net")
        }
    for method, entries in verified.items():
        scope = "ordered" if method in ORDERED else "net"
        if entries[0] != oracle[scope]:
            raise ValueError(f"{directory}/{method}: mutations or active edges differ at a checkpoint")
    if ([entry[2] for entry in oracle["ordered"]] != [entry[2] for entry in oracle["net"]]
            or verified["full-fused"][1] != verified["full-fused-pruned"][1]):
        raise ValueError(f"{directory}: ordered/net or regional controls disagree")
    return verified


def profile(directory, case, method, verified):
    prefix = directory / f"{method}.profile"
    trace, regions, latency, batches, _ = audit_batch_logs(directory, case, method, "profile")
    if (trace, regions) != verified[:2]:
        raise ValueError(f"{prefix}: profile disagrees with verified replay")
    phases = csv_rows(Path(f"{prefix}.phases.csv"))
    scans = csv_rows(Path(f"{prefix}.scans.csv"))
    order = [("0", str(batch)) for batch in range(1, len(trace) + 1)]
    if any([(row["run"], row["batch"]) for row in rows] != order for rows in (phases, scans)):
        raise ValueError(f"{prefix}: incomplete phase or scan trace")
    certified_count = scanned_count = degree_count = 0
    for index, row in enumerate(scans):
        expected = regions[index] if method in REGIONAL else trace[index][2]
        region, certified, scanned, degree_sum = (
            int(row[key]) for key in ("region_edges", "certified_edges", "scanned_edges", "scan_degree_sum")
        )
        if (region != expected or int(batches[index]["region_edges"]) != expected
                or min(certified, scanned, degree_sum) < 0 or certified + scanned != region
                or (method in UNPRUNED and certified) or (not scanned and degree_sum)):
            raise ValueError(f"{prefix}: inconsistent peel scan counts in batch {index + 1}")
        certified_count += certified
        scanned_count += scanned
        degree_count += degree_sum
    result = dict(dataset=case["dataset"], scope=case["scope"], method=method, batches=len(trace),
                  mean_instrumented_ms_per_batch=latency)
    for field in PHASES:
        samples = [float(row[field]) for row in phases]
        if any(not math.isfinite(value) or value < 0 for value in samples):
            raise ValueError(f"{prefix}: invalid {field} values")
        result[f"mean_{field.removesuffix('_us')}_ms"] = mean(samples) / 1000
    return result | dict(certified_edges=certified_count, scanned_edges=scanned_count, scan_degree_sum=degree_count)


def summarize(directory, case, methods, runs, verified):
    totals, details = [], []
    for method in methods:
        trace, regions = verified[method][:2]
        trials, latencies = [], []
        for trial in range(runs):
            observed, sizes, latency, batches, raw = audit_batch_logs(directory, case, method, f"timing.{trial}")
            if (trace, regions) != (observed, sizes):
                raise ValueError(f"{directory}/{method}: timing replay disagrees with verification")
            build_s, rss = float(raw["build_s"]), int(raw["rss_mb"])
            if not math.isfinite(build_s) or build_s < 0 or rss <= 0:
                raise ValueError(f"{directory}/{method}: invalid startup time or peak process RSS")
            latencies.extend(float(row["elapsed_us"]) / 1000 for row in batches)
            maintenance = latency * len(batches) / 1000
            trials.append(dict(
                dataset=case["dataset"], scope=case["scope"], method=method, repetition=trial,
                mean_ms_per_batch=latency, maintenance_s=maintenance, build_s=build_s,
                build_plus_maintenance_s=build_s + maintenance, peak_process_rss_mib=rss,
            ))
        details.extend(trials)
        means = [row["mean_ms_per_batch"] for row in trials]
        coverages = [size / entry[2] if entry[2] else 0
                     for size, entry in zip(verified["full-fused"][1], trace, strict=True)]
        totals.append(dict(
            dataset=case["dataset"], scope=case["scope"], method=method,
            status="verified", threads=1, batches=len(trace), verified_batches=len(trace),
            operations=sum(case["batch_operations"]), timing_replays=runs,
            window_days=case.get("window_days", ""), checkpoint_seconds=case.get("checkpoint_seconds", ""),
            mean_active_edges=mean(entry[2] for entry in trace), regional_mean_coverage=mean(coverages),
            mean_ms_per_batch=mean(means), replay_mean_sd_ms=stdev(means) if runs > 1 else "",
            pooled_p95_ms=percentile(latencies, .95), pooled_p99_ms=percentile(latencies, .99),
            mean_maintenance_s=mean(row["maintenance_s"] for row in trials),
            mean_build_s=mean(row["build_s"] for row in trials),
            mean_build_plus_maintenance_s=mean(row["build_plus_maintenance_s"] for row in trials),
            peak_process_rss_mib=max(row["peak_process_rss_mib"] for row in trials),
        ))
    return totals, details, [profile(directory, case, method, verified[method]) for method in CORE]


def recorded_files(directory):
    return {path.name: digest(path) for path in sorted(directory.iterdir())
            if path.is_file() and path.name != "complete.json"}


def validate_case(output, case, methods, runs, binaries, env, check_only):
    for key in INPUT_KEYS:
        if key in case and digest(Path(case[key])) != case[f"{key}_sha256"]:
            raise ValueError(f"{case['dataset']}: recorded {key} changed")
    directory = output / case["dataset"]
    marker = directory / "complete.json"
    expected = dict(dataset=case["dataset"], methods=methods, timing_replays=runs)
    if marker.is_file() or check_only:
        if not marker.is_file():
            raise ValueError(f"{directory}: missing completion record")
        if load_json(marker) != (expected | {"files": recorded_files(directory)}):
            raise ValueError(f"{directory}: raw files or configuration disagree with the completion record")
        result = summarize(directory, case, methods, runs, verify_case(directory, case, methods))
    else:
        if directory.exists():
            failed = output / "failed"
            failed.mkdir(exist_ok=True)
            archived = Path(tempfile.mkdtemp(prefix=f"{directory.name}.", dir=failed)) / directory.name
            directory.rename(archived)
            print(f"Archived incomplete attempt {archived}", flush=True)
        directory.mkdir()
        started = perf_counter()
        for method in methods:
            replay(directory, case, method, "verify", binaries, env)
        verified = verify_case(directory, case, methods)
        for trial in range(runs):
            offset = trial % len(methods)
            for method in methods[offset:] + methods[:offset]:
                replay(directory, case, method, f"timing.{trial}", binaries, env)
        for method in CORE:
            replay(directory, case, method, "profile", binaries, env)
        result = summarize(directory, case, methods, runs, verified)
        write_json(marker, expected | {"files": recorded_files(directory)})
        print(f"Finished {case['dataset']} in {perf_counter() - started:.1f} s wall", flush=True)
    print(f"AUDIT OK {case['dataset']}: {len(case['batch_operations'])} exact checkpoints; "
          f"{runs} timed replays per method", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--smoke-only", action="store_true", help="fixture and one complete batch of each selected case")
    mode.add_argument("--check-only", action="store_true", help="audit completed output and regenerate report CSVs")
    parser.add_argument("--cases", nargs="+", choices=CASES,
                        help="frozen workloads (default: all six when no --prepared is supplied)")
    parser.add_argument("--prepared", nargs=3, action="append", default=[],
                        metavar=("NAME", "INPUT_ROOT", "WINDOW_DAYS"),
                        help="add a manifest-verified temporal stream")
    parser.add_argument("--include-dynamic", action="store_true", help="also measure resident Star and Luo-Edge")
    parser.add_argument("--include-msp", action="store_true", help="also measure audited upstream MSP")
    parser.add_argument("--star-root", type=Path, default=BUILD / "TrussMaintenance")
    parser.add_argument("--msp-root", type=Path, default=ROOT / "baselines/AccTrussDecomposition/msp")
    parser.add_argument("--msp-source-checksums", type=Path)
    parser.add_argument("--runs", type=int, help="fresh timing processes per method (default: 3; smoke: 1)")
    parser.add_argument("--cpu", type=int, help="single logical CPU (default: first allowed)")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.cases is None:
        args.cases = () if args.prepared else CASES
    if (args.runs is not None and args.runs < 1) or len(set(args.cases)) != len(args.cases):
        parser.error("use positive --runs and distinct --cases")
    if args.check_only and args.output is None:
        parser.error("--check-only requires --output")
    default_name = "vldb2027-main5-matched-static" + ("-smoke" if args.smoke_only else "")
    output = (args.output or BUILD / default_name).resolve()
    if not args.check_only:
        output.mkdir(parents=True, exist_ok=True)
    with (output / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan, env = (load_json(output / "protocol.json"), None) if args.check_only else setup(args, output)
        methods, runs = plan["methods"], plan["timing_replays"]
        binaries = binary_paths(output, methods)
        if (tuple(methods) not in (CORE, (*CORE, "msp"), (*CORE, *DYNAMIC), (*CORE, *DYNAMIC, "msp"))
                or runs < 1 or plan["threads"] != 1 or plan["timer_scope"] != SCOPE or not plan["cases"]
                or {method: digest(path) for method, path in binaries.items()} != plan["binary_sha256"]):
            raise ValueError("saved build or comparison protocol differs")
        print(f"Run directory: {output} | {plan['machine']['host']} | CPU {plan['cpu']}", flush=True)
        summary, replays, profiles = [], [], []
        for case in plan["cases"]:
            rows, trials, phases = validate_case(output, case, methods, runs, binaries, env, args.check_only)
            summary.extend(rows)
            replays.extend(trials)
            profiles.extend(phases)
        write_summary(output, summary)
        write_summary(output, replays, filename="timing_replays.csv")
        write_summary(output, profiles, filename="pruning_profile.csv")
    print(f"REPORT {output / 'summary.csv'}", flush=True)
    print(f"ALL MATCHED STATIC AUDITS OK: {output}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"ERROR: {error}")
