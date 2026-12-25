// Command shortread prepares one download with playback.PrepareFile.
package main

import (
	"context"
	"fmt"
	"os"

	"github.com/Silo-Server/silo-server/internal/playback"
)

func main() {
	in, out, video, audio := os.Args[1], os.Args[2], os.Args[3], os.Args[4]
	opts := playback.TranscodeOpts{
		InputPath: in, SourceVideoCodec: "h264", TargetCodecVideo: video, TargetCodecAudio: audio,
		HWAccel: "none", FFmpegPath: "/opt/silo-ffmpeg/bin/ffmpeg",
		AudioTrackIndex: -1, SubtitleTrackIndex: -1, TotalDuration: 60,
	}
	if video != "copy" {
		opts.TargetResolution, opts.TargetBitrateKbps = "360p", 1000
	}
	err := playback.PrepareFile(context.Background(), opts, out)
	fmt.Printf("PrepareFile error: %v\n", err)
	for _, path := range []string{out, out + ".part"} {
		if info, statErr := os.Stat(path); statErr == nil {
			fmt.Printf("file left: %s, %d bytes\n", path, info.Size())
		}
	}
}
