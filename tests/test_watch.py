"""watch.sh: one sample of the live battery/charge monitor, off-device.

The script is the on-device replacement for the hand-typed dbus loops, so its
columns must be right: raw BMS request vs published limit, the taper flag and
cap, and (with --ac) the input state that explains a grid dropout.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "DeyePackInfo" / "watch.sh"

VALUES = """/Dc/0/Voltage=53.6
/Dc/0/Current=-14.3
/Soc=93
/System/MinCellVoltage=3.336
/System/MaxCellVoltage=3.338
/Info/MaxChargeVoltage=57.2
/Diagnostics/Deye/RawCcl=40
/Info/MaxChargeCurrent=15
/Diagnostics/ChargeTaper=0
/Diagnostics/Deye/ChargeTaperCap=0.7
/Alarms/HighCellVoltage=0
/Diagnostics/Alarms/HighCellVoltageSource=
/Diagnostics/Deye/ActiveConditions=
/Diagnostics/Pack/1/BalanceMask=8738
/Diagnostics/Pack/2/BalanceMask=17411
/Ac/ActiveIn/ActiveInput=value = 0
/Ac/ActiveIn/L1/V=value = 225.13999938964844
/Ac/ActiveIn/L1/F=value = 50.0099983215332
/Ac/ActiveIn/L1/I=value = 4.440000057220459
"""


def _device(root: Path, values: str = VALUES) -> None:
    binary = root / "bin"
    binary.mkdir()
    (binary / "dbus").write_text(
        "#!/bin/sh\n"
        'if [ $# -eq 1 ]; then\n'
        '    echo "com.victronenergy.vebus.ttyS3 vebus"\n'
        '    echo "com.victronenergy.battery.deye_lv battery"\n'
        "    exit 0\n"
        "fi\n"
        'line=$(grep -m1 "^$3=" "$STUB_VALUES" 2>/dev/null) || exit 1\n'
        'printf "%s\\n" "${line#*=}"\n'
    )
    (binary / "dbus").chmod(0o755)
    data = root / "data" / "deye-virtual-battery"
    data.mkdir(parents=True)
    (data / "config").write_text("SERVICE_NAME=com.victronenergy.battery.deye_lv\n")
    (root / "values").write_text(values)


def _run(root: Path, *args: str) -> subprocess.CompletedProcess:
    environment = dict(os.environ)
    environment["PATH"] = f"{root / 'bin'}:{environment['PATH']}"
    environment["DATA"] = str(root / "data")
    environment["STUB_VALUES"] = str(root / "values")
    return subprocess.run(
        ["sh", str(SCRIPT), "-n", "1", "-c", "1", *args],
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
    )


def test_one_sample_prints_the_header_and_values(tmp_path):
    _device(tmp_path)
    finished = _run(tmp_path)
    assert finished.returncode == 0, finished.stderr
    header, row = finished.stdout.splitlines()
    assert "batt_v" in header and "ccl_pub" in header and "taper" in header
    assert "bal1" in header and "bal2" in header
    assert "8738" in row and "17411" in row
    assert "53.60" in row and "-14.3" in row and "3.338" in row
    assert "spread" in header
    # raw BMS request and the published limit are separate columns
    assert "40.0" in row and "15.0" in row


def test_ac_mode_adds_the_input_columns(tmp_path):
    _device(tmp_path)
    finished = _run(tmp_path, "--ac")
    assert finished.returncode == 0, finished.stderr
    header, row = finished.stdout.splitlines()
    assert "ain" in header and "vac" in header and "fac" in header
    assert "225.1" in row and "50.01" in row and "4.44" in row


def test_csv_rows_carry_a_header_and_the_raw_values(tmp_path):
    _device(tmp_path)
    target = tmp_path / "run.csv"
    finished = _run(tmp_path, "-o", str(target))
    assert finished.returncode == 0, finished.stderr
    lines = target.read_text().splitlines()
    assert lines[0].startswith("epoch,time,batt_v,batt_a")
    assert lines[0].endswith(",hcv_src,cond")
    assert len(lines) == 2
    assert lines[1].split(",")[2] == "53.6"
    # cell_max - cell_min in mV, kept beside the two cells it comes from
    assert lines[1].split(",")[7] == "2"
    assert lines[1].split(",")[8] == "57.2"
    assert lines[1].split(",")[14:] == ["8738", "17411", "-", "-"]


def test_the_alarm_source_is_named_beside_the_alarm(tmp_path):
    """A red alarm has two possible sources; the row must say which one."""
    values = VALUES.replace("/Alarms/HighCellVoltage=0", "/Alarms/HighCellVoltage=2")
    values = values.replace(
        "/Diagnostics/Alarms/HighCellVoltageSource=",
        "/Diagnostics/Alarms/HighCellVoltageSource=deye:cell_over_voltage",
    )
    values = values.replace(
        "/Diagnostics/Deye/ActiveConditions=",
        "/Diagnostics/Deye/ActiveConditions=cell_over_voltage, cell_voltage_difference_high",
    )
    _device(tmp_path, values)
    target = tmp_path / "run.csv"
    finished = _run(tmp_path, "-o", str(target))
    assert finished.returncode == 0, finished.stderr
    assert "alarm source: deye:cell_over_voltage" in finished.stdout
    assert "conditions:   cell_over_voltage, cell_voltage_difference_high" in finished.stdout
    row = target.read_text().splitlines()[1].split(",")
    assert row[-2] == "deye:cell_over_voltage"
    # The condition list is ", "-joined on D-Bus; commas would split the field.
    assert row[-1] == "cell_over_voltage; cell_voltage_difference_high"


def test_an_unknown_argument_is_refused(tmp_path):
    _device(tmp_path)
    finished = _run(tmp_path, "--nope")
    assert finished.returncode == 2
    assert "unknown argument" in finished.stderr


def test_it_runs_under_busybox_awk(tmp_path):
    # The GX uses BusyBox awk, which rejects %.*f outright: every numeric
    # column silently printed empty until the format was built as "%." d "f".
    busybox = shutil.which("busybox")
    if busybox is None:
        pytest.skip("busybox is not installed on this host")
    _device(tmp_path)
    shim = tmp_path / "bb"
    shim.mkdir()
    (shim / "awk").symlink_to(busybox)
    environment = dict(os.environ)
    environment["PATH"] = f"{shim}:{tmp_path / 'bin'}:{environment['PATH']}"
    environment["DATA"] = str(tmp_path / "data")
    environment["STUB_VALUES"] = str(tmp_path / "values")
    finished = subprocess.run(
        ["sh", str(SCRIPT), "-n", "1", "-c", "1"],
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
    )
    assert finished.returncode == 0, finished.stderr
    assert "not supported" not in finished.stderr
    _header, row = finished.stdout.splitlines()
    assert "53.60" in row and "3.338" in row and "0.7" in row
