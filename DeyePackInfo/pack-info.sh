#!/bin/sh
# Console twin of the "Deye pack info" plugin page.
#
# Run on the GX (D-Bus lives there, no arguments needed):
#
#   sh DeyePackInfo/pack-info.sh
#
# Prints the bank summary and, per pack, the same fields the page shows:
# serial, status, fault level, alarm conditions, firmware and boot identity,
# cycle count, cell extremes, MOS switches, balance mask, heating film
# temperature and the allowable currents.  Reads the live D-Bus service of
# dbus-deye-battery; every path is queried with `dbus -y ... GetValue`, so
# invalid or offline values come out as "-".
set -u

SERVICE=com.victronenergy.battery.deye_lv
# The installer writes SERVICE_NAME (not SERVICE) into the config: read it and
# use it, otherwise a renamed service would be queried and every row print "-".
if [ -f /data/deye-virtual-battery/config ]; then
    . /data/deye-virtual-battery/config
fi
SERVICE=${SERVICE_NAME:-$SERVICE}

MAX_PACKS=32

val() {
    v=$(dbus -y "$SERVICE" "$1" GetValue 2>/dev/null) || v=""
    case $v in
        ""|"[]") printf -- "-" ;;
        *"'"*) printf '%s' "$v" | sed "s/^'//; s/'\$//" ;;
        *) printf '%s' "$v" ;;
    esac
}

row() { printf '  %-26s %s\n' "$1" "$2"; }

mos() {
    m=$(val "$1")
    case $m in
        1) printf 'closed' ;;
        0) printf 'open' ;;
        *) printf '%s' "$m" ;;
    esac
}

online() {
    o=$(val "/Diagnostics/Pack/$1/Online")
    case $o in
        -) printf 'never-seen' ;;
        1) printf 'yes' ;;
        0) printf 'silent' ;;
        *) printf '%s' "$o" ;;
    esac
}

echo "Deye pack info  (service: $SERVICE)"
echo
echo "Bank"
row "packs in bank" "$(val /System/NrOfBatteries)"
row "packs online" "$(val /Diagnostics/Bank/PacksOnline)"
row "bank alarms" "$(val /Diagnostics/Deye/ActiveConditions)"
echo

printed=0
pack=1
while [ "$pack" -le "$MAX_PACKS" ]; do
    state=$(online "$pack")
    if [ "$state" != "never-seen" ]; then
        echo "Pack $pack  ($state)"
        row "serial" "$(val "/Battery/$pack/Serial")"
        row "status" "$(val "/Diagnostics/Pack/$pack/OperationMode")"
        row "fault level" "$(val "/Diagnostics/Pack/$pack/FaultLevel")"
        row "alarms" "$(val "/Diagnostics/Pack/$pack/ActiveConditions")"
        row "firmware" "$(val "/Diagnostics/Pack/$pack/FirmwareMarker")"
        row "boot version" "$(val "/Diagnostics/Pack/$pack/BootVersion")"
        row "cycle count" "$(val "/Diagnostics/Pack/$pack/CycleCount")"
        row "lowest cell (V)" "$(val "/Diagnostics/Pack/$pack/MinCellVoltage")"
        row "highest cell (V)" "$(val "/Diagnostics/Pack/$pack/MaxCellVoltage")"
        row "charge mos" "$(mos "/Diagnostics/Pack/$pack/ChargeMosClosed")"
        row "discharge mos" "$(mos "/Diagnostics/Pack/$pack/DischargeMosClosed")"
        row "precharge mos" "$(mos "/Diagnostics/Pack/$pack/PrechargeMosClosed")"
        row "heater mos" "$(mos "/Diagnostics/Pack/$pack/HeaterMosClosed")"
        row "balance mask" "$(val "/Diagnostics/Pack/$pack/BalanceMask")"
        row "heating film (C)" "$(val "/Diagnostics/Pack/$pack/HeatingFilmTemperature")"
        row "allowable charge (A)" "$(val "/Diagnostics/Pack/$pack/AllowableChargeCurrent")"
        row "allowable discharge (A)" "$(val "/Diagnostics/Pack/$pack/AllowableDischargeCurrent")"
        echo
        printed=$((printed + 1))
    fi
    pack=$((pack + 1))
done

[ "$printed" -gt 0 ] || echo "no pack ever seen on the bus (is the driver installed and running?)"
