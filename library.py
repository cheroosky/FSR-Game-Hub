"""What the hub knows about each installed game."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re

import hub_core as core
from profiles import anti_cheat

HOME = Path.home()
STEAM_ROOTS = (HOME / ".local/share/Steam", HOME / ".steam/steam")
_TOOLS = re.compile(r"^(Proton( |$)|Steam Linux Runtime|Steamworks Common|SteamVR$|Lossless Scaling$)")
_FSR31 = re.compile(r"^amd_fidelityfx_(dx12|loader_dx12|upscaler_dx12)\.dll$", re.I)
_FRAMES = re.compile(r"^amd_fidelityfx_(dx12|framegeneration_dx12)\.dll$", re.I)
_FSR3 = re.compile(r"^ffx_fsr3upscaler_x64\.dll$", re.I)      # too old for the direct upgrade, fine for OptiScaler
_DLSS = re.compile(r"^(nvngx_dlss|sl\.dlss)\.dll$", re.I)
_XESS = re.compile(r"^libxess(_dx11)?\.dll$", re.I)
MAX_FILES = 150_000


@dataclass
class Game:
    app_id: str
    name: str
    dir: Path
    windows: bool = False
    upscalers: list[str] = field(default_factory=list)
    cheat: str = ""
    frames: bool = False                # has FSR 3.1 frame generation of its own
    old_install: Path | None = None     # folder where an older hub copied OptiScaler files
    # the rest is for games outside Steam, see elsewhere.py
    source: str = "Steam"
    command: list[str] = field(default_factory=list)
    actions: list[tuple[str, list[str]]] = field(default_factory=list)      # other ways to start it
    icon: str = ""
    runner: str = ""
    proton: str = ""
    missing: bool = False               # there is a shortcut, but the game's files are gone
    own_overlay: bool = False
    own_dlls: bool = False

    @property
    def method(self) -> str:
        """How FSR 4 can reach this game: fsr, optiscaler, or not at all."""
        if not self.windows:
            return ""
        if "FSR 3.1" in self.upscalers:
            return "fsr"
        return "optiscaler" if self.upscalers and not self.cheat else ""


def steam_root() -> Path | None:
    return next((p.resolve() for p in STEAM_ROOTS if (p / "steamapps").is_dir()), None)


def installed(roots=STEAM_ROOTS) -> list[Game]:
    real = list(dict.fromkeys(p.resolve() for p in roots if p.is_dir()))
    libraries = dict.fromkeys(lib.resolve() for r in real for lib in core.discover_libraries(r))
    games = {g.app_id: Game(g.app_id, g.name, Path(g.game_dir)) for g in core.discover_games(libraries=libraries) if not _TOOLS.match(g.name)}
    return sorted(games.values(), key=lambda g: g.name.casefold())


def inspect(game: Game) -> Game:
    """Look through a game's files once. The hub's own copied files are not counted as the game's."""
    found, seen, ours = set(), 0, set()
    for folder, dirs, files in os.walk(game.dir):
        here = Path(folder)
        if core.MANIFEST_FILENAME in files and game.old_install is None:
            game.old_install = here
            try:
                ours = {(here / f) for f in core.read_manifest(here).files}
            except core.HubError:
                pass
        for f in files:
            seen += 1
            low = f.casefold()
            if low.endswith(".exe"):
                game.windows = True
            elif low.endswith((".dll", ".original")) and here / f not in ours:
                game.frames = game.frames or bool(_FRAMES.match(f))
                if _FSR31.match(f):
                    found.add("FSR 3.1")
                elif _FSR3.match(f):
                    found.add("FSR 3")
                elif _DLSS.match(f):
                    found.add("DLSS")
                elif _XESS.match(f):
                    found.add("XeSS")
        if seen > MAX_FILES:
            break
    game.upscalers = sorted(found)
    game.cheat = anti_cheat(game.dir)
    return game


def artwork(root: Path, app_id: str, kind: str) -> Path | None:
    """Steam's own cached picture: "capsule" (tall) or "hero" (wide)."""
    base = root / "appcache/librarycache"
    names = {"capsule": ("library_600x900.jpg", "library_capsule.jpg"), "hero": ("library_hero.jpg",)}[kind]
    for name in names:
        for p in (base / f"{app_id}_{name}", base / app_id / name, *sorted((base / app_id).glob(f"*/{name}"))):
            if p.is_file():
                return p
    return None


def locked(game: Game, ge: bool = True) -> dict[str, str]:
    """Settings this game can't use, each with the reason in plain words."""
    out = {}
    if game.cheat:
        for key in ("any_frames", "anti_lag_max", "boost"):
            out[key] = f"Locked: this game uses {game.cheat}, and this could get you banned."
    if not game.windows:
        for key in ("fsr4", "ai_frames", "frame_gen", "optiscaler", "upscale", "sharpen", "show_fsr"):
            out[key] = "Only for Windows games. This one runs directly on Linux."
        if game.cheat:
            out["anti_lag"] = out["anti_lag_max"]
        return out
    if not game.method:
        out["fsr4"] = out["show_fsr"] = (f"Locked: this game uses {game.cheat}, and adding FSR 4 to it could get you banned."
                                         if game.cheat and game.upscalers else "This game has no FSR 3.1, DLSS or XeSS to upgrade.")
    if game.cheat and not game.upscalers:       # only the game's own Anti-Lag 2 is safe here, and old games don't have it
        out["anti_lag"] = out["anti_lag_max"]
    if game.method != "fsr" or not game.frames:
        out["ai_frames"] = "This game has no FSR 3.1 frame generation to upgrade."
    if not game.method:
        out["frame_gen"] = out["optiscaler"] = out["fsr4"]
    elif game.cheat:
        out["optiscaler"] = f"Locked: this game uses {game.cheat}, and this could get you banned."
        out["frame_gen"] = "Locked because of the anti-cheat. Use the game's own frame generation, if it has one."
    if game.cheat:
        out["sharpen"] = f"Locked: this game uses {game.cheat}, and this could get you banned."
    if not ge:
        for key in ("fsr4", "ai_frames", "frame_gen", "optiscaler", "upscale", "sharpen", "show_fsr"):
            out.setdefault(key, "Needs GE-Proton. You can install it with ProtonPlus or ProtonUp-Qt.")
    return out


def fit(profile, locks: dict[str, str]):
    """The same settings without the ones this game can't use."""
    blank = type(profile)()
    return type(profile)(**{k: getattr(blank, k) if k in locks else v for k, v in vars(profile).items()})
