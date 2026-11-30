package ui

import "github.com/charmbracelet/lipgloss"

var (
	ColBg      = lipgloss.Color("#0B0D10")
	ColPanel   = lipgloss.Color("#131720")
	ColBorder  = lipgloss.Color("#2A3241")
	ColText    = lipgloss.Color("#EAECEF")
	ColDim     = lipgloss.Color("#8A94A6")
	ColMuted   = lipgloss.Color("#5B6577")
	ColRed     = lipgloss.Color("#FF3B30")
	ColGreen   = lipgloss.Color("#22C55E")
	ColAmber   = lipgloss.Color("#F59E0B")
	ColCyan    = lipgloss.Color("#38BDF8")
	ColViolet  = lipgloss.Color("#A78BFA")

	TitleBadge = lipgloss.NewStyle().
			Background(ColRed).
			Foreground(lipgloss.Color("#090A0D")).
			Bold(true).
			Padding(0, 1)

	HeaderMeta = lipgloss.NewStyle().
			Foreground(ColDim)

	TabActive = lipgloss.NewStyle().
			Background(ColText).
			Foreground(lipgloss.Color("#090A0D")).
			Bold(true).
			Padding(0, 1)

	TabInactive = lipgloss.NewStyle().
			Background(ColPanel).
			Foreground(ColDim).
			Padding(0, 1)

	BoxStyle = lipgloss.NewStyle().
			Border(lipgloss.NormalBorder()).
			BorderForeground(ColBorder).
			Padding(0, 1)

	BoxRedStyle = lipgloss.NewStyle().
			Border(lipgloss.NormalBorder()).
			BorderForeground(ColRed).
			Padding(0, 1)

	LabelStyle = lipgloss.NewStyle().
			Foreground(ColDim).
			Bold(true)

	ValueStyle = lipgloss.NewStyle().
			Foreground(ColText).
			Bold(true)

	CrashTag = lipgloss.NewStyle().
			Foreground(ColRed).
			Bold(true)

	CleanTag = lipgloss.NewStyle().
			Foreground(ColGreen).
			Bold(true)

	ActiveTag = lipgloss.NewStyle().
			Foreground(ColCyan).
			Bold(true)

	WarnTag = lipgloss.NewStyle().
			Foreground(ColAmber).
			Bold(true)

	HelpStyle = lipgloss.NewStyle().
			Foreground(ColMuted)
)
