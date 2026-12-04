"""analyze-charge-envelope.py: bank voltage -> top cell, on synthetic data.

The tool answers "what pack voltage keeps the runner under X" from real
samples; the arithmetic is checked here against a known synthetic relation.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "analyze-charge-envelope.py"

_SPEC = importlib.util.spec_from_file_location("analyze_charge_envelope", TOOL)
tool = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(tool)

HEADER = (
    "epoch,time,batt_v,batt_a,soc,cell_min,cell_max,spread,cvl,ccl_raw,"
    "ccl_pub,taper,cap,alarm,bal1,bal2"
)


def _write(path: Path, rows, header: str | None = HEADER) -> Path:
    lines = [header] if header else []
    for index, (voltage, current, top) in enumerate(rows):
        lines.append(
            f"{1000 + index},00:00:0{index % 10},{voltage:.1f},{current:.1f},99.0,"
            f"{top - 0.02:.3f},{top:.3f},20,57.2,10,10,1,0.7,2,0,0"
        )
    path.write_text("\n".join(lines) + "\n")
    return path


def test_solves_the_bank_voltage_for_a_top_cell_threshold(tmp_path):
    # top cell = 3.30 + 0.25 mV per 1 mV of bank voltage  ->  3.55 V at 54.00 V
    rows = [(53.4 + 0.1 * i, 5.0, 3.30 + (53.4 + 0.1 * i - 53.0) * 0.25) for i in range(30)]
    path = _write(tmp_path / "run.csv", rows)

    report = tool.analyse([str(path)], 16, [3.55, 3.60])
    solved = {entry["threshold"]: entry for entry in report["thresholds"]}

    assert report["charge_samples"] == 30
    assert solved[3.55]["voltage"] == 54.0
    assert solved[3.55]["inside_observed_range"] is True
    assert solved[3.60]["voltage"] == 54.2
    assert report["fit"]["r2"] > 0.999


def test_rows_without_a_header_still_parse(tmp_path):
    rows = [(54.0 + 0.1 * i, 5.0, 3.40 + 0.1 * i) for i in range(10)]
    path = _write(tmp_path / "run.csv", rows, header=None)
    report = tool.analyse([str(path)], 16, [3.55])
    assert report["charge_samples"] == 10


def test_a_discharging_log_has_nothing_to_solve(tmp_path):
    rows = [(53.0, -5.0, 3.35) for _ in range(10)]
    path = _write(tmp_path / "run.csv", rows)
    report = tool.analyse([str(path)], 16, [3.55])
    assert report["charge_samples"] == 0
    assert report["thresholds"][0]["voltage"] is None
    assert "nothing to analyse" in tool.render(report)


def test_missing_values_are_skipped_not_invented(tmp_path):
    path = tmp_path / "run.csv"
    path.write_text(
        HEADER + "\n"
        "1,00:00:01,-,5,99,,3.5,20,57.2,10,10,1,0.7,2,0,0\n"
        "2,00:00:02,54.0,5,99,3.40,3.50,100,57.2,10,10,1,0.7,2,0,0\n"
    )
    report = tool.analyse([str(path)], 16, [3.55])
    assert report["meta"]["rows"] == 1
    assert report["meta"]["skipped"] == 1


def test_bins_keep_every_tenth_of_a_volt(tmp_path):
    # int(55.8 / 0.1) is 557 in IEEE-754, so int()-truncation used to file
    # every .3 and .8 voltage under the bin below it.
    # rising order: the branch keeps everything up to the first peak
    rows = [(55.3, 1.0, 3.55) for _ in range(3)] + [(55.8, 1.0, 3.60) for _ in range(3)]
    path = _write(tmp_path / "run.csv", rows)
    report = tool.analyse([str(path)], 16, [3.55])
    keys = [b["voltage"] for b in report["bins"]]
    assert keys == [55.3, 55.8]


def test_crossing_comes_from_bins_when_they_are_populated(tmp_path):
    rows = []
    for voltage, top in ((55.0, 3.50), (55.1, 3.53), (55.2, 3.56), (55.3, 3.59)):
        rows += [(voltage, 1.0, top) for _ in range(3)]
    path = _write(tmp_path / "run.csv", rows)
    report = tool.analyse([str(path)], 16, [3.55])
    found = report["thresholds"][0]
    assert "fitted" not in found        # came from the bins, not the fit
    assert found["between"] == [55.1, 55.2]
    assert 55.1 < found["voltage"] < 55.2


def test_post_peak_relaxation_is_excluded_by_default(tmp_path):
    rows = [(54.0 + 0.1 * i, 2.0, 3.40 + 0.01 * i) for i in range(6)]
    rows += [(54.6, 0.5, 3.30), (54.6, 0.4, 3.28)]      # surface charge relaxing
    path = _write(tmp_path / "run.csv", rows)
    report = tool.analyse([str(path)], 16, [3.55])
    assert report["relaxation_samples_dropped"] == 2
    assert report["charge_samples"] == 6
    kept = tool.analyse([str(path)], 16, [3.55], include_relaxation=True)
    assert kept["charge_samples"] == 8


def test_rows_of_a_different_shape_are_skipped(tmp_path):
    path = tmp_path / "run.csv"
    path.write_text(
        HEADER + "\n"
        "1,00:00:01,54.0,5,99,3.40,3.50,100,57.2,10,10,1,0.7,2,0,0\n"
        "2,00:00:02,54.1,5,99,3.40,3.51,100,57.2,10,10,1,0.7,2,0,0,0,230,50,5\n"
    )
    report = tool.analyse([str(path)], 16, [3.55])
    assert report["meta"]["rows"] == 1
    assert report["meta"]["skipped"] == 1


def test_soc_without_values_does_not_become_nan(tmp_path):
    rows = [(54.0 + 0.1 * i, 5.0, 3.40) for i in range(4)]
    path = tmp_path / "run.csv"
    lines = [HEADER]
    for index, (voltage, current, top) in enumerate(rows):
        lines.append(
            f"{index},00:00:0{index},{voltage:.1f},{current:.1f},-,3.40,{top:.3f},20,"
            "57.2,10,10,1,0.7,2,0,0"
        )
    path.write_text("\n".join(lines) + "\n")
    report = tool.analyse([str(path)], 16, [3.55])
    assert all(b["soc_median"] is None for b in report["bins"])
    import json
    json.dumps(report, allow_nan=False)     # NaN would raise here
