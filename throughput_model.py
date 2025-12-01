#!/usr/bin/env python3
"""Compute theoretical shared-memory throughput and bank conflicts for tests."""

import math
import re
import sys
import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

LANES = 16
WAVES = 4096
BANKS = 16
WORD_BYTES = 4
MAX_BW_BYTES_PER_CYCLE = BANKS * WORD_BYTES  # 64B/cycle

TRAFFIC_LINE = re.compile(
    r"^\[TRAFFIC\]\s+core\s+\d+\s+(?P<test>.+?)\s+finished at time"
)


def canonical_test_name(name: str) -> str:
    """Normalize test names (remove spaces) for joining across data sources."""
    return re.sub(r"\s+", "", name)


class JavaRandom:
    """Replicate scala.util.Random (java.util.Random) for reproducible offsets."""

    _MULT = 0x5DEECE66D
    _ADD = 0xB
    _MASK = (1 << 48) - 1

    def __init__(self, seed: int):
        self._seed = (seed ^ self._MULT) & self._MASK

    def _next(self, bits: int) -> int:
        self._seed = (self._seed * self._MULT + self._ADD) & self._MASK
        return self._seed >> (48 - bits)

    def next_int(self, bound: int) -> int:
        if bound <= 0:
            raise ValueError("bound must be positive")
        if bound & (bound - 1) == 0:
            return (bound * self._next(31)) >> 31
        while True:
            bits = self._next(31)
            val = bits % bound
            if bits - val + (bound - 1) >= 0:
                return val

    def between(self, low: int, high: int) -> int:
        return low + self.next_int(high - low)


@dataclass(frozen=True)
class TestSpec:
    name: str
    test_type: str
    access: str  # r or w
    bytes_per_elem: int
    warp_stride: Optional[int] = None
    lane_stride: Optional[int] = None
    tile_m: Optional[int] = None
    tile_n: Optional[int] = None
    tile_size: Optional[int] = None  # For swizzled convenience
    transposed: bool = False
    seed: Optional[int] = None


def parse_tests_from_reports(report_dir: Path) -> List[str]:
    tests = set()
    for path in report_dir.glob("*.out"):
        for line in path.read_text().splitlines():
            match = TRAFFIC_LINE.match(line)
            if match:
                tests.add(match.group("test").strip())
    return sorted(tests)


def parse_test_name(name: str, default_size: int = 4) -> TestSpec:
    """Convert test name string into a structured TestSpec."""
    strided = re.match(r"strided\((\d+),\s*(\d+)\)@(\d+)_([rw])", name)
    if strided:
        warp_stride, lane_stride, size_b, access = strided.groups()
        return TestSpec(
            name=name,
            test_type="strided",
            access=access,
            bytes_per_elem=int(size_b),
            warp_stride=int(warp_stride),
            lane_stride=int(lane_stride),
        )

    tiled = re.match(r"tiled\((\d+),\s*(\d+)\)@(\d+)(\.T)?_([rw])", name)
    if tiled:
        tile_m, tile_n, size_b, transposed, access = tiled.groups()
        return TestSpec(
            name=name,
            test_type="tiled",
            access=access,
            bytes_per_elem=int(size_b),
            tile_m=int(tile_m),
            tile_n=int(tile_n),
            transposed=bool(transposed),
        )

    swizzled = re.match(r"swizzled\((\d+)\)(?:@(\d+))?(\.T)?_([rw])", name)
    if swizzled:
        tile, size_b, transposed, access = swizzled.groups()
        return TestSpec(
            name=name,
            test_type="swizzled",
            access=access,
            bytes_per_elem=int(size_b) if size_b else default_size,
            tile_size=int(tile),
            tile_m=int(tile),
            tile_n=int(tile),
            transposed=bool(transposed),
        )

    random = re.match(r"random\((\d+)\)(?:@(\d+))?_(r|w)", name)
    if random:
        seed, size_b, access = random.groups()
        return TestSpec(
            name=name,
            test_type="random",
            access=access,
            bytes_per_elem=int(size_b) if size_b else default_size,
            seed=int(seed),
        )

    raise ValueError(f"Unrecognized test name: {name}")


def ideal_cycles(spec: TestSpec) -> int:
    total_bytes = WAVES * LANES * spec.bytes_per_elem
    return math.ceil(total_bytes / MAX_BW_BYTES_PER_CYCLE)


def strided_offset(spec: TestSpec, wave: int, lane: int) -> int:
    return (
        ((wave * spec.warp_stride) * LANES + lane)
        * spec.lane_stride
        * spec.bytes_per_elem
    )


def tiled_offset(
    spec: TestSpec, wave: int, lane: int, swizzled: bool
) -> int:
    tile_m = spec.tile_m
    tile_n = spec.tile_n
    tile_elems = tile_m * tile_n
    elem_idx = wave * LANES + lane
    tile_idx = elem_idx // tile_elems
    idx_in_tile = elem_idx % tile_elems
    row = idx_in_tile // tile_n
    col = idx_in_tile % tile_n

    if spec.transposed:
        row, col = col, row

    if swizzled:
        col = (col - row % tile_n + tile_n) % tile_n

    return (tile_idx * tile_elems + row * tile_n + col) * spec.bytes_per_elem


def random_offset_generator(spec: TestSpec) -> Iterable[int]:
    lg_size = {2: 1, 4: 2}.get(spec.bytes_per_elem)
    if lg_size is None:
        raise ValueError(f"Unsupported element size {spec.bytes_per_elem}")
    rng = JavaRandom(spec.seed)
    bound = 131072 >> lg_size
    for _ in range(WAVES * LANES):
        yield rng.between(0, bound) * spec.bytes_per_elem


def bank_conflict_cycles(spec: TestSpec) -> int:
    total = 0

    if spec.test_type == "random":
        offsets = list(random_offset_generator(spec))
        for wave in range(WAVES):
            counts = [0] * BANKS
            start = wave * LANES
            for offset in offsets[start : start + LANES]:
                bank = (offset // WORD_BYTES) % BANKS
                counts[bank] += 1
            total += max(counts)
        return total

    for wave in range(WAVES):
        counts = [0] * BANKS
        for lane in range(LANES):
            if spec.test_type == "strided":
                offset = strided_offset(spec, wave, lane)
            elif spec.test_type == "tiled":
                offset = tiled_offset(spec, wave, lane, swizzled=False)
            elif spec.test_type == "swizzled":
                offset = tiled_offset(spec, wave, lane, swizzled=True)
            else:
                raise ValueError(f"Unknown test type {spec.test_type}")

            bank = (offset // WORD_BYTES) % BANKS
            counts[bank] += 1
        total += max(counts)

    return total


def summarize(report_dir: Path) -> List[Dict[str, object]]:
    names = parse_tests_from_reports(report_dir)
    results = []

    for name in names:
        spec = parse_test_name(name)
        ideal = ideal_cycles(spec)
        conflicts = bank_conflict_cycles(spec)
        results.append(
            {
                "test": name,
                "canonical_test": canonical_test_name(name),
                "type": spec.test_type,
                "access": spec.access,
                "bytes": spec.bytes_per_elem,
                "ideal_cycles": ideal,
                "conflict_cycles": conflicts,
                "per_wave_conflict": conflicts / WAVES,
            }
        )

    return results


def main() -> None:
    report_dir = Path(__file__).parent / "reports"
    results = summarize(report_dir)
    fieldnames = [
        "test",
        "canonical_test",
        "type",
        "access",
        "bytes",
        "ideal_cycles",
        "conflict_cycles",
        "avg_cycles_per_wave",
    ]
    writer = csv.DictWriter(sys.stdout, fieldnames=fieldnames)
    writer.writeheader()
    for row in results:
        writer.writerow(
            {
                "test": row["test"],
                "canonical_test": row["canonical_test"],
                "type": row["type"],
                "access": row["access"],
                "bytes": row["bytes"],
                "ideal_cycles": row["ideal_cycles"],
                "conflict_cycles": row["conflict_cycles"],
                "avg_cycles_per_wave": f"{row['per_wave_conflict']:.3f}",
            }
        )


if __name__ == "__main__":
    main()
