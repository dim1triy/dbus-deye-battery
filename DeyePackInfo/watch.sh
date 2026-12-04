#!/bin/sh
# watch.sh - live battery and charge-current monitor for dbus-deye-battery.
# Read-only. Run it on the GX (Ctrl-C stops it).
#
# HOW TO USE
#   1. Copy it to the GX and run it from the directory that has DeyePackInfo/:
#        sh DeyePackInfo/watch.sh
#      Nothing to configure: it reads SERVICE_NAME from the installer config
#      and finds the VE.Bus service itself.
#   2. Pick the view you need:
#        sh DeyePackInfo/watch.sh                 every 5 s, one line per sample
#        sh DeyePackInfo/watch.sh -n 2 --ac       every 2 s + AC input columns
#        sh DeyePackInfo/watch.sh -c 60           stop after 60 samples
#   3. Save the session for later analysis (CSV with raw values):
#        sh DeyePackInfo/watch.sh -n 2 --ac -o /data/tmp/taper.log
#      The file gets a header once and one row per sample; copy it off the GX
#      with scp and compare it with VRM.
#
# WHAT THE COLUMNS MEAN
#   batt_v / batt_a   bank voltage, current (positive = charging)
#   soc, cell_min/max SoC, cell extremes of the bank
#   spread            cell_max - cell_min in mV, bank aggregate - the widest
#                     gap visible from the service.  On a two-pack bank it
#                     mixes packs; the per-pack figure the slow top reacts to
#                     is /Diagnostics/Deye/CellSpread
#   cvl               /Info/MaxChargeVoltage the driver publishes to DVCC
#   ccl_raw           /Diagnostics/Deye/RawCcl - what the BMS asked for
#   ccl_pub           /Info/MaxChargeCurrent - what the driver publishes
#                     (after the knee guard; never above ccl_raw)
#   taper, cap        1 while the guard clamps, and the limit it applied
#   alarm             /Alarms/HighCellVoltage (2 = charge stop)
#   --ac: ain         0/1 = AC input in use, 240 = input disconnected
#         vac/fac/iac input voltage, frequency and current
#   bal1/bal2         balance masks of pack 1 and 2.  A non-zero mask at
#                     standstill answers "does the balancer work without
#                     charge current"; 0 or - = no pack / no balancing
#
# One sample is 14 dbus -y calls (18 with --ac) and each one spawns a Python
# process on the GX, so 5 s is the comfortable default; below ~2 s the columns
# are older than the interval.
set -u

SERVICE=com.victronenergy.battery.deye_lv
VEBUS=
DATA=${DATA:-/data}
interval=5
samples=0
out=""
with_ac=0

usage() {
    echo "usage: sh $0 [-n seconds] [-c samples] [-o csv-file] [--ac]" >&2
}

while [ $# -gt 0 ]; do
    case $1 in
        -n) interval=${2:?}; shift 2 ;;
        -c) samples=${2:?}; shift 2 ;;
        -o) out=${2:?}; shift 2 ;;
        --ac) with_ac=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown argument: $1" >&2; usage; exit 2 ;;
    esac
done

case $interval in
    ""|*[!0-9]*) echo "interval must be a whole number of seconds" >&2; exit 2 ;;
esac
case $samples in
    ""|*[!0-9]*) echo "sample count must be a whole number" >&2; exit 2 ;;
esac
[ "$interval" -ge 1 ] || { echo "interval must be >= 1" >&2; exit 2; }

if [ -f "$DATA/deye-virtual-battery/config" ]; then
    . "$DATA/deye-virtual-battery/config"
fi
SERVICE=${SERVICE_NAME:-$SERVICE}
VEBUS=${VEBUS_SERVICE:-}
if [ -z "$VEBUS" ] && command -v dbus >/dev/null 2>&1; then
    VEBUS=$(dbus -y 2>/dev/null | grep -o 'com\.victronenergy\.vebus\.[A-Za-z0-9_]*' | grep -m1 .)
fi

# Round a numeric value for the table; "-" and anything non-numeric pass
# through untouched.  The CSV keeps the raw value for later analysis.
num() {
    case ${1:-} in
        ""|-) printf -- "-" ;;
        *[!0-9.+-]*) printf '%s' "$1" ;;
        # BusyBox awk (Venus OS) does not implement %.*f: the star format is
        # rejected outright and every numeric column prints empty.  Build the
        # format string instead.
        *) awk -v v="$1" -v d="$2" 'BEGIN { printf "%." d "f", v }' ;;
    esac
}

# D-Bus value, "-" when invalid/absent; verbose forms ("value = 53.3 V") are
# normalised to their trailing number, as in verify.sh.
val() {
    v=$(dbus -y "$1" "$2" GetValue 2>/dev/null) || v=""
    case $v in
        ""|"[]") printf -- "-"; return ;;
        *"'"*) v=$(printf '%s' "$v" | sed "s/^'//; s/'$//") ;;
    esac
    case $v in
        *" = "*) v=$(printf '%s' "$v" | awk '{
            for (i = 1; i <= NF; i++)
                if ($i ~ /^[-+]?[0-9][0-9]*\.?[0-9]*$/) last = $i
            if (last != "") print last
        }') ;;
    esac
    printf '%s' "$v"
}

if [ -n "$out" ]; then
    if [ ! -s "$out" ]; then
        header="epoch,time,batt_v,batt_a,soc,cell_min,cell_max,spread,cvl,ccl_raw,ccl_pub,taper,cap,alarm,bal1,bal2,hcv_src,cond"
        [ "$with_ac" = "1" ] && header="epoch,time,batt_v,batt_a,soc,cell_min,cell_max,spread,cvl,ccl_raw,ccl_pub,taper,cap,alarm,bal1,bal2,ain,vac,fac,iac,hcv_src,cond"
        printf '%s\n' "$header" >> "$out"
    fi
fi

if [ "$with_ac" = "1" ]; then
    printf '%-8s %7s %7s %5s %8s %8s %6s %7s %7s %7s %5s %6s %5s %5s %6s %5s %6s %5s %6s\n' \
        time batt_v batt_a soc cell_min cell_max spread cvl ccl_raw ccl_pub taper cap \
        alarm bal1 bal2 ain vac fac iac
else
    printf '%-8s %7s %7s %5s %8s %8s %6s %7s %7s %7s %5s %6s %5s %5s %6s\n' \
        time batt_v batt_a soc cell_min cell_max spread cvl ccl_raw ccl_pub taper cap \
        alarm bal1 bal2
fi

taken=0
while :; do
    epoch=$(date +%s); clock=$(date +%H:%M:%S)
    batt_v=$(val "$SERVICE" /Dc/0/Voltage)
    batt_a=$(val "$SERVICE" /Dc/0/Current)
    soc=$(val "$SERVICE" /Soc)
    cmin=$(val "$SERVICE" /System/MinCellVoltage)
    cmax=$(val "$SERVICE" /System/MaxCellVoltage)
    cvl=$(val "$SERVICE" /Info/MaxChargeVoltage)
    ccl_raw=$(val "$SERVICE" /Diagnostics/Deye/RawCcl)
    ccl_pub=$(val "$SERVICE" /Info/MaxChargeCurrent)
    taper=$(val "$SERVICE" /Diagnostics/ChargeTaper)
    cap=$(val "$SERVICE" /Diagnostics/Deye/ChargeTaperCap)
    alarm=$(val "$SERVICE" /Alarms/HighCellVoltage)
    # Why the alarm is red: our own measured threshold and the Deye condition
    # tables share /Alarms/HighCellVoltage, and the two need different action.
    hcv_src=$(val "$SERVICE" /Diagnostics/Alarms/HighCellVoltageSource)
    conds=$(val "$SERVICE" /Diagnostics/Deye/ActiveConditions)
    # Balance masks of the first two packs: a non-zero mask at standstill is
    # the observable answer to "does the balancer work without charge current".
    bal1=$(val "$SERVICE" /Diagnostics/Pack/1/BalanceMask)
    bal2=$(val "$SERVICE" /Diagnostics/Pack/2/BalanceMask)

    spread=$(awk -v lo="$cmin" -v hi="$cmax" 'BEGIN {
        if (lo == "-" || hi == "-" || lo == "" || hi == "") { print "-"; exit }
        printf "%.0f", (hi - lo) * 1000
    }')
    line=$(printf '%-8s %7s %7s %5s %8s %8s %6s %7s %7s %7s %5s %6s %5s %5s %6s' \
        "$clock" "$(num "$batt_v" 2)" "$(num "$batt_a" 1)" "$(num "$soc" 1)" \
        "$(num "$cmin" 3)" "$(num "$cmax" 3)" "$spread" "$(num "$cvl" 1)" \
        "$(num "$ccl_raw" 1)" "$(num "$ccl_pub" 1)" "$taper" "$(num "$cap" 1)" \
        "$alarm" "$bal1" "$bal2")
    csv="$epoch,$clock,$batt_v,$batt_a,$soc,$cmin,$cmax,$spread,$cvl,$ccl_raw,$ccl_pub,$taper,$cap,$alarm,$bal1,$bal2"
    if [ "$with_ac" = "1" ]; then
        if [ -n "$VEBUS" ]; then
            ain=$(val "$VEBUS" /Ac/ActiveIn/ActiveInput)
            vac=$(val "$VEBUS" /Ac/ActiveIn/L1/V)
            fac=$(val "$VEBUS" /Ac/ActiveIn/L1/F)
            iac=$(val "$VEBUS" /Ac/ActiveIn/L1/I)
        else
            ain="-"; vac="-"; fac="-"; iac="-"
        fi
        line="$line $(printf '%5s %6s %5s %6s' "$ain" "$(num "$vac" 1)" "$(num "$fac" 2)" "$(num "$iac" 2)")"
        csv="$csv,$ain,$vac,$fac,$iac"
    fi
    # Commas inside a field would break the CSV: ActiveConditions is published
    # as a ", "-joined list.
    csv="$csv,$(printf '%s' "$hcv_src" | tr ',' ';'),$(printf '%s' "$conds" | tr ',' ';')"
    printf '%s\n' "$line"
    case $alarm in
        1|2)
            # One extra line, only while it matters: the red alarm alone does
            # not say whether we measured 3.65 V or the Deye raised its own bit.
            printf '         alarm source: %s\n' "$hcv_src"
            case $conds in
                ""|-) ;;
                *) printf '         conditions:   %s\n' "$conds" ;;
            esac
            ;;
    esac
    [ -n "$out" ] && printf '%s\n' "$csv" >> "$out"

    taken=$((taken + 1))
    if [ "$samples" -gt 0 ] && [ "$taken" -ge "$samples" ]; then
        break
    fi
    sleep "$interval"
done
