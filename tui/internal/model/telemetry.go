package model

import (
	"bufio"
	"bytes"
	"encoding/csv"
	"fmt"
	"io"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// Sample represents a single 1-second hardware telemetry frame.
type Sample struct {
	Timestamp   string
	BootID      string
	UptimeS     *float64
	CPUPct      *float64
	Load1M      *float64
	NoTurbo     string
	CPUMHzAvg   *float64
	CPUMHzMax   *float64
	CPUPkgW     *float64
	CPUCoreW    *float64
	CPUPkgC     *float64
	CPUMaxCoreC *float64
	GPUVddMV    *float64
	GPUW        *float64
	GPUCapW     *float64
	GPUBusyPct  *float64
	GPUSClkMHz  *float64
	GPUMClkMHz  *float64
	GPUEdgeC    *float64
	GPUJuncC    *float64
	GPUMemC     *float64
	GPUFanRPM   *float64
	BoardACPIC  *float64
	MoboRails   string
	Rails       map[string]int
	Source      string
}

// TotalPowerW returns combined CPU Package + GPU power if at least one is present.
func (s Sample) TotalPowerW() *float64 {
	if s.CPUPkgW == nil && s.GPUW == nil {
		return nil
	}
	var sum float64
	if s.CPUPkgW != nil {
		sum += *s.CPUPkgW
	}
	if s.GPUW != nil {
		sum += *s.GPUW
	}
	return &sum
}

// MetricSummary holds min/avg/max/last statistics.
type MetricSummary struct {
	Min  float64
	Avg  float64
	Max  float64
	Last float64
}

// RailStat aggregates a Super I/O voltage rail across a boot session.
type RailStat struct {
	Name      string
	MinMV     int
	AvgMV     float64
	MaxMV     int
	LastMV    int
	SpreadPct float64
	Samples   int
}

// JournalBoot describes one boot record returned by journalctl --list-boots.
type JournalBoot struct {
	Index      int
	FullBootID string
	BootID     string
	Start      string
	End        string
}

// BootSession correlates CSV telemetry rows with systemd journal boot status.
type BootSession struct {
	BootID       string
	FullBootID   string
	JournalIndex *int
	Status       string // ACTIVE, CRASH, CLEAN, UNKNOWN
	StatusReason string
	Verdict      string
	StartTS      string
	EndTS        string
	DurationS    *float64
	SampleCount  int
	CPUPower     *MetricSummary
	GPUPower     *MetricSummary
	TotalPower   *MetricSummary
	CPUTemp      *MetricSummary
	GPUTemp      *MetricSummary
	GPUJuncTemp  *MetricSummary
	RailMatrix   []RailStat
	PreCrashRows []Sample
	JournalTail  []string
	JournalErrs  []string
}

// DoctorCheck summarizes one Linux host guard or sensor probe.
type DoctorCheck struct {
	Label  string
	Status string // OK, WARN, INFO
	Detail string
}

var (
	journalBootRe = regexp.MustCompile(`^\s*(-?\d+)\s+([0-9a-f]{32})\s+(.+?)\s*[—-]\s*(.+?)\s*$`)
	mhzRe         = regexp.MustCompile(`(\d+)\s*Mhz`)
)

func parseOptFloat(raw string) *float64 {
	raw = strings.TrimSpace(raw)
	if raw == "" || raw == "NA" {
		return nil
	}
	v, err := strconv.ParseFloat(raw, 64)
	if err != nil || math.IsNaN(v) || math.IsInf(v, 0) {
		return nil
	}
	return &v
}

// ParseMoboRails decodes pipe-delimited mV readings such as "in0=984|in2=2220|+5V=4464".
func ParseMoboRails(raw string) map[string]int {
	out := make(map[string]int)
	raw = strings.TrimSpace(raw)
	if raw == "" || raw == "NA" {
		return out
	}
	for _, part := range strings.Split(raw, "|") {
		kv := strings.SplitN(part, "=", 2)
		if len(kv) != 2 {
			continue
		}
		f, err := strconv.ParseFloat(strings.TrimSpace(kv[1]), 64)
		if err != nil {
			continue
		}
		out[strings.TrimSpace(kv[0])] = int(math.Round(f))
	}
	return out
}

// DiscoverLogFiles returns existing CSV log paths ordered chronologically (oldest first).
func DiscoverLogFiles(explicitDir string) []string {
	var dirs []string
	if strings.TrimSpace(explicitDir) != "" {
		dirs = append(dirs, explicitDir)
	} else if envDir := strings.TrimSpace(os.Getenv("PULSEGUARD_DATA_DIR")); envDir != "" {
		dirs = append(dirs, envDir)
	} else {
		xdg := strings.TrimSpace(os.Getenv("XDG_DATA_HOME"))
		if xdg == "" {
			if home, err := os.UserHomeDir(); err == nil {
				xdg = filepath.Join(home, ".local", "share")
			}
		}
		if xdg != "" {
			dirs = append(dirs, filepath.Join(xdg, "power-monitor"), filepath.Join(xdg, "pulseguard"))
		}
	}

	var files []string
	seen := make(map[string]bool)
	for _, d := range dirs {
		for _, name := range []string{"power_log.csv.1", "power_log.csv"} {
			p := filepath.Join(d, name)
			info, err := os.Stat(p)
			if err != nil || info.IsDir() || info.Size() == 0 {
				continue
			}
			abs, err := filepath.Abs(p)
			if err != nil {
				abs = p
			}
			if !seen[abs] {
				seen[abs] = true
				files = append(files, p)
			}
		}
	}
	return files
}

func rowFromRecord(idx map[string]int, rec []string) Sample {
	get := func(col string) string {
		i, ok := idx[col]
		if !ok || i >= len(rec) {
			return "NA"
		}
		return rec[i]
	}
	bootID := get("boot_id")
	if len(bootID) > 8 {
		bootID = bootID[:8]
	}
	railsRaw := get("mobo_rails")
	return Sample{
		Timestamp:   get("timestamp"),
		BootID:      bootID,
		UptimeS:     parseOptFloat(get("uptime_s")),
		CPUPct:      parseOptFloat(get("cpu_pct")),
		Load1M:      parseOptFloat(get("load_1m")),
		NoTurbo:     get("no_turbo"),
		CPUMHzAvg:   parseOptFloat(get("cpu_mhz_avg")),
		CPUMHzMax:   parseOptFloat(get("cpu_mhz_max")),
		CPUPkgW:     parseOptFloat(get("cpu_pkg_w")),
		CPUCoreW:    parseOptFloat(get("cpu_core_w")),
		CPUPkgC:     parseOptFloat(get("cpu_pkg_c")),
		CPUMaxCoreC: parseOptFloat(get("cpu_max_core_c")),
		GPUVddMV:    parseOptFloat(get("gpu_vdd_mv")),
		GPUW:        parseOptFloat(get("gpu_w")),
		GPUCapW:     parseOptFloat(get("gpu_cap_w")),
		GPUBusyPct:  parseOptFloat(get("gpu_busy_pct")),
		GPUSClkMHz:  parseOptFloat(get("gpu_sclk_mhz")),
		GPUMClkMHz:  parseOptFloat(get("gpu_mclk_mhz")),
		GPUEdgeC:    parseOptFloat(get("gpu_edge_c")),
		GPUJuncC:    parseOptFloat(get("gpu_junc_c")),
		GPUMemC:     parseOptFloat(get("gpu_mem_c")),
		GPUFanRPM:   parseOptFloat(get("gpu_fan_rpm")),
		BoardACPIC:  parseOptFloat(get("board_acpi_c")),
		MoboRails:   railsRaw,
		Rails:       ParseMoboRails(railsRaw),
		Source:      "csv",
	}
}

// ParseCSVFiles loads and deduplicates telemetry samples across rotated/active CSV files.
func ParseCSVFiles(paths []string) ([]Sample, error) {
	var all []Sample
	seen := make(map[string]bool)

	for _, p := range paths {
		f, err := os.Open(p)
		if err != nil {
			continue
		}
		r := csv.NewReader(bufio.NewReaderSize(f, 64*1024))
		r.FieldsPerRecord = -1
		header, err := r.Read()
		if err != nil {
			_ = f.Close()
			continue
		}
		colIdx := make(map[string]int, len(header))
		for i, name := range header {
			colIdx[strings.TrimSpace(name)] = i
		}
		for {
			rec, err := r.Read()
			if err == io.EOF {
				break
			}
			if err != nil || len(rec) < 2 {
				continue
			}
			s := rowFromRecord(colIdx, rec)
			key := s.Timestamp + "|" + s.BootID
			if seen[key] {
				continue
			}
			seen[key] = true
			all = append(all, s)
		}
		_ = f.Close()
	}
	return all, nil
}

// ReadLatestCSVSample reads only the tail of the newest CSV log file for low-overhead 1s polling.
func ReadLatestCSVSample(path string) (*Sample, bool) {
	f, err := os.Open(path)
	if err != nil {
		return nil, false
	}
	defer f.Close()

	br := bufio.NewReader(f)
	headerLine, err := br.ReadString('\n')
	if err != nil {
		return nil, false
	}
	hr := csv.NewReader(strings.NewReader(headerLine))
	header, err := hr.Read()
	if err != nil || len(header) == 0 {
		return nil, false
	}
	colIdx := make(map[string]int, len(header))
	for i, name := range header {
		colIdx[strings.TrimSpace(name)] = i
	}

	st, err := f.Stat()
	if err != nil {
		return nil, false
	}
	seekPos := int64(0)
	if st.Size() > 8192 {
		seekPos = st.Size() - 8192
	}
	if _, err := f.Seek(seekPos, io.SeekStart); err != nil {
		return nil, false
	}
	buf, err := io.ReadAll(f)
	if err != nil {
		return nil, false
	}
	lines := bytes.Split(buf, []byte("\n"))
	for i := len(lines) - 1; i >= 0; i-- {
		line := strings.TrimSpace(string(lines[i]))
		if line == "" || strings.HasPrefix(line, "timestamp,") {
			continue
		}
		rec, err := csv.NewReader(strings.NewReader(line)).Read()
		if err != nil || len(rec) < 2 {
			continue
		}
		s := rowFromRecord(colIdx, rec)
		return &s, true
	}
	return nil, false
}

// CurrentBootID8 reads the host kernel's active 8-char boot ID.
func CurrentBootID8() string {
	b, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil {
		return ""
	}
	s := strings.TrimSpace(string(b))
	if len(s) >= 8 {
		return s[:8]
	}
	return s
}

// ListJournalBoots invokes journalctl --list-boots to enumerate recent OS boot records.
func ListJournalBoots(limit int) []JournalBoot {
	cmd := exec.Command("journalctl", "--list-boots", "--no-pager")
	out, err := cmd.Output()
	if err != nil {
		return nil
	}
	var boots []JournalBoot
	for _, line := range strings.Split(string(out), "\n") {
		m := journalBootRe.FindStringSubmatch(line)
		if m == nil {
			continue
		}
		idx, err := strconv.Atoi(m[1])
		if err != nil {
			continue
		}
		boots = append(boots, JournalBoot{
			Index:      idx,
			FullBootID: m[2],
			BootID:     m[2][:8],
			Start:      strings.TrimSpace(m[3]),
			End:        strings.TrimSpace(m[4]),
		})
	}
	if limit > 0 && len(boots) > limit {
		boots = boots[len(boots)-limit:]
	}
	return boots
}

func readJournalLines(args ...string) []string {
	out, err := exec.Command("journalctl", args...).Output()
	if err != nil {
		return nil
	}
	var lines []string
	for _, line := range strings.Split(string(out), "\n") {
		t := strings.TrimSpace(line)
		if t == "" || strings.HasPrefix(t, "-- ") {
			continue
		}
		lines = append(lines, line)
	}
	return lines
}

// ClassifyBoot determines ACTIVE / CLEAN / CRASH / UNKNOWN from boot ID and journal tail.
func ClassifyBoot(bootID8, currentBootID8, fullBootID string, tail []string) (string, string) {
	if bootID8 != "" && currentBootID8 != "" && bootID8 == currentBootID8 {
		return "ACTIVE", "Boot currently running"
	}
	joined := strings.ToLower(strings.Join(tail, "\n"))
	cleanMarkers := []string{
		"systemd-shutdown",
		"systemd-poweroff.service",
		"systemd-reboot.service",
		"reached target system power off",
		"reached target system reboot",
		"shutting down.",
		"powering off.",
		"journal stopped",
	}
	for _, m := range cleanMarkers {
		if strings.Contains(joined, m) {
			return "CLEAN", "Verified systemd-shutdown / poweroff sequence in journal"
		}
	}
	if fullBootID != "" && len(tail) > 0 {
		return "CRASH", "Boot terminated abruptly without systemd-shutdown / Journal stopped marker"
	}
	return "UNKNOWN", "Journal tail unavailable for this boot"
}

func summarizeValues(vals []float64) *MetricSummary {
	if len(vals) == 0 {
		return nil
	}
	mn, mx, sum := vals[0], vals[0], 0.0
	for _, v := range vals {
		if v < mn {
			mn = v
		}
		if v > mx {
			mx = v
		}
		sum += v
	}
	return &MetricSummary{
		Min:  mn,
		Avg:  sum / float64(len(vals)),
		Max:  mx,
		Last: vals[len(vals)-1],
	}
}

// ComputeRailMatrix aggregates min/avg/max/last/spread% per Super I/O voltage rail.
func ComputeRailMatrix(rows []Sample) []RailStat {
	order := []string{}
	buckets := make(map[string][]int)
	for _, r := range rows {
		for k, v := range r.Rails {
			if _, ok := buckets[k]; !ok {
				order = append(order, k)
			}
			buckets[k] = append(buckets[k], v)
		}
	}
	out := make([]RailStat, 0, len(order))
	for _, name := range order {
		vals := buckets[name]
		mn, mx, sum := vals[0], vals[0], 0
		for _, v := range vals {
			if v < mn {
				mn = v
			}
			if v > mx {
				mx = v
			}
			sum += v
		}
		avg := float64(sum) / float64(len(vals))
		spread := 0.0
		if avg > 0 {
			spread = float64(mx-mn) / avg * 100.0
		}
		out = append(out, RailStat{
			Name:      name,
			MinMV:     mn,
			AvgMV:     avg,
			MaxMV:     mx,
			LastMV:    vals[len(vals)-1],
			SpreadPct: spread,
			Samples:   len(vals),
		})
	}
	return out
}

func synthesizeVerdict(status string, rows []Sample, rails []RailStat, errs []string) string {
	switch status {
	case "ACTIVE":
		return "Session currently active. Live 1-second hardware telemetry healthy."
	case "CLEAN":
		return "Normal systemd shutdown/reboot completed cleanly."
	case "CRASH":
		if len(rows) == 0 {
			return "Unclean shutdown occurred before CSV samples were captured. Inspect PSU, ATX/front-panel wiring, or VRM transients."
		}
		last := rows[len(rows)-1]
		if last.GPUJuncC != nil && *last.GPUJuncC >= 100 {
			return fmt.Sprintf("GPU junction overheat trip (%.1f°C at T-0s).", *last.GPUJuncC)
		}
		for _, r := range rails {
			if r.SpreadPct >= 12.0 && r.Name != "in11" && r.Name != "in4" && r.Name != "in5" {
				return fmt.Sprintf("Voltage rail swing detected on %s (%d–%d mV, %.1f%% spread).", r.Name, r.MinMV, r.MaxMV, r.SpreadPct)
			}
		}
		if len(errs) > 0 {
			for _, e := range errs {
				low := strings.ToLower(e)
				if strings.Contains(low, "mce") || strings.Contains(low, "panic") || strings.Contains(low, "out of memory") {
					return "Kernel/hardware fault logged in systemd journal prior to cutoff."
				}
			}
		}
		tot := 0.0
		if tp := last.TotalPowerW(); tp != nil {
			tot = *tp
		}
		return fmt.Sprintf("Silent instant power cut with calm sensors at T-0s (CPU+GPU %.1fW) — check PSU OCP/UVP, VRM spikes, or front-panel shorts.", tot)
	default:
		return "Shutdown status could not be verified from systemd journal."
	}
}

// BuildBootSessions merges CSV telemetry with systemd journalctl boots, newest first.
func BuildBootSessions(samples []Sample, journalBoots []JournalBoot, currentBootID8 string) []BootSession {
	rowsByBoot := make(map[string][]Sample)
	var order []string
	seenOrder := make(map[string]bool)

	for _, s := range samples {
		if !seenOrder[s.BootID] {
			seenOrder[s.BootID] = true
			order = append(order, s.BootID)
		}
		rowsByBoot[s.BootID] = append(rowsByBoot[s.BootID], s)
	}

	jbMap := make(map[string]JournalBoot)
	for _, jb := range journalBoots {
		jbMap[jb.BootID] = jb
		if !seenOrder[jb.BootID] {
			seenOrder[jb.BootID] = true
			order = append(order, jb.BootID)
		}
	}

	sessions := make([]BootSession, 0, len(order))
	for _, bid := range order {
		rows := rowsByBoot[bid]
		jb, hasJB := jbMap[bid]
		var fullID string
		var jIdx *int
		var tail, errs []string
		if hasJB {
			fullID = jb.FullBootID
			idxCopy := jb.Index
			jIdx = &idxCopy
			tail = readJournalLines("-b", fullID, "-n", "25", "--no-pager")
			errs = readJournalLines("-b", fullID, "-p", "0..4", "-n", "15", "--no-pager")
		}

		status, reason := ClassifyBoot(bid, currentBootID8, fullID, tail)
		railMatrix := ComputeRailMatrix(rows)
		verdict := synthesizeVerdict(status, rows, railMatrix, errs)

		startTS, endTS := "", ""
		if len(rows) > 0 {
			startTS = rows[0].Timestamp
			endTS = rows[len(rows)-1].Timestamp
		} else if hasJB {
			startTS = jb.Start
			endTS = jb.End
		}

		var maxUptime *float64
		var cpuWs, gpuWs, totWs, cpuCs, gpuCs, gpuJCs []float64
		for _, r := range rows {
			if r.UptimeS != nil && (maxUptime == nil || *r.UptimeS > *maxUptime) {
				u := *r.UptimeS
				maxUptime = &u
			}
			if r.CPUPkgW != nil {
				cpuWs = append(cpuWs, *r.CPUPkgW)
			}
			if r.GPUW != nil {
				gpuWs = append(gpuWs, *r.GPUW)
			}
			if tw := r.TotalPowerW(); tw != nil {
				totWs = append(totWs, *tw)
			}
			if r.CPUPkgC != nil {
				cpuCs = append(cpuCs, *r.CPUPkgC)
			}
			if r.GPUEdgeC != nil {
				gpuCs = append(gpuCs, *r.GPUEdgeC)
			}
			if r.GPUJuncC != nil {
				gpuJCs = append(gpuJCs, *r.GPUJuncC)
			}
		}

		preCrash := rows
		if len(preCrash) > 60 {
			preCrash = rows[len(rows)-60:]
		}

		sessions = append(sessions, BootSession{
			BootID:       bid,
			FullBootID:   fullID,
			JournalIndex: jIdx,
			Status:       status,
			StatusReason: reason,
			Verdict:      verdict,
			StartTS:      startTS,
			EndTS:        endTS,
			DurationS:    maxUptime,
			SampleCount:  len(rows),
			CPUPower:     summarizeValues(cpuWs),
			GPUPower:     summarizeValues(gpuWs),
			TotalPower:   summarizeValues(totWs),
			CPUTemp:      summarizeValues(cpuCs),
			GPUTemp:      summarizeValues(gpuCs),
			GPUJuncTemp:  summarizeValues(gpuJCs),
			RailMatrix:   railMatrix,
			PreCrashRows: preCrash,
			JournalTail:  tail,
			JournalErrs:  errs,
		})
	}

	sort.Slice(sessions, func(i, j int) bool {
		ii, jj := -9999, -9999
		if sessions[i].JournalIndex != nil {
			ii = *sessions[i].JournalIndex
		}
		if sessions[j].JournalIndex != nil {
			jj = *sessions[j].JournalIndex
		}
		if ii != jj {
			return ii > jj
		}
		return sessions[i].EndTS > sessions[j].EndTS
	})
	return sessions
}

func readSysFloat(path string, scale float64) *float64 {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	v, err := strconv.ParseFloat(strings.TrimSpace(string(b)), 64)
	if err != nil {
		return nil
	}
	res := v * scale
	return &res
}

func readSysText(path string) string {
	b, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(b))
}

// ProbeLiveSysfs reads current hardware stats directly from Linux /sys and /proc.
func ProbeLiveSysfs() Sample {
	s := Sample{
		Timestamp: time.Now().Format(time.RFC3339),
		BootID:    CurrentBootID8(),
		NoTurbo:   "NA",
		MoboRails: "NA",
		Rails:     make(map[string]int),
		Source:    "sysfs",
	}

	if up := readSysText("/proc/uptime"); up != "" {
		fields := strings.Fields(up)
		if len(fields) > 0 {
			s.UptimeS = parseOptFloat(fields[0])
		}
	}
	if la := readSysText("/proc/loadavg"); la != "" {
		fields := strings.Fields(la)
		if len(fields) > 0 {
			s.Load1M = parseOptFloat(fields[0])
		}
	}
	if nt := readSysText("/sys/devices/system/cpu/intel_pstate/no_turbo"); nt != "" {
		s.NoTurbo = nt
	} else if ab := readSysText("/sys/devices/system/cpu/cpufreq/boost"); ab != "" {
		if ab == "1" {
			s.NoTurbo = "0"
		} else {
			s.NoTurbo = "1"
		}
	}

	// CPU average frequency
	freqPaths, _ := filepath.Glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")
	var freqSum float64
	var freqCnt int
	for _, fp := range freqPaths {
		if mhz := readSysFloat(fp, 0.001); mhz != nil {
			freqSum += *mhz
			freqCnt++
		}
	}
	if freqCnt > 0 {
		avg := freqSum / float64(freqCnt)
		s.CPUMHzAvg = &avg
	}

	hwmons, _ := filepath.Glob("/sys/class/hwmon/hwmon*")
	sort.Strings(hwmons)
	for _, hw := range hwmons {
		name := strings.ToLower(readSysText(filepath.Join(hw, "name")))
		switch {
		case name == "coretemp" || name == "k10temp" || name == "zenpower":
			if s.CPUPkgC == nil {
				s.CPUPkgC = readSysFloat(filepath.Join(hw, "temp1_input"), 0.001)
			}
		case name == "amdgpu":
			s.GPUVddMV = readSysFloat(filepath.Join(hw, "in0_input"), 1)
			s.GPUW = readSysFloat(filepath.Join(hw, "power1_average"), 1e-6)
			s.GPUEdgeC = readSysFloat(filepath.Join(hw, "temp1_input"), 0.001)
			s.GPUJuncC = readSysFloat(filepath.Join(hw, "temp2_input"), 0.001)
			s.GPUFanRPM = readSysFloat(filepath.Join(hw, "fan1_input"), 1)
		case strings.HasPrefix(name, "it8") || strings.HasPrefix(name, "nct6") || strings.HasPrefix(name, "f718"):
			ins, _ := filepath.Glob(filepath.Join(hw, "in*_input"))
			sort.Strings(ins)
			var railParts []string
			for _, inP := range ins {
				mv := readSysFloat(inP, 1)
				if mv == nil {
					continue
				}
				stem := strings.TrimSuffix(filepath.Base(inP), "_input")
				lbl := readSysText(filepath.Join(hw, stem+"_label"))
				if lbl == "" {
					lbl = stem
				}
				lbl = strings.ReplaceAll(lbl, " ", "_")
				iv := int(math.Round(*mv))
				s.Rails[lbl] = iv
				railParts = append(railParts, fmt.Sprintf("%s=%d", lbl, iv))
			}
			if len(railParts) > 0 {
				s.MoboRails = strings.Join(railParts, "|")
			}
		}
	}

	cards, _ := filepath.Glob("/sys/class/drm/card*/device")
	for _, c := range cards {
		if strings.Contains(readSysText(filepath.Join(c, "uevent")), "DRIVER=amdgpu") {
			s.GPUBusyPct = readSysFloat(filepath.Join(c, "gpu_busy_percent"), 1)
			if rawSclk := readSysText(filepath.Join(c, "pp_dpm_sclk")); rawSclk != "" {
				for _, ln := range strings.Split(rawSclk, "\n") {
					if strings.Contains(ln, "*") {
						if m := mhzRe.FindStringSubmatch(ln); m != nil {
							s.GPUSClkMHz = parseOptFloat(m[1])
						}
					}
				}
			}
			break
		}
	}
	return s
}

func checkSystemd(unit string, user bool) string {
	args := []string{}
	if user {
		args = append(args, "--user")
	}
	args = append(args, "is-active", unit)
	out, err := exec.Command("systemctl", args...).Output()
	res := strings.TrimSpace(string(out))
	if res == "" && err != nil {
		return "inactive"
	}
	if res == "" {
		return "unknown"
	}
	return res
}

// RunDoctorChecks verifies active Linux telemetry services, RAPL, Super I/O, and journald.
func RunDoctorChecks() []DoctorCheck {
	pgLogger := checkSystemd("pulseguard-logger.service", true)
	legacyLogger := checkSystemd("power-logger.service", true)
	loggerState := pgLogger
	loggerName := "pulseguard-logger.service"
	if legacyLogger == "active" && pgLogger != "active" {
		loggerState = legacyLogger
		loggerName = "power-logger.service"
	}

	pgVRM := checkSystemd("pulseguard-vrm-guard.service", false)
	legacyVRM := checkSystemd("vrm-safety.service", false)
	vrmState := pgVRM
	vrmName := "pulseguard-vrm-guard.service"
	if legacyVRM == "active" && pgVRM != "active" {
		vrmState = legacyVRM
		vrmName = "vrm-safety.service"
	}

	raplOK := false
	if f, err := os.Open("/sys/class/powercap/intel-rapl:0/energy_uj"); err == nil {
		_ = f.Close()
		raplOK = true
	}

	_, journalErr := os.Stat("/var/log/journal")
	live := ProbeLiveSysfs()

	statusFor := func(ok bool, warnCode string) string {
		if ok {
			return "OK"
		}
		return warnCode
	}

	return []DoctorCheck{
		{
			Label:  fmt.Sprintf("1s Telemetry Daemon (%s)", loggerName),
			Status: statusFor(loggerState == "active", "WARN"),
			Detail: "state=" + loggerState,
		},
		{
			Label:  fmt.Sprintf("VRM / Turbo Guard (%s)", vrmName),
			Status: statusFor(vrmState == "active", "INFO"),
			Detail: fmt.Sprintf("state=%s, no_turbo=%s", vrmState, live.NoTurbo),
		},
		{
			Label:  "CPU Energy Counter (RAPL)",
			Status: statusFor(raplOK, "WARN"),
			Detail: map[bool]string{true: "readable (/sys/class/powercap/intel-rapl:0)", false: "permission denied or unsupported"}[raplOK],
		},
		{
			Label:  "Super I/O Voltage Rails",
			Status: statusFor(len(live.Rails) > 0, "INFO"),
			Detail: fmt.Sprintf("%d rails detected", len(live.Rails)),
		},
		{
			Label:  "Persistent Systemd Journal",
			Status: statusFor(journalErr == nil, "WARN"),
			Detail: map[bool]string{true: "/var/log/journal active", false: "volatile only"}[journalErr == nil],
		},
	}
}
