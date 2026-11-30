"""Unit tests for crash forensics, incremental CSV parsing, and reporting."""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from pulseguard.forensics import (
    LogStore,
    build_sessions_index,
    downsample_rows,
    render_markdown_report,
)
from pulseguard.logger import BASE_HEADER


def _write_csv(path: Path, rows: list[list[str]]) -> None:
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(BASE_HEADER)
        w.writerows(rows)


def _sample_row(
    ts: str,
    boot_id: str,
    cpu_w: str = "15.50",
    gpu_w: str = "19.00",
    cpu_c: str = "46.0",
    gpu_edge: str = "52.0",
    gpu_junc: str = "55.0",
    gpu_fan: str = "1000",
    rails: str = "in0=984|in2=2220|+5V=4464",
) -> list[str]:
    return [
        ts,
        boot_id,
        "120.5",
        "22.5",
        "1.50",
        "1",
        "2900",
        "2900",
        cpu_w,
        "13.80",
        cpu_c,
        "44.0",
        "743",
        gpu_w,
        "100",
        "35",
        "1000",
        "875",
        gpu_edge,
        gpu_junc,
        "52.0",
        gpu_fan,
        "27.8",
        rails,
    ]


class ForensicsTests(unittest.TestCase):
    def test_incremental_log_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "power_log.csv"
            _write_csv(
                log_path,
                [
                    _sample_row("2026-11-28T19:57:35+07:00", "0603b470"),
                    _sample_row("2026-11-28T19:57:36+07:00", "0603b470"),
                ],
            )
            store = LogStore(explicit_dir=tmp)
            rows1, files1 = store.load_all_rows()
            self.assertEqual(len(rows1), 2)
            self.assertEqual(len(files1), 1)

            with open(log_path, "a", encoding="utf-8", newline="") as fh:
                csv.writer(fh).writerow(_sample_row("2026-11-28T19:57:37+07:00", "0603b470"))

            rows2, _ = store.load_all_rows()
            self.assertEqual(len(rows2), 3)
            latest = store.read_latest_row()
            self.assertIsNotNone(latest)
            self.assertEqual(latest["timestamp"], "2026-11-28T19:57:37+07:00")

    def test_crash_classification_and_verdicts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "power_log.csv"
            _write_csv(
                log_path,
                [
                    _sample_row("2026-11-28T19:57:36+07:00", "0603b470"),
                    _sample_row("2026-11-28T19:57:37+07:00", "0603b470"),
                    _sample_row("2026-11-29T13:36:30+07:00", "e9144ef9"),
                    _sample_row("2026-11-29T13:36:31+07:00", "e9144ef9"),
                    _sample_row("2026-11-30T09:00:00+07:00", "d72caa25"),
                ],
            )
            rows, _ = LogStore(explicit_dir=tmp).load_all_rows()
            journal_boots = [
                {
                    "journal_index": -2,
                    "full_boot_id": "0603b4703280499598f72f3aba3ade32",
                    "boot_id": "0603b470",
                    "journal_start": "2026-11-28 09:02",
                    "journal_end": "2026-11-28 19:57",
                },
                {
                    "journal_index": -1,
                    "full_boot_id": "e9144ef9a3e84590a47c0f0adceb7a47",
                    "boot_id": "e9144ef9",
                    "journal_start": "2026-11-29 05:43",
                    "journal_end": "2026-11-29 13:36",
                },
                {
                    "journal_index": 0,
                    "full_boot_id": "d72caa25fb314864b24c618461af5fcd",
                    "boot_id": "d72caa25",
                    "journal_start": "2026-11-30 05:39",
                    "journal_end": "2026-11-30 09:00",
                },
            ]

            def fake_tail(full_id: str, _n: int) -> list[str]:
                if full_id.startswith("e9144ef9"):
                    return [
                        "systemd[1]: Reached target System Power Off.",
                        "systemd-shutdown[1]: Syncing filesystems and block devices.",
                    ]
                return ["audit[1]: AVC apparmor=\"DENIED\""]

            sessions = build_sessions_index(
                rows=rows,
                journal_boots=journal_boots,
                current_boot_id8="d72caa25",
                tail_reader=fake_tail,
                err_reader=lambda _id, _n: [],
            )
            by_id = {s["boot_id"]: s for s in sessions}
            self.assertEqual(by_id["d72caa25"]["status"], "ACTIVE")
            self.assertEqual(by_id["e9144ef9"]["status"], "CLEAN")
            self.assertEqual(by_id["0603b470"]["status"], "CRASH")
            self.assertEqual(by_id["0603b470"]["verdict"]["category"], "SILENT_POWER_LOSS")

            md = render_markdown_report(by_id["0603b470"])
            self.assertIn("Boot `0603b470`", md)
            self.assertIn("SILENT_POWER_LOSS", md)

    def test_downsample_preserves_last_sample(self) -> None:
        rows = [
            {"timestamp": f"T{i}", "total_pkg_gpu_w": float(i), "cpu_pkg_c": 40.0, "gpu_edge_c": 45.0}
            for i in range(1000)
        ]
        sampled = downsample_rows(rows, max_points=100)
        self.assertLessEqual(len(sampled), 100)
        self.assertEqual(sampled[-1]["timestamp"], "T999")


if __name__ == "__main__":
    unittest.main()
