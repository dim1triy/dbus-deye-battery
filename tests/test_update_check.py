"""update-check.sh: does the driver run now and will it come back?

The pre/post check for a Venus OS update must not need the GX to prove its
verdict, so a temporary /data tree plus stub dbus/svstat/ip drives every
branch that matters: a healthy device, a stopped service, a broken autostart
block, a dangling /service link, a wrong CAN bitrate, an unreadable log and a
failed CAN TX handoff.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "DeyePackInfo" / "update-check.sh"

SERVICE = "com.victronenergy.battery.deye_lv"
VALUES = f"""/Connected=1
/Mgmt/ProcessVersion=0.8.3
/Serial='A1B2'
/System/NrOfBatteries=2
/Diagnostics/Bank/PacksOnline=2
/Diagnostics/Pack/1/FirmwareMarker='E003'
"""

DBUS = """#!/bin/sh
if [ $# -eq 1 ]; then
    echo "com.victronenergy.battery.deye_lv   battery"
    exit 0
fi
if [ -n "${EXPECT_SERVICE:-}" ] && [ "$2" != "$EXPECT_SERVICE" ]; then
    exit 1
fi
line=$(grep -m1 "^$3=" "$STUB_VALUES" 2>/dev/null) || exit 1
printf "%s\\n" "${line#*=}"
"""

SVSTAT = """#!/bin/sh
echo "${STUB_SVSTAT:-$1: up (pid 4242) 400 seconds}"
"""

IP = """#!/bin/sh
echo "${STUB_CAN:-can0: <NOARP,UP,LOWER_UP,ECHO> mtu 16 qdisc pfifo_fast state UNKNOWN mode DEFAULT group default qlen 10 bitrate 500000 sample-point 0.875}"
"""


def _device(
    root: Path,
    *,
    rc_local: str | None = "#!/bin/sh\nsvc -u /service/deye-virtual-battery\nexit 0\n",
    rc_mode: int = 0o755,
    config: str = f"SERVICE_NAME={SERVICE}\nCAN_INTERFACE=can0\n",
    values: str = VALUES,
    log_mode: int = 0o644,
    handoff: str | None = None,
    can_tx: bool = False,
) -> None:
    binary = root / "bin"
    binary.mkdir()
    (binary / "dbus").write_text(DBUS)
    (binary / "svstat").write_text(SVSTAT)
    (binary / "ip").write_text(IP)
    for path in binary.iterdir():
        path.chmod(0o755)

    data = root / "data"
    driver = data / "deye-virtual-battery"
    (driver / "service").mkdir(parents=True)
    (data / "log" / "deye-virtual-battery").mkdir(parents=True)
    (driver / "config").write_text(config)
    (data / "log" / "deye-virtual-battery" / "current").write_text(
        "registered ourselves\n"
    )
    (data / "log" / "deye-virtual-battery" / "current").chmod(log_mode)
    if rc_local is not None:
        (data / "rc.local").write_text(rc_local)
        (data / "rc.local").chmod(rc_mode)
    if handoff is not None:
        (data / "log" / "deye-virtual-battery" / "boot-handoff.log").write_text(
            handoff
        )
    if can_tx:
        (driver / "can-tx-enabled").write_text("")
    (root / "link").symlink_to(driver / "service")
    (root / "venus").write_text("3.85\n")
    (root / "values").write_text(values)


def _run(root: Path, *args: str, **environment_extra: str) -> subprocess.CompletedProcess:
    environment = dict(os.environ)
    environment["PATH"] = f"{root / 'bin'}:{environment['PATH']}"
    environment["DATA"] = str(root / "data")
    environment["SERVICE_LINK"] = str(root / "link")
    environment["VENUS_VERSION"] = str(root / "venus")
    environment["STUB_VALUES"] = str(root / "values")
    environment.update(environment_extra)
    return subprocess.run(
        ["sh", str(SCRIPT), *args], capture_output=True, text=True, env=environment
    )


def test_a_healthy_device_passes(tmp_path):
    _device(tmp_path)
    finished = _run(tmp_path)
    assert finished.returncode == 0, finished.stdout + finished.stderr
    assert "SAFE STATE" in finished.stdout
    assert "bitrate 500000" in finished.stdout


def test_a_stopped_service_fails_even_when_svstat_says_normally_up(tmp_path):
    # daemontools prints "down 12 seconds, normally up"; matching the bare
    # word "up" would turn a stopped service into a PASS.
    _device(tmp_path)
    finished = _run(
        tmp_path, STUB_SVSTAT="/service/deye-virtual-battery: down 12 seconds, normally up"
    )
    assert finished.returncode != 0
    assert "[FAIL] service is down" in finished.stdout
    assert "SAFE STATE" not in finished.stdout


def test_a_missing_autostart_block_fails(tmp_path):
    _device(tmp_path, rc_local=None)
    finished = _run(tmp_path)
    assert finished.returncode != 0
    assert "autostart will NOT return" in finished.stdout


def test_a_non_executable_autostart_block_fails(tmp_path):
    _device(tmp_path, rc_mode=0o644)
    finished = _run(tmp_path)
    assert finished.returncode != 0
    assert "is not executable" in finished.stdout


def test_a_commented_out_block_does_not_count(tmp_path):
    _device(tmp_path, rc_local="#!/bin/sh\n# svc -u /service/deye-virtual-battery\nexit 0\n")
    finished = _run(tmp_path)
    assert finished.returncode != 0
    assert "no active driver block" in finished.stdout


def test_a_block_after_exit_fails_the_run(tmp_path):
    _device(
        tmp_path,
        rc_local="#!/bin/sh\nexit 0\nsvc -u /service/deye-virtual-battery # deye-virtual-battery\n",
    )
    finished = _run(tmp_path)
    assert finished.returncode == 1, finished.stdout
    assert "[FAIL]" in finished.stdout
    assert "after an 'exit'" in finished.stdout
    assert "SAFE STATE" not in finished.stdout


def test_a_dangling_service_link_fails(tmp_path):
    _device(tmp_path)
    link = tmp_path / "link"
    link.unlink()
    link.symlink_to(tmp_path / "data" / "gone" / "service")
    finished = _run(tmp_path)
    assert finished.returncode != 0
    assert "dangling symlink" in finished.stdout


def test_connected_zero_fails(tmp_path):
    _device(tmp_path, values=VALUES.replace("/Connected=1", "/Connected=0"))
    finished = _run(tmp_path)
    assert finished.returncode != 0
    assert "no fresh CAN frames" in finished.stdout


def test_verbose_dbus_numbers_are_normalised(tmp_path):
    # dbus -y prints some numbers as "value = 2"; comparing that as a string
    # must not crash the script and must not fail the check.
    _device(
        tmp_path,
        values=VALUES.replace("/System/NrOfBatteries=2", "/System/NrOfBatteries=value = 2")
        .replace("/Diagnostics/Bank/PacksOnline=2", "/Diagnostics/Bank/PacksOnline=value = 2"),
    )
    finished = _run(tmp_path)
    assert finished.returncode == 0, finished.stdout + finished.stderr
    assert finished.stderr == ""


def test_a_wrong_can_bitrate_warns(tmp_path):
    _device(tmp_path)
    finished = _run(
        tmp_path,
        STUB_CAN="can0: <NOARP,UP,LOWER_UP> mtu 16 qdisc pfifo_fast state UNKNOWN bitrate 250000",
    )
    assert finished.returncode == 0, finished.stdout
    assert "bitrate 250000" in finished.stdout


def test_an_unreadable_log_warns_instead_of_passing(tmp_path):
    _device(tmp_path, log_mode=0o000)
    finished = _run(tmp_path)
    assert finished.returncode == 0, finished.stdout
    assert "is not readable" in finished.stdout


def test_tx_armed_and_owned_passes(tmp_path):
    _device(
        tmp_path,
        values=VALUES
        + "/Diagnostics/CanTx/FeatureEnabled=1\n"
        + "/Diagnostics/CanTx/Armed=1\n"
        + "/Diagnostics/CanTx/Owner=1\n"
        + "/Diagnostics/CanTx/PairsSent=42\n",
        can_tx=True,
    )
    finished = _run(tmp_path)
    assert finished.returncode == 0, finished.stdout
    assert "owns the keepalive" in finished.stdout


def test_tx_armed_while_the_stock_driver_owns_the_bus_warns(tmp_path):
    _device(
        tmp_path,
        values=VALUES
        + "/Diagnostics/CanTx/FeatureEnabled=1\n"
        + "/Diagnostics/CanTx/Armed=1\n"
        + "/Diagnostics/CanTx/Owner=0\n"
        + "/Diagnostics/CanTx/StockDriverRunning=1\n",
        can_tx=True,
    )
    finished = _run(tmp_path)
    assert finished.returncode == 0, finished.stdout
    assert "can-bus-bms still owns the bus" in finished.stdout


def test_feature_enabled_without_a_handoff_since_boot_is_informational(tmp_path):
    # The reference GX: the marker exists, the boot handoff failed because
    # VE.Bus was late, and the stock driver keeps sending the keepalive. That
    # is safe and expected, so it must not warn on every run.
    _device(
        tmp_path,
        values=VALUES
        + "/Diagnostics/CanTx/FeatureEnabled=1\n"
        + "/Diagnostics/CanTx/Armed=0\n"
        + "/Diagnostics/CanTx/Owner=0\n"
        + "/Diagnostics/CanTx/StockDriverRunning=1\n",
        handoff="no VE.Bus service found on D-Bus\n",
        can_tx=True,
    )
    finished = _run(tmp_path)
    assert finished.returncode == 0, finished.stdout
    assert "handoff has not run since boot" in finished.stdout
    assert "[WARN] CAN TX" not in finished.stdout
    assert "handoff failed at boot" not in finished.stdout


def test_a_failed_handoff_is_history_when_the_driver_owns_the_bus_now(tmp_path):
    # The boot-handoff log has no timestamps: a failure there is only news when
    # the live CanTx state says the driver does not own the bus.
    _device(
        tmp_path,
        values=VALUES
        + "/Diagnostics/CanTx/FeatureEnabled=1\n"
        + "/Diagnostics/CanTx/Armed=1\n"
        + "/Diagnostics/CanTx/Owner=1\n",
        handoff="no VE.Bus service found on D-Bus; set VEBUS_SERVICE in /data/deye-virtual-battery/config\n",
        can_tx=True,
    )
    finished = _run(tmp_path)
    assert finished.returncode == 0, finished.stdout
    assert "stale log line" in finished.stdout
    assert "handoff failed at boot" not in finished.stdout


def test_a_failed_handoff_without_ownership_points_at_the_handoff_tool(tmp_path):
    _device(
        tmp_path,
        values=VALUES
        + "/Diagnostics/CanTx/FeatureEnabled=1\n"
        + "/Diagnostics/CanTx/Armed=1\n"
        + "/Diagnostics/CanTx/Owner=0\n",
        handoff="no VE.Bus service found on D-Bus; set VEBUS_SERVICE in /data/deye-virtual-battery/config\n",
        can_tx=True,
    )
    finished = _run(tmp_path)
    assert finished.returncode == 0, finished.stdout
    assert "handoff-can-owner" in finished.stdout


def test_a_renamed_service_from_the_config_is_followed(tmp_path):
    _device(tmp_path, config="SERVICE_NAME=com.victronenergy.battery.custom\nCAN_INTERFACE=can1\n")
    finished = _run(
        tmp_path, EXPECT_SERVICE="com.victronenergy.battery.custom", STUB_CAN="can1: <NOARP,UP,LOWER_UP> bitrate 500000"
    )
    assert finished.returncode == 0, finished.stdout + finished.stderr
    assert "CAN_INTERFACE=can1" in finished.stdout


def test_an_unknown_argument_is_refused(tmp_path):
    _device(tmp_path)
    finished = _run(tmp_path, "--feild")
    # 64, not 2: the exit code is "number of failed checks", so a usage
    # error must not be mistakable for "two checks failed".
    assert finished.returncode == 64
    assert "unknown argument" in finished.stderr


def test_a_service_pending_stop_fails(tmp_path):
    # "up (pid 99) 400 seconds, want down" is a pending 'svc -d', not health.
    _device(tmp_path)
    finished = _run(
        tmp_path,
        STUB_SVSTAT="link: up (pid 99) 400 seconds, want down",
    )
    assert finished.returncode == 1
    assert "wants down" in finished.stdout
    assert "SAFE STATE" not in finished.stdout


def test_packs_online_outside_the_bank_fails(tmp_path):
    values = VALUES.replace(
        "/Diagnostics/Bank/PacksOnline=2", "/Diagnostics/Bank/PacksOnline=3"
    )
    _device(tmp_path, values=values)
    finished = _run(tmp_path)
    assert finished.returncode == 1
    assert "outside 1..packsInBank" in finished.stdout


def test_a_busybox_ip_without_details_still_verifies_the_interface(tmp_path):
    # BusyBox ip rejects -details outright; the interface must not be
    # reported missing because the richer listing is unavailable.
    _device(tmp_path)
    stub = tmp_path / "bin" / "ip"
    stub.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-details" ]; then\n'
        "    echo \"ip: unsupported option '-details'\" >&2\n"
        "    exit 1\n"
        "fi\n"
        "echo '5: can0: <NOARP,UP,LOWER_UP> mtu 16 qdisc pfifo_fast state UNKNOWN'\n"
    )
    stub.chmod(0o755)
    finished = _run(tmp_path)
    assert finished.returncode == 0, finished.stdout
    assert "exists and is up" in finished.stdout
    assert "bitrate not reported" in finished.stdout
