"""
Reliable auto-update module for ComputeTorrent Provider.

Fetches release metadata and installer binary from the coordinator HTTP API:
  GET /api/provider-update/manifest  -> JSON {version, filename, sha256, size, notes?, built_at?}
  GET /api/provider-update/download  -> raw EXE bytes (supports HTTP Range resume)

Security: the coordinator only transports updates. Every manifest must carry a release
signed with the key in release_key.py, and the version, size and SHA-256 used here come from
that signed release. A changed coordinator or network can block an update but not replace it.

Features:
- Accurate version + running-binary SHA-256 comparison (handles date/tag changes and hotfix rebuilds)
- Chunked download with automatic HTTP Range resume & retries on transient network drops
- Strict size + SHA-256 verification before staging and again before installation
- Safe Windows one-file PyInstaller replacement: waits for both child and parent bootloader PIDs,
  backs up the existing executable, verifies copied SHA-256, rolls back on error, logs to update.log,
  and relaunches cleanly with PyInstaller environment variables reset.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import release_key

MAX_MANIFEST = 65536               # 64 KiB max JSON
MAX_PACKAGE = 600 * 1024 * 1024    # 600 MiB max installer
_CHUNK_BYTES = 512 * 1024          # 512 KiB streaming chunks
RELEASE_SCHEMA = 1
RELEASE_PLATFORM = "windows-x64"
_CLOCK_SKEW_SECONDS = 24 * 60 * 60


class UpdateNotTrusted(ValueError):
    """The update is not a valid release signed by the ComputeTorrent operator."""


def signed_bytes(release: dict) -> bytes:
    """The exact bytes that the release signature covers."""
    return json.dumps(release, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def verify_release(envelope, now: float | None = None) -> dict:
    """Return the signed release, or raise UpdateNotTrusted."""
    if not release_key.RELEASE_PUBLIC_KEY:
        raise UpdateNotTrusted("This build has no release key, so it cannot install updates")
    if not isinstance(envelope, dict) or not isinstance(envelope.get("release"), dict) \
            or not isinstance(envelope.get("signature"), str):
        raise UpdateNotTrusted("The update is not signed")
    release = envelope["release"]
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(release_key.RELEASE_PUBLIC_KEY))
        key.verify(base64.b64decode(envelope["signature"], validate=True), signed_bytes(release))
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise UpdateNotTrusted("The update signature is not valid") from exc
    if release.get("schema") != RELEASE_SCHEMA or release.get("platform") != RELEASE_PLATFORM:
        raise UpdateNotTrusted("The signed update is for another platform or app version")
    numbers = [release.get(field) for field in ("sequence", "issued", "expires")]
    if any(isinstance(n, bool) or not isinstance(n, int) or n <= 0 for n in numbers):
        raise UpdateNotTrusted("The signed update has invalid dates or sequence")
    now = time.time() if now is None else now
    if release["issued"] > now + _CLOCK_SKEW_SECONDS:
        raise UpdateNotTrusted("The signed update is dated in the future; check this PC's clock")
    if release["expires"] < now:
        raise UpdateNotTrusted("The signed update has expired; the operator must sign it again")
    return release


def trusted_manifest(manifest: dict) -> dict:
    """Verify a manifest and take every security-relevant field from the signed release."""
    if not isinstance(manifest, dict):
        raise ValueError("Update manifest must be a JSON object")
    release = verify_release(manifest.get("signed_release"))
    return validate_manifest({**manifest, **{field: release.get(field) for field in
                                             ("version", "filename", "sha256", "size")}})


def _accept_sequence(folder: Path, manifest: dict) -> None:
    """Refuse a release that is older than one this PC already accepted."""
    state_path = folder / "release-state.json"
    release = manifest["signed_release"]["release"]
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        known, known_sha = int(state["sequence"]), str(state["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        known, known_sha = 0, ""
    if release["sequence"] < known or (release["sequence"] == known and known_sha != manifest["sha256"]):
        raise UpdateNotTrusted("The update is older than one this PC already accepted")
    temporary = state_path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"sequence": release["sequence"], "sha256": manifest["sha256"]}), encoding="utf-8")
    temporary.replace(state_path)


def restart_environment():
    """Launch an independent frozen app without inheriting PyInstaller bootloader state."""
    environment = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("_PYI_", "PYI_", "_MEI"))
    }
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return environment


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _http_base(coordinator_ws_url: str) -> str:
    """Convert ws://host:port/... or wss://host/... to http(s)://host[:port]."""
    url = (coordinator_ws_url or "").strip()
    if not url:
        return "http://127.0.0.1:8001"
    if "://" not in url:
        url = ("http://" + url) if ":" in url else f"http://{url}:8001"
    parsed = urlsplit(url)
    scheme = "https" if parsed.scheme in {"wss", "https"} else "http"
    netloc = parsed.netloc or parsed.path
    if "/" in netloc:
        netloc = netloc.split("/")[0]
    return f"{scheme}://{netloc}"


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        while chunk := fp.read(_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest().lower()


@lru_cache(maxsize=1)
def running_executable_sha256() -> str | None:
    """Return the SHA-256 of the running frozen .exe (cached), or None when running from source."""
    if not getattr(sys, "frozen", False):
        return None
    try:
        exe_path = Path(sys.executable).resolve()
        if exe_path.is_file():
            return _file_sha256(exe_path)
    except OSError:
        return None
    return None


def _date_prefix(v: str) -> tuple[int, int, int] | None:
    """Extract leading YYYY.MM.DD date tuple if present."""
    if not isinstance(v, str):
        return None
    m = re.match(r"^\s*(\d{4})\.(\d{1,2})\.(\d{1,2})", v)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _version_tuple(v: str):
    """Parse version like '2026.12.22-autoupdate1' -> (2026, 12, 22, 1)."""
    if not isinstance(v, str):
        return (0,)
    nums = re.findall(r"\d+", v)
    return tuple(int(n) for n in nums) if nums else (0,)


def validate_manifest(manifest: dict) -> dict:
    """Validate and normalize a provider update manifest dictionary."""
    if not isinstance(manifest, dict):
        raise ValueError("Update manifest must be a JSON object")
    version = str(manifest.get("version") or "").strip()
    filename = str(manifest.get("filename") or "").strip()
    sha256 = str(manifest.get("sha256") or "").strip().lower()
    size = manifest.get("size", 0)
    if not version or not filename or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError("Malformed update manifest (missing version/filename/sha256)")
    if "/" in filename or "\\" in filename or filename in {".", ".."}:
        raise ValueError("Update manifest filename must be a plain basename")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0 or size > MAX_PACKAGE:
        raise ValueError("Update manifest has invalid size field")
    return {
        **manifest,
        "version": version,
        "filename": filename,
        "sha256": sha256,
        "size": size,
    }


def is_update_available(
    manifest: dict,
    current_build: str,
    *,
    current_exe_sha256: str | None = None,
    force: bool = False,
) -> bool:
    """Decide whether `manifest` represents an actionable update for this provider.

    Rules:
    1. If running frozen and the installed binary SHA-256 already matches the manifest SHA-256,
       we are already running that exact build -> return False (unless force=True).
    2. If force=True -> return True.
    3. If manifest date prefix (YYYY.MM.DD) is strictly older than current_build -> refuse downgrade.
    4. If manifest version tuple > current version tuple -> update available.
    5. If manifest date prefix == current date prefix and version string differs (e.g. feature tag
       switched on the same day, such as 2026.12.21-llama-capacity2 -> 2026.12.21-safetensors-range1)
       -> update available.
    6. If version strings are identical, treat as hotfix update only when running frozen and
       current_exe_sha256 is known and differs from manifest sha256.
    """
    clean = validate_manifest(manifest)
    manifest_sha = clean["sha256"]
    manifest_ver = clean["version"]
    curr_ver = str(current_build or "").strip()

    if current_exe_sha256 is None and getattr(sys, "frozen", False):
        current_exe_sha256 = running_executable_sha256()

    if not force and current_exe_sha256 and current_exe_sha256.lower() == manifest_sha:
        return False
    if force:
        return True

    m_date = _date_prefix(manifest_ver)
    c_date = _date_prefix(curr_ver)
    if m_date and c_date:
        if m_date < c_date:
            return False
        if m_date > c_date:
            return True
        # Same date: different version tag (e.g. capacity2 -> range1) or higher build number
        if manifest_ver != curr_ver:
            return True
        return bool(current_exe_sha256 and current_exe_sha256.lower() != manifest_sha)

    m_tup = _version_tuple(manifest_ver)
    c_tup = _version_tuple(curr_ver)
    if m_tup > c_tup:
        return True
    if m_tup == c_tup and manifest_ver != curr_ver:
        return True
    if manifest_ver == curr_ver and current_exe_sha256 and current_exe_sha256.lower() != manifest_sha:
        return True
    return False


def evaluate_manifest(
    coordinator_url: str,
    manifest: dict,
    current_build: str,
    *,
    current_exe_sha256: str | None = None,
    force: bool = False,
):
    """Validate a manifest pushed over WebSocket and return (clean_manifest, http_base, is_newer)."""
    clean = trusted_manifest(manifest)
    base = _http_base(coordinator_url)
    newer = is_update_available(clean, current_build, current_exe_sha256=current_exe_sha256, force=force)
    return clean, base, newer


def _open_url(url: str, headers: dict | None = None, timeout: int = 30):
    req = urllib.request.Request(url, headers={
        "ngrok-skip-browser-warning": "69420",
        "User-Agent": "ComputeTorrent-Provider/1.0",
        "Cache-Control": "no-cache",
        **(headers or {}),
    })
    return urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout)


def check_update(
    coordinator_url: str,
    current_build: str,
    force: bool = False,
    *,
    current_exe_sha256: str | None = None,
):
    """Fetch manifest from coordinator and check if an update is available.

    Returns:
        (manifest_dict, base_http_url, is_newer: bool)
    """
    base = _http_base(coordinator_url)
    manifest_url = base + "/api/provider-update/manifest"
    try:
        with _open_url(manifest_url, timeout=20) as resp:
            raw = resp.read(MAX_MANIFEST + 1)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Update server returned HTTP {e.code}") from e
    except OSError as e:
        raise RuntimeError(f"Cannot reach update server: {e}") from e

    if len(raw) > MAX_MANIFEST:
        raise ValueError("Update manifest too large")

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid update manifest JSON: {e}") from e

    manifest = trusted_manifest(parsed)
    is_newer = is_update_available(
        manifest,
        current_build,
        current_exe_sha256=current_exe_sha256,
        force=force,
    )
    return manifest, base, is_newer


def _notify_progress(callback, downloaded: int, total: int, speed_bps: int):
    if not callback:
        return
    try:
        callback(downloaded, total, speed_bps)
    except TypeError:
        try:
            callback(downloaded, total)
        except Exception:
            pass
    except Exception:
        pass


def stage_update(
    base: str,
    manifest: dict,
    data_dir,
    progress_callback=None,
    *,
    current_build: str = "",
    max_attempts: int = 4,
    chunk_timeout: int = 60,
):
    """Download the installer from coordinator with HTTP Range resume, verify SHA-256, and stage it.

    Returns:
        (Path to staged .exe, manifest_dict)
    """
    clean = trusted_manifest(manifest)
    filename = clean["filename"]
    expected_sha256 = clean["sha256"]
    expected_size = clean["size"]

    folder = Path(data_dir) / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    _accept_sequence(folder, clean)
    partial = folder / f"{filename}.{expected_sha256[:12]}.partial"
    staged = folder / f"{filename}.{expected_sha256[:12]}.staged.exe"

    # Reuse already-verified staged package if present
    if staged.is_file() and staged.stat().st_size == expected_size:
        if _file_sha256(staged) == expected_sha256:
            _notify_progress(progress_callback, expected_size, expected_size, 0)
            return staged, clean
        staged.unlink(missing_ok=True)

    download_url = base.rstrip("/") + "/api/provider-update/download"
    last_error = None

    for attempt in range(1, max(1, int(max_attempts)) + 1):
        try:
            existing = partial.stat().st_size if partial.is_file() else 0
            if existing > expected_size:
                partial.unlink(missing_ok=True)
                existing = 0

            headers = {"Range": f"bytes={existing}-"} if existing > 0 else {}
            with _open_url(download_url, headers=headers, timeout=chunk_timeout) as source:
                status = getattr(source, "status", source.getcode())
                if existing > 0 and status == 206:
                    mode = "ab"
                    downloaded = existing
                else:
                    mode = "wb"
                    downloaded = 0

                last_t = time.monotonic()
                last_b = downloaded
                speed_bps = 0
                _notify_progress(progress_callback, downloaded, expected_size, 0)

                with partial.open(mode) as target:
                    while True:
                        chunk = source.read(_CHUNK_BYTES)
                        if not chunk:
                            break
                        downloaded += len(chunk)
                        if downloaded > MAX_PACKAGE or downloaded > expected_size:
                            raise ValueError("Download exceeded declared package size")
                        target.write(chunk)
                        now = time.monotonic()
                        dt = now - last_t
                        if dt >= 0.25 or downloaded == expected_size:
                            speed_bps = max(0, int((downloaded - last_b) / max(dt, 0.001)))
                            last_t, last_b = now, downloaded
                            _notify_progress(progress_callback, downloaded, expected_size, speed_bps)

            if downloaded != expected_size:
                raise RuntimeError(
                    f"Incomplete download ({downloaded}/{expected_size} bytes); retrying"
                )

            actual_sha256 = _file_sha256(partial)
            if actual_sha256 != expected_sha256:
                partial.unlink(missing_ok=True)
                raise ValueError(
                    f"SHA256 mismatch: got {actual_sha256[:16]}... expected {expected_sha256[:16]}..."
                )

            if staged.is_file():
                staged.unlink(missing_ok=True)
            partial.replace(staged)
            # Clean up older staged packages
            for old in folder.glob("*.staged.exe"):
                if old != staged:
                    try:
                        old.unlink(missing_ok=True)
                    except OSError:
                        pass
            return staged, clean
        except ValueError:
            raise
        except Exception as exc:
            last_error = exc
            if attempt < max_attempts:
                time.sleep(min(6.0, 1.5 * attempt))

    raise RuntimeError(f"Download failed after {max_attempts} attempts: {last_error}")


def _pids_to_wait_for(target: Path) -> list[int]:
    """Return both current PID and parent PyInstaller bootloader PID (if same executable)."""
    pids = [os.getpid()]
    ppid = os.getppid()
    if ppid and ppid != os.getpid():
        try:
            import psutil
            parent = psutil.Process(ppid)
            if Path(parent.exe()).resolve() == target.resolve():
                pids.append(ppid)
        except Exception:
            # Conservative fallback: only include ppid if verified above.
            pass
    return pids


def read_last_update_notice(data_dir) -> dict | None:
    """Read and consume the one-shot update completion notice written by install-update.ps1."""
    notice_path = Path(data_dir) / "updates" / "last-update-result.json"
    if not notice_path.is_file():
        return None
    try:
        data = json.loads(notice_path.read_text(encoding="utf-8-sig"))
    except Exception:
        data = None
    try:
        notice_path.unlink(missing_ok=True)
    except OSError:
        pass
    return data if isinstance(data, dict) else None


SOURCE_UPDATE_HELP = "This app runs from source code. Update it with: git pull"


def restart_with_update(staged, data_dir, *, current_build: str = ""):
    """Replace the installed executable (with backup & SHA-256 verification) and relaunch cleanly."""
    path, raw_manifest = staged
    manifest = trusted_manifest(raw_manifest)
    path = Path(path)
    if not path.is_file():
        raise ValueError("Staged update package not found")

    expected_sha256 = manifest["sha256"]
    if _file_sha256(path) != expected_sha256:
        raise ValueError("Staged installer SHA256 mismatch — file may have been corrupted")

    if not getattr(sys, "frozen", False):
        raise RuntimeError(SOURCE_UPDATE_HELP)
    target = Path(sys.executable).resolve()

    updates_dir = Path(data_dir) / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)
    script = updates_dir / "install-update.ps1"
    log_path = updates_dir / "update.log"
    result_path = updates_dir / "last-update-result.json"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    clean_env = restart_environment()

    dest_dir = str(target.parent)
    wait_pids = ",".join(str(p) for p in _pids_to_wait_for(target))
    new_version = manifest["version"]
    script.write_text(
        r'''param(
    [string]$WaitPids,
    [string]$Source,
    [string]$Destination,
    [string]$WorkDir,
    [string]$ExpectedSha256,
    [string]$Version,
    [string]$LogPath,
    [string]$ResultPath
)
$ErrorActionPreference = 'Stop'
function Write-Log([string]$msg) {
    $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $msg"
    Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue
}

Write-Log "Starting update to v$Version (WaitPids=$WaitPids)"
$pidList = @()
foreach ($raw in ($WaitPids -split ',')) {
    $n = 0
    if ([int]::TryParse($raw.Trim(), [ref]$n) -and $n -gt 0) { $pidList += $n }
}

# Wait up to 45s for both child and PyInstaller parent bootloader processes to exit
$deadline = (Get-Date).AddSeconds(45)
while ((Get-Date) -lt $deadline) {
    $alive = $false
    foreach ($p in $pidList) {
        if (Get-Process -Id $p -ErrorAction SilentlyContinue) { $alive = $true; break }
    }
    if (-not $alive) { break }
    Start-Sleep -Milliseconds 350
}

# Also wait briefly if any other process still holds the exact destination executable path
$targetNorm = [System.IO.Path]::GetFullPath($Destination)
$backup = "$Destination.bak"
$replaced = $false

try {
    if (Test-Path -LiteralPath $backup) {
        Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
    }
    for ($attempt = 0; $attempt -lt 45; $attempt++) {
        try {
            if (Test-Path -LiteralPath $Destination) {
                Move-Item -LiteralPath $Destination -Destination $backup -Force
            }
            Copy-Item -LiteralPath $Source -Destination $Destination -Force
            $actualHash = (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($actualHash -ne $ExpectedSha256.ToLowerInvariant()) {
                throw "Copied executable SHA256 mismatch ($actualHash != $ExpectedSha256)"
            }
            $replaced = $true
            break
        } catch {
            Write-Log "Attempt $($attempt + 1) failed: $($_.Exception.Message)"
            if ((-not (Test-Path -LiteralPath $Destination)) -and (Test-Path -LiteralPath $backup)) {
                Move-Item -LiteralPath $backup -Destination $Destination -Force -ErrorAction SilentlyContinue
            }
            if ($attempt -eq 44) { throw }
            Start-Sleep -Milliseconds 800
        }
    }

    if ($replaced) {
        Write-Log "Replaced $Destination successfully and verified SHA256."
        Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
        @{ status = 'ok'; version = $Version; updated_at = (Get-Date).ToString('o') } |
            ConvertTo-Json | Set-Content -LiteralPath $ResultPath -Encoding UTF8 -ErrorAction SilentlyContinue
    }
} catch {
    Write-Log "FATAL update error: $($_.Exception.Message)"
    if (Test-Path -LiteralPath $backup) {
        Move-Item -LiteralPath $backup -Destination $Destination -Force -ErrorAction SilentlyContinue
        Write-Log "Rolled back previous executable from backup."
    }
    @{ status = 'failed'; version = $Version; error = $_.Exception.Message; updated_at = (Get-Date).ToString('o') } |
        ConvertTo-Json | Set-Content -LiteralPath $ResultPath -Encoding UTF8 -ErrorAction SilentlyContinue
}

# Clean PyInstaller bootloader variables so relaunched process starts fresh
Remove-Item Env:\_MEIPASS* -ErrorAction SilentlyContinue
Remove-Item Env:\_PYI_* -ErrorAction SilentlyContinue
Remove-Item Env:\PYI_* -ErrorAction SilentlyContinue
$env:PYINSTALLER_RESET_ENVIRONMENT = "1"
[System.Environment]::SetEnvironmentVariable("_MEIPASS2", $null, "Process")
[System.Environment]::SetEnvironmentVariable("_MEIPASS", $null, "Process")

Write-Log "Relaunching $Destination"
Start-Process -FilePath $Destination -WorkingDirectory $WorkDir
''',
        encoding="utf-8",
    )
    subprocess.Popen(
        [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(script),
            "-WaitPids", wait_pids,
            "-Source", str(path.resolve()),
            "-Destination", str(target),
            "-WorkDir", dest_dir,
            "-ExpectedSha256", expected_sha256,
            "-Version", new_version,
            "-LogPath", str(log_path.resolve()),
            "-ResultPath", str(result_path.resolve()),
        ],
        env=clean_env,
        creationflags=flags,
    )
