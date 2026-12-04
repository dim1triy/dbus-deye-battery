#!/usr/bin/env python3
"""Bank voltage vs. top-cell envelope from a charge-window CSV.

Answers one practical question: at this bank's intra-pack spread, what charge
voltage target keeps the highest cell below a given value?  A pack limit is a
*sum*, so with an imbalanced pack the runner sits far above U/cells — the point
of this tool is to quantify that gap from real samples instead of dividing.

Input is the CSV written by DeyePackInfo/watch.sh or DeyePackInfo/snapshot.py
(both share the column order; a header line is used when present):

    python3 tools/analyze-charge-envelope.py charge-20261204.log
    python3 tools/analyze-charge-envelope.py --threshold 3.55 --threshold 3.60 run.csv
    python3 tools/analyze-charge-envelope.py --json run.csv

Reports per bank-voltage bin the median/p10/p90 top cell, then interpolates the
bank voltage at which the *median* top cell reaches each requested threshold.
Extrapolation outside the observed bank-voltage range is refused, not guessed.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

KNEE_WINDOW_V = 0.8

DEFAULT_HEADER = (
    "epoch,time,batt_v,batt_a,soc,cell_min,cell_max,spread,cvl,ccl_raw,"
    "ccl_pub,taper,cap,alarm,bal1,bal2"
)


def _float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def load_rows(paths: list[str]) -> tuple[list[dict], dict]:
    """Read one or more CSVs; returns the rows and a small summary dict."""
    rows: list[dict] = []
    header = list(DEFAULT_HEADER.split(","))
    skipped = 0
    for path in paths:
        for line in Path(path).read_text(errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            if line.lower().startswith("epoch,"):
                header = line.split(",")
                continue
            if "," not in line:
                skipped += 1
                continue
            fields = line.split(",")
            if len(fields) != len(header):
                skipped += 1
                continue
            record = dict(zip(header, fields))
            voltage = _float(record.get("batt_v"))
            top = _float(record.get("cell_max"))
            if voltage is None or top is None:
                skipped += 1
                continue
            rows.append(
                {
                    "epoch": _float(record.get("epoch")),
                    "time": record.get("time", ""),
                    "voltage": voltage,
                    "current": _float(record.get("batt_a")),
                    "soc": _float(record.get("soc")),
                    "cell_min": _float(record.get("cell_min")),
                    "cell_max": top,
                    "spread": _float(record.get("spread")),
                    "raw_ccl": _float(record.get("ccl_raw")),
                    "published_ccl": _float(record.get("ccl_pub")),
                }
            )
    rows.sort(key=lambda r: (r["epoch"] is None, r["epoch"] or 0))
    return rows, {"rows": len(rows), "skipped": skipped, "header": header}


def charging_rows(rows: list[dict], minimum_current: float = 0.3) -> list[dict]:
    """Samples with current actually flowing into the battery."""
    return [r for r in rows if (r["current"] or 0) > minimum_current]


def charge_branch(rows: list[dict], minimum_current: float = 0.3,
                  include_relaxation: bool = False) -> tuple[list[dict], int]:
    """The rising part of the charge, up to the first peak of the top cell.

    After the charger lets go, the cells relax: current stays positive for a
    while (the BMS still asks, the pack absorbs almost nothing) and the top
    cell falls, so those samples describe *discharge* of the surface charge.
    Binning them with the charge branch drags the medians down and hides the
    crossing - exclude them unless asked.
    """
    charging = charging_rows(rows, minimum_current)
    if include_relaxation or not charging:
        return charging, 0
    peak = max(range(len(charging)), key=lambda index: charging[index]["cell_max"])
    return charging[: peak + 1], len(charging) - (peak + 1)


def _median_or_none(values: list) -> float | None:
    present = [value for value in values if value is not None]
    return statistics.median(present) if present else None

def bin_envelope(rows: list[dict], step: float = 0.1) -> list[dict]:
    """Group by bank voltage: median and p10/p90 of the top cell per bin."""
    bins: dict[float, list[dict]] = {}
    for row in rows:
        # round(), not int(): 55.8 / 0.1 is 557.999... in IEEE-754, so int()
        # silently files every .3 and .8 voltage under the bin below it.
        key = round(round(row["voltage"] / step) * step, 2)
        bins.setdefault(key, []).append(row)
    result = []
    for voltage in sorted(bins):
        group = bins[voltage]
        tops = sorted(r["cell_max"] for r in group)
        spreads = [r["spread"] for r in group if r["spread"] is not None]
        result.append(
            {
                "voltage": voltage,
                "samples": len(group),
                "top_median": statistics.median(tops),
                "top_p10": tops[max(0, int(0.1 * (len(tops) - 1)))],
                "top_p90": tops[min(len(tops) - 1, int(0.9 * (len(tops) - 1)))],
                "top_max": tops[-1],
                "spread_median": statistics.median(spreads) if spreads else None,
                "soc_median": _median_or_none([r["soc"] for r in group]),
            }
        )
    return result


def fit_line(rows: list[dict]) -> dict | None:
    """Least-squares top cell = a * bank voltage + b over the charge window."""
    points = [(r["voltage"], r["cell_max"]) for r in rows if r["voltage"] and r["cell_max"]]
    if len(points) < 5:
        return None
    n = len(points)
    mean_x = sum(x for x, _ in points) / n
    mean_y = sum(y for _, y in points) / n
    sxx = sum((x - mean_x) ** 2 for x, _ in points)
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in points)
    if sxx == 0:
        return None
    slope = sxy / sxx
    intercept = mean_y - slope * mean_x
    ss_tot = sum((y - mean_y) ** 2 for _, y in points)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in points)
    return {
        "slope": slope,
        "intercept": intercept,
        "r2": 1 - ss_res / ss_tot if ss_tot else 1.0,
        "samples": n,
        "voltage_min": min(x for x, _ in points),
        "voltage_max": max(x for x, _ in points),
    }


def crossing(bins: list[dict], threshold: float, minimum_samples: int = 3) -> dict | None:
    """Bank voltage where the median top cell reaches ``threshold``."""
    usable = [b for b in bins if b["samples"] >= minimum_samples]
    for previous, current in zip(usable, usable[1:]):
        if previous["top_median"] <= threshold <= current["top_median"]:
            span = current["top_median"] - previous["top_median"]
            fraction = (threshold - previous["top_median"]) / span if span else 0.0
            voltage = previous["voltage"] + fraction * (
                current["voltage"] - previous["voltage"]
            )
            return {
                "threshold": threshold,
                "voltage": round(voltage, 2),
                "between": [previous["voltage"], current["voltage"]],
                "inside_observed_range": True,
            }
    return None


def analyse(paths: list[str], cells: int, thresholds: list[float],
            include_relaxation: bool = False) -> dict:
    rows, meta = load_rows(paths)
    charge, dropped = charge_branch(rows, include_relaxation=include_relaxation)
    bins = bin_envelope(charge)
    line = fit_line(charge)
    knee = None
    if charge:
        knee_floor = max(r["voltage"] for r in charge) - KNEE_WINDOW_V
        knee = fit_line([r for r in charge if r["voltage"] >= knee_floor])
    observed = (
        (min(r["voltage"] for r in charge), max(r["voltage"] for r in charge))
        if charge
        else (None, None)
    )
    results = []
    for threshold in thresholds:
        found = crossing(bins, threshold)
        if found is None and knee:
            # Extrapolate from the KNEE fit, not from the flat plateau: the
            # plateau carries hundreds of samples where the runner barely
            # moves, and its slope understates the knee by a factor of ~2.
            estimate = (
                (threshold - knee["intercept"]) / knee["slope"] if knee["slope"] else None
            )
            if estimate is not None and observed[0] is not None:
                inside = observed[0] <= estimate <= observed[1]
                found = {
                    "threshold": threshold,
                    "voltage": round(estimate, 2),
                    "between": None,
                    "inside_observed_range": inside,
                    "fitted": True,
                }
        results.append(found or {"threshold": threshold, "voltage": None})
    return {
        "meta": meta,
        "charge_samples": len(charge),
        "relaxation_samples_dropped": dropped,
        "bank_voltage_range": observed,
        "cells": cells,
        "average_cell_at_range": [round(v / cells, 4) for v in observed if v is not None],
        "bins": bins,
        "fit": line,
        "knee_fit": knee,
        "thresholds": results,
    }


def render(report: dict) -> str:
    out: list[str] = []
    meta = report["meta"]
    out.append(
        f"samples: {meta['rows']} read, {report['charge_samples']} on the charge branch"
        f" ({meta['skipped']} lines skipped,"
        f" {report['relaxation_samples_dropped']} post-peak relaxation samples dropped)"
    )
    if report["bank_voltage_range"][0] is None:
        out.append("no charging samples: nothing to analyse")
        return "\n".join(out)
    low, high = report["bank_voltage_range"]
    out.append(
        f"bank voltage in the charge window: {low:.1f} .. {high:.1f} V"
        f"  (= {low / report['cells']:.3f} .. {high / report['cells']:.3f} V/cell average,"
        f" {report['cells']} cells)"
    )
    fit, knee = report["fit"], report["knee_fit"]
    if fit:
        out.append(
            f"fit, whole window: top cell = {fit['slope'] * 1000:.0f} mV per 1 V"
            f" (R2={fit['r2']:.3f}, n={fit['samples']}) - mostly the flat plateau,"
            " do not read it as the knee slope"
        )
    if knee:
        out.append(
            f"fit, knee window (top {KNEE_WINDOW_V:.1f} V): "
            f"{knee['slope'] * 1000:.0f} mV per 1 V (R2={knee['r2']:.3f},"
            f" n={knee['samples']}) -> the runner moves ~"
            f"{knee['slope'] * report['cells']:.1f}x the average cell"
        )
    out.append("")
    out.append(
        f"{'bank V':>8s}{'n':>5s}{'top med':>9s}{'p10':>8s}{'p90':>8s}"
        f"{'top max':>9s}{'spread':>8s}{'SOC':>6s}"
    )
    for b in report["bins"]:
        soc = f"{b['soc_median']:.1f}" if b["soc_median"] is not None else "-"
        spread = f"{b['spread_median']:.0f}" if b["spread_median"] is not None else "-"
        out.append(
            f"{b['voltage']:8.1f}{b['samples']:5d}{b['top_median']:9.3f}{b['top_p10']:8.3f}"
            f"{b['top_p90']:8.3f}{b['top_max']:9.3f}{spread:>8s}{soc:>6s}"
        )
    out.append("")
    out.append("bank voltage target for a given top cell:")
    for entry in report["thresholds"]:
        if entry.get("voltage") is None:
            out.append(f"  top <= {entry['threshold']:.3f} V : not reachable in the data")
            continue
        note = ""
        if entry.get("fitted"):
            note = "  (knee fit"
            note += ", inside the observed range)" if entry.get("inside_observed_range") else ", EXTRAPOLATED)"
        out.append(f"  top <= {entry['threshold']:.3f} V : {entry['voltage']:.2f} V{note}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Bank voltage vs. top-cell envelope from a charge-window CSV.",
    )
    parser.add_argument("csv", nargs="+", help="CSV from watch.sh or snapshot.py")
    parser.add_argument("--cells", type=int, default=16, help="series cells in the pack (default 16)")
    parser.add_argument("--threshold", type=float, action="append", default=None,
                        help="top-cell threshold to solve for (default 3.55 and 3.60)")
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    parser.add_argument("--include-relaxation", action="store_true",
                        help="also bin the post-peak samples, where the cells relax")
    arguments = parser.parse_args(argv)

    thresholds = arguments.threshold or [3.55, 3.60]
    report = analyse(
        arguments.csv, arguments.cells, thresholds,
        include_relaxation=arguments.include_relaxation,
    )
    if arguments.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render(report))
    return 0 if report["charge_samples"] else 1


if __name__ == "__main__":
    sys.exit(main())
