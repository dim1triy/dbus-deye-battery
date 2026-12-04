"""snapshot.py: one fast D-Bus read of the battery service, off-device.

The point of this tool is that a sample costs one interpreter start instead of
one per path, so its CSV must stay byte-compatible with watch.sh's: the same
night's log may be written by either tool.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "DeyePackInfo" / "snapshot.py"
WATCH = ROOT / "DeyePackInfo" / "watch.sh"

_SPEC = importlib.util.spec_from_file_location("snapshot", TOOL)
snapshot = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(snapshot)


class FakeReader:
    """Stands in for DbusReader: a dict of path -> value, None when missing."""

    def __init__(self, values: dict[str, object] | None = None):
        self.values = values or {}
        self.read = []

    def get(self, path):
        self.read.append(path)
        return self.values.get(path)

    def find_service(self, prefix="com.victronenergy.vebus"):
        return self.values.get("__vebus__")


GOOD_VALUES = {
    "/Dc/0/Voltage": 55.9,
    "/Dc/0/Current": 1.9,
    "/Soc": 99.0,
    "/System/MinCellVoltage": 3.392,
    "/System/MaxCellVoltage": 3.649,
    "/Info/MaxChargeVoltage": 57.2,
    "/Diagnostics/Deye/RawCcl": 10.0,
    "/Info/MaxChargeCurrent": 0.7,
    "/Diagnostics/ChargeTaper": 1,
    "/Diagnostics/Deye/ChargeTaperCap": 0.7,
    "/Alarms/HighCellVoltage": 2,
    "/Diagnostics/Pack/1/BalanceMask": 546,
    "/Diagnostics/Pack/2/BalanceMask": 17410,
    "/Diagnostics/Alarms/HighCellVoltageSource": "deye:cell_over_voltage",
    "/Diagnostics/Deye/ActiveConditions": "cell_over_voltage, cell_voltage_difference_high",
}


def test_header_matches_watch_sh_column_order():
    header = snapshot.format_header()
    assert header == (
        "epoch,time,batt_v,batt_a,soc,cell_min,cell_max,spread,cvl,ccl_raw,"
        "ccl_pub,taper,cap,alarm,bal1,bal2,hcv_src,cond"
    )
    # Both tools write the same file, so watch.sh must carry the same base row.
    assert snapshot.BASE_HEADER in WATCH.read_text()


def test_csv_row_carries_the_values_in_the_header_order():
    values = snapshot.collect(FakeReader(GOOD_VALUES))
    row = snapshot.format_csv(values, epoch=1796413250, clock="19:00:50")
    cells = row.split(",")
    header = snapshot.format_header().split(",")
    assert len(cells) == len(header)
    fields = dict(zip(header, cells))
    assert fields["time"] == "19:00:50"
    assert fields["batt_v"] == "55.90"
    assert fields["cell_max"] == "3.649"
    assert fields["spread"] == "257"           # (3.649 - 3.392) * 1000
    assert fields["ccl_pub"] == "0.7"
    assert fields["alarm"] == "2"
    assert fields["hcv_src"] == "deye:cell_over_voltage"
    # Commas inside a published list must not split the CSV field.
    assert fields["cond"] == "cell_over_voltage; cell_voltage_difference_high"


def test_missing_paths_print_a_dash_not_a_zero():
    values = snapshot.collect(FakeReader({}))
    row = snapshot.format_csv(values, epoch=1, clock="00:00:00")
    cells = row.split(",")
    assert cells[2] == "-" and cells[6] == "-" and cells[-1] == "-"
    assert snapshot.format_row(values).count("-") >= 14


def test_ac_columns_only_when_asked():
    values = snapshot.collect(FakeReader(GOOD_VALUES), with_ac=True)
    header = snapshot.format_header(with_ac=True).split(",")
    assert header[16:20] == ["ain", "vac", "fac", "iac"]
    row = snapshot.format_csv(values, with_ac=True, epoch=1, clock="00:00:00")
    assert len(row.split(",")) == len(header)


def test_a_string_value_is_not_rounded():
    assert snapshot.fmt("deye:cell_over_voltage", None) == "deye:cell_over_voltage"
    assert snapshot.fmt(57.199, 1) == "57.2"
    assert snapshot.fmt(None, 2) == "-"
    assert snapshot.fmt(True, 0) == "1"


def test_main_prints_a_row_and_names_the_alarm_source(monkeypatch, capsys):
    monkeypatch.setattr(snapshot, "DbusReader", lambda service: FakeReader(GOOD_VALUES))
    assert snapshot.main([]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert "batt_v" not in lines[0] and "55.90" in lines[0]
    assert "alarm source: deye:cell_over_voltage" in lines[1]
    assert "conditions:" in lines[2]


def test_main_csv_appends_a_header_once(monkeypatch, tmp_path):
    monkeypatch.setattr(snapshot, "DbusReader", lambda service: FakeReader(GOOD_VALUES))
    target = tmp_path / "run.csv"
    assert snapshot.main(["-o", str(target)]) == 0
    assert snapshot.main(["-o", str(target)]) == 0
    lines = target.read_text().splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("epoch,time,batt_v")
    assert lines[1].split(",")[6] == "3.649"


def test_main_json_and_single_paths(monkeypatch, capsys):
    monkeypatch.setattr(snapshot, "DbusReader", lambda service: FakeReader(GOOD_VALUES))
    assert snapshot.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["alarm"] == 2 and payload["spread"] == 257

    assert snapshot.main(["--path", "/Soc"]) == 0
    assert capsys.readouterr().out.strip() == "/Soc=99.0"


def test_service_name_comes_from_the_installer_config(monkeypatch, tmp_path, capsys):
    config = tmp_path / "config"
    config.write_text("# comment\nSERVICE_NAME=com.victronenergy.battery.custom\n")
    seen = {}

    def fake_reader(service):
        seen["service"] = service
        return FakeReader(GOOD_VALUES)

    monkeypatch.setattr(snapshot, "DbusReader", fake_reader)
    assert snapshot.main(["--config", str(config), "--path", "/Soc"]) == 0
    assert seen["service"] == "com.victronenergy.battery.custom"


def test_an_unknown_argument_is_refused():
    with pytest.raises(SystemExit) as excinfo:
        snapshot.main(["--nope"])
    assert excinfo.value.code == 2


def test_loop_samples_in_one_process(monkeypatch, capsys):
    """A monitor run opens the bus once, however many samples it takes."""
    opened = []

    def factory(service):
        opened.append(service)
        return FakeReader(GOOD_VALUES)

    monkeypatch.setattr(snapshot, "DbusReader", factory)
    assert snapshot.main(["--loop", "0.2", "--count", "3"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert "batt_v" in out[0]                 # one table header...
    assert sum(1 for line in out if line.startswith("    time")) == 1
    assert len([line for line in out if "55.90" in line]) == 3   # ...three rows
    assert len(opened) == 1                   # not one interpreter per sample


def test_loop_appends_rows_with_one_header(monkeypatch, tmp_path):
    monkeypatch.setattr(snapshot, "DbusReader", lambda service: FakeReader(GOOD_VALUES))
    target = tmp_path / "run.csv"
    assert snapshot.main(["--loop", "0.2", "--count", "3", "-o", str(target)]) == 0
    lines = target.read_text().splitlines()
    assert len(lines) == 4
    assert sum(1 for line in lines if line.startswith("epoch,time")) == 1


def test_loop_stops_cleanly_on_ctrl_c(monkeypatch):
    monkeypatch.setattr(snapshot, "DbusReader", lambda service: FakeReader(GOOD_VALUES))

    def interrupted(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(snapshot.time, "sleep", interrupted)
    assert snapshot.main(["--loop", "5"]) == 0


def test_count_needs_loop():
    with pytest.raises(SystemExit) as excinfo:
        snapshot.main(["--count", "3"])
    assert excinfo.value.code == 2


def test_an_unwritable_output_stops_the_monitor(monkeypatch, tmp_path):
    """A pulled stick is a stop condition, not a per-second traceback."""
    monkeypatch.setattr(snapshot, "DbusReader", lambda service: FakeReader(GOOD_VALUES))
    missing = tmp_path / "not-mounted" / "run.csv"
    assert snapshot.main(["--loop", "0.2", "--count", "2", "-o", str(missing)]) == 2
