"""Full-log coverage for DeyePackInfo/snapshot.py.

snapshot.py runs standalone on the GX (the driver package is not importable
from DeyePackInfo/), so its list of published paths is copied rather than
imported.  This test compares that list with the driver's real path set: a new
path added to dbus_model.py must either be logged or explicitly excluded, and
a path removed from the driver must not linger in the log spec.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "DeyePackInfo" / "snapshot.py"
FIXTURE = ROOT / "tests" / "data" / "deye-se-f12c-sample-5min.log"

_spec = importlib.util.spec_from_file_location("snapshot_full", TOOL)
assert _spec is not None and _spec.loader is not None
snapshot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(snapshot)

from deye_virtual_battery.cli import replay  # noqa: E402
from deye_virtual_battery.dbus_model import build_mock_dbus_model  # noqa: E402


def _as_template(path: str) -> str:
    return re.sub(r"/(Pack|Battery)/\d+/", r"/\1/{n}/", path)


def _published_templates() -> set[str]:
    cache = replay([FIXTURE], 230)
    published = set(build_mock_dbus_model(cache.snapshot(at=1e9))["paths"])
    return {_as_template(path) for path in published}


def _logged_templates() -> set[str]:
    ac_paths = {
        path for name, (path, _digits) in snapshot.COLUMN_SPEC.items()
        if name in snapshot.AC_ORDER
    }
    base = {
        path for _name, (path, _digits) in snapshot.COLUMN_SPEC.items()
        if path and path not in ac_paths
    }
    return {_as_template(path) for path in base} | set(
        snapshot.EXTRA_PATH_TEMPLATES
    )


def test_every_published_path_is_logged_or_explicitly_excluded():
    published = _published_templates()
    logged = _logged_templates()
    excluded = set(snapshot.EXCLUDED_PATHS)
    assert not (published - logged - excluded), (
        "published but not logged: " + ", ".join(sorted(published - logged - excluded))
    )
    assert not (logged - published - excluded), (
        "logged but not published: " + ", ".join(sorted(logged - published - excluded))
    )
    assert not (logged & excluded), "an excluded path is being logged"


def test_the_full_header_keeps_legacy_columns_and_adds_every_extra():
    extra = snapshot.extra_paths([1, 2])
    header = snapshot.format_header(extra=extra).split(",")
    assert header[:2] == ["epoch", "time"]
    # Analyzers read these short names; they must survive the wider schema.
    assert "batt_v" in header and "cell_max" in header and "bal1" in header
    assert "Diagnostics_Deye_CellSpread" in header
    assert "Diagnostics_Pack_1_MaxCellVoltage" in header
    assert "Diagnostics_Pack_2_MaxCellVoltage" in header
    assert "Diagnostics_Pack_3_MaxCellVoltage" not in header
    assert "Battery_1_Current" in header
    assert header[-2:] == ["hcv_src", "cond"]
    assert len(header) == len(set(header)), "duplicate column names"


def test_full_row_width_matches_header_and_missing_values_are_dashes():
    extra = snapshot.extra_paths([1, 2])

    class EmptyReader:
        def get(self, path):
            return None

    values = snapshot.collect(EmptyReader(), extra=extra)
    row = snapshot.format_csv(values, extra=extra, epoch=1, clock="00:00:00")
    cells = row.split(",")
    assert len(cells) == len(snapshot.format_header(extra=extra).split(","))
    assert cells[2] == "-"  # batt_v absent -> "-", never an invented 0
    assert "Diagnostics_Deye_CellSpread" not in row  # values, not names


def test_extra_paths_keep_raw_values_not_rounded_to_three_decimals():
    """59 of the extra paths are integers; %.3f used to corrupt them."""

    class Reader:
        values = {
            "/Connected": 1,
            "/Diagnostics/VoltageDelta": 8e-7,
            "/Diagnostics/Deye/CellSpread": 37.0,
            "/DeviceInstance": 513,
            "/Diagnostics/Pack/1/MaxCellVoltage": 3.31,
            "/Manufacturer": "Deye, Inc",
        }

        def get(self, path):
            return self.values.get(path)

    extra = snapshot.extra_paths([1])
    values = snapshot.collect(Reader(), extra=extra)
    row = snapshot.format_csv(values, extra=extra, epoch=1, clock="00:00:00")
    fields = dict(zip(snapshot.format_header(extra=extra).split(","), row.split(",")))
    assert fields["Connected"] == "1"
    assert fields["Diagnostics_VoltageDelta"] == "8e-07"
    assert fields["Diagnostics_Deye_CellSpread"] == "37.0"
    assert fields["DeviceInstance"] == "513"
    assert fields["Diagnostics_Pack_1_MaxCellVoltage"] == "3.31"
    assert fields["Manufacturer"] == "Deye; Inc"  # comma cannot split a field


def test_detect_packs_only_includes_packs_with_an_online_slot():
    class Reader:
        def get(self, path):
            return 1 if path in (
                "/Diagnostics/Pack/1/Online", "/Diagnostics/Pack/2/Online",
            ) else None

    assert snapshot.detect_packs(Reader()) == [1, 2]
    names = [snapshot.column_name(p) for p in snapshot.extra_paths([1, 2])]
    assert "Diagnostics_Pack_1_MaxCellVoltage" in names
    assert "Diagnostics_Pack_2_MaxCellVoltage" in names
    assert "Diagnostics_Pack_3_MaxCellVoltage" not in names


def test_appending_to_a_file_with_a_different_header_is_refused(tmp_path):
    class Reader:
        def get(self, path):
            return None

    extra = snapshot.extra_paths([1, 2])
    target = tmp_path / "old.csv"
    target.write_text("epoch,time,batt_v\n")
    args = SimpleNamespace(path=None, json=False, out=str(target), csv=False,
                           ac=False, compact=False)
    sampler = SimpleNamespace(service="x", extra=extra, compact=False,
                              arguments=args, settings={}, reader=Reader())
    with pytest.raises(ValueError, match="existing header"):
        snapshot.emit(snapshot.collect(Reader(), extra=extra), args, sampler)
    assert len(target.read_text().splitlines()) == 1  # no corrupted row


def test_meta_is_refreshed_when_a_new_run_appends_to_a_matching_file(tmp_path):
    class Reader:
        def get(self, path):
            return None

    extra = snapshot.extra_paths([1])
    target = tmp_path / "run.csv"
    args = SimpleNamespace(path=None, json=False, out=str(target), csv=False,
                           ac=False, compact=False)
    first = SimpleNamespace(service="x", extra=extra, compact=False,
                            arguments=args, reader=Reader(),
                            settings={"BALANCE_START_CELL_V": "3.45"})
    second = SimpleNamespace(service="x", extra=extra, compact=False,
                             arguments=args, reader=Reader(),
                             settings={"BALANCE_START_CELL_V": "3.40"})
    values = snapshot.collect(Reader(), extra=extra)
    snapshot.emit(values, args, first)
    snapshot.emit(values, args, second)
    meta = json.loads((tmp_path / "run.csv.meta").read_text())
    assert meta["config"]["BALANCE_START_CELL_V"] == "3.40"
    assert len(target.read_text().splitlines()) == 3  # header + 2 rows


def test_compact_mode_writes_the_legacy_row_only():
    extra = snapshot.extra_paths([1, 2])
    header = snapshot.format_header(compact=True, extra=extra).split(",")
    assert "Diagnostics_Deye_CellSpread" not in header
    assert len(header) == 18  # epoch,time + 14 base + 2 text
    row = snapshot.format_csv({}, compact=True, extra=extra, epoch=1, clock="00:00:00")
    assert len(row.split(",")) == len(header)


def test_emit_writes_header_meta_and_a_matching_full_row(tmp_path):
    """End-to-end -o path: header, one row and sidecar, no D-Bus needed."""
    extra = snapshot.extra_paths([1, 2])

    class Reader:
        def get(self, path):
            return None

    target = tmp_path / "run.csv"
    args = SimpleNamespace(
        path=None, json=False, out=str(target), csv=False, ac=False,
        compact=False,
    )
    sampler = SimpleNamespace(
        service="com.victronenergy.battery.deye_lv",
        extra=extra, compact=False, arguments=args, settings={},
        reader=Reader(),
    )
    snapshot.emit(snapshot.collect(Reader(), extra=extra), args, sampler)
    lines = target.read_text().splitlines()
    assert len(lines) == 2
    assert lines[0] == snapshot.format_header(extra=extra)
    assert len(lines[1].split(",")) == len(lines[0].split(","))
    assert (tmp_path / "run.csv.meta").exists()


def test_metadata_sidecar_records_the_build_and_config(tmp_path):
    extra = snapshot.extra_paths([1, 2])

    class Reader:
        def get(self, path):
            return "0.8.3" if path == "/Mgmt/ProcessVersion" else None

    class Arguments:
        ac = False

    sampler = SimpleNamespace(
        service="com.victronenergy.battery.deye_lv",
        compact=False,
        extra=extra,
        settings={"BALANCE_START_CELL_V": "3.40", "TAPER_STEPS": ""},
        arguments=Arguments(),
        reader=Reader(),
    )
    target = tmp_path / "run.csv"
    snapshot.write_meta(target, sampler)
    meta = json.loads((tmp_path / "run.csv.meta").read_text())
    assert meta["schema_version"] == 2
    assert meta["packs"] == [1, 2]
    assert meta["config"]["BALANCE_START_CELL_V"] == "3.40"
    assert meta["process_version"] == "0.8.3"
    assert meta["clock"] == "local"
    assert "utc_offset" in meta and "tz" in meta
    assert "Diagnostics_Deye_CellSpread" in meta["columns"]
    assert "/Battery/{n}/Serial" in meta["excluded_paths"]
