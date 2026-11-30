"""Unit tests for universal Linux sensor discovery and RAPL wraparound math."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from pulseguard.sensors import RaplReader, TelemetrySampler, discover_sensors


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class SensorDiscoveryTests(unittest.TestCase):
    def test_rapl_wraparound(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dom = Path(tmp) / "intel-rapl:0"
            _write(dom / "max_energy_range_uj", "1000000000\n")
            _write(dom / "energy_uj", "900000000\n")

            reader = RaplReader(str(dom))
            self.assertIsNone(reader.sample_watts(10.0))

            # Counter wraps past max_energy_range_uj by 200,000,000 uJ over 2.0s => 100.0 W
            _write(dom / "energy_uj", "100000000\n")
            watts = reader.sample_watts(12.0)
            self.assertIsNotNone(watts)
            self.assertAlmostEqual(watts, 100.0, places=3)

    def test_universal_mock_sysfs_and_procfs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "sys"
            proc_root = Path(tmp) / "proc"

            _write(proc_root / "cpuinfo", "vendor_id : GenuineIntel\n")
            _write(proc_root / "uptime", "1234.5 999.0\n")
            _write(proc_root / "loadavg", "1.42 1.10 0.90 1/200 999\n")
            _write(proc_root / "stat", "cpu  1000 0 200 8800 0 0 0 0 0 0\n")
            _write(proc_root / "meminfo", "MemTotal:       16000000 kB\nMemAvailable:    8000000 kB\n")
            _write(proc_root / "sys/kernel/random/boot_id", "abcdef12-3456-7890-abcd-ef1234567890\n")

            _write(sys_root / "devices/system/cpu/intel_pstate/no_turbo", "1\n")
            _write(sys_root / "devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "2900000\n")
            _write(sys_root / "devices/system/cpu/cpu1/cpufreq/scaling_cur_freq", "2900000\n")

            _write(sys_root / "class/powercap/intel-rapl:0/name", "package-0\n")
            _write(sys_root / "class/powercap/intel-rapl:0/energy_uj", "50000000\n")
            _write(sys_root / "class/powercap/intel-rapl:0:0/name", "core\n")
            _write(sys_root / "class/powercap/intel-rapl:0:0/energy_uj", "40000000\n")

            _write(sys_root / "class/hwmon/hwmon0/name", "coretemp\n")
            _write(sys_root / "class/hwmon/hwmon0/temp1_label", "Package id 0\n")
            _write(sys_root / "class/hwmon/hwmon0/temp1_input", "46000\n")
            _write(sys_root / "class/hwmon/hwmon0/temp2_label", "Core 0\n")
            _write(sys_root / "class/hwmon/hwmon0/temp2_input", "44000\n")

            _write(sys_root / "class/hwmon/hwmon1/name", "amdgpu\n")
            _write(sys_root / "class/hwmon/hwmon1/in0_input", "743\n")
            _write(sys_root / "class/hwmon/hwmon1/power1_average", "19000000\n")
            _write(sys_root / "class/hwmon/hwmon1/power1_cap", "100000000\n")
            _write(sys_root / "class/hwmon/hwmon1/temp1_input", "51000\n")
            _write(sys_root / "class/hwmon/hwmon1/temp2_input", "54000\n")
            _write(sys_root / "class/hwmon/hwmon1/temp3_input", "52000\n")
            _write(sys_root / "class/hwmon/hwmon1/fan1_input", "1200\n")

            _write(sys_root / "class/hwmon/hwmon2/name", "it8628\n")
            _write(sys_root / "class/hwmon/hwmon2/in0_input", "984\n")
            _write(sys_root / "class/hwmon/hwmon2/in2_input", "2220\n")
            _write(sys_root / "class/hwmon/hwmon2/in3_label", "+5V\n")
            _write(sys_root / "class/hwmon/hwmon2/in3_input", "4464\n")

            _write(sys_root / "class/hwmon/hwmon3/name", "acpitz\n")
            _write(sys_root / "class/hwmon/hwmon3/temp1_input", "27800\n")

            _write(sys_root / "class/hwmon/hwmon4/name", "nvme\n")
            _write(sys_root / "class/hwmon/hwmon4/temp1_input", "38000\n")

            _write(sys_root / "class/drm/card0/device/uevent", "DRIVER=amdgpu\n")
            _write(sys_root / "class/drm/card0/device/gpu_busy_percent", "42\n")
            _write(sys_root / "class/drm/card0/device/pp_dpm_sclk", "0: 500Mhz \n1: 1100Mhz *\n")
            _write(sys_root / "class/drm/card0/device/pp_dpm_mclk", "0: 96Mhz \n1: 875Mhz *\n")

            inv = discover_sensors(str(sys_root), str(proc_root), check_nvidia=False)
            self.assertEqual(inv.cpu_vendor, "intel")
            self.assertIsNotNone(inv.amdgpu_hwmon)
            self.assertIsNotNone(inv.superio_hwmon)

            sampler = TelemetrySampler(str(sys_root), str(proc_root), check_nvidia=False)
            # Advance energy & cpu stat for delta calculation
            _write(proc_root / "stat", "cpu  1500 0 250 9250 0 0 0 0 0 0\n")
            _write(sys_root / "class/powercap/intel-rapl:0/energy_uj", "65000000\n")
            frame = sampler.sample("2026-11-30T09:10:00+07:00")

            self.assertEqual(frame["boot_id"], "abcdef12")
            self.assertEqual(frame["no_turbo"], "1")
            self.assertAlmostEqual(frame["cpu_pct"], 55.0, places=1)
            self.assertAlmostEqual(frame["cpu_pkg_c"], 46.0, places=1)
            self.assertAlmostEqual(frame["gpu_w"], 19.0, places=1)
            self.assertEqual(frame["gpu_sclk_mhz"], 1100)
            self.assertEqual(frame["gpu_mclk_mhz"], 875)
            self.assertEqual(frame["mobo_rails_map"], {"in0": 984, "in2": 2220, "+5V": 4464})
            self.assertAlmostEqual(frame["mem_used_pct"], 50.0, places=1)
            self.assertAlmostEqual(frame["nvme_c"], 38.0, places=1)


if __name__ == "__main__":
    unittest.main()
