"""Publish the fields the decoder already decodes but the service never exposed.

In 0.8.3 the snapshot knew, for instance, that the BMS was requesting a full
charge, and no D-Bus path said so.  These tests pin each new field -> path
mapping: the preserved capture for the paths real frames produce, synthetic
frames for the bits that capture happens to hold clear.
"""

from __future__ import annotations

from pathlib import Path

from deye_virtual_battery.cli import replay
from deye_virtual_battery.candump import parse_candump_line
from deye_virtual_battery.dbus_model import build_mock_dbus_model


DATA = Path(__file__).resolve().parent / "data"
CAPTURE = DATA / "deye-se-f12c-sample-5min.log"

#: 0x110 byte 7.  Precharge is bit 6, the heating-film MOS is bit 7.
MOS_PRECHARGE = 0x40
MOS_HEATER = 0x80
#: 0x35C byte 0.  Full charge is bit 3, the heat request is bit 0.
FULL_CHARGE = 0x08
HEAT_REQUEST = 0x01


def _capture_end() -> float:
    """Timestamp of the capture's last frame, so synthetic frames are newer."""
    lines = [line for line in CAPTURE.read_text().splitlines() if line.strip()]
    return float(lines[-1].split(")")[0].lstrip("("))


def _model_with(line: str) -> dict:
    """Replay the capture, then let one synthetic frame in after its end."""
    at = _capture_end() + 0.5
    cache = replay([CAPTURE], 230.0)
    cache.apply(parse_candump_line(f"({at:.1f}) can0 {line}"))
    return build_mock_dbus_model(cache.snapshot(at=at + 0.2))


def test_preserved_capture_registers_every_new_path():
    paths = build_mock_dbus_model(replay([CAPTURE], 230.0).snapshot())["paths"]
    for path in (
        "/Io/FullChargeRequested",
        "/Diagnostics/Heating/HeatRequest",
        "/Diagnostics/Deye/FirmwareMarker",
        "/Diagnostics/Deye/BootVersion",
        "/Diagnostics/Deye/ActiveConditions",
        "/Diagnostics/Pack/1/PrechargeMosClosed",
        "/Diagnostics/Pack/1/HeaterMosClosed",
        "/Diagnostics/Pack/1/BalanceMask",
        "/Diagnostics/Pack/1/HeatingFilmTemperature",
        "/Diagnostics/Pack/2/PrechargeMosClosed",
        "/Diagnostics/Pack/2/HeaterMosClosed",
        "/Diagnostics/Pack/1/FirmwareMarker",
        "/Diagnostics/Pack/1/BootVersion",
        "/Diagnostics/Pack/2/FirmwareMarker",
        "/Diagnostics/Pack/2/BootVersion",
        "/Diagnostics/Pack/1/OperationMode",
        "/Diagnostics/Pack/1/FaultLevel",
        "/Diagnostics/Pack/1/CycleCount",
        "/Diagnostics/Pack/1/ActiveConditions",
        "/Diagnostics/Pack/2/OperationMode",
        "/Diagnostics/Pack/2/FaultLevel",
        "/Diagnostics/Pack/2/CycleCount",
        "/Diagnostics/Pack/2/ActiveConditions",
    ):
        assert path in paths, f"{path} missing from the model"


def test_firmware_and_boot_versions_publish_from_0x500():
    # E0 03 renders as the vendor's F003-style image marker; "V1.0E" is the
    # boot string in bytes 3-7 behind the 0xAA validity byte.
    paths = _model_with("500#E003AA56312E3045 R")["paths"]
    assert paths["/Diagnostics/Deye/FirmwareMarker"] == "E003"
    assert paths["/Diagnostics/Deye/BootVersion"] == "V1.0E"


def test_request_bits_map_to_their_paths():
    requested = _model_with(f"35C#{FULL_CHARGE | HEAT_REQUEST:02X}00000000000000 R")
    assert requested["paths"]["/Io/FullChargeRequested"] == 1
    assert requested["paths"]["/Diagnostics/Heating/HeatRequest"] == 1

    cleared = _model_with("35C#0000000000000000 R")
    assert cleared["paths"]["/Io/FullChargeRequested"] == 0
    assert cleared["paths"]["/Diagnostics/Heating/HeatRequest"] == 0


def test_precharge_and_heater_mos_map_to_pack_paths():
    flags = MOS_PRECHARGE | MOS_HEATER
    paths = _model_with(f"110#00000000000000{flags:02X} R")["paths"]
    assert paths["/Diagnostics/Pack/1/PrechargeMosClosed"] == 1
    assert paths["/Diagnostics/Pack/1/HeaterMosClosed"] == 1


def test_balance_mask_and_heating_film_map_to_pack_paths():
    paths = _model_with("400#0200000005000000 R")["paths"]
    # Bytes 4-5, little endian: cells 1 and 3 are shunting.
    assert paths["/Diagnostics/Pack/1/BalanceMask"] == 5

    paths = _model_with("250#E600FA0064006400 R")["paths"]
    # Bytes 2-3, little endian, scaled by 0.1: the film reads 25.0 C.
    assert paths["/Diagnostics/Pack/1/HeatingFilmTemperature"] == 25.0


def test_firmware_and_boot_mirror_onto_per_pack_paths():
    # 0x500 + (pack - 1) carries the identity per pack; the bank-level pair
    # mirrors pack 1.  A pack answers only while it is online, so pack 2
    # needs its own 0x111 flags frame before its 0x501 identity publishes.
    at = _capture_end() + 0.5
    cache = replay([CAPTURE], 230.0)
    cache.apply(parse_candump_line(f"({at:.1f}) can0 111#0000000000000000 R"))
    cache.apply(parse_candump_line(f"({at + 0.1:.1f}) can0 501#E003AA56312E3045 R"))
    paths = build_mock_dbus_model(cache.snapshot(at=at + 0.3))["paths"]
    assert paths["/Diagnostics/Pack/2/FirmwareMarker"] == "E003"
    assert paths["/Diagnostics/Pack/2/BootVersion"] == "V1.0E"

    # Pack 1 keeps the bare twin, so its per-pack pair equals the bank pair.
    paths = _model_with("500#E003AA56312E3045 R")["paths"]
    assert paths["/Diagnostics/Pack/1/FirmwareMarker"] == "E003"
    assert paths["/Diagnostics/Pack/1/BootVersion"] == "V1.0E"
    assert paths["/Diagnostics/Pack/1/FirmwareMarker"] == paths["/Diagnostics/Deye/FirmwareMarker"]


def _model_with_frames(*lines: str) -> dict:
    """Replay the capture, then let several synthetic frames in, in order."""
    at = _capture_end() + 0.5
    cache = replay([CAPTURE], 230.0)
    for offset, line in enumerate(lines):
        cache.apply(parse_candump_line(f"({at + offset * 0.1:.1f}) can0 {line}"))
    return build_mock_dbus_model(cache.snapshot(at=at + len(lines) * 0.1 + 0.2))


def test_pack_status_is_read_per_pack_not_from_pack_one():
    # 0x401 is pack 2 (its 0x111 must be fresh first).  Different mode, fault,
    # cycle and mask than pack 1's capture: an off-by-one in the pack lookup
    # would publish pack 1's values under pack 2, or the other way round.
    paths = _model_with_frames(
        "111#0000000000000031 R",
        "401#0101020009000200 R",
    )["paths"]

    assert paths["/Diagnostics/Pack/2/OperationMode"] == "charge"
    assert paths["/Diagnostics/Pack/2/FaultLevel"] == "minor"
    assert paths["/Diagnostics/Pack/2/CycleCount"] == 2
    assert paths["/Diagnostics/Pack/2/BalanceMask"] == 9
    # Pack 1 keeps what its own capture says: nothing of the 0x401 leaked in.
    assert paths["/Diagnostics/Pack/1/OperationMode"] == "standstill"
    assert paths["/Diagnostics/Pack/1/FaultLevel"] == "none"
    assert paths["/Diagnostics/Pack/1/CycleCount"] == 0
    assert paths["/Diagnostics/Pack/1/BalanceMask"] == 0


def test_pack_identity_is_read_per_pack_not_shifted():
    # Distinct payloads per pack: a shift in the 0x500 + (pack - 1) lookup
    # would swap them, which identical payloads could never reveal.
    paths = _model_with_frames(
        "111#0000000000000031 R",
        "500#E003AA56312E3045 R",
        "501#E004AA56312E3046 R",
    )["paths"]

    assert paths["/Diagnostics/Pack/1/FirmwareMarker"] == "E003"
    assert paths["/Diagnostics/Pack/2/FirmwareMarker"] == "E004"
    assert paths["/Diagnostics/Deye/FirmwareMarker"] == "E003"


def test_offline_pack_publishes_none_on_the_new_paths():
    # 0x110-family staleness is what makes a pack offline; the new per-pack
    # paths must follow it instead of repeating the last reading.
    at = _capture_end() + 600.0
    cache = replay([CAPTURE], 230.0)
    paths = build_mock_dbus_model(cache.snapshot(at=at))["paths"]

    for path in (
        "/Diagnostics/Pack/1/OperationMode",
        "/Diagnostics/Pack/1/FaultLevel",
        "/Diagnostics/Pack/1/CycleCount",
        "/Diagnostics/Pack/1/ActiveConditions",
        "/Diagnostics/Pack/1/FirmwareMarker",
        "/Diagnostics/Pack/1/BootVersion",
    ):
        assert paths[path] is None, path


def test_active_conditions_join_uses_a_comma_space():
    from deye_virtual_battery.dbus_model import pack_paths

    fields = {
        "packs.1.pack.active_v33_conditions": {
            "effective_value": ["charge_over_voltage", "cell_over_voltage"],
        },
        "packs.1.mos.raw_flags": {"effective_value": 0x31},
        "bank.packs_seen": {"effective_value": [1]},
    }
    paths = pack_paths(fields, ready=True)
    assert (
        paths["/Diagnostics/Pack/1/ActiveConditions"]
        == "charge_over_voltage, cell_over_voltage"
    )


def test_heating_film_no_sensor_sentinel_publishes_none():
    # The preserved capture carries -40.0, the BMS "no sensor" sentinel.
    paths = build_mock_dbus_model(replay([CAPTURE], 230.0).snapshot())["paths"]
    assert paths["/Diagnostics/Pack/1/HeatingFilmTemperature"] is None


def test_pack_status_cycles_and_conditions_publish():
    # 0x400 decodes the pack's own status; the slot mirrors it per pack.
    # Byte 0 is the mode, bytes 2-3 are the cycle count (LE), bytes 4-5 the
    # balance mask, byte 6 the substate: standstill, 2 cycles, cells 1 and 3
    # shunting, substate 3.
    paths = _model_with("400#0000020005000300 R")["paths"]
    assert paths["/Diagnostics/Pack/1/OperationMode"] == "standstill"
    assert paths["/Diagnostics/Pack/1/FaultLevel"] == "none"
    assert paths["/Diagnostics/Pack/1/CycleCount"] == 2

    # A healthy pack publishes its condition list as an empty string, the
    # same convention the bank-level /Diagnostics/Deye/ActiveConditions uses;
    # in the preserved single-pack capture the two lists must agree exactly.
    assert paths["/Diagnostics/Pack/1/ActiveConditions"] == (
        paths["/Diagnostics/Deye/ActiveConditions"]
    )

    # A pack that is online but silent has its 0x110 tables empty: "" too.
    at = _capture_end() + 0.5
    cache = replay([CAPTURE], 230.0)
    cache.apply(parse_candump_line(f"({at:.1f}) can0 111#0000000000000000 R"))
    offline_conditions = build_mock_dbus_model(cache.snapshot(at=at + 0.3))["paths"]
    assert offline_conditions["/Diagnostics/Pack/2/ActiveConditions"] == ""
