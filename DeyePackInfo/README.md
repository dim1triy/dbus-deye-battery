# DeyePackInfo — console tools for the dbus-deye-battery fork

Read-only D-Bus utilities for a GX running the dbus-deye-battery driver.
They talk straight to the driver's dbus service, so they work on ANY Venus
firmware and any GUI engine (or none) — no gui-v2 dependency. Run them on
the GX; no root needed for most parts (D-Bus is world-readable).

All three are POSIX sh / busybox-safe: no GNU-only flags, no bashisms.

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
