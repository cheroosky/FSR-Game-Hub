"""Desktop UI for per-game OptiScaler management on Linux Steam."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QMainWindow, QMessageBox, QPushButton,
    QScrollArea, QSplitter, QTextEdit, QVBoxLayout, QWidget,
)
from PySide6.QtCore import QUrl

import hub_core as core
from aod_status import aod_driver_available, aod_status_text
from profile_settings import FRAME_MODES, FSR_PRESETS, apply_profile, read_profile
from release_client import download_release, extract_7z, latest_release


CACHE = Path.home() / ".cache" / "fsr-game-hub"
STEAM_ROOTS = (Path.home() / ".local/share/Steam", Path.home() / ".steam/steam",
               Path.home() / ".var/app/com.valvesoftware.Steam/.local/share/Steam")


class ReleaseWorker(QThread):
    finished_path = Signal(str, str)
    failed = Signal(str)

    def __init__(self, archive: Path | None = None) -> None:
        super().__init__()
        self.archive = archive

    def run(self) -> None:
        try:
            release = latest_release()
            archive = self.archive or download_release(release, CACHE)
            extracted = extract_7z(archive, CACHE, release.sha256)
            self.finished_path.emit(str(extracted), release.tag)
        except Exception as error:
            self.failed.emit(str(error))


class HubWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("FSR Game Hub · unofficial OptiScaler manager")
        self.resize(1240, 800)
        self.games: list[core.GameInfo] = []
        self.source_dir: Path | None = None
        self.release_worker: ReleaseWorker | None = None
        self._pending_install: tuple[str, Path] | None = None
        self._loading_profile = False

        container = QWidget()
        outer = QVBoxLayout(container)
        title = QLabel("FSR Game Hub")
        title.setStyleSheet("font-size: 24px; font-weight: 700;")
        header = QHBoxLayout()
        header.addWidget(title)
        header.addStretch()
        smaller = QPushButton("Text −")
        smaller.setAccessibleName("Decrease text size")
        smaller.clicked.connect(lambda: self.adjust_font(-1))
        header.addWidget(smaller)
        larger = QPushButton("Text +")
        larger.setAccessibleName("Increase text size")
        larger.clicked.connect(lambda: self.adjust_font(1))
        header.addWidget(larger)
        outer.addLayout(header, 0)
        intro = QLabel("Install OptiScaler per Steam game, manage FSR 4 and frame generation settings, and restore files.")
        intro.setWordWrap(True)
        outer.addWidget(intro, 0)

        splitter = QSplitter()
        left = QWidget()
        left_layout = QVBoxLayout(left)
        refresh = QPushButton("Refresh Steam games")
        refresh.clicked.connect(self.refresh_games)
        left_layout.addWidget(refresh)
        self.game_search = QLineEdit()
        self.game_search.setPlaceholderText("Search installed games")
        self.game_search.setAccessibleName("Search installed Steam games")
        self.game_search.textChanged.connect(self.filter_games)
        left_layout.addWidget(self.game_search)
        self.game_list = QListWidget()
        self.game_list.setAccessibleName("Installed Steam games")
        self.game_list.currentRowChanged.connect(self.show_game)
        left_layout.addWidget(self.game_list)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setSpacing(12)
        self.game_title = QLabel("Select a game")
        self.game_title.setStyleSheet("font-size: 18px; font-weight: 600;")
        right_layout.addWidget(self.game_title)
        self.target_box = QComboBox()
        self.target_box.setAccessibleName("Game executable folder")
        self.target_box.currentIndexChanged.connect(self.show_target)
        target_row = QHBoxLayout()
        target_row.addWidget(self.target_box)
        choose_target = QPushButton("Choose folder")
        choose_target.clicked.connect(self.choose_folder)
        target_row.addWidget(choose_target)
        target_group = QGroupBox("Game executable folder")
        target_layout = QVBoxLayout(target_group)
        target_layout.addLayout(target_row)
        self.target_status = QLabel("Windows game files will be detected here.")
        self.target_status.setWordWrap(True)
        target_layout.addWidget(self.target_status)
        right_layout.addWidget(target_group)

        source_group = QGroupBox("OptiScaler release")
        source_layout = QHBoxLayout(source_group)
        self.source_label = QLabel("No release selected")
        self.source_label.setWordWrap(True)
        source_layout.addWidget(self.source_label, 1)
        download = QPushButton("Get official stable release")
        download.clicked.connect(self.get_release)
        source_layout.addWidget(download)
        import_button = QPushButton("Import verified .7z")
        import_button.clicked.connect(self.import_archive)
        source_layout.addWidget(import_button)
        right_layout.addWidget(source_group)

        controls = QGroupBox("Per-game settings")
        form = QFormLayout(controls)
        self.proxy = QComboBox()
        self.proxy.addItems(core.SUPPORTED_PROXY_DLLS)
        self.proxy.setAccessibleName("OptiScaler proxy DLL")
        form.addRow("Proxy DLL", self.proxy)
        self.fsr4 = QCheckBox("Request FSR 4 on this RDNA4 GPU")
        self.fsr4.setChecked(True)
        form.addRow(self.fsr4)
        self.fsr_preset = QComboBox()
        self.fsr_preset.addItems(FSR_PRESETS)
        self.fsr_preset.setAccessibleName("FSR 4 quality preset")
        self.fsr_preset.setToolTip("Leave on Game default unless you want to override the game's quality choice.")
        form.addRow("FSR 4 quality", self.fsr_preset)
        self.watermark = QCheckBox("Show FSR watermark to verify the active upscaler")
        self.watermark.setChecked(True)
        form.addRow(self.watermark)
        self.dlss_inputs = QCheckBox("Use DLSS inputs / GPU spoofing when the game needs it")
        self.dlss_inputs.setChecked(True)
        form.addRow(self.dlss_inputs)
        self.frame_mode = QComboBox()
        self.frame_mode.addItems(FRAME_MODES)
        self.frame_mode.setAccessibleName("Frame generation mode")
        self.frame_mode.setToolTip("Experimental FSR frame generation depends on the game's inputs. Confirm in the in-game overlay.")
        form.addRow("Frame generation", self.frame_mode)
        self.metrics = QCheckBox("Show MangoHud performance metrics in this game")
        self.metrics.setEnabled(shutil.which("mangohud") is not None)
        form.addRow(self.metrics)
        self.gamemode = QCheckBox("Use GameMode while this game runs")
        self.gamemode.setEnabled(shutil.which("gamemoderun") is not None)
        form.addRow(self.gamemode)
        right_layout.addWidget(controls)

        actions = QHBoxLayout()
        self.install_button = QPushButton("Install in selected game")
        self.install_button.clicked.connect(self.install_selected)
        actions.addWidget(self.install_button)
        update = QPushButton("Save settings · install if needed")
        update.setToolTip("For a new game, download the verified OptiScaler release and install it with these settings.")
        update.clicked.connect(self.save_settings)
        actions.addWidget(update)
        restore = QPushButton("Restore game files")
        restore.clicked.connect(self.restore_selected)
        actions.addWidget(restore)
        right_layout.addLayout(actions)

        launch_row = QHBoxLayout()
        self.launch_text = QTextEdit()
        self.launch_text.setReadOnly(True)
        self.launch_text.setFixedHeight(55)
        self.launch_text.setAccessibleName("Steam launch options to copy")
        launch_row.addWidget(self.launch_text, 1)
        copy = QPushButton("Copy Steam launch options")
        copy.clicked.connect(self.copy_launch)
        launch_row.addWidget(copy)
        right_layout.addLayout(launch_row)
        self.proxy.currentTextChanged.connect(self.refresh_launch)
        self.fsr4.toggled.connect(self.refresh_launch)
        self.metrics.toggled.connect(self.refresh_launch)
        self.gamemode.toggled.connect(self.refresh_launch)
        self.refresh_launch()

        gpu_group = QGroupBox("Radeon status and controls")
        gpu_layout = QVBoxLayout(gpu_group)
        self.gpu_status = QLabel("Reading GPU sensors…")
        self.gpu_status.setWordWrap(True)
        self.gpu_status.setAccessibleName("Live Radeon status")
        gpu_layout.addWidget(self.gpu_status)
        tools_row = QHBoxLayout()
        for label, command in (("Open LACT GPU tuning", "lact"), ("Open broad frame generation", "lsfg-vk-ui")):
            button = QPushButton(label)
            button.clicked.connect(lambda _checked=False, cmd=command: self.open_tool(cmd))
            tools_row.addWidget(button)
        gpu_layout.addLayout(tools_row)
        features_note = QLabel("FSR 4 quality and frame generation are configured per game above. "
                               "MangoHud shows in-game metrics; GameMode optimizes the system while a game runs. "
                               "LACT provides GPU clocks, power, fans, and profiles when its service is enabled.")
        features_note.setWordWrap(True)
        gpu_layout.addWidget(features_note)
        right_layout.addWidget(gpu_group)
        cpu_group = QGroupBox("AMD Ryzen AOD CPU tuning")
        cpu_layout = QVBoxLayout(cpu_group)
        self.aod_status = QLabel(aod_status_text(aod_driver_available()))
        self.aod_status.setWordWrap(True)
        self.aod_status.setAccessibleName("AMD Ryzen AOD availability")
        cpu_layout.addWidget(self.aod_status)
        aod_note = QLabel("AOD is a proposed Linux kernel driver for Ryzen PPT, TDC and EDC limits. "
                          "Changes would take effect after reboot; the current limits cannot be read back.")
        aod_note.setWordWrap(True)
        cpu_layout.addWidget(aod_note)
        right_layout.addWidget(cpu_group)
        self.gpu_timer = QTimer(self)
        self.gpu_timer.timeout.connect(self.refresh_gpu_status)
        self.gpu_timer.start(3000)
        self.refresh_gpu_status()
        note = QLabel("Confirm FSR 4 in the OptiScaler in-game overlay (Insert). Experimental frame generation may need game-specific setup. This app does not change Steam's saved launch options.")
        note.setWordWrap(True)
        right_layout.addWidget(note)
        right_layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(right)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        splitter.addWidget(scroll)
        splitter.setSizes([350, 800])
        outer.addWidget(splitter, 1)
        self.setCentralWidget(container)
        self.statusBar().showMessage("Ready")
        QShortcut(QKeySequence("Ctrl+R"), self, self.refresh_games)
        QShortcut(QKeySequence("Ctrl+L"), self, self.copy_launch)
        QShortcut(QKeySequence("Ctrl+F"), self, self.game_search.setFocus)
        QShortcut(QKeySequence("Ctrl++"), self, lambda: self.adjust_font(1))
        QShortcut(QKeySequence("Ctrl+-"), self, lambda: self.adjust_font(-1))
        self.refresh_games()

    def adjust_font(self, change: int) -> None:
        font = QApplication.font()
        font.setPointSize(max(9, min(20, font.pointSize() + change)))
        QApplication.setFont(font)

    def selected_game(self) -> core.GameInfo | None:
        row = self.game_list.currentRow()
        return self.games[row] if 0 <= row < len(self.games) else None

    def filter_games(self, query: str) -> None:
        needle = query.casefold().strip()
        for row, game in enumerate(self.games):
            self.game_list.item(row).setHidden(needle not in game.name.casefold())
        if self.selected_game() and self.game_list.item(self.game_list.currentRow()).isHidden():
            next_row = next((i for i in range(self.game_list.count())
                             if not self.game_list.item(i).isHidden()), -1)
            self.game_list.setCurrentRow(next_row)

    def selected_folder(self) -> Path | None:
        value = self.target_box.currentData()
        return Path(value) if value else None

    def refresh_games(self) -> None:
        roots = list(dict.fromkeys(p.resolve() for p in STEAM_ROOTS if p.is_dir()))
        if not roots:
            self.statusBar().showMessage("Steam library not found")
            return
        try:
            selected = self.selected_game()
            libraries = dict.fromkeys(lib.resolve() for root in roots
                                      for lib in core.discover_libraries(root))
            games = core.discover_games(libraries=libraries)
        except Exception as error:
            QMessageBox.warning(self, "Steam scan failed", str(error))
            return
        self.game_list.blockSignals(True)
        self.game_list.clear()
        self.games = games
        for game in self.games:
            self.game_list.addItem(f"{game.name}  ·  {game.app_id}")
        self.game_list.blockSignals(False)
        self.filter_games(self.game_search.text())
        self.statusBar().showMessage(f"Found {len(self.games)} installed Steam apps")
        if self.games:
            first = next((i for i in range(self.game_list.count())
                          if not self.game_list.item(i).isHidden()), -1)
            previous = next((i for i, game in enumerate(self.games)
                             if selected and game.game_dir == selected.game_dir
                             and not self.game_list.item(i).isHidden()), first)
            self.game_list.setCurrentRow(previous)
        else:
            self.show_game(-1)

    def show_game(self, row: int) -> None:
        game = self.selected_game()
        self.target_box.clear()
        if game is None:
            self.game_title.setText("Select a game")
            return
        self.game_title.setText(game.name)
        for candidate in core.find_executable_directories(game.game_dir):
            relative = candidate.exe_dir.relative_to(game.game_dir)
            suffix = " · check folder" if candidate.needs_manual_review else ""
            self.target_box.addItem(f"{relative} ({len(candidate.exes)} .exe){suffix}", str(candidate.exe_dir))
        self.show_target()

    def show_target(self) -> None:
        folder = self.selected_folder()
        if self._pending_install is not None:
            game = self.selected_game()
            if game is None or (game.app_id, folder) != self._pending_install:
                self._pending_install = None
                self.statusBar().showMessage("Queued install cancelled because the selection changed")
        self.proxy.setEnabled(True)
        if folder is None:
            self.target_status.setText("Choose a game executable folder.")
            return
        report = core.inspect_exe_directory(folder)
        inputs = ", ".join(report.upscaler_inputs) or "none detected"
        self.target_status.setText(f"{report.status}; upscaler DLLs: {inputs}. Detection is a hint; check the game's compatibility page.")
        managed = core.manifest_path_for(folder).is_file()
        try:
            if managed:
                manifest = core.read_manifest(folder)
                if manifest.proxy_dll not in core.SUPPORTED_PROXY_DLLS:
                    raise ValueError("The installed proxy DLL is unsupported")
                self.proxy.setCurrentText(manifest.proxy_dll)
                self.proxy.setEnabled(False)
                self.proxy.setToolTip("Restore this installation before changing its proxy DLL.")
            else:
                self.proxy.setToolTip("")
        except (core.HubError, ValueError) as error:
            self.target_status.setText(f"Cannot load managed installation: {error}")
            return
        original = core.read_optiscaler_ini(folder) if managed else None
        if original:
            profile = read_profile(original)
            self._loading_profile = True
            try:
                self.fsr4.setChecked(bool(profile["fsr4"]))
                self.fsr_preset.setCurrentText(str(profile["fsr_preset"]))
                self.frame_mode.setCurrentText(str(profile["frame_mode"]))
                self.watermark.setChecked(bool(profile["watermark"]))
                self.dlss_inputs.setChecked(bool(profile["dlss_inputs"]))
            finally:
                self._loading_profile = False
            self.refresh_launch()
        else:
            self.fsr4.setChecked(True)
            self.fsr_preset.setCurrentText("Game default")
            self.frame_mode.setCurrentText("Game default")
            self.watermark.setChecked(True)
            self.dlss_inputs.setChecked(True)
            self.refresh_launch()

    def choose_folder(self) -> None:
        game = self.selected_game()
        if game is None:
            return
        chosen = QFileDialog.getExistingDirectory(self, "Choose game executable folder", str(game.game_dir))
        if not chosen:
            return
        folder = Path(chosen).resolve()
        if not folder.is_relative_to(game.game_dir.resolve()) or not any(p.suffix.lower() == ".exe" for p in folder.iterdir() if p.is_file()):
            QMessageBox.warning(self, "Invalid folder", "Choose a folder inside this game containing a Windows .exe file.")
            return
        self.target_box.addItem(str(folder.relative_to(game.game_dir)), str(folder))
        self.target_box.setCurrentIndex(self.target_box.count() - 1)

    def get_release(self) -> None:
        if self.release_worker is not None and self.release_worker.isRunning():
            return
        self.source_label.setText("Downloading and verifying official release…")
        self.release_worker = ReleaseWorker()
        self.release_worker.finished_path.connect(self.release_ready)
        self.release_worker.failed.connect(lambda message: self.release_error(message))
        self.release_worker.start()

    def release_ready(self, path: str, tag: str) -> None:
        self.source_dir = Path(path)
        self.source_label.setText(f"Official {tag} · SHA-256 verified")
        self.statusBar().showMessage("Official release ready")
        pending = self._pending_install
        self._pending_install = None
        if pending is not None:
            game, folder = self.selected_game(), self.selected_folder()
            if game is None or game.app_id != pending[0] or folder != pending[1]:
                self.statusBar().showMessage("Release ready; select the original game folder and save settings again")
                return
            self.install_selected()

    def release_error(self, message: str) -> None:
        self._pending_install = None
        self.source_label.setText("Release unavailable")
        QMessageBox.warning(self, "Release download failed", message)

    def import_archive(self) -> None:
        if self.release_worker is not None and self.release_worker.isRunning():
            self.statusBar().showMessage("Wait for the current release operation to finish")
            return
        filename, _filter = QFileDialog.getOpenFileName(self, "Import OptiScaler archive", str(Path.home()), "7z archives (*.7z)")
        if not filename:
            return
        self.source_label.setText("Verifying and extracting imported release…")
        self.release_worker = ReleaseWorker(Path(filename))
        self.release_worker.finished_path.connect(self.release_ready)
        self.release_worker.failed.connect(self.release_error)
        self.release_worker.start()

    def _profile_content(self, folder: Path) -> str:
        original = core.read_optiscaler_ini(folder)
        if original is None:
            raise ValueError("OptiScaler.ini is missing from this game")
        return apply_profile(
            original,
            fsr4=self.fsr4.isChecked(),
            frame_mode=self.frame_mode.currentText(),
            watermark=self.watermark.isChecked(),
            dlss_inputs=self.dlss_inputs.isChecked(),
            fsr_preset=self.fsr_preset.currentText(),
        )

    def install_selected(self) -> None:
        game, folder = self.selected_game(), self.selected_folder()
        if game is None or folder is None:
            QMessageBox.information(self, "Select game", "Choose a game executable folder first.")
            return
        if not any(p.suffix.lower() == ".exe" for p in folder.iterdir() if p.is_file()):
            QMessageBox.warning(self, "No Windows executable", "Choose the folder containing the game's Windows .exe file.")
            return
        if self.source_dir is None or not (self.source_dir / "OptiScaler.ini").is_file():
            self.source_dir = None
            self._pending_install = (game.app_id, folder)
            self.statusBar().showMessage(f"Getting OptiScaler, then installing for {game.name}…")
            self.get_release()
            return
        # Validate the release INI before modifying any game file.
        template = self.source_dir / "OptiScaler.ini"
        try:
            CACHE.mkdir(parents=True, exist_ok=True)
            configured = apply_profile(template.read_text(encoding="utf-8", errors="replace"),
                                       fsr4=self.fsr4.isChecked(),
                                       frame_mode=self.frame_mode.currentText(), watermark=self.watermark.isChecked(),
                                       dlss_inputs=self.dlss_inputs.isChecked(), fsr_preset=self.fsr_preset.currentText())
            # Preserve the verified cached source by configuring a temporary copy.
            from tempfile import TemporaryDirectory
            with TemporaryDirectory(prefix="fsr-hub-install-", dir=CACHE) as scratch:
                staged = Path(scratch) / "release"
                shutil.copytree(self.source_dir, staged)
                (staged / "OptiScaler.ini").write_text(configured, encoding="utf-8")
                try:
                    core.install_optiscaler(staged, folder, self.proxy.currentText())
                except core.FileCollisionError as collision:
                    choice = QMessageBox.question(self, "Files already exist",
                        "These files already exist and will be backed up before replacement:\n" +
                        "\n".join(collision.collisions[:20]) + "\n\nContinue?")
                    if choice != QMessageBox.StandardButton.Yes:
                        return
                    core.install_optiscaler(staged, folder, self.proxy.currentText(), overwrite=True)
        except Exception as error:
            QMessageBox.warning(self, "Install failed", str(error))
            return
        self.show_target()
        self.statusBar().showMessage(f"Installed for {game.name}; copy Steam launch options below")

    def save_settings(self) -> None:
        folder = self.selected_folder()
        if folder is None:
            QMessageBox.information(self, "Select game", "Choose a game executable folder first.")
            return
        if not core.manifest_path_for(folder).is_file():
            self.install_selected()
            return
        try:
            configured = self._profile_content(folder)
            core.write_optiscaler_ini(folder, configured)
        except Exception as error:
            QMessageBox.warning(self, "Settings failed", str(error))
            return
        self.statusBar().showMessage("Per-game settings saved. Confirm in the in-game overlay.")

    def restore_selected(self) -> None:
        folder = self.selected_folder()
        if folder is None or not core.manifest_path_for(folder).is_file():
            QMessageBox.information(self, "Nothing to restore", "This folder has no hub-managed OptiScaler install.")
            return
        if QMessageBox.question(self, "Restore game files", "Remove this hub's files and restore its backups?") != QMessageBox.StandardButton.Yes:
            return
        try:
            core.rollback_install(folder)
        except Exception as error:
            QMessageBox.warning(self, "Restore failed", str(error))
            return
        self.show_target()
        if core.manifest_path_for(folder).exists():
            self.statusBar().showMessage("Some edited files or missing backups need attention; Restore can be retried")
        else:
            self.statusBar().showMessage("Managed files restored")

    def refresh_launch(self) -> None:
        self.launch_text.setPlainText(core.build_launch_options(
            self.proxy.currentText(), self.fsr4.isChecked(),
            mangohud=self.metrics.isChecked(), gamemode=self.gamemode.isChecked(),
        ))

    def refresh_gpu_status(self) -> None:
        """Show read-only sensor data for the discrete Radeon when available."""
        drm = Path("/sys/class/drm")
        card = next((p for p in drm.glob("card[0-9]*")
                     if (p / "device/device").exists()
                     and (p / "device/device").read_text().strip().lower() == "0x7550"), None)
        if card is None:
            self.gpu_status.setText("Radeon RX 9070 XT sensors are unavailable here.")
            return
        hwmon = next((card / "device/hwmon").glob("hwmon*"), None)
        if hwmon is None:
            self.gpu_status.setText("Radeon detected; temperature sensors are unavailable.")
            return
        def reading(name: str, divisor: float = 1.0) -> str | None:
            try:
                return f"{int((hwmon / name).read_text().strip()) / divisor:.0f}"
            except (OSError, ValueError):
                return None
        temp = reading("temp1_input", 1000)
        hotspot = reading("temp2_input", 1000)
        power = reading("power1_average", 1_000_000)
        fan = reading("fan1_input")
        parts = ["RX 9070 XT"]
        if temp: parts.append(f"GPU {temp}°C")
        if hotspot: parts.append(f"hotspot {hotspot}°C")
        if power: parts.append(f"{power} W")
        if fan: parts.append(f"fan {fan} RPM")
        parts.append("GPU tuning opens in LACT; game graphics stay in the controls above.")
        self.gpu_status.setText(" · ".join(parts))

    def copy_launch(self) -> None:
        QApplication.clipboard().setText(self.launch_text.toPlainText())
        self.statusBar().showMessage("Launch options copied; paste into Steam game Properties → Launch Options")

    def open_tool(self, command: str) -> None:
        binary = shutil.which(command)
        if binary:
            subprocess.Popen([binary], start_new_session=True)
        else:
            url = core.LACT_URL if command == "lact" else core.LSFG_VK_UI_URL
            QDesktopServices.openUrl(QUrl(url))

    def closeEvent(self, event) -> None:
        if self.release_worker is not None and self.release_worker.isRunning():
            self.statusBar().showMessage("Release operation in progress; close the hub when it finishes")
            event.ignore()
            return
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    font = app.font()
    font.setPointSize(max(11, font.pointSize()))
    app.setFont(font)
    window = HubWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
