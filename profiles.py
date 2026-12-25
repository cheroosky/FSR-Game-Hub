"""Per-game settings, and what they turn into when a game starts. No Qt in here: games start through this."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
import json
import os
from pathlib import Path
import re
import shutil

import native

HOME = Path.home()
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "fsr-game-hub"
FPS_LIMITS = (0, 30, 40, 48, 60, 72, 90, 120, 144, 165, 240)
VSYNC = {"Game decides": "", "Off": "immediate", "On": "fifo", "Enhanced": "mailbox"}
OVERLAYS = {"Off": "", "FPS only": "fps_only", "Simple": "fps,frametime,gpu_stats,gpu_temp",
            "Full": "fps,frametime,frame_timing,gpu_stats,gpu_temp,gpu_power,gpu_core_clock,vram,cpu_stats,cpu_temp,ram"}


@dataclass
class Profile:
    fsr4: bool = False          # upgrade the game's upscaler to FSR 4
    ai_frames: bool = False     # upgrade the game's own FSR frame generation to AMD's AI version
    frame_gen: bool = False     # extra frames, through OptiScaler
    any_frames: bool = False    # extra frames in any game, drawn by the hub's own layer
    optiscaler: bool = False    # its own menu in the game, also when the game has FSR 3.1 itself
    anti_lag: bool = False
    anti_lag_max: bool = False  # no frame may wait at all
    boost: bool = False         # less detail in the scenery while the picture turns fast
    upscale: bool = False       # sharpen a lower fullscreen resolution up to the screen (like RSR)
    sharpen: int = 0            # 0 to 100
    fps_limit: int = 0
    vsync: str = "Game decides"
    anisotropic: int = 0
    overlay: str = "Off"
    show_fsr: bool = False      # FSR's own on-screen label, the proof that it is active
    gamemode: bool = False
    explain: bool = False       # What Lagged

    @classmethod
    def load(cls, data: dict) -> "Profile":
        """Keep only known settings of the right type, so an odd file can never stop a game."""
        out = cls()
        for f in fields(cls):
            value = data.get(f.name) if isinstance(data, dict) else None
            if type(value) is type(getattr(out, f.name)):
                setattr(out, f.name, value)
        out.sharpen = min(100, max(0, out.sharpen))
        out.fps_limit = out.fps_limit if out.fps_limit in FPS_LIMITS else 0
        out.vsync = out.vsync if out.vsync in VSYNC else "Game decides"
        out.anisotropic = out.anisotropic if out.anisotropic in (0, 2, 4, 8, 16) else 0
        out.overlay = out.overlay if out.overlay in OVERLAYS else "Off"
        return out


PRESETS = {
    "Default": Profile(),
    "Boost": Profile(fsr4=True, frame_gen=True, anti_lag=True, gamemode=True),
    "Quality": Profile(fsr4=True, anti_lag=True, gamemode=True),
    "Eco": Profile(fsr4=True, fps_limit=60),
}


def describe(profile: Profile) -> str:
    """What a preset really turns on, so it never promises something a game can't do."""
    parts = [text for on, text in ((profile.fsr4, "FSR 4"), (profile.ai_frames, "AI extra frames"), (profile.frame_gen or profile.any_frames, "extra frames"), (profile.anti_lag, "Anti-Lag"),
                                   (profile.fps_limit, f"{profile.fps_limit} FPS limit"),
                                   (profile.gamemode and not profile.anti_lag, "game goes first")) if on]
    text = ", ".join(parts) or "the game as it is"
    return text[0].upper() + text[1:]


def how_it_runs(profile: Profile) -> dict:
    """The settings that decide which preset this is. The overlay and labels only show information."""
    return {k: v for k, v in asdict(profile).items() if k not in ("overlay", "show_fsr", "explain")}


GLOBAL = "all games"


class Store:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or CONFIG / "games.json"

    def read(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def has(self, app_id: str) -> bool:
        return str(app_id) in self.read()

    def get(self, app_id: str) -> Profile:
        """A game's own settings, or the ones for all games."""
        data = self.read()
        entry = data.get(str(app_id)) or data.get(GLOBAL) or {}
        return Profile.load(entry.get("profile", {}) if isinstance(entry, dict) else {})

    def entry(self, app_id: str) -> dict:
        """What the launcher needs for one game."""
        data = self.read()
        if app_id in data:
            return data[app_id]
        every = data.get(GLOBAL, {})
        game = every.get("games", {}).get(app_id)
        return {"profile": every.get("profile", {}), **game} if game else {}

    def save_global(self, profile: Profile, games: dict[str, dict]) -> None:
        self._write(GLOBAL, {"profile": asdict(profile), "games": games})

    def forget(self, app_id: str) -> None:
        self._write(str(app_id), None)

    def save(self, app_id: str, profile: Profile, method: str, game_dir: Path) -> None:
        self._write(str(app_id), {"profile": asdict(profile), "method": method, "dir": str(game_dir)})

    def _write(self, key: str, entry: dict | None) -> None:
        data = self.read()
        if self.path.exists() and not data and self.path.stat().st_size > 2:
            shutil.copy2(self.path, self.path.with_suffix(".broken"))      # unreadable: keep it, start fresh
        if entry is None:
            data.pop(key, None)
        else:
            data[key] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.replace(self.path)


# ------------------------------------------------------------------ anti-cheat

_CHEAT_DIRS = {"easyanticheat": "Easy Anti-Cheat", "easyanticheat_eos": "Easy Anti-Cheat", "battleye": "BattlEye",
               "eaanticheat": "EA anti-cheat", "punkbuster": "PunkBuster", "gameguard": "nProtect GameGuard"}
_CHEAT_FILES = re.compile(r"^(start_protected_game|easyanticheat.*|beservice.*|beclient.*|eaanticheat.*|gameguard.*|ace-.*|anticheatexpert.*)\.(exe|dll|sys|des)$", re.I)


def anti_cheat(game_dir: Path, depth: int = 4) -> str:
    """The anti-cheat a game ships with, or an empty string."""
    base = len(Path(game_dir).parts)
    for folder, dirs, files in os.walk(game_dir):
        for d in dirs:
            if d.casefold() in _CHEAT_DIRS:
                return _CHEAT_DIRS[d.casefold()]
        for f in files:
            if _CHEAT_FILES.match(f):
                low = f.casefold()
                return "BattlEye" if low.startswith("be") else "Easy Anti-Cheat" if low.startswith(("easy", "start_")) else "Anti-cheat"
        if len(Path(folder).parts) - base >= depth:
            dirs.clear()
        dirs[:] = [d for d in dirs if d.casefold() not in {"content", "paks", "levels", "streamingassets"}]
    return ""


# ------------------------------------------------------------------ starting a game

def app_id_from(argv: list[str], env: dict) -> str:
    for a in argv:
        if a.startswith("AppId=") and a[6:].isdigit():
            return a[6:]
    return next((env[k] for k in ("SteamAppId", "STEAM_COMPAT_APP_ID", "SteamGameId") if env.get(k, "").isdigit()), "")


def find_tool(name: str, env: dict) -> str:
    more = f"{HOME}/.local/bin:{HOME}/.nix-profile/bin:/run/current-system/sw/bin:/usr/bin"
    return shutil.which(name, path=f"{env.get('PATH', '')}:{more}") or ""


def low_latency_safe(proton: str) -> bool:
    """Before GE-Proton11-19 its low latency layer could hang AMD cards (their issue 1118)."""
    m = re.search(r"GE-Proton(\d+)-(\d+)", proton)
    return not m or (int(m[1]), int(m[2])) >= (11, 19)


def launch_plan(profile: Profile, method: str, argv: list[str], env: dict, cheat: str = "", folder: Path | None = None,
                proton: bool | None = None) -> tuple[dict, list[str]]:
    """The extra environment and the programs to put in front of the game's own command."""
    folder = folder or CONFIG
    if proton is None:                  # Steam names it in the command. Launchers outside Steam start it themselves
        proton = any(Path(a).name == "proton" for a in argv)
    out: dict[str, str] = {}
    front: list[str] = []
    inject = not cheat                  # never put foreign code into a game with anti-cheat
    others = False                      # another kind of frame generation is on; two at once would fight
    if proton:
        opti = inject and method and (profile.optiscaler or profile.frame_gen or (profile.fsr4 and method == "optiscaler"))
        if profile.fsr4 and (method == "fsr" or opti):
            out["PROTON_FSR4_UPGRADE"] = "1"
        if opti:
            out["PROTON_USE_OPTISCALER"] = "1"
            if profile.frame_gen:
                out["PROTON_OPTISCALER_CONFIG"] = "FrameGen.Enabled=true;FrameGen.FGInput=upscaler;FrameGen.FGOutput=fsrfg"
        if profile.ai_frames and method == "fsr":
            # MLFG_UPGRADE too, because GE-Proton11-17 forgets to pass its own switch on
            out |= {"PROTON_FSR4_UPGRADE": "1", "PROTON_MLFG_UPGRADE": "1", "MLFG_UPGRADE": "1"}
        others = bool(profile.ai_frames and method == "fsr" or opti and profile.frame_gen)
        if profile.show_fsr and method:
            out["PROTON_FSR4_INDICATOR"] = "1"
        if profile.anti_lag and low_latency_safe(" ".join(argv)):      # GE-Proton's own, for games with an Anti-Lag 2 option
            out["LOW_LATENCY_LAYER"] = "1"
        if profile.upscale:
            out["WINE_FULLSCREEN_FSR"] = "1"
            out["WINE_FULLSCREEN_FSR_STRENGTH"] = "2"
        if profile.sharpen and inject:
            conf = folder / f"sharpen-{profile.sharpen}.conf"
            conf.parent.mkdir(parents=True, exist_ok=True)
            conf.write_text(f"effects = cas\ncasSharpness = {profile.sharpen / 100:.2f}\nenableOnLaunch = True\n")
            out["ENABLE_VKBASALT"] = "1"
            out["VKBASALT_CONFIG_FILE"] = str(conf)
        if profile.fps_limit:
            out["DXVK_FRAME_RATE"] = out["VKD3D_FRAME_RATE"] = str(profile.fps_limit)
    if inject:
        out |= native.layer_env(profile.any_frames and not others, 2 if profile.anti_lag_max else int(profile.anti_lag), profile.boost)
    if VSYNC[profile.vsync]:
        out["MESA_VK_WSI_PRESENT_MODE"] = VSYNC[profile.vsync]
        out["vblank_mode"] = "0" if profile.vsync == "Off" else "3"
    if profile.anisotropic:
        out["RADV_TEX_ANISO"] = str(profile.anisotropic)
    hud = OVERLAYS[profile.overlay]
    limit_natively = profile.fps_limit and not proton
    if (hud or limit_natively) and (mangohud := find_tool("mangohud", env)):
        parts = [hud or "no_display"] + ([f"fps_limit={profile.fps_limit}"] if limit_natively else [])
        out["MANGOHUD_CONFIG"] = ",".join(parts)
        out["MANGOHUD"] = "1"
        front.append(mangohud)
    if profile.explain and (tool := find_tool("what-lagged", env)):
        front = [tool]                  # it starts MangoHud itself
    if profile.gamemode and (tool := find_tool("gamemoderun", env)):
        front.append(tool)
    return {k: v for k, v in out.items() if k == "MANGOHUD_CONFIG" or k not in env}, front
