#!/usr/bin/env bash
set -euo pipefail

WITH_SERVICE=1
WITH_TUI=1
WITH_VRM_GUARD=0

for arg in "$@"; do
  case "$arg" in
    --no-service) WITH_SERVICE=0 ;;
    --no-tui) WITH_TUI=0 ;;
    --with-vrm-guard) WITH_VRM_GUARD=1 ;;
    -h|--help)
      echo "Usage: ./install.sh [--no-service] [--no-tui] [--with-vrm-guard]"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
USER_SYSTEMD_DIR="${HOME}/.config/systemd/user"
mkdir -p "${BIN_DIR}" "${USER_SYSTEMD_DIR}"

echo "[1/4] Installing PulseGuard Python CLI & Web Cockpit..."
cat > "${BIN_DIR}/pulseguard" <<EOF
#!/usr/bin/env bash
exec python3 -m pulseguard.cli "\$@"
EOF
chmod +x "${BIN_DIR}/pulseguard"
# Also install editable package if pip is available, else keep PYTHONPATH launcher
if python3 -m pip --version >/dev/null 2>&1; then
  python3 -m pip install --user --no-build-isolation --no-deps -e "${REPO_ROOT}" >/dev/null 2>&1 || true
fi
if ! python3 -c "import pulseguard" >/dev/null 2>&1; then
  cat > "${BIN_DIR}/pulseguard" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="${REPO_ROOT}\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m pulseguard.cli "\$@"
EOF
  chmod +x "${BIN_DIR}/pulseguard"
fi

echo "[2/4] Building Go Bubbletea TUI..."
if [[ "${WITH_TUI}" -eq 1 ]] && command -v go >/dev/null 2>&1; then
  (cd "${REPO_ROOT}/tui" && go build -ldflags "-s -w" -o "${BIN_DIR}/pulseguard-tui" .)
  echo "  Built ${BIN_DIR}/pulseguard-tui"
else
  echo "  Skipped Go TUI build (missing 'go' or --no-tui)."
fi

echo "[3/4] Checking user systemd logger service..."
if [[ "${WITH_SERVICE}" -eq 1 ]] && command -v systemctl >/dev/null 2>&1; then
  if systemctl --user is-active --quiet power-logger.service; then
    echo "  Legacy power-logger.service is already active; keeping it running to avoid duplicate CSV writes."
    echo "  (Stop it first if you want to switch to pulseguard-logger.service.)"
  else
    cp "${REPO_ROOT}/systemd/pulseguard-logger.service" "${USER_SYSTEMD_DIR}/pulseguard-logger.service"
    systemctl --user daemon-reload
    systemctl --user enable --now pulseguard-logger.service
    echo "  Enabled pulseguard-logger.service"
  fi
fi

echo "[4/4] Optional VRM / RAPL guard..."
if [[ "${WITH_VRM_GUARD}" -eq 1 ]]; then
  bash "${REPO_ROOT}/scripts/install_vrm_guard.sh" --apply
else
  echo "  Skipped (pass --with-vrm-guard or run 'pulseguard guard --apply' later if needed)."
fi

echo ""
echo "PulseGuard installed! Make sure ${BIN_DIR} is in your PATH."
echo "  pulseguard web     # Launch Web Cockpit (http://127.0.0.1:7842)"
echo "  pulseguard tui     # Launch Go Terminal UI"
echo "  pulseguard doctor  # Check system guards & sensors"
