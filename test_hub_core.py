"""Stdlib unittests for hub_core. All fixtures live in temp dirs.

Never touches real Steam directories.
"""

import hashlib
import json
import os
import stat
import tempfile
import unittest
import unittest.mock
import zipfile
from pathlib import Path

import hub_core
from hub_core import (
    FileCollisionError,
    InstallError,
    ManifestError,
    UnsafeArchiveError,
    VdfParseError,
)


def _write(path: Path, content: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


class VdfTests(unittest.TestCase):
    def test_parse_simple_and_nested(self):
        text = '''
        "libraryfolders"
        {
            "0"
            {
                "path" "/tmp/steam"
            }
            "1" "/tmp/extra"
        }
        '''
        data = hub_core.parse_vdf(text)
        self.assertEqual(data["libraryfolders"]["0"]["path"], "/tmp/steam")
        self.assertEqual(data["libraryfolders"]["1"], "/tmp/extra")

    def test_parse_rejects_garbage(self):
        with self.assertRaises(VdfParseError):
            hub_core.parse_vdf('"a" "b" trailing-garbage')

    def test_parse_rejects_unbalanced(self):
        with self.assertRaises(VdfParseError):
            hub_core.parse_vdf('"a" { "b" "c" ')

    def test_strips_line_comments(self):
        data = hub_core.parse_vdf('// comment\n"a" "b" // trailing')
        self.assertEqual(data, {"a": "b"})


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _make_steam_root(self, extra_libs=()):
        steam_root = self.root / "steam"
        (steam_root / "steamapps" / "common").mkdir(parents=True)
        lib_lines = ['"libraryfolders"', "{"]
        lib_lines.append('"0"')
        lib_lines.append("{")
        lib_lines.append(f'"path" "{steam_root}"')
        lib_lines.append("}")
        for i, lib in enumerate(extra_libs, start=1):
            lib_lines.append(f'"{i}"')
            lib_lines.append("{")
            lib_lines.append(f'"path" "{lib}"')
            lib_lines.append("}")
        lib_lines.append("}")
        _write(steam_root / "libraryfolders.vdf", "\n".join(lib_lines))
        return steam_root

    def _make_game(self, library: Path, appid: str, name: str, dirname: str):
        steamapps = library / "steamapps"
        game_dir = steamapps / "common" / dirname
        game_dir.mkdir(parents=True, exist_ok=True)
        _write(
            steamapps / f"appmanifest_{appid}.acf",
            f'"AppState"\n{{\n\t"appid" "{appid}"\n\t"name" "{name}"\n'
            f'\t"installdir" "{dirname}"\n}}',
        )
        return game_dir

    def test_discover_libraries_includes_root_and_extras(self):
        extra = self.root / "extra-lib"
        (extra / "steamapps").mkdir(parents=True)
        steam_root = self._make_steam_root(extra_libs=[extra])
        libs = hub_core.discover_libraries(steam_root)
        self.assertEqual(libs[0], steam_root)
        self.assertIn(extra, libs)

    def test_discover_libraries_without_vdf_returns_root(self):
        steam_root = self.root / "steam2"
        (steam_root / "steamapps").mkdir(parents=True)
        self.assertEqual(hub_core.discover_libraries(steam_root), [steam_root])

    def test_discover_games_across_libraries(self):
        extra = self.root / "extra-lib"
        (extra / "steamapps" / "common").mkdir(parents=True)
        steam_root = self._make_steam_root(extra_libs=[extra])
        self._make_game(steam_root, "10", "Alpha", "AlphaGame")
        self._make_game(extra, "20", "Beta", "BetaGame")
        # Broken manifest is skipped, missing game dir is skipped.
        _write(steam_root / "steamapps" / "appmanifest_99.acf", "not vdf at all!!!")
        _write(
            steam_root / "steamapps" / "appmanifest_30.acf",
            '"AppState"\n{\n\t"appid" "30"\n\t"name" "Ghost"\n\t"installdir" "NoDir"\n}',
        )
        games = hub_core.discover_games(steam_root=steam_root)
        self.assertEqual([g.name for g in games], ["Alpha", "Beta"])
        by_name = {g.name: g for g in games}
        self.assertEqual(by_name["Beta"].library_dir, extra)
        self.assertTrue(by_name["Alpha"].game_dir.is_dir())


class ExeDetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.game = Path(self.tmp.name) / "SomeGame"
        self.game.mkdir()

    def _exe(self, rel: str, size: int = 1024 * 1024) -> Path:
        p = self.game / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x00" * size)
        return p

    def test_prefers_top_level_matching_name(self):
        self._exe("SomeGame.exe")
        self._exe("bin/helper.exe")
        dirs = hub_core.find_executable_directories(self.game)
        self.assertEqual(dirs[0].exe_dir, self.game)
        self.assertFalse(dirs[0].needs_manual_review)

    def test_helper_only_scores_poorly(self):
        self._exe("uninstall.exe")
        dirs = hub_core.find_executable_directories(self.game)
        self.assertTrue(dirs[0].needs_manual_review)

    def test_no_exes_requests_manual_pick(self):
        dirs = hub_core.find_executable_directories(self.game)
        self.assertEqual(len(dirs), 1)
        self.assertTrue(dirs[0].needs_manual_review)
        self.assertEqual(dirs[0].exes, ())

    def test_multiple_dirs_flagged_uncertain(self):
        self._exe("GameA.exe")
        self._exe("sub/GameB.exe")
        self._exe("sub2/GameC.exe")
        self._exe("sub3/GameD.exe")
        dirs = hub_core.find_executable_directories(self.game)
        self.assertTrue(any(d.needs_manual_review for d in dirs))

    def test_symlinked_exe_ignored(self):
        real = self._exe("real/Game.exe")
        link = self.game / "linked.exe"
        try:
            os.symlink(real, link)
        except OSError:
            self.skipTest("symlinks unavailable")
        found = [c.exe_path for c in hub_core.find_windows_executables(self.game)]
        self.assertNotIn(link, found)

    def test_detect_inputs_and_markers(self):
        exe_dir = self.game / "bin"
        exe_dir.mkdir()
        (exe_dir / "nvngx_dlss.dll").write_bytes(b"x")
        (exe_dir / "amd_fidelityfx_dx12.dll").write_bytes(b"x")
        (exe_dir / "dxgi.dll").write_bytes(b"x")  # proxy, not an upscaler input
        (exe_dir / "OptiScaler.ini").write_bytes(b"x")
        (exe_dir / "other.txt").write_bytes(b"x")
        self.assertEqual(
            hub_core.detect_upscaler_inputs(exe_dir),
            ["amd_fidelityfx_dx12.dll", "nvngx_dlss.dll"],
        )
        self.assertNotIn("dxgi.dll", hub_core.detect_upscaler_inputs(exe_dir))
        self.assertEqual(hub_core.detect_optiscaler_files(exe_dir), ["OptiScaler.ini"])
        report = hub_core.inspect_exe_directory(exe_dir)
        self.assertEqual(report.status, "unmanaged-optiscaler-present")
        self.assertTrue(report.overlay_confirmation_required)

    def test_status_ready_and_managed(self):
        exe_dir = self.game / "run"
        exe_dir.mkdir()
        self.assertEqual(hub_core.inspect_exe_directory(exe_dir).status, "ready")
        (exe_dir / hub_core.MANIFEST_FILENAME).write_text("{}", encoding="utf-8")
        self.assertEqual(hub_core.inspect_exe_directory(exe_dir).status, "managed")


class SafeZipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def _zip(self, name: str, entries: dict[str, bytes]) -> Path:
        zp = self.base / name
        with zipfile.ZipFile(zp, "w") as zf:
            for arc, data in entries.items():
                zf.writestr(arc, data)
        return zp

    def test_good_zip_extracts(self):
        zp = self._zip("good.zip", {"OptiScaler.dll": b"dll", "sub/note.txt": b"hi"})
        dest = self.base / "out"
        files = hub_core.safe_extract_zip(zp, dest)
        self.assertTrue((dest / "OptiScaler.dll").is_file())
        self.assertTrue((dest / "sub" / "note.txt").is_file())
        self.assertEqual(len(files), 2)

    def test_traversal_rejected(self):
        zp = self._zip("evil.zip", {"../escape.txt": b"x"})
        with self.assertRaises(UnsafeArchiveError):
            hub_core.safe_extract_zip(zp, self.base / "out1")

    def test_nested_traversal_rejected(self):
        zp = self._zip("evil2.zip", {"sub/../../escape.txt": b"x"})
        with self.assertRaises(UnsafeArchiveError):
            hub_core.safe_extract_zip(zp, self.base / "out2")

    def test_absolute_rejected(self):
        zp = self._zip("abs.zip", {"/tmp/pwned.txt": b"x"})
        with self.assertRaises(UnsafeArchiveError):
            hub_core.safe_extract_zip(zp, self.base / "out3")

    def test_symlink_rejected(self):
        zp = self.base / "link.zip"
        info = zipfile.ZipInfo("link.dll")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr(info, "target")
        with self.assertRaises(UnsafeArchiveError):
            hub_core.safe_extract_zip(zp, self.base / "out4")

    def test_import_requires_main_dll(self):
        zp = self._zip("not-opti.zip", {"readme.txt": b"hello"})
        with self.assertRaises(InstallError):
            hub_core.import_optiscaler_archive(zp, self.base / "cache")
        # Failed import cleans up its directory.
        self.assertFalse((self.base / "cache" / "not-opti").exists())

    def test_import_ok(self):
        zp = self._zip("opti.zip", {"OptiScaler.dll": b"dll", "OptiScaler.ini": b"ini"})
        dest = hub_core.import_optiscaler_archive(zp, self.base / "cache")
        self.assertTrue((dest / "OptiScaler.dll").is_file())


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.base / "cache" / "opti"
        self.source.mkdir(parents=True)
        (self.source / "OptiScaler.dll").write_bytes(b"DLL")
        (self.source / "OptiScaler.ini").write_bytes(b"ini-default")
        (self.source / "docs").mkdir()
        (self.source / "docs" / "readme.txt").write_bytes(b"docs")
        self.exe_dir = self.base / "game"
        self.exe_dir.mkdir()

    def test_install_renames_main_dll_and_writes_manifest(self):
        manifest = hub_core.install_optiscaler(self.source, self.exe_dir, "dxgi.dll")
        self.assertTrue((self.exe_dir / "dxgi.dll").is_file())
        self.assertFalse((self.exe_dir / "OptiScaler.dll").exists())
        self.assertTrue((self.exe_dir / "OptiScaler.ini").is_file())
        self.assertTrue((self.exe_dir / "docs" / "readme.txt").is_file())
        data = json.loads((self.exe_dir / hub_core.MANIFEST_FILENAME).read_text())
        self.assertEqual(data["proxy_dll"], "dxgi.dll")
        self.assertIn("dxgi.dll", data["files"])
        self.assertEqual(manifest.proxy_dll, "dxgi.dll")

    def test_install_rejects_bad_proxy(self):
        with self.assertRaises(InstallError):
            hub_core.install_optiscaler(self.source, self.exe_dir, "kernel32.dll")

    def test_collision_refusal_copies_nothing(self):
        (self.exe_dir / "dxgi.dll").write_bytes(b"ORIGINAL")
        with self.assertRaises(FileCollisionError) as ctx:
            hub_core.install_optiscaler(self.source, self.exe_dir, "dxgi.dll")
        self.assertIn("dxgi.dll", ctx.exception.collisions)
        # Nothing installed, original untouched, no manifest.
        self.assertEqual((self.exe_dir / "dxgi.dll").read_bytes(), b"ORIGINAL")
        self.assertFalse((self.exe_dir / hub_core.MANIFEST_FILENAME).exists())
        self.assertFalse((self.exe_dir / "docs" / "readme.txt").exists())

    def test_overwrite_preserves_backup_and_rollback_restores(self):
        (self.exe_dir / "dxgi.dll").write_bytes(b"ORIGINAL")
        hub_core.install_optiscaler(self.source, self.exe_dir, "dxgi.dll", overwrite=True)
        self.assertEqual((self.exe_dir / "dxgi.dll").read_bytes(), b"DLL")
        self.assertEqual(
            (self.exe_dir / hub_core.BACKUP_DIRNAME / "dxgi.dll").read_bytes(), b"ORIGINAL"
        )
        removed = hub_core.rollback_install(self.exe_dir)
        self.assertIn("dxgi.dll", removed)
        self.assertEqual((self.exe_dir / "dxgi.dll").read_bytes(), b"ORIGINAL")
        self.assertFalse((self.exe_dir / hub_core.MANIFEST_FILENAME).exists())

    def test_rollback_removes_managed_files(self):
        hub_core.install_optiscaler(self.source, self.exe_dir, "d3d12.dll")
        removed = hub_core.rollback_install(self.exe_dir)
        self.assertIn("d3d12.dll", removed)
        self.assertFalse((self.exe_dir / "d3d12.dll").exists())
        self.assertFalse((self.exe_dir / "OptiScaler.ini").exists())

    def test_rollback_without_manifest_raises(self):
        with self.assertRaises(hub_core.ManifestError):
            hub_core.rollback_install(self.exe_dir)

    def test_double_install_refused(self):
        hub_core.install_optiscaler(self.source, self.exe_dir, "dxgi.dll")
        with self.assertRaises(InstallError):
            hub_core.install_optiscaler(self.source, self.exe_dir, "dxgi.dll")


class LaunchAndConfigTests(unittest.TestCase):
    def test_launch_dxgi(self):
        self.assertEqual(
            hub_core.build_launch_options("dxgi.dll"),
            "PROTON_FSR4_UPGRADE=1 WINEDLLOVERRIDES=dxgi=n,b %command%",
        )

    def test_launch_with_metrics_and_gamemode(self):
        self.assertEqual(
            hub_core.build_launch_options("dxgi.dll", mangohud=True, gamemode=True),
            "PROTON_FSR4_UPGRADE=1 MANGOHUD=1 WINEDLLOVERRIDES=dxgi=n,b gamemoderun %command%",
        )

    def test_launch_other_proxy_no_fsr4(self):
        self.assertEqual(
            hub_core.build_launch_options("d3d12.dll", enable_fsr4_upgrade=False),
            "WINEDLLOVERRIDES=d3d12=n,b %command%",
        )

    def test_launch_rejects_bad_name(self):
        with self.assertRaises(ValueError):
            hub_core.build_launch_options("not a dll!!")

    def test_ini_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            exe = Path(d)
            self.assertIsNone(hub_core.read_optiscaler_ini(exe))
            hub_core.write_optiscaler_ini(exe, "[General]\nFoo=1\n")
            self.assertIn("Foo=1", hub_core.read_optiscaler_ini(exe) or "")

    def test_fg_gating(self):
        self.assertTrue(hub_core.frame_generation_supported("none", "dxgi.dll"))
        self.assertTrue(hub_core.frame_generation_supported("optiscaler_fg", "dxgi.dll"))
        self.assertTrue(hub_core.frame_generation_supported("optiscaler_fg", "winmm.dll"))
        self.assertFalse(hub_core.frame_generation_supported("bogus-mode", "dxgi.dll"))
        # fsr3_fg is conservatively gated to dxgi only.
        self.assertTrue(hub_core.frame_generation_supported("fsr3_fg", "dxgi.dll"))
        self.assertFalse(hub_core.frame_generation_supported("fsr3_fg", "winmm.dll"))

    def test_status_summary_mentions_overlay(self):
        report = hub_core.ExeDirReport(
            exe_dir=Path("/tmp/x"), upscaler_inputs=(), optiscaler_files=(),
            managed_by_hub=False, status="ready",
        )
        summary = hub_core.status_summary(report)
        self.assertIn("overlay", summary.lower())


class ProxyNameTests(unittest.TestCase):
    """Official OptiScaler proxy names only; d3d11.dll was never one."""

    def test_official_proxy_set(self):
        self.assertEqual(
            tuple(sorted(hub_core.SUPPORTED_PROXY_DLLS)),
            tuple(sorted([
                "dxgi.dll", "winmm.dll", "d3d12.dll", "dbghelp.dll",
                "version.dll", "wininet.dll", "winhttp.dll",
            ])),
        )
        self.assertNotIn("d3d11.dll", [s.lower() for s in hub_core.SUPPORTED_PROXY_DLLS])

    def test_d3d11_rejected_everywhere(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            source = base / "src"
            source.mkdir()
            (source / "OptiScaler.dll").write_bytes(b"DLL")
            exe = base / "game"
            exe.mkdir()
            with self.assertRaises(InstallError):
                hub_core.install_optiscaler(source, exe, "d3d11.dll")
        with self.assertRaises(ValueError):
            hub_core.build_launch_options("d3d11.dll")

    def test_winmm_accepted(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            source = base / "src"
            source.mkdir()
            (source / "OptiScaler.dll").write_bytes(b"DLL")
            exe = base / "game"
            exe.mkdir()
            manifest = hub_core.install_optiscaler(source, exe, "winmm.dll")
            self.assertEqual(manifest.proxy_dll, "winmm.dll")
            self.assertTrue((exe / "winmm.dll").is_file())
        self.assertEqual(
            hub_core.build_launch_options("winmm.dll"),
            "PROTON_FSR4_UPGRADE=1 WINEDLLOVERRIDES=winmm=n,b %command%",
        )

    def test_launch_rejects_unofficial_names(self):
        for bad in ("kernel32.dll", "d3d11.dll", "dxgi", "", "not a dll!!"):
            if bad == "dxgi":
                continue  # bare basename of a supported proxy is accepted
            with self.assertRaises(ValueError, msg=bad):
                hub_core.build_launch_options(bad)


class UpscalerInputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.exe_dir = Path(self.tmp.name) / "game"
        self.exe_dir.mkdir()

    def test_actual_inputs_detected_case_insensitive(self):
        (self.exe_dir / "NVNGX_DLSS.dll").write_bytes(b"x")
        (self.exe_dir / "libxess.dll").write_bytes(b"x")
        (self.exe_dir / "AMD_FidelityFX_DX12.dll").write_bytes(b"x")
        found = hub_core.detect_upscaler_inputs(self.exe_dir)
        self.assertEqual(
            sorted(n.lower() for n in found),
            ["amd_fidelityfx_dx12.dll", "libxess.dll", "nvngx_dlss.dll"],
        )

    def test_proxy_names_are_not_inputs(self):
        for proxy in hub_core.SUPPORTED_PROXY_DLLS:
            (self.exe_dir / proxy).write_bytes(b"x")
        (self.exe_dir / "OptiScaler.dll").write_bytes(b"x")
        self.assertEqual(hub_core.detect_upscaler_inputs(self.exe_dir), [])

    def test_symlinked_dll_ignored(self):
        real = self.exe_dir / "real_dlss" / "nvngx_dlss.dll"
        real.parent.mkdir()
        real.write_bytes(b"x")
        link = self.exe_dir / "nvngx_dlss.dll"
        try:
            os.symlink(real, link)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual(hub_core.detect_upscaler_inputs(self.exe_dir), [])

    def test_symlinked_exe_dir_reports_nothing(self):
        real = Path(self.tmp.name) / "realdir"
        real.mkdir()
        (real / "nvngx_dlss.dll").write_bytes(b"x")
        link = Path(self.tmp.name) / "linkdir"
        try:
            os.symlink(real, link)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual(hub_core.detect_upscaler_inputs(link), [])
        self.assertEqual(hub_core.detect_optiscaler_files(link), [])


class InstallDirTraversalTests(unittest.TestCase):
    """Steam manifest installdir must never escape steamapps/common."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.steam_root = self.root / "steam"
        self.steamapps = self.steam_root / "steamapps"
        (self.steamapps / "common").mkdir(parents=True)
        _write(self.steam_root / "libraryfolders.vdf", '"libraryfolders"\n{\n}')

    def _manifest(self, appid: str, installdir: str, name: str = "Game"):
        _write(
            self.steamapps / f"appmanifest_{appid}.acf",
            f'"AppState"\n{{\n\t"appid" "{appid}"\n\t"name" "{name}"\n'
            f'\t"installdir" "{installdir}"\n}}',
        )

    def test_traversal_absolute_and_subdir_rejected(self):
        outside = self.root / "outside-target"
        outside.mkdir()
        self._manifest("1", "../../outside-target", name="EvilTraversal")
        self._manifest("2", "/abs/path", name="EvilAbs")
        self._manifest("3", "C:\\Windows\\Game", name="EvilDrive")
        self._manifest("4", "sub/dir", name="EvilSubdir")
        self._manifest("5", "..", name="EvilDotDot")
        (self.steamapps / "common" / "GoodGame").mkdir()
        self._manifest("6", "GoodGame", name="Good")
        games = hub_core.discover_games(steam_root=self.steam_root)
        self.assertEqual([g.name for g in games], ["Good"])
        self.assertFalse(any((outside / "planted").exists() for _ in [0]))
        # Traversal manifest must not resolve outside even if dir exists.
        self.assertFalse((self.root / "outside-target").joinpath("appmanifest_1.acf").exists())

    def test_symlinked_game_dir_skipped(self):
        real = self.root / "real-target"
        (real / "inner").mkdir(parents=True)
        link = self.steamapps / "common" / "LinkedGame"
        try:
            os.symlink(real, link)
        except OSError:
            self.skipTest("symlinks unavailable")
        self._manifest("7", "LinkedGame", name="Linked")
        games = hub_core.discover_games(steam_root=self.steam_root)
        self.assertEqual(games, [])


class InstallSymlinkHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.base / "cache" / "opti"
        self.source.mkdir(parents=True)
        (self.source / "OptiScaler.dll").write_bytes(b"DLL")
        (self.source / "OptiScaler.ini").write_bytes(b"ini")
        self.exe_dir = self.base / "game"
        self.exe_dir.mkdir()
        self.outside = self.base / "outside"
        self.outside.mkdir()

    def test_symlink_parent_in_target_rejected(self):
        # Cache ships link/payload.txt; exe_dir/link points outside.
        link_src = self.source / "link"
        link_src.mkdir()
        (link_src / "payload.txt").write_bytes(b"PAYLOAD")
        try:
            os.symlink(self.outside, self.exe_dir / "link")
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(InstallError):
            hub_core.install_optiscaler(self.source, self.exe_dir, "dxgi.dll")
        self.assertFalse((self.outside / "payload.txt").exists())
        self.assertFalse((self.exe_dir / hub_core.MANIFEST_FILENAME).exists())

    def test_symlink_target_never_overwritten(self):
        secret = self.outside / "secret.txt"
        secret.write_bytes(b"SECRET")
        link = self.exe_dir / "dxgi.dll"
        try:
            os.symlink(secret, link)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(InstallError):
            hub_core.install_optiscaler(self.source, self.exe_dir, "dxgi.dll", overwrite=True)
        self.assertEqual(secret.read_bytes(), b"SECRET")
        self.assertTrue(link.is_symlink())
        self.assertFalse((self.exe_dir / hub_core.MANIFEST_FILENAME).exists())

    def test_symlinked_exe_dir_refused(self):
        real = self.base / "real-exe"
        real.mkdir()
        link = self.base / "exe-link"
        try:
            os.symlink(real, link)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(InstallError):
            hub_core.install_optiscaler(self.source, link, "dxgi.dll")

    def test_crafted_manifest_rollback_rejected(self):
        sentinel = self.base / "sentinel.txt"
        sentinel.write_bytes(b"SENTINEL")
        manifest = {
            "hub": "fsr-game-hub",
            "version": 1,
            "proxy_dll": "dxgi.dll",
            "files": ["../../sentinel.txt"],
            "source": str(self.source),
            "created_utc": "2026-01-01T00:00:00+00:00",
            "backed_up": [],
        }
        (self.exe_dir / hub_core.MANIFEST_FILENAME).write_text(json.dumps(manifest))
        with self.assertRaises(ManifestError):
            hub_core.rollback_install(self.exe_dir)
        self.assertEqual(sentinel.read_bytes(), b"SENTINEL")

    def test_absolute_manifest_entry_rejected(self):
        target = self.outside / "victim.txt"
        target.write_bytes(b"VICTIM")
        manifest = {
            "hub": "fsr-game-hub",
            "version": 2,
            "proxy_dll": "dxgi.dll",
            "files": [str(target)],
            "source": str(self.source),
            "created_utc": "2026-01-01T00:00:00+00:00",
            "backed_up": [],
            "sha256": {},
        }
        (self.exe_dir / hub_core.MANIFEST_FILENAME).write_text(json.dumps(manifest))
        with self.assertRaises(ManifestError):
            hub_core.rollback_install(self.exe_dir)
        self.assertEqual(target.read_bytes(), b"VICTIM")

    def test_symlink_manifest_refused(self):
        real_manifest = self.outside / "real-manifest.json"
        real_manifest.write_text("{}")
        link = self.exe_dir / hub_core.MANIFEST_FILENAME
        try:
            os.symlink(real_manifest, link)
        except OSError:
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ManifestError):
            hub_core.rollback_install(self.exe_dir)


class HashRollbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = self.base / "cache" / "opti"
        self.source.mkdir(parents=True)
        (self.source / "OptiScaler.dll").write_bytes(b"DLL")
        (self.source / "OptiScaler.ini").write_bytes(b"ini-default")
        self.exe_dir = self.base / "game"
        self.exe_dir.mkdir()

    def test_manifest_records_hashes(self):
        hub_core.install_optiscaler(self.source, self.exe_dir, "dxgi.dll")
        data = json.loads((self.exe_dir / hub_core.MANIFEST_FILENAME).read_text())
        self.assertIn("sha256", data)
        self.assertEqual(
            data["sha256"]["dxgi.dll"], hashlib.sha256(b"DLL").hexdigest()
        )

    def test_user_edited_file_preserved_on_rollback(self):
        hub_core.install_optiscaler(self.source, self.exe_dir, "dxgi.dll")
        edited = self.exe_dir / "OptiScaler.ini"
        edited.write_bytes(b"ini-default\n; user tweak=1\n")
        removed = hub_core.rollback_install(self.exe_dir)
        # Edited ini preserved; pristine dxgi.dll removed.
        self.assertIn("dxgi.dll", removed)
        self.assertNotIn("OptiScaler.ini", removed)
        self.assertTrue(edited.is_file())
        self.assertIn(b"user tweak", edited.read_bytes())
        self.assertFalse((self.exe_dir / "dxgi.dll").exists())
        manifest = hub_core.read_manifest(self.exe_dir)
        self.assertEqual(manifest.files, ["OptiScaler.ini"])
        edited.unlink()
        hub_core.rollback_install(self.exe_dir)
        self.assertFalse((self.exe_dir / hub_core.MANIFEST_FILENAME).exists())

    def test_edited_overwrite_keeps_original_backup_until_retry(self):
        (self.exe_dir / "dxgi.dll").write_bytes(b"ORIGINAL")
        hub_core.install_optiscaler(self.source, self.exe_dir, "dxgi.dll", overwrite=True)
        (self.exe_dir / "dxgi.dll").write_bytes(b"USER EDIT")
        hub_core.rollback_install(self.exe_dir)
        self.assertEqual((self.exe_dir / "dxgi.dll").read_bytes(), b"USER EDIT")
        self.assertEqual((self.exe_dir / hub_core.BACKUP_DIRNAME / "dxgi.dll").read_bytes(), b"ORIGINAL")
        self.assertEqual(hub_core.read_manifest(self.exe_dir).files, ["dxgi.dll"])
        (self.exe_dir / "dxgi.dll").unlink()
        hub_core.rollback_install(self.exe_dir)
        self.assertEqual((self.exe_dir / "dxgi.dll").read_bytes(), b"ORIGINAL")
        self.assertFalse((self.exe_dir / hub_core.MANIFEST_FILENAME).exists())

    def test_legacy_manifest_without_hashes_still_rolls_back(self):
        hub_core.install_optiscaler(self.source, self.exe_dir, "dxgi.dll")
        data = json.loads((self.exe_dir / hub_core.MANIFEST_FILENAME).read_text())
        del data["sha256"]
        (self.exe_dir / hub_core.MANIFEST_FILENAME).write_text(json.dumps(data))
        removed = hub_core.rollback_install(self.exe_dir)
        self.assertIn("dxgi.dll", removed)
        self.assertFalse((self.exe_dir / "dxgi.dll").exists())


class PartialFailureTests(unittest.TestCase):
    def test_failed_overwrite_restores_originals(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            source = base / "cache" / "opti"
            source.mkdir(parents=True)
            (source / "OptiScaler.dll").write_bytes(b"DLL-NEW")
            (source / "OptiScaler.ini").write_bytes(b"ini-new")
            (source / "docs").mkdir()
            (source / "docs" / "readme.txt").write_bytes(b"docs-new")
            exe = base / "game"
            exe.mkdir()
            (exe / "dxgi.dll").write_bytes(b"ORIGINAL")
            real_copy2 = shutil.copy2 if False else None  # placeholder
            import shutil as _shutil

            real = _shutil.copy2
            calls = {"n": 0}

            def flaky(src, dst, *args, **kwargs):
                calls["n"] += 1
                if calls["n"] >= 3:
                    raise OSError("simulated disk full")
                return real(src, dst, *args, **kwargs)

            with unittest.mock.patch("shutil.copy2", side_effect=flaky):
                with self.assertRaises(InstallError):
                    hub_core.install_optiscaler(source, exe, "dxgi.dll", overwrite=True)
            # Original restored, partial copies gone, no manifest.
            self.assertEqual((exe / "dxgi.dll").read_bytes(), b"ORIGINAL")
            self.assertFalse((exe / "OptiScaler.ini").exists())
            self.assertFalse((exe / "docs" / "readme.txt").exists())
            self.assertFalse((exe / hub_core.MANIFEST_FILENAME).exists())


class ZipSymlinkParentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def _zip(self, name: str, entries: dict[str, bytes]) -> Path:
        zp = self.base / name
        with zipfile.ZipFile(zp, "w") as zf:
            for arc, data in entries.items():
                zf.writestr(arc, data)
        return zp

    def test_extract_through_symlink_parent_rejected(self):
        dest = self.base / "zout"
        dest.mkdir()
        outside = self.base / "zoutside"
        outside.mkdir()
        try:
            os.symlink(outside, dest / "sub")
        except OSError:
            self.skipTest("symlinks unavailable")
        zp = self._zip("s.zip", {"sub/file.txt": b"x"})
        with self.assertRaises(UnsafeArchiveError):
            hub_core.safe_extract_zip(zp, dest)
        self.assertFalse((outside / "file.txt").exists())

    def test_symlinked_dest_rejected(self):
        real = self.base / "zreal"
        real.mkdir()
        link = self.base / "zlink"
        try:
            os.symlink(real, link)
        except OSError:
            self.skipTest("symlinks unavailable")
        zp = self._zip("s2.zip", {"OptiScaler.dll": b"dll"})
        with self.assertRaises(UnsafeArchiveError):
            hub_core.safe_extract_zip(zp, link)


if __name__ == "__main__":
    unittest.main()
