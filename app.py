"""FSR Game Hub: AMD's Windows app, rebuilt for Linux."""

from __future__ import annotations

from datetime import date, datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from PySide6.QtCore import QProcess, QSettings, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLineEdit, QListView, QListWidget,
                               QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

import elsewhere
import gpu
import hub_core as core
import library
import native
from profiles import FPS_LIMITS, OVERLAYS, PRESETS, VSYNC, Profile, Store, describe, find_tool, how_it_runs, low_latency_safe
from steam_config import Steam, SteamError, hook, install_shim, is_hooked, unhook
from system import CpuMode, NoiseFilter, Recorder, Screen, shader_caches
from widgets import Card, Choice, Covers, Gauge, Graph, Hero, Row, Slide, Switch, Tile, label, style

APP_DIR = Path(__file__).resolve().parent
NEEDS_GE = ("fsr4", "ai_frames", "frame_gen", "optiscaler", "upscale", "sharpen")
NEEDS_LAYER = ("any_frames", "anti_lag_max", "boost")
TABS = {"Home": ["Home"], "Gaming": ["Games", "Graphics", "Display"], "Record & Stream": ["Record"], "Performance": ["Metrics", "Tuning"]}
ICONS = {"Default": "check", "Boost": "bolt", "Quality": "picture", "Eco": "leaf", "Custom": "sliders"}


class Scan(QThread):
    done = Signal(list)

    def __init__(self, shelf: elsewhere.Shelf, ge: str) -> None:
        super().__init__()
        self.shelf, self.ge = shelf, ge

    def run(self) -> None:
        found, games = [], []
        try:
            found = library.installed()
        except (core.HubError, OSError):
            pass
        try:
            found += elsewhere.installed(self.shelf, self.ge, found)
        except (core.HubError, OSError):        # a problem out there must not hide the Steam games
            pass
        for game in found:
            try:
                games.append(library.inspect(game))
            except OSError:
                games.append(game)
        self.done.emit(sorted(games, key=lambda g: (g.missing, g.name.casefold())))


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


def start(*command: str) -> None:
    subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def button(text: str, action, main=False) -> QPushButton:
    b = QPushButton(text)
    b.setProperty("main", main)
    b.clicked.connect(lambda _=False: action())
    return b


def page(spacing=10) -> tuple[QScrollArea, QVBoxLayout]:
    area, inside = QScrollArea(), QWidget()
    inside.setObjectName("page")
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(inside)
    box = QVBoxLayout(inside)
    box.setContentsMargins(20, 16, 20, 20)
    box.setSpacing(spacing)
    return area, box


def two_columns(box: QVBoxLayout, widgets: list[QWidget]) -> None:
    grid = QGridLayout()
    grid.setSpacing(8)
    grid.setHorizontalSpacing(12)
    for i, w in enumerate(widgets):
        grid.addWidget(w, i // 2, i % 2)
    grid.setColumnStretch(0, 1)
    grid.setColumnStretch(1, 1)
    box.addLayout(grid)


def choice(items, changed) -> QComboBox:
    c = Choice()
    for shown, value in items:
        c.addItem(shown, value)
    c.setMinimumContentsLength(8)
    c.currentIndexChanged.connect(changed)
    return c


class Options(QWidget):
    """The preset tiles and every graphics option. Used for one game, and for all games."""
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("page")
        self.loading, self.locks = False, {}
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)

        card = QFrame()
        card.setObjectName("card")
        line = QHBoxLayout(card)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(4)
        cell = QFrame()
        cell.setObjectName("cell")
        words = QVBoxLayout(cell)
        words.setContentsMargins(14, 12, 14, 12)
        words.addWidget(label("Graphics Profile", "h2"))
        self.about = label("", "small")
        words.addWidget(self.about)
        words.addStretch()
        cell.setFixedWidth(230)
        line.addWidget(cell)
        self.group = QButtonGroup(self)
        self.tiles: dict[str, Tile] = {}
        for name in ("Boost", "Quality", "Eco", "Default", "Custom"):
            t = Tile(name, ICONS[name])
            t.clicked.connect(lambda _=False, n=name: self.use(n))
            self.group.addButton(t)
            self.tiles[name] = t
            line.addWidget(t, 1)
        box.addWidget(card)
        box.addWidget(label("Graphics Options", muted=True))

        self.rows: dict[str, Row] = {}

        def switch(key, title, text):
            s = Switch()
            s.toggled.connect(self.edited)
            self.rows[key] = Row(title, text, s)

        def pick(key, title, text, items):
            self.rows[key] = Row(title, text, choice(items, self.edited))

        switch("fsr4", "FSR 4 Upscaling", "Upgrades the game's upscaler. Turn on FSR in the game too (DLSS or XeSS if it has no FSR).")
        switch("ai_frames", "AI Frame Generation", "Upgrades the game's own FSR frame generation to AMD's AI version. Turn on frame generation in the game too.")
        switch("any_frames", "Fluid Motion Frames", "Extra frames in any game, drawn by this app. New and little tested. Adds a little delay, so start from 60 FPS or more.")
        switch("frame_gen", "OptiScaler Frame Generation", "For games with an upscaler but no frame generation. Experimental: some games flicker or crash.")
        switch("upscale", "Super Resolution", "Pick a lower fullscreen resolution in the game. It is sharpened up to fill your screen.")
        switch("anti_lag", "Anti-Lag", "Less delay between mouse and screen, by keeping frames from queueing up.")
        switch("anti_lag_max", "Anti-Lag Max", "No frame waits at all. The least delay, but can cost some FPS.")
        switch("boost", "Radeon Boost", "More FPS while you turn fast, by drawing the scenery in less detail. Menus stay sharp.")
        pick("sharpen", "Image Sharpening", "Makes a soft picture crisper.", [("Disabled", 0), ("Light", 30), ("Medium", 60), ("Strong", 90)])
        pick("fps_limit", "Frame Rate Limit", "Like Chill: fewer frames, less heat and noise.", [("Disabled" if n == 0 else f"{n} FPS", n) for n in FPS_LIMITS])
        pick("vsync", "Wait for Vertical Refresh", "Enhanced avoids tearing with less delay than On.", [(n, n) for n in VSYNC])
        pick("anisotropic", "Anisotropic Filtering", "Sharper ground and walls at an angle.", [("Game decides", 0), ("2x", 2), ("4x", 4), ("8x", 8), ("16x", 16)])
        pick("overlay", "Metrics Overlay", "FPS and temperatures while you play.", [(n, n) for n in OVERLAYS])
        switch("show_fsr", "FSR Label", "FSR draws its name on the screen, so you can see it is really on.")
        switch("optiscaler", "OptiScaler Menu", "Adds OptiScaler and its in-game menu (Insert key) for fine-tuning.")
        switch("gamemode", "GameMode", "Asks Linux to put the game first while you play.")
        switch("explain", "Explain Freezes", "What Lagged tells you afterwards why the game froze.")
        two_columns(box, list(self.rows.values()))

    def show_profile(self, profile: Profile, locks: dict[str, str]) -> None:
        self.loading, self.locks = True, locks
        shown = library.fit(profile, locks)
        for key, row in self.rows.items():
            row.lock(locks.get(key, ""))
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
        seen = []
        for name in PRESETS:        # hide a preset that would do the same as an earlier one
            does = library.fit(PRESETS[name], locks)
            self.tiles[name].setVisible(does not in seen)
            seen.append(does)
        self.mark()

    def profile(self) -> Profile:
        return Profile(**{k: r.control.currentData() if isinstance(r.control, QComboBox) else r.control.isChecked() for k, r in self.rows.items()})

    def preset(self) -> str:
        return preset_of(self.profile(), self.locks)

    def mark(self) -> None:
        name = self.preset()
        self.tiles[name].setChecked(True)
        self.about.setText(name + "\n" + ("Your own mix of settings." if name == "Custom" else describe(library.fit(PRESETS[name], self.locks)) + "."))

    def edited(self, *_) -> None:
        if not self.loading:
            self.mark()
            self.changed.emit()

    def use(self, name: str) -> None:
        if name == "Custom":        # it only shows that the settings are your own
            self.mark()
            return
        now, new = self.profile(), library.fit(PRESETS[name], self.locks)
        for key in ("overlay", "show_fsr", "explain"):      # these only show information, so keep them
            setattr(new, key, getattr(now, key))
        self.show_profile(new, self.locks)
        self.changed.emit()


def icon_cover(name: str) -> QPixmap:
    """A cover for a game that only has an icon."""
    if not name:
        return QPixmap()
    icon = QPixmap(name) if name.startswith("/") else QIcon.fromTheme(name).pixmap(256, 256)
    if icon.isNull():
        return QPixmap()
    cover = QPixmap(320, 480)
    cover.fill(Qt.GlobalColor.transparent)
    p = QPainter(cover)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    small = icon.scaled(200, 200, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    p.drawPixmap((320 - small.width()) // 2, (480 - small.height()) // 2, small)
    p.end()
    return cover


def preset_of(profile: Profile, locks: dict[str, str]) -> str:
    return next((n for n, p in PRESETS.items() if how_it_runs(library.fit(p, locks)) == how_it_runs(library.fit(profile, locks))), "Custom")


class Window(QMainWindow):
    def __init__(self, store: Store | None = None, steam: Steam | None = None, scan=True, size=10) -> None:
        super().__init__()
        self.setWindowTitle("FSR Game Hub")
        self.text = size
        self.resize(1240, 860)
        self.setMinimumSize(1000, 600)
        self.store = store or Store()
        self.shelf = elsewhere.Shelf(self.store.path.with_name("library.json"))
        root = library.steam_root()
        self.steam = steam or (Steam(root) if root else None)
        self.games: list[library.Game] = []
        self.game: library.Game | None = None
        self.covers: dict[str, QPixmap] = {}
        self.options: dict[str, str] = {}
        self.tools: dict[str, str] = {}
        self.times: dict[str, tuple[int, int]] = {}
        self.ge = self.steam.ge_proton() if self.steam else ""
        self.job = self.tuning = self.screen = None
        self.recorder = Recorder()
        self.card, self.cpu = gpu.Gpu(), gpu.Cpu()
        self.past: list[str] = []

        whole = QWidget()
        column = QVBoxLayout(whole)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._top())
        self.sub = QWidget()
        self.sub.setObjectName("sub")
        self.sub.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.sub_line = QHBoxLayout(self.sub)
        self.sub_line.setContentsMargins(8, 0, 8, 0)
        self.sub_line.setSpacing(0)
        self.sub_group, self.sub_buttons = QButtonGroup(self), {}
        for tab, names in TABS.items():
            for name in names:
                if len(names) > 1:
                    b = self._tab(name, name, sub=True)
                    self.sub_group.addButton(b)
                    self.sub_buttons[name] = b
                    self.sub_line.addWidget(b)
        self.sub_line.addStretch()
        column.addWidget(self.sub)
        self.stack = QStackedWidget()
        self.pages = {}
        for name, make in (("Home", self._home), ("Games", self._games), ("Game", self._game), ("Graphics", self._graphics), ("Display", self._display),
                           ("Record", self._record), ("Metrics", self._metrics), ("Tuning", self._tuning), ("Settings", self._settings)):
            self.pages[name] = make()
            self.stack.addWidget(self.pages[name])
        column.addWidget(self.stack, 1)
        self.setCentralWidget(whole)
        self.now = ""
        self.go("Home")

        QShortcut(QKeySequence("Ctrl+F"), self, self.search.setFocus)
        QShortcut(QKeySequence("Ctrl+R"), self, self.refresh)
        QShortcut(QKeySequence("Escape"), self, self.back)
        QShortcut(QKeySequence("Alt+Left"), self, self.back)
        QShortcut(QKeySequence("Ctrl++"), self, lambda: self.text_size(1))
        QShortcut(QKeySequence("Ctrl+-"), self, lambda: self.text_size(-1))
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.read_sensors)
        self.timer.start(1000)
        self.read_sensors()
        self.scan = Scan(self.shelf, self.ge)
        self.scan.done.connect(self.show_games)
        if scan:
            self.refresh()

    # -------------------------------------------------------------- frame

    def _tab(self, text: str, target: str, sub=False) -> QPushButton:
        b = QPushButton(text.replace("&", "&&"))
        b.setProperty("tab", True)
        b.setProperty("sub", sub)
        b.setCheckable(True)
        b.clicked.connect(lambda: self.go(target))
        return b

    def _top(self) -> QWidget:
        top = QWidget()
        top.setObjectName("top")
        top.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        line = QHBoxLayout(top)
        line.setContentsMargins(0, 0, 10, 0)
        line.setSpacing(0)
        logo = label("F", "logo", wrap=False)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setFixedWidth(50)
        logo.setSizePolicy(logo.sizePolicy().horizontalPolicy(), logo.sizePolicy().Policy.Expanding)
        line.addWidget(logo)
        self.back_button = QPushButton("←")
        self.back_button.setProperty("icon", True)
        self.back_button.setAccessibleName("Back")
        self.back_button.clicked.connect(self.back)
        line.addWidget(self.back_button)
        self.tab_group, self.tab_buttons = QButtonGroup(self), {}
        for name, names in TABS.items():
            b = self._tab(name, names[0])
            self.tab_group.addButton(b)
            self.tab_buttons[name] = b
            line.addWidget(b)
        line.addStretch()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search games")
        self.search.setAccessibleName("Search games")
        self.search.setFixedWidth(220)
        self.search.textChanged.connect(self.filter_games)
        line.addWidget(self.search)
        gear = QPushButton("⚙")
        gear.setProperty("icon", True)
        gear.setAccessibleName("Settings")
        gear.setToolTip("Settings")
        gear.clicked.connect(lambda: self.go("Settings"))
        line.addWidget(gear)
        return top

    def go(self, name: str, remember=True) -> None:
        if name == self.now:
            return
        if remember and self.now:
            self.past = [*self.past, self.now][-20:]
        self.now = name
        if name != "Game":
            self.game = None
        self.back_button.setEnabled(bool(self.past))
        tab = next((t for t, names in TABS.items() if name in names), "Gaming" if name == "Game" else "")
        for group, chosen in ((self.tab_group, self.tab_buttons.get(tab)), (self.sub_group, self.sub_buttons.get("Games" if name == "Game" else name))):
            group.setExclusive(False)
            for b in group.buttons():
                b.setChecked(b is chosen)
            group.setExclusive(True)
        for n, b in self.sub_buttons.items():
            b.setVisible(n in TABS.get(tab, []))
        self.sub.setVisible(len(TABS.get(tab, [])) > 1)
        {"Home": self.fill_home, "Games": self.fill_grid, "Graphics": self.show_global, "Display": self.read_screen, "Record": lambda: (self.read_recorder(), self.read_noise()),
         "Tuning": self.read_tuning, "Settings": self.update_notices}.get(name, lambda: None)()
        self.stack.setCurrentWidget(self.pages[name])

    def back(self) -> None:
        while self.past:
            name = self.past.pop()
            if name not in ("Game", self.now):
                self.go(name, remember=False)
                break
        self.back_button.setEnabled(bool(self.past))

    def _notice(self) -> QFrame:
        frame = QFrame()
        frame.setObjectName("notice")
        box = QHBoxLayout(frame)
        box.setContentsMargins(14, 10, 10, 10)
        frame.words = label()
        box.addWidget(frame.words, 1)
        frame.button = button("Set up Steam", self.setup_steam, main=True)
        box.addWidget(frame.button)
        frame.hide()
        return frame

    def _list(self, size: QSize) -> QListWidget:
        grid = QListWidget()
        grid.setViewMode(QListView.ViewMode.IconMode)
        grid.setResizeMode(QListView.ResizeMode.Adjust)
        grid.setMovement(QListView.Movement.Static)
        grid.setUniformItemSizes(True)
        grid.setMouseTracking(True)
        grid.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        grid.setItemDelegate(Covers(grid, size))
        grid.itemClicked.connect(self.open_item)
        grid.itemActivated.connect(self.open_item)
        return grid

    # -------------------------------------------------------------- pages

    def _home(self) -> QWidget:
        area, box = page()
        self.home_notice = self._notice()
        box.addWidget(self.home_notice)
        box.addWidget(label("Recently Played", "h2"))
        self.recent = self._list(QSize(172, 270))
        self.recent.setAccessibleName("Recently played")
        self.recent.setFixedHeight(276)
        self.recent.setWrapping(False)
        self.recent.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        box.addWidget(self.recent)

        performance = Card("Performance", button("Tuning", lambda: self.go("Tuning")))
        self.home_gauges = {"load": Gauge("GPU Utilization", "%", 100), "temp": Gauge("GPU Temperature", "°C", 100), "power": Gauge("Board Power", "W", 374),
                            "vram": Gauge("VRAM", "GB", 16, 1), "cpu": Gauge("CPU Utilization", "%", 100), "cpu_temp": Gauge("CPU Temperature", "°C", 95)}
        performance.gauges(*self.home_gauges.values(), columns=3)
        record = Card("Recording", button("Open", lambda: self.go("Record")))
        self.home_record = record.add(label("", muted=True))
        self.home_save = record.add(button("Save Instant Replay", lambda: start(self.recorder.command, "save")))
        display = Card("Display", button("Open", lambda: self.go("Display")))
        self.home_screen = display.add(label("", muted=True))
        side = QVBoxLayout()
        side.setSpacing(10)
        side.addWidget(record)
        side.addWidget(display)
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(performance, 5, Qt.AlignmentFlag.AlignTop)
        row.addLayout(side, 3)
        box.addLayout(row)
        box.addStretch()
        return area

    def _games(self) -> QWidget:
        w = QWidget()
        w.setObjectName("page")
        box = QVBoxLayout(w)
        box.setContentsMargins(20, 14, 12, 8)
        self.notice = self._notice()
        box.addWidget(self.notice)
        self.count = label("Looking for your games...", muted=True)
        line = QHBoxLayout()
        line.addWidget(self.count, 1)
        line.addWidget(button("Add a game", self.add_game))
        box.addLayout(line)
        self.grid = self._list(QSize(172, 316))
        self.grid.setAccessibleName("Your games")
        box.addWidget(self.grid, 1)
        return w

    def _game(self) -> QWidget:
        area, box = page()
        self.hero = Hero()
        box.addWidget(self.hero)
        line = QHBoxLayout()
        self.facts = label(muted=True)
        line.addWidget(self.facts, 1)
        self.reset = button("Use settings for all games", self.forget_game)
        line.addWidget(self.reset)
        self.hide_button = button("Hide", self.hide_game)
        line.addWidget(self.hide_button)
        self.ways = QPushButton("More ways to play")
        self.ways.setMenu(QMenu(self.ways))
        line.addWidget(self.ways)
        self.play_button = button("Play", self.play, main=True)
        line.addWidget(self.play_button)
        box.addLayout(line)
        self.game_notice = self._notice()
        box.addWidget(self.game_notice)
        self.mine = Options()
        self.mine.changed.connect(self.save_game)
        box.addWidget(self.mine)
        self.state = label("Changes are saved right away and work the next time you start the game.", "small")
        box.addWidget(self.state)
        self.old = Card("Old OptiScaler files", button("Remove", self.remove_old))
        self.old.add(label("An older version of this app copied OptiScaler files into this game. They are no longer needed.", muted=True))
        box.addWidget(self.old)
        box.addStretch()
        return area

    def _graphics(self) -> QWidget:
        area, box = page()
        box.addWidget(label("For all games. A game you change on its own page keeps its own settings.", muted=True))
        self.every = Options()
        self.every.changed.connect(self.save_global)
        box.addWidget(self.every)
        b = button("Open lsfg-vk", lambda: start("lsfg-vk-ui"))
        b.setEnabled(bool(shutil.which("lsfg-vk-ui")))
        lsfg = Row("Lossless Scaling Frames", "Another way to get extra frames in any game: lsfg-vk. It needs Lossless Scaling, a paid app on Steam.", b)
        cache = Row("Shader Cache", "Clearing it can fix graphics glitches. Games stutter for a while until it is built again.", button("Clear", self.clear_shaders))
        two_columns(box, [lsfg, cache])
        box.addStretch()
        return area

    def _display(self) -> QWidget:
        area, box = page()
        self.screen_name = label("", "h2")
        box.addWidget(self.screen_name)
        self.size_box = choice([], lambda _: self.fill_rates())
        self.rate_box = choice([], lambda _: None)
        apply = button("Apply", self.set_mode)
        mode = QWidget()
        line = QHBoxLayout(mode)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(self.size_box, 1)
        line.addWidget(self.rate_box, 1)
        line.addWidget(apply)
        self.size_box.setAccessibleName("Resolution")
        self.rate_box.setAccessibleName("Refresh rate")
        self.vrr = choice([(n, v) for n, v in Screen.VRR.items()], lambda _: self.set_screen("vrrpolicy", self.vrr.currentData()))
        self.hdr = Switch()
        self.hdr.toggled.connect(lambda on: self.set_screen("hdr", "enable" if on else "disable"))
        self.wide = Switch()
        self.wide.toggled.connect(lambda on: self.set_screen("wcg", "enable" if on else "disable"))
        self.bright = Slide("Brightness", lambda v: f"{v}%")
        self.bright.title.hide()
        self.bright.bar.sliderReleased.connect(lambda: self.set_screen("brightness", self.bright.bar.value()))
        self.mode_row = Row("Resolution and Refresh Rate", "Goes back by itself if you don't confirm it.", mode)
        self.screen_rows = [Row("FreeSync", "Matches the screen to your FPS. Automatic uses it only in fullscreen.", self.vrr),
                            Row("HDR", "Brighter highlights, for screens and games that support it.", self.hdr),
                            Row("Wide Color", "More colors than the normal range.", self.wide), Row("Brightness", "How bright the screen is.", self.bright)]
        box.addWidget(self.mode_row)
        two_columns(box, self.screen_rows)
        box.addStretch()
        return area

    def _record(self) -> QWidget:
        area, box = page()
        line = QHBoxLayout()
        self.record_state = label("", "h2")
        line.addWidget(self.record_state, 1)
        self.open_clips = button("Open Clips", lambda: start(self.recorder.command, "open"))
        self.save_clip = button("Save Instant Replay", lambda: start(self.recorder.command, "save"), main=True)
        line.addWidget(self.open_clips)
        line.addWidget(self.save_clip)
        box.addLayout(line)
        self.replay = Switch()
        self.replay.toggled.connect(self.switch_recorder)
        self.rec = {"buffer_seconds": choice([(n, s) for n, s in Recorder.LENGTHS.items()], self.rec_edited),
                    "resolution": choice([("Same as screen", "0x0"), ("1440p", "2560x1440"), ("1080p", "1920x1080"), ("720p", "1280x720")], self.rec_edited),
                    "fps": choice([("30 FPS", 30), ("60 FPS", 60), ("120 FPS", 120)], self.rec_edited),
                    "bitrate_kbps": choice([("Small files (5 Mb/s)", 5000), ("Normal (8 Mb/s)", 8000), ("High (20 Mb/s)", 20000), ("Very high (40 Mb/s)", 40000)], self.rec_edited),
                    "wake_enabled": Switch()}
        self.rec["wake_enabled"].toggled.connect(self.rec_edited)
        self.rec_rows = [Row("Instant Replay", "Always keeps the last few minutes, so you can save what just happened.", self.replay),
                         Row("Replay Length", "Longer needs more memory.", self.rec["buffer_seconds"]), Row("Recording Resolution", "The largest size a clip can have.", self.rec["resolution"]),
                         Row("Recording FPS", "60 looks smooth. 120 makes bigger files.", self.rec["fps"]), Row("Video Quality", "Higher looks better and uses more memory.", self.rec["bitrate_kbps"]),
                         Row("Save by Voice", "Say \"Serana\" to save a clip.", self.rec["wake_enabled"])]
        two_columns(box, self.rec_rows)
        self.rec_apply = button("Save and Restart Recorder", self.save_recorder, main=True)
        foot = QHBoxLayout()
        self.rec_note = label("", "small")
        foot.addWidget(self.rec_note, 1)
        foot.addWidget(self.rec_apply)
        box.addLayout(foot)
        self.noise = NoiseFilter()
        self.noise_mic, self.noise_switch = choice([], self.set_noise), Switch()
        self.noise_switch.toggled.connect(self.set_noise)
        self.noise_rows = [Row("Noise Suppression", "Removes fans, keys and hum from your voice. Then pick \"Noise Suppressed Mic\" in Discord or your game.", self.noise_switch),
                           Row("Microphone", "The one to clean up.", self.noise_mic)]
        two_columns(box, self.noise_rows)
        obs = shutil.which("obs")
        b = button("Open OBS", lambda: start("obs"))
        b.setEnabled(bool(obs))
        box.addWidget(Row("Streaming", "Going live on Twitch or YouTube is done with OBS." + ("" if obs else " It is not installed."), b))
        box.addStretch()
        return area

    def _metrics(self) -> QWidget:
        area, box = page()
        self.graphs = {"load": Graph("GPU Utilization", "%", 100), "temp": Graph("GPU Temperature", "°C", 100), "power": Graph("Total Board Power", "W", 300),
                       "clock": Graph("GPU Clock Speed", "MHz", 3000), "mem_clock": Graph("VRAM Clock Speed", "MHz", 1300), "vram": Graph("VRAM", "GB", 8),
                       "voltage": Graph("GPU Voltage", "mV", 1200), "fan": Graph("Fan Speed", "RPM", 3000), "cpu": Graph("CPU Utilization", "%", 100),
                       "cpu_temp": Graph("CPU Temperature", "°C", 95), "cpu_clock": Graph("CPU Clock Speed", "GHz", 5), "ram": Graph("System RAM", "GB", 16)}
        grid = QGridLayout()
        grid.setSpacing(8)
        for i, g in enumerate(self.graphs.values()):
            grid.addWidget(g, i // 3, i % 3)
        for c in range(3):
            grid.setColumnStretch(c, 1)
        box.addLayout(grid)
        box.addWidget(label("For FPS while you play, turn on Metrics Overlay in a game's settings.", "small"))
        box.addStretch()
        return area

    def _tuning(self) -> QWidget:
        area, box = page()
        self.tune_note = label("", "h2")
        box.addWidget(self.tune_note)
        control = Card("Tuning Control")
        row = QHBoxLayout()
        row.setContentsMargins(14, 4, 14, 4)
        self.tune_group, self.tune_buttons = QButtonGroup(self), {}
        for name, tip in (("Default", "Factory settings"), ("Quiet", "Less power, quieter"), ("Balanced", "Normal power"), ("Rage", "The most power the card allows"), ("Custom", "Your own")):
            b = QPushButton(name)
            b.setProperty("pick", True)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, n=name: self.tune_preset(n))
            self.tune_group.addButton(b)
            self.tune_buttons[name] = b
            row.addWidget(b, 1)
        control.box.addLayout(row)
        self.tune_words = control.add(label("", "small"))
        box.addWidget(control)

        def offset(unit):
            return lambda v: f"{v:+d} {unit}" if v else f"0 {unit}"
        self.slides = {"clock": Slide("Clock speed offset", offset("MHz")), "voltage": Slide("Voltage offset", offset("mV")),
                       "memory": Slide("Max frequency", lambda v: f"{v} MHz"), "fan_speed": Slide("Fan speed target", lambda v: f"{v} RPM"),
                       "fan_temp": Slide("Temperature target", lambda v: f"{v} °C"), "power": Slide("Power limit", self.power_words)}
        self.zero = Switch()
        self.zero.toggled.connect(self.tune_edited)
        self.zero.setAccessibleName("Zero RPM")
        for s in self.slides.values():
            s.moved.connect(self.tune_edited)
        self.tune_gauges = {"clock": Gauge("Clock Speed", "MHz", 3300), "voltage": Gauge("Voltage", "mV", 1200), "mem_clock": Gauge("Clock Speed", "MHz", 1500),
                            "vram": Gauge("VRAM Used", "GB", 16, 1), "fan": Gauge("Fan Speed", "RPM", 3200), "temp": Gauge("GPU Temperature", "°C", 100),
                            "hotspot": Gauge("GPU Hotspot", "°C", 110), "load": Gauge("GPU Utilization", "%", 100), "power": Gauge("Total Board Power", "W", 374)}
        g, s = self.tune_gauges, self.slides
        core_card = Card("GPU Tuning")
        core_card.gauges(g["clock"], g["voltage"])
        core_card.add(s["clock"]), core_card.add(s["voltage"])
        memory = Card("VRAM Tuning")
        memory.gauges(g["mem_clock"], g["vram"])
        memory.add(s["memory"])
        fan = Card("Fan Tuning")
        fan.gauges(g["fan"], g["temp"], g["hotspot"], g["load"])
        zero = QWidget()
        line = QHBoxLayout(zero)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(label("Zero RPM (fans stop when the card is cool)"), 1)
        line.addWidget(self.zero)
        fan.add(zero), fan.add(s["fan_temp"]), fan.add(s["fan_speed"])
        power = Card("Power Tuning")
        power.gauges(g["power"])
        power.add(s["power"])
        sam = Card("Smart Access Memory")
        full, seen = (gpu.number(self.card.dir / f"mem_info_{n}") if self.card.dir else None for n in ("vram_total", "vis_vram_total"))
        sam.add(label("Enabled. The processor can use all of the card's memory." if full and seen == full else
                      "Disabled. Turn on Resizable BAR in your PC's BIOS." if full else "Not available", muted=True))

        self.cpu_group, self.cpu_buttons = QButtonGroup(self), {}
        cpu = Card("CPU Tuning")
        self.cpu_gauges = {"cpu_clock": Gauge("CPU Clock Speed", "GHz", 5.5, 1), "cpu_temp": Gauge("CPU Temperature", "°C", 95)}
        cpu.add(label(self.cpu.name, muted=True))
        cpu.gauges(*self.cpu_gauges.values())
        modes = QWidget()
        line = QHBoxLayout(modes)
        line.setContentsMargins(0, 0, 0, 0)
        for name in CpuMode.MODES:
            b = QPushButton(name)
            b.setProperty("pick", True)
            b.setCheckable(True)
            b.clicked.connect(lambda _=False, n=name: self.set_cpu(n))
            self.cpu_group.addButton(b)
            self.cpu_buttons[name] = b
            line.addWidget(b, 1)
        cpu.add(modes)
        cpu.add(label("Ryzen power limits (PPT, TDC, EDC): " + (
            "your kernel has AMD's AOD driver, but this app does not change them yet." if gpu.aod_driver() else
            "not possible here yet. AMD's Linux driver for them, AOD, is not in your kernel. You can set them in the BIOS."), "small"))

        stress = Card("Stress Test")
        stress.add(label("Works the card hard and checks every result, which shows if your tuning is stable. Close games first. "
                         f"It stops by itself at {self.HOT} °C or at the first wrong result.", "small"))
        self.stress_time = choice([("1 minute", 60), ("10 minutes", 600), ("30 minutes", 1800)], lambda *_: None)
        self.stress_button = button("Start", self.stress_test)
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)
        line.addWidget(self.stress_time, 1)
        line.addWidget(self.stress_button)
        stress.add(row)
        self.stress_words = stress.add(label("" if native.lab_command(1) else "The test program is not built yet. Run make in the native folder."))
        self.stress_button.setEnabled(bool(native.lab_command(1)))
        self.stress = QProcess(self)
        self.stress.readyReadStandardOutput.connect(self.stress_news)
        self.stress.finished.connect(self.stress_over)
        self.stress.errorOccurred.connect(self.stress_over)
        self.stress_seen, self.stress_why = {}, ""

        left, right = QVBoxLayout(), QVBoxLayout()
        for side, cards in ((left, (core_card, memory, cpu)), (right, (power, fan, stress, sam))):
            side.setSpacing(10)
            for c in cards:
                side.addWidget(c)
            side.addStretch()
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addLayout(left, 1)
        row.addLayout(right, 1)
        box.addLayout(row)
        box.addStretch()

        outer = QWidget()
        outer.setObjectName("page")
        column = QVBoxLayout(outer)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(area, 1)
        foot = QWidget()
        foot.setObjectName("top")
        foot.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        line = QHBoxLayout(foot)
        line.setContentsMargins(20, 10, 20, 10)
        line.addWidget(label("Too much clock speed or too low a voltage can crash games. Everything here goes through LACT.", "small"), 1)
        self.discard = button("Discard", self.read_tuning)
        self.apply = button("Apply Changes", self.apply_tuning, main=True)
        line.addWidget(self.discard)
        line.addWidget(self.apply)
        column.addWidget(foot)
        return outer

    def _settings(self) -> QWidget:
        area, box = page()
        box.addWidget(label("Settings", "h1"))
        self.steam_button = button("Set up Steam", self.setup_steam)
        self.steam_row = Row("Steam", "", self.steam_button)
        self.undo_button = button("Undo", self.undo_steam)
        undo = Row("Undo the Steam setup", "Takes the hub out of every game's launch options and leaves everything else in them alone.", self.undo_button)
        ge = Row("GE-Proton", "Brings FSR 4, Anti-Lag and sharpening. Games that use those are switched to it." if self.ge else
                 "FSR 4, Anti-Lag and sharpening need it. You can install it with ProtonPlus or ProtonUp-Qt.", label(self.ge or "Not installed", muted=True))
        sizes = QWidget()
        line = QHBoxLayout(sizes)
        line.setContentsMargins(0, 0, 0, 0)
        for text, change, name in (("A−", -1, "Smaller text"), ("A+", 1, "Bigger text")):
            b = button(text, lambda c=change: self.text_size(c))
            b.setAccessibleName(name)
            line.addWidget(b)
        lact = button("Open LACT", lambda: start("lact"))
        lact.setEnabled(shutil.which("lact") is not None)
        two_columns(box, [self.steam_row, undo, ge, Row("LACT", "Does the tuning. Open it for fan curves and more.", lact), Row("Text size", "Also Ctrl and + or −.", sizes),
                          Row("Your games", "Look for games again. Also Ctrl+R.", button("Refresh", self.refresh)),
                          Row("Hidden games", "Bring back the games you hid from the library.", button("Show all", self.show_hidden))])
        box.addWidget(label("Not made by AMD or Valve. FSR and Radeon are AMD's names.", "small"))
        box.addStretch()
        return area

    # -------------------------------------------------------------- games

    def refresh(self) -> None:
        if not self.scan.isRunning():
            self.scan.start()

    def show_games(self, games: list[library.Game]) -> None:
        self.games = games
        self.times = (self.steam.played() if self.steam else {}) | self.shelf.times()
        self.read_steam()
        if self.store.has("all games"):         # new games follow the settings for all games
            self.save_global()
        self.fill_grid()
        self.fill_home()
        if self.game:
            again = next((g for g in games if g.app_id == self.game.app_id), None)
            self.open_game(again) if again else self.go("Games")

    @property
    def steam_games(self) -> list[library.Game]:
        return [g for g in self.games if g.source == "Steam"]

    def cover(self, game: library.Game) -> QPixmap:
        app_id = game.app_id
        if app_id not in self.covers and game.source != "Steam":
            self.covers[app_id] = icon_cover(game.icon)
        if app_id not in self.covers:
            path = library.artwork(self.steam.root, app_id, "capsule") if self.steam else None
            art = QPixmap(str(path)) if path else QPixmap()
            self.covers[app_id] = art if art.isNull() else art.scaled(320, 480, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
        return self.covers[app_id]

    def missing(self) -> dict[str, str]:
        """Settings whose program is not installed."""
        layer = {} if native.ready() else dict.fromkeys(NEEDS_LAYER, "Not built yet. Run make in the native folder.")
        return layer | {key: f"Needs {name}, which is not installed." for key, tool, name in
                (("explain", "what-lagged", "What Lagged"), ("gamemode", "gamemoderun", "GameMode"), ("overlay", "mangohud", "MangoHud")) if not find_tool(tool, os.environ)}

    def locks(self, game: library.Game) -> dict[str, str]:
        out = {**library.locked(game, bool(self.ge)), **self.missing()}
        if game.source != "Steam":
            out |= elsewhere.locks(game)
        if game.windows and game.cheat and not low_latency_safe(game.proton or self.ge):     # only GE-Proton's own Anti-Lag is allowed in these games
            out.setdefault("anti_lag", "Needs GE-Proton11-19 or newer. With older ones this can freeze AMD cards.")
        return out

    def fill(self, view: QListWidget, games: list[library.Game]) -> None:
        view.clear()
        for game in games:
            locks, profile = self.locks(game), self.store.get(game.app_id)
            name, fsr = preset_of(profile, locks), "fsr4" not in locks
            state = "Not installed" if game.missing else ("FSR 4 on" if profile.fsr4 else "FSR 4 available") if fsr else "Own launcher" if game.runner == "own" else name
            minutes = self.times.get(game.app_id, (0, 0))[1]
            played = f"{minutes / 60:.0f} hours" if minutes >= 120 else f"{minutes} min" if minutes else "Not played yet" if game.source == "Steam" else game.source
            item = QListWidgetItem(game.name)
            item.setData(Qt.ItemDataRole.UserRole, (game, self.cover(game), state, played))
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{game.name}, {state}, {played}")
            item.setSizeHint(view.itemDelegate().size)
            view.addItem(item)

    def fill_grid(self) -> None:
        self.fill(self.grid, self.games)
        self.filter_games(self.search.text(), show=False)

    def fill_home(self) -> None:
        order = sorted(self.games, key=lambda g: -self.times.get(g.app_id, (0, 0))[0])
        self.fill(self.recent, order[:6])
        on = self.recorder.installed and self.recorder.running()
        self.home_record.setText("Instant Replay is on." if on else "Instant Replay is off." if self.recorder.installed else "Serana, the clip recorder, is not installed.")
        self.home_save.setEnabled(on)
        if self.screen is None:
            self.load_screen()
        self.home_screen.setText("{} x {} at {:.0f} Hz".format(*self.screen.now) if self.screen else "Not available")

    def filter_games(self, text: str, show=True) -> None:
        want, shown = text.casefold().strip(), 0
        if want and show and self.now != "Games":
            self.go("Games")
        for i in range(self.grid.count()):
            item = self.grid.item(i)
            item.setHidden(want not in item.text().casefold())
            shown += not item.isHidden()
        self.count.setText(f"Library ({shown})" if self.games else "No games found on this PC. Use Add a game.")

    def open_item(self, item: QListWidgetItem) -> None:
        if self.now in ("Games", "Home"):
            self.open_game(item.data(Qt.ItemDataRole.UserRole)[0])

    def open_game(self, game: library.Game) -> None:
        self.go("Game")
        self.game = game
        steam = game.source == "Steam"
        path = library.artwork(self.steam.root, game.app_id, "hero") if self.steam and steam else None
        self.hero.show_game(QPixmap(str(path)) if path else QPixmap(), game.name)
        facts = ["Windows game" if game.windows else "Linux game"]
        last, _ = self.times.get(game.app_id, (0, 0))
        if last:
            days = (date.today() - datetime.fromtimestamp(last).date()).days
            facts.append("Played today" if days <= 0 else "Played yesterday" if days == 1 else f"Played {days} days ago")
        if game.upscalers:
            facts.append("Has " + ", ".join(game.upscalers))
        if game.cheat:
            facts.append(f"Uses {game.cheat}")
        if not steam:
            facts = ["Not installed: the shortcut is there, but the game's files are gone"] if game.missing else [*facts, game.source]
        self.play_button.setEnabled(steam or bool(game.command) and not game.missing)
        self.play_button.setToolTip("" if steam or game.command else "Needs umu-launcher, which is not installed.")
        self.hide_button.setVisible(not steam)
        self.ways.setVisible(bool(game.actions) and not game.missing)
        self.ways.menu().clear()
        for name, command in game.actions:
            self.ways.menu().addAction(name.replace("&", "&&"), lambda c=command: self.play(c))
        self.state.setText("Changes are saved right away and work the next time you start the game." if steam else
                           "Install the game again, or hide it from your library." if game.missing else
                           "This game runs in Flatpak, which the hub's settings don't reach." if game.runner == "sandbox" else
                           "This game's launcher has its own graphics settings, so the hub leaves them alone." + (" Pick a mode under More ways to play." if game.actions else "")
                           if game.runner == "own" else "Changes are saved right away and work when you start the game from here.")
        self.facts.setText(" · ".join(facts))
        self.old.setVisible(game.old_install is not None)
        locks = self.locks(game)
        self.mine.show_profile(self.store.get(game.app_id), locks)
        self.mine.setVisible(not all(key in locks for key in self.mine.rows))      # no wall of switches that do nothing
        self.reset.setVisible(self.store.has(game.app_id))
        self.pages["Game"].verticalScrollBar().setValue(0)
        self.update_notices()

    def save_game(self) -> None:
        if self.game:
            self.store.save(self.game.app_id, self.mine.profile(), self.game.method, self.game.dir)
            self.reset.show()
            self.update_notices()

    def forget_game(self) -> None:
        self.store.forget(self.game.app_id)
        self.open_game(self.game)

    def show_global(self) -> None:
        self.every.show_profile(self.store.get("all games"), {**({} if self.ge else dict.fromkeys(NEEDS_GE, "Needs GE-Proton.")), **self.missing()})

    def save_global(self) -> None:
        profile = self.every.profile() if self.now == "Graphics" else self.store.get("all games")
        self.store.save_global(profile, {g.app_id: {"method": g.method, "dir": str(g.dir)} for g in self.steam_games})
        self.update_notices()

    def play(self, command: list[str] | None = None) -> None:
        game = self.game
        if game.source == "Steam":
            start("steam", f"steam://rungameid/{game.app_id}")
            return
        try:
            elsewhere.start(game, library.fit(self.store.get(game.app_id), self.locks(game)), command)
        except OSError as e:
            self.warn("Could not start the game", e)
            return
        self.shelf.played(game.app_id)

    def add_game(self) -> None:
        file, _ = QFileDialog.getOpenFileName(self, "Add a game", str(Path.home()), "Games (*.exe *.sh *.desktop *.x86_64 *.AppImage);;All files (*)")
        if file:
            self.shelf.add(Path(file))
            self.refresh()

    def hide_game(self) -> None:
        self.shelf.hide(self.game)
        gone, self.game = self.game, None
        self.go("Games")
        self.show_games([g for g in self.games if g is not gone])

    def show_hidden(self) -> None:
        self.shelf.show_all()
        self.refresh()

    def ask(self, title: str, text: str, yes: str) -> bool:
        box = QMessageBox(QMessageBox.Icon.NoIcon, title, text, QMessageBox.StandardButton.Cancel, self)
        go = box.addButton(yes, QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        return box.clickedButton() is go

    def keep(self, title: str, seconds: int) -> bool:
        """Ask to keep a change that has just been made. No answer means no."""
        box = QMessageBox(QMessageBox.Icon.NoIcon, title, "", parent=self)
        yes = box.addButton("Keep", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Go back", QMessageBox.ButtonRole.RejectRole)
        end, clock = time.monotonic() + seconds, QTimer(box)

        def tick():
            left = end - time.monotonic()
            box.setText(f"Keep this change? It goes back by itself in {max(0, round(left))} seconds.")
            if left <= .3:
                box.reject()
        clock.timeout.connect(tick)
        clock.start(200)
        tick()
        box.exec()
        return box.clickedButton() is yes

    def warn(self, title: str, problem) -> None:
        QMessageBox.warning(self, title, str(problem))

    def remove_old(self) -> None:
        if not self.ask("Remove OptiScaler files", "Remove the files the hub copied, and put the game's own files back?", "Remove"):
            return
        try:
            core.rollback_install(self.game.old_install)
        except (core.HubError, OSError) as e:
            self.warn("Could not remove them", e)
            return
        if core.manifest_path_for(self.game.old_install).exists():
            QMessageBox.information(self, "Some files were kept", "Files that were changed since, such as settings or logs, were left in the game folder.")
        self.refresh()

    def clear_shaders(self) -> None:
        if self.steam and self.steam.game_running():
            QMessageBox.information(self, "Shader Cache", "A game is running. Close it first, then try again.")
            return
        folders = shader_caches()
        if folders and self.ask("Shader Cache", "Delete these folders? Games build them again.\n\n" + "\n".join(map(str, folders)), "Clear"):
            for f in folders:
                shutil.rmtree(f, ignore_errors=True)

    # -------------------------------------------------------------- Steam

    def read_steam(self) -> None:
        if not self.steam:
            return
        try:
            self.options = self.steam.options([g.app_id for g in self.steam_games])
        except (core.HubError, OSError):
            self.options = {}
        self.tools = self.steam.tools()
        self.update_notices()

    def waiting(self) -> tuple[dict, dict]:
        """What Steam still has to be told: launch options and Proton choices."""
        options = {g.app_id: hook(self.options.get(g.app_id, "")) for g in self.steam_games if not is_hooked(self.options.get(g.app_id, ""))}
        tools = {}
        for g in self.steam_games:
            p = library.fit(self.store.get(g.app_id), self.locks(g))
            wants = g.windows and any(getattr(p, k) for k in NEEDS_GE)
            if wants and self.ge and not (self.tools.get(g.app_id) or self.tools.get("0", "")).startswith("GE-Proton"):
                tools[g.app_id] = self.ge
        return options, tools

    def update_notices(self) -> None:
        if not self.steam or not self.steam_games:
            for notice in (self.notice, self.home_notice, self.game_notice):
                notice.hide()
            return
        options, tools = self.waiting()
        n = len(options.keys() | tools.keys())
        if len(options) == len(self.steam_games):
            text = "One step left: Steam needs to know about the hub. You do this once, and Steam restarts."
        elif n:
            text = f"{n} game{'s' * (n != 1)} still need{'s' * (n == 1)} to be set up in Steam. Steam will restart."
        else:
            text = ""
        for notice in (self.notice, self.home_notice):
            notice.words.setText(text)
            notice.setVisible(bool(text))
        g = self.game
        mine = g and (g.app_id in options or g.app_id in tools) and self.mine.profile() != Profile()
        self.game_notice.words.setText("Steam needs to restart once before these settings work." +
                                       (" This game will also switch to GE-Proton." if g and g.app_id in tools else ""))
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
        if not self.ask(title, text, "Restart Steam" if self.steam.running() else "Continue"):
            return
        self.job = SteamJob(self.steam, options, tools)
        notices = (self.notice, self.home_notice, self.game_notice)
        for w in (*(n.button for n in notices), self.steam_button, self.undo_button):
            w.setEnabled(False)
        self.job.step.connect(lambda t: [w.setText(t) for w in (*(n.words for n in notices), self.steam_row.note)])
        self.job.done.connect(lambda problem: problem and self.warn("Steam was not changed", problem))
        self.job.finished.connect(self.job_over)
        self.job.start()

    def job_over(self) -> None:
        self.job = None
        for n in (self.notice, self.home_notice, self.game_notice):
            n.button.setEnabled(True)
        self.read_steam()

    # -------------------------------------------------------------- display

    def load_screen(self) -> None:
        try:
            self.screen = Screen()
        except (RuntimeError, ValueError, KeyError):
            self.screen = None

    def read_screen(self) -> None:
        self.load_screen()
        s = self.screen
        for row in (self.mode_row, *self.screen_rows):
            row.lock("" if s else "Needs KDE Plasma.")
        if not s:
            self.screen_name.setText("Your screen can't be changed from here")
            return
        self.screen_name.setText(s.name)
        self.filling = True
        self.size_box.clear()
        for w, h in s.sizes():
            self.size_box.addItem(f"{w} x {h}", (w, h))
        self.size_box.setCurrentText("{} x {}".format(*s.now[:2]))
        self.vrr.setCurrentIndex(min(2, max(0, s.info.get("vrrPolicy", 0))))
        self.hdr.setChecked(bool(s.info.get("hdr")))
        self.wide.setChecked(bool(s.info.get("wcg")))
        self.bright.setup(5, 100, 100 * s.info.get("brightness", 1))
        self.filling = False
        self.fill_rates()

    def fill_rates(self) -> None:
        size = self.size_box.currentText().split(" x ")
        if self.screen and len(size) == 2:
            self.rate_box.clear()
            for rate in self.screen.rates((int(size[0]), int(size[1]))):
                self.rate_box.addItem(f"{rate:.0f} Hz", rate)
            self.rate_box.setCurrentIndex(max(0, self.rate_box.findText(f"{self.screen.now[2]:.0f} Hz")))

    def set_screen(self, setting: str, value) -> None:
        if getattr(self, "filling", True) or not self.screen:
            return
        try:
            self.screen.set(setting, value)
        except RuntimeError as e:
            self.warn("Display", e)
        self.read_screen()

    def set_mode(self) -> None:
        w, h = map(int, self.size_box.currentText().split(" x "))
        old = self.screen.info["currentModeId"]
        new = self.screen.mode_id((w, h), self.rate_box.currentData())
        if new == old:
            return
        try:
            self.screen.set("mode", new)
            if not self.keep("Display", 15):
                self.screen.set("mode", old)
        except RuntimeError as e:
            self.warn("Display", e)
        self.read_screen()

    # -------------------------------------------------------------- recording

    def read_recorder(self) -> None:
        r = self.recorder
        on = r.installed and r.running()
        self.record_state.setText("Instant Replay is on" if on else "Instant Replay is off" if r.installed else "Recording needs Serana, the clip recorder")
        self.save_clip.setEnabled(on)
        self.open_clips.setEnabled(on)
        self.rec_loading = True
        for row in self.rec_rows:
            row.lock("" if r.installed else "Needs Serana.")
        self.replay.setChecked(on)
        for key, value in r.settings().items():
            w = self.rec.get(key)
            if isinstance(w, Switch):
                w.setChecked(bool(value))
            elif w is not None:
                if w.findData(value) < 0:
                    w.addItem(f"{value // 60} minutes" if key == "buffer_seconds" else str(value), value)
                w.setCurrentIndex(w.findData(value))
        self.rec_loading = False
        self.rec_edited()

    def read_noise(self) -> None:
        f, self.noise_loading = self.noise, True
        try:
            found = f.microphones()
        except (RuntimeError, ValueError):
            found = {}
        chosen = f.microphone()
        if chosen and chosen not in found:
            found[chosen] = "Not plugged in now"
        self.noise_mic.clear()
        for name, shown in found.items():
            self.noise_mic.addItem(shown, name)
        self.noise_mic.setCurrentIndex(max(0, self.noise_mic.findData(chosen)))
        why = "Needs RNNoise, which is not installed." if not f.plugin() else "" if found else "No microphone was found."
        for row in self.noise_rows:
            row.lock(why)
        self.noise_switch.setChecked(f.running())
        self.noise_loading = False

    def set_noise(self, *_) -> None:
        if getattr(self, "noise_loading", True):
            return
        try:
            if self.noise_switch.isChecked():
                self.noise.on(self.noise_mic.currentData())
            elif self.noise.running():
                self.noise.off()
        except (RuntimeError, OSError) as e:
            self.warn("Noise Suppression", e)
        self.read_noise()

    def rec_changes(self) -> dict:
        now = self.recorder.settings()
        shown = {k: w.isChecked() if isinstance(w, Switch) else w.currentData() for k, w in self.rec.items()}
        return {k: v for k, v in shown.items() if v != now.get(k)}

    def rec_edited(self, *_) -> None:
        if not getattr(self, "rec_loading", True):
            changed = bool(self.rec_changes()) and self.recorder.installed
            self.rec_apply.setEnabled(changed)
            self.rec_note.setText("The recorder restarts, so the replay it holds now is lost." if changed else "Clips you share are uploaded to a public link.")

    def save_recorder(self) -> None:
        try:
            self.recorder.save(self.rec_changes())
        except (RuntimeError, OSError, ValueError) as e:
            self.warn("Recording", e)
        self.read_recorder()

    def switch_recorder(self, on: bool) -> None:
        if getattr(self, "rec_loading", True):
            return
        try:
            self.recorder.switch(on)
        except RuntimeError as e:
            self.warn("Recording", e)
        self.read_recorder()

    # -------------------------------------------------------------- performance

    HOT = 100       # °C, hottest spot of the chip

    def stress_test(self) -> None:
        if self.stress.state() != QProcess.ProcessState.NotRunning:
            self.stress_stop("Stopped.")
            return
        self.stress_seen, self.stress_why = {}, ""
        program, *rest = native.lab_command(self.stress_time.currentData())
        self.stress_button.setText("Stop")
        self.stress_words.setText("Starting…")
        self.stress.start(program, rest)

    def stress_stop(self, why: str) -> None:
        self.stress_why = self.stress_why or why
        self.stress.terminate()
        QTimer.singleShot(3000, lambda: self.stress.kill() if self.stress.state() != QProcess.ProcessState.NotRunning else None)

    def stress_news(self) -> None:
        while self.stress.canReadLine():
            try:
                self.stress_seen = json.loads(bytes(self.stress.readLine()).decode())
            except ValueError:
                continue
        s, hot = self.stress_seen, self.seen.get("hotspot") or 0
        if s.get("wrong"):
            self.stress_stop("Not stable.")
        elif hot >= self.HOT:
            self.stress_stop(f"Stopped: the card reached {hot:.0f} °C.")
        elif s:
            self.stress_words.setText(f"{s['seconds']} s, no wrong results. Hottest spot {hot:.0f} °C.")

    def stress_over(self, *_) -> None:
        if self.stress.state() != QProcess.ProcessState.NotRunning:
            return
        s = self.stress_seen
        self.stress_button.setText("Start")
        if s.get("wrong"):
            text = f"Not stable: {s['wrong']:,} wrong results after {s['seconds']} s. Lower the clock speed, or move the voltage offset closer to 0."
        elif s.get("finished") and not self.stress_why:
            text = f"Passed: {s['seconds']} s without a wrong result. A longer test tells you more."
        else:
            text = self.stress_why or "The test broke off. If your tuning is strong, that can be the reason."
        self.stress_words.setText(text)

    def read_sensors(self) -> None:
        now = {**self.card.read(), **self.cpu.read()}
        self.seen = now
        for key, graph in self.graphs.items():
            total = now.get(f"{key}_total")
            graph.add(now.get(key), 1 if key in ("vram", "ram", "cpu_clock") else 0, f" of {total:.0f}" if total else "",
                      f" · hotspot {now['hotspot']:.0f} °C" if key == "temp" and "hotspot" in now else "")
        for group in (self.home_gauges, self.tune_gauges, self.cpu_gauges):
            for key, g in group.items():
                g.set(now.get(key), now.get(f"{key}_total"))

    def power_words(self, watts: int) -> str:
        normal = getattr(self, "normal", {}).get("power")
        return f"{watts} W ({100 * (watts - normal) / normal:+.0f}%)" if normal else f"{watts} W"

    def read_tuning(self) -> None:
        self.tune_loading = True
        try:
            self.tuning = gpu.Tuning()
            self.tuned, self.room, self.normal = self.tuning.read()
            self.tune_note.setText(self.tuning.name)
        except (gpu.LactError, KeyError, TypeError) as e:
            self.tuning, self.tuned, self.room, self.normal = None, {}, {}, {}
            self.tune_note.setText(str(e) if shutil.which("lact") else "Tuning needs LACT, a free app that controls the graphics card.")
        for key, s in self.slides.items():
            s.setEnabled(key in self.room)
            if key in self.room:
                s.setup(*self.room[key], self.tuned[key])
            else:
                s.value.setText("Not available")
        self.zero.setEnabled("zero_rpm" in self.room)
        self.zero.setChecked(bool(self.tuned.get("zero_rpm")))
        for b in self.tune_buttons.values():
            b.setEnabled(self.tuning is not None and "power" in self.room)
        now = CpuMode.get()
        for name, b in self.cpu_buttons.items():
            b.setEnabled(bool(now))
            b.setChecked(name == now)
        self.tune_loading = False
        self.mark_tuning()

    def preset_watts(self) -> dict[str, int]:
        low, high = self.room["power"]
        normal = self.normal.get("power") or self.tuned["power"]
        return {"Quiet": round(max(low, normal * .85)), "Balanced": round(normal), "Rage": round(high)}

    def mark_tuning(self) -> None:
        changes = self.tune_changes()
        self.apply.setEnabled(bool(changes))
        self.discard.setEnabled(bool(changes))
        if not self.tuning or "power" not in self.room:
            self.tune_words.setText("")
            return
        custom = set(self.tuning.custom)
        watts = {round(w): n for n, w in self.preset_watts().items()}.get(self.slides["power"].bar.value())
        if changes.keys() - {"power"} or custom - {"voltage_offset"} or not watts:
            name = "Custom"
        else:
            name = "Default" if watts == "Balanced" and not custom else watts
        self.tune_buttons[name].setChecked(True)
        volts = self.tuned.get("voltage")
        self.tune_words.setText({"Default": "Factory settings.", "Quiet": "Less power, for a cooler and quieter card.", "Balanced": "The normal power limit.",
                                 "Rage": "The most power this card allows. More heat and noise.", "Custom": "Your own settings."}[name] +
                                (f" Your {volts} mV voltage offset is on." if volts else ""))

    def tune_changes(self) -> dict:
        if not self.tuning:
            return {}
        out = {k: s.bar.value() for k, s in self.slides.items() if k in self.room and s.bar.value() != round(self.tuned[k])}
        if "zero_rpm" in self.room and self.zero.isChecked() != self.tuned["zero_rpm"]:
            out["zero_rpm"] = self.zero.isChecked()
        return out

    def tune_edited(self, *_) -> None:
        if not getattr(self, "tune_loading", True):
            self.mark_tuning()

    def tune_preset(self, name: str) -> None:
        if name == "Custom":
            self.mark_tuning()
        elif name == "Default":
            volts = self.tuned.get("voltage")
            if self.ask("Factory settings", "Put clock speed, voltage, memory, fan and power back to factory settings?" +
                        (f"\n\nThis also removes your {volts} mV voltage offset. Balanced keeps it." if volts else ""), "Reset"):
                self.try_tuning(self.tuning.factory)
            else:
                self.mark_tuning()
        else:
            self.slides["power"].bar.setValue(self.preset_watts()[name])
            if self.tune_changes():
                self.apply_tuning()
            self.mark_tuning()

    def apply_tuning(self) -> None:
        changes = self.tune_changes()
        if changes:
            self.try_tuning(lambda: self.tuning.apply(changes))

    def try_tuning(self, change) -> None:
        try:
            seconds = change()
            keep = self.keep("Tuning", max(2, seconds - 1))
            try:
                self.tuning.keep() if keep else self.tuning.undo()
            except gpu.LactError:
                if keep:
                    raise
        except gpu.LactError as e:
            self.warn("Tuning", e)
        self.read_tuning()

    def set_cpu(self, name: str) -> None:
        try:
            CpuMode.set(name)
        except RuntimeError as e:
            self.warn("CPU Tuning", e)
        now = CpuMode.get()
        if now:
            self.cpu_buttons[now].setChecked(True)

    # -------------------------------------------------------------- window

    def text_size(self, change: int) -> None:
        self.text = max(8, min(18, self.text + change))
        QApplication.instance().setStyleSheet(style(self.text))
        QSettings("fsr-game-hub", "window").setValue("text", self.text)

    def closeEvent(self, event) -> None:
        if self.job is not None:
            event.ignore()      # Steam is closed right now; finish and open it again
            return
        self.timer.stop()
        self.stress.kill()
        self.stress.waitForFinished(2000)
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
