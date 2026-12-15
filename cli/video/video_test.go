package main

import (
	"os/exec"
	"path/filepath"
	"testing"
	"time"

	"github.com/gotd/td/bin"
	"github.com/gotd/td/telegram/message"
	"github.com/gotd/td/telegram/message/styling"
	"github.com/gotd/td/tg"
)

func TestParseVideoMetadata(t *testing.T) {
	for _, tc := range []struct {
		name, raw string
		want      videoMetadata
	}{
		{"landscape", `{"streams":[{"width":1920,"height":1080,"sample_aspect_ratio":"1:1","duration":"670.200000"}]}`, videoMetadata{1920, 1080, 670200 * time.Millisecond, false}},
		{"portrait", `{"streams":[{"width":1080,"height":1920,"duration":"2"}]}`, videoMetadata{1080, 1920, 2 * time.Second, false}},
		{"square", `{"streams":[{"width":720,"height":720,"duration":"0.5"}]}`, videoMetadata{720, 720, 500 * time.Millisecond, false}},
		{"rotation", `{"streams":[{"width":1920,"height":1080,"tags":{"rotate":"180"},"side_data_list":[{},{"rotation":-90}]}],"format":{"duration":"10"}}`, videoMetadata{1080, 1920, 10 * time.Second, false}},
		{"anamorphic rotated", `{"streams":[{"width":720,"height":576,"sample_aspect_ratio":"64:45","tags":{"rotate":"270"},"duration":"1"}]}`, videoMetadata{576, 1024, time.Second, false}},
		{"unknown SAR", `{"streams":[{"width":640,"height":360,"sample_aspect_ratio":"N/A","duration":"N/A"}],"format":{"duration":"1"}}`, videoMetadata{640, 360, time.Second, false}},
		{"missing stream", `{"streams":[]}`, videoMetadata{}},
		{"no duration", `{"streams":[{"width":1920,"height":1080}]}`, videoMetadata{}},
		{"bad width", `{"streams":[{"width":0,"height":720,"duration":"2"}]}`, videoMetadata{}},
		{"bad SAR", `{"streams":[{"width":720,"height":480,"sample_aspect_ratio":"1:0","duration":"2"}]}`, videoMetadata{}},
		{"oblique", `{"streams":[{"width":720,"height":480,"duration":"2","side_data_list":[{"rotation":20}]}]}`, videoMetadata{}},
		{"invalid JSON", `{`, videoMetadata{}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := parseVideoMetadata([]byte(tc.raw)); got != tc.want {
				t.Fatalf("got %+v, want %+v", got, tc.want)
			}
		})
	}
}

func TestVideoAttributes(t *testing.T) {
	info := videoMetadata{1920, 1080, 670200 * time.Millisecond, false}
	for _, tc := range []struct {
		name, kind string
		meta       videoMetadata
		document   bool
	}{
		{"video", "video", info, false},
		{"auto", "", info, false},
		{"faststart", "video", videoMetadata{1920, 1080, 670200 * time.Millisecond, true}, false},
		{"album", "album", info, false},
		{"explicit file", "file", info, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			file := &tg.InputFile{ID: 1, Name: "clip.mp4"}
			capText := []styling.StyledTextOption{styling.Plain("caption")}
			var opt message.MediaOption
			if tc.kind == "album" {
				opt = albumMedia(file, file.Name, "video/mp4", capText, tc.meta)
			} else {
				flags := &uploadFlags{docType: newEnumValue(tc.kind, documentTypes()...)}
				opt = prepareFile(flags, file, capText, file.Name, "video/mp4", tc.meta)
			}
			// Capture the actual outgoing gotd message without a Telegram session.
			var sent *tg.InputMediaUploadedDocument
			api := newFuncAPI(t, func(req bin.Encoder) (bin.Encoder, error) {
				r := req.(*tg.MessagesSendMediaRequest)
				if r.Message != "caption" {
					t.Errorf("wrong caption %q", r.Message)
				}
				sent = r.Media.(*tg.InputMediaUploadedDocument)
				return &tg.Updates{}, nil
			})
			if _, err := message.NewSender(api).Self().Media(t.Context(), opt); err != nil {
				t.Fatal(err)
			}
			if sent == nil || sent.ForceFile != tc.document || sent.MimeType != "video/mp4" {
				t.Fatalf("unexpected document: %+v", sent)
			}
			var videos int
			for _, attr := range sent.Attributes {
				if video, ok := attr.(*tg.DocumentAttributeVideo); ok {
					videos++
					if video.W != 1920 || video.H != 1080 || video.Duration != 670.2 || video.SupportsStreaming != tc.meta.streaming || video.RoundMessage {
						t.Fatalf("unexpected video attribute: %+v", video)
					}
				}
			}
			if (tc.document && videos != 0) || (!tc.document && videos != 1) {
				t.Fatalf("unexpected count of video attributes: %d", videos)
			}
		})
	}
}

func TestProbeVideo(t *testing.T) {
	for _, tool := range []string{"ffmpeg", "ffprobe"} {
		if _, err := exec.LookPath(tool); err != nil {
			t.Skipf("%s unavailable", tool)
		}
	}
	path := filepath.Join(t.TempDir(), "Клип 16x9.mp4")
	cmd := exec.CommandContext(t.Context(), "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=320x180:rate=5", "-frames:v", "3", "-c:v", "mpeg4", path)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("test fixture: %v: %s", err, out)
	}
	want := videoMetadata{320, 180, 600 * time.Millisecond, false}
	for _, kind := range []string{"", "video"} {
		if got, err := probeVideo(t.Context(), path, "video/mp4", kind); err != nil || got != want {
			t.Errorf("%q: got %+v, want %+v, err %v", kind, got, want, err)
		}
	}
	if fastStartMP4(path) {
		t.Fatal("index after data is not faststart")
	}
	indexed := filepath.Join(t.TempDir(), "with-index.mp4")
	remux := exec.CommandContext(t.Context(), "ffmpeg", "-v", "error", "-i", path, "-c", "copy", "-movflags", "+faststart", indexed)
	if out, err := remux.CombinedOutput(); err != nil || !fastStartMP4(indexed) {
		t.Fatalf("expected early MP4 index: %v %s", err, out)
	}
}

func TestMissingProbeStopsVideoUpload(t *testing.T) {
	t.Setenv("PATH", t.TempDir())
	for _, kind := range []string{"video", ""} {
		if _, err := probeVideo(t.Context(), "clip.mp4", "video/mp4", kind); err == nil {
			t.Fatalf("missing ffprobe must stop video upload, kind %q", kind)
		}
	}
	if got, err := probeVideo(t.Context(), "clip.mp4", "video/mp4", "file"); err != nil || got != (videoMetadata{}) {
		t.Fatal("explicit file upload must bypass probing")
	}
}
