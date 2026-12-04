# DeyePackInfo — console tools for the dbus-deye-battery fork

Read-only D-Bus utilities for a GX running the dbus-deye-battery driver.
They talk straight to the driver's dbus service, so they work on ANY Venus
firmware and any GUI engine (or none) — no gui-v2 dependency. Run them on
the GX; no root needed for most parts (D-Bus is world-readable).

All four are POSIX sh / busybox-safe: no GNU-only flags, no bashisms.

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

## `watch.sh` — live battery and charge-current monitor

One line per sample: bank voltage and current, SOC, cell extremes and their
spread in mV, the CVL the driver publishes, the BMS request beside the
published CCL, the knee-guard state and its cap, the high-cell alarm — and
with `--ac` the input state, voltage, frequency and current (that is what
explains a grid dropout). The `spread` column is the bank aggregate
(max cell minus min cell); the per-pack figure the slow top reacts to is
`/Diagnostics/Deye/CellSpread`. The `bal1`/`bal2` columns carry the packs'
balance masks — a non-zero mask at standstill is the observable answer to
"does the balancer work without charge current".

A red `HighCellVoltage` has two possible sources that share one D-Bus path:
this driver's own measured threshold and the Deye condition tables. While the
alarm is up, `watch.sh` prints a second line naming the source
(`alarm source: deye:cell_over_voltage | policy_threshold`) together with the
pack's active conditions, and the CSV carries them as the `hcv_src` and `cond`
columns — that is the difference between "balance the pack" and "the BMS
raised its own protection".

```sh
sh DeyePackInfo/watch.sh                      # every 5 s
sh DeyePackInfo/watch.sh -n 2 --ac            # faster, with the AC input columns
sh DeyePackInfo/watch.sh -o /data/tmp/run.log # also append CSV rows
sh DeyePackInfo/watch.sh -c 30                # stop after 30 samples
```

Every sample costs 14 `dbus -y` calls (18 with `--ac`), and each call spawns a
Python process on the GX, so 5 s is the comfortable default; below ~2 s the
columns are older than the interval. The CSV keeps the raw values
(`epoch,time,batt_v,batt_a,...`) for later analysis; the table only rounds
them for reading. Read-only.

## `snapshot.py` — the same row, read in one process

`watch.sh` spawns a fresh Python interpreter for every `dbus -y` call, which is
why one sample spans ~16 s and its columns can belong to different frames.
`snapshot.py` opens the bus once and reads every path in that single process:
one sample costs an interpreter start plus a dozen millisecond round-trips,
i.e. roughly a second instead of sixteen, and the columns describe one moment.

```sh
python3 DeyePackInfo/snapshot.py            # one table row (same columns as watch.sh)
python3 DeyePackInfo/snapshot.py --csv      # one CSV row
python3 DeyePackInfo/snapshot.py --header   # the CSV header
python3 DeyePackInfo/snapshot.py --ac       # + the AC input columns
python3 DeyePackInfo/snapshot.py --loop 1 --count 10   # steady 1 Hz, ten samples
```

`--loop N` is the gap between samples, so the columns of a row always belong to
one moment; `--count 0` (the default) means "until stopped". The CSV header and
order match `watch.sh`, so one file can mix both writers. `-o PATH` appends to a
file and exits 2 with a message when the path is not writable (an unplugged USB
stick), instead of the traceback loop a shell wrapper would produce. An invalid
D-Bus slot prints `-`: Venus exports "no value" as an empty `dbus.Array`, which
must never be stringified into a column. Keep `watch.sh` for the
zero-dependency view when Python on the GX is what broke.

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

## `update-check.sh` — will the driver survive a Venus update?

A Venus update swaps the whole rootfs but keeps `/data`, so the driver
survives by construction — what can break is the autostart block, the
`/service` symlink, and the CAN interface name. This script checks exactly
those, then the D-Bus state they should produce.

```sh
sh DeyePackInfo/update-check.sh
```

Sections: autostart prerequisites (the `/data/rc.local` block and its
executable bit, the `/service` symlink and where it points, the config,
rollback copies), the service and its uptime, D-Bus (`/Connected`, version,
packs online, pack-1 firmware marker), the CAN interface (present, up, and at
the Deye bitrate), the driver log and the last CAN TX handoff result, and
free space on `/data`. Exit code = number of failed checks; warnings never
fail the run. Read-only, and `SERVICE_NAME`/`CAN_INTERFACE` are taken from
the installer config.

### If a check fails

The exit code is the number of failed checks. Fix them in the order the
sections run — autostart, then service, then CAN, then data: a service that
cannot start makes every later check meaningless. Warnings never fail the
run. A Venus update reboots the GX, and VE.Bus keeps its last BMS limits for
300 s, so a failed autostart has to be noticed inside that window.

| result | what it means | what to do |
|---|---|---|
| `driver tree missing` | `/data` was wiped, or the driver was never installed | reinstall from a tarball: copy it to `/data/tmp`, unpack, `sh install/install.sh` |
| `rc.local missing` / `no active driver block` | autostart will not run after the next boot | put the block from `install/rc.local` **before** the final `exit 0` (recipe below) |
| `rc.local is not executable` | the boot loader skips it | `chmod 755 /data/rc.local` |
| `driver block … after an 'exit'` | the block exists but sits after `exit 0`, so it never runs | move it above the `exit` |
| `/service/… missing` | `/service` is tmpfs: the link is re-made by `rc.local` at boot | `ln -s /data/deye-virtual-battery/service /service/deye-virtual-battery` |
| `/service/… is a dangling symlink` | the target is gone (wrong tree, failed install) | reinstall, or point the link at `$DRIVER/service` |
| `/service/… is a real directory` | a manual install left a directory behind; `rc.local` only starts a symlink | remove it, then create the symlink |
| `/service/… points to …` | the link points somewhere else | `ln -sfn /data/deye-virtual-battery/service /service/deye-virtual-battery` |
| `no …/config` | defaults are in use (`SERVICE_NAME`, `CAN_INTERFACE`) | `cp install/config.example /data/deye-virtual-battery/config` and edit |
| `no .backup-src-*` | nothing to roll back to | before the next install: `cp -a /data/deye-virtual-battery/src /data/deye-virtual-battery/.backup-src-manual-$(date -u +%Y%m%dT%H%M%SZ)` (the `\`-prefixed name is what this check and the rollback recipe look for) |
| `service is down` | runit is not supervising it, or it crash-loops | `tail -n 20` the log; `svc -u`; roll back if the log shows a traceback |
| `young uptime` | restarted recently — normal right after an install or reboot | rerun later; the same warning on every run means a crash loop |
| `cannot confirm the service in 'dbus -y' listing` | the CLI list form is not available on this build | ignore it when `/Connected` passes |
| `/Connected not published` | the service is running but answers nothing on D-Bus | `svc -t`, then read the log |
| `/Connected = 0` | no fresh CAN frames: cable, interface or bitrate | see the CAN recipe below |
| `packsOnline outside 1..packsInBank` | a stale bank aggregate, or a pack offline mid-restart | `svc -t`; if it persists check each `/Diagnostics/Pack/<n>/Online` |
| `pack counts not published yet` | still starting up (the driver qualifies for 10 s) | wait a few seconds and rerun |
| `can0 not found` | a v3.70+ update re-numbers CAN buses | `detect-can-interface.sh`, set `CAN_INTERFACE` in the config, `svc -t` |
| `can0 exists but is down` | link down, usually without its bitrate | bring it up at 500000 (CAN recipe below) |
| `bitrate N - the Deye bus runs at 500000` | the interface is up on the wrong bitrate (a VE.Can profile reset can do this) | re-set the bitrate, then restart the service |
| `'ip' not available` | the check could not run | ignore, or install/confirm `ip` |
| `driver log not found` / `not readable` | run as a user that cannot read `/data/log` | run as root; check the service writes its log |
| `error-ish lines` | any traceback/error in the log | read them before rolling back; a repeating traceback is a rollback |
| `CAN TX: enabled but the handoff has not run since boot` (INFO) | the marker exists, the boot handoff ran before VE.Bus was up, so the stock driver keeps sending the keepalive — safe | nothing, or run `service/handoff-can-owner` if you want this driver to own TX (recipe below) |
| `CAN TX is armed but can-bus-bms still owns the bus` | the transmitter is armed at runtime, the stock driver still holds the bus | run `service/handoff-can-owner` (recipe below) |
| `CAN TX is armed but the driver does not own the bus` | armed, but ownership was never granted (or was lost) | run `service/handoff-can-owner`; if it refuses, see below |
| `handoff failed at boot and the driver still does not own the bus` | the boot handoff did not take ownership and the live state agrees | run `service/handoff-can-owner` |
| `last boot handoff failed, but the driver owns the bus now` | the log line is history: ownership is live and correct | nothing — rerun after the next reboot if it changes |
| `CAN TX is armed but no boot-handoff log exists` | the marker exists, the handoff never ran | run `service/handoff-can-owner` |
| `/data has only … KB free` | no room for rollback copies and logs | delete old `.backup-src-*` / `.backup-service-*` |
| `unknown argument` (exit 2) | a typo in the flags | run without arguments, or `-h` |

**The driver did not come back after an update**

```sh
# 1. autostart block - the one thing a rootfs update can silently lose.
grep -n deye-virtual-battery /data/rc.local
# Nothing?  Take the block from install/rc.local in the tarball you installed
# from and insert it BEFORE the final "exit 0" - appending with ">>" to a file
# that already ends in "exit 0" writes a block that never runs.  Then:
chmod 755 /data/rc.local

# 2. the /service link (tmpfs, lost on reboot)
ls -l /service/deye-virtual-battery || \
    ln -s /data/deye-virtual-battery/service /service/deye-virtual-battery

# 3. start it and wait for qualification before checking
svc -u /service/deye-virtual-battery
sleep 10
sh DeyePackInfo/update-check.sh
```

Do not run `sh /data/rc.local` to "fix" it: that re-runs whatever else the
file does. It runs on the next boot anyway, once the block is in place.

**Service is up but has no data**

```sh
tail -n 20 /data/log/deye-virtual-battery/current
svc -t /service/deye-virtual-battery
```

If `/Connected` stays 0, the frames are not arriving: check the CAN recipe.

**CAN interface renamed, down, or on the wrong bitrate**

```sh
sh /data/deye-virtual-battery/detect-can-interface.sh --quiet   # best guess, read-only
IFACE=$(sed -n 's/^CAN_INTERFACE=//p' /data/deye-virtual-battery/config)
ip -details link show "$IFACE"
```

If the bus moved, put `CAN_INTERFACE=canX` into
`/data/deye-virtual-battery/config` and restart the service. If the
interface exists but is down or on another bitrate, bring it up at the Deye
bitrate (500000 - a VE.Can setting is 250000):

```sh
ip link set "$IFACE" type can bitrate 500000
ip link set "$IFACE" up
```

**CAN TX ownership was not taken**

The live state is on D-Bus (`/Diagnostics/CanTx/Armed`, `Owner`,
`StockDriverRunning`, `PairsSent`); the boot-handoff log is history without
timestamps, so the script only treats a failure there as news when `Owner`
is 0. `handoff-can-owner` runs only from `/data/rc.local` at boot:
restarting the driver does not re-run it (the driver only polls the
`can-tx-enabled` marker). Once the VE.Bus service is on D-Bus:

```sh
dbus -y | grep vebus
/data/deye-virtual-battery/service/handoff-can-owner
```

If it still refuses, the driver was not ready (not selected as the BMS, or
not TX-capable yet): restart the service, wait for `/Connected = 1`, then run
the handoff again.

**Rolling back**

```sh
ls -d /data/deye-virtual-battery/.backup-src-* \
      /data/deye-virtual-battery/.backup-service-*
rm -rf /data/deye-virtual-battery/src
cp -a /data/deye-virtual-battery/.backup-src-<stamp> /data/deye-virtual-battery/src
# install.sh also backs up the service scripts and the config:
B=/data/deye-virtual-battery/.backup-service-<stamp>
for f in run handoff-can-owner rollback-can-owner log/run; do
    [ -f "$B/$f" ] && cp -p "$B/$f" "/data/deye-virtual-battery/service/$f"
done
[ -f "$B/config" ] && cp -p "$B/config" /data/deye-virtual-battery/config
svc -t /service/deye-virtual-battery
```

`install.sh` never deletes these copies, so they accumulate: remove the old
ones once a build has proven itself.

## `gx-info.sh` — device snapshot for development

One-shot read-only survey of the GX itself: platform + Venus version, GUI
engines (gui-v1/gui-v2, which is where), web frontends and ports, service
list with uptime, the battery driver's version/config/driver dbus state,
installed GUI plugins (their manifests), CAN state and capture files,
MQTT broker, recent driver log. Paste the output when filing issues or
asking for help with a device.
