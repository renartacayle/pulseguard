# ⚡ PULSEGUARD

<div align="center">

```text
 ____  _   _ _     ____  _____ ____ _   _   _    ____  ____  
|  _ \| | | | |   / ___|| ____/ ___| | | | / \  |  _ \|  _ \ 
| |_) | | | | |   \___ \|  _|| |  _| | | |/ _ \ | |_) | | | |
|  __/| |_| | |___ ___) | |__| |_| | |_| / ___ \|  _ <| |_| |
|_|    \___/|_____|____/|_____\____|\___/_/   \_\_| \_\____/ 
```

**Crash-Safe Linux Hardware Telemetry Logger, Boot Crash Forensics Engine, Interactive Web Cockpit & Go Bubbletea TUI**

[![CI](https://github.com/renartacayle/pulseguard/actions/workflows/ci.yml/badge.svg)](https://github.com/renartacayle/pulseguard/actions/workflows/ci.yml)
![Platform](https://img.shields.io/badge/Platform-Linux-FCC624?style=flat-square&logo=linux&logoColor=black)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![Go](https://img.shields.io/badge/Go-1.23%2B-00ADD8?style=flat-square&logo=go&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg?style=flat-square)

</div>

---

## 🎯 Why PulseGuard Exists

When a Linux desktop suddenly powers off or reboots under load—without leaving a kernel panic on screen—diagnosing whether the root cause was **GPU overheating**, **PSU voltage rail sag**, **motherboard VRM transient spikes**, **CPU turbo draw**, or **chassis wiring shorts** requires **1-second crash-safe hardware telemetry flushed straight to disk (`os.fsync()`)** combined with **`systemd` journal forensics**.

PulseGuard packages that entire diagnostic & prevention workflow into one clean, zero-dependency Linux toolkit:

1. **Crash-Safe 1-Second Telemetry Daemon (`pulseguard daemon`)**: Samples CPU RAPL wattage, GPU power/clocks/junction thermals, fan RPM, Turbo Boost state, and motherboard Super I/O voltage rails (`it87`/`nct6775`/`f71882fg`) every second with `flush() + os.fsync()` so the final frames before an instant power cut survive on disk.
2. **Boot & Crash Forensics Engine (`pulseguard report`)**: Automatically correlates CSV telemetry sessions (`boot_id`) with `journalctl --list-boots` and `systemd-shutdown` markers to classify boots as `ACTIVE`, `CLEAN`, or `CRASH`, highlight pre-crash rail swings/thermal trips, and generate automated root-cause verdicts + exportable `.md` / `.json` reports.
3. **Zero-CDN Interactive Web Cockpit (`pulseguard web`)**: Self-contained local HTTP + SSE dashboard featuring a real-time 1 Hz Canvas oscilloscope, zoomable `T-180s` pre-crash blackbox charts, second-by-second final frame tables, Super I/O voltage rail matrices, and correlated `journalctl` logs.
4. **Native Go Bubbletea Terminal UI (`pulseguard tui`)**: Fast single-binary Linux TUI reading `/sys`, `/proc`, CSV logs, and `journalctl` over SSH or local terminals with live Unicode sparklines and 4 interactive views.
5. **Optional VRM / Boost / RAPL Boot Guard (`pulseguard guard`)**: Universal Linux systemd oneshot template to tame CPU boost spikes on aging VRMs and expose `intel-rapl` energy counters safely to user-space loggers.

---

## 🏗️ Architecture

```text
  Linux Kernel (/sys/class/hwmon, powercap RAPL, drm, /proc)
         │
         ├──► pulseguard daemon (Python, 1Hz + os.fsync) ──► power_log.csv (+ .1 rotation)
         │                                                          │
         ├──► systemd journald (journalctl --list-boots / -b) ──────┤
         │                                                          ▼
         ├──► pulseguard web  (Local HTTP + SSE + Canvas UI @ 127.0.0.1:7842)
         └──► pulseguard tui  (Go 1.23 + Bubbletea Native Terminal Cockpit)
```

---

## 🚀 Quick Install (Linux)

```bash
git clone https://github.com/renartacayle/pulseguard.git
cd pulseguard
./install.sh
```

Ensure `~/.local/bin` is in your `$PATH`, then run:

```bash
pulseguard web       # Launch interactive Web Cockpit (auto-opens app window)
pulseguard tui       # Launch native Go Bubbletea Terminal UI
pulseguard doctor    # Audit active logger, VRM guard, RAPL, Super I/O & journald
pulseguard report --latest-crash   # Print Markdown forensic report of latest crash
```

### Installer Flags

- `./install.sh --with-vrm-guard` — Also installs `/etc/systemd/system/pulseguard-vrm-guard.service` (optional CPU boost cap + `powersave` governor + RAPL readability).
- `./install.sh --no-service` — Install CLI + TUI without enabling the user background logger service.
- `./install.sh --no-tui` — Skip building the Go TUI binary.

> **Backward Compatibility**: If you previously ran `~/.local/share/power-monitor/power_log.csv` (`power-logger.service`), PulseGuard automatically detects and indexes all existing boot logs without duplicating writers.

---

## 🖥️ Views & Capabilities

### 1. Web Cockpit (`pulseguard web`)
- **`[01] LIVE OSCILLOSCOPE`**: 1 Hz Server-Sent Events stream (or direct `/sys` fallback if the daemon is stopped), toggleable multi-axis Canvas chart (CPU/GPU Watts & °C), crosshair inspection, live Super I/O rail bars, and latest crash jump link.
- **`[02] CRASH FORENSICS`**: Filterable boot session list (`CRASH` / `CLEAN` / `ACTIVE`), automated root-cause verdict (`SILENT_POWER_LOSS`, `THERMAL_PROTECTION_TRIP`, `VOLTAGE_RAIL_INSTABILITY`, `KERNEL_OR_HARDWARE_FAULT`), `T-180s` zoom window, final 30-second blackbox table, correlated `journalctl` errors/tail, and `.md` / `.json` incident export.
- **`[03] RAILS & DOCTOR`**: Full Super I/O rail stability matrix (`Min / Avg / Max / Last / Spread %`) and system guard readiness checklist.

### 2. Terminal UI (`pulseguard tui`)
Keyboard-driven Charmbracelet Bubbletea UI:
- `1`–`4` or `Tab` / `Shift+Tab` — Switch between **Live**, **Forensics**, **Rails**, and **Doctor** tabs
- `j` / `k` or `↑` / `↓` — Browse boot sessions
- `f` — Toggle Crash-only session filter
- `e` — Toggle `journalctl` errors-only vs shutdown tail
- `p` / `Space` — Pause/resume live stream
- `r` — Reload all CSV & journald sessions
- `q` — Quit

---

## 🔧 Supported Hardware & Sensors

| Subsystem | Supported Linux Interfaces |
| :--- | :--- |
| **CPU Power** | `intel-rapl` / `amd_energy` via `/sys/class/powercap/intel-rapl:*` |
| **CPU Thermals & Clocks** | `coretemp`, `k10temp`, `zenpower`, `cpu_thermal`, `cpufreq/scaling_cur_freq` |
| **GPU (AMD / NVIDIA / Intel)** | `amdgpu` (`hwmon` + `pp_dpm_sclk` / `pp_dpm_mclk` / `gpu_busy_percent`), `nvidia-smi` fallback, `i915` / `xe` |
| **Motherboard Rails (Super I/O)** | `it87`, `it86*`, `nct6*`, `nct7*`, `w836*`, `f718*`, `lm7*`, `lm8*`, `asus-ec-sensors` |
| **Storage & Board** | `nvme` hwmon temperature, `acpitz`, `/proc/meminfo`, `/proc/stat`, `/proc/loadavg` |

### Note on Motherboard Super I/O Chips
Some motherboards require loading a kernel sensor module discovered by `lm-sensors`:
```bash
sudo apt install lm-sensors && sudo sensors-detect
```
For example, boards using an **ITE IT8625E** controller (such as ECS H410H6-M7) expose rails when configured via `/etc/modprobe.d/it87.conf` with `options it87 force_id=0x8628 ignore_resource_conflict=1`. PulseGuard leaves `/etc/modprobe.d` untouched unless you configure it for your specific board.

---

## 🧪 Running Tests Locally

```bash
make test      # Runs Python unittest suite + Go vet & race tests
make build-tui # Compiles stripped Go binary to dist/pulseguard-tui
```

---

## 📄 License

MIT License — see [LICENSE](LICENSE).
