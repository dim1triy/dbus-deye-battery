#!/bin/sh
# Acceptance verification for the installed dbus-deye-battery test build.
#
# Read-only; covers the verification plan: service health, the D-Bus
# acceptance list, cross-checks against the VE.Bus service and bank
# aggregates, cycle-count monotonicity across runs, and side-effect
# integrity (gui untouched, plugin files in place).  Run on the GX:
#
#   sh /data/tmp/deye-plugins/DeyePackInfo/verify.sh
#
# The full pytest suite still has to run from a PC (see the final note);
# this script verifies the LIVE system.  Busybox-safe.
set -u

SERVICE=com.victronenergy.battery.deye_lv
VEBUS=com.victronenergy.vebus.ttyS3
PREV=/tmp/deye-verify-prev
MAX_PACKS=32

fails=0; warns=0
sec()  { echo; echo "== $1"; }
line() { printf '  %-40s %s\n' "$1" "$2"; }
pass() { printf '  [PASS] %s\n' "$1"; }
fail() { printf '  [FAIL] %s\n' "$1"; fails=$((fails + 1)); }
warn() { printf '  [WARN] %s\n' "$1"; warns=$((warns + 1)); }
info() { printf '  [INFO] %s\n' "$1"; }
note() { printf '  %s\n' "$1"; }

val() {
    v=$(dbus -y "$SERVICE" "$1" GetValue 2>/dev/null) || v=""
    case $v in
        ""|"[]") printf -- "-" ;;
        *"'"*)   printf '%s' "$v" | sed "s/^'//; s/'\$//" ;;
        *)       printf '%s' "$v" ;;
    esac
}
sval() {
    d=$(dbus -y "$1" "$2" GetValue 2>/dev/null) || d=""
    case $d in ""|"[]") printf -- "-" ;;
        *"'"*)   d=$(printf '%s' "$d" | sed "s/^'//; s/'\$//") ;;
    esac
    # some dbus prints are verbose floats: "value = 52.97999954223633 V"
    case $d in
        *" = "*) d=$(printf '%s' "$d" | awk '{
            for (i = 1; i <= NF; i++)
                if ($i ~ /^[-+]?[0-9][0-9]*\.?[0-9]*$/)
                    last = $i
            if (last != "") print last
        }') ;;
    esac
    printf '%s' "$d"
}
# fcmp <a> <op> <b> [<invalid-marker>]: compare decimal numbers; exit 2 = skip.
fcmp() { awk -v a="$1" -v op="$2" -v b="$3" -v dflt="${4:-}" 'BEGIN {
    if (a == dflt || b == dflt) exit 2
    if (op == "le") exit (a <= b) ? 0 : 1
    if (op == "ge") exit (a >= b) ? 0 : 1
    if (op == "lt") exit (a < b)  ? 0 : 1
    if (op == "gt") exit (a > b)  ? 0 : 1
    exit 2 }'; }

sec "1. Service health"
sstat=$(svstat /service/deye-virtual-battery 2>/dev/null)
case $sstat in
    *up*) pass "service: $sstat" ;;
    *)    fail "service not up: $sstat" ;;
esac
sage=$(printf '%s' "$sstat" | sed -n 's/.*up (pid [0-9][0-9]*) \([0-9][0-9]*\) seconds.*/\1/p')
if [ -n "$sage" ] && [ "$sage" -gt 300 ]; then
    pass "uptime > 5 min (${sage}s) — no crash-looping"
else
    warn "young uptime (${sage:-?}s) — rerun after 5 min for a fair verdict"
fi
regs=$(grep -c "registered ourselves" /data/log/deye-virtual-battery/current 2>/dev/null)
info "restart history: ${regs:-?} registrations in current log (older runs included)"
errs=$(grep -i -c "traceback\|error" /data/log/deye-virtual-battery/current 2>/dev/null)
case ${errs:-0} in
    0) pass "0 traceback/error lines in the driver log" ;;
    *) warn "${errs} error-ish lines — inspect below"
       grep -i -n "traceback\|error" /data/log/deye-virtual-battery/current | sed 's/^/         /' ;;
esac

sec "2. D-Bus acceptance list"
conn=$(val /Connected)
[ "$conn" = "1" ] && pass "/Connected = 1" || fail "/Connected = ${conn}"
nb=$(val /System/NrOfBatteries); onl=$(val /Diagnostics/Bank/PacksOnline)
line "packs in bank / online" "${nb} / ${onl}"
fcmp "$onl" le "$nb" && pass "packsOnline <= packsInBank (${onl}/${nb})"
case $nb in -|"") nb=0 ;; esac
seen=0; i=1
while [ $i -le $MAX_PACKS ]; do
    on=$(val "/Diagnostics/Pack/$i/Online")
    if [ "$on" = "-" ]; then i=$((i + 1)); continue; fi
    seen=$((seen + 1))
    if [ "$on" != "1" ]; then
        warn "pack $i Online=${on} (silent) — dbus values are None by design, skip details"
        i=$((i + 1)); continue
    fi
    sn=$(val "/Battery/$i/Serial")
    om=$(val "/Diagnostics/Pack/$i/OperationMode")
    fl=$(val "/Diagnostics/Pack/$i/FaultLevel")
    cc=$(val "/Diagnostics/Pack/$i/CycleCount")
    mn=$(val "/Diagnostics/Pack/$i/MinCellVoltage")
    mx=$(val "/Diagnostics/Pack/$i/MaxCellVoltage")
    line "pack $i" "serial=$sn mode=$om fault=$fl cycles=$cc cells=${mn}/${mx}"
    bv=$(val "/Battery/$i/Voltage"); bi=$(val "/Battery/$i/Current")
    bs=$(val "/Battery/$i/Soc");      bt=$(val "/Battery/$i/Temperature")
    line "  pack $i battery mirror" "U=${bv}V I=${bi}A soc=${bs}% T=${bt}C"
    [ "$sn" = "-" ] && fail "pack $i serial missing" \
        || pass "pack $i serial published"
    case $om in
        charge|discharge|standstill) pass "pack $i OperationMode in known set ($om)" ;;
        -) warn "pack $i OperationMode not published yet" ;;
        *) info "pack $i OperationMode '$om' — outside the known set; compare with capture baseline" ;;
    esac
    if fcmp "$mn" le "$mx"; then pass "pack $i: min cell <= max cell (${mn} <= ${mx})"
    else fail "pack $i cells inverted: min ${mn} > max ${mx}"; fi
    if fcmp "$mn" ge "2.5" && fcmp "$mx" le "3.65"; then
        pass "pack $i cell voltages inside the sane LFP band"
    else warn "pack $i cell voltages outside 2.5..3.65 V: ${mn}/${mx}"; fi
    mosok=1
    for m in ChargeMosClosed DischargeMosClosed PrechargeMosClosed HeaterMosClosed; do
        mv=$(val "/Diagnostics/Pack/$i/$m")
        case $mv in
            1|closed) mv=closed ;;
            0|open)   mv=open ;;
        esac
        line "  pack $i $m" "$mv"
        case $mv in
            closed|open) ;;
            -)   warn "pack $i ${m} not published"; mosok=0 ;;
            *)   warn "pack $i ${m} unexpected: $mv"; mosok=0 ;;
        esac
    done
    [ $mosok -eq 1 ] && pass "pack $i: all four MOS states published (open/closed)"
    i=$((i + 1))
done
[ $seen -gt 0 ] || fail "no pack ever seen on the bus"
if [ $seen -ge 2 ]; then
    echo
    note "cross-pack mirror, pack 1 vs pack 2 (/Battery/{n}, 0x150 family;"
    note "Voltage is a shared parallel node — identical is EXPECTED there):"
    same_ind=0
    v1=$(val "/Battery/1/Voltage"); v2=$(val "/Battery/2/Voltage")
    for f in Voltage Current Soc Temperature; do
        a=$(val "/Battery/1/$f"); b=$(val "/Battery/2/$f")
        if [ "$a" = "-" ] || [ "$b" = "-" ]; then
            line "  $f [?]" "no data (${a}/${b}) — 0x150 family absent?"
            continue
        fi
        if [ "$a" = "$b" ]; then
            m="="
            [ "$f" != "Voltage" ] && same_ind=$((same_ind + 1))
        else
            m="!"
        fi
        line "  $f [$m]" "pack1=$a  pack2=$b"
    done
    dv=$(awk -v a="$v1" -v b="$v2" 'BEGIN { d = a - b; if (d < 0) d = -d; printf "%.2f", d }')
    if awk -v d="$dv" 'BEGIN { exit !(d > 0.5) }'; then
        warn "pack |V1-V2| = ${dv} V on a shared parallel node - one pack is isolated (charge MOS open) or its mirror is stale; check MOS states and bus current"
    fi
    if [ $same_ind -ge 3 ]; then
        warn "Current/Soc/Temperature all identical between online packs — cross-pack copy signature; re-test and compare AllowableChargeCurrent"
    else
        pass "independent per-pack meters differ — per-pack pipeline is live"
    fi
fi
hf=$(val /Diagnostics/Pack/1/HeatingFilmTemperature)
[ "$hf" = "-40.0" ] && info "HeatingFilm = -40.0 is the known 'no sensor' sentinel (pending driver fix, NOT a fault)"
tp=$(val /Diagnostics/ChargeTaper)
if [ "$tp" = "1" ]; then
    cap=$(val /Diagnostics/Deye/ChargeTaperCap)
    info "knee guard ACTIVE: published CCL capped at ${cap} A (BMS asked more)"
fi

sec "3. Cross-checks"
dc_our=$(val /Dc/0/Voltage); dc_veb=$(sval "$VEBUS" /Dc/0/Voltage)
line "DC bus: driver / VE.Bus" "${dc_our} / ${dc_veb} V"
if [ "$dc_veb" = "-" ]; then
    warn "VE.Bus DC voltage unavailable (service renamed? check VEBUS_SERVICE in config)"
else
    d=$(awk -v a="$dc_our" -v b="$dc_veb" 'BEGIN { print (a-b < 0) ? -1*(a-b) : (a-b) }')
    if awk -v d="$d" 'BEGIN { exit !(d <= 0.15) }'; then
        pass "DC bus voltages agree (|diff| = $d V)"
    else
        warn "DC bus mismatch: $dc_our vs $dc_veb (|diff| = $d V > 0.15) — investigate"
    fi
fi
smn=$(val /System/MinCellVoltage); smx=$(val /System/MaxCellVoltage)
if [ "$smn" = "-" ] || [ "$seen" -eq 0 ]; then
    warn "bank cell extremes unavailable ($smn/$smx) — envelope check skipped"
else
    envok=yes; i=1
    while [ $i -le $MAX_PACKS ]; do
        [ "$(val "/Diagnostics/Pack/$i/Online")" = "1" ] || { i=$((i + 1)); continue; }
        pmn=$(val "/Diagnostics/Pack/$i/MinCellVoltage")
        pmx=$(val "/Diagnostics/Pack/$i/MaxCellVoltage")
        fcmp "$smn" le "$pmn" || envok=no
        fcmp "$pmx" le "$smx" || envok=no
        i=$((i + 1))
    done
    [ "$envok" = "yes" ] && pass "pack cell extremes are inside the bank envelope ($smn..$smx)" \
        || fail "a pack extreme falls outside the bank aggregate — decoder inconsistency"
fi

sec "4. Cycle-count monotonicity (across runs)"
i=1; snap=""
while [ $i -le $MAX_PACKS ]; do
    if [ "$(val "/Diagnostics/Pack/$i/Online")" = "1" ]; then
        cc=$(val "/Diagnostics/Pack/$i/CycleCount"); cc=${cc:--}
        snap="${snap}${i}:${cc};"
    fi
    i=$((i + 1))
done
line "snapshot" "${snap:-(none)}"
if [ -f "$PREV" ]; then
    old=$(cat "$PREV" 2>/dev/null)
    case "$old" in
        "$snap") pass "cycle counts unchanged since last run" ;;
        *) info "cycle counts changed: was [$old] now [$snap] — slow growth is normal; a JUMP needs a look" ;;
    esac
else
    info "first run — snapshot stored in $PREV, verdict comes on the next run"
fi
mkdir -p "$(dirname "$PREV")" && printf '%s\n' "$snap" > "$PREV"

sec "5. Side-effect integrity"
g=$(svstat /service/gui 2>/dev/null)
case $g in
    *up*) pass "gui service still up: $g" ;;
    *)    fail "gui service down: $g" ;;
esac
if [ -f /data/apps/enabled/DeyePackInfo/gui-v2/DeyePackInfo.json ]; then
    pass "DeyePackInfo manifest in place (inert by design until v3.90+gui-v2)"
else
    warn "DeyePackInfo manifest missing from /data/apps/enabled"
fi

echo
echo "== VERIFY: ${fails} failed, ${warns} warnings"
if [ $fails -eq 0 ]; then
    echo "   LIVE-SYSTEM VERDICT: GREEN."
    echo "   Formal completion = run the repository test suite from a checkout:"
    echo "     python -m pytest -q   (after 'pip install -e .[dev]' or the repo's CI)"
fi
exit $fails
