"""Unified Linux CLI entrypoint for PulseGuard."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .doctor import run_doctor
from .forensics import LogStore, build_sessions_index, render_markdown_report
from .logger import run_daemon
from .server import run_web_server


def _find_tui_binary() -> str | None:
    env_bin = os.environ.get("PULSEGUARD_TUI_BIN", "").strip()
    if env_bin and os.path.isfile(env_bin) and os.access(env_bin, os.X_OK):
        return env_bin
    in_path = shutil.which("pulseguard-tui")
    if in_path:
        return in_path
    repo_root = Path(__file__).resolve().parent.parent
    local_built = repo_root / "dist" / "pulseguard-tui"
    if local_built.is_file() and os.access(local_built, os.X_OK):
        return str(local_built)
    tui_local = repo_root / "tui" / "pulseguard-tui"
    if tui_local.is_file() and os.access(tui_local, os.X_OK):
        return str(tui_local)
    return None


def _cmd_tui(args: argparse.Namespace) -> int:
    binary = _find_tui_binary()
    if not binary:
        print(
            "pulseguard-tui binary not found. Build it with `make build-tui` or run `./install.sh`.",
            file=sys.stderr,
        )
        return 1
    cmd = [binary]
    if args.log_dir:
        cmd.extend(["--log-dir", args.log_dir])
    return subprocess.call(cmd)


def _cmd_web(args: argparse.Namespace) -> int:
    return run_web_server(
        host=args.host,
        port=args.port,
        log_dir=args.log_dir,
        open_browser=not args.no_open,
    )


def _cmd_daemon(args: argparse.Namespace) -> int:
    return run_daemon(
        log_dir=args.log_dir,
        interval_sec=args.interval,
        max_ticks=args.ticks,
    )


def _cmd_report(args: argparse.Namespace) -> int:
    store = LogStore(explicit_dir=args.log_dir)
    rows, _ = store.load_all_rows()
    sessions = build_sessions_index(rows=rows)
    if not sessions:
        print("No telemetry or systemd boot sessions found.", file=sys.stderr)
        return 1

    target = None
    if args.boot:
        target = next(
            (s for s in sessions if s["boot_id"] == args.boot or s.get("full_boot_id") == args.boot),
            None,
        )
    elif args.latest_crash:
        target = next((s for s in sessions if s["status"] == "CRASH"), None)
    else:
        target = sessions[0]

    if not target:
        print("Matching boot session not found.", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(target, indent=2, ensure_ascii=False))
    else:
        print(render_markdown_report(target))
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    diag = run_doctor(explicit_dir=args.log_dir)
    if args.json:
        print(json.dumps(diag, indent=2, ensure_ascii=False))
        return 0
    print(f"PulseGuard System Doctor — {diag['hostname']} ({diag['kernel']}, {diag['cpu_vendor']})")
    print("-" * 72)
    for chk in diag["checks"]:
        badge = {"ok": "[OK]  ", "warn": "[WARN]", "info": "[INFO]"}.get(chk["status"], "[--]  ")
        print(f"{badge} {chk['label']}: {chk['detail']}")
    print("-" * 72)
    print(f"Active log: {diag['active_log'] or 'none'}")
    return 0


def _cmd_guard(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parent.parent
    script = repo_root / "scripts" / "install_vrm_guard.sh"
    if not script.is_file():
        print(f"Guard installer script not found at {script}", file=sys.stderr)
        return 1
    cmd = ["bash", str(script)]
    if args.apply:
        cmd.append("--apply")
    return subprocess.call(cmd)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pulseguard",
        description="PulseGuard: Crash-safe Linux power telemetry logger, boot forensics, Web Cockpit, and Bubbletea TUI.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--log-dir", default=None, help="Override telemetry CSV directory")

    sub = parser.add_subparsers(dest="command", required=True)

    p_web = sub.add_parser("web", help="Launch local Web Telemetry & Crash Forensics Cockpit")
    p_web.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_web.add_argument("--port", type=int, default=7842, help="Bind port (default: 7842)")
    p_web.add_argument("--no-open", action="store_true", help="Do not launch browser window automatically")
    p_web.set_defaults(func=_cmd_web)

    p_tui = sub.add_parser("tui", help="Launch Go Bubbletea terminal telemetry & forensics UI")
    p_tui.set_defaults(func=_cmd_tui)

    p_daemon = sub.add_parser("daemon", help="Run 1-second crash-safe hardware telemetry logger")
    p_daemon.add_argument("--interval", type=float, default=1.0, help="Sampling interval in seconds")
    p_daemon.add_argument("--ticks", type=int, default=None, help="Stop after N samples (testing)")
    p_daemon.set_defaults(func=_cmd_daemon)

    p_rep = sub.add_parser("report", help="Print Markdown or JSON forensic report for a boot session")
    p_rep.add_argument("--boot", default=None, help="Target boot_id (8-char or 32-char)")
    p_rep.add_argument("--latest-crash", action="store_true", help="Inspect the most recent CRASH boot")
    p_rep.add_argument("--json", action="store_true", help="Emit JSON instead of Markdown")
    p_rep.set_defaults(func=_cmd_report)

    p_doc = sub.add_parser("doctor", help="Check telemetry daemon, RAPL, Super I/O, and journald health")
    p_doc.add_argument("--json", action="store_true", help="Emit JSON output")
    p_doc.set_defaults(func=_cmd_doctor)

    p_grd = sub.add_parser("guard", help="Preview or install optional Linux VRM/Turbo/RAPL boot guard")
    p_grd.add_argument("--apply", action="store_true", help="Apply systemd boot guard (uses sudo)")
    p_grd.set_defaults(func=_cmd_guard)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
