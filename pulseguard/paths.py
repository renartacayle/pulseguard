"""XDG-compliant path resolution and legacy power-monitor discovery."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable


DEFAULT_APP_DIR = "pulseguard"
LEGACY_APP_DIR = "power-monitor"
LOG_FILENAME = "power_log.csv"
BACKUP_FILENAME = "power_log.csv.1"


def xdg_data_home() -> Path:
    """Return XDG_DATA_HOME or ~/.local/share."""
    raw = os.environ.get("XDG_DATA_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".local" / "share"


def default_data_dir() -> Path:
    """Return the writable data directory for PulseGuard logs."""
    override = os.environ.get("PULSEGUARD_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return xdg_data_home() / DEFAULT_APP_DIR


def legacy_data_dir() -> Path:
    """Return the legacy power-monitor directory used before repo packaging."""
    return xdg_data_home() / LEGACY_APP_DIR


def resolve_write_log_dir(explicit_dir: str | Path | None = None) -> Path:
    """Select the target directory for writing telemetry logs."""
    if explicit_dir:
        return Path(explicit_dir).expanduser()
    env_dir = os.environ.get("PULSEGUARD_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    primary = default_data_dir()
    legacy = legacy_data_dir()
    # Keep appending to legacy power-monitor if it already contains active logs
    # and the new pulseguard directory has not been initialized yet.
    if not (primary / LOG_FILENAME).exists() and (legacy / LOG_FILENAME).exists():
        return legacy
    return primary


def discover_log_files(explicit_dir: str | Path | None = None) -> list[Path]:
    """Return existing telemetry CSV paths ordered chronologically (oldest first)."""
    candidate_dirs: list[Path] = []
    if explicit_dir:
        candidate_dirs.append(Path(explicit_dir).expanduser())
    else:
        env_dir = os.environ.get("PULSEGUARD_DATA_DIR", "").strip()
        if env_dir:
            candidate_dirs.append(Path(env_dir).expanduser())
        else:
            for d in (legacy_data_dir(), default_data_dir()):
                if d not in candidate_dirs:
                    candidate_dirs.append(d)

    files: list[Path] = []
    seen: set[Path] = set()
    for directory in candidate_dirs:
        for name in (BACKUP_FILENAME, LOG_FILENAME):
            path = directory / name
            if path.is_file() and path.stat().st_size > 0:
                resolved = path.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    files.append(path)
    return files


def active_log_file(explicit_dir: str | Path | None = None) -> Path | None:
    """Return the most recently modified telemetry log file, if any exists."""
    files = [
        p
        for p in discover_log_files(explicit_dir)
        if p.name == LOG_FILENAME
    ]
    if not files:
        all_files = discover_log_files(explicit_dir)
        return all_files[-1] if all_files else None
    return max(files, key=lambda p: p.stat().st_mtime_ns)


def ensure_parent(path: Path) -> None:
    """Create parent directories cleanly."""
    path.parent.mkdir(parents=True, exist_ok=True)


def unique_paths(paths: Iterable[Path]) -> list[Path]:
    """Deduplicate paths while preserving order."""
    out: list[Path] = []
    seen: set[Path] = set()
    for p in paths:
        rp = p.resolve()
        if rp not in seen:
            seen.add(rp)
            out.append(p)
    return out
