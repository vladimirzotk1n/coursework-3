import argparse
import csv
import platform
import random
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from common import (
    ALGORITHMS,
    ROOT,
    configured_maps,
    load_json,
    read_scenarios,
    save_json,
    select_tasks,
    sha256,
    write_queries,
)


def run(config_path, output, resume=False):
    config = load_json(config_path)
    output = Path(output).resolve()
    binary = ROOT / "build/pathbench"
    if not binary.exists():
        raise ValueError("Compile first: make")
    algorithms = config.get("algorithms", ALGORITHMS)
    if len(set(algorithms)) != len(algorithms) or set(algorithms) - set(ALGORITHMS):
        raise ValueError("Duplicate or unknown algorithms")
    if config.get("repeats", 3) < 1 or config.get("warmup_passes", 1) < 0:
        raise ValueError("Invalid repetition/warmup count")
    entries = configured_maps(config)
    if (output / "metadata.json").exists() and not resume:
        raise ValueError(
            "Output already exists; choose a new directory or use --resume"
        )
    for folder in ("queries", "raw", "logs", "paths"):
        (output / folder).mkdir(parents=True, exist_ok=True)
    compiler = subprocess.run(["c++", "--version"], capture_output=True, text=True)
    metadata = {
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "config": config,
        "config_sha256": sha256(config_path),
        "binary_sha256": sha256(binary),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "python": sys.version,
        "compiler": compiler.stdout,
        "build": load_json(ROOT / "build/vendor_manifest.json"),
        "build_info": load_json(ROOT / "build/build_info.json")
        if (ROOT / "build/build_info.json").exists()
        else None,
        "measurement": "single-threaded sequential jobs; steady_clock; search includes path extraction; separate smoothing and constructor timings",
        "query_selection": "midpoints of equally sized slices sorted by (bucket, source row)",
        "coordinate_model": "scenario (x,y) interpreted as cell-corner (x,y), as in author main-all.cpp; .scen distance is metadata only",
        "maps": [],
        "jobs": [],
    }
    failures = 0
    for entry in entries:
        key = entry["type"] + "__" + entry["name"]
        tasks = select_tasks(
            read_scenarios(entry["scenarios"], entry["map"]),
            config.get("queries_per_map", 32),
        )
        query_file = output / "queries" / (key + ".csv")
        write_queries(query_file, tasks)
        map_meta = {
            **entry,
            "key": key,
            "selected_queries": len(tasks),
            "selected_ids": [q["id"] for q in tasks],
            "map_sha256": sha256(entry["map"]),
            "scenarios_sha256": sha256(entry["scenarios"]),
            "queries_sha256": sha256(query_file),
        }
        metadata["maps"].append(map_meta)
        order = list(algorithms)
        random.Random(key).shuffle(order)
        for algorithm in order:
            stem = key + "__" + algorithm
            raw = output / "raw" / (stem + ".csv")
            log = output / "logs" / (stem + ".txt")
            paths = output / "paths" / (stem + ".jsonl")
            stamp = raw.with_suffix(".job.json")
            fingerprint = {
                "binary": metadata["binary_sha256"],
                "map": map_meta["map_sha256"],
                "queries": map_meta["queries_sha256"],
                "algorithm": algorithm,
                "repeats": config.get("repeats", 3),
                "warmup": config.get("warmup_passes", 1),
                "path_limit": config.get("path_limit", 3),
            }
            job = {
                "map_key": key,
                "algorithm": algorithm,
                "raw": str(raw.relative_to(output)),
                "paths": str(paths.relative_to(output)),
                "log": str(log.relative_to(output)),
            }
            if resume and raw.exists() and stamp.exists() and paths.exists():
                cached = load_json(stamp)
                if (
                    cached.get("fingerprint") == fingerprint
                    and cached.get("status") == "ok"
                    and cached.get("raw_sha256") == sha256(raw)
                    and cached.get("paths_sha256") == sha256(paths)
                ):
                    print(f"Reuse {stem}", flush=True)
                    metadata["jobs"].append({**job, "status": "ok", "reused": True})
                    continue
            command = [
                str(binary),
                "--map",
                entry["map"],
                "--queries",
                str(query_file),
                "--algorithm",
                algorithm,
                "--output",
                str(raw),
                "--paths",
                str(paths),
                "--repeat",
                str(fingerprint["repeats"]),
                "--warmup",
                str(fingerprint["warmup"]),
                "--path-limit",
                str(fingerprint["path_limit"]),
            ]
            print(
                f"Run {stem}: {len(tasks)} queries × {fingerprint['repeats']} repeats",
                flush=True,
            )
            job["command"] = command
            try:
                with log.open("w") as stream:
                    process = subprocess.run(
                        command,
                        stdout=stream,
                        stderr=subprocess.STDOUT,
                        timeout=config.get("timeout_seconds", 300),
                    )
                job["returncode"] = process.returncode
                job["status"] = "ok" if process.returncode == 0 else "error"
                if job["status"] == "ok":
                    with raw.open() as stream:
                        rows = list(csv.DictReader(stream))
                    expected = {
                        (str(q["id"]), str(rep))
                        for q in tasks
                        for rep in range(fingerprint["repeats"])
                    }
                    actual = {(r["query_id"], r["repeat"]) for r in rows}
                    if (
                        len(rows) != len(expected)
                        or actual != expected
                        or any(r["algorithm"] != algorithm for r in rows)
                    ):
                        job["status"] = "incomplete"
            except subprocess.TimeoutExpired:
                job["status"] = "timeout"
            if job["status"] != "ok":
                failures += 1
                print(f"  {job['status']}; see {log}", flush=True)
            save_json(
                stamp,
                {
                    "fingerprint": fingerprint,
                    "status": job["status"],
                    "raw_sha256": sha256(raw) if raw.exists() else None,
                    "paths_sha256": sha256(paths) if paths.exists() else None,
                },
            )
            metadata["jobs"].append(job)
            save_json(output / "metadata.json", metadata)
    metadata["finished_utc"] = datetime.now(timezone.utc).isoformat()
    metadata["failed_jobs"] = failures
    save_json(output / "metadata.json", metadata)
    print(
        f"Finished: {len(metadata['jobs'])} jobs, failures: {failures}. Results: {output}"
    )
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="configs/comparison.json")
    parser.add_argument("--output", default="results/comparison")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    try:
        raise SystemExit(1 if run(args.config, args.output, args.resume) else 0)
    except (ValueError, OSError) as error:
        parser.exit(2, f"{error}\n")
