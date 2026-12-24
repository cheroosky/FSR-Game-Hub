"""FSR Game Hub - backend core (GUI-agnostic).

Covers, per README.md product behavior:

- Steam ``libraryfolders.vdf`` / ``appmanifest_*.acf`` discovery.
- Cautious Windows executable-directory candidates + upscaler input /
  existing-OptiScaler detection + per-game status (never claims FSR 4
  active from files alone).
- Safe extraction of a user-provided OptiScaler zip archive into a
  private cache (rejects traversal / absolute paths / symlinks).
- Per-game install with collision refusal, managed-file manifest and
  rollback (original files are never silently replaced).
- Per-game ``OptiScaler.ini`` helpers and Steam launch-option string
  generation (Steam's own config is never touched; copy/paste is explicit).
- Frame-generation gating helpers (overlay remains authoritative).

Design notes for a later PySide6 GUI:

- Everything here is pure stdlib, takes explicit :class:`pathlib.Path`
  arguments and never scans real Steam locations on its own.
- Tests must pass temp fixture directories; do not point these helpers
  at ``~/.steam`` / ``~/.local/share/Steam`` during development.
- No network, no GUI imports in this module.
  Downloading a GitHub release is intentionally out of scope here; the
  GUI layer can download the zip and then call
  :func:`import_optiscaler_archive`.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Iterable, Optional


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class HubError(Exception):
    """Base class for hub_core errors."""


class VdfParseError(HubError):
    pass


class LibraryNotFoundError(HubError):
    pass


class GameDiscoveryError(HubError):
    pass


class UnsafeArchiveError(HubError):
    """Raised when a user-provided archive contains an unsafe entry."""


class FileCollisionError(HubError):
    """Raised when the install target already has a non-hub file."""

    def __init__(self, collisions: list[str], message: str = ""):
        self.collisions = list(collisions)
        super().__init__(message or f"Refusing to overwrite: {', '.join(self.collisions)}")


class InstallError(HubError):
    pass


class ManifestError(HubError):
    pass


# ---------------------------------------------------------------------------
# Constants (public, GUI may display these)
# ---------------------------------------------------------------------------

#: Proxy DLL names officially supported by OptiScaler for proxy installs.
#: ``d3d11.dll`` is intentionally absent (not an official proxy name).
SUPPORTED_PROXY_DLLS: tuple[str, ...] = (
    "dxgi.dll",
    "winmm.dll",
    "d3d12.dll",
    "dbghelp.dll",
    "version.dll",
    "wininet.dll",
    "winhttp.dll",
)

#: Actual upscaler input DLLs (exact names, case-insensitive) detected in an
#: exe directory. These are the real DLSS/XeSS inputs, NOT proxy names, so a
#: proxy DLL such as ``dxgi.dll`` is never reported here.
UPSCALER_INPUT_DLLS: tuple[str, ...] = (
    "nvngx_dlss.dll",
    "libxess.dll",
)

#: Glob patterns (case-insensitive) for upscaler input families.
UPSCALER_INPUT_GLOBS: tuple[str, ...] = (
    "amd_fidelityfx_*.dll",
    "nvngx_*.dll",
)

#: File names (lowercase) that indicate an OptiScaler install is present.
OPTISCALER_MARKER_FILES: tuple[str, ...] = (
    "optiscaler.dll",
    "optiscaler.ini",
    "optiscaler.log",
    "optifg.dll",
    "optiscaler_fg.dll",
    "fsr3fg.dll",
    "dlssg_to_fsr3.dll",
)

MANIFEST_FILENAME = ".fsr-game-hub-manifest.json"
BACKUP_DIRNAME = ".fsr-game-hub-backup"
MAIN_DLL_NAME = "optiscaler.dll"

#: External tuning tools (display links for the GUI).
LACT_URL = "https://github.com/ilya-zlobintsev/LACT"
LSFG_VK_UI_URL = "https://lsfg-vk.dev/docs/getting-started/"
OPTISCALER_RELEASES_URL = "https://github.com/optiscaler/OptiScaler/releases"

OVERLAY_NOTE = (
    "File presence alone never confirms FSR 4 is active. "
    "Confirm in-game with the OptiScaler overlay."
)

FRAME_GENERATION_MODES: tuple[str, ...] = ("none", "optiscaler_fg", "fsr3_fg")

#: Which proxy DLLs allow which FG modes (conservative mapping).
FG_SUPPORT: dict[str, tuple[str, ...]] = {
    "none": (),
    "optiscaler_fg": SUPPORTED_PROXY_DLLS,
    "fsr3_fg": ("dxgi.dll",),
}

MAX_ARCHIVE_FILES = 2000
MAX_ARCHIVE_TOTAL_BYTES = 500 * 1024 * 1024  # 500 MiB uncompressed cap.

# Executable stems that are almost never the game's main binary.
_EXE_EXCLUDE_RE = re.compile(
    r"(uninstall|unins|setup|installer|update|patch|crash|report|helper|"
    r"redist|vcredist|dxsetup|dotnet|ue4prereq|oalinst|gdfinstall|"
    r"crashpad|crashreporter| UnityCrashHandler)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Path safety + file hashing
# ---------------------------------------------------------------------------

def _is_safe_rel_path(rel: str) -> bool:
    """True when ``rel`` is a safe base-relative path (POSIX form).

    Rejects empty names, absolute paths, Windows drive letters/roots,
    backslashes (treated as separators, so they are never valid here) and
    any ``..`` segment. Used to confine manifest entries and install
    targets inside their base directory.
    """
    if not rel or "\\" in rel or "\x00" in rel:
        return False
    posix = PurePosixPath(rel)
    windows = PureWindowsPath(rel)
    if posix.is_absolute() or windows.is_absolute() or windows.drive:
        return False
    if ".." in posix.parts:
        return False
    if any(p in ("", ".") for p in posix.parts):
        return False
    return True


def _check_rel_path(rel: str, *, error: type[HubError], what: str) -> PurePosixPath:
    """Validate ``rel`` or raise ``error``; return its POSIX path."""
    if not isinstance(rel, str) or not _is_safe_rel_path(rel):
        raise error(f"Unsafe {what} path rejected: {rel!r}")
    return PurePosixPath(rel)


def _safe_join(base: Path, rel: str, *, error: type[HubError], what: str = "relative") -> Path:
    """Join a validated relative path onto ``base`` or raise ``error``."""
    posix = _check_rel_path(rel, error=error, what=what)
    return base.joinpath(*posix.parts)


def _reject_symlink_parents(target: Path, base: Path, *, error: type[HubError], what: str) -> None:
    """Reject ``target`` when an existing parent below ``base`` is a symlink.

    Prevents writes/removals from escaping through a symlinked directory
    (e.g. ``exe_dir/link`` pointing outside the game). Missing components
    cannot be symlinks and are ignored.
    """
    try:
        rel = target.relative_to(base)
    except ValueError:
        raise error(f"{what} escapes its base directory: {target}") from None
    current = base
    for part in rel.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise error(f"Refusing {what} through symlinked directory: {current}")


def _reject_symlink_target(path: Path, *, error: type[HubError], what: str) -> None:
    """Reject ``path`` itself when it is a symlink (broken or not)."""
    if path.is_symlink():
        raise error(f"Refusing to touch symlink {what}: {path}")


def _require_real_dir(path: Path, *, error: type[HubError], what: str) -> Path:
    """Return ``path`` when it is a real (non-symlink) directory, else raise."""
    p = Path(path)
    if p.is_symlink():
        raise error(f"Refusing: {what} is a symlink: {p}")
    if not p.is_dir():
        raise error(f"{what} not found: {p}")
    return p


def _sha256_file(path: Path) -> str:
    """SHA-256 hex digest of a file's bytes."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 64), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_safe_install_dirname(value: str) -> bool:
    """True when a Steam manifest ``installdir`` is a single safe dirname.

    Steam's ``installdir`` must be one folder name under
    ``steamapps/common``. Anything with separators, absolute paths, drive
    letters or ``.``/``..`` is rejected so discovery can never escape the
    library (e.g. ``../../evil`` or ``C:\\Game``).
    """
    if not isinstance(value, str) or not value or value.strip() != value:
        return False
    if "/" in value or "\\" in value or "\x00" in value:
        return False
    posix = PurePosixPath(value)
    windows = PureWindowsPath(value)
    if posix.is_absolute() or windows.is_absolute() or windows.drive:
        return False
    if value in (".", ".."):
        return False
    return True


# ---------------------------------------------------------------------------
# Steam VDF parsing
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r'"((?:\\.|[^"\\])*)"|([{}])')


def _strip_vdf_comments(text: str) -> str:
    """Remove ``//`` line comments (VDF has no block comments)."""
    out_lines = []
    for line in text.splitlines():
        # A // inside a quoted string must survive; scan char by char.
        in_string = False
        escaped = False
        cut = None
        i = 0
        while i < len(line):
            ch = line[i]
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
            else:
                if ch == '"':
                    in_string = True
                elif ch == "/" and i + 1 < len(line) and line[i + 1] == "/":
                    cut = i
                    break
            i += 1
        out_lines.append(line[:cut] if cut is not None else line)
    return "\n".join(out_lines)


def parse_vdf(text: str) -> dict:
    """Parse Valve KeyValue (VDF/ACF) text into nested dicts.

    Raises :class:`VdfParseError` on malformed input.
    """
    text = _strip_vdf_comments(text)
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(text):
        quoted, brace = match.groups()
        if brace:
            tokens.append(brace)
        else:
            tokens.append(quoted.replace('\\"', '"').replace("\\\\", "\\"))
    # Anything outside quotes/braces must be whitespace.
    stripped = _TOKEN_RE.sub("", text)
    if stripped.strip():
        raise VdfParseError(f"Unexpected characters outside quotes/braces: {stripped.strip()[:80]!r}")

    stack: list[dict] = [{}]
    pending_key: Optional[str] = None
    expect_value = False  # True after a key outside braces context.

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "{":
            if pending_key is None:
                raise VdfParseError("Unexpected '{' without a key")
            child: dict = {}
            stack[-1][pending_key] = child
            stack.append(child)
            pending_key = None
            expect_value = False
        elif tok == "}":
            if len(stack) <= 1:
                raise VdfParseError("Unexpected '}'")
            if pending_key is not None:
                raise VdfParseError(f"Key {pending_key!r} has no value before '}}'")
            stack.pop()
            pending_key = None
            expect_value = False
        else:  # quoted string: key or value
            if pending_key is None:
                pending_key = tok
                expect_value = True
            elif expect_value:
                stack[-1][pending_key] = tok
                pending_key = None
                expect_value = False
            else:
                raise VdfParseError("Parser state error")
        i += 1

    if len(stack) != 1:
        raise VdfParseError("Unbalanced braces in VDF")
    if pending_key is not None:
        raise VdfParseError(f"Key {pending_key!r} has no value")
    return stack[0]


def load_vdf_file(path: Path) -> dict:
    """Read and parse a VDF/ACF file."""
    try:
        return parse_vdf(Path(path).read_text(encoding="utf-8", errors="strict"))
    except FileNotFoundError:
        raise
    except UnicodeDecodeError:
        # Retry leniently: Steam files are occasionally latin-1-ish.
        try:
            return parse_vdf(Path(path).read_text(encoding="utf-8", errors="replace"))
        except Exception as exc:
            raise VdfParseError(f"Cannot parse {path}: {exc}") from exc
    except VdfParseError:
        raise
    except Exception as exc:
        raise VdfParseError(f"Cannot parse {path}: {exc}") from exc


# ---------------------------------------------------------------------------
# Library + game discovery
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class GameInfo:
    app_id: str
    name: str
    library_dir: Path
    install_dirname: str
    game_dir: Path
    manifest_path: Path


def libraryfolders_candidate_paths(steam_root: Path) -> list[Path]:
    """Candidate locations of ``libraryfolders.vdf`` under a Steam root."""
    root = Path(steam_root)
    return [
        root / "libraryfolders.vdf",
        root / "config" / "libraryfolders.vdf",
    ]


def _library_paths_from_vdf(data: dict) -> list[str]:
    """Extract library paths from parsed libraryfolders.vdf.

    Handles both the modern form (libraryfolders -> "0"/"1"/... -> "path")
    and the legacy form (libraryfolders -> "0" = "/path").
    """
    node = data.get("libraryfolders", data)
    if not isinstance(node, dict):
        return []
    paths: list[str] = []
    for _key in sorted(node.keys()):
        value = node[_key]
        if isinstance(value, dict):
            p = value.get("path")
            if isinstance(p, str) and p.strip():
                paths.append(p.strip())
        elif isinstance(value, str) and value.strip():
            # Legacy: value is the path itself (skip non-path scalars like
            # "contentstatsid" / "totalsize" which contain no separator).
            if "/" in value or "\\" in value:
                paths.append(value.strip())
    return paths


def discover_libraries(steam_root: Path) -> list[Path]:
    """Return Steam library dirs for ``steam_root`` (explicit, no scanning).

    The Steam root itself is always included first (it hosts the default
    library). Extra libraries come from ``libraryfolders.vdf``.
    """
    root = Path(steam_root)
    if not root.is_dir():
        raise LibraryNotFoundError(f"Steam root not found: {root}")
    libraries: list[Path] = [root]
    vdf_path: Optional[Path] = None
    for candidate in libraryfolders_candidate_paths(root):
        if candidate.is_file():
            vdf_path = candidate
            break
    if vdf_path is None:
        return libraries
    data = load_vdf_file(vdf_path)
    seen = {root.resolve()}
    for raw in _library_paths_from_vdf(data):
        lib = Path(raw)
        if lib.is_dir() and lib.resolve() not in seen:
            seen.add(lib.resolve())
            libraries.append(lib)
    return libraries


def _parse_appmanifest(manifest_path: Path) -> tuple[str, str, str]:
    """Return (app_id, name, installdir) from an appmanifest file."""
    data = load_vdf_file(manifest_path)
    node = data.get("AppState", data)
    if not isinstance(node, dict):
        raise GameDiscoveryError(f"Bad manifest: {manifest_path}")
    app_id = str(node.get("appid", "")).strip()
    name = str(node.get("name", "")).strip() or f"App {app_id}"
    installdir = str(node.get("installdir", "")).strip()
    if not app_id or not installdir:
        raise GameDiscoveryError(f"Incomplete manifest: {manifest_path}")
    return app_id, name, installdir


def discover_games(
    steam_root: Optional[Path] = None,
    libraries: Optional[Iterable[Path]] = None,
) -> list[GameInfo]:
    """Discover installed games across Steam libraries.

    Pass either ``steam_root`` (uses :func:`discover_libraries`) or an
    explicit ``libraries`` iterable. Returns games sorted by name.
    Only directories that exist on disk are reported.
    """
    if libraries is None:
        if steam_root is None:
            raise GameDiscoveryError("Provide steam_root or libraries")
        libs = discover_libraries(Path(steam_root))
    else:
        libs = [Path(p) for p in libraries]
    games: list[GameInfo] = []
    for lib in libs:
        steamapps = lib / "steamapps"
        if not steamapps.is_dir():
            continue
        for manifest in sorted(steamapps.glob("appmanifest_*.acf")):
            try:
                app_id, name, installdir = _parse_appmanifest(manifest)
            except (VdfParseError, GameDiscoveryError):
                continue
            if not _is_safe_install_dirname(installdir):
                continue
            game_dir = steamapps / "common" / installdir
            if game_dir.is_symlink():
                # A symlinked game dir could point anywhere; never follow it.
                continue
            if not game_dir.is_dir():
                continue
            games.append(
                GameInfo(
                    app_id=app_id,
                    name=name,
                    library_dir=lib,
                    install_dirname=installdir,
                    game_dir=game_dir,
                    manifest_path=manifest,
                )
            )
    games.sort(key=lambda g: g.name.lower())
    return games


# ---------------------------------------------------------------------------
# Executable candidate detection
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ExeCandidate:
    exe_path: Path
    score: int
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExeDirCandidate:
    exe_dir: Path
    exes: tuple[Path, ...]
    score: int
    needs_manual_review: bool
    reasons: tuple[str, ...] = ()


def _score_exe(exe: Path, root: Path, game_dirname: str) -> tuple[int, list[str]]:
    """Lower score = more likely main binary. Returns (score, reasons)."""
    score = 0
    reasons: list[str] = []
    try:
        rel = exe.relative_to(root)
        depth = len(rel.parts) - 1
    except ValueError:
        depth = 9
    score += depth * 10
    if depth == 0:
        reasons.append("top-level directory")
    elif depth == 1:
        reasons.append("one level deep")
    else:
        reasons.append(f"{depth} levels deep")

    stem = exe.stem.lower()
    if _EXE_EXCLUDE_RE.search(stem):
        score += 100
        reasons.append("looks like helper/installer/crash-handler")
    game_key = re.sub(r"[^a-z0-9]+", "", game_dirname.lower())
    stem_key = re.sub(r"[^a-z0-9]+", "", stem)
    if game_key and (stem_key == game_key or (len(stem_key) > 3 and stem_key in game_key)
                     or (len(game_key) > 3 and game_key in stem_key)):
        score -= 15
        reasons.append("name matches install folder")
    if stem in {"game", "launcher", "start"}:
        score += 5
        reasons.append("generic launcher name")
    try:
        size = exe.stat().st_size
        if size < 100 * 1024:
            score += 20
            reasons.append("very small for a game binary")
    except OSError:
        score += 5
    return score, reasons


def find_windows_executables(
    game_dir: Path,
    max_depth: int = 4,
    max_files: int = 500,
) -> list[ExeCandidate]:
    """Cautiously collect ``*.exe`` files under ``game_dir``.

    Bounded depth-first walk, case-insensitive suffix match, no symlink
    following. Returns candidates sorted by score (best first).
    """
    root = Path(game_dir)
    if not root.is_dir():
        return []
    found: list[Path] = []

    def walk(current: Path, depth: int) -> None:
        if len(found) >= max_files or depth > max_depth:
            return
        try:
            entries = sorted(current.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return
        for entry in entries:
            if len(found) >= max_files:
                return
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    if depth < max_depth:
                        walk(entry, depth + 1)
                elif entry.is_file() and entry.suffix.lower() == ".exe":
                    found.append(entry)
            except OSError:
                continue

    walk(root, 0)
    scored = [
        ExeCandidate(
            exe_path=p,
            score=_score_exe(p, root, root.name)[0],
            reasons=tuple(_score_exe(p, root, root.name)[1]),
        )
        for p in found
    ]
    scored.sort(key=lambda c: (c.score, c.exe_path.name.lower()))
    return scored


def find_executable_directories(
    game_dir: Path,
    max_depth: int = 4,
    max_files: int = 500,
) -> list[ExeDirCandidate]:
    """Group exe candidates by directory, best directory first.

    Directories are flagged ``needs_manual_review=True`` when the choice
    is uncertain: no exes found, several equally plausible directories,
    or the best hit looks like a helper binary.
    """
    root = Path(game_dir)
    candidates = find_windows_executables(root, max_depth=max_depth, max_files=max_files)
    if not candidates:
        return [
            ExeDirCandidate(
                exe_dir=root,
                exes=(),
                score=10_000,
                needs_manual_review=True,
                reasons=("no Windows executables found; ask the user to pick a directory",),
            )
        ]
    by_dir: dict[Path, list[ExeCandidate]] = {}
    for cand in candidates:
        by_dir.setdefault(cand.exe_path.parent, []).append(cand)
    grouped: list[ExeDirCandidate] = []
    for exe_dir, cands in by_dir.items():
        best = min(c.score for c in cands)
        grouped.append(
            ExeDirCandidate(
                exe_dir=exe_dir,
                exes=tuple(c.exe_path for c in sorted(cands, key=lambda c: c.score)),
                score=best,
                needs_manual_review=False,  # decided below
                reasons=tuple(f"{c.exe_path.name} ({c.score})" for c in cands[:3]),
            )
        )
    grouped.sort(key=lambda g: (g.score, str(g.exe_dir)))
    # Uncertainty heuristics.
    best_score = grouped[0].score
    close = [g for g in grouped if g.score - best_score <= 5]
    uncertain = len(close) > 1 or best_score >= 100
    flagged: list[ExeDirCandidate] = []
    for g in grouped:
        review = uncertain or len(grouped) > 3
        note = tuple(g.reasons)
        if uncertain and g.score == best_score:
            note = ("multiple plausible directories; manual pick recommended",) + note
        flagged.append(
            ExeDirCandidate(
                exe_dir=g.exe_dir, exes=g.exes, score=g.score,
                needs_manual_review=review, reasons=note,
            )
        )
    return flagged


def detect_upscaler_inputs(exe_dir: Path) -> list[str]:
    """List actual upscaler input DLLs present in ``exe_dir`` (top level).

    Matches real upscaler inputs such as ``nvngx_dlss.dll``,
    ``amd_fidelityfx_*.dll`` and ``libxess.dll`` (case-insensitive).
    Proxy DLL names (``dxgi.dll``, ``winmm.dll``, ...) are intentionally
    NOT reported here; use :func:`detect_optiscaler_files` and the
    manifest for install state.
    """
    d = Path(exe_dir)
    if d.is_symlink() or not d.is_dir():
        return []
    try:
        files = [p.name for p in d.iterdir() if p.is_file() and not p.is_symlink()]
    except OSError:
        return []
    exact = {n.lower() for n in UPSCALER_INPUT_DLLS}
    globs = [g.lower() for g in UPSCALER_INPUT_GLOBS]
    found: list[str] = []
    for name in files:
        lowered = name.lower()
        if lowered in exact or any(fnmatch.fnmatchcase(lowered, g) for g in globs):
            found.append(name)
    return sorted(found)


def detect_optiscaler_files(exe_dir: Path) -> list[str]:
    """List OptiScaler marker files present in ``exe_dir`` (top level)."""
    d = Path(exe_dir)
    if d.is_symlink() or not d.is_dir():
        return []
    try:
        files = [p.name for p in d.iterdir() if p.is_file() and not p.is_symlink()]
    except OSError:
        return []
    lowered = {n.lower() for n in files}
    return sorted(n for n in files if n.lower() in set(OPTISCALER_MARKER_FILES))


@dataclass(frozen=True)
class ExeDirReport:
    exe_dir: Path
    upscaler_inputs: tuple[str, ...]
    optiscaler_files: tuple[str, ...]
    managed_by_hub: bool
    status: str
    overlay_confirmation_required: bool = True


def inspect_exe_directory(exe_dir: Path) -> ExeDirReport:
    """Summarise one executable directory for the GUI.

    ``status`` is one of ``managed``, ``unmanaged-optiscaler-present``,
    ``ready`` or ``missing-dir``. It never claims FSR 4 is active; callers
    must surface :data:`OVERLAY_NOTE` alongside it.
    """
    d = Path(exe_dir)
    if not d.is_dir():
        return ExeDirReport(d, (), (), False, "missing-dir")
    manifest = d / MANIFEST_FILENAME
    managed = manifest.is_file()
    inputs = tuple(detect_upscaler_inputs(d))
    markers = tuple(detect_optiscaler_files(d))
    if managed:
        status = "managed"
    elif markers:
        status = "unmanaged-optiscaler-present"
    else:
        status = "ready"
    return ExeDirReport(d, inputs, markers, managed, status)


# ---------------------------------------------------------------------------
# Safe zip extraction
# ---------------------------------------------------------------------------

def _is_symlink_zipinfo(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0o170000
    return stat.S_ISLNK(mode)


def _check_zip_entry(info: zipfile.ZipInfo, dest_dir: Path) -> Path:
    """Validate one entry; return its target path or raise."""
    if _is_symlink_zipinfo(info):
        raise UnsafeArchiveError(f"Symlink entry rejected: {info.filename!r}")
    name = info.filename.replace("\\", "/")
    if not name:
        raise UnsafeArchiveError("Empty archive entry name")
    # Reject absolute paths / drive letters explicitly for clear errors.
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise UnsafeArchiveError(f"Absolute path rejected: {info.filename!r}")
    # Lexical containment check (no I/O): normalise .. without touching disk.
    parts: list[str] = []
    for part in name.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise UnsafeArchiveError(f"Path traversal rejected: {info.filename!r}")
            parts.pop()
        else:
            parts.append(part)
    if not parts:
        return dest_dir  # directory entry for the root itself.
    safe_target = dest_dir.joinpath(*parts)
    try:
        safe_target.relative_to(dest_dir)
    except ValueError:
        raise UnsafeArchiveError(f"Path traversal rejected: {info.filename!r}") from None
    return safe_target


def _reject_zip_symlink_parents(target: Path, base: Path) -> None:
    """Reject a zip target when an existing parent below ``base`` is a symlink."""
    try:
        rel = target.relative_to(base)
    except ValueError:
        raise UnsafeArchiveError(f"Entry escapes destination: {target}") from None
    current = base
    for part in rel.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise UnsafeArchiveError(f"Refusing to extract through symlink: {current}")


def safe_extract_zip(archive_path: Path, dest_dir: Path) -> list[Path]:
    """Extract ``archive_path`` into ``dest_dir`` with traversal protection.

    Rejects absolute paths, ``..`` escapes, symlink entries, pre-existing
    symlink parents/targets under ``dest_dir``, and archives exceeding
    :data:`MAX_ARCHIVE_FILES` / :data:`MAX_ARCHIVE_TOTAL_BYTES`.
    Returns the list of extracted file paths. Never follows symlinks.
    """
    archive = Path(archive_path)
    dest = Path(dest_dir)
    if not archive.is_file():
        raise UnsafeArchiveError(f"Archive not found: {archive}")
    if dest.is_symlink():
        raise UnsafeArchiveError(f"Refusing to extract into symlinked dir: {dest}")
    dest.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink():
        raise UnsafeArchiveError(f"Refusing to extract into symlinked dir: {dest}")
    try:
        dest_resolved = dest.resolve()
    except OSError as exc:
        raise UnsafeArchiveError(f"Bad destination: {exc}") from exc

    extracted: list[Path] = []
    with zipfile.ZipFile(archive, "r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_FILES:
            raise UnsafeArchiveError(f"Archive has too many entries ({len(infos)})")
        total = sum(i.file_size for i in infos)
        if total > MAX_ARCHIVE_TOTAL_BYTES:
            raise UnsafeArchiveError(f"Archive too large ({total} bytes uncompressed)")
        for info in infos:
            target = _check_zip_entry(info, dest_resolved)
            if target == dest_resolved:
                continue
            _reject_zip_symlink_parents(target, dest_resolved)
            if info.is_dir() or info.filename.replace("\\", "/").endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                raise UnsafeArchiveError(f"Refusing to overwrite symlink: {target}")
            with zf.open(info, "r") as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, length=1024 * 64)
            extracted.append(target)
    return extracted


def import_optiscaler_archive(archive_path: Path, cache_dir: Path) -> Path:
    """Extract a user-provided OptiScaler zip into a fresh private cache dir.

    Creates ``cache_dir / <archive-stem>`` (suffixed on collision) and
    extracts there. Requires at least ``OptiScaler.dll`` (any case) or
    ``OptiScaler.asi`` in the extracted tree; otherwise raises
    :class:`InstallError` and removes the directory.
    """
    archive = Path(archive_path)
    cache = Path(cache_dir)
    stem = archive.stem or "optiscaler"
    candidate = cache / stem
    suffix = 1
    while candidate.exists():
        suffix += 1
        candidate = cache / f"{stem}-{suffix}"
    candidate.mkdir(parents=True, exist_ok=False)
    try:
        safe_extract_zip(archive, candidate)
        names = {p.name.lower() for p in candidate.rglob("*") if p.is_file()}
        if "optiscaler.dll" not in names and "optiscaler.asi" not in names:
            raise InstallError(
                f"{archive.name} does not look like an OptiScaler release "
                "(no OptiScaler.dll found after safe extraction)"
            )
    except Exception:
        shutil.rmtree(candidate, ignore_errors=True)
        raise
    return candidate


# ---------------------------------------------------------------------------
# Install / manifest / rollback
# ---------------------------------------------------------------------------

@dataclass
class InstallManifest:
    proxy_dll: str
    files: list[str] = field(default_factory=list)  # exe_dir-relative, POSIX
    source: str = ""
    created_utc: str = ""
    backed_up: list[str] = field(default_factory=list)
    hashes: dict[str, str] = field(default_factory=dict)  # rel POSIX -> sha256

    def to_dict(self) -> dict:
        return {
            "hub": "fsr-game-hub",
            "version": 2,
            "proxy_dll": self.proxy_dll,
            "files": list(self.files),
            "source": self.source,
            "created_utc": self.created_utc,
            "backed_up": list(self.backed_up),
            "sha256": dict(self.hashes),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "InstallManifest":
        try:
            raw_hashes = data.get("sha256", data.get("hashes", {}))
            hashes: dict[str, str] = {}
            if raw_hashes:
                if not isinstance(raw_hashes, dict):
                    raise ManifestError("Bad manifest sha256 table")
                for key, value in raw_hashes.items():
                    if not isinstance(key, str) or not isinstance(value, str):
                        raise ManifestError("Bad manifest sha256 entry")
                    hashes[key] = value
            return cls(
                proxy_dll=str(data["proxy_dll"]),
                files=[str(f) for f in data.get("files", [])],
                source=str(data.get("source", "")),
                created_utc=str(data.get("created_utc", "")),
                backed_up=[str(f) for f in data.get("backed_up", [])],
                hashes=hashes,
            )
        except ManifestError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise ManifestError(f"Bad manifest data: {exc}") from exc


def manifest_path_for(exe_dir: Path) -> Path:
    return Path(exe_dir) / MANIFEST_FILENAME


def read_manifest(exe_dir: Path) -> InstallManifest:
    path = manifest_path_for(exe_dir)
    if path.is_symlink():
        raise ManifestError(f"Refusing to read symlinked manifest: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ManifestError(f"No manifest in {exe_dir}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"Cannot read manifest: {exc}") from exc
    return InstallManifest.from_dict(data)


def _has_symlink_component(path: Path, root: Path) -> bool:
    """True when ``path`` itself or any component below ``root`` is a symlink."""
    try:
        rel = path.relative_to(root)
    except ValueError:
        return True
    current = root
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _find_main_dll(source_dir: Path) -> Path:
    """Locate OptiScaler.dll (case-insensitive); never follows symlinks."""
    root = Path(source_dir)
    for probe in (root / "OptiScaler.dll", root / "optiscaler.dll"):
        if probe.is_file() and not _has_symlink_component(probe, root):
            return probe
    cands = sorted(
        p
        for p in root.rglob("*")
        if p.is_file()
        and not p.is_symlink()
        and p.name.lower() == MAIN_DLL_NAME
        and not _has_symlink_component(p, root)
    )
    if cands:
        return cands[0]
    raise InstallError(f"No {MAIN_DLL_NAME} found in {source_dir}")


def plan_install_files(source_dir: Path, proxy_dll: str) -> list[tuple[Path, str]]:
    """Map source files to exe_dir-relative POSIX paths.

    The main ``OptiScaler.dll`` is renamed to ``proxy_dll``; every other
    regular file keeps its path relative to ``source_dir``.
    """
    proxy = proxy_dll.strip()
    if proxy.lower() not in {s.lower() for s in SUPPORTED_PROXY_DLLS}:
        raise InstallError(
            f"Unsupported proxy DLL {proxy_dll!r}; choose one of {list(SUPPORTED_PROXY_DLLS)}"
        )
    # Normalise to canonical capitalisation for predictable manifests.
    canonical = next(s for s in SUPPORTED_PROXY_DLLS if s.lower() == proxy.lower())
    root = Path(source_dir)
    if root.is_symlink() or not root.is_dir():
        raise InstallError(f"Source dir not found: {root}")
    main_dll = _find_main_dll(root)
    plan: list[tuple[Path, str]] = []
    for src in sorted(root.rglob("*")):
        if src.is_symlink() or not src.is_file():
            continue
        if _has_symlink_component(src, root):
            continue
        if src == main_dll:
            plan.append((src, canonical))
        else:
            rel = src.relative_to(root).as_posix()
            # Never let the cache's own differently-cased copy of the main
            # dll sneak in as a second file.
            if Path(rel).name.lower() == MAIN_DLL_NAME:
                continue
            plan.append((src, rel))
    if not plan:
        raise InstallError(f"Nothing to install in {source_dir}")
    return plan


def install_optiscaler(
    source_dir: Path,
    exe_dir: Path,
    proxy_dll: str,
    overwrite: bool = False,
) -> InstallManifest:
    """Install cached OptiScaler files into ``exe_dir``.

    Default refuses any collision with an existing file
    (:class:`FileCollisionError`, nothing copied). Pass
    ``overwrite=True`` only after the GUI showed the user the colliding
    list; originals are then preserved under ``BACKUP_DIRNAME`` and
    restored by :func:`rollback_install`.

    Hardening: ``exe_dir`` must be a real directory (never a symlink);
    every target must stay inside it (crafted names rejected) and must
    not pass through a symlinked directory; symlink targets are never
    overwritten, even with ``overwrite=True``. On partial failure,
    already-overwritten originals are restored from backup and newly
    copied files are removed before :class:`InstallError` is raised.
    """
    src_root = Path(source_dir)
    dest_root = _require_real_dir(Path(exe_dir), error=InstallError, what="Target exe dir")
    manifest_path = manifest_path_for(dest_root)
    if os.path.lexists(manifest_path):
        raise InstallError(f"Already managed (manifest exists); rollback first: {dest_root}")
    plan = plan_install_files(src_root, proxy_dll)
    # Resolve + validate every target before touching anything.
    targets: list[tuple[Path, str, Path]] = []
    for src, rel in plan:
        dest = _safe_join(dest_root, rel, error=InstallError, what="install")
        _reject_symlink_parents(dest, dest_root, error=InstallError, what="install target")
        if os.path.lexists(dest) and dest.is_symlink():
            raise InstallError(f"Refusing to overwrite symlink: {dest}")
        targets.append((src, rel, dest))
    collisions = [rel for _src, rel, dest in targets if os.path.lexists(dest)]
    if collisions and not overwrite:
        raise FileCollisionError(sorted(collisions))
    manifest = InstallManifest(
        proxy_dll=next(s for s in SUPPORTED_PROXY_DLLS if s.lower() == proxy_dll.strip().lower()),
        files=[],
        source=str(src_root),
        created_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        backed_up=[],
        hashes={},
    )
    try:
        manifest.hashes = {rel: _sha256_file(src) for src, rel, _dest in targets}
    except OSError as exc:
        raise InstallError(f"Cannot hash install sources: {exc}") from exc
    backup_root = dest_root / BACKUP_DIRNAME
    if backup_root.is_symlink():
        raise InstallError(f"Refusing to use symlinked backup dir: {backup_root}")
    done: list[tuple[str, Path, bool]] = []  # (rel, dest, had_backup)
    try:
        if collisions and overwrite:
            backup_root.mkdir(parents=True, exist_ok=True)
        for src, rel, dest in targets:
            had_backup = False
            if os.path.lexists(dest) and overwrite:
                _reject_symlink_target(dest, error=InstallError, what="target")
                backup = _safe_join(backup_root, rel, error=InstallError, what="backup")
                _reject_symlink_parents(backup, backup_root, error=InstallError, what="backup target")
                backup.parent.mkdir(parents=True, exist_ok=True)
                if backup.is_symlink():
                    raise InstallError(f"Refusing to use symlinked backup: {backup}")
                if backup.exists():
                    raise InstallError(f"Existing backup would be overwritten: {backup}")
                try:
                    shutil.copy2(dest, backup)
                except OSError:
                    # A failed copy may leave an incomplete backup. The
                    # original target has not been changed yet.
                    backup.unlink(missing_ok=True)
                    raise
                manifest.backed_up.append(rel)
                had_backup = True
            else:
                _reject_symlink_parents(dest, dest_root, error=InstallError, what="install target")
                if os.path.lexists(dest):
                    raise InstallError(f"Unexpected collision during install: {dest}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            _reject_symlink_parents(dest, dest_root, error=InstallError, what="install target")
            if os.path.lexists(dest) and dest.is_symlink():
                raise InstallError(f"Refusing to overwrite symlink: {dest}")
            done.append((rel, dest, had_backup))
            shutil.copy2(src, dest)
            manifest.files.append(rel)
        tmp_manifest = manifest_path.with_name(manifest_path.name + ".tmp")
        tmp_manifest.write_text(json.dumps(manifest.to_dict(), indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_manifest, manifest_path)
    except FileCollisionError:
        raise
    except InstallError:
        _undo_partial_install(dest_root, backup_root, done)
        raise
    except Exception as exc:
        _undo_partial_install(dest_root, backup_root, done)
        raise InstallError(f"Install failed: {exc}") from exc
    return manifest


def _undo_partial_install(
    dest_root: Path, backup_root: Path, done: list[tuple[str, Path, bool]]
) -> None:
    """Best-effort undo of a failed install: restore originals, drop copies."""
    for rel, dest, had_backup in reversed(done):
        try:
            if had_backup:
                backup = backup_root.joinpath(*PurePosixPath(rel).parts)
                if backup.is_file() and not backup.is_symlink():
                    os.replace(backup, dest)
            else:
                if dest.is_file() and not dest.is_symlink():
                    dest.unlink()
        except OSError:
            pass
    # Keep any backup that could not be restored. It is the only surviving
    # copy of the original when replacement of the destination failed.


def rollback_install(exe_dir: Path) -> list[str]:
    """Remove hub-managed files listed in the manifest; restore backups.

    Only files whose current bytes still match the installed SHA-256 are
    removed; user-edited files are preserved in place (and their original
    backups, if any, are left under ``BACKUP_DIRNAME`` for manual
    recovery). Manifest entries with unsafe paths or symlink involvement
    raise :class:`ManifestError` before anything outside the exe dir can
    be touched. Returns the removed relative paths and deletes the
    manifest itself. Raises :class:`ManifestError` when no manifest exists.
    """
    dest_root = Path(exe_dir)
    if dest_root.is_symlink():
        raise ManifestError(f"Refusing rollback into symlinked dir: {dest_root}")
    if not dest_root.is_dir():
        raise ManifestError(f"Exe dir not found: {dest_root}")
    manifest = read_manifest(dest_root)
    # Validate every manifest path up front: one crafted entry must not
    # cause deletions elsewhere before it is noticed.
    for rel in list(manifest.files) + list(manifest.backed_up):
        _check_rel_path(rel, error=ManifestError, what="manifest")
    backup_root = dest_root / BACKUP_DIRNAME
    if backup_root.is_symlink():
        raise ManifestError(f"Refusing rollback with symlinked backup dir: {backup_root}")
    targets: list[tuple[str, Path]] = []
    for rel in manifest.files:
        target = _safe_join(dest_root, rel, error=ManifestError, what="manifest")
        _reject_symlink_parents(target, dest_root, error=ManifestError, what="rollback target")
        if target.is_symlink():
            raise ManifestError(f"Refusing to remove symlink: {target}")
        targets.append((rel, target))
    for rel in manifest.backed_up:
        backup = _safe_join(backup_root, rel, error=ManifestError, what="manifest")
        _reject_symlink_parents(backup, backup_root, error=ManifestError, what="rollback backup")
        if backup.is_symlink():
            raise ManifestError(f"Refusing to restore symlinked backup: {backup}")

    removed: list[str] = []
    pending: list[str] = []
    backed_up = set(manifest.backed_up)
    for rel, target in targets:
        try:
            exists = target.is_file()
        except OSError:
            pending.append(rel)
            continue
        if exists:
            expected = manifest.hashes.get(rel)
            if expected is not None:
                try:
                    actual = _sha256_file(target)
                except OSError:
                    pending.append(rel)
                    continue
                if actual != expected:
                    pending.append(rel)
                    continue  # user-edited: preserve and keep tracking it.
            try:
                target.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise ManifestError(f"Cannot remove {target}: {exc}") from exc
            removed.append(rel)
        if rel in backed_up:
            backup = _safe_join(backup_root, rel, error=ManifestError, what="manifest")
            _reject_symlink_parents(backup, backup_root, error=ManifestError, what="rollback backup")
            if backup.is_symlink():
                raise ManifestError(f"Refusing to restore symlinked backup: {backup}")
            if backup.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup, target)
                backup.unlink()
            else:
                pending.append(rel)
    # Keep the manifest for edited files or missing backups so Restore can
    # be retried after the user resolves them.
    manifest_path = manifest_path_for(dest_root)
    if manifest_path.is_symlink():
        raise ManifestError(f"Refusing to remove symlinked manifest: {manifest_path}")
    if pending:
        manifest.files = pending
        manifest.backed_up = [rel for rel in manifest.backed_up if rel in pending]
        manifest.hashes = {rel: value for rel, value in manifest.hashes.items() if rel in pending}
        tmp = manifest_path.with_name(manifest_path.name + ".tmp")
        tmp.write_text(json.dumps(manifest.to_dict(), indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, manifest_path)
    else:
        manifest_path.unlink()
    _prune_empty_dirs(backup_root)
    return removed


def _prune_empty_dirs(base: Path) -> None:
    """Remove ``base`` and now-empty subdirs (never follows symlinks)."""
    if base.is_symlink() or not base.is_dir():
        return
    for current, _dirs, _files in os.walk(base, topdown=False, followlinks=False):
        try:
            Path(current).rmdir()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# OptiScaler.ini + launch options
# ---------------------------------------------------------------------------

def read_optiscaler_ini(exe_dir: Path) -> Optional[str]:
    """Return raw ``OptiScaler.ini`` text, or None when absent."""
    ini = Path(exe_dir) / "OptiScaler.ini"
    try:
        if ini.is_file() and not ini.is_symlink():
            return ini.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return None


def write_optiscaler_ini(exe_dir: Path, content: str) -> Path:
    """Write ``OptiScaler.ini``; refuses symlinked dirs or symlink files."""
    d = Path(exe_dir)
    d = _require_real_dir(d, error=InstallError, what="game directory")
    ini = d / "OptiScaler.ini"
    _reject_symlink_parents(ini, d, error=InstallError, what="settings")
    if ini.is_symlink():
        raise InstallError(f"Refusing to write through symlink: {ini}")
    manifest = read_manifest(d) if manifest_path_for(d).exists() else None
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=d,
                                         prefix=".fsr-settings-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if ini.exists():
            os.chmod(temporary, ini.stat().st_mode & 0o777)
        os.replace(temporary, ini)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    # Settings saved by the hub are part of its installation. Keep Restore's
    # edit detection current, while still preserving later external edits.
    if manifest is not None and "OptiScaler.ini" in manifest.files:
        manifest.hashes["OptiScaler.ini"] = _sha256_file(ini)
        manifest_path = manifest_path_for(d)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=d,
                                         prefix=".fsr-manifest-", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(json.dumps(manifest.to_dict(), indent=2) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(temporary, manifest_path)
            finally:
                temporary.unlink(missing_ok=True)
    return ini


def _canonical_proxy_dll(proxy_dll: str) -> str:
    """Return the canonical :data:`SUPPORTED_PROXY_DLLS` name or raise."""
    raw = proxy_dll.strip() if isinstance(proxy_dll, str) else ""
    candidate = raw if raw.lower().endswith(".dll") else (raw + ".dll" if raw else "")
    for supported in SUPPORTED_PROXY_DLLS:
        if supported.lower() == candidate.lower():
            return supported
    raise ValueError(
        f"Unsupported proxy DLL {proxy_dll!r}; choose one of {list(SUPPORTED_PROXY_DLLS)}"
    )


def build_launch_options(
    proxy_dll: str, enable_fsr4_upgrade: bool = True,
    *, mangohud: bool = False, gamemode: bool = False,
) -> str:
    """Build the Steam launch-option string for a proxy DLL install.

    Example for ``dxgi.dll``::

        PROTON_FSR4_UPGRADE=1 WINEDLLOVERRIDES=dxgi=n,b %command%

    Only official OptiScaler proxy names are accepted. Steam's own config
    is never modified; the GUI should show this string for explicit
    copy/paste into the game's Steam properties.
    """
    canonical = _canonical_proxy_dll(proxy_dll)
    base = canonical[: -len(".dll")].lower()
    parts: list[str] = []
    if enable_fsr4_upgrade:
        parts.append("PROTON_FSR4_UPGRADE=1")
    if mangohud:
        parts.append("MANGOHUD=1")
    parts.append(f"WINEDLLOVERRIDES={base}=n,b")
    if gamemode:
        parts.append("gamemoderun")
    parts.append("%command%")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# Frame-generation gating
# ---------------------------------------------------------------------------

def frame_generation_supported(mode: str, proxy_dll: str) -> bool:
    """Whether FG ``mode`` may be offered for a ``proxy_dll`` install.

    Unknown modes return False. The in-game overlay stays authoritative;
    this only gates what the GUI offers.
    """
    if mode not in FRAME_GENERATION_MODES:
        return False
    if mode == "none":
        return True
    allowed = FG_SUPPORT.get(mode, ())
    return proxy_dll.strip().lower() in {s.lower() for s in allowed}


def status_summary(report: ExeDirReport) -> str:
    """One-line GUI status for an inspected exe directory."""
    base = {
        "managed": "OptiScaler installed by hub",
        "unmanaged-optiscaler-present": "OptiScaler files found (not hub-managed)",
        "ready": "Ready for install",
        "missing-dir": "Directory missing",
    }.get(report.status, report.status)
    return f"{base}. {OVERLAY_NOTE}"
