package ui

import (
	"math"
	"strings"
)

var sparkGlyphs = []rune("▁▂▃▄▅▆▇█")

// RenderSparkline maps float values onto a fixed-width Unicode block sparkline.
func RenderSparkline(values []float64, width int) string {
	if width <= 0 {
		return ""
	}
	if len(values) == 0 {
		return strings.Repeat("·", width)
	}
	slice := values
	if len(slice) > width {
		slice = slice[len(slice)-width:]
	}
	mn, mx := slice[0], slice[0]
	for _, v := range slice {
		if v < mn {
			mn = v
		}
		if v > mx {
			mx = v
		}
	}
	span := mx - mn
	var b strings.Builder
	if len(slice) < width {
		b.WriteString(strings.Repeat(" ", width-len(slice)))
	}
	for _, v := range slice {
		idx := 0
		if span > 1e-6 {
			norm := (v - mn) / span
			idx = int(math.Round(norm * float64(len(sparkGlyphs)-1)))
			if idx < 0 {
				idx = 0
			} else if idx >= len(sparkGlyphs) {
				idx = len(sparkGlyphs) - 1
			}
		} else {
			idx = 3
		}
		b.WriteRune(sparkGlyphs[idx])
	}
	return b.String()
}
