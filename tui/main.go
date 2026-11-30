package main

import (
	"flag"
	"fmt"
	"os"

	tea "github.com/charmbracelet/bubbletea"
	"github.com/renartacayle/pulseguard/tui/internal/ui"
)

var version = "v0.1.0"

func main() {
	logDir := flag.String("log-dir", "", "Override telemetry CSV directory")
	showVersion := flag.Bool("version", false, "Print version and exit")
	flag.Parse()

	if *showVersion {
		fmt.Printf("pulseguard-tui %s\n", version)
		return
	}

	p := tea.NewProgram(ui.NewAppModel(*logDir, version), tea.WithAltScreen())
	if _, err := p.Run(); err != nil {
		fmt.Fprintf(os.Stderr, "pulseguard-tui error: %v\n", err)
		os.Exit(1)
	}
}
