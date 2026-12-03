"""Knee guard: the published CCL is clamped down near the cell knee.

The guard may only LOWER the BMS charge current request (never raise it) and
must stay silent without fresh cell data - the driver does not invent limits.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from deye_virtual_battery.cache import VirtualBatteryCache
from deye_virtual_battery.candump import parse_candump_line
from deye_virtual_battery.dbus_model import build_mock_dbus_model
from deye_virtual_battery.policy import (
    PolicyConfig,
    evaluate_policy,
    taper_charge_current,
)


def frame(can_id: str, payload: str, timestamp: float = 1000.0, direction: str = "R"):
    return parse_candump_line(f"({timestamp:.6f}) can0 {can_id}#{payload} {direction}")


def charging_cache(*, max_cell_mv: int) -> VirtualBatteryCache:
    """A charging bank (charge MOS closed) with a configurable top cell."""

    cells = (
        max_cell_mv.to_bytes(2, "little")
        + max(0, max_cell_mv - 20).to_bytes(2, "little")
        + bytes.fromhex("E600E600")
    ).hex().upper()
    cache = VirtualBatteryCache()
    cache.apply_all(
        (
            frame("110", "0000000000000031", 1000.00),
            frame("200", cells, 1000.01),
            frame("351", "48024408FC08E001", 1000.02),
            frame("355", "6400640000000000", 1000.03),
            frame("356", "E6140000E6000000", 1000.04),
            frame("359", "0000000000000000", 1000.05),
            frame("35C", "4000000000000000", 1000.06),
            frame("35E", "44593030311CFC08", 1000.07),
            frame("361", "2D0D080DE600E600", 1000.08),
            frame("364", "0101000001000000", 1000.09),
            frame("371", "4408FC0800000000", 1000.10),
            frame("400", "0000000000001200", 1000.11),
        )
    )
    return cache


def test_ladder_boundaries():
    config = PolicyConfig()
    # Below the first rung: the request passes untouched.
    assert taper_charge_current(3.549, 100.0, config) == 100.0
    assert taper_charge_current(3.550, 100.0, config) == 8.0
    assert taper_charge_current(3.599, 100.0, config) == 8.0
    assert taper_charge_current(3.600, 100.0, config) == 4.0
    assert taper_charge_current(3.629, 100.0, config) == 4.0
    assert taper_charge_current(3.630, 100.0, config) == 1.5
    assert taper_charge_current(3.649, 100.0, config) == 1.5
    # No 0 A rung: zeroing charge belongs to the 3.65 V stop, which also
    # raises the alarm and blocks the CVL.  The ladder may only throttle.
    assert taper_charge_current(3.650, 100.0, config) == 1.5
    assert taper_charge_current(3.700, 100.0, config) == 1.5
    assert all(cap > 0 for _, cap in config.taper_steps)


def test_guard_only_ever_lowers_the_bms_request():
    config = PolicyConfig()
    voltage = 3.0
    while voltage <= 3.7:
        for requested in (0.0, 0.5, 1.5, 4.0, 8.0, 15.0, 49.9, 120.0, 250.0):
            guarded = taper_charge_current(voltage, requested, config)
            assert guarded is not None
            assert 0.0 <= guarded <= requested, (voltage, requested, guarded)
        voltage = round(voltage + 0.005, 3)


def test_an_empty_ladder_disables_the_guard():
    config = PolicyConfig(taper_steps=())
    assert taper_charge_current(3.7, 42.0, config) == 42.0


def test_a_malformed_ladder_is_refused_at_construction():
    with pytest.raises(ValueError):
        PolicyConfig(taper_steps=((3.60, 4.0), (3.55, 8.0)))
    with pytest.raises(ValueError):
        PolicyConfig(taper_steps=((3.55, 4.0), (3.60, 8.0)))
    with pytest.raises(ValueError):
        PolicyConfig(taper_steps=((3.55, -1.0),))


def test_no_cell_data_means_no_clamp():
    config = PolicyConfig()
    assert taper_charge_current(None, 42.0, config) == 42.0
    assert taper_charge_current(3.7, None, config) is None


def test_policy_clamps_the_ccl_and_reports_the_taper():
    policy = evaluate_policy(charging_cache(max_cell_mv=3571).snapshot(at=1000.2))

    assert policy["critical_data_ready"] is True
    # The BMS requested 211.6 A; the top cell at 3.571 V puts it on the
    # first rung, so the published CCL becomes 8 A - never more.
    assert policy["raw_limits"]["ccl_a"] == 211.6
    assert policy["effective_limits"]["ccl_a"] == 8.0
    assert policy["charge_taper"]["active"] is True
    assert policy["charge_taper"]["cap_a"] == 8.0
    assert policy["charge_taper"]["max_cell_v"] == 3.571


def test_policy_leaves_the_ccl_alone_below_the_first_rung():
    policy = evaluate_policy(charging_cache(max_cell_mv=3500).snapshot(at=1000.2))

    assert policy["effective_limits"]["ccl_a"] == 211.6
    assert policy["charge_taper"]["active"] is False
    assert policy["charge_taper"]["cap_a"] is None


def test_dbus_model_publishes_the_taper_state():
    model = build_mock_dbus_model(charging_cache(max_cell_mv=3632).snapshot(at=1000.2))
    paths = model["paths"]

    assert paths["/Info/MaxChargeCurrent"] == 1.5
    assert paths["/Diagnostics/ChargeTaper"] == 1
    assert paths["/Diagnostics/Deye/ChargeTaperCap"] == 1.5


@pytest.mark.parametrize("max_cell_mv", [3500, 3571, 3632, 3650])
def test_discharge_limit_is_never_touched(max_cell_mv: int):
    policy = evaluate_policy(charging_cache(max_cell_mv=max_cell_mv).snapshot(at=1000.2))
    assert policy["effective_limits"]["dcl_a"] == 230.0


# Real-wire window around the observed 3.651 V runner-cell crossing
# (2026-11-30 part p2226): the bank frame carries the true cell maximum.
CROSSING = (
    Path(__file__).resolve().parent
    / "data"
    / "policy"
    / "deye-se-f5p2-crossing-window.log"
)


def two_pack_cache(
    *,
    pack2_charge_open: bool = False,
    pack2_flags_frame: bool = True,
    per_pack_cells: bool = True,
    pack2_cells_frame: bool = True,
) -> VirtualBatteryCache:
    """Pack 1 moderate, pack 2 ahead; the bank frame reports the worst cell."""

    pack1_cells = (3500).to_bytes(2, "little").hex().upper() + "D00CE600E600"
    pack2_cells = (3650).to_bytes(2, "little").hex().upper() + "F00CE600E600"
    bank_cells = (3650).to_bytes(2, "little").hex().upper() + "F00CE600E600"
    pack2_flags = "0000000000000021" if pack2_charge_open else "0000000000000031"
    frames = [
        frame("110", "0000000000000031", 1000.00),
        frame("351", "48024408FC08E001", 1000.02),
        frame("355", "6400640000000000", 1000.03),
        frame("356", "E6140000E6000000", 1000.04),
        frame("359", "0000000000000000", 1000.05),
        frame("35C", "4000000000000000", 1000.06),
        frame("35E", "44593030311CFC08", 1000.07),
        frame("361", bank_cells, 1000.08),
        # The master counts two packs, as a real parallel bank does.
        frame("364", "0200000002000000", 1000.09),
        frame("371", "4408FC0800000000", 1000.10),
        frame("400", "0000000000001200", 1000.11),
    ]
    if pack2_flags_frame:
        frames.append(frame("111", pack2_flags, 1000.005))
    if per_pack_cells:
        frames.append(frame("200", pack1_cells, 1000.01))
        if pack2_cells_frame:
            frames.append(frame("201", pack2_cells, 1000.015))
    cache = VirtualBatteryCache()
    cache.apply_all(tuple(sorted(frames, key=lambda each: each.timestamp)))
    return cache


def test_an_isolated_fuller_pack_does_not_throttle_the_charging_one():
    # Pack 2 has charge MOS open (the bank finished it) and its cells sit at
    # 3.650 V; the bank frame still reports that worst cell.  The guard must
    # ignore the isolated pack: pack 1 at 3.500 V charges untapered.
    policy = evaluate_policy(two_pack_cache(pack2_charge_open=True).snapshot(at=1000.2))

    assert policy["charge_taper"]["max_cell_v"] == 3.500
    assert policy["charge_taper"]["bank_max_cell_v"] == 3.650
    assert policy["charge_taper"]["active"] is False
    assert policy["effective_limits"]["ccl_a"] == 211.6


def test_a_charging_fuller_pack_still_throttles_the_bank():
    # Same cells with pack 2 still accepting charge: the worst cell governs.
    policy = evaluate_policy(two_pack_cache(pack2_charge_open=False).snapshot(at=1000.2))

    assert policy["charge_taper"]["max_cell_v"] == 3.650
    assert policy["charge_taper"]["active"] is True
    assert policy["effective_limits"]["ccl_a"] == 1.5


def test_a_partial_per_pack_coverage_falls_back_to_the_bank_frame():
    # Pack 2 charges (MOS closed) but its own extrema frame never arrived.
    # The bank frame still carries its 3.649 V peak, so the guard must use it
    # instead of quietly throttling by pack 1's 3.500 V only.
    policy = evaluate_policy(
        two_pack_cache(pack2_cells_frame=False).snapshot(at=1000.2)
    )

    assert policy["charge_taper"]["max_cell_v"] == 3.650
    assert policy["charge_taper"]["active"] is True
    assert policy["effective_limits"]["ccl_a"] == 1.5


def test_a_pack_counted_in_0x364_but_never_seen_is_covered():
    # Pack 2 has sent nothing at all, but the master counts two packs.  The
    # unseen pack may be the one charging, so the bank frame covers it.
    cache = two_pack_cache(pack2_flags_frame=False, pack2_cells_frame=False)
    policy = evaluate_policy(cache.snapshot(at=1000.2))

    assert policy["charge_taper"]["max_cell_v"] == 3.650
    assert policy["charge_taper"]["active"] is True


def test_an_unknown_pack_mos_state_counts_as_charging():
    # No 0x111 for pack 2, so its charge MOS is unknown rather than open.
    # Unknown must be treated as charging: throttling a pack that turns out
    # to be idle costs a little current, not throttling one that is charging
    # costs the cell.
    policy = evaluate_policy(
        two_pack_cache(pack2_flags_frame=False).snapshot(at=1000.2)
    )

    assert policy["charge_taper"]["max_cell_v"] == 3.650
    assert policy["charge_taper"]["active"] is True
    assert policy["effective_limits"]["ccl_a"] == 1.5


def test_without_per_pack_cells_the_bank_frame_governs():
    # Only the bank frame carries cell extremes: the guard cannot split the
    # bank, so it falls back to the bank maximum instead of skipping the clamp.
    policy = evaluate_policy(
        two_pack_cache(per_pack_cells=False).snapshot(at=1000.2)
    )

    assert policy["charge_taper"]["max_cell_v"] == 3.650
    assert policy["charge_taper"]["bank_max_cell_v"] == 3.650
    assert policy["charge_taper"]["active"] is True
    assert policy["effective_limits"]["ccl_a"] == 1.5


def _frames():
    return [
        parse_candump_line(line.strip())
        for line in CROSSING.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]


def _policy_at(timestamp: float) -> dict:
    cache = VirtualBatteryCache()
    cache.apply_all([frame for frame in _frames() if frame.timestamp <= timestamp])
    return evaluate_policy(cache.snapshot(at=timestamp))


def test_replay_of_the_real_crossing_window():
    # Top cell 3.559 V: first rung, the guard publishes 8 A (BMS asked 20).
    policy = _policy_at(929.5)
    assert policy["charge_taper"]["max_cell_v"] == 3.559
    assert policy["raw_limits"]["ccl_a"] == 20.0
    assert policy["effective_limits"]["ccl_a"] == 8.0

    # Runner at 3.649 V: the guard holds 1.5 A, no alarm yet.
    policy = _policy_at(1009.5)
    assert policy["charge_taper"]["max_cell_v"] == 3.649
    assert policy["effective_limits"]["ccl_a"] == 1.5
    assert policy["standard_alarms"]["/Alarms/HighCellVoltage"] == 0

    # The 3.651 V sample: the hard stop and alarm win (existing behaviour).
    policy = _policy_at(1011.5)
    assert policy["charge_taper"]["max_cell_v"] == 3.651
    assert policy["standard_alarms"]["/Alarms/HighCellVoltage"] == 2
    assert policy["effective_limits"]["ccl_a"] == 0.0

    # At 1012.5 the per-pack frame still says 3.649 V (one frame behind the
    # bank frame's 3.651 V).  The STOP IS BANK-WIDE: the guard's narrower
    # view must never weaken protection, so the alarm and the veto hold.
    policy = _policy_at(1012.5)
    assert policy["charge_taper"]["max_cell_v"] == 3.649
    assert policy["charge_taper"]["bank_max_cell_v"] == 3.651
    assert policy["standard_alarms"]["/Alarms/HighCellVoltage"] == 2
    assert policy["effective_limits"]["ccl_a"] == 0.0

    # Pack 2's runner left the guard's view (its charge MOS opened): pack 1
    # charges again at the first rung even though the bank frame still
    # reports the isolated pack's peak.
    policy = _policy_at(1015.5)
    assert policy["charge_taper"]["max_cell_v"] == 3.578
    assert policy["charge_taper"]["bank_max_cell_v"] == 3.646
    assert policy["effective_limits"]["ccl_a"] == 8.0
