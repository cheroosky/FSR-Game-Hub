"""GUI workflow checks using temporary game and release directories."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import hub_core

try:
    import app as hub_app
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    hub_app = None


SAMPLE_INI = (
    "[FrameGen]\nEnabled=auto\nFGInput=auto\nFGOutput=auto\n"
    "[FSR]\nFsr4Update=auto\nFsr4Preset=auto\nFsr4EnableWatermark=auto\n"
    "[Spoofing]\nDxgi=auto\n"
)


@unittest.skipIf(hub_app is None, "PySide6 is not installed in this Python environment")
class AutoInstallTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = hub_app.QApplication.instance() or hub_app.QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.game_dirs = []
        games = []
        for number in (1, 2):
            game_dir = self.root / f"game{number}"
            game_dir.mkdir()
            (game_dir / "game.exe").write_bytes(b"exe")
            self.game_dirs.append(game_dir)
            games.append(hub_core.GameInfo(str(number), f"Game {number}", self.root,
                                           game_dir.name, game_dir, self.root / f"appmanifest_{number}.acf"))
        self.source = self.root / "release"
        self.source.mkdir()
        (self.source / "OptiScaler.dll").write_bytes(b"dll")
        (self.source / "OptiScaler.ini").write_text(SAMPLE_INI)
        cache = self.root / "cache"
        cache.mkdir()
        cache_patch = patch.object(hub_app, "CACHE", cache)
        cache_patch.start()
        self.addCleanup(cache_patch.stop)
        with patch.object(hub_app, "STEAM_ROOTS", (self.root,)), \
             patch.object(hub_app.core, "discover_games", return_value=games):
            self.window = hub_app.HubWindow()
        self.addCleanup(self.window.close)

    def test_save_fetches_release_then_installs_with_selected_settings(self):
        self.window.fsr_preset.setCurrentText("Quality")
        with patch.object(self.window, "get_release") as get_release:
            self.window.save_settings()
        get_release.assert_called_once_with()
        self.assertFalse(hub_core.manifest_path_for(self.game_dirs[0]).exists())
        self.window.release_ready(str(self.source), "vtest")
        self.assertTrue(hub_core.manifest_path_for(self.game_dirs[0]).exists())
        self.assertTrue((self.game_dirs[0] / "dxgi.dll").exists())
        self.assertIn("Fsr4Preset=1", (self.game_dirs[0] / "OptiScaler.ini").read_text())
        self.assertIsNone(self.window._pending_install)

    def test_queued_install_cancels_when_game_changes(self):
        with patch.object(self.window, "get_release"):
            self.window.save_settings()
        self.window.game_list.setCurrentRow(1)
        self.window.release_ready(str(self.source), "vtest")
        self.assertFalse(any(hub_core.manifest_path_for(game_dir).exists()
                             for game_dir in self.game_dirs))
        self.assertIsNone(self.window._pending_install)

    def test_download_failure_clears_queued_install(self):
        with patch.object(self.window, "get_release"):
            self.window.save_settings()
        with patch.object(hub_app.QMessageBox, "warning"):
            self.window.release_error("offline")
        self.assertIsNone(self.window._pending_install)
        self.assertFalse(hub_core.manifest_path_for(self.game_dirs[0]).exists())

    def test_managed_proxy_and_restore_after_settings_save(self):
        self.window.source_dir = self.source
        self.window.proxy.setCurrentText("winmm.dll")
        self.window.install_selected()
        self.window.game_list.setCurrentRow(1)
        self.window.proxy.setCurrentText("dxgi.dll")
        self.window.game_list.setCurrentRow(0)
        self.assertEqual(self.window.proxy.currentText(), "winmm.dll")
        self.assertFalse(self.window.proxy.isEnabled())
        self.assertIn("WINEDLLOVERRIDES=winmm=n,b", self.window.launch_text.toPlainText())
        self.window.fsr_preset.setCurrentText("Quality")
        self.window.save_settings()
        hub_core.rollback_install(self.game_dirs[0])
        self.assertFalse(hub_core.manifest_path_for(self.game_dirs[0]).exists())
        self.assertFalse((self.game_dirs[0] / "OptiScaler.ini").exists())

    def test_queue_stays_cancelled_after_switching_back(self):
        with patch.object(self.window, "get_release"):
            self.window.save_settings()
        self.window.game_list.setCurrentRow(1)
        self.window.game_list.setCurrentRow(0)
        self.window.release_ready(str(self.source), "vtest")
        self.assertFalse(hub_core.manifest_path_for(self.game_dirs[0]).exists())

    def test_close_during_download_keeps_worker_alive(self):
        from unittest.mock import Mock
        self.window.release_worker = Mock()
        self.window.release_worker.isRunning.return_value = True
        event = Mock()
        self.window.closeEvent(event)
        event.ignore.assert_called_once()
        self.window.release_worker = None

    def test_external_ini_edit_after_hub_save_is_preserved(self):
        self.window.source_dir = self.source
        self.window.install_selected()
        self.window.save_settings()
        ini = self.game_dirs[0] / "OptiScaler.ini"
        ini.write_text(ini.read_text() + "; external edit\n")
        hub_core.rollback_install(self.game_dirs[0])
        self.assertTrue(ini.exists())
        self.assertTrue(hub_core.manifest_path_for(self.game_dirs[0]).exists())

    def test_settings_save_then_restore_reinstates_original_ini(self):
        folder = self.game_dirs[0]
        (folder / "OptiScaler.ini").write_text("original game configuration\n")
        hub_core.install_optiscaler(self.source, folder, "dxgi.dll", overwrite=True)
        self.window.show_target()
        self.window.fsr_preset.setCurrentText("Quality")
        self.window.save_settings()
        hub_core.rollback_install(folder)
        self.assertEqual((folder / "OptiScaler.ini").read_text(), "original game configuration\n")
        self.assertFalse(hub_core.manifest_path_for(folder).exists())


if __name__ == "__main__":
    unittest.main()
