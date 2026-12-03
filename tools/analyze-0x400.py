#!/usr/bin/env python3
"""Summarize preserved 0x400 captures: mode, fault, cycles, balance mask, substate.

Reads candump text in either layout — the compact one the fork's parser uses
(``(ts) can0 400#0011..``) and the one plain ``candump -tz`` prints
(``(ts) can0 400   [8]  00 11 ..``) — so preserved files need no conversion.
Pass ``-`` to read a capture from standard input.

The Deye V3.3 spec defines the 0x400 sub-state but does not say what its
values mean; this tool exists to derive that mapping from live traffic.  It
also watches the cycle counter across the capture (it should never decrease
outside an app reset) and the balance mask (bits set are cell numbers under
little-endian register reads, which the preserved baseline supports but does
not prove).
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import gzip
import re
import sys

MODES = {0: "standstill", 1: "charge", 2: "discharge"}
FAULTS = {0: "none", 1: "minor", 2: "major"}

LINE = re.compile(
    r"^\s*\((?P<timestamp>\d+(?:\.\d+)?)\)\s+"
    r"(?P<interface>\S+)\s+"
    r"(?P<can_id>[0-9A-Fa-f]+)"
    r"(?:#(?P<compact>[0-9A-Fa-f]*)|\s+\[\d+\]\s+(?P<spaced>[0-9A-Fa-f][0-9A-Fa-f ]*))"
    r"(?:\s+(?P<direction>[RT]))?\s*$"
)


def _open(path: str):
    if path == "-":
        return sys.stdin
    if path.endswith(".gz"):
        return gzip.open(path, "rt", encoding="ascii", errors="replace")
    return open(path, encoding="ascii", errors="replace")


def frames(paths: list[str]):
    """Yield (pack, timestamp, payload) for every 0x400-family frame."""
    for path in paths:
        with _open(path) as handle:
            for raw in handle:
                match = LINE.match(raw.rstrip("\r\n"))
                if match is None:
                    continue
                can_id = int(match.group("can_id"), 16) & 0x7FF
                if not 0x400 <= can_id <= 0x41F:
                    continue
                compact = match.group("compact")
                if compact is not None:
                    digits = compact
                else:
                    digits = (match.group("spaced") or "").replace(" ", "")
                digits = digits.rstrip("RT")
                if len(digits) != 16:
                    continue
                try:
                    payload = bytes.fromhex(digits)
                except ValueError:
                    continue
                yield (can_id - 0x400 + 1, float(match.group("timestamp")), payload)


def summarize(stream) -> dict:
    """Build the report dictionary from a (pack, timestamp, payload) stream."""
    balance_union = 0
    balance_counts: Counter[int] = Counter()
    balance_first_seen: dict[int, float] = {}
    cycles_last: dict[int, int] = {}
    cycle_decreases: list[dict] = []
    fault_counts: Counter[str] = Counter()
    first_timestamp: float | None = None
    last_timestamp: float | None = None
    mode_substate: Counter[tuple[str, int]] = Counter()
    pack_counts: Counter[int] = Counter()
    substates: dict[int, set[int]] = defaultdict(set)
    total = 0

    for pack, timestamp, payload in stream:
        total += 1
        if first_timestamp is None or timestamp < first_timestamp:
            first_timestamp = timestamp
        if last_timestamp is None or timestamp > last_timestamp:
            last_timestamp = timestamp
        pack_counts[pack] += 1

        mode = payload[0]
        substate = int.from_bytes(payload[6:8], "little")
        mode_substate[(MODES.get(mode, f"unknown-{mode}"), substate)] += 1
        substates[pack].add(substate)

        fault = payload[1]
        fault_counts[FAULTS.get(fault, f"unknown-{fault}")] += 1

        cycles = int.from_bytes(payload[2:4], "little")
        last = cycles_last.get(pack)
        if last is not None and cycles < last:
            cycle_decreases.append({"pack": pack, "from": last, "to": cycles, "at": timestamp})
        cycles_last[pack] = cycles

        mask = int.from_bytes(payload[4:6], "little")
        if mask:
            balance_counts[mask] += 1
            balance_union |= mask
            for bit in range(16):
                if mask & (1 << bit):
                    balance_first_seen.setdefault(bit + 1, timestamp)
        else:
            balance_counts[0] += 1

    return {
        "total_frames": total,
        "first_timestamp": first_timestamp,
        "last_timestamp": last_timestamp,
        "packs": dict(pack_counts),
        "mode_substate_counts": {
            f"{mode}/substate-{substate}": count
            for (mode, substate), count in sorted(mode_substate.items())
        },
        "fault_counts": dict(fault_counts),
        "substates_per_pack": {pack: sorted(values) for pack, values in sorted(substates.items())},
        "cycles_last_per_pack": dict(cycles_last),
        "cycle_decreases": cycle_decreases,
        "balance_mask_counts": {
            f"0x{mask:04X}": count for mask, count in sorted(balance_counts.items())
        },
        "balance_union_mask": f"0x{balance_union:04X}",
        "balance_cells_first_seen": {
            f"cell-{cell}": ts for cell, ts in sorted(balance_first_seen.items())
        },
    }


def render(report: dict) -> str:
    if not report["total_frames"]:
        # No 0x400-family frame at all.  A shifted-id bank sends this family
        # 0x400 lower (0x400 -> 0x000), which the driver's id_layout reads but
        # this tool does not; say so instead of crashing on a None timestamp.
        return """frames: 0
no 0x400-family frames in the input.
A bank with the shifted id layout (bit 10 cleared) sends this
family as 0x000.., so check the capture with analyze-perpack.py
or read it through the driver's shifted-id path."""
    lines: list[str] = []
    span = report["last_timestamp"] - report["first_timestamp"]
    lines.append(f"frames: {report['total_frames']} over {span / 3600:.2f} h")
    lines.append(f"time range: {report['first_timestamp']:.1f} .. {report['last_timestamp']:.1f}")
    lines.append(f"packs: {report['packs']}")
    lines.append("")
    lines.append("mode / substate:")
    for key, count in report["mode_substate_counts"].items():
        lines.append(f"  {key:28s} {count:9d}")
    lines.append("")
    lines.append(f"fault levels: {report['fault_counts']}")
    lines.append(f"substates seen per pack: {report['substates_per_pack']}")
    lines.append(f"cycle count last value per pack: {report['cycles_last_per_pack']}")
    if report["cycle_decreases"]:
        lines.append(f"cycle count DECREASES (investigate): {report['cycle_decreases']}")
    lines.append("")
    lines.append("balance mask histogram (top 10):")
    for key, count in list(report["balance_mask_counts"].items())[:10]:
        lines.append(f"  {key}  {count:9d}")
    lines.append(f"union of ever-set balance bits: {report['balance_union_mask']}")
    lines.append(f"cells first seen balancing: {report['balance_cells_first_seen']}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("captures", nargs="+", help="capture files (.gz, plain, or - for stdin)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    arguments = parser.parse_args()
    report = summarize(frames(arguments.captures))
    if arguments.json:
        import json

        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
