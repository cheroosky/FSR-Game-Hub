"""The hub's own programs: the layer that goes between a game and the screen, and the test lab. Built from native/ with make."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

BUILD = Path(os.environ.get("FSR_GAME_HUB_NATIVE") or Path(__file__).resolve().parent / "native/build")
LAYER = BUILD / "libfsr-game-hub.so"
LAB = BUILD / "fgh-lab"


def ready() -> bool:
    return LAYER.is_file()


def layer_file() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return base / "vulkan/implicit_layer.d/fsr-game-hub.json"


def register() -> bool:
    """Tell Vulkan where the layer is. It does nothing in any program until FGH_LAYER=1 is set for it.
    It has to be in this folder because Steam's container for games looks there."""
    if not ready():
        return False
    data = {"file_format_version": "1.2.1", "layer": {
        "name": "VK_LAYER_FGH", "type": "GLOBAL", "library_path": str(LAYER), "library_arch": "64", "api_version": "1.4.0",
        "implementation_version": "1", "description": "FSR Game Hub: frame generation, Anti-Lag and Boost",
        "functions": {"vkNegotiateLoaderLayerInterfaceVersion": "vkNegotiateLoaderLayerInterfaceVersion"},
        "enable_environment": {"FGH_LAYER": "1"}, "disable_environment": {"DISABLE_FGH_LAYER": "1"}}}
    text, at = json.dumps(data, indent=1) + "\n", layer_file()
    try:
        if at.is_file() and at.read_text() == text:
            return True
        at.parent.mkdir(parents=True, exist_ok=True)
        tmp = at.with_suffix(".new")
        tmp.write_text(text)
        tmp.replace(at)
        return True
    except OSError:
        return False


def layer_env(frame_gen: bool, anti_lag: int, boost: bool) -> dict[str, str]:
    if not (frame_gen or anti_lag or boost) or not register():
        return {}
    out = {"FGH_LAYER": "1"}
    if frame_gen:
        out |= {"FGH_FRAME_GEN": "1", "DISABLE_LSFGVK": "1", "DISABLE_AFMF": "1"}      # two of these at once would fight
    if anti_lag:
        out["FGH_ANTI_LAG"] = str(anti_lag)
    if boost:
        out["FGH_BOOST"] = "1"
    return out


def lab_command(seconds: int) -> list[str]:
    """The stress test, or nothing if it isn't built."""
    nice = shutil.which("nice")
    return ([nice] if nice else []) + [str(LAB), "stress", str(seconds)] if LAB.is_file() else []
