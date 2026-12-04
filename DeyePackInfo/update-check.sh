#!/bin/sh
# Driver survival check for a Venus OS update (run it before and after).
#
#   sh DeyePackInfo/update-check.sh        # every check
#   sh DeyePackInfo/update-check.sh -h     # this summary
#
# A Venus update replaces the whole rootfs (A/B): /opt, /etc, /service revert
# to stock while /data is kept.  The driver survives by construction - code in
# /data/deye-virtual-battery, the /service symlink re-made by /data/rc.local,
# identity in /data/conf/settings.xml - so what can silently break is the
# autostart block, the symlink, and the CAN interface name.  This script checks
# those, then the service and D-Bus state they should produce.
#
# Read-only.  Exit code = number of failed checks (0 = the driver runs now and
# will come back on its own; warnings never fail the run; a usage error
# exits 64, so it cannot be mistaken for "two checks failed").  Run verify.sh for
# the data acceptance of a live install.  Every result, and what to do about
# it, is in DeyePackInfo/README.md under "If a check fails".
set -u

SERVICE=com.victronenergy.battery.deye_lv
CAN_IFACE=can0
# Paths are overridable so the checks can be exercised off-device; on the GX
# the defaults apply.
DATA=${DATA:-/data}
DRIVER=${DRIVER:-$DATA/deye-virtual-battery}
SERVICE_LINK=${SERVICE_LINK:-/service/deye-virtual-battery}
VENUS_VERSION=${VENUS_VERSION:-/opt/victronenergy/version}
RCLOCAL=$DATA/rc.local
LOG=$DATA/log/deye-virtual-battery/current
HANDOFF=$DATA/log/deye-virtual-battery/boot-handoff.log

usage() {
    echo "usage: sh $0" >&2
    echo "  checks that the installed driver runs now and will survive a reboot" >&2
}

case ${1:-} in
    "") ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $1" >&2; usage; exit 64 ;;
esac

# The installer writes SERVICE_NAME and CAN_INTERFACE here; honour both.
if [ -f "$DRIVER/config" ]; then
    . "$DRIVER/config"
fi
SERVICE=${SERVICE_NAME:-$SERVICE}
CAN_IFACE=${CAN_INTERFACE:-$CAN_IFACE}

fails=0; warns=0
sec()  { echo; echo "== $1"; }
line() { printf '  %-34s %s\n' "$1" "$2"; }
pass() { printf '  [PASS] %s\n' "$1"; }
fail() { printf '  [FAIL] %s\n' "$1"; fails=$((fails + 1)); }
warn() { printf '  [WARN] %s\n' "$1"; warns=$((warns + 1)); }
info() { printf '  [INFO] %s\n' "$1"; }

is_uint() {
    case ${1:-} in
        ""|*[!0-9]*) return 1 ;;
        *) return 0 ;;
    esac
}

# D-Bus value, "-" when invalid/absent.  dbus -y prints some numbers as
# "value = 52.98 V", so a verbose form is normalised to its trailing number.
val() {
    v=$(dbus -y "$SERVICE" "$1" GetValue 2>/dev/null) || v=""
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

sec "1. Autostart prerequisites (what an update can break)"
if [ -d "$DRIVER" ]; then
    pass "driver tree present: $DRIVER"
else
    fail "driver tree missing: $DRIVER"
fi

if [ -f "$RCLOCAL" ]; then
    if [ -x "$RCLOCAL" ]; then
        pass "$RCLOCAL is executable"
    else
        fail "$RCLOCAL is not executable - it does not run at boot (chmod 755 $RCLOCAL)"
    fi
    mentions=$(grep -v '^[[:space:]]*#' "$RCLOCAL" 2>/dev/null \
        | grep -c deye-virtual-battery) || mentions=0
    if [ "$mentions" -ge 1 ]; then
        pass "driver block present ($mentions line(s), comments ignored)"
        mention_line=$(awk '$0 ~ /deye-virtual-battery/ && $0 !~ /^[[:space:]]*#/ \
            { print NR; exit }' "$RCLOCAL")
        exit_line=$(awk '$0 ~ /^[[:space:]]*exit([[:space:]]|$)/ { print NR; exit }' \
            "$RCLOCAL")
        if [ -n "${mention_line:-}" ] && [ -n "${exit_line:-}" ] \
            && [ "$exit_line" -lt "$mention_line" ]; then
            # The exact silent breakage this script exists for: the block is
            # there, the eye sees it, and it never runs.  The >> append
            # footgun produces precisely this.
            fail "the driver block starts at line $mention_line, after an 'exit' at line $exit_line - it never runs, autostart will NOT return after a reboot"
        fi
    else
        fail "$RCLOCAL has no active driver block - autostart will NOT return after a reboot"
    fi
else
    fail "$RCLOCAL missing - autostart will NOT return after a reboot"
fi

if [ -L "$SERVICE_LINK" ]; then
    target=$(readlink "$SERVICE_LINK" 2>/dev/null)
    if [ ! -d "$SERVICE_LINK/." ]; then
        fail "$SERVICE_LINK is a dangling symlink (-> ${target:-?}) - the service cannot start"
    elif [ "$target" = "$DRIVER/service" ]; then
        pass "$SERVICE_LINK -> $target"
    else
        warn "$SERVICE_LINK points to $target, expected $DRIVER/service"
    fi
elif [ -d "$SERVICE_LINK" ]; then
    fail "$SERVICE_LINK is a real directory, not a symlink - rc.local will not start the service"
else
    fail "$SERVICE_LINK missing - the service cannot start"
fi

if [ -f "$DRIVER/config" ]; then
    info "config present: SERVICE_NAME=$SERVICE CAN_INTERFACE=$CAN_IFACE"
else
    warn "no $DRIVER/config - defaults are in use ($SERVICE, $CAN_IFACE)"
fi

backups=$(ls -d "$DRIVER"/.backup-src-* 2>/dev/null | tail -n 5)
if [ -n "$backups" ]; then
    info "rollback copies: $(printf '%s' "$backups" | tr '\n' ' ')"
else
    warn "no .backup-src-* rollback copy on the device"
fi

sec "2. Service"
sstat=$(svstat "$SERVICE_LINK" 2>/dev/null)
case $sstat in
    *"up (pid "*,*"want down"*)
        fail "service is up but wants down (a stop request is pending): $sstat" ;;
    *"up (pid "* ) pass "service: $sstat" ;;
    "")           fail "svstat returned nothing - is this a Venus OS device?" ;;
    *down*)       fail "service is down: $sstat" ;;
    *)            fail "unexpected svstat output: $sstat" ;;
esac
# Only judge the uptime of a service that is actually up: a down service
# already failed above, and "young uptime (?s)" on top of it is noise.
sage=$(printf '%s' "$sstat" | sed -n 's/.*up (pid [0-9][0-9]*) \([0-9][0-9]*\) seconds.*/\1/p')
if [ -n "$sage" ]; then
    if [ "$sage" -gt 300 ]; then
        pass "uptime ${sage}s - no crash-looping"
    else
        warn "young uptime (${sage}s) - if it repeats across runs the service is crash-looping"
    fi
fi

sec "3. D-Bus state"
if dbus -y 2>/dev/null | grep -F "$SERVICE" >/dev/null; then
    pass "service visible on D-Bus"
else
    warn "cannot confirm the service in 'dbus -y' listing (the value checks below are authoritative)"
fi
conn=$(val /Connected)
case $conn in
    1) pass "/Connected = 1" ;;
    -) fail "/Connected not published - the service is not answering" ;;
    0) fail "/Connected = 0 - the service runs but no fresh CAN frames arrive" ;;
    *) fail "/Connected = $conn" ;;
esac
line "driver version" "$(val /Mgmt/ProcessVersion)"
line "battery monitor serial" "$(val /Serial)"
nb=$(val /System/NrOfBatteries); onl=$(val /Diagnostics/Bank/PacksOnline)
line "packs in bank / online" "$nb / $onl"
if ! is_uint "$nb" || ! is_uint "$onl"; then
    warn "pack counts not published yet ($nb/$onl)"
elif [ "$onl" -ge 1 ] && [ "$onl" -le "$nb" ]; then
    pass "packsOnline within packsInBank"
else
    fail "packsOnline ($onl) outside 1..packsInBank ($nb) - stale bank aggregate or an offline pack"
fi
line "pack 1 firmware marker" "$(val /Diagnostics/Pack/1/FirmwareMarker)"

sec "4. CAN interface"
if command -v ip >/dev/null 2>&1; then
    details=$(ip -details link show "$CAN_IFACE" 2>/dev/null)
    plain=$(ip link show "$CAN_IFACE" 2>/dev/null)
    if [ -z "$details" ] && [ -z "$plain" ]; then
        fail "$CAN_IFACE not found - a v3.70+ update re-numbers CAN buses; run detect-can-interface.sh"
        info "interfaces present: $(ls /sys/class/net 2>/dev/null | tr '\n' ' ')"
    else
        # BusyBox ip has no -details (it rejects the flag outright); fall
        # back to the plain listing rather than reporting a missing bus.
        state=$details
        [ -n "$state" ] || state=$plain
        case $state in
            *UP*) pass "$CAN_IFACE exists and is up" ;;
            *)    warn "$CAN_IFACE exists but is down" ;;
        esac
        if [ -n "$details" ]; then
            bitrate=$(printf '%s' "$details" | grep -o 'bitrate [0-9][0-9]*' | sed 's/bitrate //')
            case ${bitrate:-} in
                "")      warn "$CAN_IFACE: bitrate not reported (the Deye bus runs at 500000)" ;;
                500000)  info "$CAN_IFACE bitrate 500000" ;;
                *)       warn "$CAN_IFACE bitrate $bitrate - the Deye bus runs at 500000" ;;
            esac
        else
            info "$CAN_IFACE: bitrate not reported (ip without -details); the Deye bus runs at 500000"
        fi
    fi
else
    warn "'ip' not available - CAN interface check skipped"
fi
# CAN TX ownership: the driver publishes its own transmitter state, and that
# is live - unlike the boot-handoff log, which is history (see section 5).
feature=$(val /Diagnostics/CanTx/FeatureEnabled)
armed=$(val /Diagnostics/CanTx/Armed)
owner=$(val /Diagnostics/CanTx/Owner)
stock=$(val /Diagnostics/CanTx/StockDriverRunning)
pairs=$(val /Diagnostics/CanTx/PairsSent)
# FeatureEnabled is the operator's intent (the marker); Armed means the
# handoff actually ran in this boot and the transmitter is allowed to send.
# Feature enabled but not armed is the normal result of a boot where the
# handoff ran before VE.Bus was up - then the stock driver keeps the bus and
# nothing is broken, so it is INFO with the way to hand over, not a warning.
case $feature in
    1)
        case ${armed:-}:${owner:-} in
            1:1) pass "CAN TX: the driver owns the keepalive (pairs sent: ${pairs:-?})" ;;
            1:0)
                if [ "$stock" = "1" ]; then
                    warn "CAN TX is armed but can-bus-bms still owns the bus - run $DRIVER/service/handoff-can-owner"
                else
                    warn "CAN TX is armed but the driver does not own the bus (pairs sent: ${pairs:-?}) - run $DRIVER/service/handoff-can-owner"
                fi ;;
            *:1) pass "CAN TX: the driver owns the keepalive (Armed=$armed)" ;;
            *)   info "CAN TX: enabled but the handoff has not run since boot - the stock driver keeps the keepalive (run $DRIVER/service/handoff-can-owner to hand over)" ;;
        esac ;;
    0) info "CAN TX: not enabled - this driver sends no keepalive" ;;
    -) info "CAN TX: state not published (no CanTx diagnostics on this build)" ;;
    *) info "CAN TX: FeatureEnabled=$feature" ;;
esac

sec "5. Logs"
if [ -r "$LOG" ]; then
    errs=$(grep -i -c "traceback\|error" "$LOG" 2>/dev/null) || errs=0
    case ${errs:-0} in
        0) pass "no traceback/error lines in the driver log" ;;
        *) warn "$errs error-ish lines - inspect: grep -i -n 'traceback\\|error' $LOG" ;;
    esac
    line "last log line" "$(tail -n 1 "$LOG" 2>/dev/null)"
elif [ -e "$LOG" ]; then
    warn "$LOG is not readable (run as root?) - error scan skipped"
else
    warn "driver log not found: $LOG"
fi
# The boot-handoff log is append-only history: rc.local runs the handoff once
# per boot and nothing timestamps its lines, so a failure there is only news
# when the live state above says the driver does not own the bus.
if [ -r "$HANDOFF" ]; then
    last=$(grep -v '^[[:space:]]*$' "$HANDOFF" 2>/dev/null | tail -n 1)
    case $last in
        *"handoff complete"*) info "last boot handoff: complete" ;;
        *"no VE.Bus service found"*|*"handoff refused"*|*"handoff failed"*)
            case ${feature:-}:${armed:-}:${owner:-} in
                1:1:1) info "last boot handoff failed, but the driver owns the bus now (stale log line): $last" ;;
                1:1:0) warn "handoff failed at boot and the driver still does not own the bus: run $DRIVER/service/handoff-can-owner" ;;
                *)     info "last boot handoff: $last (stock driver keeps the keepalive)" ;;
            esac ;;
        "") info "handoff log is empty" ;;
        *) info "handoff: $last" ;;
    esac
elif [ -f "$DRIVER/can-tx-enabled" ] && [ "${feature:-}" = "1" ] && [ "${owner:-}" != "1" ]; then
    warn "CAN TX is enabled (marker present) but no boot-handoff log exists and the driver does not own the bus - run $DRIVER/service/handoff-can-owner"
fi

sec "6. Platform"
line "venus version" "$({ tr '\n' ' ' < "$VENUS_VERSION"; } 2>/dev/null)"
free=$(df -kP "$DATA" 2>/dev/null | awk 'NR == 2 { print $4 }')
if is_uint "${free:-}"; then
    if [ "$free" -lt 20480 ]; then
        warn "$DATA has only ${free} KB free - rollback copies and logs need room"
    else
        info "$DATA free: ${free} KB"
    fi
else
    warn "cannot read free space on $DATA"
fi

echo
echo "== UPDATE-CHECK: ${fails} failed, ${warns} warnings"
if [ "$fails" -eq 0 ]; then
    echo "   SAFE STATE: the driver runs now and will come back after a reboot."
    echo "   After the update rerun this script; then run DeyePackInfo/verify.sh"
    echo "   for the data acceptance of the live install."
fi
exit $fails
