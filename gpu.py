"""Live Radeon readings, and the power limit through LACT."""

from __future__ import annotations

import json
from pathlib import Path
import socket

LACT = Path("/run/lactd.sock")


def number(path: Path, scale: float = 1) -> float | None:
    try:
        return int(path.read_text()) / scale
    except (OSError, ValueError):
        return None


class Gpu:
    """The AMD card with the most memory, which is the one games use."""

    def __init__(self, drm: Path = Path("/sys/class/drm")) -> None:
        cards = [(number(p / "device/mem_info_vram_total") or 0, p / "device") for p in drm.glob("card*") if p.name[4:].isdigit()]
        size, self.dir = max(cards, key=lambda c: c[0], default=(0, None))
        if not size:
            self.dir = None
        self.hwmon = next(iter(sorted(self.dir.glob("hwmon/hwmon*"))), None) if self.dir else None

    def read(self) -> dict[str, float]:
        if not self.dir:
            return {}
        h = self.hwmon or self.dir
        gb = 1024 ** 3
        temps = {}
        for label in h.glob("temp*_label"):
            try:
                temps[label.read_text().strip()] = number(h / label.name.replace("_label", "_input"), 1000)
            except OSError:
                pass
        power = number(h / "power1_average", 1e6)
        out = {"load": number(self.dir / "gpu_busy_percent"), "temp": temps.get("edge", number(h / "temp1_input", 1000)),
               "hotspot": temps.get("junction"), "power": power if power is not None else number(h / "power1_input", 1e6),
               "clock": number(h / "freq1_input", 1e6), "fan": number(h / "fan1_input"),
               "vram": number(self.dir / "mem_info_vram_used", gb), "vram_total": number(self.dir / "mem_info_vram_total", gb)}
        return {k: v for k, v in out.items() if v is not None}


class LactError(Exception):
    pass


def lact(command: str, path: Path = LACT, /, **args):
    message = {"command": command}
    if args:
        message["args"] = args
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(4)
            s.connect(str(path))
            s.sendall(json.dumps(message).encode() + b"\n")
            with s.makefile() as f:
                reply = json.loads(f.readline())
    except (OSError, ValueError) as e:
        raise LactError("LACT is not answering.") from e
    if reply.get("status") != "ok":
        raise LactError(str((reply.get("data") or {}).get("description", "LACT refused the change.")))
    return reply.get("data")


class Power:
    """The card's power limit. LACT undoes a change by itself unless it is confirmed."""

    def __init__(self, path: Path = LACT) -> None:
        self.path = path
        cards = [d for d in lact("list_devices", path) if d.get("device_type") == "Dedicated"]
        if len(cards) != 1:
            raise LactError("The power limit needs exactly one graphics card.")
        self.id, self.name = cards[0]["id"], cards[0]["name"]

    def limits(self) -> dict[str, float]:
        p = lact("device_stats", self.path, id=self.id)["power"]
        try:
            return {"now": p["cap_current"], "min": p["cap_min"], "max": p["cap_max"], "normal": p["cap_default"]}
        except KeyError as e:
            raise LactError("This card's power limit can't be changed.") from e

    def set(self, watts: float) -> int:
        """Try a new limit. Returns how many seconds LACT waits for keep() before it goes back."""
        room = self.limits()
        if not room["min"] <= watts <= room["max"]:
            raise LactError(f"Choose between {room['min']:.0f} and {room['max']:.0f} W.")
        seconds = lact("set_power_cap", self.path, id=self.id, cap=float(watts))
        return seconds if type(seconds) is int and seconds > 0 else 5

    def keep(self) -> None:
        lact("confirm_pending_config", self.path, command="confirm")

    def undo(self) -> None:
        lact("confirm_pending_config", self.path, command="revert")
