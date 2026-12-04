#!/usr/bin/env python3
"""One D-Bus snapshot of the Deye battery service, read in a single process.

Why this exists: ``dbus -y`` starts a fresh Python interpreter for every path
(~1.3 s each on a MultiPlus-II GX), so a twelve-column ``watch.sh`` sample spans
~16 s and its columns can belong to different frames.  This reader opens the
bus once and reads every path in one go, so a sample costs well under a second
and a monitor loop can sample fast enough to see the ladder step.

Read-only.  ``watch.sh`` stays the zero-dependency view for a broken Python
environment; this is the fast path, not a replacement.

    python3 DeyePackInfo/snapshot.py                  # one table row
    python3 DeyePackInfo/snapshot.py --csv             # one CSV row, no header
    python3 DeyePackInfo/snapshot.py --header          # the CSV header
    python3 DeyePackInfo/snapshot.py -o run.csv        # append a CSV row
    python3 DeyePackInfo/snapshot.py --ac              # + AC input columns
    python3 DeyePackInfo/snapshot.py --json            # machine readable
    python3 DeyePackInfo/snapshot.py --path /Soc --path /Dc/0/Voltage

    python3 DeyePackInfo/snapshot.py --loop 5 -o /data/tmp/run.csv
                                       # monitor in this one process; Ctrl-C stops

The CSV columns are byte-identical to ``watch.sh``'s, so both tools write
interchangeable files.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

SERVICE_DEFAULT = "com.victronenergy.battery.deye_lv"
CONFIG_DEFAULT = "/data/deye-virtual-battery/config"
ITEM_INTERFACE = "com.victronenergy.BusItem"
VEBUS_PREFIX = "com.victronenergy.vebus"

# name -> (path, digits).  ``digits`` is used for display and for the CSV.
COLUMN_SPEC: dict[str, tuple[str, int | None]] = {
    "batt_v": ("/Dc/0/Voltage", 2),
    "batt_a": ("/Dc/0/Current", 1),
    "soc": ("/Soc", 1),
    "cell_min": ("/System/MinCellVoltage", 3),
    "cell_max": ("/System/MaxCellVoltage", 3),
    # Derived: (cell_max - cell_min) * 1000, no path of its own.
    "spread": ("", 0),
    "cvl": ("/Info/MaxChargeVoltage", 1),
    "ccl_raw": ("/Diagnostics/Deye/RawCcl", 1),
    "ccl_pub": ("/Info/MaxChargeCurrent", 1),
    "taper": ("/Diagnostics/ChargeTaper", 0),
    "cap": ("/Diagnostics/Deye/ChargeTaperCap", 1),
    "alarm": ("/Alarms/HighCellVoltage", 0),
    "bal1": ("/Diagnostics/Pack/1/BalanceMask", 0),
    "bal2": ("/Diagnostics/Pack/2/BalanceMask", 0),
    "ain": ("/Ac/ActiveIn/ActiveInput", 0),
    "vac": ("/Ac/ActiveIn/L1/V", 1),
    "fac": ("/Ac/ActiveIn/L1/F", 2),
    "iac": ("/Ac/ActiveIn/L1/I", 2),
    # Diagnostic strings: printed as they are.
    "hcv_src": ("/Diagnostics/Alarms/HighCellVoltageSource", None),
    "cond": ("/Diagnostics/Deye/ActiveConditions", None),
}

# The CSV order, identical to watch.sh: battery block, AC block (--ac only),
# then the two diagnostic strings.
CSV_ORDER = (
    "batt_v", "batt_a", "soc", "cell_min", "cell_max", "spread", "cvl",
    "ccl_raw", "ccl_pub", "taper", "cap", "alarm", "bal1", "bal2",
)
AC_ORDER = ("ain", "vac", "fac", "iac")
TEXT_ORDER = ("hcv_src", "cond")
BASE_HEADER = (
    "epoch,time," + ",".join(CSV_ORDER)
)

WIDTHS = {
    "time": 8, "batt_v": 7, "batt_a": 7, "soc": 5, "cell_min": 8,
    "cell_max": 8, "spread": 6, "cvl": 7, "ccl_raw": 7, "ccl_pub": 7,
    "taper": 5, "cap": 6, "alarm": 5, "bal1": 5, "bal2": 6,
    "ain": 5, "vac": 6, "fac": 5, "iac": 6,
}


def _plain(value):
    """Unwrap dbus-python values, treating an empty Array/Dict as "invalid".

    Venus exports an invalid D-Bus slot as an empty ``dbus.Array`` (a ``list``
    subclass), not as ``None``.  Stringifying that produces
    ``dbus.Array([], signature=...)`` — a value with commas in it, which both
    misreads as data and splits a CSV row.  Empty containers are invalid.
    """
    if value is None:
        return None
    if isinstance(value, (list, tuple, dict)):
        if not value:
            return None
        if isinstance(value, dict):
            return str(value)
        return ", ".join(str(item) for item in value)
    for base in (int, float, str):
        if isinstance(value, base):
            return base(value)
    return str(value)


class DbusReader:
    """Reads paths from one service through a single D-Bus connection."""

    def __init__(self, service: str, bus=None):
        import dbus  # imported late: the formatting paths need no dbus

        if bus is not None:
            self._bus = bus
        elif "DBUS_SESSION_BUS_ADDRESS" in os.environ:
            # A PC-side session bus, the same fallback velib's examples use.
            self._bus = dbus.SessionBus(private=True)
        else:
            self._bus = dbus.SystemBus(private=True)
        self._dbus = dbus
        self._service = service

    def get(self, path: str):
        """Read the path now.  No caching: ``--loop`` must see every change."""
        try:
            obj = self._bus.get_object(self._service, path)
            return _plain(self._dbus.Interface(obj, ITEM_INTERFACE).GetValue())
        except Exception:  # missing path, service gone, invalid value
            return None

    def find_service(self, prefix: str = VEBUS_PREFIX) -> str | None:
        """First bus name under a prefix, e.g. com.victronenergy.vebus.*"""
        try:
            names = sorted(str(name) for name in self._bus.list_names())
        except Exception:
            return None
        for name in names:
            if name.startswith(prefix + "."):
                return name
        return None


def read_config(path: str = CONFIG_DEFAULT) -> dict[str, str]:
    """SERVICE_NAME / VEBUS_SERVICE from the installer config (shell syntax)."""
    settings: dict[str, str] = {}
    try:
        text = Path(path).read_text(errors="replace")
    except OSError:
        return settings
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        settings[key.strip()] = value.strip().strip("'\"")
    return settings


def _as_float(value) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def fmt(value, digits: int | None = None) -> str:
    if value is None or value == "":
        return "-"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, str):
        # A published list ("a, b") would otherwise split a CSV field.
        return value.replace(",", ";")
    number = _as_float(value)
    if number is None:
        return str(value)
    if digits == 0:
        return str(int(round(number)))
    if digits is None:
        return str(value)
    return f"{number:.{digits}f}"


def collect(reader, with_ac: bool = False) -> dict[str, object]:
    """Read the default columns (plus AC when asked) and derive ``spread``."""
    values: dict[str, object] = {}
    for name, (path, _digits) in COLUMN_SPEC.items():
        if name == "spread":
            continue
        if name in AC_ORDER and not with_ac:
            continue
        values[name] = reader.get(path)
    low, high = _as_float(values.get("cell_min")), _as_float(values.get("cell_max"))
    values["spread"] = (
        int(round((high - low) * 1000)) if low is not None and high is not None else None
    )
    return values


def format_header(with_ac: bool = False) -> str:
    columns = list(CSV_ORDER) + (list(AC_ORDER) if with_ac else []) + list(TEXT_ORDER)
    return ",".join(["epoch", "time"] + columns)


def format_csv(values: dict, with_ac: bool = False, epoch: int | None = None,
               clock: str | None = None) -> str:
    cells = [
        str(int(time.time()) if epoch is None else epoch),
        time.strftime("%H:%M:%S") if clock is None else clock,
    ]
    order = list(CSV_ORDER) + (list(AC_ORDER) if with_ac else [])
    for name in order:
        cells.append(fmt(values.get(name), COLUMN_SPEC[name][1]))
    for name in TEXT_ORDER:
        cells.append(fmt(values.get(name), None))
    return ",".join(cells)


def format_row(values: dict, with_ac: bool = False) -> str:
    parts = [("time", time.strftime("%H:%M:%S"))]
    order = list(CSV_ORDER) + (list(AC_ORDER) if with_ac else [])
    parts += [(name, fmt(values.get(name), COLUMN_SPEC[name][1])) for name in order]
    return " ".join(f"{text:>{WIDTHS[name]}}" for name, text in parts)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="One D-Bus snapshot of the Deye battery service.",
    )
    parser.add_argument("--service", default=None,
                        help=f"D-Bus service (default: SERVICE_NAME from the config, else {SERVICE_DEFAULT})")
    parser.add_argument("--config", default=CONFIG_DEFAULT,
                        help="installer config to read SERVICE_NAME / VEBUS_SERVICE from")
    parser.add_argument("--csv", action="store_true", help="print one CSV row instead of the table")
    parser.add_argument("--header", action="store_true", help="print the CSV header and exit")
    parser.add_argument("-o", "--out", default=None, help="append the CSV row to this file")
    parser.add_argument("--ac", action="store_true", help="add the AC input columns")
    parser.add_argument("--json", action="store_true", help="print the values as JSON")
    parser.add_argument("--path", action="append", default=None,
                        help="read this path instead of the default set (repeatable)")
    parser.add_argument("--loop", type=float, metavar="SECONDS", default=None,
                        help="sample every SECONDS in this one process (Ctrl-C stops); "
                             "the row is emitted as it is read")
    parser.add_argument("--count", type=int, default=0, metavar="N",
                        help="with --loop: stop after N samples")
    return parser


def table_header(with_ac: bool = False) -> str:
    order = ["time"] + list(CSV_ORDER) + (list(AC_ORDER) if with_ac else [])
    return " ".join(f"{name:>{WIDTHS[name]}}" for name in order)


class Sampler:
    """One D-Bus connection reused for every sample of a run."""

    def __init__(self, arguments):
        self.arguments = arguments
        self.settings = read_config(arguments.config)
        self.service = (
            arguments.service
            or self.settings.get("SERVICE_NAME")
            or SERVICE_DEFAULT
        )
        self.reader = DbusReader(self.service)
        self.vebus_reader = None
        if arguments.ac:
            vebus_name = self.settings.get("VEBUS_SERVICE") or self.reader.find_service()
            if vebus_name and vebus_name != self.service:
                try:
                    self.vebus_reader = DbusReader(vebus_name)
                except Exception:  # AC columns stay empty rather than fail
                    self.vebus_reader = None

    def values(self):
        arguments = self.arguments
        if arguments.path:
            return {path: self.reader.get(path) for path in arguments.path}
        values = collect(self.reader)
        if arguments.ac:
            for name in AC_ORDER:
                values[name] = (
                    self.vebus_reader.get(COLUMN_SPEC[name][0])
                    if self.vebus_reader is not None
                    else None
                )
        return values


def emit(values: dict, arguments, service: str) -> None:
    """Print and/or append one sample, according to the flags."""
    if arguments.path:
        if arguments.json:
            print(json.dumps(values, ensure_ascii=False), flush=True)
            return
        for path, value in values.items():
            print(f"{path}={value if value is not None else '-'}", flush=True)
        return

    if arguments.json:
        payload = dict(values)
        payload["epoch"] = int(time.time())
        payload["service"] = service
        print(json.dumps(payload, ensure_ascii=False), flush=True)
        return

    if arguments.out:
        target = Path(arguments.out)
        if not target.exists() or target.stat().st_size == 0:
            target.write_text(format_header(with_ac=arguments.ac) + "\n", encoding="utf-8")
        with target.open("a", encoding="utf-8") as handle:
            handle.write(format_csv(values, with_ac=arguments.ac) + "\n")

    if arguments.csv:
        print(format_csv(values, with_ac=arguments.ac), flush=True)
        return

    print(format_row(values, with_ac=arguments.ac), flush=True)
    if values.get("alarm") in (1, 2):
        # A red alarm does not say whether the driver measured 3.65 V/cell or
        # the Deye raised its own bit; name the source next to it.
        print(f"         alarm source: {values.get('hcv_src') or '-'}", flush=True)
        conditions = values.get("cond")
        if conditions not in (None, "", "-"):
            print(f"         conditions:   {conditions}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)
    if arguments.count and arguments.loop is None:
        parser.error("--count needs --loop")
    if arguments.loop is not None and (
        not math.isfinite(arguments.loop) or arguments.loop <= 0
    ):
        parser.error("--loop needs a positive number of seconds")
    if arguments.count < 0:
        parser.error("--count must not be negative")
    if arguments.header:
        print(format_header(with_ac=arguments.ac))
        return 0

    try:
        sampler = Sampler(arguments)
    except Exception as error:  # no dbus-python, no bus, no permission
        print(f"cannot open D-Bus: {error}", file=sys.stderr)
        return 2

    if arguments.loop is None:
        try:
            emit(sampler.values(), arguments, sampler.service)
        except OSError as error:  # e.g. -o on a stick that is not mounted
            print(f"cannot write {arguments.out}: {error}", file=sys.stderr)
            return 2
        return 0

    # Continuous mode: one process for the whole run, so the interval is the
    # interval - no interpreter start per sample.
    interval = max(0.2, float(arguments.loop))
    if not arguments.csv and not arguments.json and not arguments.path:
        print(table_header(arguments.ac), flush=True)
    taken = 0
    try:
        while True:
            started = time.monotonic()
            try:
                emit(sampler.values(), arguments, sampler.service)
            except OSError as error:
                # A pulled stick must stop the monitor, not spin on errors.
                print(f"cannot write {arguments.out}: {error}", file=sys.stderr)
                return 2
            taken += 1
            if arguments.count and taken >= arguments.count:
                return 0
            remaining = interval - (time.monotonic() - started)
            if remaining > 0:
                time.sleep(remaining)
    except KeyboardInterrupt:  # Ctrl-C is the normal way to stop a monitor
        return 0


if __name__ == "__main__":
    sys.exit(main())
