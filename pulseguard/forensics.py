"""Linux boot crash forensics, anomaly detection, and high-speed CSV log indexer."""

from __future__ import annotations

import csv
import os
import re
import statistics
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .paths import discover_log_files
from .sensors import read_text

NUMERIC_FIELDS = (
    "uptime_s",
    "cpu_pct",
    "load_1m",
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
    "mem_used_pct",
    "nvme_c",
)

CLEAN_SHUTDOWN_MARKERS = (
    "systemd-shutdown",
    "systemd-poweroff.service",
    "systemd-reboot.service",
    "systemd-halt.service",
    "reached target system power off",
    "reached target system reboot",
    "shutting down.",
    "powering off.",
    "journal stopped",
)

KERNEL_CRITICAL_PATTERNS = (
    ("MCE / Hardware Error", re.compile(r"\b(mce|machine check|hardware error|whea)\b", re.I)),
    ("Thermal Trip", re.compile(r"(critical temperature|thermal trip|overheated|throttled)", re.I)),
    ("AMDGPU / GPU Fault", re.compile(r"(amdgpu.*(reset|hang|timeout|ring|page fault)|gpu hang|nvrm.*xid)", re.I)),
    ("USB / Hub Disconnect", re.compile(r"(usb .* disconnect|over-current|xhci_hcd.*error)", re.I)),
    ("OOM Killer", re.compile(r"(out of memory|killed process \d+)", re.I)),
    ("Kernel Panic / Oops", re.compile(r"(kernel panic|oops:|bug: unable to handle)", re.I)),
    ("NVMe / Disk I/O Error", re.compile(r"(nvme.*timeout|blk_update_request|i/o error)", re.I)),
)

JOURNAL_BOOT_RE = re.compile(
    r"^\s*(-?\d+)\s+([0-9a-f]{32})\s+(.+?)\s*[—-]\s*(.+?)\s*$"
)


def _to_float(raw: str | None) -> float | None:
    if raw is None or raw == "" or raw == "NA":
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def parse_mobo_rails(raw: str | None) -> dict[str, int]:
    """Parse 'in0=984|in2=2220|+5V=4464' into an integer mV dict."""
    if not raw or raw == "NA":
        return {}
    out: dict[str, int] = {}
    for item in raw.split("|"):
        if "=" not in item:
            continue
        k, v = item.split("=", 1)
        try:
            out[k] = int(round(float(v)))
        except ValueError:
            continue
    return out


def parse_csv_row(row: dict[str, str]) -> dict[str, Any]:
    """Convert raw CSV DictReader row into typed telemetry dict."""
    parsed: dict[str, Any] = {
        "timestamp": row.get("timestamp", ""),
        "boot_id": (row.get("boot_id") or "NA")[:8],
        "no_turbo": row.get("no_turbo", "NA"),
        "mobo_rails": row.get("mobo_rails", "NA"),
        "mobo_rails_map": parse_mobo_rails(row.get("mobo_rails")),
    }
    for key in NUMERIC_FIELDS:
        parsed[key] = _to_float(row.get(key))
    # Derived total CPU+GPU power when available
    cpw = parsed.get("cpu_pkg_w")
    gpw = parsed.get("gpu_w")
    parsed["total_pkg_gpu_w"] = (
        round((cpw or 0.0) + (gpw or 0.0), 2)
        if (cpw is not None or gpw is not None)
        else None
    )
    return parsed


@dataclass
class _CachedFile:
    inode: int
    offset: int
    header: list[str]
    rows: list[dict[str, Any]] = field(default_factory=list)


class LogStore:
    """Thread-safe incremental CSV log reader caching historical rows in memory."""

    def __init__(self, explicit_dir: str | Path | None = None) -> None:
        self.explicit_dir = explicit_dir
        self._lock = threading.Lock()
        self._files: dict[Path, _CachedFile] = {}

    def _read_incremental(self, path: Path) -> list[dict[str, Any]]:
        try:
            st = path.stat()
        except OSError:
            self._files.pop(path, None)
            return []

        cached = self._files.get(path)
        if cached is None or cached.inode != st.st_ino or st.st_size < cached.offset:
            rows: list[dict[str, Any]] = []
            header: list[str] = []
            with open(path, "r", encoding="utf-8", errors="replace", newline="") as fh:
                reader = csv.reader(fh)
                header = next(reader, [])
                for raw_vals in reader:
                    if not raw_vals or len(raw_vals) < 2:
                        continue
                    row_dict = {
                        header[i]: raw_vals[i] if i < len(raw_vals) else "NA"
                        for i in range(len(header))
                    }
                    rows.append(parse_csv_row(row_dict))
                end_offset = fh.tell()
            cached = _CachedFile(
                inode=st.st_ino,
                offset=end_offset,
                header=header,
                rows=rows,
            )
            self._files[path] = cached
            return list(cached.rows)

        if st.st_size == cached.offset:
            return list(cached.rows)

        with open(path, "rb") as fh:
            fh.seek(cached.offset)
            raw_bytes = fh.read()

        if raw_bytes and cached.header:
            last_nl = raw_bytes.rfind(b"\n")
            if last_nl == -1:
                return list(cached.rows)
            complete_bytes = raw_bytes[: last_nl + 1]
            text_chunk = complete_bytes.decode("utf-8", errors="replace")
            reader = csv.reader(text_chunk.splitlines())
            for raw_vals in reader:
                if not raw_vals or len(raw_vals) < 2:
                    continue
                if raw_vals[0] == "timestamp":
                    continue
                row_dict = {
                    cached.header[i]: raw_vals[i] if i < len(cached.header) else "NA"
                    for i in range(len(cached.header))
                }
                cached.rows.append(parse_csv_row(row_dict))
            cached.offset += len(complete_bytes)

        return list(cached.rows)

    def load_all_rows(self) -> tuple[list[dict[str, Any]], list[str]]:
        """Load and merge rows across rotated and active telemetry CSV files."""
        with self._lock:
            paths = discover_log_files(self.explicit_dir)
            merged: list[dict[str, Any]] = []
            seen_keys: set[tuple[str, str]] = set()
            for p in paths:
                for row in self._read_incremental(p):
                    key = (row["timestamp"], row["boot_id"])
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    merged.append(row)
            return merged, [str(p) for p in paths]

    def read_latest_row(self) -> dict[str, Any] | None:
        """Read only the newest valid CSV line without scanning full history."""
        paths = discover_log_files(self.explicit_dir)
        if not paths:
            return None
        newest = paths[-1]
        try:
            with open(newest, "rb") as fh:
                header_line = fh.readline().decode("utf-8", errors="replace").strip()
                if not header_line:
                    return None
                header = next(csv.reader([header_line]))
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                seek_pos = max(0, size - 8192)
                fh.seek(seek_pos)
                tail = fh.read().decode("utf-8", errors="replace").splitlines()
                for line in reversed(tail):
                    if not line.strip() or line.startswith("timestamp,"):
                        continue
                    vals = next(csv.reader([line]))
                    if len(vals) < 2:
                        continue
                    row_dict = {
                        header[i]: vals[i] if i < len(header) else "NA"
                        for i in range(len(header))
                    }
                    return parse_csv_row(row_dict)
        except OSError:
            return None
        return None


def list_journal_boots(limit: int = 25) -> list[dict[str, Any]]:
    """Query systemd journalctl --list-boots cleanly without failing if unavailable."""
    try:
        out = subprocess.check_output(
            ["journalctl", "--list-boots", "--no-pager"],
            text=True,
            timeout=3.0,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return []

    boots: list[dict[str, Any]] = []
    for line in out.splitlines():
        m = JOURNAL_BOOT_RE.match(line)
        if not m:
            continue
        idx = int(m.group(1))
        full_id = m.group(2)
        boots.append(
            {
                "journal_index": idx,
                "full_boot_id": full_id,
                "boot_id": full_id[:8],
                "journal_start": m.group(3).strip(),
                "journal_end": m.group(4).strip(),
            }
        )
    return boots[-limit:]


def read_last_x_lines(limit: int = 80) -> list[str]:
    """Read wtmp boot/shutdown/crash entries from last -x."""
    try:
        out = subprocess.check_output(
            ["last", "-x", "-n", str(limit), "-F"],
            text=True,
            timeout=2.0,
            stderr=subprocess.DEVNULL,
        )
        return out.splitlines()
    except (OSError, subprocess.SubprocessError):
        return []


def read_journal_boot_tail(full_boot_id: str, lines: int = 35) -> list[str]:
    """Fetch final journal lines of a specific systemd boot ID."""
    if not full_boot_id or len(full_boot_id) < 8:
        return []
    try:
        out = subprocess.check_output(
            ["journalctl", "-b", full_boot_id, "-n", str(lines), "--no-pager"],
            text=True,
            timeout=3.0,
            stderr=subprocess.DEVNULL,
        )
        return [ln for ln in out.splitlines() if not ln.startswith("-- Boot ")]
    except (OSError, subprocess.SubprocessError):
        return []


def read_journal_boot_errors(full_boot_id: str, lines: int = 25) -> list[str]:
    """Fetch high-severity kernel/system messages for a specific boot ID."""
    if not full_boot_id or len(full_boot_id) < 8:
        return []
    try:
        out = subprocess.check_output(
            ["journalctl", "-b", full_boot_id, "-p", "0..4", "-n", str(lines), "--no-pager"],
            text=True,
            timeout=3.0,
            stderr=subprocess.DEVNULL,
        )
        return [
            ln
            for ln in out.splitlines()
            if ln.strip() and not ln.startswith("-- ")
        ]
    except (OSError, subprocess.SubprocessError):
        return []


def get_current_boot_id8(proc_root: str = "/proc") -> str:
    """Return short 8-char kernel boot_id of the running host."""
    return (read_text(os.path.join(proc_root, "sys/kernel/random/boot_id")) or "")[:8]


def _classify_boot_status(
    boot_id8: str,
    current_boot_id8: str,
    full_boot_id: str | None,
    tail_lines: list[str],
    has_journal_entry: bool,
) -> tuple[str, str]:
    if boot_id8 and current_boot_id8 and boot_id8 == current_boot_id8:
        return "ACTIVE", "Boot currently running"

    joined = "\n".join(tail_lines).lower()
    if any(marker in joined for marker in CLEAN_SHUTDOWN_MARKERS):
        return "CLEAN", "Verified systemd-shutdown / poweroff sequence in journal"

    if full_boot_id and tail_lines:
        return (
            "CRASH",
            "Boot ended abruptly without systemd-shutdown / Journal stopped marker",
        )

    if has_journal_entry and not tail_lines:
        return "UNKNOWN", "Journal tail unavailable for this boot"

    return "UNKNOWN", "No systemd journal record linked to this boot"


def _compute_series_stats(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    return {
        "min": round(min(values), 2),
        "avg": round(statistics.fmean(values), 2),
        "median": round(statistics.median(values), 2),
        "max": round(max(values), 2),
        "last": round(values[-1], 2),
    }


def compute_rail_matrix(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compute min/avg/max/last/spread% across all Super I/O voltage rails."""
    buckets: dict[str, list[int]] = {}
    for r in rows:
        for rail, mv in (r.get("mobo_rails_map") or {}).items():
            buckets.setdefault(rail, []).append(mv)

    matrix: list[dict[str, Any]] = []
    for rail, vals in buckets.items():
        mn = min(vals)
        mx = max(vals)
        avg = statistics.fmean(vals)
        spread_pct = ((mx - mn) / avg * 100.0) if avg > 0 else 0.0
        matrix.append(
            {
                "rail": rail,
                "min_mv": mn,
                "avg_mv": round(avg, 1),
                "max_mv": mx,
                "last_mv": vals[-1],
                "spread_pct": round(spread_pct, 2),
                "samples": len(vals),
            }
        )
    return matrix


def detect_anomalies_and_verdict(
    status: str,
    rows: list[dict[str, Any]],
    rail_matrix: list[dict[str, Any]],
    journal_errors: list[str],
    journal_tail: list[str],
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Analyze pre-crash window, thermal peaks, rail stability, and journal markers."""
    anomalies: list[dict[str, str]] = []
    pre_window = rows[-120:] if len(rows) > 120 else rows

    # 1. Kernel / System journal signature matches
    combined_logs = "\n".join(journal_errors + journal_tail)
    matched_signals: list[str] = []
    for label, pattern in KERNEL_CRITICAL_PATTERNS:
        if pattern.search(combined_logs):
            matched_signals.append(label)
            anomalies.append(
                {
                    "severity": "critical" if "Panic" in label or "MCE" in label or "Thermal" in label else "warn",
                    "code": label.lower().replace(" ", "_").replace("/", "_"),
                    "message": f"Journal signature detected: {label}",
                }
            )

    # 2. Thermal checks (CPU / GPU Junction / GPU Edge)
    cpu_temps = [r["cpu_pkg_c"] for r in rows if r.get("cpu_pkg_c") is not None]
    gpu_junc_temps = [r["gpu_junc_c"] for r in rows if r.get("gpu_junc_c") is not None]
    gpu_edge_temps = [r["gpu_edge_c"] for r in rows if r.get("gpu_edge_c") is not None]
    gpu_fans = [r["gpu_fan_rpm"] for r in rows if r.get("gpu_fan_rpm") is not None]
    gpu_busy = [r["gpu_busy_pct"] for r in rows if r.get("gpu_busy_pct") is not None]

    if cpu_temps and max(cpu_temps) >= 92.0:
        anomalies.append(
            {
                "severity": "critical",
                "code": "cpu_thermal_high",
                "message": f"CPU package reached {max(cpu_temps):.1f}°C",
            }
        )
    if gpu_junc_temps and max(gpu_junc_temps) >= 100.0:
        anomalies.append(
            {
                "severity": "critical",
                "code": "gpu_junction_overheat",
                "message": f"GPU junction reached {max(gpu_junc_temps):.1f}°C",
            }
        )
    if gpu_edge_temps and max(gpu_edge_temps) >= 75.0 and gpu_fans and max(gpu_fans) == 0:
        anomalies.append(
            {
                "severity": "critical",
                "code": "gpu_fan_zero_rpm_hot",
                "message": f"GPU fan remained 0 RPM while GPU reached {max(gpu_edge_temps):.1f}°C",
            }
        )

    # 3. Pre-crash rail sag or spike vs session median
    pre_rail_matrix = compute_rail_matrix(pre_window) if pre_window else []
    pre_by_rail = {item["rail"]: item for item in pre_rail_matrix}
    for rail_stat in rail_matrix:
        rail = rail_stat["rail"]
        avg = rail_stat["avg_mv"]
        if avg <= 0:
            continue
        if rail_stat["spread_pct"] >= 12.0 and rail not in ("in11", "in4", "in5"):
            anomalies.append(
                {
                    "severity": "warn",
                    "code": f"rail_spread_{rail}",
                    "message": f"Rail {rail} swung {rail_stat['min_mv']}–{rail_stat['max_mv']} mV ({rail_stat['spread_pct']:.1f}% spread)",
                }
            )
        pre_stat = pre_by_rail.get(rail)
        if status == "CRASH" and pre_stat and avg > 0:
            drop_pct = ((avg - pre_stat["min_mv"]) / avg) * 100.0
            if drop_pct >= 8.0:
                anomalies.append(
                    {
                        "severity": "critical",
                        "code": f"precrash_rail_drop_{rail}",
                        "message": f"Rail {rail} dipped {drop_pct:.1f}% ({pre_stat['min_mv']} mV vs {avg:.0f} mV avg) in final 120s",
                    }
                )

    # 4. Turbo cap / power jump in final 30s before crash
    last_30 = rows[-30:] if len(rows) > 30 else rows
    last_no_turbo = [r.get("no_turbo") for r in last_30 if r.get("no_turbo") in ("0", "1")]
    if last_no_turbo and "0" in last_no_turbo and status == "CRASH":
        anomalies.append(
            {
                "severity": "warn",
                "code": "turbo_boost_enabled",
                "message": "CPU Turbo Boost was active (no_turbo=0) before sudden shutdown",
            }
        )

    # 5. Synthesize verdict
    if status == "ACTIVE":
        summary = "Session currently active. Live telemetry healthy."
        category = "MONITORING"
    elif status == "CLEAN":
        summary = "Normal systemd poweroff/reboot recorded cleanly."
        category = "NORMAL_SHUTDOWN"
    elif status == "CRASH":
        if not rows:
            if matched_signals:
                category = "KERNEL_OR_HARDWARE_FAULT"
                summary = f"Unclean shutdown without CSV samples; journal flagged: {', '.join(matched_signals)}."
            else:
                category = "INSTANT_POWER_CUT"
                summary = "Unclean shutdown before telemetry logger captured samples (check PSU, F_PANEL/USB wiring, or VRM transient)."
        elif any(a["code"] == "gpu_fan_zero_rpm_hot" or a["code"] == "gpu_junction_overheat" for a in anomalies):
            category = "THERMAL_PROTECTION_TRIP"
            summary = "Sudden cutoff correlated with severe GPU thermal load / zero fan speed."
        elif any(a["code"].startswith("precrash_rail_drop_") for a in anomalies):
            category = "VOLTAGE_RAIL_INSTABILITY"
            summary = "Voltage rail sag detected in the final 120 seconds prior to power loss."
        elif matched_signals and any(s in ("MCE / Hardware Error", "Kernel Panic / Oops", "OOM Killer") for s in matched_signals):
            category = "KERNEL_OR_HARDWARE_FAULT"
            summary = f"Crash accompanied by {', '.join(matched_signals)} in systemd journal."
        else:
            last_row = rows[-1]
            tot_w = last_row.get("total_pkg_gpu_w")
            cpu_c = last_row.get("cpu_pkg_c")
            gpu_c = last_row.get("gpu_edge_c")
            category = "SILENT_POWER_LOSS"
            summary = (
                f"Silent instant power cut with stable sensors at T-0s "
                f"(Total CPU+GPU={tot_w if tot_w is not None else 'NA'}W, "
                f"CPU={cpu_c if cpu_c is not None else 'NA'}°C, "
                f"GPU={gpu_c if gpu_c is not None else 'NA'}°C). "
                "Typical signature of PSU OCP/UVP trip, VRM transient, or loose/shorted front-panel/ATX wiring."
            )
    else:
        category = "UNCLASSIFIED"
        summary = "Shutdown status could not be confirmed from journalctl."

    verdict = {
        "category": category,
        "summary": summary,
        "anomaly_count": len(anomalies),
        "matched_journal_signals": matched_signals,
    }
    return anomalies, verdict


def downsample_rows(rows: list[dict[str, Any]], max_points: int = 500) -> list[dict[str, Any]]:
    """Bucket-downsample telemetry rows while preserving peaks and final crash sample."""
    if len(rows) <= max_points or max_points <= 2:
        return rows
    step = len(rows) / float(max_points - 1)
    sampled: list[dict[str, Any]] = []
    for idx in range(max_points - 1):
        start = int(idx * step)
        end = min(len(rows), int((idx + 1) * step))
        if start >= end:
            continue
        bucket = rows[start:end]
        # Pick the sample with highest CPU+GPU power or temperature so transient spikes remain visible
        peak = max(
            bucket,
            key=lambda r: (
                (r.get("total_pkg_gpu_w") or 0.0),
                (r.get("cpu_pkg_c") or 0.0),
                (r.get("gpu_edge_c") or 0.0),
            ),
        )
        sampled.append(peak)
    if sampled and sampled[-1] is not rows[-1]:
        sampled.append(rows[-1])
    return sampled


def build_sessions_index(
    rows: list[dict[str, Any]],
    journal_boots: list[dict[str, Any]] | None = None,
    current_boot_id8: str | None = None,
    tail_reader: Callable[[str, int], list[str]] = read_journal_boot_tail,
    err_reader: Callable[[str, int], list[str]] = read_journal_boot_errors,
) -> list[dict[str, Any]]:
    """Build correlated boot sessions combining telemetry CSV and systemd journalctl."""
    if current_boot_id8 is None:
        current_boot_id8 = get_current_boot_id8()
    if journal_boots is None:
        journal_boots = list_journal_boots(limit=25)

    rows_by_boot: dict[str, list[dict[str, Any]]] = {}
    boot_order: list[str] = []
    for r in rows:
        bid = r.get("boot_id") or "NA"
        if bid not in rows_by_boot:
            rows_by_boot[bid] = []
            boot_order.append(bid)
        rows_by_boot[bid].append(r)

    journal_by_boot: dict[str, dict[str, Any]] = {}
    for jb in journal_boots:
        bid = jb["boot_id"]
        journal_by_boot[bid] = jb
        if bid not in rows_by_boot:
            boot_order.append(bid)

    sessions: list[dict[str, Any]] = []
    for bid in boot_order:
        b_rows = rows_by_boot.get(bid, [])
        jb = journal_by_boot.get(bid)
        full_boot_id = jb["full_boot_id"] if jb else None

        tail_lines = tail_reader(full_boot_id, 30) if full_boot_id else []
        err_lines = err_reader(full_boot_id, 20) if full_boot_id else []
        status, status_reason = _classify_boot_status(
            bid,
            current_boot_id8,
            full_boot_id,
            tail_lines,
            has_journal_entry=jb is not None,
        )

        rail_matrix = compute_rail_matrix(b_rows) if b_rows else []
        anomalies, verdict = detect_anomalies_and_verdict(
            status=status,
            rows=b_rows,
            rail_matrix=rail_matrix,
            journal_errors=err_lines,
            journal_tail=tail_lines,
        )

        start_ts = b_rows[0]["timestamp"] if b_rows else (jb["journal_start"] if jb else "")
        end_ts = b_rows[-1]["timestamp"] if b_rows else (jb["journal_end"] if jb else "")
        max_uptime = max(
            (r["uptime_s"] for r in b_rows if r.get("uptime_s") is not None),
            default=None,
        )

        cpu_w_vals = [r["cpu_pkg_w"] for r in b_rows if r.get("cpu_pkg_w") is not None]
        gpu_w_vals = [r["gpu_w"] for r in b_rows if r.get("gpu_w") is not None]
        tot_w_vals = [r["total_pkg_gpu_w"] for r in b_rows if r.get("total_pkg_gpu_w") is not None]
        cpu_c_vals = [r["cpu_pkg_c"] for r in b_rows if r.get("cpu_pkg_c") is not None]
        gpu_c_vals = [r["gpu_edge_c"] for r in b_rows if r.get("gpu_edge_c") is not None]
        gpu_j_vals = [r["gpu_junc_c"] for r in b_rows if r.get("gpu_junc_c") is not None]

        sessions.append(
            {
                "boot_id": bid,
                "full_boot_id": full_boot_id,
                "journal_index": jb["journal_index"] if jb else None,
                "status": status,
                "status_reason": status_reason,
                "start_ts": start_ts,
                "end_ts": end_ts,
                "duration_s": round(max_uptime, 1) if max_uptime is not None else None,
                "sample_count": len(b_rows),
                "stats": {
                    "cpu_pkg_w": _compute_series_stats(cpu_w_vals),
                    "gpu_w": _compute_series_stats(gpu_w_vals),
                    "total_w": _compute_series_stats(tot_w_vals),
                    "cpu_pkg_c": _compute_series_stats(cpu_c_vals),
                    "gpu_edge_c": _compute_series_stats(gpu_c_vals),
                    "gpu_junc_c": _compute_series_stats(gpu_j_vals),
                },
                "rail_matrix": rail_matrix,
                "anomalies": anomalies,
                "verdict": verdict,
                "journal_tail": tail_lines[-15:],
                "journal_errors": err_lines[-15:],
                "pre_crash_rows": b_rows[-120:] if b_rows else [],
            }
        )

    # Sort newest session first by journal_index (0 is active, -1 previous, etc.) or timestamp
    sessions.sort(
        key=lambda s: (
            s["journal_index"] if s["journal_index"] is not None else -9999,
            s["end_ts"],
        ),
        reverse=True,
    )
    return sessions


def render_markdown_report(session: dict[str, Any]) -> str:
    """Export a clean Markdown incident forensic report for a boot session."""
    lines = [
        f"# PulseGuard Crash Forensics Report — Boot `{session['boot_id']}`",
        "",
        f"- **Status**: `{session['status']}` ({session['status_reason']})",
        f"- **Window**: `{session['start_ts']}` -> `{session['end_ts']}`",
        f"- **Telemetry Samples**: `{session['sample_count']}`",
        f"- **Verdict (`{session['verdict']['category']}`)**: {session['verdict']['summary']}",
        "",
        "## Power & Thermal Summary",
        "",
        "| Metric | Min | Median | Max | Last |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    for label, key, unit in (
        ("CPU Package Power", "cpu_pkg_w", "W"),
        ("GPU Power", "gpu_w", "W"),
        ("Combined CPU+GPU Power", "total_w", "W"),
        ("CPU Package Temp", "cpu_pkg_c", "°C"),
        ("GPU Edge Temp", "gpu_edge_c", "°C"),
        ("GPU Junction Temp", "gpu_junc_c", "°C"),
    ):
        st = session["stats"].get(key)
        if st:
            lines.append(
                f"| {label} | {st['min']} {unit} | {st['median']} {unit} | {st['max']} {unit} | {st['last']} {unit} |"
            )

    if session["rail_matrix"]:
        lines.extend(
            [
                "",
                "## Motherboard Super I/O Voltage Rails",
                "",
                "| Rail | Min (mV) | Avg (mV) | Max (mV) | Last (mV) | Spread % |",
                "| :--- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for r in session["rail_matrix"]:
            lines.append(
                f"| `{r['rail']}` | {r['min_mv']} | {r['avg_mv']} | {r['max_mv']} | {r['last_mv']} | {r['spread_pct']}% |"
            )

    if session["anomalies"]:
        lines.extend(["", "## Detected Anomalies", ""])
        for a in session["anomalies"]:
            lines.append(f"- **[{a['severity'].upper()}]** `{a['code']}`: {a['message']}")

    if session["pre_crash_rows"]:
        lines.extend(
            [
                "",
                "## Final 10 Seconds Before Session End",
                "",
                "| Timestamp | CPU% | CPU W | CPU °C | GPU W | GPU °C | Mobo Rails |",
                "| :--- | ---: | ---: | ---: | ---: | ---: | :--- |",
            ]
        )
        for row in session["pre_crash_rows"][-10:]:
            lines.append(
                f"| `{row['timestamp']}` | {row.get('cpu_pct', 'NA')} | {row.get('cpu_pkg_w', 'NA')} | "
                f"{row.get('cpu_pkg_c', 'NA')} | {row.get('gpu_w', 'NA')} | {row.get('gpu_edge_c', 'NA')} | `{row.get('mobo_rails', 'NA')}` |"
            )

    if session["journal_tail"]:
        lines.extend(["", "## Final System Journal Tail", "", "```text", *session["journal_tail"], "```"])

    lines.append("")
    return "\n".join(lines)
