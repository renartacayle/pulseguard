package ui

import (
	"fmt"
	"os"
	"sort"
	"strings"
	"time"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/charmbracelet/lipgloss"
	"github.com/renartacayle/pulseguard/tui/internal/model"
)

type tickMsg time.Time

type AppModel struct {
	logDir         string
	version        string
	hostname       string
	activeTab      int // 0=Live, 1=Forensics, 2=Rails, 3=Doctor
	width          int
	height         int
	sessions       []model.BootSession
	doctor         []model.DoctorCheck
	liveBuffer     []model.Sample
	latest         model.Sample
	selectedIdx    int
	crashOnly      bool
	journalErrOnly bool
	paused         bool
	statusMsg      string
}

// NewAppModel initializes telemetry state from local logs + systemd journald + live sysfs.
func NewAppModel(logDir, version string) AppModel {
	host, _ := os.Hostname()
	if host == "" {
		host = "linux-host"
	}
	m := AppModel{
		logDir:    logDir,
		version:   version,
		hostname:  host,
		width:     112,
		height:    34,
		activeTab: 0,
	}
	m.reloadAll()
	return m
}

func (m *AppModel) reloadAll() {
	paths := model.DiscoverLogFiles(m.logDir)
	samples, _ := model.ParseCSVFiles(paths)
	jBoots := model.ListJournalBoots(25)
	curBoot := model.CurrentBootID8()

	m.sessions = model.BuildBootSessions(samples, jBoots, curBoot)
	m.doctor = model.RunDoctorChecks()

	if len(samples) > 0 {
		start := len(samples) - 60
		if start < 0 {
			start = 0
		}
		m.liveBuffer = append([]model.Sample(nil), samples[start:]...)
		m.latest = samples[len(samples)-1]
	} else {
		m.latest = model.ProbeLiveSysfs()
		m.liveBuffer = []model.Sample{m.latest}
	}

	// Default forensics selection to latest CRASH if one exists
	m.selectedIdx = 0
	for i, s := range m.filteredSessions() {
		if s.Status == "CRASH" && s.SampleCount > 0 {
			m.selectedIdx = i
			break
		}
	}
	m.statusMsg = fmt.Sprintf("Loaded %d samples across %d boot sessions", len(samples), len(m.sessions))
}

func (m *AppModel) refreshLive() {
	if m.paused {
		return
	}
	paths := model.DiscoverLogFiles(m.logDir)
	var sample model.Sample
	gotCSV := false
	if len(paths) > 0 {
		newest := paths[len(paths)-1]
		if latest, ok := model.ReadLatestCSVSample(newest); ok {
			if t, err := time.Parse(time.RFC3339, latest.Timestamp); err == nil && time.Since(t) <= 4*time.Second {
				sample = *latest
				gotCSV = true
			}
		}
	}
	if !gotCSV {
		sample = model.ProbeLiveSysfs()
	}
	m.latest = sample
	if len(m.liveBuffer) == 0 || m.liveBuffer[len(m.liveBuffer)-1].Timestamp != sample.Timestamp || !gotCSV {
		m.liveBuffer = append(m.liveBuffer, sample)
		if len(m.liveBuffer) > 60 {
			m.liveBuffer = m.liveBuffer[len(m.liveBuffer)-60:]
		}
	}
}

func doTick() tea.Cmd {
	return tea.Tick(time.Second, func(t time.Time) tea.Msg {
		return tickMsg(t)
	})
}

func (m AppModel) Init() tea.Cmd {
	return doTick()
}

func (m AppModel) filteredSessions() []model.BootSession {
	if !m.crashOnly {
		return m.sessions
	}
	var out []model.BootSession
	for _, s := range m.sessions {
		if s.Status == "CRASH" {
			out = append(out, s)
		}
	}
	return out
}

func (m AppModel) Update(msg tea.Msg) (tea.Model, tea.Cmd) {
	switch msg := msg.(type) {
	case tea.WindowSizeMsg:
		m.width = msg.Width
		m.height = msg.Height
	case tickMsg:
		m.refreshLive()
		return m, doTick()
	case tea.KeyMsg:
		switch msg.String() {
		case "q", "ctrl+c":
			return m, tea.Quit
		case "1":
			m.activeTab = 0
		case "2":
			m.activeTab = 1
		case "3":
			m.activeTab = 2
		case "4":
			m.activeTab = 3
		case "tab", "right", "l":
			m.activeTab = (m.activeTab + 1) % 4
		case "shift+tab", "left", "h":
			m.activeTab = (m.activeTab + 3) % 4
		case "p", " ":
			m.paused = !m.paused
		case "r":
			m.reloadAll()
		case "f":
			m.crashOnly = !m.crashOnly
			m.selectedIdx = 0
		case "e":
			m.journalErrOnly = !m.journalErrOnly
		case "up", "k":
			if m.selectedIdx > 0 {
				m.selectedIdx--
			}
		case "down", "j":
			list := m.filteredSessions()
			if m.selectedIdx+1 < len(list) {
				m.selectedIdx++
			}
		}
	}
	return m, nil
}

func fmtPtr(p *float64, decimals int, unit string) string {
	if p == nil {
		return "--"
	}
	return fmt.Sprintf("%.*f%s", decimals, *p, unit)
}

func fmtDuration(sec *float64) string {
	if sec == nil {
		return "--"
	}
	s := int(*sec)
	h := s / 3600
	m := (s % 3600) / 60
	rem := s % 60
	if h > 0 {
		return fmt.Sprintf("%dh%02dm", h, m)
	}
	if m > 0 {
		return fmt.Sprintf("%dm%02ds", m, rem)
	}
	return fmt.Sprintf("%ds", rem)
}

func statusStyled(st string) string {
	switch st {
	case "CRASH":
		return CrashTag.Render("CRASH")
	case "CLEAN":
		return CleanTag.Render("CLEAN")
	case "ACTIVE":
		return ActiveTag.Render("ACTIVE")
	default:
		return WarnTag.Render(st)
	}
}

func (m AppModel) renderHeader() string {
	tabs := []string{"[1] LIVE", "[2] FORENSICS", "[3] RAILS", "[4] DOCTOR"}
	var tabParts []string
	for i, t := range tabs {
		if i == m.activeTab {
			tabParts = append(tabParts, TabActive.Render(t))
		} else {
			tabParts = append(tabParts, TabInactive.Render(t))
		}
	}
	streamState := CleanTag.Render("● LIVE 1s")
	if m.paused {
		streamState = WarnTag.Render("❚❚ PAUSED")
	}

	topLeft := fmt.Sprintf("%s  %s  %s",
		TitleBadge.Render("PULSEGUARD"),
		HeaderMeta.Render(fmt.Sprintf("%s · %s", m.hostname, m.version)),
		streamState,
	)
	tabRow := strings.Join(tabParts, " ")
	return lipgloss.JoinVertical(lipgloss.Left, topLeft, tabRow)
}

func (m AppModel) renderLiveTab(contentWidth int) string {
	cur := m.latest
	totW := cur.TotalPowerW()

	turboText := WarnTag.Render("BOOST ON")
	if cur.NoTurbo == "1" {
		turboText = CleanTag.Render("CAPPED (SAFE)")
	} else if cur.NoTurbo == "NA" {
		turboText = HeaderMeta.Render("NA")
	}

	kpiWidth := (contentWidth - 6) / 4
	if kpiWidth < 20 {
		kpiWidth = 20
	}

	k1 := BoxStyle.Width(kpiWidth).Render(
		LabelStyle.Render("TOTAL CPU+GPU") + "\n" +
			ValueStyle.Render(fmtPtr(totW, 1, " W")) + "\n" +
			HeaderMeta.Render(fmt.Sprintf("CPU %s · GPU %s", fmtPtr(cur.CPUPkgW, 1, "W"), fmtPtr(cur.GPUW, 1, "W"))),
	)
	k2 := BoxStyle.Width(kpiWidth).Render(
		LabelStyle.Render("CPU CORE & CLK") + "\n" +
			ValueStyle.Render(fmtPtr(cur.CPUPkgC, 1, " °C")) + "\n" +
			HeaderMeta.Render(fmt.Sprintf("%s · %s", fmtPtr(cur.CPUPct, 1, "%"), fmtPtr(cur.CPUMHzAvg, 0, " MHz"))),
	)
	k3 := BoxStyle.Width(kpiWidth).Render(
		LabelStyle.Render("GPU RX/CORE") + "\n" +
			ValueStyle.Render(fmtPtr(cur.GPUEdgeC, 1, " °C")) + "\n" +
			HeaderMeta.Render(fmt.Sprintf("JUNC %s · FAN %s", fmtPtr(cur.GPUJuncC, 0, "°C"), fmtPtr(cur.GPUFanRPM, 0, ""))),
	)
	k4 := BoxStyle.Width(kpiWidth).Render(
		LabelStyle.Render("GUARD & BOOT") + "\n" +
			turboText + "\n" +
			HeaderMeta.Render(fmt.Sprintf("BOOT %s · UP %s", cur.BootID, fmtDuration(cur.UptimeS))),
	)

	kpiRow := lipgloss.JoinHorizontal(lipgloss.Top, k1, " ", k2, " ", k3, " ", k4)

	var totSeries, cpuWSeries, gpuWSeries, cpuCSeries, gpuCSeries []float64
	for _, s := range m.liveBuffer {
		if tw := s.TotalPowerW(); tw != nil {
			totSeries = append(totSeries, *tw)
		}
		if s.CPUPkgW != nil {
			cpuWSeries = append(cpuWSeries, *s.CPUPkgW)
		}
		if s.GPUW != nil {
			gpuWSeries = append(gpuWSeries, *s.GPUW)
		}
		if s.CPUPkgC != nil {
			cpuCSeries = append(cpuCSeries, *s.CPUPkgC)
		}
		if s.GPUEdgeC != nil {
			gpuCSeries = append(gpuCSeries, *s.GPUEdgeC)
		}
	}

	sparkW := contentWidth - 28
	if sparkW < 18 {
		sparkW = 18
	}
	if sparkW > 64 {
		sparkW = 64
	}

	sparkPanel := BoxStyle.Width(contentWidth).Render(
		LabelStyle.Render("60s OSCILLOSCOPE SPARKLINES") + "  " + HeaderMeta.Render(cur.Timestamp+" ("+cur.Source+")") + "\n" +
			fmt.Sprintf("%-14s %s  %s\n", "TOTAL POWER", lipgloss.NewStyle().Foreground(ColCyan).Render(RenderSparkline(totSeries, sparkW)), fmtPtr(totW, 1, " W")) +
			fmt.Sprintf("%-14s %s  %s\n", "CPU PACKAGE", lipgloss.NewStyle().Foreground(ColViolet).Render(RenderSparkline(cpuWSeries, sparkW)), fmtPtr(cur.CPUPkgW, 2, " W")) +
			fmt.Sprintf("%-14s %s  %s\n", "GPU POWER", lipgloss.NewStyle().Foreground(ColGreen).Render(RenderSparkline(gpuWSeries, sparkW)), fmtPtr(cur.GPUW, 1, " W")) +
			fmt.Sprintf("%-14s %s  %s\n", "CPU TEMP", lipgloss.NewStyle().Foreground(ColAmber).Render(RenderSparkline(cpuCSeries, sparkW)), fmtPtr(cur.CPUPkgC, 1, " °C")) +
			fmt.Sprintf("%-14s %s  %s", "GPU EDGE TEMP", lipgloss.NewStyle().Foreground(ColRed).Render(RenderSparkline(gpuCSeries, sparkW)), fmtPtr(cur.GPUEdgeC, 1, " °C")),
	)

	// Super I/O Rails + Crash Summary
	railKeys := make([]string, 0, len(cur.Rails))
	for k := range cur.Rails {
		railKeys = append(railKeys, k)
	}
	sort.Strings(railKeys)
	var railLines []string
	for _, k := range railKeys {
		railLines = append(railLines, fmt.Sprintf("%-8s %5d mV", k, cur.Rails[k]))
	}
	if len(railLines) == 0 {
		railLines = append(railLines, "No Super I/O rails on current sample")
	}

	crashCnt := 0
	var lastCrash *model.BootSession
	for i := range m.sessions {
		if m.sessions[i].Status == "CRASH" {
			crashCnt++
			if lastCrash == nil {
				lastCrash = &m.sessions[i]
			}
		}
	}
	crashSummary := CleanTag.Render("0 CRASHES") + " in indexed boots"
	if lastCrash != nil {
		crashSummary = fmt.Sprintf("%s (%d total) · Latest: BOOT %s @ %s\n%s",
			CrashTag.Render("CRASH DETECTED"),
			crashCnt,
			lastCrash.BootID,
			lastCrash.EndTS,
			lastCrash.Verdict,
		)
	}

	railsBox := BoxStyle.Width(contentWidth).Render(
		LabelStyle.Render("LIVE MOBO VOLTAGE RAILS") + "\n" +
			strings.Join(railLines, "  |  ") + "\n\n" +
			LabelStyle.Render("BOOT INCIDENT SUMMARY") + "\n" +
			crashSummary,
	)

	return lipgloss.JoinVertical(lipgloss.Left, kpiRow, sparkPanel, railsBox)
}

func (m AppModel) currentSelectedSession() *model.BootSession {
	list := m.filteredSessions()
	if len(list) == 0 {
		return nil
	}
	idx := m.selectedIdx
	if idx < 0 || idx >= len(list) {
		idx = 0
	}
	s := list[idx]
	return &s
}

func (m AppModel) renderForensicsTab(contentWidth int) string {
	list := m.filteredSessions()
	filterLbl := "ALL"
	if m.crashOnly {
		filterLbl = "CRASHES ONLY"
	}

	var listLines []string
	maxRows := 8
	start := 0
	if m.selectedIdx >= maxRows {
		start = m.selectedIdx - maxRows + 1
	}
	end := start + maxRows
	if end > len(list) {
		end = len(list)
	}
	for i := start; i < end; i++ {
		s := list[i]
		cursor := "  "
		if i == m.selectedIdx {
			cursor = "▶ "
		}
		line := fmt.Sprintf("%s%-8s  %-14s  %-25s  samples=%-6d dur=%s",
			cursor, s.BootID, statusStyled(s.Status), s.EndTS, s.SampleCount, fmtDuration(s.DurationS))
		listLines = append(listLines, line)
	}
	if len(listLines) == 0 {
		listLines = append(listLines, "No boot sessions match filter.")
	}

	listBox := BoxStyle.Width(contentWidth).Render(
		LabelStyle.Render(fmt.Sprintf("BOOT SESSIONS [%s] (↑/↓ select, f filter)", filterLbl)) + "\n" +
			strings.Join(listLines, "\n"),
	)

	sel := m.currentSelectedSession()
	if sel == nil {
		return listBox
	}

	verdictBoxStyle := BoxStyle
	if sel.Status == "CRASH" {
		verdictBoxStyle = BoxRedStyle
	}
	verdictBox := verdictBoxStyle.Width(contentWidth).Render(
		fmt.Sprintf("%s  BOOT %s  (%s → %s)\n%s",
			statusStyled(sel.Status), sel.BootID, sel.StartTS, sel.EndTS, sel.Verdict),
	)

	// Pre-crash rows
	var frameLines []string
	nFrames := len(sel.PreCrashRows)
	from := nFrames - 8
	if from < 0 {
		from = 0
	}
	for i := nFrames - 1; i >= from; i-- {
		r := sel.PreCrashRows[i]
		frameLines = append(frameLines, fmt.Sprintf("%-25s  CPU %5s %6s %5s  GPU %6s %5s  TURBO=%s  %s",
			r.Timestamp,
			fmtPtr(r.CPUPct, 1, "%"),
			fmtPtr(r.CPUPkgW, 2, "W"),
			fmtPtr(r.CPUPkgC, 0, "C"),
			fmtPtr(r.GPUW, 1, "W"),
			fmtPtr(r.GPUEdgeC, 0, "C"),
			r.NoTurbo,
			r.MoboRails,
		))
	}
	if len(frameLines) == 0 {
		frameLines = append(frameLines, "No CSV frames captured for this boot.")
	}

	framesBox := BoxStyle.Width(contentWidth).Render(
		LabelStyle.Render("FINAL TELEMETRY FRAMES (T-0s AT TOP)") + "\n" +
			strings.Join(frameLines, "\n"),
	)

	jSource := sel.JournalTail
	jTitle := "JOURNALCTL TAIL (press 'e' for errors only)"
	if m.journalErrOnly {
		jSource = sel.JournalErrs
		jTitle = "JOURNALCTL ERRORS p0..4 (press 'e' for full tail)"
	}
	if len(jSource) > 8 {
		jSource = jSource[len(jSource)-8:]
	}
	if len(jSource) == 0 {
		jSource = []string{"No journal entries recorded for this selection."}
	}
	jBox := BoxStyle.Width(contentWidth).Render(
		LabelStyle.Render(jTitle) + "\n" + strings.Join(jSource, "\n"),
	)

	return lipgloss.JoinVertical(lipgloss.Left, listBox, verdictBox, framesBox, jBox)
}

func (m AppModel) renderRailsTab(contentWidth int) string {
	sel := m.currentSelectedSession()
	if sel == nil {
		return BoxStyle.Width(contentWidth).Render("No session selected.")
	}
	var lines []string
	lines = append(lines, fmt.Sprintf("%-10s  %8s  %8s  %8s  %8s  %9s  %8s", "RAIL", "MIN(mV)", "AVG(mV)", "MAX(mV)", "LAST(mV)", "SPREAD%", "SAMPLES"))
	lines = append(lines, strings.Repeat("─", 72))
	for _, r := range sel.RailMatrix {
		lines = append(lines, fmt.Sprintf("%-10s  %8d  %8.1f  %8d  %8d  %8.2f%%  %8d",
			r.Name, r.MinMV, r.AvgMV, r.MaxMV, r.LastMV, r.SpreadPct, r.Samples))
	}
	if len(sel.RailMatrix) == 0 {
		lines = append(lines, "No Super I/O voltage rails recorded in this boot session.")
	}
	return BoxStyle.Width(contentWidth).Render(
		LabelStyle.Render(fmt.Sprintf("MOTHERBOARD VOLTAGE RAIL MATRIX — BOOT %s (%s)", sel.BootID, sel.Status)) + "\n\n" +
			strings.Join(lines, "\n"),
	)
}

func (m AppModel) renderDoctorTab(contentWidth int) string {
	var lines []string
	for _, chk := range m.doctor {
		badge := ActiveTag.Render("INFO")
		switch chk.Status {
		case "OK":
			badge = CleanTag.Render("OK  ")
		case "WARN":
			badge = WarnTag.Render("WARN")
		}
		lines = append(lines, fmt.Sprintf("[%s]  %-40s  %s", badge, chk.Label, chk.Detail))
	}
	return BoxStyle.Width(contentWidth).Render(
		LabelStyle.Render("PULSEGUARD LINUX SYSTEM DOCTOR") + "\n\n" +
			strings.Join(lines, "\n") + "\n\n" +
			HeaderMeta.Render("TIP: Run `pulseguard web` for interactive canvas charts or `pulseguard guard --apply` to configure VRM/RAPL safety."),
	)
}

func (m AppModel) View() string {
	w := m.width - 2
	if w < 72 {
		w = 72
	}
	header := m.renderHeader()
	var body string
	switch m.activeTab {
	case 0:
		body = m.renderLiveTab(w)
	case 1:
		body = m.renderForensicsTab(w)
	case 2:
		body = m.renderRailsTab(w)
	default:
		body = m.renderDoctorTab(w)
	}
	footer := HelpStyle.Render(fmt.Sprintf(
		"%s  |  [1-4 / Tab] Switch View  [j/k] Select Boot  [f] Crash Filter  [e] Journal Errors  [p] Pause  [r] Reload  [q] Quit",
		m.statusMsg,
	))
	return lipgloss.JoinVertical(lipgloss.Left, header, "", body, "", footer)
}
