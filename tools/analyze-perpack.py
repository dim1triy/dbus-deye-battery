#!/usr/bin/env python3
"""Compare the per-pack CAN families pack 1 vs pack 2 in preserved captures.

Reads the same candump layouts as analyze-0x400.py (compact ``400#..`` and
plain ``candump -tz`` output, .gz or plain, ``-`` for stdin) but keeps every
frame of every id. For each family in PER_PACK_BASE_IDS it answers, from raw
wire data, the question the dbus layer cannot: do pack 2's frames carry
their own payloads, or a mirror of pack 1's broadcast?

- per-family payload pairing: every pack>=2 frame is compared both with the
  most recent pack 1 frame of the same family (the packs broadcast in
  lockstep, so the last value is the correct partner) and with the set of
  every pack 1 payload seen so far (a slow-moving family can repeat an old
  value); the two counts are reported separately so neither hides the other;
- set overlap: how many distinct payloads pack 2 sent that pack 1 never did;
- the 0x400 family additionally gets per-pack mode/substate histograms,
  cycle counters and balance-mask histories (pack 2's substate bands and
  balancing episodes have never been verified before);
- ids outside the decoder's BATTERY_IDS are inventoried with their distinct
  payloads (unknown-family discovery).
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import importlib.util
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "analyze_0x400", Path(__file__).resolve().parent / "analyze-0x400.py"
)
assert _SPEC is not None and _SPEC.loader is not None
_a400 = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_a400)

LINE = _a400.LINE
_open = _a400._open
MODES = _a400.MODES

PER_PACK_BASE_IDS = (
    0x110, 0x150, 0x200, 0x250, 0x400, 0x500, 0x550, 0x600, 0x650, 0x700, 0x750,
)
#: Bank-level ids the decoder knows (Deye profile set; not per-pack).
BANK_IDS = {
    0x351, 0x355, 0x356, 0x358, 0x359, 0x35A, 0x35C, 0x35E, 0x35F,
    0x361, 0x363, 0x364, 0x371,
}
MAX_DISTINCT = 1000
MAX_EXAMPLES = 3
#: Serial halves: their payloads are device identifiers, so they are counted
#: but never printed as base64/hex examples.
SERIAL_BASES = frozenset({0x600, 0x650})


def all_frames(paths: list[str]):
    """Yield (can_id, timestamp, payload) for every parseable frame."""
    for path in paths:
        with _open(path) as handle:
            for raw in handle:
                match = LINE.match(raw.rstrip("\r\n"))
                if match is None:
                    continue
                can_id = int(match.group("can_id"), 16) & 0x7FF
                compact = match.group("compact")
                if compact is not None:
                    digits = compact
                else:
                    digits = (match.group("spaced") or "").replace(" ", "")
                digits = digits.rstrip("R")
                if len(digits) != 16:
                    continue
                try:
                    payload = bytes.fromhex(digits)
                except ValueError:
                    continue
                yield can_id, float(match.group("timestamp")), payload


def family_base(can_id: int) -> int | None:
    for base in PER_PACK_BASE_IDS:
        if base <= can_id < base + 32:
            return base
    return None


def analyze(paths: list[str]) -> dict:
    total = 0
    ids: Counter[int] = Counter()
    # family base -> state
    fam: dict[int, dict] = {
        base: {
            "packs": Counter(),
            "last_pack1": None,
            "same_as_pack1": 0,
            "same_as_latest": 0,
            "differ_from_pack1": 0,
            "pack1_payloads": set(),
            "pack2_unique": set(),
            "examples": [],
        }
        for base in PER_PACK_BASE_IDS
    }
    # 0x400-family extras, per pack
    mode_substate: dict[int, Counter] = defaultdict(Counter)
    cycles_last: dict[int, int] = {}
    balance_counts: dict[int, Counter] = defaultdict(Counter)
    balance_union: dict[int, int] = defaultdict(int)
    balance_first: dict[int, dict[int, float]] = defaultdict(dict)
    unknown: dict[int, Counter] = defaultdict(Counter)

    for can_id, ts, payload in all_frames(paths):
        total += 1
        ids[can_id] += 1
        base = family_base(can_id)
        if base is not None:
            state = fam[base]
            pack = can_id - base + 1
            state["packs"][pack] += 1
            if pack == 1:
                state["last_pack1"] = payload
                if len(state["pack1_payloads"]) < MAX_DISTINCT:
                    state["pack1_payloads"].add(payload)
            else:
                # Two separate questions, reported separately: is this frame
                # equal to the frame pack 1 sent just before it, and was this
                # payload ever sent by pack 1 at all?
                if state["last_pack1"] is not None:
                    if payload == state["last_pack1"]:
                        state["same_as_latest"] += 1
                if payload in state["pack1_payloads"]:
                    state["same_as_pack1"] += 1
                elif state["last_pack1"] is not None:
                    state["differ_from_pack1"] += 1
                    if base not in SERIAL_BASES and len(state["examples"]) < MAX_EXAMPLES:
                        state["examples"].append(
                            (ts, state["last_pack1"].hex().upper(),
                             payload.hex().upper())
                        )
                if len(state["pack2_unique"]) < MAX_DISTINCT:
                    state["pack2_unique"].add(payload)
            if base == 0x400:
                mode_substate[pack][(MODES.get(payload[0], f"unknown-{payload[0]}"),
                                     int.from_bytes(payload[6:8], "little"))] += 1
                cycles = int.from_bytes(payload[2:4], "little")
                cycles_last[pack] = cycles
                mask = int.from_bytes(payload[4:6], "little")
                balance_counts[pack][mask] += 1
                # Materialise the entry even when the mask is zero, so a pack
                # that never balanced still appears in the union report.
                balance_union[pack] = balance_union[pack] | mask
                if mask:
                    for bit in range(16):
                        if mask & (1 << bit) and bit + 1 not in balance_first[pack]:
                            balance_first[pack][bit + 1] = ts
        elif can_id not in BANK_IDS:
            counter = unknown[can_id]
            digits = payload.hex().upper()
            if digits in counter or len(counter) < MAX_DISTINCT:
                counter[digits] += 1

    return {
        "total_frames": total,
        "ids": {f"0x{can_id:03X}": count for can_id, count in sorted(ids.items())},
        "families": {
            f"0x{base:03X}": {
                "packs": dict(state["packs"]),
                "pack2_frames_equal_to_a_pack1_payload": state["same_as_pack1"],
                "pack2_frames_equal_to_the_latest_pack1_frame": state["same_as_latest"],
                "pack2_frames_differing": state["differ_from_pack1"],
                "distinct_pack2_payloads": len(state["pack2_unique"]),
                "diff_examples": [
                    {"at": ts, "pack1": a, "pack2": b} for ts, a, b in state["examples"]
                ],
            }
            for base, state in fam.items()
        },
        "mode_substate_per_pack": {
            pack: {f"{mode}/substate-{sub}": count
                   for (mode, sub), count in sorted(counter.items())}
            for pack, counter in sorted(mode_substate.items())
        },
        "cycles_last_per_pack": dict(sorted(cycles_last.items())),
        "balance_union_per_pack": {
            pack: f"0x{mask:04X}" for pack, mask in sorted(balance_union.items())
        },
        "balance_mask_top_per_pack": {
            pack: {f"0x{mask:04X}": count for mask, count in
                   sorted(counter.items(), key=lambda kv: -kv[1])[:5]}
            for pack, counter in sorted(balance_counts.items())
        },
        "balance_cells_first_seen": {
            pack: {f"cell-{cell}": round(ts, 1) for cell, ts in sorted(cells.items())}
            for pack, cells in sorted(balance_first.items())
        },
        "unknown_ids": {
            f"0x{can_id:03X}": dict(counter.most_common(10))
            for can_id, counter in sorted(unknown.items())
        },
    }


def render(report: dict) -> str:
    lines: list[str] = []
    lines.append(f"frames: {report['total_frames']}")
    lines.append("id census:")
    for key, count in report["ids"].items():
        lines.append(f"  {key}  {count:9d}")
    lines.append("")
    lines.append("family pairing (pack>=2 vs latest pack-1 payload):")
    for key, state in report["families"].items():
        packs = state["packs"]
        if not packs:
            continue
        lines.append(f"  {key}: packs {packs}"
                     f"  equal-latest {state['pack2_frames_equal_to_the_latest_pack1_frame']}"
                     f"  equal-ever {state['pack2_frames_equal_to_a_pack1_payload']}"
                     f"  differ {state['pack2_frames_differing']}"
                     f"  pack2-distinct {state['distinct_pack2_payloads']}")
        for example in state["diff_examples"]:
            lines.append(f"      diff @{example['at']:.1f}: pack1 {example['pack1']}"
                         f"  pack2 {example['pack2']}")
    lines.append("")
    lines.append("0x400 mode/substate per pack:")
    for pack, histogram in report["mode_substate_per_pack"].items():
        lines.append(f"  pack {pack}:")
        for key, count in histogram.items():
            lines.append(f"    {key:28s} {count:9d}")
    lines.append(f"  cycles last: {report['cycles_last_per_pack']}")
    lines.append("balance masks per pack (top 5):")
    for pack, histogram in report["balance_mask_top_per_pack"].items():
        union = report["balance_union_per_pack"].get(pack, "0x0000")
        lines.append(f"  pack {pack}: {histogram}  union {union}")
        if report["balance_cells_first_seen"].get(pack):
            lines.append(f"    cells first balancing: {report['balance_cells_first_seen'][pack]}")
    lines.append("")
    lines.append("ids outside the decoder's set:")
    for key, payloads in report["unknown_ids"].items():
        lines.append(f"  {key}:")
        for payload, count in payloads.items():
            lines.append(f"      {payload}  x{count}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("captures", nargs="+", help="capture files (.gz, plain, or - for stdin)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    arguments = parser.parse_args()
    report = analyze(arguments.captures)
    if arguments.json:
        import json
        print(json.dumps(report, indent=2))
    else:
        print(render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
