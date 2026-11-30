#!/usr/bin/env bash
set -euo pipefail

BIN_DIR="${HOME}/.local/bin"
USER_SYSTEMD_DIR="${HOME}/.config/systemd/user"

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user disable --now pulseguard-logger.service 2>/dev/null || true
fi

rm -f "${USER_SYSTEMD_DIR}/pulseguard-logger.service"
rm -f "${BIN_DIR}/pulseguard" "${BIN_DIR}/pulseguard-tui"

echo "Removed pulseguard binaries and user service unit."
echo "Telemetry CSV data under ~/.local/share/pulseguard (or ~/.local/share/power-monitor) was preserved."
