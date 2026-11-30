"""Integration tests for the PulseGuard local HTTP REST & static server."""

from __future__ import annotations

import csv
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from pulseguard.logger import BASE_HEADER
from pulseguard.server import create_server


class ServerApiTests(unittest.TestCase):
    def test_http_endpoints_and_exports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "power_log.csv"
            with open(log_path, "w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(BASE_HEADER)
                w.writerow(
                    [
                        "2026-11-30T08:00:00+07:00",
                        "deadbeef",
                        "50.0",
                        "14.0",
                        "1.20",
                        "1",
                        "2900",
                        "2900",
                        "12.34",
                        "10.50",
                        "42.0",
                        "40.0",
                        "718",
                        "15.00",
                        "100",
                        "20",
                        "700",
                        "541",
                        "50.0",
                        "53.0",
                        "51.0",
                        "0",
                        "27.8",
                        "in0=984|in2=2208|+5V=4464",
                    ]
                )

            server, _ = create_server(host="127.0.0.1", port=0, log_dir=tmp)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            try:
                base = f"http://127.0.0.1:{port}"

                with urlopen(f"{base}/") as resp:
                    html = resp.read().decode("utf-8")
                    self.assertEqual(resp.status, 200)
                    self.assertIn("PULSEGUARD", html)

                with urlopen(f"{base}/api/health") as resp:
                    self.assertTrue(json.loads(resp.read())["ok"])

                with urlopen(f"{base}/api/overview") as resp:
                    ov = json.loads(resp.read())
                    self.assertIn("hostname", ov)
                    self.assertIn("doctor", ov)
                    self.assertIn("live", ov)

                with urlopen(f"{base}/api/sessions") as resp:
                    sess_payload = json.loads(resp.read())
                    self.assertTrue(len(sess_payload["sessions"]) >= 1)

                with urlopen(f"{base}/api/session/deadbeef?window=precrash") as resp:
                    detail = json.loads(resp.read())
                    self.assertEqual(detail["boot_id"], "deadbeef")
                    self.assertEqual(len(detail["chart_rows"]), 1)

                with urlopen(f"{base}/api/session/deadbeef/export?format=md") as resp:
                    md = resp.read().decode("utf-8")
                    self.assertIn("PulseGuard Crash Forensics Report", md)

                with self.assertRaises(HTTPError) as ctx:
                    urlopen(f"{base}/api/session/nonexistent")
                self.assertEqual(ctx.exception.code, 404)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
