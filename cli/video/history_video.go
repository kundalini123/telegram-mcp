package main

import (
	"math"

	"github.com/gotd/td/tg"
)

// Report what Telegram stored. Distinguish an empty video attribute from
// a regular document, which has no video attribute at all.
type videoInfo struct {
	Width    int     `json:"width"`
	Height   int     `json:"height"`
	Duration float64 `json:"duration"`
}

func receivedVideo(media tg.MessageMediaClass) *videoInfo {
	m, ok := media.(*tg.MessageMediaDocument)
	if !ok || m == nil {
		return nil
	}
	doc, ok := m.Document.(*tg.Document)
	if !ok || doc == nil {
		return nil
	}
	for _, a := range doc.Attributes {
		if v, ok := a.(*tg.DocumentAttributeVideo); ok && v != nil {
			duration := v.Duration
			if math.IsNaN(duration) || math.IsInf(duration, 0) || duration < 0 {
				duration = 0
			}
			return &videoInfo{Width: v.W, Height: v.H, Duration: duration}
		}
	}
	return nil
}
