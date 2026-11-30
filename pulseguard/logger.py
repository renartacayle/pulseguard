"""Crash-safe 1-second hardware power, voltage, clock, and thermal telemetry logger."""

from __future__ import annotations

import csv
import os
import signal
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

from .paths import BACKUP_FILENAME, LOG_FILENAME, resolve_write_log_dir
from .sensors import TelemetrySampler, fmt

BASE_HEADER = [
    "timestamp",
    "boot_id",
    "uptime_s",
    "cpu_pct",
    "load_1m",
    "no_turbo",
    "cpu_mhz_avg",
    "cpu_mhz_max",
    "cpu_pkg_w",
    "cpu_core_w",
    "cpu_pkg_c",
    "cpu_max_core_c",
    "gpu_vdd_mv",
    "gpu_w",
    "gpu_cap_w",
    "gpu_busy_pct",
    "gpu_sclk_mhz",
    "gpu_mclk_mhz",
    "gpu_edge_c",
    "gpu_junc_c",
    "gpu_mem_c",
    "gpu_fan_rpm",
    "board_acpi_c",
    "mobo_rails",
]

EXTENDED_HEADER = BASE_HEADER + ["mem_used_pct", "nvme_c"]
MAX_BYTES = 20 * 1024 * 1024
DEFAULT_INTERVAL_SEC = 1.0


def _read_existing_header(path: Path) -> list[str] | None:
    if not path.exists() or path.stat().st_size == 0:
        return None
    try:
        with open(path, "r", encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader, None)
            return header if header else None
    except OSError:
        return None


def _open_log_writer(
    log_dir: Path,
    max_bytes: int = MAX_BYTES,
) -> tuple[IO[str], Any, list[str]]:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / LOG_FILENAME
    backup_file = log_dir / BACKUP_FILENAME

    if log_file.exists() and log_file.stat().st_size >= max_bytes:
        os.replace(log_file, backup_file)

    existing_header = _read_existing_header(log_file)
    active_header = existing_header if existing_header else EXTENDED_HEADER
    need_header = existing_header is None

    fh = open(log_file, "a", encoding="utf-8", newline="")
    writer = csv.writer(fh)
    if need_header:
        writer.writerow(active_header)
        fh.flush()
        os.fsync(fh.fileno())
    return fh, writer, active_header


def format_row(sample: dict[str, Any], header: list[str]) -> list[str]:
    """Serialize a sample dictionary according to the target CSV header."""
    formatted_map = {
        "timestamp": str(sample.get("timestamp", "NA")),
        "boot_id": str(sample.get("boot_id", "NA")),
        "uptime_s": fmt(sample.get("uptime_s"), 1),
        "cpu_pct": fmt(sample.get("cpu_pct"), 1),
        "load_1m": fmt(sample.get("load_1m"), 2),
        "no_turbo": str(sample.get("no_turbo", "NA")),
        "cpu_mhz_avg": fmt(sample.get("cpu_mhz_avg"), 0),
        "cpu_mhz_max": fmt(sample.get("cpu_mhz_max"), 0),
        "cpu_pkg_w": fmt(sample.get("cpu_pkg_w"), 2),
        "cpu_core_w": fmt(sample.get("cpu_core_w"), 2),
        "cpu_pkg_c": fmt(sample.get("cpu_pkg_c"), 1),
        "cpu_max_core_c": fmt(sample.get("cpu_max_core_c"), 1),
        "gpu_vdd_mv": fmt(sample.get("gpu_vdd_mv"), 0),
        "gpu_w": fmt(sample.get("gpu_w"), 2),
        "gpu_cap_w": fmt(sample.get("gpu_cap_w"), 0),
        "gpu_busy_pct": fmt(sample.get("gpu_busy_pct"), 0),
        "gpu_sclk_mhz": (
            str(sample["gpu_sclk_mhz"])
            if sample.get("gpu_sclk_mhz") is not None
            else "NA"
        ),
        "gpu_mclk_mhz": (
            str(sample["gpu_mclk_mhz"])
            if sample.get("gpu_mclk_mhz") is not None
            else "NA"
        ),
        "gpu_edge_c": fmt(sample.get("gpu_edge_c"), 1),
        "gpu_junc_c": fmt(sample.get("gpu_junc_c"), 1),
        "gpu_mem_c": fmt(sample.get("gpu_mem_c"), 1),
        "gpu_fan_rpm": fmt(sample.get("gpu_fan_rpm"), 0),
        "board_acpi_c": fmt(sample.get("board_acpi_c"), 1),
        "mobo_rails": str(sample.get("mobo_rails", "NA")),
        "mem_used_pct": fmt(sample.get("mem_used_pct"), 1),
        "nvme_c": fmt(sample.get("nvme_c"), 1),
    }
    return [formatted_map.get(col, "NA") for col in header]


def run_daemon(
    log_dir: str | Path | None = None,
    interval_sec: float = DEFAULT_INTERVAL_SEC,
    max_bytes: int = MAX_BYTES,
    max_ticks: int | None = None,
    install_signals: bool = True,
) -> int:
    """Run the crash-safe 1-second hardware telemetry logger loop."""
    target_dir = resolve_write_log_dir(log_dir)
    sampler = TelemetrySampler()
    time.sleep(0.2)

    running = True

    def _stop(_signum: int, _frame: Any) -> None:
        nonlocal running
        running = False

    if install_signals:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

    fh, writer, active_header = _open_log_writer(target_dir, max_bytes=max_bytes)
    log_file = target_dir / LOG_FILENAME

    try:
        next_tick = time.monotonic()
        ticks = 0
        while running:
            ticks += 1
            ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
            sample = sampler.sample(ts)

            if log_file.exists() and log_file.stat().st_size >= max_bytes:
                fh.close()
                fh, writer, active_header = _open_log_writer(target_dir, max_bytes=max_bytes)

            writer.writerow(format_row(sample, active_header))
            fh.flush()
            os.fsync(fh.fileno())

            if max_ticks is not None and ticks >= max_ticks:
                break

            next_tick += interval_sec
            sleep_for = next_tick - time.monotonic()
            if sleep_for > 0:
                time.sleep(sleep_for)
            else:
                next_tick = time.monotonic()
    finally:
        try:
            fh.flush()
            os.fsync(fh.fileno())
        finally:
            fh.close()
    return 0
