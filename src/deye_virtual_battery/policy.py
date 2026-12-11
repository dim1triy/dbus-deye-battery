"""PC-only control-policy model for the Deye virtual battery.

This module deliberately returns decisions as data.  It does not publish to
D-Bus, transmit CAN, or write VE.Bus state.  The provisional voltage values in
``PolicyConfig`` exist so captures can exercise a complete policy; they are not
approved production settings.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

from .decoder import (
    VICTRON_ALARM_ACTIVE,
    VICTRON_ALARM_PATHS,
    pack_field_name,
)
from .packs import pack_numbers
from .profile import UNKNOWN, VICTRON_CAN


STANDARD_ALARM_PATHS = (
    "/Alarms/LowVoltage",
    "/Alarms/HighVoltage",
    "/Alarms/HighCellVoltage",
    "/Alarms/LowCellVoltage",
    "/Alarms/LowSoc",
    "/Alarms/HighChargeCurrent",
    "/Alarms/HighDischargeCurrent",
    "/Alarms/CellImbalance",
    "/Alarms/InternalFailure",
    "/Alarms/HighChargeTemperature",
    "/Alarms/LowChargeTemperature",
    "/Alarms/LowTemperature",
    "/Alarms/HighTemperature",
    "/Alarms/Contactor",
    "/Alarms/FuseBlown",
)

# Deye V3.3 does not define a low-SOC warning/alarm bit.  An invalid D-Bus
# value is the native-service equivalent of the Victron CAN protocol's
# "not supported" state; publishing zero would incorrectly claim support.
UNSUPPORTED_STANDARD_ALARM_PATHS = {"/Alarms/LowSoc"}


# The mapping is intentionally semantic.  Conditions for which Venus has no
# honest standard alarm remain available in diagnostics instead of being
# mislabeled.
CONDITION_ALARMS: dict[str, tuple[str, int]] = {
    "cell_over_voltage": ("/Alarms/HighCellVoltage", 2),
    "cell_under_voltage": ("/Alarms/LowCellVoltage", 2),
    "module_over_voltage": ("/Alarms/HighVoltage", 2),
    "module_under_voltage": ("/Alarms/LowVoltage", 2),
    "charge_over_current": ("/Alarms/HighChargeCurrent", 2),
    "discharge_over_current": ("/Alarms/HighDischargeCurrent", 2),
    "cell_over_temperature_charge": ("/Alarms/HighChargeTemperature", 2),
    "cell_under_temperature_charge": ("/Alarms/LowChargeTemperature", 2),
    "afe_over_current_discharge_1": ("/Alarms/HighDischargeCurrent", 2),
    "afe_over_current_discharge_2": ("/Alarms/HighDischargeCurrent", 2),
    "cell_voltage_difference_high": ("/Alarms/CellImbalance", 2),
    "mos_over_temperature": ("/Alarms/HighTemperature", 2),
    "cell_over_temperature_discharge": ("/Alarms/HighTemperature", 2),
    "cell_under_temperature_discharge": ("/Alarms/LowTemperature", 2),
    "heating_film_over_temperature": ("/Alarms/HighTemperature", 2),
    "afe_under_voltage": ("/Alarms/LowVoltage", 2),
    "afe_over_voltage": ("/Alarms/HighVoltage", 2),
    "afe_over_current_charge": ("/Alarms/HighChargeCurrent", 2),
    "afe_short_circuit_discharge": ("/Alarms/HighDischargeCurrent", 2),
    "afe_under_temperature": ("/Alarms/LowTemperature", 2),
    "afe_over_temperature": ("/Alarms/HighTemperature", 2),
    "afe_short_circuit_discharge_latched": ("/Alarms/HighDischargeCurrent", 2),
    "afe_over_current_discharge_latched": ("/Alarms/HighDischargeCurrent", 2),
    "cell_voltage_sampling_failure": ("/Alarms/InternalFailure", 2),
    "mosfet_short_circuit": ("/Alarms/InternalFailure", 2),
    "eeprom_error": ("/Alarms/InternalFailure", 2),
    "afe_communication_failure": ("/Alarms/InternalFailure", 2),
    "temperature_sampling_failure": ("/Alarms/InternalFailure", 2),
    "internal_communication_failure": ("/Alarms/InternalFailure", 2),
    "pcs_communication_failure": ("/Alarms/InternalFailure", 2),
    "master_address_duplicate": ("/Alarms/InternalFailure", 2),
    "cell_high_voltage_warning": ("/Alarms/HighCellVoltage", 1),
    "cell_low_voltage_warning": ("/Alarms/LowCellVoltage", 1),
    "module_high_voltage_warning": ("/Alarms/HighVoltage", 1),
    "module_low_voltage_warning": ("/Alarms/LowVoltage", 1),
    "charge_high_current_warning": ("/Alarms/HighChargeCurrent", 1),
    "discharge_high_current_warning": ("/Alarms/HighDischargeCurrent", 1),
    "cell_high_temperature_charge_warning": ("/Alarms/HighChargeTemperature", 1),
    "cell_low_temperature_charge_warning": ("/Alarms/LowChargeTemperature", 1),
    "cell_voltage_difference_warning": ("/Alarms/CellImbalance", 1),
    "mos_high_temperature_warning": ("/Alarms/HighTemperature", 1),
    "cell_high_temperature_discharge_warning": ("/Alarms/HighTemperature", 1),
    "cell_low_temperature_discharge_warning": ("/Alarms/LowTemperature", 1),
    "heating_film_high_temperature_warning": ("/Alarms/HighTemperature", 1),
    "connector_high_temperature": ("/Alarms/HighTemperature", 2),
    "terminal_high_temperature": ("/Alarms/HighTemperature", 2),
    "fuse_blown": ("/Alarms/FuseBlown", 2),
    "voltage_open_wire": ("/Alarms/InternalFailure", 2),
    "precharge_failed": ("/Alarms/Contactor", 2),
    "charge_reversed": ("/Alarms/InternalFailure", 2),
    "temperature_open_wire": ("/Alarms/InternalFailure", 2),
    "system_minor_fault": ("/Alarms/InternalFailure", 1),
    "system_major_fault": ("/Alarms/InternalFailure", 2),
}


CHARGE_STOP_CONDITIONS = {
    "cell_over_voltage",
    "module_over_voltage",
    "charge_over_current",
    "cell_over_temperature_charge",
    "cell_under_temperature_charge",
    "afe_over_voltage",
    "afe_over_current_charge",
    "charge_reversed",
}

DISCHARGE_STOP_CONDITIONS = {
    "cell_under_voltage",
    "module_under_voltage",
    "discharge_over_current",
    "afe_over_current_discharge_1",
    "afe_over_current_discharge_2",
    "cell_over_temperature_discharge",
    "cell_under_temperature_discharge",
    "afe_under_voltage",
    "afe_short_circuit_discharge",
    "afe_short_circuit_discharge_latched",
    "afe_over_current_discharge_latched",
}

BOTH_STOP_CONDITIONS = {
    "cell_voltage_sampling_failure",
    "mosfet_short_circuit",
    "eeprom_error",
    "afe_communication_failure",
    "temperature_sampling_failure",
    "internal_communication_failure",
    "pcs_communication_failure",
    "master_address_duplicate",
    "fuse_blown",
    "voltage_open_wire",
    "precharge_failed",
    "temperature_open_wire",
    "system_major_fault",
}


# V3.3 labels these as protection/system-error conditions, but the public
# document does not state which power direction the PCS expects an inverter to
# inhibit.  Keep them visible without inventing a shutdown action.
NO_DIRECTIONAL_STOP_PROTECTION_CONDITIONS = {
    "cell_voltage_difference_high",
    "cell_temperature_difference_high",
    "mos_over_temperature",
    "heating_film_over_temperature",
    "afe_under_temperature",
    "afe_over_temperature",
    "connector_high_temperature",
    "terminal_high_temperature",
    "charge_voltage_low",
}


# Conditions without an honest standard Venus alarm retain their Deye
# severity here.  In particular, a protection must never be silently
# downgraded to a warning merely because Venus has no exact standard path.
UNMAPPED_CONDITION_SEVERITIES = {
    "cell_temperature_difference_high": 2,
    "charge_voltage_low": 2,
    "cell_temperature_difference_warning": 1,
    "heating_mos_adhesion": 1,
    "heating_error": 1,
}


# Control fields both BMS-side profiles transmit.  0x110 stays available in
# the victronCAN profile, so pack conditions and MOS state remain required.
COMMON_REQUIRED_CONTROL_FIELDS = (
    "battery.voltage",
    "battery.current",
    "battery.soc",
    "limits.max_charge_voltage",
    "limits.max_charge_current",
    "limits.max_discharge_current",
    "pack.active_v33_conditions",
    "mos.charge_closed",
    "mos.discharge_closed",
)

# The Deye native profile also sends the 0x371 array limits and the 0x359
# system fault tables.  The victronCAN profile sends neither; requiring them
# there would drop the battery service about three seconds after the battery
# is switched, which is exactly the outage this adapter exists to avoid.
DEYE_NATIVE_REQUIRED_CONTROL_FIELDS = (
    "limits.array_max_charge_current",
    "limits.array_max_discharge_current",
    "alarms.active_v33_conditions",
)

REQUIRED_CONTROL_FIELDS = (
    COMMON_REQUIRED_CONTROL_FIELDS + DEYE_NATIVE_REQUIRED_CONTROL_FIELDS
)


def required_control_fields(
    profile: str, *, in_transition: bool = False
) -> tuple[str, ...]:
    """Return the control fields the active BMS-side profile must supply.

    An unresolved profile keeps the Deye requirement set, because the battery
    ships in that profile and a missing 0x356 sign convention already holds
    ``battery.current`` invalid until the profile is known.

    Immediately after a profile change the incoming profile's extra frames have
    not arrived yet, even though every frame that carries control and
    measurement data - 0x351, 0x355, 0x356 and 0x110 - has been continuous
    across both observed switches.  Requiring the extra frames during that
    settling window would drop the battery service for several seconds and
    start the VE.Bus operational-limit timeout for no protective benefit, so
    only the common set is required until the window expires.
    """

    if in_transition or profile == VICTRON_CAN:
        return COMMON_REQUIRED_CONTROL_FIELDS
    return REQUIRED_CONTROL_FIELDS


# A series count is only believable if the pack voltage really is that many
# cells of the measured size.  Anything outside this range, or that fails the
# consistency check, means the reading is not trustworthy and the fallback is
# used.
MINIMUM_CELL_COUNT = 4
MAXIMUM_CELL_COUNT = 32
# Slack on the min/max cell bracket, absorbing BMS rounding (cell voltages are
# reported in millivolts, pack voltage in tens of millivolts) and the small
# IR-drop difference between the pack sense point and the cell taps.
CELL_BRACKET_MARGIN_V = 0.05


def detect_cell_count(fields: dict[str, Any], fallback: int) -> tuple[int, bool]:
    """Work out the series cell count from the pack and cell voltages.

    The adapter is not tied to one model.  SE-F5, SE-F12 and SE-F16 differ in
    capacity and series count, and capacity already comes off the wire, so the
    only remaining model-specific number is how many cells are in series.

    Returns ``(count, detected)``.  ``detected`` is False when the inputs are
    missing or do not determine a single count, in which case the caller's
    fallback is used and the adapter says so rather than pretending it
    measured something.

    A count ``n`` is consistent only if the mean cell voltage it implies,
    ``pack / n``, lies between the reported minimum and maximum cell: a mean
    cannot fall outside its own extremes, so the true count always passes.
    The answer is accepted only when exactly one count passes.  With a wide
    spread several counts can fit the bracket, and rounding ``pack`` divided
    by the midpoint of the extremes then picks the wrong one: a 16s pack with
    fifteen cells at 3.35 V and one weak cell at 3.10 V gives 16.88, which
    rounds to 17, and 17 cells of 3.157 V also lie inside the bracket.  A
    17s reading raises every pack voltage ceiling by a cell's worth and let
    the battery's raw 58.4 V CVL through unchanged (issue #15).  Ambiguity is
    therefore treated as "not measured", never resolved by a guess.

    A partially stale snapshot pairing one frame's pack voltage with another's
    cell voltages usually leaves no consistent count at all, and falls back.
    """
    pack_voltage = _number(fields, "battery.voltage")
    maximum = _maximum_effective(fields, ("cells.max_voltage_200", "cells.max_voltage_361"))
    minimum = _minimum_effective(fields, ("cells.min_voltage_200", "cells.min_voltage_361"))
    if pack_voltage is None or maximum is None or minimum is None:
        return fallback, False
    if minimum <= 0.5 or maximum < minimum:
        return fallback, False
    candidates = consistent_cell_counts(pack_voltage, minimum, maximum)
    if len(candidates) != 1:
        return fallback, False
    return candidates[0], True


def consistent_cell_counts(
    pack_voltage: float, minimum: float, maximum: float
) -> list[int]:
    """Every series count whose implied mean cell lies inside the cell bracket."""
    return [
        count
        for count in range(MINIMUM_CELL_COUNT, MAXIMUM_CELL_COUNT + 1)
        if minimum - CELL_BRACKET_MARGIN_V
        <= pack_voltage / count
        <= maximum + CELL_BRACKET_MARGIN_V
    ]


@dataclass(frozen=True, slots=True)
class PolicyConfig:
    """Provisional values used only by the local shadow model."""

    # Pack voltage thresholds are per cell, multiplied by the detected series
    # count, so one configuration covers every pack in the family instead of
    # hard-coding one model.  For a 16s pack these reproduce the previous fixed
    # values exactly: 3.60 -> 57.6, 3.65 -> 58.4, 3.575 -> 57.2, 3.45 -> 55.2.
    normal_max_cell_v: float = 3.60
    pack_overvoltage_cell_v: float = 3.65
    provisional_charge_ceiling_cell_v: float = 3.575
    blocked_charge_cell_v: float = 3.45
    # Used only when the series count cannot be measured from the wire.
    fallback_cell_count: int = 16
    cell_count: int = 16
    cell_count_detected: bool = False
    # True when the count must no longer follow the live cell voltages: the
    # operator configured it (CELL_COUNT), or it was measured once at
    # qualification.  A pack does not change its series count while the
    # driver runs, so a later reading that disagrees is bad data, not news.
    cell_count_fixed: bool = False
    high_cell_protection_v: float = 3.65
    #: Knee guard: (max cell voltage, charge current cap per charging pack)
    #: ladder.  When ``taper_per_pack`` is True (default), the published CCL
    #: ceiling is ``cap * charging_packs``, where ``charging_packs`` counts
    #: packs with a fresh ``mos.charge_closed is True`` (never inflated by
    #: stale/disconnected packs, and at least 1 when an unseen or unknown-MOS
    #: pack may be charging); when False, caps apply bank-wide.  Never raises
    #: the BMS request.  This only sets an upper bank current ceiling (never a
    #: minimum pack current, and cannot override DVCC voltage limits).  On one
    #: 2-pack capture, balancer masks dropped off below ~1.0-1.5 A/pack, so
    #: scaling by active packs avoids needlessly clamping multi-pack banks into
    #: that region at 3.55 V without over-driving a single (or last unisolated)
    #: pack.  Staged rather than an early trickle so a blackout-truncated
    #: charge window still reaches the target, and stateless so the next window
    #: resumes at the cap the current cell voltages demand.  The ladder
    #: deliberately has no 0 A rung: zeroing charge is the job of the 3.65 V
    #: stop and its alarm, and a taper-induced zero would block charge without
    #: either of them (and without the blocked-charge CVL).
    taper_steps: tuple[tuple[float, float], ...] = (
        (3.55, 2.0),
        (3.60, 0.75),
        (3.63, 0.35),
    )
    taper_per_pack: bool = True
    # Balance-aware slow top.  An imbalanced bank defeats the knee ladder: a
    # runner 150 mV above its siblings reaches 3.65 V while the bank is still
    # far below CVL, so no non-zero rung can hold it.  Above
    # ``balance_start_cell_v`` a wide intra-pack spread clamps the published
    # CCL ceiling further, which buys the passive balancer time instead of the
    # minutes a 15 A charge gives it.  Sorted ascending, caps never increase;
    # unlike the knee ladder it is not a safety limit, so it never blocks
    # charge.
    #
    # When ``balance_per_pack`` is True (default), each cap is in amps per
    # charging pack and scales by ``_charging_pack_count``; when False, caps
    # apply bank-wide.  Note: the driver only sets an upper bank CCL ceiling -
    # it cannot force current sharing between packs or override a DVCC voltage
    # limit.
    #
    # ``balance_start_cell_v`` is a FORK-SIDE GATE, not a value the battery
    # reports: the PCS CAN frames carry the balance MASK (which cells shunt),
    # never the voltage at which balancing starts.  3.45 V/cell is a
    # conservative commissioning value inherited from the 55.2 V
    # blocked-charge CVL, not a measured threshold.  The vendor's InterCAN
    # parameter table documents "Balance start voltage" (0xD5, example
    # 3400 mV) and "balance start difference" (0xD6, 25 mV) on a separate
    # 250 kbit/s internal bus this driver does not read; the shipped capture
    # excerpt shows balancing masks at cell maxima of 3.310-3.311 V.  The
    # default stays conservative on purpose - lowering it engages the slow
    # top earlier and can strand a short charge window - and is overridable
    # with BALANCE_START_CELL_V so a site can calibrate it against its own
    # CellSpread log.  See docs/protocol-notes.md.
    balance_start_cell_v: float = 3.45
    balance_spread_steps: tuple[tuple[float, float], ...] = (
        (100.0, 2.0),
        (150.0, 1.5),
    )
    balance_per_pack: bool = True
    voltage_delta_warning_v: float = 1.0
    voltage_delta_alarm_v: float = 5.0
    # A healthy managed-battery integration keeps the charge current limit
    # well above a trickle during normal operation.  A quarter of the pack
    # capacity in Ah is the threshold this project reports against.  The
    # shortfall is only ever reported: the adapter must never invent a charge
    # current the battery did not request.
    victron_minimum_ccl_fraction: float = 0.25
    # Deriving CVL from the measured pack voltage minus an offset creates a
    # feedback loop that can walk the target voltage away from the intended
    # value, so it is deliberately not done here.  Use a fixed, conservative
    # value while the battery blocks charge.  55.2 V is 3.45 V/cell for a
    # 16-series pack and remains a commissioning value pending bench
    # validation -- see the calibration note in README.md.
    product_id: int = 0xFFFF
    device_instance: int = 513

    @property
    def normal_max_voltage_v(self) -> float:
        return round(self.normal_max_cell_v * self.cell_count, 3)

    @property
    def pack_overvoltage_protection_v(self) -> float:
        return round(self.pack_overvoltage_cell_v * self.cell_count, 3)

    @property
    def provisional_charge_ceiling_v(self) -> float:
        return round(self.provisional_charge_ceiling_cell_v * self.cell_count, 3)

    @property
    def blocked_charge_cvl_v(self) -> float:
        """Fixed conservative CVL used while the battery blocks charge.

        Deliberately not derived from measured pack voltage minus an offset:
        that creates a feedback loop that can walk the target away from the
        intended value. 3.45 V/cell remains a commissioning value pending bench
        validation -- see the calibration note in README.md.
        """
        return round(self.blocked_charge_cell_v * self.cell_count, 3)

    def __post_init__(self) -> None:
        # The guard keeps the LAST rung the max cell voltage has reached, so
        # an unsorted table, a rising cap or a NaN would silently publish the
        # wrong limit (a NaN cap disables the clamp entirely).  Refuse such a
        # table at construction instead (fail fast), and normalise the shape
        # so a list of lists cannot make the frozen config unhashable.
        steps: list[tuple[float, float]] = []
        previous_v: float | None = None
        previous_cap: float | None = None
        for step in self.taper_steps:
            if not isinstance(step, (tuple, list)) or len(step) != 2:
                raise ValueError(
                    f"taper step {step!r} must be a (cell voltage, cap) pair"
                )
            threshold_v, cap_a = step
            if (
                isinstance(threshold_v, bool)
                or isinstance(cap_a, bool)
                or not isinstance(threshold_v, (int, float))
                or not isinstance(cap_a, (int, float))
            ):
                raise ValueError(f"taper step {step!r} must be two numbers")
            if not math.isfinite(threshold_v) or not math.isfinite(cap_a):
                raise ValueError(f"taper step {step!r} must be finite")
            if threshold_v <= 0 or cap_a < 0.01:
                # A 0 A rung (or one small enough to round to 0 A) blocks
                # charge without the 3.65 V stop, its alarm or the blocked CVL -
                # the exact failure the ladder must not be able to create.
                raise ValueError(
                    f"taper step ({threshold_v}, {cap_a}) must be a positive "
                    "voltage and a positive current cap of at least 0.01 A"
                )
            if previous_v is not None and previous_cap is not None:
                if threshold_v <= previous_v:
                    raise ValueError("taper_steps must be sorted by ascending voltage")
                if cap_a > previous_cap:
                    raise ValueError("taper_steps caps must never increase")
            previous_v, previous_cap = threshold_v, cap_a
            steps.append((float(threshold_v), float(cap_a)))
        object.__setattr__(self, "taper_steps", tuple(steps))

        spread_steps: list[tuple[float, float]] = []
        previous_mv: float | None = None
        previous_spread_cap: float | None = None
        for step in self.balance_spread_steps:
            if not isinstance(step, (tuple, list)) or len(step) != 2:
                raise ValueError(
                    f"balance step {step!r} must be a (spread in mV, cap) pair"
                )
            spread_mv, cap_a = step
            if (
                isinstance(spread_mv, bool)
                or isinstance(cap_a, bool)
                or not isinstance(spread_mv, (int, float))
                or not isinstance(cap_a, (int, float))
            ):
                raise ValueError(f"balance step {step!r} must be two numbers")
            if not math.isfinite(spread_mv) or not math.isfinite(cap_a):
                raise ValueError(f"balance step {step!r} must be finite")
            if spread_mv <= 0 or cap_a < 0.01:
                raise ValueError(
                    f"balance step ({spread_mv}, {cap_a}) must be a positive "
                    "spread and a positive current cap of at least 0.01 A"
                )
            if previous_mv is not None and previous_spread_cap is not None:
                if spread_mv <= previous_mv:
                    raise ValueError(
                        "balance_spread_steps must be sorted by ascending spread"
                    )
                if cap_a > previous_spread_cap:
                    raise ValueError("balance_spread_steps caps must never increase")
            previous_mv, previous_spread_cap = spread_mv, cap_a
            spread_steps.append((float(spread_mv), float(cap_a)))
        object.__setattr__(self, "balance_spread_steps", tuple(spread_steps))
        if not isinstance(self.taper_per_pack, bool) or not isinstance(
            self.balance_per_pack, bool
        ):
            raise ValueError("taper_per_pack and balance_per_pack must be booleans")
        if (
            isinstance(self.balance_start_cell_v, bool)
            or not isinstance(self.balance_start_cell_v, (int, float))
            or not math.isfinite(self.balance_start_cell_v)
            or self.balance_start_cell_v <= 0
            or self.balance_start_cell_v >= self.high_cell_protection_v
        ):
            # A gate at or above the 3.65 V stop can never engage, so a typo
            # there would silently disable the slow top.  Refuse it at startup.
            raise ValueError(
                "balance_start_cell_v must be a finite voltage above 0 and "
                "below high_cell_protection_v"
            )

    def with_cell_count(self, count: int) -> "PolicyConfig":
        """Pin the series count; the live voltages no longer move it."""
        return replace(
            self,
            cell_count=int(count),
            fallback_cell_count=int(count),
            cell_count_fixed=True,
        )

    def locked_to_pack(self, fields: dict[str, Any]) -> "PolicyConfig":
        """Measure the count once and keep it, if it can be measured.

        Used at qualification.  When the count cannot be measured the
        configuration is returned unfixed, so it may still be measured later
        from an unambiguous reading.
        """
        if self.cell_count_fixed:
            return self
        bound = self.for_pack(fields)
        if not bound.cell_count_detected:
            return bound
        return replace(bound, cell_count_fixed=True)

    def for_pack(self, fields: dict[str, Any]) -> "PolicyConfig":
        """Return this configuration bound to the pack actually on the wire."""
        if self.cell_count_fixed:
            return self
        count, detected = detect_cell_count(fields, self.fallback_cell_count)
        if count == self.cell_count and detected == self.cell_count_detected:
            return self
        return replace(self, cell_count=count, cell_count_detected=detected)


def taper_charge_current(
    max_cell_voltage: float | None,
    requested_ccl: float | None,
    config: PolicyConfig,
    *,
    charging_packs: int = 1,
) -> float | None:
    """Clamp the published CCL down by the max-cell knee ladder.

    Caps in ``config.taper_steps`` are per charging pack and scale by
    ``charging_packs``.  The BMS request is the ceiling: the guard only ever
    lowers it.  Without a fresh max-cell reading (or without a request, or when
    every pack is isolated) nothing is clamped - the driver must not invent
    limits it cannot justify from the wire.
    """

    if max_cell_voltage is None or requested_ccl is None or charging_packs <= 0:
        return requested_ccl
    cap: float | None = None
    for threshold_v, cap_a in config.taper_steps:
        if max_cell_voltage >= threshold_v:
            cap = cap_a
    if cap is None:
        return requested_ccl
    return min(requested_ccl, round(cap * charging_packs, 3))


def parse_step_table(text: str) -> tuple[tuple[float, float], ...]:
    """Parse an install-time table such as ``"3.55:2,3.60:0.75,3.63:0.35"``.

    The same shape serves the knee ladder (V:A) and the balance slow top
    (mV:A).  The install config is a shell-sourced file, so the syntax is
    checked here; ``PolicyConfig.__post_init__`` still refuses an unsorted
    table or a rising cap.  A typo must fail the service, not silently
    disable the clamp.
    """

    steps: list[tuple[float, float]] = []
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        threshold, separator, cap = item.partition(":")
        if not separator:
            raise ValueError(f"step {item!r} is not VALUE:CAP")
        try:
            steps.append((float(threshold), float(cap)))
        except ValueError:
            raise ValueError(f"step {item!r} is not two numbers") from None
    if not steps:
        raise ValueError("steps are empty")
    return tuple(steps)


def parse_scaled_step_table(
    text: str,
) -> tuple[tuple[tuple[float, float], ...], bool]:
    """Parse a configured step table that explicitly states ``pack:`` or ``bank:``.

    Earlier builds interpreted bare ``V:A`` / ``mV:A`` strings as bank-wide
    amps.  Refuse bare tables here so an existing config never silently doubles
    or halves its limits on upgrade: the operator must prefix ``pack:`` (per
    charging pack) or ``bank:`` (fixed bank-wide cap), or leave the config
    empty to keep the built-in per-pack default.
    """

    stripped = text.strip()
    lowered = stripped.lower()
    if lowered.startswith("pack:"):
        return parse_step_table(stripped[5:]), True
    if lowered.startswith("bank:"):
        return parse_step_table(stripped[5:]), False
    raise ValueError(
        f"step table {text!r} must start with 'pack:' or 'bank:' "
        "(bare values were bank-wide in earlier builds; use 'pack:' for "
        "per-charging-pack caps, 'bank:' for a fixed bank cap, or leave empty "
        "for the built-in per-pack default)"
    )


#: Values accepted by BALANCE_SPREAD_STEPS that turn the slow top off.  Empty
#: is *not* one of them: the install config ships empty and means "use the
#: built-in default", which is also what an upgrade from a config without the
#: key gets.
DISABLE_TOKENS = frozenset({"off", "none", "-"})


def parse_balance_steps(text: str) -> tuple[tuple[float, float], ...]:
    """Parse the slow-top table, or ``()`` for an explicit ``off``/``none``."""

    if text.strip().lower() in DISABLE_TOKENS:
        return ()
    return parse_step_table(text)


def parse_scaled_balance_steps(
    text: str,
) -> tuple[tuple[tuple[float, float], ...], bool]:
    """Parse ``BALANCE_SPREAD_STEPS`` with explicit ``pack:``/``bank:`` or ``off``."""

    if text.strip().lower() in DISABLE_TOKENS:
        return (), True
    return parse_scaled_step_table(text)


def parse_cell_voltage(text: str) -> float:
    """Parse a per-cell voltage gate such as ``"3.40"`` from the config.

    Syntax only: ``PolicyConfig.__post_init__`` still bounds the value against
    the 3.65 V stop.  A typo must fail the service, not silently move the gate
    (which would disable the slow top or engage it on the flat part of the
    LFP curve).
    """
    try:
        value = float(text.strip())
    except (ValueError, AttributeError):
        raise ValueError(f"cell voltage {text!r} is not a number") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"cell voltage {text!r} must be a positive finite number")
    return value


def _charging_pack_count(fields: dict[str, Any]) -> int:
    """Number of packs to scale per-pack current caps by.

    Only packs with a fresh ``mos.charge_closed is True`` count above 1: an
    isolated pack takes no current, and a stale or disconnected pack (``None``)
    must never inflate the multiplier.  Returns 0 only when every seen pack is
    explicitly isolated and ``bank.pack_count`` does not exceed the seen
    packs; when an unseen or unknown-MOS pack may be charging, returns at
    least 1 so throttling is never bypassed.
    """

    packs = pack_numbers(fields)
    if not packs:
        return 1
    explicitly_charging = 0
    all_isolated = True
    for pack in packs:
        mos = _effective(fields, pack_field_name(pack, "mos.charge_closed"))
        if mos is True:
            explicitly_charging += 1
            all_isolated = False
        elif mos is not False:
            all_isolated = False
    if explicitly_charging > 0:
        return explicitly_charging
    expected = _number(fields, "bank.pack_count")
    if all_isolated and (expected is None or expected <= len(packs)):
        return 0
    return 1


def _guard_max_cell_voltage(fields: dict[str, Any]) -> float | None:
    """Max cell among the packs that are currently accepting charge.

    A pack whose charge MOS the bank has opened takes no current, so its
    cells must not throttle the packs that do.  Every other pack counts: one
    with a fresh extrema frame contributes its own maximum, and a pack whose
    extrema are missing - stale, never received, or counted in 0x364 but not
    seen yet - is covered by the bank frame instead.  Dropping such a pack
    silently is exactly how the runner cell this guard exists for would go
    unthrottled.  Only a snapshot with no pack structure at all falls back to
    the bank frame alone.
    """

    bank_max = _maximum_effective(
        fields, ("cells.max_voltage_200", "cells.max_voltage_361")
    )
    seen = pack_numbers(fields)
    candidates: list[float] = []
    uncovered = False
    for pack in seen:
        if _effective(fields, pack_field_name(pack, "mos.charge_closed")) is False:
            continue
        value = _number(fields, pack_field_name(pack, "cells.max_voltage_200"))
        if value is None:
            uncovered = True
            continue
        candidates.append(value)
    expected = _number(fields, "bank.pack_count")
    if expected is not None and expected > len(seen):
        # 0x364 counts a pack whose frames have not arrived at all; it may be
        # charging, so the bank frame has to cover it.
        uncovered = True
    if uncovered and bank_max is not None:
        candidates.append(bank_max)
    if candidates:
        return max(candidates)
    return bank_max


def _balance_state(
    fields: dict[str, Any], config: "PolicyConfig"
) -> tuple[float | None, float | None]:
    """Widest chargeable intra-pack spread and the cap the slow top demands.

    Only packs that are accepting charge count: an isolated pack takes no
    current, so slowing the working packs would not help it - the same rule
    the knee ladder follows.  A pack enters the slow top only when its own
    top cell is above the balance threshold: a wide spread at 3.30 V is the
    bottom knee, where the passive balancer does nothing and cutting current
    only costs charge time.

    The reported spread is the widest one among those packs, never a
    bank-wide max minus min (that mixes packs, and reports an isolated pack's
    spread as if it mattered).  A charging pack whose own extrema frame is
    missing is covered by the bank frame - conservative, as with the guard -
    while a bank with no charging pack at all reports ``None``.
    """

    bank_high = _maximum_effective(
        fields, ("cells.max_voltage_200", "cells.max_voltage_361")
    )
    bank_low = _minimum_effective(
        fields, ("cells.min_voltage_200", "cells.min_voltage_361")
    )
    bank_spread: float | None = None
    if bank_high is not None and bank_low is not None and bank_high >= bank_low:
        # Round to 0.1 mV before any threshold comparison: (high - low) * 1000
        # accumulates float error, and a spread that is physically exactly a
        # threshold must not miss its rung by 149.999... < 150.
        bank_spread = round((bank_high - bank_low) * 1000.0, 1)

    def cap_for(top_cell: float | None, spread_mv: float | None) -> float | None:
        if (
            top_cell is None
            or spread_mv is None
            or top_cell < config.balance_start_cell_v
        ):
            return None
        cap: float | None = None
        for threshold_mv, cap_a in config.balance_spread_steps:
            if spread_mv >= threshold_mv:
                cap = cap_a
        return cap

    packs = pack_numbers(fields)
    if not packs:
        # No pack structure at all: the bank frame is the only description.
        return bank_spread, cap_for(bank_high, bank_spread)

    widest: float | None = None
    per_pack_cap: float | None = None
    any_non_isolated = False
    uncovered = False
    for pack in packs:
        if _effective(fields, pack_field_name(pack, "mos.charge_closed")) is False:
            continue
        any_non_isolated = True
        high = _number(fields, pack_field_name(pack, "cells.max_voltage_200"))
        low = _number(fields, pack_field_name(pack, "cells.min_voltage_200"))
        if high is None or low is None or high < low:
            uncovered = True
            continue
        spread = round((high - low) * 1000.0, 1)
        widest = spread if widest is None else max(widest, spread)
        pack_cap = cap_for(high, spread)
        if pack_cap is not None:
            per_pack_cap = (
                pack_cap if per_pack_cap is None else min(per_pack_cap, pack_cap)
            )

    expected = _number(fields, "bank.pack_count")
    unseen_expected = expected is not None and expected > len(packs)
    if not any_non_isolated and not unseen_expected:
        # Every pack is isolated and no unseen pack is expected: nothing is
        # charging, so there is no spread to report and nothing to slow.
        return None, None

    if uncovered or unseen_expected:
        # A charging pack's own extremes are missing.  The bank frame may mix
        # in an isolated pack, so gate it on the guard's charging-pack maximum
        # rather than the bank maximum.
        guard_high = _guard_max_cell_voltage(fields)
        bank_cap = cap_for(guard_high, bank_spread)
        if widest is None:
            widest = bank_spread
        if bank_cap is not None:
            per_pack_cap = (
                bank_cap if per_pack_cap is None else min(per_pack_cap, bank_cap)
            )

    multiplier = _charging_pack_count(fields) if config.balance_per_pack else 1
    cap = (
        round(per_pack_cap * multiplier, 3)
        if per_pack_cap is not None and multiplier > 0
        else None
    )
    return (round(widest, 1) if widest is not None else None), cap


def evaluate_policy(
    snapshot: dict[str, Any],
    *,
    vebus_voltage_v: float | None = None,
    config: PolicyConfig | None = None,
) -> dict[str, Any]:
    """Evaluate a decoded snapshot without performing any action."""

    config = config or PolicyConfig()
    fields = snapshot.get("fields", {})
    # Bind the pack thresholds to this battery's series count before any
    # voltage comparison uses them.
    config = config.for_pack(fields)
    profile_state = snapshot.get("protocol_profile") or {}
    profile = profile_state.get("profile", UNKNOWN)
    in_transition = bool(profile_state.get("in_transition"))
    required = required_control_fields(profile, in_transition=in_transition)
    missing = [name for name in required if _effective(fields, name) is None]
    critical_ready = not missing

    pack_voltage = _number(fields, "battery.voltage")
    raw_cvl = _number(fields, "limits.max_charge_voltage")
    raw_ccl = _number(fields, "limits.max_charge_current")
    raw_dcl = _number(fields, "limits.max_discharge_current")
    array_ccl = _number(fields, "limits.array_max_charge_current")
    array_dcl = _number(fields, "limits.array_max_discharge_current")
    # In a parallel bank the charge path is open while any pack's charge MOS
    # is closed: the master already builds 0x351 from the packs that accept
    # charge.  Pack 1's own MOS is the answer only when it is the only pack.
    charge_mos = _bank_or_pack(fields, "bank.charge_mos_closed", "mos.charge_closed")
    discharge_mos = _bank_or_pack(
        fields, "bank.discharge_mos_closed", "mos.discharge_closed"
    )

    # Every pack's condition tables, not only pack 1's: a fault on another
    # pack must raise the same alarm.
    conditions = set(
        set(_string_list(fields, "pack.active_v33_conditions"))
        | set(_string_list(fields, "bank.active_pack_conditions"))
        | set(_string_list(fields, "alarms.active_v33_conditions"))
    )
    fault_level = _bank_or_pack(fields, "bank.fault_level", "system.fault_level")
    if fault_level == "minor":
        conditions.add("system_minor_fault")
    elif fault_level == "major":
        conditions.add("system_major_fault")
    conditions = sorted(conditions)
    standard_alarms: dict[str, int | None] = {
        path: None if path in UNSUPPORTED_STANDARD_ALARM_PATHS else 0
        for path in STANDARD_ALARM_PATHS
    }
    unmapped_conditions: list[str] = []
    for condition in conditions:
        mapping = CONDITION_ALARMS.get(condition)
        if mapping is None:
            unmapped_conditions.append(condition)
            continue
        path, severity = mapping
        previous = standard_alarms[path]
        standard_alarms[path] = max(previous or 0, severity)

    # Victron's own 0x35A frame, present only in the victronCAN profile, can
    # raise an alarm level but never lower one.  The live battery sends eight
    # zero bytes, which the specification defines as "not supported" for every
    # field, so the Deye 0x110 condition tables remain the real alarm source.
    victron_alarm_states = {
        name: _effective(fields, f"victron_alarms.{name}")
        for name in VICTRON_ALARM_PATHS
    }
    victron_active = sorted(
        name
        for name, state in victron_alarm_states.items()
        if state == VICTRON_ALARM_ACTIVE
    )
    for name in victron_active:
        path, severity = VICTRON_ALARM_PATHS[name]
        standard_alarms[path] = max(standard_alarms.get(path) or 0, severity)

    # Victron's controlling specification is explicit: warnings and alarms are
    # telemetry only, and 0x351 is the sole control message.  Do not turn an
    # alarm bit into a synthetic CCL/DCL veto.  Deye's fresh current limits and
    # actual MOS state remain authoritative.  Independent measured-voltage
    # safety checks below may still inhibit charge, but never discharge.
    charge_stop_conditions: list[str] = []
    discharge_stop_conditions: list[str] = []
    max_cell_voltage = _maximum_effective(
        fields, ("cells.max_voltage_200", "cells.max_voltage_361")
    )
    # The knee guard only throttles for cells of packs that are actually
    # accepting charge; an isolated (charge-MOS-open) pack must not hold
    # back the pack that is still charging.
    guard_max_cell = _guard_max_cell_voltage(fields)
    # Balance-aware slow top: per charging pack, gated on that pack's own top
    # cell, so an isolated or low pack can never demand it for the others.
    spread_mv, balance_cap = _balance_state(fields, config)
    balance_active = False
    if pack_voltage is not None:
        if pack_voltage > config.pack_overvoltage_protection_v:
            standard_alarms["/Alarms/HighVoltage"] = 2
            charge_stop_conditions.append("pack_voltage_above_protection_threshold")
        elif pack_voltage > config.normal_max_voltage_v:
            standard_alarms["/Alarms/HighVoltage"] = max(
                standard_alarms["/Alarms/HighVoltage"] or 0, 1
            )
            charge_stop_conditions.append("pack_voltage_above_normal_maximum")
    cell_over_threshold = (
        max_cell_voltage is not None
        and max_cell_voltage > config.high_cell_protection_v
    )
    if cell_over_threshold:
        standard_alarms["/Alarms/HighCellVoltage"] = 2
        charge_stop_conditions.append("cell_voltage_above_protection_threshold")

    # Two very different events publish the SAME /Alarms/HighCellVoltage path:
    # our own measured threshold above, and the Deye condition tables mapped
    # below.  The GUI shows one red alarm either way, yet the operator's next
    # step differs (balance/taper for ours; a vendor protection the BMS raised
    # itself for theirs), so record which one fired.
    high_cell_alarm_sources: list[str] = []
    if cell_over_threshold:
        high_cell_alarm_sources.append("policy_threshold")
    for condition_name in ("cell_over_voltage", "cell_high_voltage_warning"):
        if condition_name in conditions:
            high_cell_alarm_sources.append(f"deye:{condition_name}")

    # A sustained 0x356/0x150 direction disagreement means the profile-derived
    # sign may be inverted.  Inhibit charge, never discharge: stopping charge
    # cannot interrupt AC output, while a synthetic discharge stop can.
    sign_conflict = bool(
        (snapshot.get("health") or {}).get("current_sign_convention_conflict")
    )
    if sign_conflict:
        charge_stop_conditions.append("current_sign_convention_conflict")

    voltage_delta = None
    voltage_mismatch = False
    vebus_above_normal = False
    integration_alarm_level = 0
    if pack_voltage is not None and isinstance(vebus_voltage_v, (int, float)):
        voltage_delta = round(float(vebus_voltage_v) - pack_voltage, 3)
        voltage_mismatch = abs(voltage_delta) > config.voltage_delta_warning_v
        vebus_above_normal = float(vebus_voltage_v) > config.normal_max_voltage_v
        if voltage_mismatch or vebus_above_normal:
            integration_alarm_level = 1
        if (
            abs(voltage_delta) > config.voltage_delta_alarm_v
            or float(vebus_voltage_v) > config.pack_overvoltage_protection_v
        ):
            integration_alarm_level = 2
        if voltage_mismatch:
            charge_stop_conditions.append("vebus_battery_voltage_disagreement")
        if vebus_above_normal:
            charge_stop_conditions.append("vebus_voltage_above_deye_normal_maximum")

    charge_stop_conditions = sorted(set(charge_stop_conditions))
    discharge_stop_conditions = sorted(set(discharge_stop_conditions))
    charge_reasons: list[str] = list(charge_stop_conditions)
    discharge_reasons: list[str] = list(discharge_stop_conditions)

    effective_ccl: float | None = None
    effective_dcl: float | None = None
    effective_cvl: float | None = None
    charge_taper_active = False
    charge_taper_cap: float | None = None
    # 0x250 carries the pack's own maximum allowable currents in both profiles.
    # It is the only remaining second opinion on charge current once the
    # victronCAN profile stops sending the 0x371 array limits, so it is applied
    # restrictively to charge only.  It must never reduce the discharge limit:
    # a stale low value there could stop an islanded Multi.
    #
    # 0x250 describes one pack.  In a parallel bank the cross-check uses the
    # sum over the packs that accept charge (see packs.BankView); applying
    # pack 1's own figure capped a two-pack bank near one pack's share.
    if "bank.pack_allowable_ccl" in fields:
        pack_allowable_ccl = _number(fields, "bank.pack_allowable_ccl")
        pack_allowable_ccl_ceiling = _number(fields, "bank.pack_allowable_ccl_ceiling")
    else:
        pack_allowable_ccl = _number(fields, "pack.maximum_allowable_charge_current")
        # 0x250 is quantized to whole amps while 0x351 and 0x371 carry 0.1 A,
        # so a reported 55 A can mean anything up to 56 A.  Applying its
        # ceiling keeps the cross-check protective against a genuinely lower
        # pack limit without shaving a normal limit down by the quantization
        # step.
        pack_allowable_ccl_ceiling = (
            pack_allowable_ccl + 1.0 if pack_allowable_ccl is not None else None
        )
    if critical_ready:
        assert raw_ccl is not None and raw_dcl is not None
        assert raw_cvl is not None and pack_voltage is not None

        charge_sources = [raw_ccl]
        if array_ccl is not None:
            charge_sources.append(array_ccl)
        if pack_allowable_ccl_ceiling is not None:
            charge_sources.append(pack_allowable_ccl_ceiling)
        effective_ccl = min(charge_sources)
        if effective_ccl <= 0:
            charge_reasons.append("ccl_frames_request_zero_charge")
        if charge_mos is not True:
            charge_reasons.append("charge_mos_open")
        if charge_reasons:
            effective_ccl = 0.0

        discharge_sources = [raw_dcl]
        if array_dcl is not None:
            discharge_sources.append(array_dcl)
        effective_dcl = min(discharge_sources)
        if effective_dcl <= 0:
            discharge_reasons.append("dcl_frames_request_zero_discharge")
        if discharge_mos is not True:
            discharge_reasons.append("discharge_mos_open")
        if discharge_reasons:
            effective_dcl = 0.0

        effective_cvl = min(raw_cvl, config.provisional_charge_ceiling_v)
        if effective_ccl <= 0:
            effective_cvl = min(effective_cvl, config.blocked_charge_cvl_v)

        # Knee guard: clamp the published CCL down by the max-cell ladder
        # scaled by the number of packs currently accepting charge.  The BMS
        # request stays the ceiling; an interrupted charge window resumes at
        # whatever cap the current cell voltages demand.
        pre_taper_ccl = effective_ccl
        effective_ccl = taper_charge_current(
            guard_max_cell,
            effective_ccl,
            config,
            charging_packs=_charging_pack_count(fields) if config.taper_per_pack else 1,
        )
        if (
            balance_cap is not None
            and effective_ccl is not None
            and balance_cap < effective_ccl
        ):
            effective_ccl = balance_cap
            balance_active = True
        if (
            pre_taper_ccl is not None
            and effective_ccl is not None
            and effective_ccl < pre_taper_ccl
        ):
            charge_taper_active = True
            charge_taper_cap = effective_ccl

    charge_reasons = sorted(set(charge_reasons))
    discharge_reasons = sorted(set(discharge_reasons))
    unmapped_alarm_level = max(
        (UNMAPPED_CONDITION_SEVERITIES.get(name, 1) for name in unmapped_conditions),
        default=0,
    )
    # A protection is coordinated when the MOS it concerns is open.  In a
    # parallel bank that is the reporting pack's own MOS: a full pack in
    # over-voltage protection with its charge MOS open is coordinated while the
    # other packs keep charging.  The 0x359 system tables are the bank's and
    # are judged against the bank MOS state.
    uncoordinated_protections: set[str] = set()
    for group_conditions, group_charge_mos, group_discharge_mos in _protection_groups(
        fields, conditions, charge_mos, discharge_mos
    ):
        uncoordinated_protections |= _uncoordinated(
            group_conditions,
            raw_ccl=raw_ccl,
            raw_dcl=raw_dcl,
            charge_mos=group_charge_mos,
            discharge_mos=group_discharge_mos,
        )
    uncoordinated_protections = sorted(uncoordinated_protections)
    custom_alarms = {
        "/Diagnostics/Alarms/VoltageDisagreement": integration_alarm_level,
        "/Diagnostics/Alarms/CriticalDataStale": 0 if critical_ready else 2,
        "/Diagnostics/Alarms/UnmappedDeyeCondition": unmapped_alarm_level,
        "/Diagnostics/Alarms/ProtectionWithoutDirectionalLimit": (
            2 if uncoordinated_protections else 0
        ),
        "/Diagnostics/Alarms/CurrentSignConflict": 2 if sign_conflict else 0,
        "/Diagnostics/Alarms/UnresolvedBmsProfile": 2 if profile == UNKNOWN else 0,
    }

    installed_capacity = _number(fields, "battery.installed_capacity")
    victron_minimum_ccl = (
        round(installed_capacity * config.victron_minimum_ccl_fraction, 1)
        if installed_capacity is not None
        else None
    )
    ccl_below_victron_recommendation = (
        victron_minimum_ccl is not None
        and isinstance(raw_ccl, (int, float))
        and raw_ccl < victron_minimum_ccl
    )

    return {
        "mode": "pc-only-shadow-policy",
        "action_taken": False,
        "publishes_to_dbus": False,
        "transmits_can": False,
        "writes_vebus_mode": False,
        "production_control_allowed": False,
        "production_blockers": [
            "fixed active/blocked CVL candidates require bench and vendor validation",
            "Deye routinely requests CCL=0 at full charge, contrary to Victron CVL-based-control guidance; the adapter must not invent charge current while the charge MOS is open",
            "active Deye alarm-bit transitions have not all been observed on this battery",
            "stateful loss/reconnect behavior is simulated but requires exact-version Venus validation",
            "a Victron-assigned ProductId is required before claiming official support",
            "the victronCAN battery profile has only been observed for 29 seconds at rest; its alarm, limit and fault behaviour under load is unvalidated",
        ],
        "bms_protocol_profile": profile,
        "bms_profile_in_transition": in_transition,
        "required_control_fields": list(required),
        "critical_data_ready": critical_ready,
        "missing_or_stale_control_fields": missing,
        "service_publishable": critical_ready,
        "raw_limits": {
            "cvl_v": raw_cvl,
            "ccl_a": raw_ccl,
            "array_ccl_a": array_ccl,
            "dcl_a": raw_dcl,
            "array_dcl_a": array_dcl,
            "pack_allowable_ccl_a": pack_allowable_ccl,
            "pack_allowable_ccl_ceiling_a": pack_allowable_ccl_ceiling,
        },
        "effective_limits": {
            "cvl_v": effective_cvl,
            "ccl_a": effective_ccl,
            "dcl_a": effective_dcl,
            "battery_low_voltage_v": _number(fields, "limits.battery_low_voltage"),
            "provisional": True,
        },
        "charge_taper": {
            "active": charge_taper_active,
            "cap_a": charge_taper_cap,
            "max_cell_v": guard_max_cell,
            "bank_max_cell_v": max_cell_voltage,
            "steps": [list(step) for step in config.taper_steps],
            "spread_mv": spread_mv,
            "balance_active": balance_active,
            "balance_cap_a": balance_cap,
            "balance_steps": [list(step) for step in config.balance_spread_steps],
        },
        "permissions": {
            "allow_charge": effective_ccl is not None and effective_ccl > 0,
            "allow_discharge": effective_dcl is not None and effective_dcl > 0,
            "charge_inhibit_reasons": charge_reasons,
            "discharge_inhibit_reasons": discharge_reasons,
            "would_request_discharge_stop": effective_dcl == 0.0,
            "may_stop_inverter_when_islanded": effective_dcl == 0.0,
            "would_directly_switch_inverter_off": False,
        },
        "standard_alarms": standard_alarms,
        "custom_alarms": custom_alarms,
        # Which sources raised /Alarms/HighCellVoltage (empty when none did).
        # Our measured threshold and the Deye condition tables share that one
        # standard path, so the D-Bus layer publishes this as a "+"-joined
        # string to keep "why is the alarm red?" answerable from the service.
        "high_cell_alarm_sources": high_cell_alarm_sources,
        "active_deye_conditions": conditions,
        "unmapped_deye_conditions": unmapped_conditions,
        "protections_without_directional_limit": uncoordinated_protections,
        "voltage_observations": {
            "deye_pack_voltage_v": pack_voltage,
            "vebus_voltage_v": vebus_voltage_v,
            "vebus_minus_deye_v": voltage_delta,
            "mismatch": voltage_mismatch,
            "vebus_above_deye_normal_maximum": vebus_above_normal,
            "detection_does_not_assert_deye_high_voltage_alarm": (
                integration_alarm_level > 0
                and standard_alarms["/Alarms/HighVoltage"] == 0
            ),
        },
        "diagnostics": {
            "charge_mos_closed": charge_mos,
            "discharge_mos_closed": discharge_mos,
            "maximum_cell_voltage_v": max_cell_voltage,
            "system_fault_level": fault_level,
            "bms_protocol_profile": profile,
            "victron_minimum_recommended_ccl_a": victron_minimum_ccl,
            "ccl_below_victron_recommendation": ccl_below_victron_recommendation,
            "victron_system_status_raw": _effective(
                fields, "victron_alarms.system_status_raw"
            ),
            "victron_alarm_fields_active": victron_active,
            "victron_alarm_fields_reported": sorted(
                name
                for name, state in victron_alarm_states.items()
                if isinstance(state, str) and state != "not_supported"
            ),
            "current_sign_convention_conflict": sign_conflict,
            "array_limits_available": array_ccl is not None and array_dcl is not None,
            "pack_allowable_ccl_applied": pack_allowable_ccl is not None,
            "pack_count": _effective(fields, "bank.pack_count"),
            "packs_online": _effective(fields, "bank.packs_online"),
            "bank_complete": _effective(fields, "bank.complete"),
            "provisional_charge_ceiling_v": config.provisional_charge_ceiling_v,
            "blocked_charge_cvl_v": config.blocked_charge_cvl_v,
            "alarm_flags_affect_directional_limits": False,
        },
    }


def _fault_conditions(level: Any) -> set[str]:
    if level == "minor":
        return {"system_minor_fault"}
    if level == "major":
        return {"system_major_fault"}
    return set()


def _protection_groups(
    fields: dict[str, Any],
    conditions: list[str],
    charge_mos: Any,
    discharge_mos: Any,
) -> list[tuple[set[str], Any, Any]]:
    """Pair each set of active conditions with the MOS state that answers it."""

    online = _effective(fields, "bank.packs_online")
    if not isinstance(online, list):
        return [(set(conditions), charge_mos, discharge_mos)]
    groups = [
        (
            set(_string_list(fields, "alarms.active_v33_conditions")),
            charge_mos,
            discharge_mos,
        )
    ]
    for pack in online:
        prefix = pack_field_name(pack, "")
        groups.append(
            (
                set(_string_list(fields, f"{prefix}pack.active_v33_conditions"))
                | _fault_conditions(_effective(fields, f"{prefix}system.fault_level")),
                _effective(fields, f"{prefix}mos.charge_closed"),
                _effective(fields, f"{prefix}mos.discharge_closed"),
            )
        )
    return groups


def _uncoordinated(
    active: set[str],
    *,
    raw_ccl: Any,
    raw_dcl: Any,
    charge_mos: Any,
    discharge_mos: Any,
) -> set[str]:
    found = set(active & NO_DIRECTIONAL_STOP_PROTECTION_CONDITIONS)
    charge_stops = active & (CHARGE_STOP_CONDITIONS | BOTH_STOP_CONDITIONS)
    if (
        charge_stops
        and isinstance(raw_ccl, (int, float))
        and raw_ccl > 0
        and charge_mos is True
    ):
        found |= charge_stops
    discharge_stops = active & (DISCHARGE_STOP_CONDITIONS | BOTH_STOP_CONDITIONS)
    if (
        discharge_stops
        and isinstance(raw_dcl, (int, float))
        and raw_dcl > 0
        and discharge_mos is True
    ):
        found |= discharge_stops
    return found


def _effective(fields: dict[str, Any], name: str) -> Any:
    state = fields.get(name)
    if not isinstance(state, dict):
        return None
    return state.get("effective_value")


def _number(fields: dict[str, Any], name: str) -> float | None:
    value = _effective(fields, name)
    return float(value) if isinstance(value, (int, float)) else None


def _bank_or_pack(fields: dict[str, Any], bank: str, pack: str) -> Any:
    """Prefer the bank aggregate; fall back to pack 1 when none is derived."""

    if bank in fields:
        return _effective(fields, bank)
    return _effective(fields, pack)


def _string_list(fields: dict[str, Any], name: str) -> list[str]:
    value = _effective(fields, name)
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _maximum_effective(fields: dict[str, Any], names: tuple[str, ...]) -> float | None:
    values = [_number(fields, name) for name in names]
    present = [value for value in values if value is not None]
    return max(present) if present else None



def _minimum_effective(fields: dict[str, Any], names: tuple[str, ...]) -> float | None:
    values = [_number(fields, name) for name in names]
    present = [value for value in values if value is not None]
    return min(present) if present else None