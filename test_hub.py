"""The launcher, Steam's settings, the library, and the window. Uses temporary folders and never the real Steam."""

import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import elsewhere
import gpu
import library
import native
import steam_config as sc
import system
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
        (self.dir / "layer.so").touch()
        for name, value in (("LAYER", self.dir / "layer.so"), ("layer_file", lambda: self.dir / "vulkan/layer.json")):
            patch = mock.patch.object(native, name, value)      # never the real Vulkan folder
            patch.start()
            self.addCleanup(patch.stop)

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

    def test_optiscaler_for_games_with_fsr(self):
        env, _ = self.plan(optiscaler=True)
        self.assertEqual(env, {"PROTON_USE_OPTISCALER": "1"})
        self.assertNotIn("PROTON_USE_OPTISCALER", self.plan(optiscaler=True, frame_gen=True, fsr4=True, cheat="BattlEye")[0])

    def test_vsync_and_filtering(self):
        env, _ = self.plan(argv=["./game"], vsync="Enhanced", anisotropic=16)
        self.assertEqual(env, {"MESA_VK_WSI_PRESENT_MODE": "mailbox", "vblank_mode": "3", "RADV_TEX_ANISO": "16"})

    def test_anti_cheat_games_never_get_injected_code(self):
        env, _ = self.plan("optiscaler", cheat="BattlEye", fsr4=True, frame_gen=True, sharpen=60)
        self.assertEqual(env, {})

    def test_linux_games_only_get_what_works_there(self):
        env, front = self.plan(argv=["./game"], fsr4=True, anti_lag=True, upscale=True, sharpen=60, fps_limit=60, gamemode=True)
        self.assertEqual(env, {"MANGOHUD_CONFIG": "no_display,fps_limit=60", "MANGOHUD": "1", "FGH_LAYER": "1", "FGH_ANTI_LAG": "1"})
        self.assertEqual(front, ["/bin/mangohud", "/bin/gamemoderun"])

    def test_our_own_layer(self):
        env, _ = self.plan("", any_frames=True, anti_lag=True, anti_lag_max=True, boost=True)
        self.assertEqual({k: v for k, v in env.items() if k.startswith("FGH")},
                         {"FGH_LAYER": "1", "FGH_FRAME_GEN": "1", "FGH_ANTI_LAG": "2", "FGH_BOOST": "1"})
        self.assertEqual(json.loads(native.layer_file().read_text())["layer"]["library_path"], str(native.LAYER))
        for argv in (PROTON, ["./game"]):
            env, _ = self.plan(argv=argv, cheat="BattlEye", any_frames=True, anti_lag=True, anti_lag_max=True, boost=True)
            self.assertFalse([k for k in env if k.startswith("FGH")])

    def test_the_low_latency_layer_that_hangs_amd_cards_stays_off(self):
        for name, on in (("GE-Proton11-17-x86_64", False), ("GE-Proton11-19", True), ("GE-Proton12-1", True), ("Proton Experimental", True)):
            env, _ = self.plan(argv=[*PROTON[:4], f"/x/{name}/proton", "waitforexitandrun", "game.exe"], anti_lag=True)
            self.assertEqual("LOW_LATENCY_LAYER" in env, on, name)

    def test_only_one_kind_of_extra_frames(self):
        self.assertNotIn("FGH_FRAME_GEN", self.plan("optiscaler", frame_gen=True, any_frames=True)[0])
        env, _ = self.plan("fsr", ai_frames=True, any_frames=True)
        self.assertNotIn("FGH_FRAME_GEN", env)
        self.assertEqual(env["MLFG_UPGRADE"], "1")
        self.assertIn("FGH_FRAME_GEN", self.plan("", ai_frames=True, any_frames=True)[0])

    def test_without_the_layer_nothing_changes(self):
        native.LAYER.unlink()
        self.assertEqual(self.plan("", any_frames=True, boost=True), ({}, []))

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
        for key in ("fsr4", "any_frames", "anti_lag_max", "boost"):
            self.assertIn("banned", locks[key])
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


class Elsewhere(Temp):
    """Games outside Steam, in a made-up home folder."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(elsewhere, "HOME", self.dir)
        patch.start()
        self.addCleanup(patch.stop)
        self.shelf = elsewhere.Shelf(self.dir / "library.json")

    def script(self, name, text):
        p = self.file(name, ("#!/bin/sh\n" + text).encode())
        p.chmod(0o755)
        return p

    def entry(self, name, command, title="Some Game", more="", kinds="Game;ActionGame;"):
        return self.file(f"share/applications/{name}.desktop", f"[Desktop Entry]\nType=Application\nName={title}\nExec={command}\nCategories={kinds}\n{more}".encode())

    def find(self):
        return {g.name: g for g in elsewhere.installed(self.shelf, "GE-Proton11-17", dirs=[self.dir / "share"], home=self.dir)}

    def test_menu_entry_leads_through_its_scripts_to_the_game(self):
        self.file("Stuff/Big Game/bin/game.exe")
        inner = self.script("tools/start.sh", 'PROTONPATH=/x/GE-Proton11-16\ncd "$HOME/Stuff/Big Game/bin"\numu-run ./game.exe\n')
        self.entry("big", self.script("outer.sh", f'exec "{inner}"\n'), "Big & Loud")
        g = self.find()["Big & Loud"]
        self.assertEqual((g.dir, g.runner, g.proton, g.windows, g.missing), (self.dir / "Stuff/Big Game", "ge", "GE-Proton11-16", True, False))

    def test_a_shortcut_without_its_game_says_so(self):
        self.entry("gone", self.script("gone.sh", f"cd '{self.dir}/Games/Gone'\nproton run '{self.dir}/Games/Gone/gone.exe'\n"), "Gone")
        g = self.find()["Gone"]
        self.assertTrue(g.missing)
        self.assertEqual(library.fit(PRESETS["Boost"], elsewhere.locks(g)), Profile())

    def test_programs_that_are_not_games_stay_out(self):
        run = self.script("a.sh", "true\n")
        self.entry("steamgame", "steam steam://rungameid/5", "On Steam")
        self.entry("tool", run, "Tool", kinds="Game;Utility;")
        self.entry("hub", run, "Some Launcher")
        self.entry("hidden", run, "Hidden", "NoDisplay=true\n")
        self.entry("dead", self.dir / "nothing", "Dead")
        self.entry("broken", '"unclosed', "Broken")
        self.file("share/applications/odd.desktop", b"\xff\xfe not a menu entry")
        self.assertEqual(self.find(), {})

    def test_launchers_with_their_own_frame_generation_are_left_alone(self):
        self.file("G/bin/big.exe")
        run = self.script("own.sh", f"cd '{self.dir}/G'\nexport FRAME_GENERATION=mvfg PROTONPATH=GE-Proton11-17\n./run.sh big.exe\n")
        self.entry("own", run, "Own", f"Actions=Fast;Lost;\n[Desktop Action Fast]\nName=Fast mode\nExec={run} --fast\n")
        g = self.find()["Own"]
        self.assertEqual((g.runner, g.actions), ("own", [("Fast mode", [str(run), "--fast"])]))
        self.assertEqual(library.fit(PRESETS["Boost"], elsewhere.locks(g)), Profile())
        command, env, _ = elsewhere.plan(g, PRESETS["Boost"], {"A": "1"}, g.actions[0][1])
        self.assertEqual((command, env), ([str(run), "--fast"], {"A": "1"}))

    def test_settings_reach_a_ge_proton_launcher(self):
        g = library.Game("a", "A", self.dir, True, ["FSR 3.1"], source="App menu", command=["/x/a.sh"], runner="ge", proton="GE-Proton11-16")
        command, env, _ = elsewhere.plan(g, Profile(fsr4=True, anti_lag=True), {})
        self.assertEqual((command, env["PROTON_FSR4_UPGRADE"]), (["/x/a.sh"], "1"))
        self.assertNotIn("LOW_LATENCY_LAYER", env)      # 11-16 can hang AMD cards with it
        g.cheat = "BattlEye"
        self.assertNotIn("ENABLE_VKBASALT", elsewhere.plan(g, Profile(sharpen=60), {})[1])
        g.runner = "proton"
        self.assertIn("fsr4", elsewhere.locks(g))

    def test_mods_and_overlays_of_the_launcher_are_respected(self):
        g = library.Game("a", "A", self.dir, True, ["DLSS"], source="App menu", runner="ge", own_dlls=True, own_overlay=True)
        self.assertLessEqual({"fsr4", "optiscaler", "frame_gen", "overlay"}, elsewhere.locks(g).keys())
        self.assertNotIn("sharpen", elsewhere.locks(g))

    def test_same_game_once_and_other_ways_to_start_it(self):
        self.file("Games/Thing/thing.exe")
        a, b = (self.script(f"Games/{n}.sh", f"cd '{self.dir}/Games/Thing'\nproton run ./thing.exe\n") for n in ("a", "b"))
        self.entry("thing", a, "The Thing")
        found = self.find()
        self.assertEqual(list(found), ["The Thing"])
        self.assertEqual(found["The Thing"].actions, [("b", [str(b)])])
        steam = [library.Game("1", "Thing", self.dir / "Games/Thing")]
        self.assertEqual(elsewhere.installed(self.shelf, "", steam, [self.dir / "share"], self.dir), [])

    def test_a_plain_game_folder_starts_with_umu(self):
        self.file("Games/Loose Game/setup.exe"), self.file("Games/_old/old.exe")
        self.assertEqual(self.find(), {})
        exe = self.file("Games/Loose Game/Loose Game.exe")
        with mock.patch.object(elsewhere, "find_tool", return_value="/bin/umu-run"):
            g = self.find()["Loose Game"]
        command, env, folder = elsewhere.plan(g, Profile(), {})
        self.assertEqual((command, folder, env["PROTONPATH"]), (["/bin/umu-run", str(exe)], exe.parent, "GE-Proton11-17"))
        self.assertIn("loose-game", env["WINEPREFIX"])

    def test_lutris(self):
        db = self.file(".local/share/lutris/pga.db", b"")
        (self.dir / "L").mkdir()
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE games (id INTEGER, name TEXT, runner TEXT, directory TEXT, installed INTEGER)")
        con.executemany("INSERT INTO games VALUES (?,?,?,?,?)", [(1, "Lu", "wine", str(self.dir / "L"), 1), (2, "No", "wine", "", 0), (3, "St", "steam", "", 1)])
        con.commit(), con.close()
        found = self.find()
        self.assertEqual({n: (g.command, g.runner, g.missing) for n, g in found.items()}, {"Lu": (["lutris", "lutris:rungameid/1"], "own", False)})

    def test_heroic(self):
        (self.dir / "E").mkdir()
        self.file(".config/heroic/legendaryConfig/legendary/installed.json", json.dumps({"abc": {"title": "Epic One", "install_path": str(self.dir / "E"), "platform": "Windows"}}).encode())
        self.file(".config/heroic/gog_store/installed.json", json.dumps({"installed": [{"appName": "7", "install_path": str(self.dir / "gone"), "platform": "linux"}]}).encode())
        self.file(".config/heroic/store_cache/gog_library.json", json.dumps({"games": [{"app_name": "7", "title": "Gog One"}]}).encode())
        self.file(".config/heroic/sideload_apps/library.json", b"broken")
        found = self.find()
        self.assertEqual((found["Epic One"].command, found["Epic One"].windows, found["Epic One"].missing), (["xdg-open", "heroic://launch/legendary/abc"], True, False))
        self.assertTrue(found["Gog One"].missing)

    def test_added_and_hidden(self):
        exe = self.file("far/away/Mine/mine.exe")
        self.shelf.add(exe), self.shelf.add(exe)
        g = self.find()["Mine"]
        self.assertEqual((g.source, g.dir), ("Added by you", exe.parent))
        self.shelf.hide(g)
        self.assertEqual(self.find(), {})
        self.shelf.show_all()
        self.assertEqual(list(self.find()), ["Mine"])
        self.shelf.path.write_text("[broken")
        self.assertEqual(self.find(), {})


class FakeLact:
    """Answers like LACT 0.10 and remembers what it was told."""

    def __init__(self, path, config=None):
        self.config = config or {"fan_control_enabled": False, "power_cap": 304.0, "voltage_offset": -40}
        self.pending, self.seen = None, []
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(path)), self.server.listen()
        threading.Thread(target=self.serve, daemon=True).start()

    def answer(self, command, args):
        if command == "list_devices":
            return [{"id": "a", "name": "Radeon", "device_type": "Dedicated"}, {"id": "b", "name": "i", "device_type": "Integrated"}]
        if command == "get_gpu_config":
            return self.config
        if command == "device_stats":
            f = self.config.get("pmfw_options", {})
            return {"power": {"cap_current": self.config.get("power_cap", 304.0), "cap_min": 212.0, "cap_max": 374.0, "cap_default": 304.0},
                    "fan": {"control_enabled": False, "pmfw_info": {"target_temp": {"current": f.get("target_temperature", 70), "allowed_range": [25, 105]},
                            "acoustic_target": {"current": 1000, "allowed_range": [500, 3200]}, "zero_rpm_enable": f.get("zero_rpm", True)}}}
        if command == "device_clocks_info":
            return {"table": {"type": "amd", "value": {"kind": "rdna", "data": {
                "sclk_offset": self.config.get("gpu_clock_offsets", {}).get("0", 0), "voltage_offset": self.config.get("voltage_offset", 0),
                "current_mclk_range": {"min": 97, "max": self.config.get("max_memory_clock", 1259)},
                "od_range": {"sclk_offset": {"min": -500, "max": 1000}, "voltage_offset": {"min": -200, "max": 0}, "mclk": {"min": 97, "max": 1500}}}}}}
        if command in ("set_gpu_config", "reset_pmfw"):
            assert self.pending is None, "There is an unconfirmed configuration change pending"
            self.pending = self.config
            self.config = args["config"] if command == "set_gpu_config" else {k: v for k, v in self.config.items() if k != "pmfw_options"}
            return 5
        if command == "confirm_pending_config":
            if args["command"] == "revert":
                self.config = self.pending
            self.pending = None

    def serve(self):
        while True:
            try:
                c, _ = self.server.accept()
            except OSError:
                return
            with c, c.makefile("rw") as f:
                m = json.loads(f.readline())
                self.seen.append(m["command"])
                try:
                    reply = {"status": "ok", "data": self.answer(m["command"], m.get("args", {}))}
                except AssertionError as e:
                    reply = {"status": "error", "data": {"description": str(e)}}
                f.write(json.dumps(reply) + "\n")


class Tuning(Temp):
    def setUp(self):
        super().setUp()
        self.lact = FakeLact(self.dir / "s")
        self.addCleanup(self.lact.server.close)
        self.t = gpu.Tuning(self.dir / "s")

    def test_changes_keep_everything_else(self):
        self.lact.config["max_core_clock"] = 3000
        self.assertEqual(self.t.apply({"power": 260, "clock": 50, "zero_rpm": False, "fan_temp": 65}), 5)
        self.t.keep()
        self.assertEqual(self.lact.config, {"fan_control_enabled": False, "power_cap": 260.0, "voltage_offset": -40, "max_core_clock": 3000,
                                            "gpu_clock_offsets": {"0": 50}, "pmfw_options": {"zero_rpm": False, "target_temperature": 65}})

    def test_undo(self):
        before = dict(self.lact.config)
        self.t.apply({"voltage": -100})
        self.t.undo()
        self.assertEqual(self.lact.config, before)

    def test_limits(self):
        for bad in ({"power": 900}, {"voltage": 10}, {"memory": 9000}, {"magic": 1}):
            with self.assertRaises(gpu.LactError):
                self.t.apply(bad)
        self.assertNotIn("set_gpu_config", self.lact.seen)

    def test_raised_memory_can_be_lowered_again(self):
        self.t.apply({"memory": 1400}), self.t.keep()
        self.t.apply({"memory": 1259}), self.t.keep()
        self.assertEqual(self.lact.config["max_memory_clock"], 1259)

    def test_factory(self):
        self.t.apply({"fan_temp": 60, "clock": 100, "memory": 1300}), self.t.keep()
        self.t.factory(), self.t.keep()
        self.assertEqual(self.lact.config, {"fan_control_enabled": False})

    def test_no_lact(self):
        with self.assertRaises(gpu.LactError):
            gpu.Tuning(self.dir / "none")

    def test_aod(self):
        self.assertFalse(gpu.aod_driver(self.dir))
        self.file("bus/wmi/drivers/amd-aod/x")
        self.assertTrue(gpu.aod_driver(self.dir))


class Pc(Temp):
    def test_screen(self):
        def mode(i, w, h, r):
            return {"id": i, "refreshRate": r, "size": {"width": w, "height": h}}
        info = {"outputs": [{"name": "HDMI-1", "enabled": False}, {"name": "DP-1", "enabled": True, "connected": True, "priority": 1, "currentModeId": "2",
                             "modes": [mode("1", 2560, 1440, 59.95), mode("2", 2560, 1440, 180.0), mode("3", 1920, 1080, 60.0), mode("4", 1920, 1080, 59.94)]}]}
        with mock.patch.object(system, "run", return_value=json.dumps(info)) as run:
            s = system.Screen()
            self.assertEqual((s.now, s.sizes(), s.rates((1920, 1080))), ((2560, 1440, 180.0), [(2560, 1440), (1920, 1080)], [60.0]))
            s.set("mode", s.mode_id((1920, 1080), 60.0))
        run.assert_called_with("kscreen-doctor", "output.DP-1.mode.3")

    def test_recorder_keeps_other_settings(self):
        f = self.file("config.json", b'{"fps": 60, "wake_source": "mic"}')
        r = system.Recorder(f)
        with mock.patch.object(r, "running", return_value=False):
            r.save({"fps": 120})
        self.assertEqual(json.loads(f.read_text()), {"fps": 120, "wake_source": "mic"})
        f.write_text("{broken")
        with self.assertRaises(ValueError):
            r.save({"fps": 30})
        self.assertEqual(f.read_text(), "{broken")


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
        self.qt.setStyleSheet(hub.style(10))
        self.steam = mock.Mock(root=self.dir, spec=sc.Steam)
        self.steam.ge_proton.return_value = "GE-Proton11-17"
        self.steam.options.return_value = {"1": "", "2": ""}
        self.steam.tools.return_value = {}
        self.steam.played.return_value = {"1": (0, 600), "2": (5, 0)}
        self.addCleanup(mock.patch.stopall)
        self.lact = FakeLact(self.dir / "s")
        self.addCleanup(self.lact.server.close)
        real = gpu.Tuning
        mock.patch.object(hub.gpu, "Tuning", lambda: real(self.dir / "s")).start()
        mock.patch.object(system.Screen, "read", side_effect=RuntimeError).start()
        mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.dir)}).start()
        mock.patch.object(hub, "find_tool", return_value="/bin/x").start()
        self.start = mock.patch.object(hub, "start").start()
        mock.patch.object(system.NoiseFilter, "microphones", return_value={"mic": "My Mic"}).start()
        mock.patch.object(system.NoiseFilter, "plugin", return_value="/x/rnnoise.so").start()
        mock.patch.object(system.NoiseFilter, "running", return_value=False).start()
        self.cpu = mock.patch.object(hub.CpuMode, "get", return_value="Balanced").start()
        # nobody is there to close a message box, so a test would wait for it forever
        mock.patch.object(hub.QMessageBox, "warning", side_effect=AssertionError("a message box opened")).start()
        self.w = hub.Window(Store(self.dir / "g.json"), self.steam, scan=False)
        self.addCleanup(lambda: (self.w.close(), self.w.deleteLater(), self.qt.sendPostedEvents(None, 52)))
        self.a = library.Game("1", "Alpha", self.dir, True, ["DLSS"])
        self.b = library.Game("2", "Beta", self.dir, False)
        self.w.show_games([self.a, self.b])

    def test_one_click_saves_a_preset(self):
        self.w.open_game(self.a)
        self.w.mine.rows["overlay"].control.setCurrentText("Full")
        self.w.mine.tiles["Boost"].click()
        saved = self.w.store.get("1")
        self.assertTrue(saved.fsr4 and saved.frame_gen and saved.overlay == "Full")
        self.assertTrue(self.w.mine.tiles["Boost"].isChecked())
        self.w.mine.rows["fps_limit"].control.setCurrentIndex(2)
        self.assertTrue(self.w.mine.tiles["Custom"].isChecked())
        self.assertEqual(self.w.waiting()[1], {"1": "GE-Proton11-17"})

    def stress(self, script):
        with mock.patch.object(hub.native, "lab_command", return_value=["sh", "-c", script]):
            self.w.stress_button.setEnabled(True)       # also when native/ is not built
            self.w.stress_button.click()
        for _ in range(100):
            self.qt.processEvents()
            if self.w.stress_button.text() == "Start":
                break
            self.w.stress.waitForFinished(50)
        return self.w.stress_words.text()

    def test_stress_test_tells_what_happened(self):
        line = '{"seconds": %d, "checked": 9, "wrong": %d%s}'
        self.assertIn("Passed: 60 s", self.stress(f"echo '{line % (60, 0, ', "finished": true')}'"))
        self.assertIn("Not stable: 3", self.stress(f"echo '{line % (2, 3, '')}'; exec sleep 20"))
        self.assertIn("broke off", self.stress("exit 1"))
        self.w.seen = {"hotspot": 104}
        self.assertIn("104 °C", self.stress(f"echo '{line % (5, 0, '')}'; exec sleep 20"))

    def test_noise_suppression(self):
        self.w.go("Record")
        with mock.patch.object(system, "run") as run, mock.patch.object(system.shutil, "which", return_value="/x/pipewire"):
            self.w.noise_switch.click()
        self.assertIn(mock.call("systemctl", "--user", "restart", system.NoiseFilter.UNIT), run.mock_calls)
        self.assertEqual(self.w.noise.microphone(), "mic")
        self.assertIn('plugin = "/x/rnnoise.so"', self.w.noise.config.read_text())
        self.assertTrue(self.w.noise.unit.is_relative_to(self.dir))

    def test_looking_around_changes_nothing(self):
        self.w.open_game(self.a), self.w.open_game(self.b)
        for name in self.w.pages:
            self.w.go(name)
        self.assertFalse(self.w.store.path.exists())
        self.assertNotIn("set_gpu_config", self.lact.seen)

    def test_games_outside_steam(self):
        mine = library.Game("app:mine", "Mine", self.dir / "m", True, source="App menu", command=["/x/mine"], runner="own", actions=[("Fast & loud", ["/x/mine", "--fast"])])
        gone = library.Game("app:gone", "Gone", self.dir / "n", True, source="App menu", command=["/x/gone"], runner="ge", missing=True)
        self.w.show_games([self.a, self.b, mine, gone])
        self.assertEqual(self.w.grid.count(), 4)
        self.assertEqual(set(self.w.waiting()[0]), {"1", "2"})              # Steam is only told about Steam's games
        with mock.patch.object(hub.elsewhere, "start") as run:
            self.w.open_game(mine)
            self.w.play_button.click()
            self.w.ways.menu().actions()[0].trigger()
            self.assertEqual([c.args[1:] for c in run.call_args_list], [(Profile(), None), (Profile(), ["/x/mine", "--fast"])])
            self.assertTrue(self.w.mine.isHidden())
            self.w.open_game(gone)
            self.assertFalse(self.w.play_button.isEnabled())
        self.start.assert_not_called()
        self.w.hide_game()
        self.assertEqual([g.name for g in self.w.games], ["Alpha", "Beta", "Mine"])
        self.w.open_game(self.a)
        self.assertTrue(self.w.hide_button.isHidden())
        self.assertFalse(self.w.mine.isHidden())
        self.w.play_button.click()
        self.start.assert_called_once_with("steam", "steam://rungameid/1")

    def test_settings_for_all_games(self):
        self.w.go("Graphics")
        self.w.every.tiles["Eco"].click()
        self.assertEqual(self.w.store.entry("1")["profile"]["fps_limit"], 60)
        self.assertEqual(self.w.store.entry("1")["method"], "optiscaler")
        self.assertEqual(self.w.store.entry("9"), {})
        self.w.open_game(self.a)
        self.assertTrue(self.w.mine.tiles["Eco"].isChecked())
        self.w.mine.tiles["Default"].click()
        self.assertEqual(self.w.store.entry("1")["profile"]["fps_limit"], 0)
        self.w.forget_game()
        self.assertTrue(self.w.mine.tiles["Eco"].isChecked())

    def test_presets_that_do_the_same_are_not_repeated(self):
        self.w.open_game(self.b)
        self.assertEqual([n for n, t in self.w.mine.tiles.items() if t.isHidden()], ["Quality"])
        self.assertFalse(self.w.mine.rows["fsr4"].control.isEnabled())

    def test_tuning(self):
        self.w.go("Tuning")
        self.assertTrue(self.w.tune_buttons["Balanced"].isChecked())
        self.assertFalse(self.w.apply.isEnabled())
        with mock.patch.object(self.w, "keep", return_value=True):
            self.w.tune_buttons["Quiet"].click()
        self.assertEqual(self.lact.config, {"fan_control_enabled": False, "power_cap": 258.0, "voltage_offset": -40})
        self.assertTrue(self.w.tune_buttons["Quiet"].isChecked())
        self.w.slides["clock"].bar.setValue(100)
        self.assertTrue(self.w.tune_buttons["Custom"].isChecked())
        with mock.patch.object(self.w, "keep", return_value=False):
            self.w.apply_tuning()
        self.assertNotIn("gpu_clock_offsets", self.lact.config)
        self.assertEqual(self.w.slides["clock"].bar.value(), 0)

    def test_factory_reset_asks_first(self):
        self.w.go("Tuning")
        with mock.patch.object(self.w, "ask", return_value=False) as ask:
            self.w.tune_buttons["Default"].click()
        self.assertIn("-40 mV", ask.call_args[0][1])
        self.assertEqual(self.lact.config["voltage_offset"], -40)
        self.assertTrue(self.w.tune_buttons["Balanced"].isChecked())

    def test_back_and_search(self):
        self.w.go("Tuning"), self.w.go("Settings"), self.w.back()
        self.assertEqual(self.w.now, "Tuning")
        self.w.search.setText("alp")
        self.assertEqual((self.w.now, [self.w.grid.item(i).isHidden() for i in range(2)]), ("Games", [False, True]))

    def test_text_size(self):
        self.w.show()
        before = self.w.count.fontMetrics().height()
        with mock.patch.object(hub, "QSettings"):
            for _ in range(5):
                self.w.text_size(1)
        self.assertGreater(self.w.count.fontMetrics().height(), before)

    def test_steam_is_left_alone_during_a_game(self):
        self.steam.game_running.return_value = True
        with mock.patch.object(hub, "install_shim"), mock.patch.object(hub.QMessageBox, "information") as told:
            self.w.setup_steam()
        told.assert_called_once()
        self.steam.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
