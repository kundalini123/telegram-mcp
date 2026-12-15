package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/gotd/td/telegram/message"
)

// A zero value means we cannot safely describe the video to Telegram.
type videoMetadata struct {
	width, height int
	duration      time.Duration
	streaming     bool
}

func (v videoMetadata) attach(file *message.UploadedDocumentBuilder) message.MultiMediaOption {
	// gotd's Video() alone sends a 0x0 frame, displayed as square by clients.
	out := file.Video().Resolution(v.width, v.height).Duration(v.duration)
	if v.streaming {
		out.SupportsStreaming()
	}
	return out
}

// Reject unprobeable videos before uploading. Only an explicit file request
// should change a video into a generic attachment.
func probeVideo(ctx context.Context, path, mime, kind string) (videoMetadata, error) {
	if kind != "video" && (kind != "" || !strings.HasPrefix(mime, "video/")) {
		return videoMetadata{}, nil
	}
	local, err := filepath.Abs(path)
	if err != nil {
		return videoMetadata{}, fmt.Errorf("resolve video path: %w", err)
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()

	// V:0 skips attached pictures. Restrict probes to local, self-contained media.
	out, err := exec.CommandContext(ctx, "ffprobe", "-v", "error", "-protocol_whitelist", "file",
		"-format_whitelist", "mov,matroska,avi,mpegts,mpeg,flv,ogg,asf,webm,mp4,m4a,3gp,3g2,mj2",
		"-select_streams", "V:0", "-show_entries",
		"stream=width,height,codec_name,sample_aspect_ratio,duration:stream_side_data=rotation:stream_tags=rotate:format=duration",
		"-of", "json", "-i", local).Output()
	if err != nil {
		return videoMetadata{}, fmt.Errorf("video not uploaded: ffprobe failed: %w", err)
	}
	v := parseVideoMetadata(out)
	if v.width <= 0 || v.height <= 0 || v.duration <= 0 {
		return videoMetadata{}, errors.New("video not uploaded: cannot determine display dimensions and duration")
	}
	v.streaming = v.streaming && mime == "video/mp4" && fastStartMP4(local)
	return v, nil
}

func parseVideoMetadata(raw []byte) videoMetadata {
	var probe struct {
		Streams []struct {
			Width, Height int
			Codec         string `json:"codec_name"`
			Duration      string
			SAR           string `json:"sample_aspect_ratio"`
			Tags          struct{ Rotate string }
			SideData      []struct{ Rotation *int } `json:"side_data_list"`
		}
		Format struct{ Duration string }
	}
	if err := json.Unmarshal(raw, &probe); err != nil || len(probe.Streams) == 0 {
		return videoMetadata{}
	}
	s := probe.Streams[0]
	w, h := displayWidth(s.Width, s.SAR), s.Height
	if w <= 0 || h <= 0 || h > math.MaxInt32 {
		return videoMetadata{}
	}

	// A display matrix takes precedence over legacy rotate tags.
	rotation := s.Tags.Rotate
	for _, sd := range s.SideData {
		if sd.Rotation != nil {
			rotation = strconv.Itoa(*sd.Rotation)
			break
		}
	}
	if rotation != "" {
		deg, err := strconv.ParseFloat(rotation, 64)
		if err != nil || math.Mod(deg, 90) != 0 {
			return videoMetadata{}
		}
		if math.Mod(deg, 180) != 0 {
			w, h = h, w
		}
	}

	for _, seconds := range []string{s.Duration, probe.Format.Duration} {
		if d, err := time.ParseDuration(seconds + "s"); err == nil && d > 0 {
			return videoMetadata{width: w, height: h, duration: d, streaming: s.Codec == "h264"}
		}
	}
	return videoMetadata{}
}

// Telegram needs square-pixel display dimensions before rotation.
func displayWidth(width int, sar string) int {
	if width <= 0 || width > math.MaxInt32 {
		return 0
	}
	switch sar {
	case "", "N/A", "0:1", "1:1":
		return width
	}
	num, den, _ := strings.Cut(sar, ":")
	n, errN := strconv.ParseUint(num, 10, 32)
	d, errD := strconv.ParseUint(den, 10, 32)
	if errN != nil || errD != nil || n == 0 || d == 0 {
		return 0
	}
	w := math.Round(float64(width) * float64(n) / float64(d))
	if w > math.MaxInt32 {
		return 0
	}
	return int(w)
}

// Only opt in to progressive playback when the MP4 index precedes the media.
// Inspect top-level boxes, not arbitrary strings inside the encoded stream.
func fastStartMP4(path string) bool {
	f, err := os.Open(path)
	if err != nil {
		return false
	}
	defer func() { _ = f.Close() }()
	stat, err := f.Stat()
	if err != nil || !stat.Mode().IsRegular() {
		return false
	}
	var header [8]byte
	index := false
	var offset int64
	for i := 0; i < 64; i++ {
		if _, err = f.ReadAt(header[:], offset); err != nil {
			return false
		}
		size := int64(binary.BigEndian.Uint32(header[:4]))
		tag := string(header[4:])
		if i == 0 && tag != "ftyp" {
			return false
		}
		if tag == "mdat" {
			return index
		}
		if size < 8 || size > stat.Size()-offset {
			return false
		}
		if tag == "moov" {
			index = true
		}
		offset += size
	}
	return false
}
