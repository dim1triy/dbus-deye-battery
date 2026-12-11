# Protocol notes

Findings that did not fit in the README, and the questions still open.
Confidence is stated for each: *confirmed* means checked against the vendor's
own software or protocol document, *probable* means one consistent
observation, *unknown* means exactly that.

## Cross-validation against the vendor app

On 2026-08-30 the battery app recorded a historical entry timestamped
`21:13:46 +03:00` (18:13:46 UTC) while a passive CAN capture was running.
That yields frames whose meaning is labelled by the manufacturer's own
software rather than by our reading of a document. Those frames are locked
into `tests/test_vendor_app_reference.py` as regression vectors.

| App label | App value | Decoded field | Value | |
|---|---|---|---|---|
| Pre-charge MOS Status | Open | `mos.precharge_closed` | `False` | ✅ |
| Charge MOS Status | Open | `mos.charge_closed` | `False` | ✅ |
| Discharge MOS Status | Closed | `mos.discharge_closed` | `True` | ✅ |
| HT MOS Status | Open | `mos.heater_closed` | `False` | ✅ |
| Parallel Flag | 1 | `mos.parallel_complete` | `True` | ✅ |
| Protection Status Flag | No protection triggered | `pack.any_v33_condition_active` | `False` | ✅ |
| System Operating Status | Standby | `system.operation_mode` | `standstill` | ✅ |
| Max Battery Temperature | 24 °C | `cells.max_temperature_200` | `24.0` | ✅ |
| Min Battery Temperature | 23 °C | `cells.min_temperature_200` | `23.0` | ✅ |
| Discharge Current Limit | 230.0 A | `limits.max_discharge_current` | `230.0` | ✅ |
| Charge Current Limit | 0.0 A | `limits.max_charge_current` | `0.0` | ✅ |
| SOH(%) | 100.0 | `battery.soh` | `100.0` | ✅ |
| SOC | 95.6 | `battery.soc` / `diagnostics.soc_150` | `96` / `95.4` | ~ |
| Total Voltage | 53.2 V | `diagnostics.voltage_150` | `53.3` | ~ |

The two `~` rows are sampling differences, not decode errors: the app and the
CAN bus sample independently. `0x355` carries whole-percent SOC and the Deye
`0x150` frame carries 0.1 %; the driver publishes the `0x355` value on `/Soc`
because that is the frame Venus's protocol contract defines, and keeps the
finer one as a diagnostic.

## Resolved: `0x550` is energy, not charge

**Confirmed.** The accumulated counters in `0x550` are `uint32` in units of
0.001 kWh. This had been left open because the field could plausibly have been
amp-hours.

Two independent confirmations:

- the vendor protocol document states *"Accumulated charge capacity ... Unit:
  0.001Kwh Unsigned int32"*;
- the app reports the same counter in amp-hours. At the reference sample CAN
  read `6190`, and the app showed `Total Charge AH 120.90Ah`. This pack is
  16s, so nominal is 51.2 V, and 6.190 kWh ÷ 51.2 V = **120.90 Ah** — every
  digit the app displays.

The discharge pair does not line up as cleanly (565 Wh ÷ 51.2 V = 11.04 Ah
against a displayed 10.04 Ah). The most likely explanation is that the app
record and the CAN sample are from slightly different instants, since the
counters only ever increase. Worth revisiting if a simultaneous pair is ever
captured.

## Confirmed absent from CAN

The app displays these; the PCS CAN bus does not carry them. The driver
publishes Venus's invalid value rather than inventing one — notably
`/System/MaxVoltageCellId` and `/System/MinVoltageCellId` stay unset.

- maximum and minimum cell voltage **position**, and the temperature-sensor
  positions
- `Remaining Capacity` in Ah
- `AFE Temperature`, terminal B+/B-/P and connector temperatures
- `BMS LIFE Value`
- the full software and hardware version strings (`LVESS...`); CAN carries
  only the short marker described below

## Firmware marker in `0x500`, `0x363` and `0x35F`

**Confirmed.** The two-byte version word rendered as hex digits is the vendor's
own `F` designation. `F0 05` reads `F005`, and the image installed on the
reference pack is `LVESS1526701N01_F005`. Before the update the wire read
`F0 02`.

Published as `identity.pack_firmware_marker` (and
`victron_identity.firmware_marker` from `0x35F`), because `F005` is what the
vendor's tooling shows, whereas the raw little-endian integer for the same
bytes is `1520`.

The same word appears in three frames — `0x500` bytes 0-1, `0x363` bytes 0-1
and `0x35F` bytes 2-3 — so any one of them identifies the running firmware
from a capture alone.

The rest of the image name (`LVESS15…N01`) is not on the CAN bus. Read as a
build date, `25814` → 2025-08-14 and `26701` → 2026-07-01 would fit the two
observed names, but that is a guess from two samples and nothing depends on
it.

## `DY` is Deye

**Confirmed.** The vendor protocol defines `0x35E` bytes 0-1 as the
manufacturer name, spelled out in the document as *DEYE*, in ASCII. `DY` is
that abbreviation.

The same two characters appear at the end of `0x35F` (bytes 6-7), which had
been recorded as an undocumented suffix. `0x35F` turns out to be the same
identity data rearranged:

```
0x35E   44 59 | 30 30 31 | 1C    | FC 08     "DY"  "001"  cell 0x1C  2300
0x35F   00 1C | F0 05    | FC 08 | 44 59     cell 0x1C  F005  2300  "DY"
```

## Per-pack frames in a parallel bank

**Confirmed** on a two-pack SE-F5 Pro-C bank
([#6](https://github.com/vladyspavlov/dbus-deye-battery/issues/6)). The V3.3
document numbers `0x110`, `0x150`, `0x200`, `0x250`, `0x400`, `0x500`, `0x550`,
`0x600`, `0x650`, `0x700` and `0x750` as `base + (BmsAddr − 1)`; the second
pack appears at `0x111`, `0x151`, … at the same rate as the first. The
`0x35x`/`0x36x`/`0x371` frames are the master's summary of the whole bank:

| | Pack 1 | Pack 2 | Bank |
|---|---|---|---|
| Charge MOS (`0x11n` byte 7) | open (`0x21`) | closed (`0x31`) | `0x364`: 2 connected, 1 blocking charge |
| Allowable charge (`0x25n`) | 18 A | 45 A | `0x351`/`0x371`: 45 A |
| Allowable discharge (`0x25n`) | 100 A | 100 A | `0x351`: 200 A |
| SOC (`0x15n`) | 97.6 % | 90.5 % | `0x355`: 94 % |
| Nominal capacity | — | — | `0x35E`: 200 Ah (2 × 100 Ah) |

The bank discharge limit is the sum of the packs', and the bank charge limit
is the sum over the packs whose charge MOS is closed — pack 1's 18 A is left
out while its MOS is open. `0x361` carries the bank-wide cell extremes, which
matched pack 2's `0x201` in that capture.

**Not yet seen:** a bank with both charge MOS closed (to confirm `0x351` is
then the full sum), a fault on a non-master pack (to confirm `0x359`
summarises it), and a pack dropping off the parallel link.

## Firmware that clears bit 10 of the CAN id

**High confidence**, from two captures of one bank, read against the same model
with other firmware ([#6](https://github.com/vladyspavlov/dbus-deye-battery/issues/6))
and the V3.3 document
([#7](https://github.com/vladyspavlov/dbus-deye-battery/issues/7)). A two-pack
SE-F5 Pro-C bank whose master reports software word `0x02E0` in `0x363` sends
every per-pack frame of `0x400` and above with bit 10 of the id cleared. Each
frame is otherwise exactly the V3.3 one, at the V3.3 rate:

| Documented | Arrives as | Lands on | Interval per pack |
|---|---|---|---|
| `0x400` system state | `0x000` | nothing | about 1 s |
| `0x500` software version | `0x100` | nothing | about 2 s |
| `0x550` energy counters | `0x150` | the pack's own `0x150` summary | 5.35 s |
| `0x600` serial, first half | `0x200` | the pack's own `0x200` cell extremes | about 2 s |
| `0x650` serial, second half | `0x250` | the pack's own `0x250` | about 2 s |
| `0x700` fault counters | `0x300` | `0x305`/`0x307` from pack 6 up | 5.35 s |
| `0x750` fault counters | `0x350` | the bank's `0x351` and up, from pack 2 | 5.35 s |

The evidence: the bank sends no id of `0x400` or above at all; its `0x000`,
`0x100`, `0x300` and `0x350` carry the payload layouts of `0x400`, `0x500`
(`0xAA` marker and "V1.0E"), `0x700` and `0x750`; `0x200` and `0x250` carry
eight ASCII characters every two seconds, the serial halves; the surplus
`0x150` frames read as two growing 32-bit Wh counters; and the cycle count in
`0x000` agrees with those counters (about 4.2 kWh per cycle on both packs).
The #6 bank, whose master reports `0x01E0`, sends the documented ids, with
`0x700`, `0x750` and `0x751` on the same 5.35 s clock and an all-zero `0x751`.

So the all-zero `0x351` this bank sends every 5.35 s with both packs linked is
pack 2's `0x751`: its charge and discharge over-current and over-temperature
counts, all still zero. With one pack it lands on the unused `0x350` and
nothing shows. Taken as limits, it published DCL 0 A for about a second at a
time and held CVL at the blocked-charge value while charging. Pack summaries
were also hit: the energy counters' high words read as a pack current of a few
tenths of an amp and an SOH of 0.2 %, while the serial text and the other
counter words are out of every range and were refused.

Since 0.8.1 any `0x351` whose own charge voltage or low voltage limit is out
of range is refused as a whole, which also covers a `0x751` whose counters are
no longer zero. Since 0.8.2 the driver recognises the shifted layout and reads
the frames under their documented ids, see "Shifted ids" in the README. It
remaps nothing until two frames have proven the shift, and nothing at all on a
bank that sends any documented id of `0x400` or above. Pack 2's `0x751` cannot
be recovered, and a bank of six or more packs on this firmware would put
`0x755` on the bank's `0x355` and `0x705` on the PCS's own `0x305`, which no
driver can undo.

On a healthy bank the PCS's own frames are constant: `0x305` carries eight
zero bytes and `0x307` reads `12345678` + ASCII `VIC`. A 15.5 h per-pack
capture saw no other id outside the documented sets, so the frames decode to
nothing and confuse nothing — the collision hazard above is the only reason
they are worth remembering.

## Open: cell manufacturer code `0x1C`

**Unknown.** `0x35E` byte 5 reads `0x1C` (28) on every frame captured — 337
identical `0x35E` payloads, with no variation. The low byte of `0x35F` carries
the same value, so it is a real identity field rather than padding, and the
byte assignment is right.

It cannot be resolved from the documentation available: the V3.3 protocol
lists only `1 = GOTION`, `2 = CATL`, `3 = EVE`. 28 is not in that list, and no
other cell-vendor name appears anywhere in the document. Either the list has
grown since V3.3 or this firmware encodes it differently.

Settling it needs a newer protocol revision, or the vendor confirming which
cells an SE-F12-C contains. Until then it stays a numeric diagnostic.

## Partially resolved: `0x400` system status enumeration

The mode<->substate mapping is now observation-backed. `system.substate_raw`
stays published as an opaque number and is never used as a control input.

A 34-hour preserved capture (2026-11-28 .. 2026-11-30, pack 1, analysed
with `tools/analyze-0x400.py`) correlated the substate with the decoded mode.
The counts below are that file's totals (per-mode frame counts in the table
sum to 133,493); the master capture is not in the repository, so they cannot
be recomputed from a checkout:

| mode (decoded) | dominant substate | other substates seen under that mode |
|---|---|---|
| standstill | **3** (61938 of 64538 frames) | 1, 2, 7, 8, 9, 15 (each <= 1500) |
| discharge | **9** (37810 of 40410) | 1, 2, 3, 7, 8 (each <= 1500) |
| charge | **15** (28450 of 28545) | 1, 3, 13, 14 (each <= 31) |

The transitional substates climb towards the steady-state value of the mode
they appear under (1→2→3, 7→8→9, 13→14→15) and the three audiences sit six
apart (1/7/13 start a standstill, discharge and charge band respectively) —
a structure, not a formal specification, so the mapping above is recorded as
capture-backed, not contractual.

A curated excerpt of these captures — every pair above, a balancing episode
(cells 2/6/10) and the stable cycle counter — ships as
`tests/data/deye-se-f5p-0x400-modes.log` and is asserted by
`tests/test_analyze_0x400.py`. The excerpt pins every mode/substate pair in
the table, so the mapping can be re-derived from the repository alone; the
counts above come from the unshipped master capture and cannot be.

A second capture (2026-11-30 .. 2026-12-01, 15.5 h, unfiltered, both packs,
`tools/analyze-perpack.py`) extends the table to pack 2: the same dominants
hold for it — charge/15, discharge/9, standstill/3 — so the band structure
is now verified on both packs of the bank. The source bank of both captures
reports software word `0x03E0` in `0x363` (firmware marker `E003`, boot
`V1.0E` on both packs) — a word not seen in the earlier shifted-id captures
(`0x02E0`/`0x01E0`), so the observations above are from that firmware.
Two additions from the same capture:

- **Substate 18 is real wire traffic.** Pack 2 emitted
  `standstill/substate-18` (0x12 on the wire) for 776 frames — the same
  value as the old loose observation, which now has a live sibling. The
  episodes ran at 1 s cadence, mode byte was standstill throughout, the
  balance mask was zero in every such frame, pack 1 never showed the
  value, and all of it fell in the first ~20 minutes of the 15.5 h
  capture — a transient state, not a steady one. It remains outside the
  six-per-band structure and is recorded, not mapped.
- **The balance mask byte order is narrowed to little-endian.** Pack 2's
  balancing masks (union 0x4403, cells 1/2/11/15) are not palindromic, unlike
  pack 1's 0x2222, so a little-endian and a big-endian reading of
  `cells.balance_mask` differ for this pack. That bounds the order to "LE
  unless BE"; proving which one is right still needs an external ground
  truth (which cells the app actually shows shunting). The tests and the
  decoder follow the little-endian reading.

A curated excerpt of the per-pack capture — family pairs, the substate-18
episode, both packs' balance masks, the constant PCS frames — ships as
`tests/data/deye-se-f5p2-perpack-pairs.log` (serial halves 0x600/0x650
deliberately excluded: local-only identifiers) and is asserted by
`tests/test_analyze_perpack.py`.

Still unknown: what the app's "System Status / Sub-status" numbers read for
each wire value. The single earlier sample (`0x12` on the wire, app showed
System Status 2 / Sub-status 3 / Standby) does not fit the 6-per-band
structure above, so it is kept as a loose observation.

## Charge current taper near the cell knee (knee guard)

**Implemented, evidence-backed.** `system.substate_raw`-style honesty: the
guard only ever LOWERS what the battery requested. When the highest cell
approaches the LFP knee, the published CCL ceiling is clamped by a ladder
(default `3.55/3.60/3.63 V -> 2/0.75/0.35 A/pack`, multiplied by the count of
packs with fresh `mos.charge_closed=True` — `4/1.5/0.7 A` on two charging
packs — a `PolicyConfig` field, overridable with `TAPER_STEPS=pack:...` or
`bank:...` in the service config; bare values without unit prefix are refused);
below the first rung the BMS request passes untouched,
and the hard 3.65 V stop + alarm keep their semantics. The ladder has no
0 A rung on purpose: a taper-induced zero would block charge without the
stop, the alarm or the blocked-charge CVL, so zeroing stays the stop's job.

Why it exists: a 200 mV intra-pack spread lets the runner cell cross the
3.65 V protection threshold during the low-current tail of a charge aimed
at the fork's own 57.2 V provisional ceiling - the site had removed its
manual 55.6 V DVCC limit, and the vendor's 58.4 V ceiling was never
reached (observed live: pack 2's top cell read 3.651 V at 22:42:49 UTC on
2026-11-30 while the BMS's own condition tables stayed zero). A 2-minute
window around the crossing ships as
`tests/data/policy/deye-se-f5p2-crossing-window.log`, thinned to one frame
per id every 2 s, and is replayed by
`tests/test_charge_taper.py`: at 3.559 V across 2 charging packs both the
  ladder (2 A/pack * 2 = 4 A) and the 126 mV slow top (2 A/pack * 2 = 4 A)
  publish 4 A, at 3.649 V it holds 0.7 A, at 3.651 V the existing stop and
  alarm win, and once pack 2 isolates the slow top scales to the single
  remaining pack.

A balance-aware slow top sits beside the ladder: above a configurable
`balance_start_cell_v` gate (default 3.45 V/cell) a wide intra-pack spread
clamps the published CCL ceiling further (default `100 mV -> 2 A/pack`,
`150 mV -> 1.5 A/pack`, `BALANCE_SPREAD_STEPS=pack:...` or `bank:...`, scaled
by fresh charging packs — skipping isolated and stale/disconnected packs).
This sets an upper bank current ceiling only (it does not force per-pack
current sharing or override DVCC voltage limits); on one 2-pack SE-F5 Pro-C
capture balancer masks dropped off below ~1.0–1.5 A/pack, so scaling by active
packs avoids throttling multi-pack banks below that region without over-driving
a single remaining pack once its siblings isolate. It exists because the ladder alone cannot help an
imbalanced bank: the preserved crossing window carries a 126 mV intra-pack
spread, wide enough that the runner cell reaches the 3.65 V stop while the
bank is still well below its ceiling - no non-zero cap can hold it there.
Slowing the top does not move the peak much; it buys the passive balancer
time, which is the only thing that shrinks the spread.

**The gate is a fork-side heuristic, not a BMS-reported threshold.** The PCS
CAN frames carry the balance MASK (which cells shunt, `cells.balance_mask`
from `0x400`), never the voltage at which balancing starts; 3.45 V/cell is a
conservative commissioning value inherited from the 55.2 V blocked-charge
CVL. Confidence: the mask is *confirmed*; the start voltage for a given pack
is *unknown* on the PCS bus. The vendor's `InterCAN parameters address table`
documents `0xD5` "Balance start voltage" (example 3400 mV) and `0xD6`
"balance start difference" (25 mV) on a separate 250 kbit/s 29-bit internal
bus this driver does not read; the shipped
`tests/data/deye-se-f5p2-perpack-pairs.log` excerpt contains balancing masks
with cell maxima of 3.310-3.311 V, well below the gate. The default stays at
3.45 deliberately - lowering it engages the slow top earlier and can strand
a short charge window at 85-90 % SOC - and is overridable with
`BALANCE_START_CELL_V` so a site can calibrate it against
`/Diagnostics/Deye/CellSpread`. A gate at or above the 3.65 V stop is
refused at startup.

The ladder is stateless - recomputed from the current cell maximum every
frame - so a charge window truncated by a blackout simply resumes at the
cap the cell voltages demand.

The guard reads cell extremes per pack and ignores a pack whose charge MOS
is open (the bank has finished it, so it draws no current). Every other pack
counts: a pack with an unknown MOS state counts as charging, a pack whose
own extrema frame is missing is covered by the bank frame, and a pack the
master counts in `0x364` but this driver has never seen is covered the same
way. The bank frame stands alone only when no per-pack structure exists. The
3.65 V stop and `HighCellVoltage` alarm stay BANK-WIDE regardless - the
taper's narrower view is a throttle, never a weakening of protection.

## Open: the fifth MOS

**Unknown.** The app shows a `Current Limit MOS Status` alongside pre-charge,
charge, discharge and heating. `0x110` byte 7 bits 1-3 are unassigned by the
protocol document and are the obvious candidates, but that MOS has read `Open`
in every sample captured, so the bit cannot be identified. The bits are kept
as `mos.reserved_flags`.

A capture taken while the pack is actively current-limiting would settle it.
