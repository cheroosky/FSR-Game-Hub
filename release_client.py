"""Official OptiScaler release retrieval and guarded 7z extraction."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import subprocess
import tempfile
from urllib.parse import urlparse
from urllib.request import Request, urlopen


API = "https://api.github.com/repos/optiscaler/OptiScaler/releases/latest"
MAX_ARCHIVE = 256 * 1024 * 1024
USER_AGENT = "FSR-Game-Hub/0.1 (+https://github.com/optiscaler/OptiScaler)"


@dataclass(frozen=True)
class ReleaseAsset:
    tag: str
    name: str
    url: str
    size: int
    sha256: str


def _trusted_url(url: str, *, download: bool = False) -> bool:
    parsed = urlparse(url)
    hosts = {"github.com"}
    if download:
        hosts |= {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
    return parsed.scheme == "https" and parsed.hostname in hosts and parsed.username is None


def choose_asset(release: dict) -> ReleaseAsset:
    """Require a stable official 7z asset with GitHub's SHA-256 digest."""
    if release.get("draft") or release.get("prerelease"):
        raise ValueError("Only stable OptiScaler releases are supported")
    candidates = [a for a in release.get("assets", [])
                  if a.get("name", "").lower().startswith("optiscaler_")
                  and a.get("name", "").lower().endswith(".7z")]
    if len(candidates) != 1:
        raise ValueError("Expected one official OptiScaler 7z asset")
    asset = candidates[0]
    url = str(asset.get("browser_download_url", ""))
    digest = str(asset.get("digest", ""))
    size = int(asset.get("size", 0))
    if not _trusted_url(url) or not url.startswith("https://github.com/optiscaler/OptiScaler/releases/download/"):
        raise ValueError("Unexpected release asset URL")
    if not digest.startswith("sha256:") or len(digest) != 71:
        raise ValueError("Release asset lacks a SHA-256 digest")
    if not (0 < size <= MAX_ARCHIVE):
        raise ValueError("Release asset exceeds download limit")
    return ReleaseAsset(str(release["tag_name"]), str(asset["name"]), url, size, digest[7:])


def latest_release() -> ReleaseAsset:
    req = Request(API, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with urlopen(req, timeout=20) as response:
        if response.url != API:
            raise ValueError("Release metadata redirected unexpectedly")
        return choose_asset(json.load(response))


def download_release(asset: ReleaseAsset, cache: Path) -> Path:
    """Fetch and hash-check an official release; replace cache atomically."""
    if not _trusted_url(asset.url) or not asset.url.startswith(
        "https://github.com/optiscaler/OptiScaler/releases/download/"
    ):
        raise ValueError("Unexpected release asset URL")
    cache.mkdir(parents=True, exist_ok=True)
    destination = cache / asset.name
    if destination.is_file() and hashlib.sha256(destination.read_bytes()).hexdigest() == asset.sha256:
        return destination
    fd, temp_name = tempfile.mkstemp(prefix=".optiscaler-", dir=cache)
    os.close(fd)
    temp = Path(temp_name)
    try:
        req = Request(asset.url, headers={"User-Agent": USER_AGENT})
        with urlopen(req, timeout=45) as response, temp.open("wb") as output:
            if not _trusted_url(response.url, download=True):
                raise ValueError("Download redirected outside GitHub assets")
            digest = hashlib.sha256()
            total = 0
            while block := response.read(1024 * 1024):
                total += len(block)
                if total > MAX_ARCHIVE:
                    raise ValueError("Download exceeds limit")
                digest.update(block)
                output.write(block)
        if total != asset.size or digest.hexdigest() != asset.sha256:
            raise ValueError("Release size or SHA-256 mismatch")
        temp.replace(destination)
        return destination
    finally:
        temp.unlink(missing_ok=True)


def _safe_member(name: str) -> bool:
    if not name or "\\" in name or name.startswith("/"):
        return False
    posix = PurePosixPath(name)
    windows = PureWindowsPath(name)
    return ".." not in posix.parts and not windows.drive and not windows.root


def extract_7z(archive: Path, cache: Path, expected_sha256: str) -> Path:
    """Extract an official digest-verified 7z archive to a private cache."""
    if archive.suffix.lower() != ".7z" or not archive.is_file():
        raise ValueError("Expected a local .7z archive")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != expected_sha256:
        raise ValueError("Archive SHA-256 does not match the official release")
    listing = subprocess.run(["7z", "l", "-slt", "-ba", str(archive)],
                             capture_output=True, text=True, check=True, timeout=60)
    paths = [line[7:] for line in listing.stdout.splitlines() if line.startswith("Path = ")]
    if not paths or len(paths) > 2000 or any(not _safe_member(path) for path in paths):
        raise ValueError("Unsafe or empty OptiScaler archive")
    cache.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".optiscaler-extract-", dir=cache))
    try:
        subprocess.run(["7z", "x", "-y", f"-o{stage}", str(archive)],
                       capture_output=True, text=True, check=True, timeout=180)
        files = list(stage.rglob("*"))
        if len(files) > 3000 or any(p.is_symlink() or not p.resolve().is_relative_to(stage.resolve()) for p in files):
            raise ValueError("Unsafe extracted OptiScaler files")
        if not any(p.name.lower() == "optiscaler.dll" for p in files):
            raise ValueError("Archive has no OptiScaler.dll")
        target = cache / f"extracted-{digest[:16]}-{stage.name.rsplit('-', 1)[-1]}"
        stage.replace(target)
        return target
    finally:
        if stage.exists():
            shutil.rmtree(stage)
