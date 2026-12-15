package main

import (
	"encoding/json"
	"testing"

	"github.com/gotd/td/telegram/message/peer"
	"github.com/gotd/td/tg"
)

func TestHistoryVideoAttributes(t *testing.T) {
	for _, tc := range []struct {
		name     string
		attr     *tg.DocumentAttributeVideo
		expected string
	}{
		{"original file", nil, ""},
		{"legacy missing dimensions", &tg.DocumentAttributeVideo{}, `{"width":0,"height":0,"duration":0}`},
		{"widescreen", &tg.DocumentAttributeVideo{W: 1920, H: 1080, Duration: 670.2}, `{"width":1920,"height":1080,"duration":670.2}`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			doc := &tg.Document{MimeType: "video/mp4", Attributes: []tg.DocumentAttributeClass{&tg.DocumentAttributeFilename{FileName: "clip.mp4"}}}
			if tc.attr != nil {
				doc.Attributes = append(doc.Attributes, tc.attr)
			}
			msg := &tg.Message{}
			msg.SetMedia(&tg.MessageMediaDocument{Document: doc})
			item := buildMessageItem(msg, peer.Entities{})
			raw, err := json.Marshal(item)
			if err != nil {
				t.Fatal(err)
			}
			var got map[string]json.RawMessage
			if err := json.Unmarshal(raw, &got); err != nil {
				t.Fatal(err)
			}
			if item.Media != "document" || string(got["video"]) != tc.expected {
				t.Fatalf("unexpected metadata %s", raw)
			}
		})
	}
}
