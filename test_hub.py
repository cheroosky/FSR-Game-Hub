"""The launcher, Steam's settings, the library, and the window. Uses temporary folders and never the real Steam."""

import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import gpu
import library
import steam_config as sc
from profiles import PRESETS, Profile, Store, anti_cheat, app_id_from, describe, launch_plan

HERE = Path(__file__).resolve().parent
PROTON = ["reaper", "SteamLaunch", "AppId=42", "--", "/x/GE-Proton/proton", "waitforexitandrun", "game.exe"]
LOCAL = '''"UserLocalConfigStore"
{
\t"Software"
\t{
\t\t"Valve"
\t\t{
\t\t\t"Steam"
\t\t\t{
\t\t\t\t"apps"
\t\t\t\t{
\t\t\t\t\t"42"
\t\t\t\t\t{
\t\t\t\t\t\t"LastPlayed"\t\t"1"
\t\t\t\t\t\t"note"\t\t"a \\"quoted\\" {brace} \\\\ // text"
\t\t\t\t\t}
\t\t\t\t\t"43"
\t\t\t\t\t{
\t\t\t\t\t\t"LaunchOptions"\t\t"FOO=\\"a b\\" %command% -novid"
\t\t\t\t\t}
\t\t\t\t}
\t\t\t}
\t\t}
\t}
\t"after"\t\t"kept"
}
'''


class Temp(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.dir = Path(t.name)

    def file(self, name, data=b"x"):
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p


class Launching(Temp):
    def plan(self, method="fsr", argv=PROTON, env=None, cheat="", **settings):
        with mock.patch("profiles.find_tool", lambda name, env: f"/bin/{name}"):
            return launch_plan(Profile(**settings), method, argv, env or {}, cheat, self.dir)

    def test_standard_changes_nothing(self):
        self.assertEqual(self.plan(), ({}, []))

    def test_fsr4(self):
        self.assertEqual(self.plan(fsr4=True)[0], {"PROTON_FSR4_UPGRADE": "1"})
        env, _ = self.plan("optiscaler", fsr4=True, frame_gen=True)
        self.assertEqual(env["PROTON_USE_OPTISCALER"], "1")
        self.assertIn("FrameGen.FGOutput=fsrfg", env["PROTON_OPTISCALER_CONFIG"])
        self.assertEqual(self.plan("", fsr4=True)[0], {})

    def test_anti_cheat_games_never_get_injected_code(self):
        env, _ = self.plan("optiscaler", cheat="BattlEye", fsr4=True, frame_gen=True, sharpen=60)
        self.assertEqual(env, {})

    def test_linux_games_only_get_what_works_there(self):
        env, front = self.plan(argv=["./game"], fsr4=True, anti_lag=True, upscale=True, sharpen=60, fps_limit=60, gamemode=True)
        self.assertEqual(env, {"MANGOHUD_CONFIG": "no_display,fps_limit=60", "MANGOHUD": "1"})
        self.assertEqual(front, ["/bin/mangohud", "/bin/gamemoderun"])

    def test_your_own_launch_settings_win(self):
        self.assertEqual(self.plan(env={"PROTON_FSR4_UPGRADE": "4.0.2"}, fsr4=True)[0], {})

    def test_sharpening_writes_its_file(self):
        env, _ = self.plan(sharpen=60)
        self.assertIn("casSharpness = 0.60", Path(env["VKBASALT_CONFIG_FILE"]).read_text())

    def test_what_lagged_starts_mangohud_itself(self):
        self.assertEqual(self.plan(explain=True, overlay="Full", gamemode=True)[1], ["/bin/what-lagged", "/bin/gamemoderun"])

    def test_app_id(self):
        self.assertEqual(app_id_from(PROTON, {"SteamAppId": "7"}), "42")
        self.assertEqual(app_id_from(["x"], {"SteamAppId": "7"}), "7")
        self.assertEqual(app_id_from(["x"], {}), "")

    def shim(self, games: str | None, app_dir=HERE):
        home = self.dir / "home"
        if games is not None:
            self.file("home/.config/fsr-game-hub/games.json", games.encode())
        with mock.patch.object(sc, "SHIM", self.dir / "it's here/run"):
            sc.install_shim(app_dir)
            game = ["env", "AppId=42", "sh", "-c", 'echo "$DXVK_FRAME_RATE|$#|$1"; exit 7', "/x/proton", "two words $HOME 'q'"]
            env = {"HOME": str(home), "PATH": os.environ["PATH"], "LD_PRELOAD": ""}
            return subprocess.run([str(sc.SHIM), *game], env=env, capture_output=True, text=True, timeout=20)

    def test_the_real_launcher(self):
        saved = json.dumps({"42": {"profile": {"fps_limit": 60}, "method": "", "dir": str(self.dir)}})
        r = self.shim(saved.replace('"dir"', '"dir"'))
        # "/x/proton" is an argument here, so this counts as a Proton game
        self.assertEqual((r.stdout, r.returncode), ("60|1|two words $HOME 'q'\n", 7))

    def test_a_broken_hub_never_stops_a_game(self):
        for games, folder in ((None, HERE), ("{broken", HERE), ('{"42": 5}', HERE), ('{"42": {}}', HERE), ("{}", self.dir / "gone")):
            r = self.shim(games, folder)
            self.assertEqual((r.stdout, r.returncode), ("|1|two words $HOME 'q'\n", 7), games)


class Settings(Temp):
    def test_round_trip_and_odd_files(self):
        s = Store(self.dir / "a/games.json")
        s.save("42", PRESETS["Boost"], "fsr", self.dir)
        self.assertEqual(s.get("42"), PRESETS["Boost"])
        self.assertEqual(s.get("43"), Profile())
        self.assertEqual(Profile.load({"fsr4": "yes", "fps_limit": 61, "sharpen": 500, "overlay": "?", "new": 1}), Profile(sharpen=100))
        s.path.write_text("{broken")
        s.save("1", Profile(), "", self.dir)
        self.assertEqual(s.path.with_suffix(".broken").read_text(), "{broken")

    def test_descriptions_say_what_is_on(self):
        self.assertEqual([describe(p) for p in PRESETS.values()],
                         ["The game as it is", "FSR 4, extra frames, Anti-Lag", "FSR 4, Anti-Lag", "FSR 4, 60 FPS limit"])
        self.assertEqual(describe(Profile(gamemode=True)), "Game goes first")


class SteamFiles(Temp):
    def path(self, app):
        return sc.Steam._options_path("", app)

    def test_change_add_and_create(self):
        for app in ("42", "43", "99"):
            new = sc.set_value(LOCAL, self.path(app), 'A="b c" \\ %command%')
            self.assertEqual(sc.get_value(new, self.path(app)), 'A="b c" \\ %command%')
            self.assertIn('"after"\t\t"kept"', new)
        self.assertEqual(sc.set_value(LOCAL, self.path("43"), sc.get_value(LOCAL, self.path("43"))), LOCAL)

    def test_layouts_it_does_not_know_are_refused(self):
        for text in ('"Other"\n{\n}\n', LOCAL[:-3], "", LOCAL + "}"):
            with self.assertRaises((sc.SteamError, sc.core.HubError)):
                sc.set_value(text, self.path("42"), "x")

    def test_hook_keeps_your_options(self):
        for old, kept in (("", ""), ("FOO=1 %command% -novid", "FOO=1 %command% -novid"), ("-novid", "%command% -novid")):
            new = sc.hook(old)
            self.assertTrue(sc.is_hooked(new))
            self.assertEqual(sc.hook(new), new)
            self.assertEqual(sc.unhook(new), kept)
        self.assertTrue(sc.hook("FOO=1 %command% -novid").startswith("FOO=1 \""))

    def steam(self):
        self.file("userdata/1/config/localconfig.vdf", LOCAL.encode())
        self.file("config/config.vdf", b'"InstallConfigStore"\n{\n\t"Software"\n\t{\n\t\t"Valve"\n\t\t{\n\t\t\t"Steam"\n\t\t\t{\n\t\t\t}\n\t\t}\n\t}\n}\n')
        return sc.Steam(self.dir)

    def test_write(self):
        s = self.steam()
        with mock.patch.object(sc, "BACKUPS", self.dir / "b"), mock.patch.object(sc.Steam, "running", return_value=False):
            s.write({"42": sc.hook("")}, {"42": "GE-Proton11-17"})
        self.assertTrue(sc.is_hooked(s.options(["42"])["42"]))
        self.assertEqual(s.options(["43"])["43"], 'FOO="a b" %command% -novid')
        self.assertEqual(s.tools(), {"42": "GE-Proton11-17"})
        self.assertIn(LOCAL, [p.read_text() for p in (self.dir / "b").iterdir()])

    def test_never_writes_while_steam_is_open(self):
        s = self.steam()
        with mock.patch.object(sc.Steam, "running", return_value=True), self.assertRaises(sc.SteamError):
            s.write({"42": "x"}, {})
        self.assertEqual(s.user_config().read_text(), LOCAL)

    def test_newest_capable_ge_proton(self):
        full = b"PROTON_FSR4_UPGRADE PROTON_USE_OPTISCALER LOW_LATENCY_LAYER ENABLE_VKBASALT"
        for name, script in (("GE-Proton11-9", full), ("GE-Proton11-17-x86_64", full), ("GE-Proton12-1", b"old")):
            self.file(f"compatibilitytools.d/{name}/compatibilitytool.vdf", f'"compat_tools" {{ "{name}" {{ }} }}'.encode())
            self.file(f"compatibilitytools.d/{name}/proton", script)
        self.assertEqual(sc.Steam(self.dir).ge_proton(), "GE-Proton11-17-x86_64")


class Library(Temp):
    def look(self):
        return library.inspect(library.Game("1", "G", self.dir))

    def test_what_a_game_has(self):
        self.file("bin/game.exe")
        self.assertEqual(self.look().method, "")
        self.file("bin/nvngx_dlss.dll")
        self.assertEqual(self.look().method, "optiscaler")
        self.file("bin/amd_fidelityfx_dx12.dll")
        self.assertEqual(self.look().method, "fsr")

    def test_anti_cheat_locks(self):
        self.file("bin/game.exe"), self.file("bin/nvngx_dlss.dll"), self.file("EasyAntiCheat/setup.exe")
        g = self.look()
        self.assertEqual((g.cheat, g.method), ("Easy Anti-Cheat", ""))
        locks = library.locked(g)
        self.assertIn("banned", locks["fsr4"])
        self.assertEqual(library.fit(PRESETS["Boost"], locks), Profile(anti_lag=True, gamemode=True))
        self.assertEqual(anti_cheat(self.dir / "bin"), "")

    def test_the_hubs_own_old_files_are_not_the_games(self):
        self.file("game.exe"), self.file("amd_fidelityfx_dx12.dll")
        self.file(library.core.MANIFEST_FILENAME)
        with mock.patch.object(library.core, "read_manifest", return_value=mock.Mock(files=["amd_fidelityfx_dx12.dll"])):
            g = self.look()
        self.assertEqual((g.upscalers, g.old_install), ([], self.dir))

    def test_linux_games(self):
        self.file("game.x86_64")
        self.assertIn("directly on Linux", library.locked(self.look())["fsr4"])


class PowerLimit(Temp):
    def test_it_is_tried_then_kept(self):
        path, seen = self.dir / "s", []
        server = socket.socket(socket.AF_UNIX)
        server.bind(str(path)), server.listen()
        self.addCleanup(server.close)
        power = {"cap_current": 304.0, "cap_min": 212.0, "cap_max": 374.0, "cap_default": 304.0}

        def serve():
            while True:
                try:
                    c, _ = server.accept()
                except OSError:
                    return
                with c, c.makefile("rw") as f:
                    m = json.loads(f.readline())
                    seen.append(m)
                    data = {"list_devices": [{"id": "a", "name": "R", "device_type": "Dedicated"}, {"id": "b", "name": "i", "device_type": "Integrated"}],
                            "device_stats": {"power": power}, "set_power_cap": 5}.get(m["command"])
                    f.write(json.dumps({"status": "ok", "data": data}) + "\n")
        threading.Thread(target=serve, daemon=True).start()
        p = gpu.Power(path)
        self.assertEqual(p.set(250), 5)
        p.keep()
        self.assertEqual(seen[-2:], [{"command": "set_power_cap", "args": {"id": "a", "cap": 250.0}},
                                     {"command": "confirm_pending_config", "args": {"command": "confirm"}}])
        with self.assertRaises(gpu.LactError):
            p.set(900)
        self.assertEqual(sum(m["command"] == "set_power_cap" for m in seen), 1)

    def test_no_lact(self):
        with self.assertRaises(gpu.LactError):
            gpu.Power(self.dir / "none")


try:
    import app as hub
except ModuleNotFoundError as error:
    if error.name != "PySide6":
        raise
    hub = None


@unittest.skipIf(hub is None, "PySide6 is not installed in this Python environment")
class WindowTest(Temp):
    def setUp(self):
        super().setUp()
        self.qt = hub.QApplication.instance() or hub.QApplication([])
        self.steam = mock.Mock(root=self.dir, spec=sc.Steam)
        self.steam.ge_proton.return_value = "GE-Proton11-17"
        self.steam.options.return_value = {"1": "", "2": ""}
        self.steam.tools.return_value = {}
        with mock.patch.object(hub.gpu, "Power", side_effect=gpu.LactError("no")):
            self.w = hub.Window(Store(self.dir / "g.json"), self.steam, scan=False)
        self.addCleanup(self.w.close)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(hub, "find_tool", return_value="/bin/x").start()
        self.a = library.Game("1", "Alpha", self.dir, True, ["DLSS"])
        self.b = library.Game("2", "Beta", self.dir, False)
        self.w.show_games([self.a, self.b])

    def test_one_click_saves_a_preset(self):
        self.w.open_game(self.a)
        self.w.rows["overlay"].control.setCurrentText("Full")
        self.w.preset_buttons["Boost"].click()
        saved = self.w.store.get("1")
        self.assertTrue(saved.fsr4 and saved.frame_gen and saved.overlay == "Full")
        self.assertTrue(self.w.preset_buttons["Boost"].isChecked())
        self.w.rows["fps_limit"].control.setCurrentIndex(2)
        self.assertIn("own mix", self.w.state.text())
        self.assertEqual(self.w.waiting()[1], {"1": "GE-Proton11-17"})

    def test_looking_at_a_game_changes_nothing(self):
        self.w.open_game(self.a), self.w.go(0), self.w.open_game(self.b)
        self.assertFalse(self.w.store.path.exists())

    def test_presets_that_do_the_same_are_not_repeated(self):
        self.w.open_game(self.b)
        self.assertEqual([n for n, b in self.w.preset_buttons.items() if not b.isHidden()], ["Standard", "Boost", "Quiet"])
        self.assertFalse(self.w.rows["fsr4"].control.isEnabled())

    def test_text_size(self):
        before = self.w.facts.fontMetrics().height()
        with mock.patch.object(hub, "QSettings"):
            for _ in range(5):
                self.w.text_size(1)
        self.w.show()
        self.assertGreater(self.w.facts.fontMetrics().height(), before)

    def test_search(self):
        self.w.search.setText("alp")
        self.assertEqual([self.w.grid.item(i).isHidden() for i in range(2)], [False, True])

    def test_steam_is_left_alone_during_a_game(self):
        self.steam.game_running.return_value = True
        with mock.patch.object(hub, "install_shim"), mock.patch.object(hub.QMessageBox, "information") as told:
            self.w.setup_steam()
        told.assert_called_once()
        self.steam.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
