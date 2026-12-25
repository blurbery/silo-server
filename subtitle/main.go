// Command shortread serves one embedded track through the subtitle cache, then
// extracts it once more the way translation does.
package main

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"

	"github.com/Silo-Server/silo-server/internal/playback"
)

const ffmpeg = "/opt/silo-ffmpeg/bin/ffmpeg"

func cues(data []byte) int { return strings.Count(string(data), "-->") }

func main() {
	in, cacheDir, codec := os.Args[1], os.Args[2], os.Args[3]
	cache := playback.NewSubtitleCache(func() string { return cacheDir })
	_, hit := cache.LookupWebVTT(in, 0)
	fmt.Printf("already cached: %v\n", hit)
	rec := httptest.NewRecorder()
	err := cache.ServeExtract(rec, httptest.NewRequest(http.MethodGet, "/subtitle", nil),
		playback.StreamExtractOpts{InputPath: in, SourceCodec: codec, FFmpegPath: ffmpeg}, playback.StreamExtractSubtitle)
	fmt.Printf("ServeExtract: %d of 60 cues, error: %v\n", cues(rec.Body.Bytes()), err)
	data, cached := cache.LookupWebVTT(in, 0)
	fmt.Printf("cached afterwards: %v, %d cues\n", cached, cues(data))
	data, _, err = playback.ExtractSubtitle(context.Background(), in, 0, ffmpeg)
	fmt.Printf("ExtractSubtitle: %d of 60 cues, error: %v\n", cues(data), err)
}
