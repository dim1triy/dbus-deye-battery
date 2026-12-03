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

# Curated real-wire excerpt from a live Deye SE-F5 Pro-C: every
# mode/substate pair of the docs/protocol-notes.md table, a balancing
# episode (cells 2/6/10) and a stable cycle counter; pack 1 frames only
# (the captures were taken with the 400:7FF filter).
REAL = Path(__file__).resolve().parent / "data" / "deye-se-f5p-0x400-modes.log"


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


def test_render_handles_a_capture_without_0x400(tmp_path):
    # A shifted-id bank sends this family as 0x000.., so "no 0x400 frames" is
    # a normal input, not a crash.
    captures = _write(tmp_path, OTHER_ID, GARBAGE)
    report = summarize(frames(captures))
    text = analyze.render(report)
    assert text.startswith("frames: 0")
    assert "shifted id layout" in text


def test_render_reports_a_normal_capture(tmp_path):
    captures = _write(tmp_path, SPACED, COMPACT)
    text = analyze.render(summarize(frames(captures)))
    assert "frames: 2 over" in text
    assert "charge/substate-3" in text
    assert "0x0005" in text


def test_real_excerpt_backs_the_protocol_notes_table():
    report = summarize(frames([str(REAL)]))
    counts = report["mode_substate_counts"]

    # The dominant pairs of the docs/protocol-notes.md table, all present.
    for pair in ("standstill/substate-3", "charge/substate-15",
                 "discharge/substate-9"):
        assert counts[pair] >= 60, pair

    # Every substate value the wire has shown, pack 1 only (400:7FF filter).
    assert report["substates_per_pack"] == {1: [1, 2, 3, 7, 8, 9, 13, 14, 15]}
    assert set(report["packs"]) == {1}

    # A healthy bank and a stable cycle counter.
    assert report["fault_counts"] == {"none": report["total_frames"]}
    assert report["cycle_decreases"] == []
    assert report["cycles_last_per_pack"] == {1: 2}

    # The balancing episode: bits are cell numbers, little-endian.
    assert report["balance_union_mask"] == "0x0222"
    assert sorted(report["balance_cells_first_seen"]) == [
        "cell-10", "cell-2", "cell-6",
    ]
