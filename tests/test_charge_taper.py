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
from deye_virtual_battery.decoder import DeyeDecoder
from deye_virtual_battery.policy import (
    PolicyConfig,
    evaluate_policy,
    parse_balance_steps,
    parse_cell_voltage,
    parse_step_table,
    taper_charge_current,
)

ROOT = Path(__file__).resolve().parent.parent


def frame(can_id: str, payload: str, timestamp: float = 1000.0, direction: str = "R"):
    return parse_candump_line(f"({timestamp:.6f}) can0 {can_id}#{payload} {direction}")


def charging_cache(*, max_cell_mv: int, spread_mv: int = 20) -> VirtualBatteryCache:
    """A charging bank (charge MOS closed) with a configurable top cell."""

    cells = (
        max_cell_mv.to_bytes(2, "little")
        + max(0, max_cell_mv - spread_mv).to_bytes(2, "little")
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
    assert taper_charge_current(3.600, 100.0, config) == 1.5
    assert taper_charge_current(3.629, 100.0, config) == 1.5
    assert taper_charge_current(3.630, 100.0, config) == 0.7
    assert taper_charge_current(3.649, 100.0, config) == 0.7
    # No 0 A rung: zeroing charge belongs to the 3.65 V stop, which also
    # raises the alarm and blocks the CVL.  The ladder may only throttle.
    assert taper_charge_current(3.650, 100.0, config) == 0.7
    assert taper_charge_current(3.700, 100.0, config) == 0.7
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

    assert paths["/Info/MaxChargeCurrent"] == 0.7
    assert paths["/Diagnostics/ChargeTaper"] == 1
    assert paths["/Diagnostics/Deye/ChargeTaperCap"] == 0.7
    # The spread the slow top reacts to is published, not just inferred.
    assert paths["/Diagnostics/Deye/CellSpread"] == 20.0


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
    pack1_charge_open: bool = False,
    pack2_flags_frame: bool = True,
    per_pack_cells: bool = True,
    pack2_cells_frame: bool = True,
    pack1_max_mv: int = 3500,
    pack1_min_mv: int = 3420,
) -> VirtualBatteryCache:
    """Pack 1 moderate, pack 2 ahead; the bank frame reports the worst cell."""

    pack1_cells = (
        pack1_max_mv.to_bytes(2, "little").hex().upper()
        + pack1_min_mv.to_bytes(2, "little").hex().upper()
        + "E600E600"
    )
    pack2_cells = (3650).to_bytes(2, "little").hex().upper() + "F00CE600E600"
    bank_cells = (3650).to_bytes(2, "little").hex().upper() + "F00CE600E600"
    pack1_flags = "0000000000000021" if pack1_charge_open else "0000000000000031"
    pack2_flags = "0000000000000021" if pack2_charge_open else "0000000000000031"
    frames = [
        frame("110", pack1_flags, 1000.00),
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
    assert policy["effective_limits"]["ccl_a"] == 0.7


def test_a_partial_per_pack_coverage_falls_back_to_the_bank_frame():
    # Pack 2 charges (MOS closed) but its own extrema frame never arrived.
    # The bank frame still carries its 3.649 V peak, so the guard must use it
    # instead of quietly throttling by pack 1's 3.500 V only.
    policy = evaluate_policy(
        two_pack_cache(pack2_cells_frame=False).snapshot(at=1000.2)
    )

    assert policy["charge_taper"]["max_cell_v"] == 3.650
    assert policy["charge_taper"]["active"] is True
    assert policy["effective_limits"]["ccl_a"] == 0.7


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
    assert policy["effective_limits"]["ccl_a"] == 0.7


def test_without_per_pack_cells_the_bank_frame_governs():
    # Only the bank frame carries cell extremes: the guard cannot split the
    # bank, so it falls back to the bank maximum instead of skipping the clamp.
    policy = evaluate_policy(
        two_pack_cache(per_pack_cells=False).snapshot(at=1000.2)
    )

    assert policy["charge_taper"]["max_cell_v"] == 3.650
    assert policy["charge_taper"]["bank_max_cell_v"] == 3.650
    assert policy["charge_taper"]["active"] is True
    assert policy["effective_limits"]["ccl_a"] == 0.7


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
    # Top cell 3.559 V: the knee ladder says 8 A, but this bank was carrying a
    # 126 mV intra-pack spread, so the slow top takes it to 4 A (BMS asked 20).
    policy = _policy_at(929.5)
    assert policy["charge_taper"]["max_cell_v"] == 3.559
    assert policy["charge_taper"]["spread_mv"] == 126.0
    assert policy["raw_limits"]["ccl_a"] == 20.0
    assert policy["effective_limits"]["ccl_a"] == 4.0

    # Runner at 3.649 V: the last rung holds 0.7 A, no alarm yet.
    policy = _policy_at(1009.5)
    assert policy["charge_taper"]["max_cell_v"] == 3.649
    assert policy["effective_limits"]["ccl_a"] == 0.7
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
    # Pack 1 is imbalanced in its own right, so the slow top holds 2 A even
    # though the knee ladder's first rung would allow 8.
    assert policy["charge_taper"]["spread_mv"] >= 150.0
    assert policy["effective_limits"]["ccl_a"] == 2.0


def test_ladder_can_be_installed_from_config():
    # The installer config is a shell string, so the syntax is checked at the
    # boundary; the ladder itself is still validated by PolicyConfig.
    steps = parse_step_table("3.55:8, 3.60:1.5,3.63:0.7")
    assert steps == ((3.55, 8.0), (3.6, 1.5), (3.63, 0.7))
    assert PolicyConfig(taper_steps=steps).taper_steps == steps


def test_a_malformed_ladder_refuses_to_start():
    for text, message in (
        ("3.55=8", "is not VALUE:CAP"),
        ("3.55:eight", "is not two numbers"),
        ("", "empty"),
        (", ,", "empty"),
    ):
        with pytest.raises(ValueError, match=message):
            parse_step_table(text)
    # A syntactically valid but nonsensical ladder must not install either.
    with pytest.raises(ValueError, match="ascending"):
        PolicyConfig(taper_steps=parse_step_table("3.60:1.5,3.55:8"))


def test_the_installer_passes_the_ladder_through():
    run = (ROOT / "install" / "service" / "run").read_text()
    assert "TAPER_STEPS=" in run
    assert '--taper-steps "$TAPER_STEPS"' in run
    assert "TAPER_STEPS=" in (ROOT / "install" / "config.example").read_text()


def test_a_wide_intra_pack_spread_slows_the_top():
    # 3.50 V top cell, 120 mV spread, BMS asking 211.6 A: the knee ladder is
    # silent (below 3.55) but the slow top clamps to 4 A, which is the whole
    # point - the balancer needs time, not a lower peak.
    policy = evaluate_policy(
        charging_cache(max_cell_mv=3500, spread_mv=120).snapshot(at=1000.2)
    )
    assert policy["charge_taper"]["spread_mv"] == 120.0
    assert policy["charge_taper"]["balance_active"] is True
    assert policy["charge_taper"]["balance_cap_a"] == 4.0
    assert policy["effective_limits"]["ccl_a"] == 4.0


def test_a_wider_spread_slows_it_further():
    # Above the first rung both mechanisms apply and the lower cap wins.
    policy = evaluate_policy(
        charging_cache(max_cell_mv=3550, spread_mv=160).snapshot(at=1000.2)
    )
    assert policy["charge_taper"]["balance_cap_a"] == 2.0
    assert policy["effective_limits"]["ccl_a"] == 2.0


def test_a_balanced_pack_keeps_the_bms_request():
    policy = evaluate_policy(
        charging_cache(max_cell_mv=3500, spread_mv=40).snapshot(at=1000.2)
    )
    assert policy["charge_taper"]["balance_active"] is False
    assert policy["effective_limits"]["ccl_a"] == 211.6


def test_the_slow_top_ignores_a_spread_below_the_balance_threshold():
    # LFP packs are also spread out at the bottom knee; slowing there costs
    # charge time and buys the balancer nothing.
    policy = evaluate_policy(
        charging_cache(max_cell_mv=3300, spread_mv=300).snapshot(at=1000.2)
    )
    assert policy["charge_taper"]["balance_active"] is False
    assert policy["effective_limits"]["ccl_a"] == 211.6


def test_a_nonsense_balance_table_is_refused():
    with pytest.raises(ValueError, match="ascending spread"):
        PolicyConfig(balance_spread_steps=((150.0, 3.0), (100.0, 6.0)))
    with pytest.raises(ValueError, match="never increase"):
        PolicyConfig(balance_spread_steps=((100.0, 3.0), (150.0, 6.0)))
    with pytest.raises(ValueError, match="positive"):
        PolicyConfig(balance_spread_steps=((100.0, 0.0),))


def test_the_installer_passes_the_balance_table_through():
    run = (ROOT / "install" / "service" / "run").read_text()
    assert "BALANCE_SPREAD_STEPS=" in run
    assert '--balance-spread-steps "$BALANCE_SPREAD_STEPS"' in run
    assert "BALANCE_SPREAD_STEPS=" in (ROOT / "install" / "config.example").read_text()


def test_an_isolated_pack_cannot_demand_the_slow_top():
    # Pack 2 is isolated at 3.650 V, so the *bank* maximum clears the 3.45 V
    # gate.  Pack 1 is charging at 3.30 V with a 120 mV spread - below the
    # balance threshold, where the balancer does nothing - and must not be
    # throttled on the isolated pack's say-so.
    cache = two_pack_cache(
        pack2_charge_open=True, pack1_max_mv=3300, pack1_min_mv=3180
    )
    policy = evaluate_policy(cache.snapshot(at=1000.2))
    assert policy["charge_taper"]["spread_mv"] == 120.0
    assert policy["charge_taper"]["balance_active"] is False
    assert policy["effective_limits"]["ccl_a"] == 211.6


def test_no_charging_pack_means_no_spread_to_report():
    # Both packs isolated: the bank frame still spans 3.46..3.65 V, but there
    # is no charging pack to describe, so /Diagnostics/Deye/CellSpread must not
    # invent a cross-pack number.
    cache = two_pack_cache(
        pack1_charge_open=True,
        pack2_charge_open=True,
        pack1_max_mv=3460,
        pack1_min_mv=3420,
    )
    policy = evaluate_policy(cache.snapshot(at=1000.2))
    assert policy["charge_taper"]["spread_mv"] is None
    assert policy["charge_taper"]["balance_active"] is False
    # Charge is refused for a different reason: the bank's charge MOS is open.
    assert policy["effective_limits"]["ccl_a"] == 0.0


def test_a_zero_cap_is_refused_in_the_knee_ladder():
    # A 0 A rung blocks charge without the 3.65 V stop, its alarm or the
    # blocked CVL - the ladder must not be able to create that from config.
    with pytest.raises(ValueError, match="positive current cap"):
        PolicyConfig(taper_steps=parse_step_table("3.55:8,3.65:0"))


def test_the_slow_top_can_be_switched_off_explicitly():
    # Empty means "default" (it is what an upgrade without the key gets), so
    # disabling needs its own token.
    assert parse_balance_steps("off") == ()
    assert parse_balance_steps(" none ") == ()
    assert parse_balance_steps("100:6") == ((100.0, 6.0),)
    config = PolicyConfig(balance_spread_steps=parse_balance_steps("off"))
    policy = evaluate_policy(
        charging_cache(max_cell_mv=3500, spread_mv=200).snapshot(at=1000.2),
        config=config,
    )
    assert config.balance_spread_steps == ()
    assert policy["charge_taper"]["balance_active"] is False


def test_the_two_clamps_compose_as_a_minimum_everywhere():
    # The knee ladder and the slow top have different inputs and no shared
    # state, so the only way they can interact is through min().  Prove it
    # across the whole band: at every (voltage, spread) the published CCL is
    # exactly what each mechanism alone would demand, whichever is lower -
    # never a blend, never above either of them, never above the BMS request.
    config = PolicyConfig()
    requested = 211.6
    voltage = 3.30
    while voltage <= 3.6505:
        for spread in (20, 99, 100, 149, 150, 220):
            policy = evaluate_policy(
                charging_cache(
                    max_cell_mv=round(voltage * 1000), spread_mv=spread
                ).snapshot(at=1000.2),
                config=config,
            )
            expected = taper_charge_current(voltage, requested, config)
            if voltage >= config.balance_start_cell_v:
                # Read the table from the config: a hardcoded copy here drifts
                # the moment the default is retuned.
                balance = None
                for threshold_mv, cap_a in config.balance_spread_steps:
                    if spread >= threshold_mv:
                        balance = cap_a
                if balance is not None:
                    expected = min(expected, balance)
            published = policy["effective_limits"]["ccl_a"]
            assert published == expected, (voltage, spread, published, expected)
            assert published <= requested
        voltage = round(voltage + 0.005, 3)


def test_the_balance_gate_can_be_installed_from_config():
    assert parse_cell_voltage("3.40") == 3.40
    assert parse_cell_voltage(" 3.4 ") == 3.4
    config = PolicyConfig(balance_start_cell_v=parse_cell_voltage("3.40"))
    assert config.balance_start_cell_v == 3.40


def test_a_nonsense_balance_gate_refuses_to_start():
    # Syntax errors (typo, NaN, inf, zero) must stop the service, not move
    # the gate to a value that silently disables the slow top.
    for text in ("", "eight", "nan", "inf", "-1", "0"):
        with pytest.raises(ValueError):
            parse_cell_voltage(text)
    # Syntactically valid, but at or above the 3.65 V stop it can never engage.
    for value in (3.65, 3.70):
        with pytest.raises(ValueError, match="below high_cell_protection_v"):
            PolicyConfig(balance_start_cell_v=value)
    # A direct API call with a non-number must be refused too.
    with pytest.raises(ValueError, match="below high_cell_protection_v"):
        PolicyConfig(balance_start_cell_v="3.40")  # type: ignore[arg-type]


def test_the_installer_passes_the_balance_gate_through():
    run = (ROOT / "install" / "service" / "run").read_text()
    assert "BALANCE_START_CELL_V=" in run
    assert '--balance-start-cell-v "$BALANCE_START_CELL_V"' in run
    assert "BALANCE_START_CELL_V=" in (ROOT / "install" / "config.example").read_text()


def test_a_configured_gate_moves_the_slow_top():
    # 3.42 V top cell, 120 mV spread, BMS asking 211.6 A: the knee ladder is
    # silent (below 3.55) and the default 3.45 V gate keeps the slow top off,
    # while a site-calibrated 3.40 V gate engages the 4 A cap.  The knob must
    # actually move behaviour, not just parse.
    snapshot = charging_cache(max_cell_mv=3420, spread_mv=120).snapshot(at=1000.2)
    default = evaluate_policy(snapshot)
    assert default["charge_taper"]["balance_active"] is False
    assert default["effective_limits"]["ccl_a"] == 211.6
    calibrated = evaluate_policy(
        snapshot, config=PolicyConfig(balance_start_cell_v=3.40)
    )
    assert calibrated["charge_taper"]["balance_active"] is True
    assert calibrated["charge_taper"]["balance_cap_a"] == 4.0
    assert calibrated["effective_limits"]["ccl_a"] == 4.0


def test_the_bms_reports_the_balance_mask_not_the_start_threshold():
    """Pin the provenance of the gate against a shipped capture.

    The curated per-pack excerpt is one live capture with real balancing
    masks and cell extrema of 3.310-3.311 V - far below the fork's 3.45 V
    default.  The decoder exposes WHICH cells shunt, never a start voltage,
    so the gate is a policy choice and must stay configurable and honestly
    documented.  A future retune cannot claim vendor backing from this data.
    """
    path = ROOT / "tests" / "data" / "deye-se-f5p2-perpack-pairs.log"
    frames = [
        parse_candump_line(line)
        for line in path.read_text().splitlines()
        if line.startswith("(")
    ]
    decoder = DeyeDecoder()
    names: set[str] = set()
    masks = []
    maxima = []
    for frame in frames:
        for field in decoder.decode(frame):
            names.add(field.name)
            if "balance_mask" in field.name and field.valid and field.value:
                masks.append(field.value)
            if (
                field.name.endswith("cells.max_voltage_200")
                and field.valid
                and field.value is not None
            ):
                maxima.append(field.value)
    assert masks, "the excerpt must contain a real balancing episode"
    assert maxima
    assert max(maxima) < PolicyConfig().balance_start_cell_v
    assert not any("start" in name and "balance" in name for name in names)
