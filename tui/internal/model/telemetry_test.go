package model

import (
	"os"
	"path/filepath"
	"testing"
)

func TestParseMoboRailsAndCSV(t *testing.T) {
	dir := t.TempDir()
	csvPath := filepath.Join(dir, "power_log.csv")
	content := "timestamp,boot_id,uptime_s,cpu_pct,load_1m,no_turbo,cpu_mhz_avg,cpu_mhz_max,cpu_pkg_w,cpu_core_w,cpu_pkg_c,cpu_max_core_c,gpu_vdd_mv,gpu_w,gpu_cap_w,gpu_busy_pct,gpu_sclk_mhz,gpu_mclk_mhz,gpu_edge_c,gpu_junc_c,gpu_mem_c,gpu_fan_rpm,board_acpi_c,mobo_rails\n" +
		"2026-11-28T19:57:36+07:00,0603b470,39500.1,25.4,2.10,1,2900,2901,15.50,14.00,45.0,43.0,743,19.00,100,40,1000,875,52.0,55.0,54.0,0,27.8,in0=984|in2=2220|+5V=4464\n" +
		"2026-11-28T19:57:37+07:00,0603b470,39501.1,28.0,2.10,1,2900,2901,NA,NA,46.0,44.0,743,21.00,100,45,1050,875,53.0,56.0,54.0,0,27.8,in0=960|in2=2100|+5V=4440\n"
	if err := os.WriteFile(csvPath, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}

	samples, err := ParseCSVFiles([]string{csvPath})
	if err != nil {
		t.Fatalf("ParseCSVFiles failed: %v", err)
	}
	if len(samples) != 2 {
		t.Fatalf("expected 2 samples, got %d", len(samples))
	}
	if samples[1].CPUPkgW != nil {
		t.Fatalf("expected nil for NA cpu_pkg_w, got %v", *samples[1].CPUPkgW)
	}
	if samples[0].Rails["in0"] != 984 || samples[0].Rails["+5V"] != 4464 {
		t.Fatalf("unexpected rails map: %+v", samples[0].Rails)
	}

	matrix := ComputeRailMatrix(samples)
	if len(matrix) != 3 {
		t.Fatalf("expected 3 rails in matrix, got %d", len(matrix))
	}
}

func TestClassifyBoot(t *testing.T) {
	status, _ := ClassifyBoot("d72caa25", "d72caa25", "d72caa25aaaaaaaaaaaaaaaaaaaaaaaa", nil)
	if status != "ACTIVE" {
		t.Fatalf("expected ACTIVE, got %s", status)
	}

	cleanStatus, _ := ClassifyBoot("2903d28f", "d72caa25", "2903d28faaaaaaaaaaaaaaaaaaaaaaaa", []string{
		"systemd[1]: Reached target System Power Off.",
		"systemd-shutdown[1]: Syncing filesystems and block devices.",
	})
	if cleanStatus != "CLEAN" {
		t.Fatalf("expected CLEAN, got %s", cleanStatus)
	}

	crashStatus, _ := ClassifyBoot("0603b470", "d72caa25", "0603b470aaaaaaaaaaaaaaaaaaaaaaaa", []string{
		"audit[123]: AVC apparmor=\"DENIED\"",
	})
	if crashStatus != "CRASH" {
		t.Fatalf("expected CRASH, got %s", crashStatus)
	}
}
