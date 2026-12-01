"""The GX console tools parse as POSIX sh and as BusyBox ash.

The scripts under ``DeyePackInfo/`` run on live GX hardware, where
``/bin/sh`` is BusyBox ash — the same contract the installer scripts are
held to (a bashism that dash tolerates is not enough of a check).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CONSOLE_TOOLS = [
    "DeyePackInfo/pack-info.sh",
    "DeyePackInfo/verify.sh",
    "DeyePackInfo/gx-info.sh",
]


@pytest.mark.parametrize("name", CONSOLE_TOOLS)
def test_console_tool_parses_as_posix_shell(name: str):
    subprocess.run(["sh", "-n", str(ROOT / name)], check=True)


@pytest.mark.parametrize("name", CONSOLE_TOOLS)
def test_console_tool_parses_as_busybox_ash(name: str):
    busybox = shutil.which("busybox")
    if busybox is None:
        pytest.skip("busybox is not installed")
    subprocess.run([busybox, "sh", "-n", str(ROOT / name)], check=True)
