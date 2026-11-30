"""Zero-dependency local HTTP + SSE server for the PulseGuard Web Cockpit."""

from __future__ import annotations

import json
import mimetypes
import os
import shutil
import subprocess
import threading
import time
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .doctor import run_doctor
from .forensics import (
    LogStore,
    build_sessions_index,
    downsample_rows,
    get_current_boot_id8,
    render_markdown_report,
)
from .paths import active_log_file
from .sensors import TelemetrySampler

WEB_ROOT = Path(__file__).resolve().parent / "web"


class PulseGuardServiceState:
    """Thread-safe shared state & TTL-cached forensics index for the HTTP server."""

    def __init__(self, log_dir: str | Path | None = None) -> None:
        self.log_dir = log_dir
        self.store = LogStore(explicit_dir=log_dir)
        self.sampler = TelemetrySampler(check_nvidia=True)
        self._lock = threading.Lock()
        self._sessions_cache: list[dict[str, Any]] = []
        self._rows_by_boot: dict[str, list[dict[str, Any]]] = {}
        self._log_files: list[str] = []
        self._last_index_ts = 0.0
        self._last_row_count = -1

    def get_sessions(self, force_refresh: bool = False) -> tuple[list[dict[str, Any]], list[str]]:
        now = time.monotonic()
        with self._lock:
            rows, log_files = self.store.load_all_rows()
            if (
                not force_refresh
                and self._sessions_cache
                and len(rows) == self._last_row_count
                and (now - self._last_index_ts) < 20.0
            ):
                return self._sessions_cache, self._log_files

            rows_by_boot: dict[str, list[dict[str, Any]]] = {}
            for r in rows:
                rows_by_boot.setdefault(r.get("boot_id") or "NA", []).append(r)

            sessions = build_sessions_index(rows=rows)
            self._sessions_cache = sessions
            self._rows_by_boot = rows_by_boot
            self._log_files = log_files
            self._last_row_count = len(rows)
            self._last_index_ts = now
            return self._sessions_cache, self._log_files

    def get_session_detail(
        self,
        boot_id: str,
        window: str = "full",
        max_points: int = 500,
    ) -> dict[str, Any] | None:
        sessions, _ = self.get_sessions()
        match = next(
            (
                s
                for s in sessions
                if s["boot_id"] == boot_id or s.get("full_boot_id") == boot_id
            ),
            None,
        )
        if not match:
            return None

        with self._lock:
            full_rows = list(self._rows_by_boot.get(match["boot_id"], []))

        if window == "precrash":
            chart_rows = full_rows[-180:]
        elif window == "recent":
            chart_rows = full_rows[-600:]
        else:
            chart_rows = downsample_rows(full_rows, max_points=max(60, min(max_points, 2000)))

        out = dict(match)
        out["chart_rows"] = chart_rows
        out["total_boot_rows"] = len(full_rows)
        return out

    def get_live_sample(self) -> dict[str, Any]:
        """Return latest CSV sample if fresh (<3s), else sample live hardware directly."""
        latest_csv = self.store.read_latest_row()
        if latest_csv and latest_csv.get("timestamp"):
            try:
                ts = datetime.fromisoformat(latest_csv["timestamp"])
                age = abs((datetime.now(ts.tzinfo) - ts).total_seconds())
                if age <= 3.5:
                    latest_csv["source"] = "daemon_csv"
                    return latest_csv
            except ValueError:
                pass

        ts_iso = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        frame = self.sampler.sample(ts_iso)
        cpw = frame.get("cpu_pkg_w")
        gpw = frame.get("gpu_w")
        frame["total_pkg_gpu_w"] = (
            round((cpw or 0.0) + (gpw or 0.0), 2)
            if (cpw is not None or gpw is not None)
            else None
        )
        frame["source"] = "direct_sysfs"
        return frame

    def get_overview(self) -> dict[str, Any]:
        sessions, log_files = self.get_sessions()
        doctor = run_doctor(explicit_dir=self.log_dir)
        live = self.get_live_sample()

        crash_count = sum(1 for s in sessions if s["status"] == "CRASH")
        clean_count = sum(1 for s in sessions if s["status"] == "CLEAN")
        total_samples = sum(s["sample_count"] for s in sessions)
        latest_crash = next((s for s in sessions if s["status"] == "CRASH"), None)

        return {
            "hostname": doctor["hostname"],
            "kernel": doctor["kernel"],
            "cpu_vendor": doctor["cpu_vendor"],
            "current_boot_id": get_current_boot_id8(),
            "total_sessions": len(sessions),
            "crash_count": crash_count,
            "clean_count": clean_count,
            "total_samples": total_samples,
            "log_files": log_files,
            "active_log": str(active_log_file(self.log_dir) or ""),
            "latest_crash_boot_id": latest_crash["boot_id"] if latest_crash else None,
            "latest_crash_ts": latest_crash["end_ts"] if latest_crash else None,
            "doctor": doctor,
            "live": live,
        }


def _strip_session_heavy_fields(session: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in session.items()
        if k not in ("pre_crash_rows",)
    }


def make_handler(state: PulseGuardServiceState) -> type[BaseHTTPRequestHandler]:
    """Create a request handler class bound to PulseGuardServiceState."""

    class PulseGuardHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep terminal output quiet unless explicitly debugging.
            if os.environ.get("PULSEGUARD_HTTP_LOG") == "1":
                super().log_message(format, *args)

        def _send_json(self, payload: Any, status: int = 200) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_text(
            self,
            text: str,
            content_type: str = "text/plain; charset=utf-8",
            status: int = 200,
            filename: str | None = None,
        ) -> None:
            body = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)

        def _serve_static(self, rel_path: str) -> None:
            safe_rel = rel_path.lstrip("/") or "index.html"
            target = (WEB_ROOT / safe_rel).resolve()
            if not str(target).startswith(str(WEB_ROOT.resolve())) or not target.is_file():
                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
                return
            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(data)

        def _serve_sse(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                while True:
                    payload = state.get_live_sample()
                    msg = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
                    self.wfile.write(msg)
                    self.wfile.flush()
                    time.sleep(1.0)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path in ("/", "/index.html", "/styles.css", "/app.js"):
                self._serve_static("index.html" if path == "/" else path)
                return

            if path == "/api/health":
                self._send_json({"ok": True})
                return

            if path == "/api/overview":
                self._send_json(state.get_overview())
                return

            if path == "/api/doctor":
                self._send_json(run_doctor(explicit_dir=state.log_dir))
                return

            if path == "/api/live":
                self._send_json(state.get_live_sample())
                return

            if path == "/api/stream":
                self._serve_sse()
                return

            if path == "/api/sessions":
                refresh = qs.get("refresh", ["0"])[0] == "1"
                sessions, log_files = state.get_sessions(force_refresh=refresh)
                self._send_json(
                    {
                        "sessions": [_strip_session_heavy_fields(s) for s in sessions],
                        "log_files": log_files,
                    }
                )
                return

            if path.startswith("/api/session/"):
                parts = [p for p in path.split("/") if p]
                if len(parts) == 3:
                    boot_id = parts[2]
                    window = qs.get("window", ["full"])[0]
                    try:
                        max_pts = int(qs.get("max_points", ["500"])[0])
                    except ValueError:
                        max_pts = 500
                    detail = state.get_session_detail(boot_id, window=window, max_points=max_pts)
                    if not detail:
                        self._send_json({"error": f"Boot session '{boot_id}' not found"}, status=404)
                        return
                    self._send_json(detail)
                    return

                if len(parts) == 4 and parts[3] == "export":
                    boot_id = parts[2]
                    fmt_type = qs.get("format", ["md"])[0].lower()
                    detail = state.get_session_detail(boot_id, window="precrash")
                    if not detail:
                        self._send_json({"error": f"Boot session '{boot_id}' not found"}, status=404)
                        return
                    if fmt_type == "json":
                        self._send_text(
                            json.dumps(detail, indent=2, ensure_ascii=False),
                            content_type="application/json; charset=utf-8",
                            filename=f"pulseguard-{detail['boot_id']}.json",
                        )
                    else:
                        self._send_text(
                            render_markdown_report(detail),
                            content_type="text/markdown; charset=utf-8",
                            filename=f"pulseguard-{detail['boot_id']}.md",
                        )
                    return

            self._send_json({"error": "Endpoint not found"}, status=HTTPStatus.NOT_FOUND)

    return PulseGuardHandler


def launch_browser_app(url: str) -> None:
    """Open URL in Chromium/Chrome app window if available, else default browser."""
    for browser in ("google-chrome", "chromium", "chromium-browser", "brave-browser"):
        exe = shutil.which(browser)
        if exe:
            try:
                subprocess.Popen(
                    [exe, f"--app={url}"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return
            except OSError:
                pass
    webbrowser.open(url)


def create_server(
    host: str = "127.0.0.1",
    port: int = 7842,
    log_dir: str | Path | None = None,
) -> tuple[ThreadingHTTPServer, PulseGuardServiceState]:
    """Instantiate the ThreadingHTTPServer without entering serve_forever()."""
    state = PulseGuardServiceState(log_dir=log_dir)
    server = ThreadingHTTPServer((host, port), make_handler(state))
    server.daemon_threads = True
    return server, state


def run_web_server(
    host: str = "127.0.0.1",
    port: int = 7842,
    log_dir: str | Path | None = None,
    open_browser: bool = True,
) -> int:
    """Start the local PulseGuard Web UI server."""
    server, _ = create_server(host=host, port=port, log_dir=log_dir)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"
    print(f"PulseGuard Web Cockpit listening on {url}")
    if open_browser:
        threading.Timer(0.4, launch_browser_app, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down PulseGuard Web Cockpit.")
    finally:
        server.server_close()
    return 0
