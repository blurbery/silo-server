package api

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Silo-Server/silo-server/internal/apiv2"
	"github.com/Silo-Server/silo-server/internal/livetv"
	"github.com/Silo-Server/silo-server/internal/livetv/livetvtest"
)

// A disposable playlist source. Each connection receives a different section
// of one synthetic transport stream, with an independently decodable start.
func controlledPlaylist7442(t *testing.T) (*atomic.Int32, func()) {
	t.Helper()
	dir := t.TempDir()
	encode := exec.CommandContext(t.Context(), "ffmpeg", "-hide_banner", "-loglevel", "error",
		"-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25",
		"-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
		"-t", "90", "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-g", "25", "-pix_fmt", "yuv420p",
		"-c:a", "aac", "-ac", "2", "-f", "segment", "-segment_time", "30", "-segment_format", "mpegts",
		filepath.Join(dir, "segment%d.ts"))
	if err := encode.Run(); err != nil {
		t.Fatal(err)
	}
	var segments [3][]byte
	for i := range segments {
		b, err := os.ReadFile(filepath.Join(dir, fmt.Sprintf("segment%d.ts", i)))
		if err != nil {
			t.Fatal(err)
		}
		segments[i] = b
	}
	drop := make(chan struct{})
	var opens atomic.Int32
	source := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := opens.Add(1)
		if n > 3 {
			http.Error(w, "unexpected request", 503)
			return
		}
		body := segments[n-1]
		w.Header().Set("Content-Type", "video/mp2t")
		const chunk = 188 * 400
		for at := 0; at < len(body); at += chunk {
			if _, err := w.Write(body[at:min(at+chunk, len(body))]); err != nil {
				return
			}
			w.(http.Flusher).Flush()
			select {
			case <-r.Context().Done():
				return
			case <-drop:
				return
			case <-time.After(150 * time.Millisecond):
			}
		}
		select {
		case <-r.Context().Done():
		case <-drop:
		}
	}))
	t.Cleanup(source.Close)
	livetvtest.AllowServers(t, source)
	if err := os.WriteFile(filepath.Join(dir, "list.txt"), []byte("#EXTM3U\n#EXTINF:-1,Live\n"+source.URL+"/live/1.ts\n"), 0600); err != nil {
		t.Fatal(err)
	}
	t.Setenv(livetv.ImportDirEnv, dir)
	return &opens, func() {
		select {
		case drop <- struct{}{}:
		case <-time.After(5 * time.Second):
			t.Fatal("no open source to interrupt")
		}
	}
}

func TestSimulateSharedRedials7442(t *testing.T) {
	dsn := os.Getenv("SILO_TEST_DATABASE_URL")
	if dsn == "" {
		t.Fatal("simulation needs a disposable database")
	}
	opens, drop := controlledPlaylist7442(t)
	f, core, _ := realLiveRoute(t, dsn)
	f.channelID = addLiveChannel(t, f, core)
	f.eventually("TV enabled", f.offered)
	f.eventually("channel available", f.lists)
	second := &liveRoute{t: t, pool: f.pool, url: f.url, channelID: f.channelID, installation: f.installation}
	second.seedAccount()
	admin := f.adminToken()
	viewers := []*liveRoute{f, second}
	var ids [2]apiv2.ID
	heartbeat := func(i, want int) {
		v := viewers[i]
		var s apiv2.TVLiveSession
		v.sendAs(v.token, v.profile, "POST", "/tv/sessions/"+string(ids[i])+"/heartbeat",
			`{"is_paused":false,"stall_count":1,"stalled_ms":250}`, nil, &s)
		if s.State != "ready" || s.Playback == nil || s.Playback.Health.Reconnects != want {
			t.Fatalf("viewer %d: state %s, expected %d reconnects", i+1, s.State, want)
		}
	}
	for i, v := range viewers {
		var s apiv2.TVLiveSession
		if status := v.start("web", fmt.Sprintf("watch-%d", i+1), &s); status != 200 && status != 201 {
			t.Fatalf("start %d returned %d", i+1, status)
		}
		ids[i] = s.ID
		v.eventuallyWithin(25*time.Second, "viewer ready", func() bool {
			var current apiv2.TVLiveSession
			v.sendAs(v.token, v.profile, "GET", "/tv/sessions/"+string(s.ID), "", nil, &current)
			return current.State == "ready" && current.Playback != nil
		})
		heartbeat(i, 0)
	}
	var shared apiv2.ID
	for step := 0; step <= 2; step++ {
		if step != 0 {
			drop()
			f.eventuallyWithin(28*time.Second, "recovered source", func() bool {
				active := core.Hub.Ingests()
				if len(active) != 1 || active[0].State != livetv.IngestReady {
					return false
				}
				report, ok := core.Hub.IngestReport(active[0].IngestID)
				return ok && report.Health.Redials == step && opens.Load() == int32(step+1)
			})
		}
		for i := range viewers {
			heartbeat(i, step)
		}
		var streams apiv2.AdminTVStreams
		f.sendAs(admin, "", "GET", "/admin/tv/streams", "", nil, &streams)
		if len(streams.Ingests) != 1 || len(streams.Viewers) != 2 || streams.Viewers[0].UserID == streams.Viewers[1].UserID {
			t.Fatal("expected one ingest and two separate accounts")
		}
		in := streams.Ingests[0]
		if step == 0 {
			shared = in.ID
		}
		if shared == "" || in.ID != shared || in.ChannelID != apiv2.ID(f.channelID) || in.Playback == nil ||
			in.Playback.Health.Redials != step || streams.Viewers[0].IngestID != shared || streams.Viewers[1].IngestID != shared {
			t.Fatal("expected both accounts on the same ingest with the controlled redial count")
		}
		t.Logf("OBSERVED upstream opens=%d shared ingests=%d viewers=%d health.redials=%d", opens.Load(), len(streams.Ingests), len(streams.Viewers), in.Playback.Health.Redials)
	}
	for i, v := range viewers {
		v.sendAs(v.token, v.profile, "DELETE", "/tv/sessions/"+string(ids[i]), "", nil, nil)
		var history apiv2.Collection[apiv2.AdminTVLiveHistoryEntry]
		f.eventually("completed plays persisted", func() bool {
			f.sendAs(admin, "", "GET", "/admin/tv/live/history", "", nil, &history)
			return len(history.Items) == i+1
		})
		for _, row := range history.Items {
			if row.ChannelID != apiv2.ID(f.channelID) || row.Redials != 2 || row.WatchedSeconds <= 0 || row.EndReason != "stopped" {
				t.Fatalf("unexpected history: redials=%d watched=%v reason=%s", row.Redials, row.WatchedSeconds, row.EndReason)
			}
		}
		var report apiv2.AdminTVPerformance
		body := f.sendAs(admin, "", "GET", "/admin/tv/live/performance", "", nil, &report)
		if len(report.Channels) != 1 {
			t.Fatalf("got %d channels", len(report.Channels))
		}
		c := report.Channels[0]
		if c.ChannelID != apiv2.ID(f.channelID) || c.Sessions != i+1 || c.StallCount != i+1 || c.CountedSessions != i+1 || c.StalledMS != 250*int64(i+1) || opens.Load() != 3 {
			t.Fatal("wrong channel, viewer totals or source open count")
		}
		var fields struct {
			Channels []map[string]json.RawMessage `json:"channels"`
		}
		if err := json.Unmarshal([]byte(body), &fields); err != nil {
			t.Fatal(err)
		}
		trimmed := map[string]json.RawMessage{}
		for _, k := range []string{"sessions", "counted_sessions", "stall_count", "stalled_ms", "redials"} {
			trimmed[k] = fields.Channels[0][k]
		}
		line, _ := json.Marshal(trimmed)
		t.Logf("OBSERVED after stop %d: history rows=%d, each with 2 redials and positive watch time. GET /api/v2/admin/tv/live/performance %s", i+1, len(history.Items), line)
		want := 2
		if os.Getenv("SIDE") == "before" && i == 1 {
			want = 4
		}
		if c.Redials != want {
			t.Fatalf("got %d redials, expected %d", c.Redials, want)
		}
	}
}
