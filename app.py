"""FSR Game Hub: AMD's game features on Linux, one switch at a time."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from PySide6.QtCore import QSettings, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLineEdit, QListView, QListWidget,
                               QListWidgetItem, QMainWindow, QMessageBox, QPushButton, QScrollArea, QSlider, QStackedWidget, QVBoxLayout, QWidget)

import gpu
import hub_core as core
import library
from profiles import FPS_LIMITS, OVERLAYS, PRESETS, Profile, Store, describe, find_tool, how_it_runs
from steam_config import Steam, SteamError, hook, install_shim, is_hooked, unhook
from widgets import Covers, Graph, Hero, Row, Switch, label, style

APP_DIR = Path(__file__).resolve().parent
NEEDS_GE = ("fsr4", "anti_lag", "upscale", "sharpen")


class Scan(QThread):
    done = Signal(list)

    def run(self) -> None:
        games = []
        try:
            for game in library.installed():
                try:
                    games.append(library.inspect(game))
                except OSError:
                    games.append(game)
        except core.HubError:
            pass
        self.done.emit(games)


class SteamJob(QThread):
    """Close Steam, save its settings, and open it again."""
    step, done = Signal(str), Signal(str)

    def __init__(self, steam: Steam, options: dict, tools: dict) -> None:
        super().__init__()
        self.steam, self.options, self.tools = steam, options, tools

    def run(self) -> None:
        was_open, problem = self.steam.running(), ""
        try:
            if was_open:
                self.step.emit("Closing Steam...")
                subprocess.run(["steam", "-shutdown"], capture_output=True, timeout=30)
                end = time.monotonic() + 60
                while self.steam.running():
                    if time.monotonic() > end:
                        raise SteamError("Steam did not close. Close it yourself, then try again.")
                    time.sleep(.5)
                time.sleep(1)
            self.step.emit("Saving...")
            self.steam.write(self.options, self.tools)
        except (SteamError, core.HubError, OSError, subprocess.SubprocessError) as e:
            problem = str(e)
        if was_open and not self.steam.running():
            self.step.emit("Opening Steam...")
            subprocess.Popen(["steam"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.done.emit(problem)


def button(text: str, action, main=False) -> QPushButton:
    b = QPushButton(text)
    b.setProperty("main", main)
    b.clicked.connect(lambda _=False: action())
    return b


def page() -> tuple[QScrollArea, QVBoxLayout]:
    area, inside = QScrollArea(), QWidget()
    inside.setObjectName("page")
    area.setWidgetResizable(True)
    area.setWidget(inside)
    box = QVBoxLayout(inside)
    box.setContentsMargins(28, 24, 28, 24)
    box.setSpacing(12)
    return area, box


class Window(QMainWindow):
    def __init__(self, store: Store | None = None, steam: Steam | None = None, scan=True, size=10) -> None:
        super().__init__()
        self.setWindowTitle("FSR Game Hub")
        self.text = size
        self.resize(1240, 840)
        self.setMinimumSize(860, 560)
        self.store = store or Store()
        root = library.steam_root()
        self.steam = steam or (Steam(root) if root else None)
        self.games: list[library.Game] = []
        self.game: library.Game | None = None
        self.covers: dict[str, QPixmap] = {}
        self.options: dict[str, str] = {}
        self.tools: dict[str, str] = {}
        self.ge = self.steam.ge_proton() if self.steam else ""
        self.loading, self.job, self.power = False, None, None

        whole = QWidget()
        line = QHBoxLayout(whole)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(0)
        line.addWidget(self._side())
        self.stack = QStackedWidget()
        for make in (self._games_page, self._game_page, self._performance_page, self._settings_page):
            self.stack.addWidget(make())
        line.addWidget(self.stack, 1)
        self.setCentralWidget(whole)

        QShortcut(QKeySequence("Ctrl+F"), self, lambda: (self.go(0), self.search.setFocus()))
        QShortcut(QKeySequence("Ctrl+R"), self, self.refresh)
        QShortcut(QKeySequence("Escape"), self, lambda: self.go(0))
        QShortcut(QKeySequence("Ctrl++"), self, lambda: self.text_size(1))
        QShortcut(QKeySequence("Ctrl+-"), self, lambda: self.text_size(-1))
        self.card = gpu.Gpu()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.read_gpu)
        self.timer.start(1000)
        self.read_gpu()
        self.scan = Scan()
        self.scan.done.connect(self.show_games)
        if scan:
            self.refresh()

    # -------------------------------------------------------------- building

    def _side(self) -> QWidget:
        side = QWidget()
        side.setObjectName("side")
        side.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        side.setFixedWidth(200)
        box = QVBoxLayout(side)
        box.setContentsMargins(0, 24, 1, 20)
        brand = label("FSR Game Hub", "brand")
        brand.setContentsMargins(20, 0, 10, 18)
        box.addWidget(brand)
        self.nav = QButtonGroup(self)
        for index, name in ((0, "Games"), (2, "Performance"), (3, "Settings")):
            b = QPushButton(name)
            b.setProperty("nav", True)
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, i=index: self.go(i))
            self.nav.addButton(b, index)
            box.addWidget(b)
        self.nav.button(0).setChecked(True)
        box.addStretch()
        self.mini = label("", muted=True)
        self.mini.setContentsMargins(20, 0, 10, 0)
        box.addWidget(self.mini)
        return side

    def _notice(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("notice")
        box = QHBoxLayout(frame)
        box.setContentsMargins(16, 12, 12, 12)
        frame.words = label()
        box.addWidget(frame.words, 1)
        frame.button = button("Set up Steam", self.setup_steam, main=True)
        box.addWidget(frame.button)
        frame.hide()
        return frame

    def _games_page(self) -> QWidget:
        w = QWidget()
        w.setObjectName("page")
        box = QVBoxLayout(w)
        box.setContentsMargins(28, 24, 20, 12)
        box.setSpacing(14)
        top = QHBoxLayout()
        top.addWidget(label("Games", "h1"), 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search")
        self.search.setAccessibleName("Search games")
        self.search.setFixedWidth(240)
        self.search.textChanged.connect(self.filter_games)
        top.addWidget(self.search)
        box.addLayout(top)
        self.notice = self._notice()
        box.addWidget(self.notice)
        self.empty = label("Looking for your games...", muted=True)
        box.addWidget(self.empty)
        self.grid = QListWidget()
        self.grid.setAccessibleName("Your games")
        self.grid.setViewMode(QListView.ViewMode.IconMode)
        self.grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid.setMovement(QListView.Movement.Static)
        self.grid.setUniformItemSizes(True)
        self.grid.setMouseTracking(True)
        self.grid.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.grid.setItemDelegate(Covers(self.grid))
        self.grid.itemClicked.connect(self.open_item)
        self.grid.itemActivated.connect(self.open_item)
        box.addWidget(self.grid, 1)
        return w

    def _game_page(self) -> QWidget:
        area, box = page()
        top = QHBoxLayout()
        top.addWidget(button("Back", lambda: self.go(0)))
        top.addStretch()
        top.addWidget(button("Play", self.play, main=True))
        box.addLayout(top)
        self.hero = Hero()
        box.addWidget(self.hero)
        self.facts = label(muted=True)
        box.addWidget(self.facts)
        self.game_notice = self._notice()
        box.addWidget(self.game_notice)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.presets = QButtonGroup(self)
        self.preset_buttons = {}
        for name in PRESETS:
            b = QPushButton(name)
            b.setProperty("preset", True)
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, n=name: self.use_preset(n))
            self.presets.addButton(b)
            self.preset_buttons[name] = b
            row.addWidget(b, 1)
        box.addSpacing(4)
        box.addLayout(row)
        self.state = label(muted=True)
        box.addWidget(self.state)

        self.rows: dict[str, Row] = {}

        def switch(key, title, text):
            s = Switch()
            s.toggled.connect(self.changed)
            self.rows[key] = Row(title, text, s)
            box.addWidget(self.rows[key])

        def choice(key, title, text, items):
            c = QComboBox()
            for shown, value in items:
                c.addItem(shown, value)
            c.setMinimumWidth(130)
            c.currentIndexChanged.connect(self.changed)
            self.rows[key] = Row(title, text, c)
            box.addWidget(self.rows[key])

        switch("fsr4", "FSR 4", "Upgrades the game's upscaler to AMD's newest one. Turn on FSR in the game's menu too (DLSS or XeSS if it has no FSR).")
        switch("frame_gen", "Frame generation", "Adds extra frames between the real ones. Experimental: some games flicker or crash with it.")
        switch("anti_lag", "Anti-Lag", "Less delay between your mouse and the screen, in games with an Anti-Lag 2 option.")
        switch("upscale", "Resolution upscaling", "Pick a lower resolution in the game, in fullscreen. It is sharpened up to fill your screen, for more FPS.")
        choice("sharpen", "Image sharpening", "Makes a soft picture crisper.", [("Off", 0), ("Light", 30), ("Medium", 60), ("Strong", 90)])
        choice("fps_limit", "FPS limit", "A steady limit keeps the card cooler and quieter.", [("Off" if n == 0 else f"{n} FPS", n) for n in FPS_LIMITS])
        choice("overlay", "Performance overlay", "Shows FPS and temperatures while you play.", [(n, n) for n in OVERLAYS])
        switch("show_fsr", "Show FSR label", "FSR draws its name on the screen, so you can see that it is really on.")
        switch("gamemode", "GameMode", "Asks Linux to put the game first while you play.")
        switch("explain", "Explain freezes", "What Lagged watches the game and tells you afterwards why it froze.")
        self.old = QFrame()
        self.old.setObjectName("box")
        old = QHBoxLayout(self.old)
        old.setContentsMargins(16, 12, 12, 12)
        old.addWidget(label("An older version of this app copied OptiScaler files into this game. They are no longer needed.", muted=True), 1)
        old.addWidget(button("Remove them", self.remove_old))
        box.addSpacing(8)
        box.addWidget(self.old)
        box.addStretch()
        return area

    def _performance_page(self) -> QWidget:
        area, box = page()
        box.addWidget(label("Performance", "h1"))
        grid = QGridLayout()
        grid.setSpacing(12)
        self.graphs = {"load": Graph("Graphics card load", "%", 100), "temp": Graph("Temperature", "°C", 100),
                       "power": Graph("Power", "W", 300), "vram": Graph("Graphics memory", "GB", 8), "clock": Graph("Clock speed", "MHz", 3000),
                       "fan": Graph("Fan", "RPM", 3000)}
        for i, g in enumerate(self.graphs.values()):
            grid.addWidget(g, i // 3, i % 3)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        box.addLayout(grid)
        box.addSpacing(10)
        self.watts = QSlider(Qt.Orientation.Horizontal)
        self.watts.setFixedWidth(260)
        self.watts.valueChanged.connect(lambda v: self.watts_text.setText(f"{v} W"))
        control = QWidget()
        line = QHBoxLayout(control)
        line.setContentsMargins(0, 0, 0, 0)
        self.watts_text = label("", wrap=False)
        self.watts_text.setMinimumWidth(56)
        line.addWidget(self.watts)
        line.addWidget(self.watts_text)
        line.addWidget(button("Apply", self.set_power))
        line.addWidget(button("Normal", lambda: self.set_power(normal=True)))
        self.power_row = Row("Power limit", "Lower is cooler and quieter. Higher gives a little more FPS and a lot more heat.", control)
        self.watts.setAccessibleName("Power limit in watts")
        box.addWidget(self.power_row)
        self.lact_button = button("Open LACT", lambda: subprocess.Popen(["lact"], start_new_session=True))
        self.lact_button.setEnabled(shutil.which("lact") is not None)
        box.addWidget(Row("Fans, clocks and voltage", "LACT has the full controls for your graphics card.", self.lact_button))
        box.addStretch()
        return area

    def _settings_page(self) -> QWidget:
        area, box = page()
        box.addWidget(label("Settings", "h1"))
        self.steam_button = button("Set up Steam", self.setup_steam)
        self.steam_row = Row("Steam", "", self.steam_button)
        box.addWidget(self.steam_row)
        self.undo_button = button("Undo", self.undo_steam)
        self.undo_row = Row("Undo the Steam setup", "Takes the hub out of every game's launch options and leaves everything else in them alone.", self.undo_button)
        box.addWidget(self.undo_row)
        self.ge_row = Row("GE-Proton", "", label(self.ge or "Not installed", wrap=False))
        self.ge_row.text = ("The version of Proton that brings FSR 4, Anti-Lag and sharpening. Games that use those are switched to it."
                            if self.ge else "FSR 4, Anti-Lag and sharpening need it. You can install it with ProtonPlus or ProtonUp-Qt.")
        self.ge_row.lock("")
        box.addWidget(self.ge_row)
        sizes = QWidget()
        line = QHBoxLayout(sizes)
        line.setContentsMargins(0, 0, 0, 0)
        for text, change, name in (("A−", -1, "Smaller text"), ("A+", 1, "Bigger text")):
            b = button(text, lambda c=change: self.text_size(c))
            b.setAccessibleName(name)
            line.addWidget(b)
        box.addWidget(Row("Text size", "Also Ctrl and + or −.", sizes))
        box.addWidget(Row("Your games", "Look for games again. Also Ctrl+R.", button("Refresh", self.refresh)))
        box.addSpacing(10)
        box.addWidget(label("Not made by AMD or Valve. FSR and Radeon are AMD's names. OptiScaler is a separate project; games with anti-cheat never get it.", muted=True))
        box.addStretch()
        return area

    # -------------------------------------------------------------- games

    def go(self, index: int) -> None:
        if index == 0 and self.stack.currentIndex() == 1:
            self.fill_grid()
        self.stack.setCurrentIndex(index)
        self.nav.button(0 if index == 1 else index).setChecked(True)
        if index == 2:
            self.read_power()
        if index != 1:
            self.game = None

    def refresh(self) -> None:
        if not self.scan.isRunning():
            self.empty.setText("Looking for your games...")
            self.empty.setVisible(not self.games)
            self.scan.start()

    def show_games(self, games: list[library.Game]) -> None:
        self.games = games
        self.empty.setVisible(not games)
        self.empty.setText("No Steam games found on this PC.")
        self.read_steam()
        self.fill_grid()
        if self.game:
            again = next((g for g in games if g.app_id == self.game.app_id), None)
            self.open_game(again) if again else self.go(0)

    def cover(self, app_id: str) -> QPixmap:
        if app_id not in self.covers:
            path = library.artwork(self.steam.root, app_id, "capsule") if self.steam else None
            art = QPixmap(str(path)) if path else QPixmap()
            self.covers[app_id] = art if art.isNull() else art.scaled(312, 468, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
        return self.covers[app_id]

    def locks(self, game: library.Game) -> dict[str, str]:
        out = library.locked(game, bool(self.ge))
        for key, tool, name in (("explain", "what-lagged", "What Lagged"), ("gamemode", "gamemoderun", "GameMode"), ("overlay", "mangohud", "MangoHud")):
            if not find_tool(tool, os.environ):
                out[key] = f"Needs {name}, which is not installed."
        return out

    def preset_of(self, game: library.Game, profile: Profile) -> str:
        locks = self.locks(game)
        return next((n for n, p in PRESETS.items() if how_it_runs(library.fit(p, locks)) == how_it_runs(profile)), "Custom")

    def fill_grid(self) -> None:
        self.grid.clear()
        for game in self.games:
            name = self.preset_of(game, self.store.get(game.app_id))
            state = name if name != "Standard" else "FSR 4 available" if "fsr4" not in self.locks(game) else "Standard"
            item = QListWidgetItem(game.name)
            item.setData(Qt.ItemDataRole.UserRole, (game, self.cover(game.app_id), state))
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{game.name}, {state}")
            item.setSizeHint(Covers.SIZE)
            self.grid.addItem(item)
        self.filter_games(self.search.text())

    def filter_games(self, text: str) -> None:
        for i in range(self.grid.count()):
            item = self.grid.item(i)
            item.setHidden(text.casefold().strip() not in item.text().casefold())

    def open_item(self, item: QListWidgetItem) -> None:
        if self.stack.currentIndex() == 0:
            self.open_game(item.data(Qt.ItemDataRole.UserRole)[0])

    def open_game(self, game: library.Game) -> None:
        self.game = game
        path = library.artwork(self.steam.root, game.app_id, "hero") if self.steam else None
        self.hero.show_game(QPixmap(str(path)) if path else QPixmap(), game.name)
        facts = ["Windows game" if game.windows else "Linux game"]
        if game.upscalers:
            facts.append("Has " + ", ".join(game.upscalers))
        if game.cheat:
            facts.append(f"Uses {game.cheat}")
        self.facts.setText(" · ".join(facts))
        locks = self.locks(game)
        for key, row in self.rows.items():
            row.lock(locks.get(key, ""))
        self.old.setVisible(game.old_install is not None)
        seen = []
        for name, b in self.preset_buttons.items():     # skip a preset that would do the same as an earlier one
            does = library.fit(PRESETS[name], locks)
            b.setVisible(does not in seen)
            b.setText(f"{name}\n{describe(does)}")
            seen.append(does)
        self.show_profile(self.store.get(game.app_id))
        self.stack.setCurrentIndex(1)
        self.stack.widget(1).verticalScrollBar().setValue(0)
        self.nav.button(0).setChecked(True)

    def show_profile(self, profile: Profile) -> None:
        self.loading = True
        locks = self.locks(self.game)
        shown = library.fit(profile, locks)
        for key, row in self.rows.items():
            value = getattr(shown, key)
            if isinstance(row.control, QComboBox):
                at = row.control.findData(value)
                if at < 0:
                    row.control.addItem(str(value), value)
                    at = row.control.count() - 1
                row.control.setCurrentIndex(at)
            else:
                row.control.setChecked(value)
        self.loading = False
        self.mark_preset(shown)

    def mark_preset(self, profile: Profile) -> None:
        name = self.preset_of(self.game, profile)
        self.presets.setExclusive(False)
        for n, b in self.preset_buttons.items():
            b.setChecked(n == name)
        self.presets.setExclusive(True)
        self.state.setText("Your own mix of settings." if name == "Custom" else "Changes are saved right away and work the next time you start the game.")
        self.update_notices()

    def shown_profile(self) -> Profile:
        return Profile(**{k: r.control.currentData() if isinstance(r.control, QComboBox) else r.control.isChecked() for k, r in self.rows.items()})

    def changed(self, *_) -> None:
        if self.loading or not self.game:
            return
        profile = self.shown_profile()
        self.store.save(self.game.app_id, profile, self.game.method, self.game.dir)
        self.mark_preset(profile)

    def use_preset(self, name: str) -> None:
        now, new = self.shown_profile(), library.fit(PRESETS[name], self.locks(self.game))
        for key in ("overlay", "show_fsr", "explain"):      # these only show information, so keep them
            setattr(new, key, getattr(now, key))
        self.show_profile(new)
        self.changed()

    def play(self) -> None:
        subprocess.Popen(["steam", f"steam://rungameid/{self.game.app_id}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def remove_old(self) -> None:
        if QMessageBox.question(self, "Remove OptiScaler files", "Remove the files the hub copied, and put the game's own files back?") != QMessageBox.StandardButton.Yes:
            return
        try:
            core.rollback_install(self.game.old_install)
        except (core.HubError, OSError) as e:
            QMessageBox.warning(self, "Could not remove them", str(e))
            return
        if core.manifest_path_for(self.game.old_install).exists():
            QMessageBox.information(self, "Some files were kept", "Files that were changed since, such as settings or logs, were left in the game folder.")
        self.refresh()

    # -------------------------------------------------------------- Steam

    def read_steam(self) -> None:
        if not self.steam:
            return
        try:
            self.options = self.steam.options([g.app_id for g in self.games])
        except (core.HubError, OSError):
            self.options = {}
        self.tools = self.steam.tools()
        self.update_notices()

    def waiting(self) -> tuple[dict, dict]:
        """What Steam still has to be told: launch options and Proton choices."""
        options = {g.app_id: hook(self.options.get(g.app_id, "")) for g in self.games if not is_hooked(self.options.get(g.app_id, ""))}
        tools = {}
        for g in self.games:
            p = library.fit(self.store.get(g.app_id), self.locks(g))
            wants = g.windows and any(getattr(p, k) for k in NEEDS_GE)
            if wants and self.ge and not (self.tools.get(g.app_id) or self.tools.get("0", "")).startswith("GE-Proton"):
                tools[g.app_id] = self.ge
        return options, tools

    def update_notices(self) -> None:
        if not self.steam or not self.games:
            return
        options, tools = self.waiting()
        first = len(options) == len(self.games)
        if first:
            text = "One step left: Steam needs to know about the hub. You do this once, and Steam restarts."
        elif options or tools:
            n = len(options.keys() | tools.keys())
            text = f"{n} game{'s' * (n != 1)} still need{'s' * (n == 1)} to be set up in Steam. Steam will restart."
        else:
            text = ""
        self.notice.words.setText(text)
        self.notice.setVisible(bool(text))
        g = self.game
        mine = g and (g.app_id in options or g.app_id in tools) and self.shown_profile() != Profile()
        why = "Steam needs to restart once before these settings work."
        if g and g.app_id in tools:
            why += " This game will also switch to GE-Proton."
        self.game_notice.words.setText(why)
        self.game_notice.setVisible(bool(mine))
        self.steam_row.text = text or "Set up. Your settings are used every time a game starts."
        self.steam_row.note.setText(self.steam_row.text)
        self.steam_button.setEnabled(bool(text) and self.job is None)
        self.undo_button.setEnabled(any(map(is_hooked, self.options.values())) and self.job is None)

    def setup_steam(self) -> None:
        options, tools = self.waiting()
        names = [g.name for g in self.games if g.app_id in tools]
        extra = f"\n\nThese games will switch to {self.ge}: {', '.join(names)}." if names else ""
        install_shim(APP_DIR)
        self.change_steam("Set up Steam", "Steam will close and open again. The hub adds its launcher to your games' launch options, keeps what is already there, "
                          "and saves a backup first." + extra, options, tools)

    def undo_steam(self) -> None:
        self.change_steam("Undo the Steam setup", "Steam will close and open again, and your games will start without the hub. Games that were switched to GE-Proton stay on it.",
                          {i: unhook(o) for i, o in self.options.items() if is_hooked(o)}, {})

    def change_steam(self, title: str, text: str, options: dict, tools: dict) -> None:
        if self.steam.game_running():
            QMessageBox.information(self, title, "A game is running. Close it first, then try again.")
            return
        ask = QMessageBox(QMessageBox.Icon.NoIcon, title, text, QMessageBox.StandardButton.Cancel, self)
        go = ask.addButton("Restart Steam" if self.steam.running() else "Continue", QMessageBox.ButtonRole.AcceptRole)
        ask.exec()
        if ask.clickedButton() is not go:
            return
        self.job = SteamJob(self.steam, options, tools)
        for n in (self.notice, self.game_notice):
            n.button.setEnabled(False)
        self.job.step.connect(lambda t: [w.setText(t) for w in (self.notice.words, self.game_notice.words, self.steam_row.note)])
        self.job.done.connect(self.steam_done)
        self.job.finished.connect(self.job_over)
        self.update_buttons()
        self.job.start()

    def update_buttons(self) -> None:
        self.steam_button.setEnabled(False)
        self.undo_button.setEnabled(False)

    def steam_done(self, problem: str) -> None:
        if problem:
            QMessageBox.warning(self, "Steam was not changed", problem)

    def job_over(self) -> None:
        self.job = None
        for n in (self.notice, self.game_notice):
            n.button.setEnabled(True)
        self.read_steam()

    # -------------------------------------------------------------- graphics card

    def read_gpu(self) -> None:
        now = self.card.read()
        for key, graph in self.graphs.items():
            graph.add(now.get(key), 1 if key == "vram" else 0, f" of {now['vram_total']:.0f}" if key == "vram" and "vram_total" in now else "",
                      f" · hotspot {now['hotspot']:.0f} °C" if key == "temp" and "hotspot" in now else "")
        bits = [f"{now[k]:.0f}{u}" for k, u in (("load", "%"), ("temp", "°C"), ("power", " W")) if k in now]
        self.mini.setText("Radeon\n" + " · ".join(bits) if bits else "No Radeon card found")

    def read_power(self) -> None:
        try:
            self.power = gpu.Power()
            room = self.power.limits()
        except (gpu.LactError, KeyError) as e:
            self.power = None
            self.power_row.lock(str(e) if shutil.which("lact") else "Needs LACT, a free app that controls the graphics card.")
            return
        self.power_row.lock("")
        self.watts.setRange(int(room["min"]), int(room["max"]))
        self.watts.setValue(int(room["now"]))

    def set_power(self, normal=False) -> None:
        if not self.power:
            return
        try:
            seconds = self.power.set(self.power.limits()["normal"] if normal else self.watts.value())
        except gpu.LactError as e:
            QMessageBox.warning(self, "Power limit", str(e))
            return
        # LACT takes the change back by itself unless it is confirmed, so a bad value can't stick.
        ask = QMessageBox(QMessageBox.Icon.NoIcon, "Power limit", f"Keep this power limit? It goes back by itself in {seconds} seconds.", parent=self)
        keep = ask.addButton("Keep", QMessageBox.ButtonRole.AcceptRole)
        ask.addButton("Go back", QMessageBox.ButtonRole.RejectRole)
        QTimer.singleShot(seconds * 1000, ask.reject)
        ask.exec()
        try:
            self.power.keep() if ask.clickedButton() is keep else self.power.undo()
        except gpu.LactError:
            pass        # LACT already took it back
        self.read_power()

    # -------------------------------------------------------------- window

    def text_size(self, change: int) -> None:
        self.text = max(8, min(18, self.text + change))
        QApplication.instance().setStyleSheet(style(self.text))
        QSettings("fsr-game-hub", "window").setValue("text", self.text)

    def closeEvent(self, event) -> None:
        if self.job is not None:
            event.ignore()      # Steam is closed right now; finish and open it again
            return
        self.scan.wait(5000)
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("FSR Game Hub")
    app.setDesktopFileName("fsr-game-hub")
    app.setStyle("Fusion")
    saved = str(QSettings("fsr-game-hub", "window").value("text", 10))
    size = int(saved) if saved.isdigit() and 8 <= int(saved) <= 18 else 10
    app.setStyleSheet(style(size))
    window = Window(size=size)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
