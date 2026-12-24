"""Read-only detection of the proposed AMD Ryzen AOD kernel driver."""

from pathlib import Path


def aod_driver_available(sys_root: Path = Path("/sys")) -> bool:
    """Return whether a kernel AOD driver is registered.

    The AOD sysfs tuning ABI is still under review, so this deliberately
    does not guess control paths or write firmware settings.
    """
    if (sys_root / "module/amd_aod").exists():
        return True
    for bus in ("wmi", "platform"):
        drivers = sys_root / "bus" / bus / "drivers"
        try:
            if any("aod" in path.name.casefold() for path in drivers.iterdir()):
                return True
        except OSError:
            pass
    return False


def aod_status_text(available: bool) -> str:
    if available:
        return ("AMD Ryzen AOD driver detected. It exposes CPU power and current "
                "limits through the kernel; Game Hub does not change firmware settings.")
    return ("AMD Ryzen AOD CPU tuning is unavailable on this kernel. AMD's proposed "
            "driver is under review; PPT, TDC and EDC controls cannot be applied here.")
