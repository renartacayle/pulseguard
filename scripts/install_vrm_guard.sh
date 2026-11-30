#!/usr/bin/env bash
set -euo pipefail

APPLY=0
if [[ "${1:-}" == "--apply" ]]; then
  APPLY=1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
UNIT_SRC="${REPO_ROOT}/systemd/pulseguard-vrm-guard.service"
UNIT_DST="/etc/systemd/system/pulseguard-vrm-guard.service"

echo "=== PulseGuard Optional Linux VRM & RAPL Guard ==="
echo "Detected host : $(hostname)"
echo "Kernel        : $(uname -r)"

if [[ -e /sys/devices/system/cpu/intel_pstate/no_turbo ]]; then
  echo "Boost control : Intel pstate (/sys/devices/system/cpu/intel_pstate/no_turbo)"
elif [[ -e /sys/devices/system/cpu/cpufreq/boost ]]; then
  echo "Boost control : cpufreq boost (/sys/devices/system/cpu/cpufreq/boost)"
else
  echo "Boost control : Not exposed on this kernel/CPU"
fi

if ls /sys/class/powercap/intel-rapl:*/energy_uj >/dev/null 2>&1; then
  echo "RAPL energy   : Detected ($(ls -1 /sys/class/powercap/intel-rapl:*/energy_uj | tr '\n' ' '))"
else
  echo "RAPL energy   : Not loaded yet (will try modprobe intel_rapl_msr)"
fi

echo ""
echo "Note on Motherboard Super I/O Sensors:"
echo "  Run 'sudo sensors-detect' (from lm-sensors) to detect your board's chip (it87 / nct6775 / etc.)."
echo "  PulseGuard does NOT force board-specific modprobe overrides automatically."
echo ""

if [[ "${APPLY}" -ne 1 ]]; then
  echo "[DRY RUN] Would install ${UNIT_SRC} -> ${UNIT_DST} and run:"
  echo "  sudo systemctl daemon-reload"
  echo "  sudo systemctl enable --now pulseguard-vrm-guard.service"
  echo ""
  echo "Re-run with --apply to install and activate."
  exit 0
fi

sudo install -m 0644 "${UNIT_SRC}" "${UNIT_DST}"
sudo systemctl daemon-reload
sudo systemctl enable --now pulseguard-vrm-guard.service
sudo systemctl status --no-pager pulseguard-vrm-guard.service || true
