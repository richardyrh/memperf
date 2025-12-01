#!/usr/bin/env python3
"""Compute average request latency per test from fsdbreport CSV dumps."""

import csv
import math
from pathlib import Path
from typing import Deque, Dict, List, Tuple
from collections import deque

from traffic_parser import parse_test_name, TRAFFIC_LINE  # type: ignore

REPORT_DIR = Path(__file__).parent / "reports"


def parse_pattern_design(name: str) -> Tuple[str, str]:
    """Derive pattern and design from a filename stem (e.g., none.random.coal)."""
    stem = name
    if stem.startswith("none."):
        stem = stem[len("none.") :]
    parts = stem.split(".")
    pattern = parts[0] if parts else stem
    design = "core serialized"
    for p in parts[1:]:
        if p == "coal":
            design = "core serialized + coalesced"
        elif p == "filter":
            design = "filter & align"
        elif p == "4c":
            design = "multicore"
        elif p == "noser":
            design = "crossbar"
    return pattern, design


def load_tests(out_path: Path) -> Dict[int, List[Dict]]:
    """Return tests per core with start/finish times."""
    per_core: Dict[int, List[Dict]] = {}
    last_finish: Dict[int, int] = {}

    for line in out_path.read_text().splitlines():
        match = TRAFFIC_LINE.match(line)
        if not match:
            continue
        core = int(match.group("core"))
        if core != 0:
            continue  # only core 0 for latency
        finish = int(match.group("time"))
        test_name = match.group("test").strip()
        start = last_finish.get(core, 0)
        last_finish[core] = finish
        parsed = parse_test_name(test_name)
        per_core.setdefault(core, []).append(
            {
                "test_name": test_name,
                "start": start,
                "finish": finish,
                "parsed": parsed,
            }
        )
    return per_core


def analyze_fsdb_csv(fsdb_csv: Path, tests_per_core: Dict[int, List[Dict]]):
    # The fsdbreport CSV: Time(1ps), req_ready, req_valid, resp_fire, time(decimal)
    samples: List[Tuple[int, int, int, int]] = []  # (t, ready, valid, resp)

    with fsdb_csv.open() as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            try:
                sim_ts = int(row["Time(1ps)"])
            except (ValueError, KeyError):
                continue
            if sim_ts < 1000:
                continue  # discard warmup / reset activity
            try:
                t = int(row["time"])
            except (ValueError, TypeError):
                continue  # skip unknown / x time values
            req_ready = row.get("req_ready", row.get("ready"))
            req_valid = row.get("req_valid", row.get("valid"))
            resp_fire = row.get("resp_fire", row.get("valid"))
            samples.append(
                (
                    t,
                    1 if req_ready == "1" else 0,
                    1 if req_valid == "1" else 0,
                    1 if resp_fire == "1" else 0,
                )
            )

    if not samples:
        return []

    base_time = min(t for t, _, _, _ in samples)
    events: List[Tuple[int, int, int, int]] = [
        (t - base_time, r, v, d) for (t, r, v, d) in samples
    ]
    events.sort(key=lambda x: x[0])

    # Bucket events by test interval per core; for each test, wait for 4096 req/resp
    results = []
    for core, tests in tests_per_core.items():
        ev_idx = 0
        for idx, test in enumerate(tests):
            start = test["start"]
            req_seen = 0
            resp_seen = 0
            latencies: List[int] = []
            pending: Deque[int] = deque()
            first_valid_time: Optional[int] = None
            last_valid = False
            prev_ready = False

            # Consume events until we have 4096 req and 4096 resp (and no pending)
            while ev_idx < len(events) and not (
                req_seen >= 4096 and resp_seen >= 4096 and not pending
            ):
                t, ready, valid, resp = events[ev_idx]
                if t < start:
                    ev_idx += 1
                    continue

                streaming = valid and last_valid and prev_ready and ready
                if valid:
                    if not last_valid or streaming:
                        first_valid_time = t
                else:
                    first_valid_time = None

                if ready and valid and req_seen < 4096:
                    start_t = first_valid_time if first_valid_time is not None else t
                    pending.append(start_t)
                    req_seen += 1
                    first_valid_time = t if valid else None

                if resp and pending and resp_seen < 4096:
                    req_t = pending.popleft()
                    latencies.append(t - req_t)
                    resp_seen += 1

                prev_ready = bool(ready)
                last_valid = bool(valid)
                ev_idx += 1

            paired = len(latencies)
            avg = sum(latencies) / paired if paired else math.nan
            row = {
                "fsdb_csv": fsdb_csv.name,
                "core": core,
                "test_name": test["test_name"],
                "start": start,
                "finish": test["finish"],
                "requests": req_seen,
                "responses": resp_seen,
                "paired": paired,
                "avg_latency": avg,
            }
            row.update(test["parsed"])
            row["pattern"], row["design"] = parse_pattern_design(
                fsdb_csv.name.replace(".fsdb.csv", "")
            )
            # Normalize bytes_per_elem if missing
            if not row.get("bytes_per_elem"):
                row["bytes_per_elem"] = 4
            results.append(row)

    return results


def main():
    rows = []
    for fsdb_csv in REPORT_DIR.glob("*.fsdb.csv"):
        base_out = fsdb_csv.stem.replace(".fsdb", "") + ".out"
        out_path = REPORT_DIR / base_out
        if not out_path.exists():
            continue
        tests_per_core = load_tests(out_path)
        core0_tests = {0: tests_per_core.get(0, [])}
        if not core0_tests[0]:
            continue
        rows.extend(analyze_fsdb_csv(fsdb_csv, core0_tests))

    fieldnames = [
        "fsdb_csv",
        "core",
        "pattern",
        "design",
        "test_name",
        "test_type",
        "access",
        "bytes_per_elem",
        "warp_factor",
        "lane_stride",
        "warp_stride_elems",
        "tile_x",
        "tile_y",
        "tile_size",
        "transposed",
        "seed",
        "start",
        "finish",
        "requests",
        "responses",
        "paired",
        "avg_latency",
    ]

    out_csv = REPORT_DIR / "latency_summary.csv"
    with out_csv.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})


if __name__ == "__main__":
    main()
