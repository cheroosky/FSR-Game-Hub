"""Small, comment-preserving edits to OptiScaler 0.9 configuration."""

from __future__ import annotations

import re


FRAME_MODES = ("Game default", "Off", "Experimental FSR FG")
FSR_PRESETS = {
    "Game default": "auto",
    "Native AA": "0",
    "Quality": "1",
    "Balanced": "2",
    "Performance": "3",
    "Ultra Performance": "5",
}


def _set_key(text: str, section: str, key: str, value: str) -> str:
    lines = text.splitlines(keepends=True)
    current = ""
    found = 0
    for index, line in enumerate(lines):
        section_match = re.match(r"^\s*\[([^]]+)\]\s*$", line.rstrip("\r\n"))
        if section_match:
            current = section_match.group(1)
            continue
        if current != section:
            continue
        key_match = re.match(rf"^(\s*{re.escape(key)}\s*=)[^\r\n]*(\r?\n?)$", line)
        if key_match:
            lines[index] = f"{key_match.group(1)}{value}{key_match.group(2)}"
            found += 1
    if found != 1:
        raise ValueError(f"Expected exactly one [{section}] {key} setting; found {found}")
    return "".join(lines)


def apply_profile(
    original: str,
    *,
    fsr4: bool,
    frame_mode: str,
    watermark: bool,
    dlss_inputs: bool,
    fsr_preset: str = "Game default",
) -> str:
    """Edit known 0.9 keys and leave every unrelated setting/comment intact."""
    if frame_mode not in FRAME_MODES:
        raise ValueError(f"Unknown frame generation mode: {frame_mode}")
    if fsr_preset not in FSR_PRESETS:
        raise ValueError(f"Unknown FSR 4 preset: {fsr_preset}")
    values = [
        ("FSR", "Fsr4Update", "true" if fsr4 else "false"),
        ("FSR", "Fsr4Preset", FSR_PRESETS[fsr_preset]),
        ("FSR", "Fsr4EnableWatermark", "true" if watermark else "false"),
        ("Spoofing", "Dxgi", "auto" if dlss_inputs else "false"),
    ]
    if frame_mode == "Game default":
        values.extend((("FrameGen", "Enabled", "auto"), ("FrameGen", "FGInput", "auto"), ("FrameGen", "FGOutput", "auto")))
    elif frame_mode == "Off":
        values.extend((("FrameGen", "Enabled", "false"), ("FrameGen", "FGInput", "auto"), ("FrameGen", "FGOutput", "auto")))
    else:
        values.extend((("FrameGen", "Enabled", "true"), ("FrameGen", "FGInput", "upscaler"), ("FrameGen", "FGOutput", "fsrfg")))
    updated = original
    for section, key, value in values:
        updated = _set_key(updated, section, key, value)
    return updated


def read_profile(text: str) -> dict[str, object]:
    """Read the hub's controls from a game's OptiScaler.ini."""
    values: dict[tuple[str, str], str] = {}
    section = ""
    for line in text.splitlines():
        match = re.match(r"^\s*\[([^]]+)\]\s*$", line)
        if match:
            section = match.group(1)
            continue
        match = re.match(r"^\s*([^;#=\s]+)\s*=\s*([^;#\s]+)", line)
        if match:
            values[(section, match.group(1))] = match.group(2).lower()
    get = lambda sec, key: values.get((sec, key), "auto")
    enabled = get("FrameGen", "Enabled")
    frame_mode = "Off" if enabled == "false" else "Game default"
    if enabled == "true" and get("FrameGen", "FGInput") == "upscaler" and get("FrameGen", "FGOutput") == "fsrfg":
        frame_mode = "Experimental FSR FG"
    return {
        "fsr4": get("FSR", "Fsr4Update") != "false",
        "fsr_preset": next((name for name, value in FSR_PRESETS.items() if get("FSR", "Fsr4Preset") == value), "Game default"),
        "frame_mode": frame_mode,
        "watermark": get("FSR", "Fsr4EnableWatermark") == "true",
        "dlss_inputs": get("Spoofing", "Dxgi") != "false",
    }
