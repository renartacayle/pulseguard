"""System health & Linux guard diagnostics (pulseguard doctor)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .paths import active_log_file, discover_log_files
from .sensors import discover_sensors, read_text


def _systemd_state(unit: str, user: bool = False) -> str:
    cmd = ["systemctl"]
    if user:
        cmd.append("--user")
    cmd.extend(["is-active", unit])
    try:
        out = subprocess.check_output(cmd, text=True, timeout=1.5, stderr=subprocess.DEVNULL).strip()
        return out or "unknown"
    except subprocess.CalledProcessError as exc:
        out = (exc.output or "").strip()
        return out or "inactive"
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def _systemd_enabled(unit: str, user: bool = False) -> str:
    cmd = ["systemctl"]
    if user:
        cmd.append("--user")
    cmd.extend(["is-enabled", unit])
    try:
        out = subprocess.check_output(cmd, text=True, timeout=1.5, stderr=subprocess.DEVNULL).strip()
        return out or "unknown"
    except subprocess.CalledProcessError as exc:
        out = (exc.output or "").strip()
        return out or "disabled"
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def run_doctor(explicit_dir: str | Path | None = None) -> dict[str, Any]:
    """Inspect active services, sensor visibility, RAPL readability, and journald persistence."""
    sensors = discover_sensors()
    log_files = discover_log_files(explicit_dir)
    newest_log = active_log_file(explicit_dir)

    # Check both new pulseguard-logger and legacy power-logger user units
    pg_logger_active = _systemd_state("pulseguard-logger.service", user=True)
    legacy_logger_active = _systemd_state("power-logger.service", user=True)
    active_logger_unit = (
        "pulseguard-logger.service"
        if pg_logger_active == "active"
        else ("power-logger.service" if legacy_logger_active == "active" else "pulseguard-logger.service")
    )
    logger_state = (
        "active"
        if "active" in (pg_logger_active, legacy_logger_active)
        else pg_logger_active
    )

    pg_vrm_active = _systemd_state("pulseguard-vrm-guard.service", user=False)
    legacy_vrm_active = _systemd_state("vrm-safety.service", user=False)
    vrm_unit = (
        "pulseguard-vrm-guard.service"
        if pg_vrm_active == "active"
        else ("vrm-safety.service" if legacy_vrm_active == "active" else "pulseguard-vrm-guard.service")
    )
    vrm_state = "active" if "active" in (pg_vrm_active, legacy_vrm_active) else legacy_vrm_active

    rapl_readable = False
    if sensors.rapl_pkg_domain:
        rapl_readable = os.access(os.path.join(sensors.rapl_pkg_domain, "energy_uj"), os.R_OK)

    boost_val = read_text(sensors.boost_path) if sensors.boost_path else None
    turbo_capped = False
    if boost_val is not None:
        turbo_capped = (boost_val == "1") if sensors.boost_inverted else (boost_val == "0")

    persistent_journal = os.path.isdir("/var/log/journal")

    checks = [
        {
            "id": "telemetry_daemon",
            "label": f"1s Telemetry Logger ({active_logger_unit})",
            "status": "ok" if logger_state == "active" else "warn",
            "detail": f"state={logger_state}",
        },
        {
            "id": "vrm_guard",
            "label": f"Boot VRM / Turbo Guard ({vrm_unit})",
            "status": "ok" if vrm_state == "active" else "info",
            "detail": f"state={vrm_state}, turbo_capped={turbo_capped}",
        },
        {
            "id": "rapl_energy",
            "label": "CPU Power Meter (RAPL energy_uj)",
            "status": "ok" if rapl_readable else "warn",
            "detail": sensors.rapl_pkg_domain or "not detected",
        },
        {
            "id": "cpu_thermal",
            "label": "CPU Thermal Sensor",
            "status": "ok" if sensors.coretemp_hwmon else "warn",
            "detail": sensors.detected_names.get("cpu_hwmon", "not found"),
        },
        {
            "id": "gpu_sensor",
            "label": "GPU Power & Thermal Sensor",
            "status": "ok" if (sensors.amdgpu_hwmon or sensors.has_nvidia_smi or sensors.intel_gpu_hwmon) else "warn",
            "detail": sensors.detected_names.get("gpu_hwmon", "not found"),
        },
        {
            "id": "superio_rails",
            "label": "Motherboard Super I/O Rails",
            "status": "ok" if sensors.superio_hwmon else "info",
            "detail": sensors.detected_names.get("superio_hwmon", "not loaded (optional: lm-sensors / it87 / nct6775)"),
        },
        {
            "id": "journald_persist",
            "label": "Persistent Systemd Journal (/var/log/journal)",
            "status": "ok" if persistent_journal else "warn",
            "detail": "enabled across reboots" if persistent_journal else "volatile only (/run/log/journal)",
        },
    ]

    return {
        "hostname": os.uname().nodename,
        "kernel": os.uname().release,
        "cpu_vendor": sensors.cpu_vendor,
        "logger_unit": active_logger_unit,
        "logger_state": logger_state,
        "vrm_unit": vrm_unit,
        "vrm_state": vrm_state,
        "vrm_enabled": _systemd_enabled(vrm_unit, user=False),
        "turbo_capped": turbo_capped,
        "rapl_readable": rapl_readable,
        "persistent_journal": persistent_journal,
        "log_files": [str(p) for p in log_files],
        "active_log": str(newest_log) if newest_log else None,
        "detected_sensors": sensors.detected_names,
        "has_sensors_detect": shutil.which("sensors-detect") is not None,
        "has_tui_binary": shutil.which("pulseguard-tui") is not None,
        "checks": checks,
    }
