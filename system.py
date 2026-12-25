"""The screen (through KDE), the Serana clip recorder, the microphone's noise filter, and the processor's power mode."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess


def run(*command: str, timeout=8) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("QT_")}     # this app's Qt settings break KDE's tools
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=True, env=env).stdout
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"{command[0]} did not work.") from e


class Screen:
    """The main screen. Every change is one kscreen-doctor call."""
    VRR = {"Off": "never", "Always": "always", "Automatic": "automatic"}

    def __init__(self) -> None:
        self.read()

    def read(self) -> None:
        screens = [o for o in json.loads(run("kscreen-doctor", "-j"))["outputs"] if o.get("enabled") and o.get("connected")]
        if not screens:
            raise RuntimeError("No screen was found.")
        self.info = min(screens, key=lambda o: o.get("priority") or 99)
        self.name = self.info["name"]
        self.modes = {m["id"]: (m["size"]["width"], m["size"]["height"], m["refreshRate"]) for m in self.info["modes"]}
        self.now = self.modes[self.info["currentModeId"]]

    def sizes(self) -> list[tuple[int, int]]:
        return sorted({m[:2] for m in self.modes.values()}, reverse=True)

    def rates(self, size: tuple[int, int]) -> list[float]:
        """Refresh rates for a size. Near twins such as 60.00 and 59.95 are shown once."""
        best = {}
        for w, h, rate in sorted(self.modes.values()):
            if (w, h) == size:
                best[round(rate)] = rate
        return sorted(best.values(), reverse=True)

    def mode_id(self, size: tuple[int, int], rate: float) -> str:
        return next(i for i, m in self.modes.items() if m == (*size, rate))

    def set(self, setting: str, value) -> None:
        run("kscreen-doctor", f"output.{self.name}.{setting}.{value}")


class Recorder:
    """Serana, the clip recorder. It is its own app; this shows and changes its settings."""
    UNIT = "cliploop.service"
    LENGTHS = {"1 minute": 60, "2 minutes": 120, "5 minutes": 300, "10 minutes": 600, "20 minutes": 1200}

    def __init__(self, config: Path | None = None) -> None:
        self.path = config or Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "cliploop/config.json"
        self.command = shutil.which("clipping") or shutil.which("clipping", path=str(Path.home() / ".local/bin")) or ""

    @property
    def installed(self) -> bool:
        return bool(self.command) and self.path.is_file()

    def running(self) -> bool:
        return subprocess.run(["systemctl", "--user", "is-active", "-q", self.UNIT]).returncode == 0

    def switch(self, on: bool) -> None:
        run("systemctl", "--user", "start" if on else "stop", self.UNIT, timeout=30)

    def settings(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        return {"buffer_seconds": 600, "bitrate_kbps": 8000, "resolution": "1920x1080", "fps": 60, "wake_enabled": True, **data}

    def save(self, changes: dict) -> None:
        data = json.loads(self.path.read_text())        # an unreadable file is never replaced
        data.update(changes)
        tmp = self.path.with_name("config.json.hub")
        tmp.write_text(json.dumps(data, indent=2) + "\n")
        shutil.copymode(self.path, tmp)
        tmp.replace(self.path)
        if self.running():
            run("systemctl", "--user", "restart", self.UNIT, timeout=30)


class NoiseFilter:
    """A second, cleaned microphone made with RNNoise, a small open source voice network. The real microphone and the default
    microphone stay as they are; the user picks the new one in Discord or a game."""

    UNIT, NODE = "fsr-game-hub-noise.service", "fsr_game_hub_clean_mic"
    PLUGIN = "librnnoise_ladspa.so"
    PLACES = (str(Path(__file__).resolve().parent / "native/build/rnnoise-ladspa/lib/ladspa"), "/usr/lib/ladspa", "/usr/lib64/ladspa", "/usr/lib/x86_64-linux-gnu/ladspa", "/run/current-system/sw/lib/ladspa")

    def __init__(self, config: Path | None = None, units: Path | None = None) -> None:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        self.config = config or base / "fsr-game-hub/noise.conf"
        self.unit = (units or base / "systemd/user") / self.UNIT

    def plugin(self) -> str:
        places = [p for p in (os.environ.get("FSR_GAME_HUB_RNNOISE"), *os.environ.get("LADSPA_PATH", "").split(":"), *self.PLACES) if p]
        return next((str(f) for p in places if (f := Path(p) / self.PLUGIN).is_file()), "")

    def microphones(self) -> dict[str, str]:
        """name -> what to call it. Only real ones: cleaning an already cleaned microphone makes voices worse."""
        out = {}
        for o in json.loads(run("pw-dump")):
            p = (o.get("info") or {}).get("props") or {}
            name = str(p.get("node.name", ""))
            if p.get("media.class") == "Audio/Source" and p.get("device.id") is not None and name != self.NODE:
                out[name] = str(p.get("node.description") or name)
        return out

    def running(self) -> bool:
        try:
            return run("systemctl", "--user", "is-active", self.UNIT).strip() == "active"
        except RuntimeError:
            return False

    def microphone(self) -> str:
        try:
            first = self.config.read_text().splitlines()[0]
        except (OSError, IndexError):
            return ""
        return json.loads(first[2:]) if first.startswith('# "') else ""

    def text(self, microphone: str) -> str:
        q = json.dumps
        return f"""# {q(microphone)}
context.properties = {{ log.level = 0 }}
context.spa-libs = {{ audio.convert.* = audioconvert/libspa-audioconvert  support.* = support/libspa-support }}
context.modules = [
  {{ name = libpipewire-module-rt  flags = [ ifexists nofail ] }}
  {{ name = libpipewire-module-protocol-native }}
  {{ name = libpipewire-module-client-node }}
  {{ name = libpipewire-module-adapter }}
  {{ name = libpipewire-module-filter-chain
    args = {{
      node.description = "Noise Suppressed Mic"
      audio.rate = 48000
      audio.channels = 1
      audio.position = [ MONO ]
      filter.graph = {{ nodes = [ {{
        type = ladspa  name = rnnoise  label = noise_suppressor_mono
        plugin = {q(self.plugin())}
        control = {{ "VAD Threshold (%)" = 50.0  "VAD Grace Period (ms)" = 300  "Retroactive VAD Grace (ms)" = 30 }}
      }} ] }}
      capture.props = {{
        node.name = "{self.NODE}_input"
        target.object = {q(microphone)}
        node.passive = true
        node.dont-fallback = true
        node.linger = true
      }}
      playback.props = {{
        node.name = "{self.NODE}"
        node.description = "Noise Suppressed Mic"
        media.class = Audio/Source
        priority.session = 100
      }}
    }}
  }}
]
"""

    def on(self, microphone: str) -> None:
        if not self.plugin():
            raise RuntimeError("RNNoise is not installed.")
        program = shutil.which("pipewire")
        if not program:
            raise RuntimeError("PipeWire was not found.")
        for path, text in ((self.config, self.text(microphone)), (self.unit, f"""[Unit]
Description=FSR Game Hub: noise suppressed microphone
After=pipewire.service
PartOf=pipewire.service

[Service]
ExecStart={program} -c "{self.config}"
Restart=on-failure
RestartSec=3

[Install]
WantedBy=pipewire.service
""")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        run("systemctl", "--user", "daemon-reload")
        run("systemctl", "--user", "enable", self.UNIT)
        run("systemctl", "--user", "restart", self.UNIT)

    def off(self) -> None:
        run("systemctl", "--user", "disable", "--now", self.UNIT)


class CpuMode:
    MODES = {"Eco": "power-saver", "Balanced": "balanced", "Performance": "performance"}

    @staticmethod
    def get() -> str:
        try:
            now = run("powerprofilesctl", "get").strip()
        except RuntimeError:
            return ""
        return next((k for k, v in CpuMode.MODES.items() if v == now), "")

    @staticmethod
    def set(name: str) -> None:
        run("powerprofilesctl", "set", CpuMode.MODES[name])


def shader_caches() -> list[Path]:
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return [p for n in ("mesa_shader_cache", "mesa_shader_cache_db", "radv_builtin_shaders") if (p := base / n).is_dir() and not p.is_symlink()]
