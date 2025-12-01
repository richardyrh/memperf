#!/usr/bin/env python3
"""Parse TRAFFIC lines from *.out reports into a structured CSV/JSON summary."""

import argparse
import csv
import json
import re
from pathlib import Path
from typing import Any, Dict, List

TRAFFIC_LINE = re.compile(
    r"^\[TRAFFIC\]\s+core\s+(?P<core>\d+)\s+(?P<test>.+?)\s+finished at time\s+(?P<time>\d+)"
)

STRIDED = re.compile(r"strided\((\d+),\s*(\d+)\)(?:@(\d+))?_(r|w)")
TILED = re.compile(r"tiled\((\d+),\s*(\d+)\)@(\d+)(\.T)?_(r|w)")
SWIZZLED = re.compile(r"swizzled\((\d+)\)(?:@(\d+))?(?:\.T)?_(r|w)")
SWIZZLED_TRANSPOSED = re.compile(r"swizzled\((\d+)\)(?:@(\d+))?\.T_(r|w)")
RANDOM = re.compile(r"random\((\d+)\)_(r|w)")


def parse_test_name(raw: str) -> Dict[str, Any]:
    """Return structured info for a test name."""
    raw = raw.strip()
    info: Dict[str, Any] = {"test_name": raw, "test_type": "unknown"}

    match = STRIDED.match(raw)
    if match:
        warp_factor, lane_stride, bytes_per, access = match.groups()
        warp_factor_i = int(warp_factor)
        lane_stride_i = int(lane_stride)
        info.update(
            {
                "test_type": "strided",
                "access": access,
                "bytes_per_elem": int(bytes_per) if bytes_per else None,
                "warp_factor": warp_factor_i,
                "lane_stride": lane_stride_i,
                "warp_stride_elems": warp_factor_i * lane_stride_i,
            }
        )
        return info

    match = TILED.match(raw)
    if match:
        tile_x, tile_y, bytes_per, transposed, access = match.groups()
        info.update(
            {
                "test_type": "tiled",
                "access": access,
                "bytes_per_elem": int(bytes_per),
                "tile_x": int(tile_x),
                "tile_y": int(tile_y),
                "transposed": bool(transposed),
            }
        )
        return info

    # Handle swizzled with and without the .T suffix.
    match = SWIZZLED_TRANSPOSED.match(raw) or SWIZZLED.match(raw)
    if match:
        tile, bytes_per, access = match.groups()
        info.update(
            {
                "test_type": "swizzled",
                "access": access,
                "bytes_per_elem": int(bytes_per) if bytes_per else None,
                "tile_size": int(tile),
                "transposed": ".T" in raw,
            }
        )
        return info

    match = RANDOM.match(raw)
    if match:
        seed, access = match.groups()
        info.update(
            {
                "test_type": "random",
                "access": access,
                "seed": int(seed),
            }
        )
        return info

    return info


def parse_file(path: Path) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    per_core_last: Dict[int, int] = {}

    for order, line in enumerate(path.read_text().splitlines()):
        match = TRAFFIC_LINE.match(line)
        if not match:
            continue

        core = int(match.group("core"))
        finish_time = int(match.group("time"))
        test_name = match.group("test").strip()
        info = parse_test_name(test_name)

        start_time = per_core_last.get(core, 0)
        duration = finish_time - start_time
        per_core_last[core] = finish_time

        entry: Dict[str, Any] = {
            "file": path.name,
            "core": core,
            "order": order,
            "finish_time": finish_time,
            "duration": duration,
        }
        entry.update(info)
        entries.append(entry)

    return entries


def normalize(value: Any) -> Any:
    if isinstance(value, bool):
        return str(value).lower()
    if value is None:
        return ""
    return value


def write_csv(entries: List[Dict[str, Any]], out_path: Path) -> None:
    fieldnames = [
        "file",
        "core",
        "order",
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
        "finish_time",
        "duration",
    ]

    with out_path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for entry in entries:
            writer.writerow({field: normalize(entry.get(field)) for field in fieldnames})


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Summarize [TRAFFIC] lines from *.out test runs."
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path("."),
        help="Directory containing *.out files (default: current directory).",
    )
    parser.add_argument(
        "--csv",
        type=Path,
        default=Path("traffic_summary.csv"),
        help="Path to write CSV summary (default: traffic_summary.csv).",
    )
    parser.add_argument(
        "--json",
        type=Path,
        help="Optional path to write JSON summary.",
    )
    args = parser.parse_args()

    entries: List[Dict[str, Any]] = []
    for path in sorted(args.dir.glob("*.out")):
        entries.extend(parse_file(path))

    write_csv(entries, args.csv)

    if args.json:
        with args.json.open("w") as fh:
            json.dump(entries, fh, indent=2)


if __name__ == "__main__":
    main()
