"""Games from outside Steam: menu entries, launch scripts, Lutris, Heroic, game folders, and games you add yourself."""

from __future__ import annotations

from contextlib import closing
import configparser
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import time

import hub_core as core
from library import Game
from profiles import CONFIG, Profile, find_tool, launch_plan

HOME = Path.home()
GAME_FOLDERS = ("Games", "games")
_NOT_GAMES = {"Utility", "Settings", "PackageManager", "Network", "Emulator", "Development"}
_HELPERS = re.compile(r"\b(hub|launcher|manager|catalogue|config|settings|steam|lutris|heroic|bottles)\b", re.I)
_QUOTED = re.compile(r"'([^'\n]+)'|\"([^\"\n]+)\"")
_CD = re.compile(r"^\s*cd\s+(?:--\s+)?(.+?)\s*(?:$|&&|;|\|\|)", re.M)
_INNER = {"bin", "binaries", "win64", "x64", "win64_shipping_client", "retail", "game"}   # folders inside a game, not the game itself
_OWN_FRAMES = re.compile(r"mvfg|FRAME_GENERATION|lsfg|LSFG", re.I)
_OWN_DLLS = re.compile(r"\b(dxgi|d3d12|winmm|version)\b[^;\"'\s]*=n,b", re.I)
_SKIP = ("/compatibilitytools.d/", "/common/Proton", "/drive_c/windows/")


class Shelf:
    """Games added by hand, hidden ones, and when a game was last started from here."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or CONFIG / "library.json"

    def read(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        for key, kind in (("added", list), ("hidden", list), ("played", dict)):
            if not isinstance(data.get(key), kind):
                data[key] = kind()
        return data

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.replace(self.path)

    def add(self, file: Path) -> None:
        data = self.read()
        if str(file) not in data["added"]:
            data["added"].append(str(file))
        self._write(data)

    def hide(self, game: Game) -> None:
        data = self.read()
        data["hidden"] = sorted({*data["hidden"], game.app_id})
        self._write(data)

    def show_all(self) -> None:
        data = self.read()
        data["hidden"] = []
        self._write(data)

    def played(self, app_id: str) -> None:
        data = self.read()
        data["played"][app_id] = int(time.time())
        self._write(data)

    def times(self) -> dict[str, tuple[int, int]]:
        return {k: (v, 0) for k, v in self.read()["played"].items() if type(v) is int}


# ------------------------------------------------------------------ reading launch scripts

def _path(text: str, base: Path) -> Path | None:
    text = re.sub(r"^(\$HOME|\$\{HOME\}|~)(?=/|$)", str(HOME), text.strip().strip("'\""))
    if not text or "$" in text or "*" in text or "\\" in text or len(text) > 400:
        return None
    p = Path(text)
    return p if p.is_absolute() else base / p


def _script(path: Path) -> str:
    """The text of a launch script, or nothing for a real program."""
    try:
        if path.is_file() and path.stat().st_size < 200_000:
            data = path.read_bytes()
            return "" if b"\0" in data else data.decode(errors="replace")
    except OSError:
        pass
    return ""


def game_folder(exe: Path) -> Path:
    """The game's own folder, also when its program is somewhere inside."""
    folder = exe.parent
    while folder.name.casefold() in _INNER and folder.parent != HOME:
        folder = folder.parent
    return folder


def _has_exe(folder: Path) -> bool:
    if not folder.is_dir() or folder == HOME or folder in HOME.parents:
        return False
    return any(not core._EXE_EXCLUDE_RE.search(c.exe_path.name) for c in core.find_windows_executables(folder, max_depth=3, max_files=60))


def _look(text: str, script: Path) -> tuple[Path | None, Path | None]:
    """The game folder a script starts: one that exists, and one that is named but gone."""
    words = [a or b for a, b in _QUOTED.findall(text)]
    gone = None
    for word in words:
        if word.lower().endswith(".exe") and "/" in word and not any(s in word for s in _SKIP):
            p = _path(word, script.parent)
            if p and p.is_file():
                return game_folder(p), None
            if p and Path(word).is_absolute():
                gone = gone or game_folder(p)
    for word in _CD.findall(text):
        p = _path(word, script.parent)
        if p and _has_exe(p):
            return game_folder(p / "x"), None
        if p and not p.exists() and ".exe" in text.lower():
            gone = gone or game_folder(p / "x")
    if gone is None and ".exe" in text.lower():
        for word in words:
            p = _path(word, script.parent) if re.fullmatch(r"[\w .&'-]+", word) else None
            if p and p != script.parent and _has_exe(p):
                return p, None
    return None, gone


def follow(command: list[str], hops: int = 4) -> tuple[Path | None, Path | None, str]:
    """Read a launcher, and the launchers it starts, until one names the game's folder."""
    seen: set[Path] = set()
    todo = [Path(shutil.which(command[0]) or command[0])] if command else []
    todo += [Path(a) for a in command[1:] if a.startswith("/")]
    everything = ""
    for word in todo:
        if word.suffix.lower() == ".exe":
            folder = game_folder(word)
            return (folder, None, "") if word.is_file() else (None, folder, "")
    while todo and hops:
        hops -= 1
        later = []
        for path in todo:
            if path in seen:
                continue
            seen.add(path)
            text = _script(path)
            if not text:
                continue
            everything += text + "\n"
            here, gone = _look(text, path)
            if here or gone:
                return here, gone, everything
            for word in [*(a or b for a, b in _QUOTED.findall(text)), *re.findall(r"(?<!\S)/[^\s'\"$;]+", text)]:
                if not word.endswith((".sh", ".py")) and not word.startswith("/"):
                    continue
                for base in (path.parent, HOME):
                    p = _path(word, base)
                    if p and p not in seen and p.is_file() and not str(p).startswith(("/nix/store", "/usr", "/bin", "/run")):
                        later.append(p)
                        break
        todo = later
    return None, None, everything


def runner_of(text: str, windows: bool) -> str:
    """What starts the game: "ge" and "proton" can take the hub's settings. "own" launchers look after their own."""
    if not windows:
        return "native"
    if _OWN_FRAMES.search(text):
        return "own"
    if "GE-Proton" in text:
        return "ge"
    return "proton" if "proton" in text.lower() or "umu-run" in text else "own"


def _make(name: str, source: str, command: list[str], icon="", actions=(), folder: Path | None = None, runner="") -> Game:
    here, gone, text = (folder, None, "") if folder else follow(command)
    where = here or gone
    windows = bool(where) and (gone is not None or _has_exe(where)) or ".exe" in text.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-") or "game"
    ge = re.search(r"GE-Proton\d+-\d+", text)
    return Game(f"{source.casefold().split()[0]}:{slug}", name, where or HOME / ".fsr-game-hub-no-folder", windows, source=source, command=command, icon=icon,
                actions=list(actions), runner=runner or runner_of(text, windows), missing=gone is not None, proton=ge[0] if ge else "",
                own_overlay="MANGOHUD" in text.upper(), own_dlls=bool(_OWN_DLLS.search(text)))


# ------------------------------------------------------------------ where games are found

def _exec(line: str) -> list[str]:
    try:
        words = shlex.split(line)
    except ValueError:
        return []
    return [w.replace("%%", "%") for w in words if not re.fullmatch(r"%[a-zA-Z]|@@u?", w)]


def data_dirs() -> list[Path]:
    home = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local/share")
    rest = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    more = [home / "flatpak/exports/share", Path("/var/lib/flatpak/exports/share")]
    return list(dict.fromkeys([home, *map(Path, filter(None, rest)), *more]))


def menu(dirs: list[Path]) -> list[Game]:
    """Games in the app menu. The first folder wins, as it does in the menu itself."""
    out, seen = [], set()
    for folder in dirs:
        for file in sorted((folder / "applications").glob("*.desktop")):
            if file.name in seen:
                continue
            seen.add(file.name)
            game = menu_entry(file)
            if game:
                out.append(game)
    return out


def menu_entry(file: Path, any_kind=False) -> Game | None:
    ini = configparser.RawConfigParser(strict=False, delimiters=("=",), comment_prefixes=("#",), empty_lines_in_values=False)
    ini.optionxform = str
    try:
        ini.read(file, encoding="utf-8")
        entry = dict(ini["Desktop Entry"])
    except (configparser.Error, KeyError, OSError, UnicodeError):
        return None
    kinds = set(filter(None, entry.get("Categories", "").split(";")))
    name, line = entry.get("Name", file.stem), entry.get("Exec", "")
    if not any_kind:
        if "Game" not in kinds or kinds & _NOT_GAMES or "true" in (entry.get("NoDisplay"), entry.get("Hidden")) or _HELPERS.search(name):
            return None
    command = _exec(line)
    if not command or any(a.startswith(("steam://", "heroic://", "lutris:")) for a in command) or not shutil.which(command[0]):
        return None
    actions = []
    for key in filter(None, entry.get("Actions", "").split(";")):
        part = f"Desktop Action {key}"
        if ini.has_section(part) and ini.has_option(part, "Name") and (words := _exec(ini.get(part, "Exec", fallback=""))):
            actions.append((ini.get(part, "Name"), words))
    game = _make(name, "App menu", command, entry.get("Icon", ""), actions)
    if any(Path(c).name == "flatpak" for c in command) or "X-Flatpak" in entry:
        game.runner = "sandbox"
    return game


def scripts(folder: Path) -> list[Game]:
    """Launch scripts for Windows games that nobody made a menu entry for."""
    out = []
    for file in sorted(folder.glob("*.sh")):
        if os.access(file, os.X_OK) and ".exe" in _script(file).lower():
            here, gone, _ = follow([str(file)])
            if here or gone:
                out.append(_make((here or gone).name, "Launch script", [str(file)]))
    return out


def folders(folder: Path, ge: str) -> list[Game]:
    """Game folders without any launcher. The hub starts them with umu and GE-Proton."""
    out = []
    if not folder.is_dir():
        return out
    for d in sorted(folder.iterdir()):
        if d.name.startswith((".", "_")) or d.is_symlink() or not d.is_dir():
            continue
        best = next((c for c in core.find_windows_executables(d) if c.score > 0 and not core._EXE_EXCLUDE_RE.search(c.exe_path.name)), None)
        if best:
            out.append(windows_program(best.exe_path, ge, d.name, "Game folder", d))
    return out


def windows_program(exe: Path, ge: str, name="", source="Added by you", folder: Path | None = None) -> Game:
    umu = find_tool("umu-run", dict(os.environ))
    game = _make(name or game_folder(exe).name, source, [umu, str(exe)] if umu else [], folder=folder or game_folder(exe), runner="ge" if ge else "proton")
    game.windows, game.proton, game.missing = True, ge, not exe.is_file()
    return game


def lutris(home: Path = HOME) -> list[Game]:
    out = []
    for db in (home / ".local/share/lutris/pga.db", home / ".var/app/net.lutris.Lutris/data/lutris/pga.db"):
        if not db.is_file():
            continue
        try:
            with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)) as con:
                rows = con.execute("SELECT id, name, runner, directory FROM games WHERE installed = 1").fetchall()
        except sqlite3.Error:
            continue
        for key, name, runner, directory in rows:
            if not name or runner == "steam":
                continue
            folder = Path(directory) if directory else None
            command = ["flatpak", "run", "net.lutris.Lutris"] if ".var" in db.parts else ["lutris"]
            game = _make(name, "Lutris", [*command, f"lutris:rungameid/{key}"], folder=folder or HOME / ".fsr-game-hub-no-folder", runner="own")
            game.windows = runner == "wine"
            game.missing = bool(folder) and not folder.is_dir()
            out.append(game)
    return out


def _json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def heroic(home: Path = HOME) -> list[Game]:
    out = []
    for root in (home / ".config/heroic", home / ".var/app/com.heroicgameslauncher.hgl/config/heroic"):
        found = []
        epic = _json(root / "legendaryConfig/legendary/installed.json")
        for key, g in (epic.items() if isinstance(epic, dict) else ()):
            if isinstance(g, dict):
                found.append(("legendary", key, g.get("title"), g.get("install_path"), g.get("platform", "")))
        gog, names = _json(root / "gog_store/installed.json"), _json(root / "store_cache/gog_library.json")
        names = {g.get("app_name"): g.get("title") for g in names.get("games", []) if isinstance(g, dict)} if isinstance(names, dict) else {}
        for g in (gog.get("installed", []) if isinstance(gog, dict) else []):
            if isinstance(g, dict):
                found.append(("gog", g.get("appName"), names.get(g.get("appName")) or Path(g.get("install_path") or "").name, g.get("install_path"), g.get("platform", "")))
        side = _json(root / "sideload_apps/library.json")
        for g in (side.get("games", []) if isinstance(side, dict) else []):
            if isinstance(g, dict):
                exe = (g.get("install") or {}).get("executable")
                found.append(("sideload", g.get("app_name"), g.get("title"), str(game_folder(Path(exe))) if exe else "", (g.get("install") or {}).get("platform", "")))
        for store, key, title, path, platform in found:
            if key and title and path:
                game = _make(title, "Heroic", ["xdg-open", f"heroic://launch/{store}/{key}"], folder=Path(path), runner="own")
                game.windows, game.missing = "win" in str(platform).lower(), not Path(path).is_dir()
                out.append(game)
    return out


def added(shelf: Shelf, ge: str) -> list[Game]:
    out = []
    for text in shelf.read()["added"]:
        file = Path(str(text))
        if file.suffix.lower() == ".exe":
            out.append(windows_program(file, ge))
        elif file.suffix == ".desktop":
            if game := menu_entry(file, any_kind=True):
                game.source = "Added by you"
                out.append(game)
        else:
            game = _make(file.stem.replace("-", " ").replace("_", " ").title(), "Added by you", [str(file)])
            game.missing = game.missing or not file.is_file()
            out.append(game)
    return out


def installed(shelf: Shelf, ge: str = "", steam: list[Game] = (), dirs: list[Path] | None = None, home: Path = HOME) -> list[Game]:
    """Every game outside Steam, once. Other ways to start the same game become its actions."""
    places = list(dict.fromkeys((home / n).resolve() for n in GAME_FOLDERS if (home / n).is_dir()))
    found = [*added(shelf, ge), *menu(data_dirs() if dirs is None else dirs), *lutris(home), *heroic(home)]
    found += [g for p in places for g in scripts(p)]
    found += [g for p in places for g in folders(p, ge)]
    at_steam = {g.dir.resolve() for g in steam}
    games: list[Game] = []
    for game in found:
        where = game.dir.resolve()
        if where in at_steam:
            continue
        twin = next((g for g in games if g.dir.resolve() == where and game.dir.name != ".fsr-game-hub-no-folder"), None)
        if twin:
            if game.source != "Game folder" and game.command != twin.command:
                label = Path(game.command[0]).stem if game.source == "Launch script" or game.name == twin.name else game.name
                twin.actions += [(label, game.command)] + [(f"{game.name}: {n}", c) for n, c in game.actions]
            continue
        if any(g.app_id.partition(":")[2] == game.app_id.partition(":")[2] for g in games):
            game.name += f" ({re.sub(r'^(launch|start|run|play)[-_ ]', '', Path(game.command[0]).stem)})" if game.source == "Launch script" else f" ({game.source})"
        while any(g.app_id == game.app_id for g in games):
            game.app_id += "+"
        games.append(game)
    hidden = set(map(str, shelf.read()["hidden"]))
    return sorted((g for g in games if g.app_id not in hidden), key=lambda g: (g.missing, g.name.casefold()))


# ------------------------------------------------------------------ starting them

def locks(game: Game) -> dict[str, str]:
    """Settings that can't reach this game, on top of what its files allow."""
    every = list(vars(Profile()))
    if game.missing:
        return dict.fromkeys(every, "The game's files are not on this PC.")
    if game.runner == "own":
        return dict.fromkeys(every, f"{game.source if game.source in ('Lutris', 'Heroic') else 'This game’s own launcher'} looks after this.")
    if game.runner == "sandbox":
        return dict.fromkeys(every, "This game runs in Flatpak, which the hub's settings don't reach.")
    out = {}
    if game.runner == "proton":
        for key in ("fsr4", "ai_frames", "frame_gen", "optiscaler", "upscale", "sharpen", "show_fsr", "anti_lag"):
            out[key] = "Needs GE-Proton. This game's launcher uses another Proton."
    if game.own_dlls:
        for key in ("frame_gen", "optiscaler", *(("fsr4", "show_fsr") if game.method == "optiscaler" else ())):
            out.setdefault(key, "This game's launcher already loads graphics files of its own, such as mods.")
    if game.own_overlay:
        for key in ("overlay", "explain"):
            out[key] = "This game's launcher already shows its own overlay."
    return out


def plan(game: Game, profile: Profile, env: dict, command: list[str] | None = None) -> tuple[list[str], dict[str, str], Path]:
    """The command, environment and folder to start a game with. The profile must already fit the game."""
    command = list(command or game.command)
    env = dict(env)
    for key in ("QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
        env.pop(key, None)
    folder = HOME
    if game.windows and command and Path(command[0]).name == "umu-run":
        folder = Path(command[1]).parent
        prefix = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local/share") / "fsr-game-hub/prefixes" / re.sub(r"[^a-z0-9-]+", "-", game.app_id)
        env.setdefault("WINEPREFIX", str(prefix))
        env.setdefault("GAMEID", "umu-default")
        if game.proton:
            env.setdefault("PROTONPATH", game.proton)
    if game.runner in ("own", "sandbox"):
        return command, env, folder
    more, front = launch_plan(profile, game.method, [*command, game.proton], env, game.cheat, proton=game.runner in ("ge", "proton"))
    return [*front, *command], {**env, **more}, folder


def start(game: Game, profile: Profile, command: list[str] | None = None) -> subprocess.Popen:
    words, env, folder = plan(game, profile, dict(os.environ), command)
    return subprocess.Popen(words, env=env, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
