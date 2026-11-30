"""Universal Linux hardware sensor discovery and sysfs/procfs telemetry reader."""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any

SUPERIO_PREFIXES = (
    "it87",
    "it86",
    "nct6",
    "nct7",
    "w836",
    "f718",
    "lm7",
    "lm8",
    "asus-ec-sensors",
    "gigabyte_waterforce",
    "dell_smm",
)
CPU_TEMP_NAMES = ("coretemp", "k10temp", "zenpower", "cpu_thermal")
MHZ_RE = re.compile(r"(\d+)\s*Mhz", re.IGNORECASE)


def read_text(path: str) -> str | None:
    """Read and strip a sysfs/procfs text file without raising on permission/IO errors."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def read_float(path: str, scale: float = 1.0) -> float | None:
    """Read a numeric sysfs/procfs file and multiply by scale."""
    raw = read_text(path)
    if raw is None:
        return None
    try:
        return float(raw) * scale
    except ValueError:
        return None


def fmt(val: float | int | None, decimals: int = 2) -> str:
    """Format numeric value for CSV output or return 'NA'."""
    if val is None:
        return "NA"
    if isinstance(val, int) and decimals == 0:
        return str(val)
    return f"{val:.{decimals}f}"


@dataclass
class SensorInventory:
    """Discovered Linux sysfs/hwmon/DRM/powercap device handles."""

    sys_root: str = "/sys"
    proc_root: str = "/proc"
    amdgpu_hwmon: str | None = None
    amdgpu_drm: str | None = None
    intel_gpu_hwmon: str | None = None
    coretemp_hwmon: str | None = None
    acpitz_hwmon: str | None = None
    superio_hwmon: str | None = None
    nvme_hwmon: str | None = None
    has_nvidia_smi: bool = False
    cpu_vendor: str = "unknown"
    rapl_pkg_domain: str | None = None
    rapl_core_domain: str | None = None
    boost_path: str | None = None
    boost_inverted: bool = False  # True for intel_pstate/no_turbo (1 = disabled)
    detected_names: dict[str, str] = field(default_factory=dict)


def _detect_cpu_boost_control(sys_root: str) -> tuple[str | None, bool]:
    intel_no_turbo = os.path.join(sys_root, "devices/system/cpu/intel_pstate/no_turbo")
    if os.path.exists(intel_no_turbo):
        return intel_no_turbo, True
    amd_boost = os.path.join(sys_root, "devices/system/cpu/cpufreq/boost")
    if os.path.exists(amd_boost):
        return amd_boost, False
    return None, False


def _detect_rapl_domains(sys_root: str) -> tuple[str | None, str | None]:
    powercap_root = os.path.join(sys_root, "class/powercap")
    pkg_domain = None
    core_domain = None
    for candidate in sorted(glob.glob(os.path.join(powercap_root, "intel-rapl:*"))):
        base = os.path.basename(candidate)
        energy_file = os.path.join(candidate, "energy_uj")
        if not os.path.exists(energy_file):
            continue
        name = (read_text(os.path.join(candidate, "name")) or "").lower()
        if base.count(":") == 1 and ("package" in name or pkg_domain is None):
            pkg_domain = candidate
        elif base.count(":") == 2 and ("core" in name or core_domain is None):
            core_domain = candidate
    return pkg_domain, core_domain


def discover_sensors(
    sys_root: str = "/sys",
    proc_root: str = "/proc",
    check_nvidia: bool = True,
) -> SensorInventory:
    """Scan /sys/class/hwmon, /sys/class/drm, /sys/class/powercap, and nvidia-smi."""
    inv = SensorInventory(sys_root=sys_root, proc_root=proc_root)
    inv.boost_path, inv.boost_inverted = _detect_cpu_boost_control(sys_root)
    inv.rapl_pkg_domain, inv.rapl_core_domain = _detect_rapl_domains(sys_root)

    cpuinfo = read_text(os.path.join(proc_root, "cpuinfo")) or ""
    if "AuthenticAMD" in cpuinfo:
        inv.cpu_vendor = "amd"
    elif "GenuineIntel" in cpuinfo:
        inv.cpu_vendor = "intel"

    hwmon_glob = os.path.join(sys_root, "class/hwmon/hwmon*")
    for hwmon_path in sorted(glob.glob(hwmon_glob)):
        name = (read_text(os.path.join(hwmon_path, "name")) or "").lower()
        if not name:
            continue
        if name == "amdgpu" and inv.amdgpu_hwmon is None:
            inv.amdgpu_hwmon = hwmon_path
            inv.detected_names["gpu_hwmon"] = name
        elif name in ("i915", "xe") and inv.intel_gpu_hwmon is None:
            inv.intel_gpu_hwmon = hwmon_path
            inv.detected_names.setdefault("gpu_hwmon", name)
        elif name in CPU_TEMP_NAMES and inv.coretemp_hwmon is None:
            inv.coretemp_hwmon = hwmon_path
            inv.detected_names["cpu_hwmon"] = name
        elif name == "acpitz" and inv.acpitz_hwmon is None:
            inv.acpitz_hwmon = hwmon_path
            inv.detected_names["acpi_hwmon"] = name
        elif name == "nvme" and inv.nvme_hwmon is None:
            inv.nvme_hwmon = hwmon_path
            inv.detected_names["nvme_hwmon"] = name
        elif name.startswith(SUPERIO_PREFIXES) and inv.superio_hwmon is None:
            inv.superio_hwmon = hwmon_path
            inv.detected_names["superio_hwmon"] = name

    drm_glob = os.path.join(sys_root, "class/drm/card*/device")
    for dev_path in sorted(glob.glob(drm_glob)):
        uevent = read_text(os.path.join(dev_path, "uevent")) or ""
        if "DRIVER=amdgpu" in uevent:
            inv.amdgpu_drm = dev_path
            break

    if check_nvidia and inv.amdgpu_hwmon is None:
        inv.has_nvidia_smi = shutil.which("nvidia-smi") is not None
        if inv.has_nvidia_smi:
            inv.detected_names["gpu_hwmon"] = "nvidia-smi"

    return inv


def read_proc_stat_cpu(proc_root: str = "/proc") -> tuple[int, int] | None:
    """Return (idle_jiffies, total_jiffies) from /proc/stat."""
    raw = read_text(os.path.join(proc_root, "stat"))
    if not raw:
        return None
    first = raw.splitlines()[0].split()
    if len(first) < 8 or first[0] != "cpu":
        return None
    try:
        vals = [int(x) for x in first[1:]]
    except ValueError:
        return None
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    total = sum(vals)
    return idle, total


def read_mem_used_pct(proc_root: str = "/proc") -> float | None:
    """Return RAM utilization percentage from /proc/meminfo."""
    raw = read_text(os.path.join(proc_root, "meminfo"))
    if not raw:
        return None
    total_kb = None
    avail_kb = None
    for line in raw.splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2:
                total_kb = float(parts[1])
        elif line.startswith("MemAvailable:"):
            parts = line.split()
            if len(parts) >= 2:
                avail_kb = float(parts[1])
        if total_kb is not None and avail_kb is not None:
            break
    if total_kb and avail_kb is not None and total_kb > 0:
        return 100.0 * (total_kb - avail_kb) / total_kb
    return None


def read_cpu_freqs_mhz(sys_root: str = "/sys") -> tuple[float | None, float | None]:
    """Return (avg_mhz, max_mhz) across online CPU cores."""
    freqs: list[float] = []
    pattern = os.path.join(sys_root, "devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")
    for path in glob.glob(pattern):
        mhz = read_float(path, 0.001)
        if mhz is not None:
            freqs.append(mhz)
    if not freqs:
        return None, None
    return sum(freqs) / len(freqs), max(freqs)


def read_active_dpm_mhz(path: str) -> int | None:
    """Parse active '*' DPM clock level from amdgpu pp_dpm_sclk / pp_dpm_mclk."""
    raw = read_text(path)
    if not raw:
        return None
    for line in raw.splitlines():
        if "*" in line:
            match = MHZ_RE.search(line)
            if match:
                return int(match.group(1))
    return None


def read_cpu_temps(hwmon_dir: str | None) -> tuple[float | None, float | None, bool]:
    """Read CPU package and max core temperature across coretemp / k10temp / zenpower."""
    if not hwmon_dir or not os.path.isdir(hwmon_dir):
        return None, None, False
    pkg_c: float | None = None
    core_temps: list[float] = []
    all_temps: list[float] = []
    for temp_path in sorted(glob.glob(os.path.join(hwmon_dir, "temp*_input"))):
        base = temp_path[:-6]
        label = (read_text(base + "_label") or "").lower()
        val_c = read_float(temp_path, 0.001)
        if val_c is None:
            continue
        all_temps.append(val_c)
        if any(tag in label for tag in ("package", "tctl", "tdie")):
            pkg_c = val_c
        elif label.startswith(("core", "tccd")):
            core_temps.append(val_c)
    if pkg_c is None and all_temps:
        pkg_c = all_temps[0]
    max_core_c = max(core_temps) if core_temps else (max(all_temps) if all_temps else None)
    return pkg_c, max_core_c, bool(all_temps)


def read_superio_rails(hwmon_dir: str | None) -> tuple[str, dict[str, int], bool]:
    """Read motherboard Super I/O voltage rails (mV) into formatted string and dict."""
    if not hwmon_dir or not os.path.isdir(hwmon_dir):
        return "NA", {}, False
    items: list[str] = []
    rail_map: dict[str, int] = {}
    for in_path in sorted(glob.glob(os.path.join(hwmon_dir, "in*_input"))):
        val_mv = read_float(in_path, 1.0)
        if val_mv is None:
            continue
        stem = os.path.basename(in_path)[:-6]
        label = read_text(os.path.join(hwmon_dir, stem + "_label")) or stem
        label = label.replace(" ", "_").replace("|", "/").replace(",", "_")
        mv_int = int(round(val_mv))
        items.append(f"{label}={mv_int}")
        rail_map[label] = mv_int
    return ("|".join(items) if items else "NA"), rail_map, bool(items)


def _read_nvidia_smi() -> dict[str, float | int | None]:
    """Query basic GPU telemetry from nvidia-smi when AMDGPU is absent."""
    query = (
        "power.draw,power.limit,utilization.gpu,clocks.current.graphics,"
        "clocks.current.memory,temperature.gpu,fan.speed"
    )
    try:
        out = subprocess.check_output(
            ["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"],
            text=True,
            timeout=1.0,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return {}
    if not out:
        return {}
    parts = [p.strip() for p in out.splitlines()[0].split(",")]
    if len(parts) < 7:
        return {}

    def _num(idx: int) -> float | None:
        raw = parts[idx]
        if raw in ("", "[N/A]", "N/A"):
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    return {
        "gpu_w": _num(0),
        "gpu_cap_w": _num(1),
        "gpu_busy_pct": _num(2),
        "gpu_sclk_mhz": int(_num(3)) if _num(3) is not None else None,
        "gpu_mclk_mhz": int(_num(4)) if _num(4) is not None else None,
        "gpu_edge_c": _num(5),
        "gpu_fan_rpm": _num(6),
    }


class RaplReader:
    """Wraparound-safe energy counter reader for Linux powercap RAPL domains."""

    def __init__(self, domain_path: str | None) -> None:
        self.domain_path = domain_path
        self.energy_path = os.path.join(domain_path, "energy_uj") if domain_path else ""
        self.max_path = os.path.join(domain_path, "max_energy_range_uj") if domain_path else ""
        self.prev_energy: float | None = None
        self.prev_time: float | None = None

    def reconfigure(self, domain_path: str | None) -> None:
        if domain_path != self.domain_path:
            self.domain_path = domain_path
            self.energy_path = os.path.join(domain_path, "energy_uj") if domain_path else ""
            self.max_path = os.path.join(domain_path, "max_energy_range_uj") if domain_path else ""
            self.prev_energy = None
            self.prev_time = None

    def sample_watts(self, now: float) -> float | None:
        if not self.energy_path:
            return None
        energy = read_float(self.energy_path, 1.0)
        if energy is None:
            self.prev_energy = None
            self.prev_time = None
            return None
        watts: float | None = None
        if self.prev_energy is not None and self.prev_time is not None:
            dt = now - self.prev_time
            if dt > 0:
                delta: float | None = energy - self.prev_energy
                if delta is not None and delta < 0:
                    max_range = read_float(self.max_path, 1.0)
                    if max_range is not None and max_range > 0:
                        delta += max_range
                    else:
                        delta = None
                if delta is not None and delta >= 0:
                    watts = (delta / 1_000_000.0) / dt
        self.prev_energy = energy
        self.prev_time = now
        return watts


class TelemetrySampler:
    """Stateful sampler producing one normalized telemetry snapshot per tick."""

    def __init__(
        self,
        sys_root: str = "/sys",
        proc_root: str = "/proc",
        check_nvidia: bool = True,
    ) -> None:
        self.sys_root = sys_root
        self.proc_root = proc_root
        self.check_nvidia = check_nvidia
        self.sensors = discover_sensors(sys_root, proc_root, check_nvidia=check_nvidia)
        self.boot_id = (read_text(os.path.join(proc_root, "sys/kernel/random/boot_id")) or "NA")[:8]
        self.rapl_pkg = RaplReader(self.sensors.rapl_pkg_domain)
        self.rapl_core = RaplReader(self.sensors.rapl_core_domain)
        self.prev_cpu = read_proc_stat_cpu(proc_root)
        now0 = time.monotonic()
        self.rapl_pkg.sample_watts(now0)
        self.rapl_core.sample_watts(now0)
        self._tick = 0

    def sample(self, timestamp_iso: str) -> dict[str, Any]:
        """Collect one full telemetry frame."""
        self._tick += 1
        now = time.monotonic()

        uptime_raw = read_text(os.path.join(self.proc_root, "uptime"))
        uptime_s = None
        if uptime_raw:
            try:
                uptime_s = float(uptime_raw.split()[0])
            except ValueError:
                pass

        cur_cpu = read_proc_stat_cpu(self.proc_root)
        cpu_pct = None
        if self.prev_cpu is not None and cur_cpu is not None:
            d_idle = cur_cpu[0] - self.prev_cpu[0]
            d_total = cur_cpu[1] - self.prev_cpu[1]
            if d_total > 0:
                cpu_pct = 100.0 * (d_total - d_idle) / d_total
        self.prev_cpu = cur_cpu

        load_raw = read_text(os.path.join(self.proc_root, "loadavg"))
        load_1m = None
        if load_raw:
            try:
                load_1m = float(load_raw.split()[0])
            except ValueError:
                pass

        no_turbo = "NA"
        if self.sensors.boost_path:
            raw_boost = read_text(self.sensors.boost_path)
            if raw_boost is not None:
                if self.sensors.boost_inverted:
                    no_turbo = raw_boost
                else:
                    # Convert AMD boost (1 = boost enabled) into no_turbo convention (1 = capped)
                    no_turbo = "0" if raw_boost == "1" else "1"

        cpu_mhz_avg, cpu_mhz_max = read_cpu_freqs_mhz(self.sys_root)
        cpu_pkg_w = self.rapl_pkg.sample_watts(now)
        cpu_core_w = self.rapl_core.sample_watts(now)
        cpu_pkg_c, cpu_max_core_c, core_ok = read_cpu_temps(self.sensors.coretemp_hwmon)

        gpu_vdd_mv: float | None = None
        gpu_w: float | None = None
        gpu_cap_w: float | None = None
        gpu_busy_pct: float | None = None
        gpu_sclk_mhz: int | None = None
        gpu_mclk_mhz: int | None = None
        gpu_edge_c: float | None = None
        gpu_junc_c: float | None = None
        gpu_mem_c: float | None = None
        gpu_fan_rpm: float | None = None

        gpu_hw = self.sensors.amdgpu_hwmon
        gpu_ok = bool(gpu_hw and os.path.isdir(gpu_hw))
        if gpu_ok and gpu_hw:
            gpu_vdd_mv = read_float(os.path.join(gpu_hw, "in0_input"), 1.0)
            gpu_w = read_float(os.path.join(gpu_hw, "power1_average"), 1e-6)
            if gpu_w is None:
                gpu_w = read_float(os.path.join(gpu_hw, "power1_input"), 1e-6)
            gpu_cap_w = read_float(os.path.join(gpu_hw, "power1_cap"), 1e-6)
            gpu_edge_c = read_float(os.path.join(gpu_hw, "temp1_input"), 0.001)
            gpu_junc_c = read_float(os.path.join(gpu_hw, "temp2_input"), 0.001)
            gpu_mem_c = read_float(os.path.join(gpu_hw, "temp3_input"), 0.001)
            gpu_fan_rpm = read_float(os.path.join(gpu_hw, "fan1_input"), 1.0)
        elif self.sensors.has_nvidia_smi:
            nv = _read_nvidia_smi()
            gpu_w = nv.get("gpu_w")  # type: ignore[assignment]
            gpu_cap_w = nv.get("gpu_cap_w")  # type: ignore[assignment]
            gpu_busy_pct = nv.get("gpu_busy_pct")  # type: ignore[assignment]
            gpu_sclk_mhz = nv.get("gpu_sclk_mhz")  # type: ignore[assignment]
            gpu_mclk_mhz = nv.get("gpu_mclk_mhz")  # type: ignore[assignment]
            gpu_edge_c = nv.get("gpu_edge_c")  # type: ignore[assignment]
            gpu_fan_rpm = nv.get("gpu_fan_rpm")  # type: ignore[assignment]
            gpu_ok = bool(nv)
        elif self.sensors.intel_gpu_hwmon and os.path.isdir(self.sensors.intel_gpu_hwmon):
            gpu_edge_c = read_float(os.path.join(self.sensors.intel_gpu_hwmon, "temp1_input"), 0.001)
            gpu_w = read_float(os.path.join(self.sensors.intel_gpu_hwmon, "power1_input"), 1e-6)
            gpu_ok = True

        gpu_drm = self.sensors.amdgpu_drm
        drm_ok = bool(gpu_drm and os.path.isdir(gpu_drm))
        if drm_ok and gpu_drm:
            gpu_busy_pct = read_float(os.path.join(gpu_drm, "gpu_busy_percent"), 1.0)
            gpu_sclk_mhz = read_active_dpm_mhz(os.path.join(gpu_drm, "pp_dpm_sclk"))
            gpu_mclk_mhz = read_active_dpm_mhz(os.path.join(gpu_drm, "pp_dpm_mclk"))

        acpi_hw = self.sensors.acpitz_hwmon
        acpi_ok = bool(acpi_hw and os.path.isdir(acpi_hw))
        board_acpi_c = read_float(os.path.join(acpi_hw, "temp1_input"), 0.001) if acpi_ok and acpi_hw else None

        mobo_rails, mobo_rails_map, superio_ok = read_superio_rails(self.sensors.superio_hwmon)
        mem_used_pct = read_mem_used_pct(self.proc_root)
        nvme_c = (
            read_float(os.path.join(self.sensors.nvme_hwmon, "temp1_input"), 0.001)
            if self.sensors.nvme_hwmon and os.path.isdir(self.sensors.nvme_hwmon)
            else None
        )

        # Periodically rescan sensors if any expected module was loaded dynamically (e.g., it87)
        if (
            not (core_ok and gpu_ok and acpi_ok)
            or (self.sensors.superio_hwmon and not superio_ok)
            or (self.sensors.superio_hwmon is None and self._tick % 10 == 0)
        ):
            self.sensors = discover_sensors(self.sys_root, self.proc_root, check_nvidia=self.check_nvidia)
            self.rapl_pkg.reconfigure(self.sensors.rapl_pkg_domain)
            self.rapl_core.reconfigure(self.sensors.rapl_core_domain)

        return {
            "timestamp": timestamp_iso,
            "boot_id": self.boot_id,
            "uptime_s": uptime_s,
            "cpu_pct": cpu_pct,
            "load_1m": load_1m,
            "no_turbo": no_turbo,
            "cpu_mhz_avg": cpu_mhz_avg,
            "cpu_mhz_max": cpu_mhz_max,
            "cpu_pkg_w": cpu_pkg_w,
            "cpu_core_w": cpu_core_w,
            "cpu_pkg_c": cpu_pkg_c,
            "cpu_max_core_c": cpu_max_core_c,
            "gpu_vdd_mv": gpu_vdd_mv,
            "gpu_w": gpu_w,
            "gpu_cap_w": gpu_cap_w,
            "gpu_busy_pct": gpu_busy_pct,
            "gpu_sclk_mhz": gpu_sclk_mhz,
            "gpu_mclk_mhz": gpu_mclk_mhz,
            "gpu_edge_c": gpu_edge_c,
            "gpu_junc_c": gpu_junc_c,
            "gpu_mem_c": gpu_mem_c,
            "gpu_fan_rpm": gpu_fan_rpm,
            "board_acpi_c": board_acpi_c,
            "mobo_rails": mobo_rails,
            "mobo_rails_map": mobo_rails_map,
            "mem_used_pct": mem_used_pct,
            "nvme_c": nvme_c,
        }
