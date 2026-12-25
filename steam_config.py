"""Careful edits to Steam's own settings files: only while Steam is closed, always with a backup, one value at a time."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import time

import hub_core as core

SHIM = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "fsr-game-hub/run"
BACKUPS = SHIM.parent / "steam-backups"
_TOKEN = re.compile(r'"((?:\\.|[^"\\])*)"|([{}])|//[^\n]*')


class SteamError(Exception):
    pass


def quote(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def unquote(s: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), s)


def _find(text: str, path: list[str]):
    """Where a value is, or where its deepest existing parent ends: (found, start, end, matched levels)."""
    stack: list[str] = []
    key = None
    best = None         # the closing brace of the deepest matching block, and how deep it is
    want = [p.casefold() for p in path]
    for m in _TOKEN.finditer(text):
        if m[2] == "{":
            if key is None:
                raise SteamError("Steam's settings file has an unexpected layout.")
            stack.append(key)
            key = None
        elif m[2] == "}":
            if not stack:
                raise SteamError("Steam's settings file has an unexpected layout.")
            if stack == want[:len(stack)] and (best is None or len(stack) > best[1]):
                best = (m.start(), len(stack))
            stack.pop()
        elif m[1] is not None:
            if key is None:
                key = unquote(m[1]).casefold()
            else:
                if [*stack, key] == want:
                    return True, m.start(), m.end(), len(want)
                key = None
    if stack or best is None:
        raise SteamError("Steam's settings file has an unexpected layout.")
    return False, best[0], best[0], best[1]


def get_value(text: str, path: list[str]) -> str:
    found, start, end, _ = _find(text, path)
    return unquote(text[start + 1:end - 1]) if found else ""


def set_value(text: str, path: list[str], value: str) -> str:
    found, start, end, depth = _find(text, path)
    if found:
        new = text[:start] + f'"{quote(value)}"' + text[end:]
    else:
        line = text.rfind("\n", 0, start) + 1       # insert whole lines before the closing brace
        missing, out = path[depth:], ""
        for i, name in enumerate(missing[:-1]):
            tab = "\t" * (depth + i)
            out += f'{tab}"{quote(name)}"\n{tab}{{\n'
        out += "\t" * (len(path) - 1) + f'"{quote(missing[-1])}"\t\t"{quote(value)}"\n'
        for i in reversed(range(len(missing) - 1)):
            out += "\t" * (depth + i) + "}\n"
        new = text[:line] + out + text[line:] if not text[line:start].strip() else text[:start] + "\n" + out + text[start:]
    _check(text, new, path, value)
    return new


def _flat(node: dict, at: tuple = ()) -> dict:
    out = {}
    for k, v in node.items():
        here = (*at, k.casefold())
        out.update(_flat(v, here) if isinstance(v, dict) else {here: v})
    return out


def _check(old: str, new: str, path: list[str], value: str) -> None:
    """Read the result back: exactly this one value may differ."""
    a, b = _flat(core.parse_vdf(old)), _flat(core.parse_vdf(new))
    key = tuple(p.casefold() for p in path)
    if b.pop(key, None) is None or get_value(new, path) != value:
        raise SteamError("The change to Steam's settings could not be verified, so nothing was saved.")
    a.pop(key, None)
    if a != b:
        raise SteamError("The change to Steam's settings would have touched something else, so nothing was saved.")


# ------------------------------------------------------------------ launch options

def is_hooked(options: str) -> bool:
    return str(SHIM) in options


def hook(options: str) -> str:
    """Put the hub's launcher right before the game and keep everything the person already had."""
    if is_hooked(options):
        return options
    if "%command%" in options:
        return options.replace("%command%", f'"{SHIM}" %command%', 1)
    return f'"{SHIM}" %command% {options}'.strip()


def unhook(options: str) -> str:
    out = options.replace(f'"{SHIM}" ', "")
    return "" if out.strip() == "%command%" else out


def install_shim(app_dir: Path) -> None:
    """A tiny script Steam starts. If the hub is moved or breaks, it simply starts the game."""
    SHIM.parent.mkdir(parents=True, exist_ok=True)
    launcher = str(app_dir / "launch.py").replace("'", "'\\''")
    SHIM.write_text(f"""#!/bin/sh
# FSR Game Hub: applies a game's settings, then starts it.
launcher='{launcher}'
for python in python3 /run/current-system/sw/bin/python3 /usr/bin/python3; do
  if command -v "$python" >/dev/null 2>&1; then
    if plan=$(env -u LD_PRELOAD -u LD_LIBRARY_PATH -u PYTHONHOME -u PYTHONPATH "$python" -B "$launcher" "$@" 2>/dev/null); then
      eval "$plan"
      break
    fi
  fi
done
exec "$@"
""")
    SHIM.chmod(0o755)


# ------------------------------------------------------------------ Steam itself

class Steam:
    def __init__(self, root: Path) -> None:
        self.root = root

    @property
    def config(self) -> Path:
        return self.root / "config/config.vdf"

    def user_config(self) -> Path | None:
        """The settings of whoever used Steam last."""
        found = [p for p in self.root.glob("userdata/*/config/localconfig.vdf") if p.parts[-3] not in ("0", "anonymous")]
        return max(found, key=lambda p: p.stat().st_mtime, default=None)

    @staticmethod
    def _options_path(text: str, app_id: str) -> list[str]:
        return ["UserLocalConfigStore", "Software", "Valve", "Steam", "apps", app_id, "LaunchOptions"]

    @staticmethod
    def _tool_path(app_id: str) -> list[str]:
        return ["InstallConfigStore", "Software", "Valve", "Steam", "CompatToolMapping", app_id]

    def options(self, app_ids: list[str]) -> dict[str, str]:
        path = self.user_config()
        if path is None:
            return {}
        apps = core.load_vdf_file(path)
        for key in ("UserLocalConfigStore", "Software", "Valve", "Steam", "apps"):
            apps = next((v for k, v in apps.items() if k.casefold() == key.casefold() and isinstance(v, dict)), {})
        return {i: next((v for k, v in (apps.get(i) or {}).items() if k.casefold() == "launchoptions"), "") for i in app_ids}

    def played(self) -> dict[str, tuple[int, int]]:
        """When each game was last played, and for how many minutes in total."""
        path = self.user_config()
        try:
            node = core.load_vdf_file(path) if path else {}
        except (OSError, core.HubError):
            return {}
        for key in ("UserLocalConfigStore", "Software", "Valve", "Steam", "apps"):
            node = next((v for k, v in node.items() if k.casefold() == key.casefold() and isinstance(v, dict)), {})
        def num(v):
            return int(v) if isinstance(v, str) and v.isdigit() else 0
        return {k: (num(v.get("LastPlayed")), num(v.get("Playtime"))) for k, v in node.items() if isinstance(v, dict)}

    def tools(self) -> dict[str, str]:
        """Which Proton was picked per game; "0" is the default for all games."""
        try:
            node = core.load_vdf_file(self.config)
        except (OSError, core.HubError):
            return {}
        for key in ("InstallConfigStore", "Software", "Valve", "Steam", "CompatToolMapping"):
            node = next((v for k, v in node.items() if k.casefold() == key.casefold() and isinstance(v, dict)), {})
        return {k: v.get("name", "") for k, v in node.items() if isinstance(v, dict)}

    def ge_proton(self) -> str:
        """The newest installed GE-Proton that has everything the hub uses, by the name Steam uses for it."""
        found = []
        for f in self.root.glob("compatibilitytools.d/*/compatibilitytool.vdf"):
            m = re.search(r'"(GE-Proton(\d+)-(\d+)[^"]*)"', f.read_text(errors="replace"))
            try:
                script = (f.parent / "proton").read_text(errors="replace")
            except OSError:
                continue
            if m and all(k in script for k in ("PROTON_FSR4_UPGRADE", "PROTON_USE_OPTISCALER", "LOW_LATENCY_LAYER", "ENABLE_VKBASALT")):
                found.append((int(m[2]), int(m[3]), m[1]))
        return max(found)[2] if found else ""

    @staticmethod
    def running() -> bool:
        return subprocess.run(["pgrep", "-x", "steam"], capture_output=True).returncode == 0

    @staticmethod
    def game_running() -> bool:
        return subprocess.run(["pgrep", "-f", "SteamLaunch AppId="], capture_output=True).returncode == 0

    def write(self, options: dict[str, str], tools: dict[str, str]) -> None:
        """Save new launch options and Proton choices. Both files are prepared and checked before either is replaced."""
        if self.running():
            raise SteamError("Steam is still open. Close it first, or it would undo the change.")
        jobs = []
        if options:
            path = self.user_config()
            if path is None:
                raise SteamError("No Steam account was found on this PC.")
            old = new = path.read_text(encoding="utf-8")
            for app_id, value in options.items():
                new = set_value(new, self._options_path(new, app_id), value)
            jobs.append((path, old, new))
        if tools:
            old = new = self.config.read_text(encoding="utf-8")
            for app_id, name in tools.items():
                base = self._tool_path(app_id)
                for key, value in (("name", name), ("config", ""), ("priority", "250")):
                    new = set_value(new, [*base, key], value)
            jobs.append((self.config, old, new))
        BACKUPS.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for path, old, new in jobs:
            shutil.copy2(path, BACKUPS / f"{stamp}-{path.name}")
            tmp = path.with_name(path.name + ".fsr-hub")
            tmp.write_text(new, encoding="utf-8")
            shutil.copymode(path, tmp)
            if path.read_text(encoding="utf-8") != old:
                tmp.unlink()
                raise SteamError("Steam changed its settings at the same moment. Try again.")
            tmp.replace(path)
