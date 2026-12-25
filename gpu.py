"""Live Radeon readings, and the power limit through LACT."""

from __future__ import annotations

import json
from pathlib import Path
import re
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
               "mem_clock": number(h / "freq2_input", 1e6), "voltage": number(h / "in0_input"),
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


class Cpu:
    """Processor readings."""

    def __init__(self) -> None:
        self.last = (0, 0)
        sensors = [p.parent for p in Path("/sys/class/hwmon").glob("hwmon*/name") if p.read_text().strip() in ("k10temp", "zenpower")]
        self.temp = sensors[0] / "temp1_input" if sensors else Path("/none")
        self.clocks = sorted(Path("/sys/devices/system/cpu/cpufreq").glob("policy*/scaling_cur_freq"))
        try:
            self.name = re.search(r"model name\s*: (.+)", Path("/proc/cpuinfo").read_text())[1]
        except (OSError, TypeError):
            self.name = "Processor"

    def read(self) -> dict[str, float]:
        out = {}
        try:
            t = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:9]]
            total, idle = sum(t), t[3] + t[4]
            if total > self.last[0]:
                out["cpu"] = 100 * (1 - (idle - self.last[1]) / (total - self.last[0]))
            self.last = (total, idle)
            mem = dict(re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", Path("/proc/meminfo").read_text(), re.M))
            out["ram_total"] = int(mem["MemTotal"]) / 1024 ** 2
            out["ram"] = out["ram_total"] - int(mem["MemAvailable"]) / 1024 ** 2
        except (OSError, ValueError, KeyError):
            pass
        out["cpu_temp"] = number(self.temp, 1000)
        out["cpu_clock"] = max((number(c, 1e6) or 0 for c in self.clocks), default=0) or None
        return {k: v for k, v in out.items() if v is not None}


def aod_driver(sys_root: Path = Path("/sys")) -> bool:
    """Whether the kernel has AMD's AOD driver, which is what PPT, TDC and EDC limits need on Linux."""
    if (sys_root / "module/amd_aod").exists():
        return True
    return any("aod" in p.name.casefold() for bus in ("wmi", "platform") for p in (sys_root / "bus" / bus / "drivers").glob("*"))


class Tuning:
    """The graphics card's tuning, all through LACT. A change goes back by itself unless keep() follows.

    Values: power (W), clock and voltage (offsets in MHz and mV), memory (MHz), fan_temp (°C), fan_speed (RPM), zero_rpm (on/off).
    """
    CLOCKS = ("min_core_clock", "min_memory_clock", "min_voltage", "max_core_clock", "max_memory_clock", "max_voltage",
              "gpu_clock_offsets", "mem_clock_offsets", "gpu_vf_curve", "mem_vf_curve", "voltage_offset", "voltage_boost")
    FAN = {"fan_temp": ("target_temp", "target_temperature"), "fan_speed": ("acoustic_target", "acoustic_target")}

    def __init__(self, path: Path = LACT) -> None:
        self.path = path
        cards = [d for d in lact("list_devices", path) if d.get("device_type") == "Dedicated"]
        if len(cards) != 1:
            raise LactError("Tuning needs exactly one graphics card.")
        self.id, self.name = cards[0]["id"], cards[0]["name"]

    def config(self) -> dict:
        return lact("get_gpu_config", self.path, id=self.id) or {}

    def read(self) -> tuple[dict, dict, dict]:
        """Current values, the allowed range of each, and the normal value where the card tells it."""
        stats, conf = lact("device_stats", self.path, id=self.id), self.config()
        now, room, normal = {}, {}, {}
        p = stats.get("power") or {}
        if None not in (p.get("cap_current"), p.get("cap_min"), p.get("cap_max")):
            now["power"], room["power"], normal["power"] = p["cap_current"], (p["cap_min"], p["cap_max"]), p.get("cap_default")
        try:
            table = lact("device_clocks_info", self.path, id=self.id)["table"]["value"]["data"]
        except (LactError, KeyError, TypeError):
            table = {}
        od = table.get("od_range") or {}

        def add(key, value, limits):
            if limits and limits.get("min") is not None and limits.get("max") is not None:
                now[key], room[key] = value or 0, (limits["min"], limits["max"])
        add("clock", table.get("sclk_offset"), od.get("sclk_offset"))
        add("voltage", table.get("voltage_offset"), od.get("voltage_offset"))
        normal.update({k: 0 for k in ("clock", "voltage") if k in now})
        add("memory", (table.get("current_mclk_range") or {}).get("max"), od.get("mclk"))
        if "memory" in now:         # below the normal speed is never useful, and LACT doesn't say what normal is
            top = room["memory"][1]
            room["memory"] = (round(top * .8) if conf.get("max_memory_clock") else min(now["memory"], top), top)
        fan = stats.get("fan") or {}
        if not fan.get("control_enabled"):
            for key, (name, _) in self.FAN.items():
                f = (fan.get("pmfw_info") or {}).get(name)
                if f and f.get("allowed_range"):
                    now[key], room[key] = f["current"], tuple(f["allowed_range"])
            zero = (fan.get("pmfw_info") or {}).get("zero_rpm_enable")
            if zero is not None:
                now["zero_rpm"], room["zero_rpm"] = bool(zero), (False, True)
        self.custom = [k for k in self.CLOCKS if conf.get(k)] + (["fan"] if conf.get("pmfw_options") or conf.get("fan_control_enabled") else [])
        return now, room, normal

    def apply(self, changes: dict) -> int:
        """Try new values and leave every other setting as it is. Returns the seconds until they go back by themselves."""
        now, room, _ = self.read()
        conf = self.config()
        for key, value in changes.items():
            if key not in room:
                raise LactError("This card can't change that.")
            low, high = room[key]
            if not low <= value <= high:
                raise LactError(f"Choose between {low:.0f} and {high:.0f}.")
            if key == "power":
                conf["power_cap"] = float(value)
            elif key == "clock":
                conf["gpu_clock_offsets"] = {**conf.get("gpu_clock_offsets", {}), "0": int(value)}
            elif key == "voltage":
                conf["voltage_offset"] = int(value)
            elif key == "memory":
                conf["max_memory_clock"] = int(value)
            elif key == "zero_rpm":
                conf.setdefault("pmfw_options", {})["zero_rpm"] = bool(value)
            else:
                conf.setdefault("pmfw_options", {})[self.FAN[key][1]] = int(value)
        return self._send(conf)

    def factory(self) -> int:
        """Everything back to how the card left the factory."""
        conf = self.config()
        if conf.get("pmfw_options"):
            lact("reset_pmfw", self.path, id=self.id)       # the card has to be told to forget its fan settings
            self.keep()
        for key in (*self.CLOCKS, "power_cap", "pmfw_options"):
            conf.pop(key, None)
        return self._send(conf)

    def _send(self, conf: dict) -> int:
        conf.setdefault("fan_control_enabled", False)
        seconds = lact("set_gpu_config", self.path, id=self.id, config=conf)
        return seconds if type(seconds) is int and seconds > 0 else 5

    def keep(self) -> None:
        lact("confirm_pending_config", self.path, command="confirm")

    def undo(self) -> None:
        lact("confirm_pending_config", self.path, command="revert")
