#!/bin/sh
# GX development snapshot for the dbus-deye-battery project.
#
# Prints, in one paste-able block, everything an assistant or reviewer needs
# to reason about the device: platform and firmware, GUI engines and their
# versions, web frontends, services, the battery driver state on D-Bus,
# installed GUI plugins, CAN/MQTT facts and recent logs.  Read-only, safe on
# a live GX, no arguments, busybox-only syntax.
#
# Run on the GX (root not required for most parts):
#   sh DeyePackInfo/gx-info.sh
set -u

SERVICE=com.victronenergy.battery.deye_lv
# Follow a renamed service: the installer writes SERVICE_NAME into the config.
if [ -f /data/deye-virtual-battery/config ]; then
    . /data/deye-virtual-battery/config
fi
SERVICE=${SERVICE_NAME:-$SERVICE}

sec()  { echo; echo "== $1"; }
line() { printf '  %-26s %s\n' "$1" "$2"; }
first() {
    f=$(ps 2>/dev/null | grep "$1" | grep -v grep | sed -n '1p')
    [ -n "$f" ] && printf '%s' "$f" | cut -c1-110 || printf -- '-'
}

sec "Platform"
line "hostname"   "$(hostname 2>/dev/null)"
line "kernel"     "$(uname -r 2>/dev/null)"
line "device"     "$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo unknown)"
line "venus ver"  "$(tr '\n' ' ' < /opt/victronenergy/version 2>/dev/null)"
line "uptime"     "$(uptime 2>/dev/null | sed 's/^.*up/up/' )"
df -h /data 2>/dev/null | sed -n '1,2p'
free 2>/dev/null | sed -n '1,2p'

sec "GUI engines"
line "banner"     "gui-v1 = local screen engine, gui-v2 = new UI (native display / browser wasm)"
line "bin dirs"   "$(ls -d /opt/victronenergy/gui* 2>/dev/null | tr '\n' ' ')"
line "gui svc"    "$(svstat /service/gui 2>/dev/null)"
line "gui proc"   "$(first '/opt/victronenergy/gui/gui')"
line "gui-v2 on device" "$(ls -d /opt/victronenergy/gui-v2 2>/dev/null || echo 'not shipped (wasm served from /var/www)')"
line "start-gui svc" "$(svstat /service/start-gui 2>/dev/null)"
line "venus-access svc" "$(svstat /service/venus-access 2>/dev/null)"

sec "Web frontends (/var/www/venus)"
ls /var/www/venus 2>/dev/null | tr '\n' ' '; echo
line "gui-v2 assets" "$(ls /var/www/venus/gui-v2 2>/dev/null | tr '\n' ' ')"
line "web srv proc" "$(first 'nginx\|httpd\|lighttpd')"
line "listen"     "$(netstat -tln 2>/dev/null | sed -n '2,15p' | tr -s ' ' | cut -d ' ' -f4 | tr '\n' ' ')"

sec "Services (/service)"
svstat /service/* 2>/dev/null | sed 's/^/  /'

sec "Battery driver (dbus-deye-battery)"
line "dest root"  "$(ls -d /data/deye-virtual-battery 2>/dev/null)"
vfile=$(find /data/deye-virtual-battery -maxdepth 4 -name version.py 2>/dev/null | sed -n '1p')
line "version file" "$(grep -m 1 -E '^VERSION[[:space:]]*=' "$vfile" 2>/dev/null)"
# Battery services publish /Mgmt/ProcessVersion (and /FirmwareVersion); there
# is no /Version path.
line "dbus version" "$(dbus -y "$SERVICE" /Mgmt/ProcessVersion GetValue 2>/dev/null)"
line "service"    "$(svstat /service/deye-virtual-battery 2>/dev/null)"
line "config"     "$(tr '\n' ';' < /data/deye-virtual-battery/config 2>/dev/null)"
line "dbus svc"   "$(dbus -y "$SERVICE" /Connected GetValue 2>/dev/null | sed 's/^/Connected=/')"
line "packs"      "in bank $(dbus -y "$SERVICE" /System/NrOfBatteries GetValue 2>/dev/null), online $(dbus -y "$SERVICE" /Diagnostics/Bank/PacksOnline GetValue 2>/dev/null)"
line "pack1 fw"   "$(dbus -y "$SERVICE" /Diagnostics/Pack/1/FirmwareMarker GetValue 2>/dev/null)"

sec "GUI plugins (/data/apps)"
ls -l /data/apps/enabled 2>/dev/null | sed -n '2,10p'
ls -l /data/apps/available 2>/dev/null | sed -n '2,10p'
for m in /data/apps/enabled/*/gui-v2/*.json; do
    [ -f "$m" ] || continue
    echo "  manifest: $m"
    grep -E '"(name|version|minRequiredVersion|productId)"' "$m" | sed 's/^/    /'
done

sec "CAN bus"
line "candump"    "$(command -v candump 2>/dev/null)"
ifconfig can0 2>/dev/null | sed -n '1,3p' | sed 's/^/  /'
line "capture"    "$(first candump)"
ls -l /run/media/sda 2>/dev/null | sed -n '2,10p' | sed 's/^/  /'

sec "MQTT"
line "broker"     "$(first flashmq)"
grep -iE '^listen|^port|websocket' /etc/flashmq/flashmq.conf 2>/dev/null | sed 's/^/  /'

sec "Recent driver log (tail)"
tail -n 8 /data/log/deye-virtual-battery/current 2>/dev/null | sed 's/^/  /'

echo
echo "== snapshot done =="
