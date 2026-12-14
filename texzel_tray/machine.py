"""What this computer is, for the Devices page: its system ("Linux 7.3", "Windows 11", "macOS 15.1") and whether it is a laptop or a desktop."""

from __future__ import annotations

import ctypes
import platform
import subprocess
import sys
from importlib import metadata
from pathlib import Path

def _installed_version() -> str:
    """The version of the installed package, so an updated install reports its own."""
    try:
        return metadata.version("texzel-tray")
    except metadata.PackageNotFoundError:
        return "0.0.0"


APP_VERSION = _installed_version()

# SMBIOS chassis types that are portable: portable, laptop, notebook, handheld, sub notebook, tablet, convertible, detachable
_PORTABLE = {8, 9, 10, 11, 14, 30, 31, 32}


def system_name() -> str:
    if sys.platform == "win32":
        return f"Windows {platform.release()}"
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}".strip()
    return f"Linux {platform.release().split('-')[0]}"


def _linux_form() -> str:
    try:
        if int(Path("/sys/class/dmi/id/chassis_type").read_text().strip()) in _PORTABLE:
            return "laptop"
    except (OSError, ValueError):
        pass
    try:
        if any(p.name.startswith("BAT") for p in Path("/sys/class/power_supply").iterdir()):
            return "laptop"
    except OSError:
        pass
    return "desktop"


def _windows_form() -> str:
    class Status(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]

    s = Status()
    if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)) and s.BatteryFlag != 128:  # 128: no system battery
        return "laptop"
    return "desktop"


def _mac_form() -> str:
    try:
        out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return "laptop"
    return "laptop" if "InternalBattery" in out else "desktop"


def form() -> str:
    """`laptop` when the machine has a battery or a portable chassis, else `desktop`."""
    try:
        if sys.platform == "win32":
            return _windows_form()
        if sys.platform == "darwin":
            return _mac_form()
        return _linux_form()
    except Exception:
        return "laptop"


def hostname() -> str:
    return platform.node().split(".")[0][:40] or "Computer"
