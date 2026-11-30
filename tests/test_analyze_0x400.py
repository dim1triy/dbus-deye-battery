"""Tests for the 0x400 capture analyser."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_TOOL = Path(__file__).resolve().parent.parent / "tools" / "analyze-0x400.py"
_SPEC = importlib.util.spec_from_file_location("analyze_0x400", _TOOL)
analyze = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(analyze)

frames = analyze.frames
summarize = analyze.summarize

# Plain ``candump -tz`` layout, as the GX sticky writes it.
SPACED = "(10.0) can0  400   [8]  00 00 02 00 00 00 03 00"
# Compact layout the fork's own parser consumes (as the installer's capture
# helper would produce); 0x401 is pack 2, so the pack shift is covered too.
COMPACT = "(20.5) can0 401#0101020005000300 R"
# Neighbouring id and junk must be skipped silently.
OTHER_ID = "(30.0) can0  355   [8]  64 00 64 00 00 00 00 00"
GARBAGE = "not a candump line at all"


def _write(tmp_path, *lines: str) -> list[str]:
    capture = tmp_path / "capture.log"
    capture.write_text("\n".join(lines) + "\n", encoding="ascii")
    return [str(capture)]


def test_both_candump_layouts_parse_and_summarize(tmp_path):
    captures = _write(tmp_path, SPACED, COMPACT, OTHER_ID, GARBAGE)
    report = summarize(frames(captures))

    assert report["total_frames"] == 2
    # 0x400 is pack 1, 0x401 is pack 2.
    assert report["packs"] == {1: 1, 2: 1}
    assert report["mode_substate_counts"] == {
        "charge/substate-3": 1,
        "standstill/substate-3": 1,
    }
    assert report["substates_per_pack"] == {1: [3], 2: [3]}
    assert report["cycles_last_per_pack"] == {1: 2, 2: 2}
    assert report["cycle_decreases"] == []


def test_balance_mask_and_union(tmp_path):
    captures = _write(tmp_path, COMPACT)
    report = summarize(frames(captures))

    assert report["balance_mask_counts"] == {"0x0005": 1}
    assert report["balance_union_mask"] == "0x0005"
    assert sorted(report["balance_cells_first_seen"]) == ["cell-1", "cell-3"]


def test_fault_levels_are_named(tmp_path):
    # Byte 1 carries the fault level (0 none, 1 minor, 2 major).
    captures = _write(
        tmp_path,
        "(1.0) can0 400#0001000000000300 R",
        "(2.0) can0 400#0002000000000300 R",
    )
    report = summarize(frames(captures))
    assert report["fault_counts"] == {"minor": 1, "major": 1}
