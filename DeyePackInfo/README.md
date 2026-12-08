# DeyePackInfo — console tools for the dbus-deye-battery fork

Read-only D-Bus utilities for a GX running the dbus-deye-battery driver.
They talk straight to the driver's dbus service, so they work on ANY Venus
firmware and any GUI engine (or none) — no gui-v2 dependency. Run them on
the GX; no root needed for most parts (D-Bus is world-readable).

The shell tools are POSIX sh / busybox-safe: no GNU-only flags, no bashisms.

## `pack-info.sh` — full per-pack snapshot

The bank summary and, for every pack the driver has ever seen, the full
field set: serial, status, fault, alarms, firmware, boot, cycle count,
cell extremes, MOS states, balance mask, heating film, allowable currents.
Offline packs are marked `silent`; slots never seen are skipped. Honours
`SERVICE_NAME` from `/data/deye-virtual-battery/config`.

```sh
sh DeyePackInfo/pack-info.sh
```

Notes on the data itself:
- D-Bus prints `[]` for invalid values and raises a traceback for paths
  that are not exported — the scripts treat both as "no data" and skip the
  slot, they never invent values.
- `HeatingFilmTemperature` publishes `None` when the BMS reports the -40.0
  "no sensor" sentinel: the driver never publishes a sentinel as a reading.
- Per-pack `Voltage/Current/Soc/Temperature` live under `/Battery/<n>/...`;
  the `/Diagnostics/Pack/<n>/...` family carries the diagnostics fields.
  Cell ID paths do not exist: the Deye extrema frames carry voltages but
  no cell identifiers.

## `snapshot.py` — the console monitor and full logger

One process, one D-Bus connection, one sample per interval. The printed table
is compact (bank V/A, SOC, cell extremes and spread, CVL, the BMS request
beside the published CCL, the knee-guard state and the high-cell alarm). The
CSV is FULL: every path in `build_mock_dbus_model()`, including per-pack
paths for the packs actually present, plus AC input columns with `--ac`. The
path list is pinned by `tests/test_snapshot_full.py`, so a newly published
model path cannot silently go unlogged. The publisher also registers ~29
fixed/dynamic paths of its own (CanTx, Safety, Instance, ...) that are NOT in
the model and therefore not logged; say so rather than claiming "every path
the driver publishes".

```sh
python3 DeyePackInfo/snapshot.py                      # compact table row
python3 DeyePackInfo/snapshot.py --csv                # one full CSV row
python3 DeyePackInfo/snapshot.py --header            # the full CSV header
python3 DeyePackInfo/snapshot.py --ac                # + AC input columns
python3 DeyePackInfo/snapshot.py -o /data/tmp/run.csv # full CSV + run.csv.meta
python3 DeyePackInfo/snapshot.py --compact -o old.csv # legacy 18 columns (22 with --ac)
python3 DeyePackInfo/snapshot.py --loop 1 --ac -o /run/media/sda/deye/run.csv
```

The `spread` column is the BANK aggregate (max minus min cell); the per-pack
figure the slow top actually reacts to is `Diagnostics_Deye_CellSpread` in the
full CSV. `bal1`/`bal2` carry the first two packs' balance masks; the full CSV
also has `Diagnostics_Pack_<n>_BalanceMask` for every detected pack.

A red `HighCellVoltage` has two sources sharing one D-Bus path: this driver's
own measured threshold and the Deye condition tables. The `hcv_src` and `cond`
columns name which fired — the difference between "balance the pack" and "the
BMS raised its own protection".

`-o PATH` writes a `<PATH>.meta` sidecar once: service, start time, detected
packs, active `TAPER_STEPS` / `BALANCE_SPREAD_STEPS` / `BALANCE_START_CELL_V`,
`/Mgmt/ProcessVersion`, the exact column list and the excluded paths. Read it
before interpreting a log written by a different build. Local-only identifiers
(`/Serial`, `/Battery/<n>/Serial`, `/CustomName`) are deliberately excluded.

An invalid D-Bus slot prints `-`: Venus exports "no value" as an empty
`dbus.Array`, which must never be stringified into a column. `--loop N` is the
gap between samples; `--count 0` (default) means "until stopped". Exit 2 with a
message when `-o` is not writable (an unplugged USB stick). Read-only.

There is no shell twin. The old `watch.sh` needed a fresh `dbus -y` Python
interpreter per path (~1.3 s each, ~16 s per sample) and could not keep up with
a 1 Hz log. `pack-info.sh`, `verify.sh` and `gx-info.sh` remain the
zero-dependency POSIX-sh tools for a broken Python environment.

### Parallel raw CAN capture (the real "never re-collect" insurance)

The full CSV is still only a projection of what the driver publishes. Undecoded
frames (`0x110` bytes 0-6, `0x35C`, `0x400` substates, `0x700/0x750` counters)
never reach D-Bus, and the balance-start register `0xD5` lives on the separate
InterCAN plane. Run a passive capture alongside a calibration week:

```sh
candump -tz can0 > "/run/media/sda/deye/can-$(date +%Y%m%d).log" &
echo $! > /run/media/sda/deye/can.pid
```

Stop it with `kill $(cat /run/media/sda/deye/can.pid)` and run `sync` before
pulling the stick; ~12 MB/day, FAT32. CAN taps are passive reads only — two
pins, never a straight-through cable (README DANGER section). A captured window
can be replayed later through `DeyeDecoder` + `evaluate_policy` to reconstruct
what the driver would have published at any past moment.

## `verify.sh` — acceptance check of a live install

One-shot verification of a running test build: it reads D-Bus and writes
exactly one snapshot file under `${TMPDIR:-/tmp}` (cycle-count history).
Exit code = the number of failed checks, so it can be chained from other
scripts. It follows `SERVICE_NAME` from `/data/deye-virtual-battery/config`;
the VE.Bus service is probed, or set `VEBUS_SERVICE` to pin it.

```sh
sh DeyePackInfo/verify.sh
```

Sections:

1. Service health — `svstat`, uptime > 5 min (no crash-looping), restart
   history, traceback/error scan of the driver log.
2. D-Bus acceptance — `/Connected`, packs online vs in bank; per online
   pack: serial, OperationMode (known-set check), FaultLevel, CycleCount,
   min <= max cell sanity, LFP band 2.5..3.65 V, all four MOS states, and
   the `/Battery/<n>` mirror (U/I/Soc/T). A cross-pack block compares
   pack 1 vs pack 2 and warns if Current, Soc AND Temperature all match
   (the cross-pack-copy regression signature; Voltage matching is
   expected — parallel packs share the terminal node).
3. Cross-checks — driver DC bus voltage vs the VE.Bus service reading
   (verbose dbus floats like `value = 52.98 V` are normalized), pack cell
   extremes inside the bank envelope.
4. Cycle-count progress — a snapshot in `${TMPDIR:-/tmp}` is compared
   between runs: a decrease fails the run, slow growth is informational.
5. Side-effect integrity — the GUI service is still up.

Final line: `VERIFY: <N> failed, <M> warnings` and, on zero failures,
`LIVE-SYSTEM VERDICT: GREEN`. The repository test suite (pytest) still
needs to run from a checkout — this script covers only the live system.

## `gx-info.sh` — device snapshot for development

One-shot read-only survey of the GX itself: platform + Venus version, GUI
engines (gui-v1/gui-v2, which is where), web frontends and ports, service
list with uptime, the battery driver's version/config/driver dbus state,
installed GUI plugins (their manifests), CAN state and capture files,
MQTT broker, recent driver log. Paste the output when filing issues or
asking for help with a device.
