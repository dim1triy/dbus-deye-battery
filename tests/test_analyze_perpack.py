"""Tests for the per-pack family comparison analyser."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_TOOL = Path(__file__).resolve().parent.parent / "tools" / "analyze-perpack.py"
_SPEC = importlib.util.spec_from_file_location("analyze_perpack", _TOOL)
assert _SPEC is not None and _SPEC.loader is not None
analyze_perpack = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(analyze_perpack)

analyze = analyze_perpack.analyze
family_base = analyze_perpack.family_base

# Curated real-wire excerpt from a live two-pack SE-F5 Pro-C bank:
# per-pack pairs for every family, pack-2's substate-18 episode, both
# packs' balancing masks, and the PCS's own constant 0x305/0x307. The
# serial halves (0x600/0x650) are deliberately absent.
FIXTURE = Path(__file__).resolve().parent / "data" / "deye-se-f5p2-perpack-pairs.log"


def _write(tmp_path, *lines: str) -> list[str]:
    capture = tmp_path / "capture.log"
    capture.write_text("\n".join(lines) + "\n", encoding="ascii")
    return [str(capture)]


def test_family_base_classification():
    assert family_base(0x400) == 0x400
    assert family_base(0x401) == 0x400
    assert family_base(0x111) == 0x110
    assert family_base(0x751) == 0x750
    # Bank frames and the PCS's own frames are not per-pack families.
    assert family_base(0x355) is None
    assert family_base(0x305) is None


def test_pairing_counts_equal_and_differ(tmp_path):
    captures = _write(
        tmp_path,
        "(1.0) can0 150#110234006103E803",   # pack 1, payload A
        "(1.1) can0 151#110234006103E803",   # pack 2, payload A -> equal
        "(2.0) can0 150#11022B006103E803",   # pack 1, payload B
        "(2.1) can0 151#110243005F03E803",   # pack 2, payload C -> differ
    )
    report = analyze(captures)

    assert report["families"]["0x150"]["packs"] == {1: 2, 2: 2}
    assert report["families"]["0x150"]["pack2_frames_equal_to_a_pack1_payload"] == 1
    assert report["families"]["0x150"]["pack2_frames_differing"] == 1
    example = report["families"]["0x150"]["diff_examples"][0]
    assert example["pack1"] == "11022B006103E803"
    assert example["pack2"] == "110243005F03E803"


def test_render_survives_a_pack_that_never_balanced(tmp_path):
    # A healthy capture with no balancing episode is the common case; the
    # union report must still have an entry for every pack.
    captures = _write(
        tmp_path,
        "(1.0) can0 400#0000000000000300",
        "(2.0) can0 401#0000000000000300",
    )
    report = analyze(captures)
    text = analyze_perpack.render(report)
    assert "pack 1" in text and "pack 2" in text
    assert "union 0x0000" in text


def test_latest_and_ever_metrics_are_reported_separately(tmp_path):
    captures = _write(
        tmp_path,
        "(1.0) can0 150#110234006103E803",   # pack 1, payload A
        "(1.1) can0 151#110234006103E803",   # pack 2, latest -> equal
        "(2.0) can0 150#11022B006103E803",   # pack 1, payload B
        "(2.1) can0 151#110234006103E803",   # pack 2, payload A again
    )
    family = analyze(captures)["families"]["0x150"]
    assert family["pack2_frames_equal_to_the_latest_pack1_frame"] == 1
    assert family["pack2_frames_equal_to_a_pack1_payload"] == 2
    assert family["pack2_frames_differing"] == 0


def test_real_fixture_pairs_and_balance():
    report = analyze([str(FIXTURE)])

    # Privacy: the serial halves never ship in a fixture.
    assert "0x600" not in report["ids"]
    assert "0x650" not in report["ids"]

    # Pack 2 carries its own payloads where the packs genuinely differ.
    for base, differing in (("0x150", 6), ("0x200", 6), ("0x250", 3),
                            ("0x550", 3), ("0x700", 3)):
        assert report["families"][base]["pack2_frames_differing"] == differing, base
        assert report["families"][base]["pack2_frames_equal_to_a_pack1_payload"] == 0, base
    # Firmware-class frames are legitimately identical across packs.
    for base, equal in (("0x500", 3), ("0x750", 2)):
        assert report["families"][base]["pack2_frames_equal_to_a_pack1_payload"] == equal, base
        assert report["families"][base]["pack2_frames_differing"] == 0, base

    # The mode/substate bands hold for pack 2, and its substate-18
    # episode (the live sibling of the old 0x12 loose observation) ships.
    pack2 = report["mode_substate_per_pack"][2]
    assert pack2["charge/substate-15"] >= 1
    assert pack2["discharge/substate-9"] >= 1
    assert pack2["standstill/substate-3"] >= 1
    assert pack2["standstill/substate-18"] == 6
    assert 18 not in {int(key.rsplit("-", 1)[1])
                     for key in report["mode_substate_per_pack"][1]}

    # Both packs balance, with different cell sets; pack 2's masks are
    # NOT palindromic, which is the byte-order evidence for the
    # little-endian bit reading.
    assert report["balance_union_per_pack"][1] == "0x2222"
    assert report["balance_union_per_pack"][2] == "0x4403"
    assert sorted(report["balance_cells_first_seen"][1]) == [
        "cell-10", "cell-14", "cell-2", "cell-6",
    ]
    assert sorted(report["balance_cells_first_seen"][2]) == [
        "cell-1", "cell-11", "cell-15", "cell-2",
    ]
    assert "0x4402" in report["balance_mask_top_per_pack"][2]

    # The cycle counters moved to 3 inside the capture, both packs.
    assert report["cycles_last_per_pack"] == {1: 3, 2: 3}

    # The PCS's own frames are constant: all-zero 0x305 and the
    # "12345678" + ASCII "VIC" marker in 0x307.
    assert report["unknown_ids"]["0x305"] == {"0000000000000000": 3}
    assert report["unknown_ids"]["0x307"] == {"1234567856494300": 3}
