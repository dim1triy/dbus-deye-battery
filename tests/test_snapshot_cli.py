"""snapshot.py against a stub ``dbus`` module — the real reader path.

The unit tests in ``test_snapshot.py`` replace ``DbusReader`` with a dict, which
cannot catch defects in the reader itself: a value cache that freezes `--loop`
after the first sample, or an invalid D-Bus slot (Venus exports ``None`` as an
empty ``dbus.Array``) stringified into a CSV field.  These tests run the script
as the GX does, with a stub module first on PYTHONPATH.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "DeyePackInfo" / "snapshot.py"

STUB = '''\
"""Minimal dbus-python stand-in: values advance on every read."""
import itertools

_counter = itertools.count()


class Array(list):
    """dbus.Array: an empty one is how Venus exports an invalid value."""

    def __init__(self, seq, signature=None):
        super().__init__(seq)
        self.signature = signature

    def __repr__(self):
        if not self:
            return "dbus.Array([], signature=dbus.Signature('i'))"
        return list.__repr__(self)


class _Item:
    def __init__(self, value):
        self.value = value

    def GetValue(self):
        return self.value


class _Bus:
    def get_object(self, service, path):
        if path == "/Diagnostics/Deye/ChargeTaperCap":
            return _Item(Array([]))                     # invalid slot
        if path == "/Dc/0/Voltage":
            return _Item(53.0 + next(_counter) * 0.1)    # changes every read
        if path == "/Soc":
            return _Item(90.0)
        if path == "/Diagnostics/Deye/ActiveConditions":
            return _Item("cell_over_voltage, cell_high_voltage_warning")
        if path in ("/Diagnostics/Pack/1/Online", "/Diagnostics/Pack/2/Online"):
            return _Item(1)
        if path == "/Connected":
            return _Item(1)
        if path == "/Diagnostics/VoltageDelta":
            return _Item(8e-7)
        if path == "/Diagnostics/Deye/RejectedLimitFrames":
            return _Item(Array([]))
        raise KeyError(path)

    def list_names(self):
        return ["com.victronenergy.battery.deye_lv"]


def SessionBus(private=True):
    return _Bus()


def SystemBus(private=True):
    return _Bus()


def Interface(obj, iface):
    return obj
'''


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    (tmp_path / "dbus.py").write_text(STUB)
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(tmp_path)
    # snapshot.py prefers dbus.SessionBus when DBUS_SESSION_BUS_ADDRESS is set
    # (a PC-side fallback).  These tests model the GX, where there is no
    # session bus: an ambient desktop session must not change the result.
    environment.pop("DBUS_SESSION_BUS_ADDRESS", None)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=environment,
        timeout=60,
    )


def test_loop_keeps_reading_instead_of_replaying_the_first_sample(tmp_path):
    """A value cache here would write 86400 identical rows per day."""
    finished = _run(tmp_path, "--loop", "0.1", "--count", "3", "--csv")
    assert finished.returncode == 0, finished.stderr
    rows = finished.stdout.splitlines()
    assert len(rows) == 3
    voltages = [row.split(",")[2] for row in rows]
    assert voltages == ["53.00", "53.10", "53.20"]


def test_an_invalid_slot_prints_a_dash_and_never_splits_the_csv(tmp_path):
    finished = _run(tmp_path, "--csv")
    assert finished.returncode == 0, finished.stderr
    row = finished.stdout.strip()
    header = _run(tmp_path, "--header").stdout.strip().split(",")
    cells = row.split(",")
    assert len(cells) == len(header)
    assert "dbus.Array" not in row
    assert cells[header.index("cap")] == "-"


def test_a_comma_in_a_published_list_cannot_split_a_field(tmp_path):
    finished = _run(tmp_path, "--csv")
    row = finished.stdout.strip().split(",")
    header = _run(tmp_path, "--header").stdout.strip().split(",")
    assert row[header.index("cond")] == (
        "cell_over_voltage; cell_high_voltage_warning"
    )


def test_ac_columns_are_empty_without_a_vebus_service(tmp_path):
    finished = _run(tmp_path, "--csv", "--ac")
    assert finished.returncode == 0, finished.stderr
    cells = finished.stdout.strip().split(",")
    header = _run(tmp_path, "--header", "--ac").stdout.strip().split(",")
    assert len(cells) == len(header)
    for name in ("ain", "vac", "fac", "iac"):
        assert cells[header.index(name)] == "-"


def test_full_csv_detects_packs_and_keeps_raw_values(tmp_path):
    finished = _run(tmp_path, "--csv")
    assert finished.returncode == 0, finished.stderr
    header = _run(tmp_path, "--header").stdout.strip().split(",")
    cells = finished.stdout.strip().split(",")
    assert len(cells) == len(header)
    fields = dict(zip(header, cells))
    assert "Diagnostics_Pack_1_MaxCellVoltage" in fields
    assert "Diagnostics_Pack_2_MaxCellVoltage" in fields
    assert "Diagnostics_Pack_3_MaxCellVoltage" not in fields
    assert fields["Connected"] == "1"
    assert fields["Diagnostics_VoltageDelta"] == "8e-07"
    assert fields["Diagnostics_Deye_RejectedLimitFrames"] == "-"
    assert "dbus.Array" not in finished.stdout


def test_nonsense_intervals_are_refused(tmp_path):
    for arguments in (("--loop", "0"), ("--loop", "nan"), ("--loop", "-1")):
        finished = _run(tmp_path, *arguments)
        assert finished.returncode == 2, arguments
        assert "positive number" in finished.stderr
    finished = _run(tmp_path, "--loop", "1", "--count", "-2")
    assert finished.returncode == 2
    assert "negative" in finished.stderr
