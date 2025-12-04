#!/usr/bin/env python3
"""Generate latency distributions and throughput comparison plots."""

import csv
import math
import re
from collections import defaultdict, deque
from pathlib import Path
from typing import Deque, Dict, List, Tuple, Optional

import matplotlib.pyplot as plt
from matplotlib import font_manager
from latency_analysis import load_tests, parse_pattern_design
from traffic_parser import parse_test_name

# Use dark background for all plots
plt.style.use("dark_background")
plt.rcParams["font.family"] = "Inter"
plt.rcParams["figure.dpi"] = 150

font_dirs = ["/home/eecs/yrh/.local/share/fonts"]
font_files = font_manager.findSystemFonts(fontpaths=font_dirs)
for font_file in font_files:
    font_manager.fontManager.addfont(font_file)

TRAFFIC_LINE_SIMPLE = re.compile(r"^\[TRAFFIC\]\s+core\s+(\d+)\s+(.+?)\s+finished at time\s+(\d+)")

REPORT_DIR = Path(__file__).parent / "reports"
PLOT_DIR = REPORT_DIR / "plots"


def compute_latencies(fsdb_csv: Path, tests_per_core: Dict[int, List[Dict]]) -> List[Dict]:
    """Return per-test latency lists (core 0)."""
    samples: List[Tuple[int, int, int, int]] = []  # (t, ready, valid, resp)
    with fsdb_csv.open() as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            try:
                sim_ts = int(row["Time(1ps)"])
            except (ValueError, KeyError):
                continue
            if sim_ts < 1000:
                continue
            try:
                t = int(row["time"])
            except (ValueError, TypeError):
                continue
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

    results: List[Dict] = []
    for core, tests in tests_per_core.items():
        ev_idx = 0
        for test in tests:
            # Default bytes_per_elem if missing
            if not test["parsed"].get("bytes_per_elem"):
                test["parsed"]["bytes_per_elem"] = 4
            start = test["start"]
            # Advance to start
            while ev_idx < len(events) and events[ev_idx][0] < start:
                ev_idx += 1

            req_seen = 0
            resp_seen = 0
            pending: Deque[int] = deque()
            latencies: List[int] = []
            first_valid_time: Optional[int] = None
            last_valid = False
            prev_ready = False

            while ev_idx < len(events) and not (
                req_seen >= 4096 and resp_seen >= 4096 and not pending
            ):
                t, ready, valid, resp = events[ev_idx]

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
                    # prepare for potential back-to-back data
                    first_valid_time = t if valid else None

                if resp and pending and resp_seen < 4096:
                    req_t = pending.popleft()
                    latencies.append(t - req_t)
                    resp_seen += 1

                prev_ready = bool(ready)
                last_valid = bool(valid)
                ev_idx += 1

            row = dict(test)
            row.update(test["parsed"])
            row["latencies"] = latencies
            results.append(row)

    return results


def safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name)


def plot_latency_distributions():
    lat_dir = PLOT_DIR / "latency"
    lat_dir.mkdir(parents=True, exist_ok=True)

    # group tests by design
    design_groups: Dict[str, List[Dict]] = defaultdict(list)
    for fsdb_csv in REPORT_DIR.glob("*.fsdb.csv"):
        base_out = fsdb_csv.stem.replace(".fsdb", "") + ".out"
        out_path = REPORT_DIR / base_out
        if not out_path.exists():
            continue
        tests_per_core = load_tests(out_path)
        tests = compute_latencies(fsdb_csv, {0: tests_per_core.get(0, [])})
        if not tests:
            continue
        pattern, design = parse_pattern_design(fsdb_csv.name.replace(".fsdb.csv", ""))
        for test in tests:
            test["pattern"] = pattern
            test["design"] = design
            design_groups[design].append(test)

    colors = {
        ("strided", 2): "#4e79a7",
        ("strided", 4): "#a0cbe8",
        ("tiled", 2): "#f28e2b",
        ("tiled", 4): "#ffbe7d",
        ("swizzled", 2): "#59a14f",
        ("swizzled", 4): "#8cd17d",
        ("random", 2): "#e15759",
        ("random", 4): "#ff9d9a",
    }

    for design, tests in design_groups.items():
        if not tests:
            continue
        # keep only reads and sort (4B before 2B)
        tests = [t for t in tests if t.get("access") == "r"]
        def sort_key(t):
            name = t["test_name"]
            n = name.replace(".T", "")
            trans = 1 if ".T" in name else 0  # non-transposed first
            bpe = t.get("bytes_per_elem") or 4
            if name.startswith("strided"):
                m = re.match(r"strided\((\d+),\s*(\d+)\)", n)
                if m:
                    return ("strided", trans, -bpe, int(m.group(1)), int(m.group(2)))
            if name.startswith("tiled"):
                m = re.match(r"tiled\((\d+),\s*(\d+)\)", n)
                if m:
                    return ("tiled", trans, -bpe, int(m.group(1)))
            if name.startswith("swizzled"):
                m = re.match(r"swizzled\((\d+)\)", n)
                if m:
                    return ("swizzled", trans, -bpe, int(m.group(1)))
            if name.startswith("random"):
                m = re.match(r"random\((\d+)\)", n)
                if m:
                    return ("random", trans, -bpe, int(m.group(1)))
            return (name, -bpe, 0)

        tests = sorted(tests, key=sort_key)
        tests = tests[:4] + [{"test_name": "empty"}] * 6 + \
            tests[4:12]   + [{"test_name": "empty"}] * 2 + \
            tests[12:20]  + [{"test_name": "empty"}] * 2 + \
            tests[20:]

        # Fixed x-range and bins per design
        x_min = 0
        x_max = 60 # 30 if design in ("multicore", "filter & align") else 60
        step = 6 # if design in ("multicore", "filter & align") else 6
        bins = list(range(x_min, x_max + step, step))

        cols = 10
        rows = math.ceil(len(tests) / cols)
        plt.figure(figsize=(cols * 1.3, rows * 1.25))
        for idx, test in enumerate(tests):
            ax = plt.subplot(rows, cols, idx + 1)
            if test["test_name"] == "empty":
                ax.axis("off")
                continue

            latencies = test["latencies"]
            if not latencies:
                continue
            color = colors.get((test["pattern"], test.get("bytes_per_elem", 4)), "#999999")
            ax.hist(
                latencies,
                bins=bins,
                color=color,
                edgecolor=(0, 0, 0, 0.5),
                linewidth=0.3,
                hatch=("...." if ".T" in test["test_name"] else ""),
                # edgecolor="white",
                # linewidth=0.2,
                histtype="bar",
                align="mid",
            )
            ax.set_xlim(x_min, x_max)
            ax.set_ylim(0, 4096)
            ax.set_title(test["test_name"][:-2], fontsize=10)
            ax.tick_params(axis='x', labelsize=9)
            ax.set_yticks([])
            for spine in ["top", "right", "left", "bottom"]:
                ax.spines[spine].set_visible(True)
        # Fill remaining cells to complete the grid (keeps last pattern row padded)
        total_cells = rows * cols
        for extra in range(len(tests), total_cells):
            ax = plt.subplot(rows, cols, extra + 1)
            ax.axis("off")
        plt.tight_layout()
        out_path = lat_dir / f"{safe_name(design)}_latency.png"
        plt.savefig(out_path)
        plt.close()


def load_throughput_targets() -> Dict[str, Dict[str, float]]:
    targets: Dict[str, Dict[str, float]] = {}
    with (REPORT_DIR / "optimal_throughput.csv").open() as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            test = row.get("canonical_test") or re.sub(r"\s+", "", row["test"])
            try:
                bpe = int(row.get("bytes", "4") or 4)
            except ValueError:
                bpe = 4
            targets[test] = {
                "ideal_cycles": float(row["ideal_cycles"]),
                "conflict_cycles": float(row["conflict_cycles"]),
                "bytes_per_elem": bpe,
            }
    return targets


def parse_design_from_file(file_name: str) -> Tuple[str, str]:
    stem = file_name
    if stem.endswith(".out"):
        stem = stem[:-4]
    if stem.startswith("none."):
        stem = stem[len("none.") :]
    parts = stem.split(".")
    pattern = parts[0]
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


def write_throughput_summary():
    targets = load_throughput_targets()
    out_path = REPORT_DIR / "throughput_summary.csv"
    fieldnames = [
        "pattern",
        "design",
        "test_name",
        "canonical_name",
        "bytes_per_elem",
        "ideal_cycles",
        "conflict_cycles",
        "actual_cycles",
    ]
    rows = []
    with (REPORT_DIR / "traffic_summary.csv").open() as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            pattern, design = parse_design_from_file(row["file"])
            test_norm = re.sub(r"\s+", "", row["test_name"])
            parsed = parse_test_name(row["test_name"])
            bpe = parsed.get("bytes_per_elem") or 4
            tgt = targets.get(test_norm, {})
            rows.append(
                {
                    "pattern": pattern,
                    "design": design,
                    "test_name": row["test_name"],
                    "canonical_name": test_norm,
                    "bytes_per_elem": bpe,
                    "ideal_cycles": tgt.get("ideal_cycles"),
                    "conflict_cycles": tgt.get("conflict_cycles"),
                    "actual_cycles": float(row["duration"]),
                }
            )

    with out_path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for r in rows:
            writer.writerow(r)


def load_throughput_summary_rows():
    rows = []
    with (REPORT_DIR / "throughput_summary.csv").open() as fh:
        rows = list(csv.DictReader(fh))
    # cast numbers
    for r in rows:
        r["bytes_per_elem"] = int(r["bytes_per_elem"])
        for k in ["ideal_cycles", "conflict_cycles", "actual_cycles"]:
            r[k] = float(r[k]) if r[k] not in ("", None) else math.nan
    return rows


def plot_throughput():
    thr_dir = PLOT_DIR / "throughput"
    thr_dir.mkdir(parents=True, exist_ok=True)

    rows = load_throughput_summary_rows()
    patterns = sorted({r["pattern"] for r in rows})
    designs = [
        "core serialized",
        "crossbar",
        "core serialized + coalesced",
        "filter & align",
    ]
    labels = {
        "ideal": "ideal",
        "conflict": "bank conflict model",
        "crossbar": "crossbar",
        "core serialized": "core serialized",
        "core serialized + coalesced": "core serialized + coalesced",
        "filter & align": "filter & align",
    }
    colors = {
        "ideal": "#777777",
        "conflict": "#f58231",
        "crossbar": "#4e79a7",
        "core serialized": "#e15759",
        "core serialized + coalesced": "#76b7b2",
        "filter & align": "#59a14f",
    }

    def is_transposed(name: str) -> bool:
        return ".T" in name

    def base_name(name: str) -> str:
        return name.replace(".T", "")

    def test_sort_key(name: str):
        n = base_name(name)
        trans = 1 if is_transposed(name) else 0  # non-transposed first
        if name.startswith("strided"):
            m = re.match(r"strided\((\d+),(\d+)\)", n)
            if m:
                return ("strided", int(m.group(1)), int(m.group(2)), trans)
        if n.startswith("tiled"):
            m = re.match(r"tiled\((\d+),\s?(\d+)\)", n)
            if m:
                return ("tiled", trans, int(m.group(1)))
        if n.startswith("swizzled"):
            m = re.match(r"swizzled\((\d+)\)", n)
            if m:
                return ("swizzled", trans, int(m.group(1)))
        if n.startswith("random"):
            m = re.match(r"random\((\d+)\)", n)
            if m:
                return ("random", int(m.group(1)), trans)
        return (name, trans)

    for pattern in patterns:
        for bpe in (2, 4):
            for include_coal_filter in (True, False):
                subset = [
                    r
                    for r in rows
                    if r["pattern"] == pattern
                    and r["bytes_per_elem"] == bpe
                    and r["design"] in designs
                    and "_r" in r["test_name"]
                    and (include_coal_filter or r["design"] not in ("core serialized + coalesced", "filter & align"))
                ]
                test_names = sorted({r["test_name"] for r in subset}, key=test_sort_key)
                if not test_names:
                    continue
                x = list(range(len(test_names)))
                width = 0.12
                plt.figure(figsize=(max(8, len(test_names) * 0.6), 5.5))

                total_bytes = 4096 * 16 * bpe

                def to_bpc(v):
                    return total_bytes / v if v and not math.isnan(v) else math.nan

                transposed_flags = [is_transposed(t) for t in test_names]
                conflicts = []
                for t in test_names:
                    row_t = next(
                        (
                            r
                            for r in subset
                            if r["canonical_name"] == re.sub(r"\s+", "", t)
                            and not math.isnan(r.get("conflict_cycles", math.nan))
                        ),
                        None,
                    )
                    conflicts.append(to_bpc(row_t["conflict_cycles"] if row_t else math.nan))

                plt.axhline(64, color=colors["ideal"], linestyle="--", linewidth=1.5, label=labels["ideal"])
                conflict_bars = plt.bar(
                    [i - 2 * width for i in x],
                    conflicts,
                    width,
                    label=labels["conflict"],
                    color=colors["conflict"],
                    edgecolor=(0, 0, 0, 0.5),
                    linewidth=0.3,
                )

                design_order = ["crossbar", "core serialized"]
                if include_coal_filter:
                    design_order.append("core serialized + coalesced")
                    design_order.append("filter & align")

                for idx_d, design in enumerate(design_order):
                    vals_cycles = []
                    for t in test_names:
                        r = next((row for row in subset if row["test_name"] == t and row["design"] == design), None)
                        vals_cycles.append(r["actual_cycles"] if r else math.nan)
                    vals = [to_bpc(v) for v in vals_cycles]
                    bars = plt.bar(
                        [i - width + idx_d * width for i in x],
                        vals,
                        width,
                        edgecolor=(0, 0, 0, 0.5),
                        linewidth=0.3,
                        label=labels.get(design, design),
                        color=colors.get(design, "#999999"),
                    )

                    # add black stripes for transposed tests (tiled/swizzled)
                    for bar, is_t in zip(bars, transposed_flags):
                        if is_t:
                            bar.set_hatch("....")

                for bar, is_t in zip(conflict_bars, transposed_flags):
                    if is_t:
                        bar.set_hatch("....")

                plt.xticks(x, [n[:-2] for n in test_names], rotation=45, ha="right")
                plt.ylabel("Throughput (bytes/cycle)")
                # plt.legend()
                plt.tight_layout()
                suffix = "with_cf" if include_coal_filter else "no_cf"
                out_path = thr_dir / f"{safe_name(pattern)}_{bpe}B_throughput_{suffix}.png"
                plt.savefig(out_path)
                plt.close()


def parse_out_finish_times(path: Path) -> Dict[int, List[int]]:
    per_core: Dict[int, List[int]] = defaultdict(list)
    for line in path.read_text().splitlines():
        m = TRAFFIC_LINE_SIMPLE.match(line)
        if not m:
            continue
        core = int(m.group(1))
        t = int(m.group(3))
        per_core[core].append(t)
    # ensure sorted
    for c in per_core:
        per_core[c].sort()
    return per_core


def plot_multicore_progress():
    mc_dir = PLOT_DIR / "multicore"
    mc_dir.mkdir(parents=True, exist_ok=True)

    patterns = {
        "random": "none.random.4c.out",
        "strided": "none.strided.4c.out",
        "tiled": "none.tiled.4c.out",
        "swizzled": "none.swizzled.4c.out",
    }
    baseline = {
        "random": "none.random.out",
        "strided": "none.strided.out",
        "tiled": "none.tiled.out",
        "swizzled": "none.swizzled.out",
    }

    colors = {
        "random": "#e15759",
        "strided": "#4e79a7",
        "tiled": "#f28e2b",
        "swizzled": "#59a14f",
    }

    for pat, fname in patterns.items():
        path = REPORT_DIR / fname
        if not path.exists():
            continue
        per_core = parse_out_finish_times(path)
        plt.figure(figsize=(6, 3))
        # one line per core
        for core in sorted(per_core.keys()):
            times = per_core[core]
            x = times
            y = list(range(1, len(times) + 1))
            plt.step(x, y, where="post", label=f"core {core}", linewidth=1.2)

        plt.xlabel("Time")
        plt.ylabel("Tests completed (cumulative)")
        plt.legend()
        plt.tight_layout()
        plt.savefig(mc_dir / f"{safe_name(pat)}_multicore_progress.png")
        plt.close()


def main():
    PLOT_DIR.mkdir(parents=True, exist_ok=True)
    write_throughput_summary()
    plot_throughput()
    plot_latency_distributions()
    plot_multicore_progress()


if __name__ == "__main__":
    main()
