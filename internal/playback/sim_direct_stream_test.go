package playback

import (
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

type sendfileProbe struct {
	http.ResponseWriter
	slices, onFile int
}

func (p *sendfileProbe) Unwrap() http.ResponseWriter { return p.ResponseWriter }
func (p *sendfileProbe) ReadFrom(r io.Reader) (int64, error) {
	p.slices++
	if lr, ok := r.(*io.LimitedReader); ok {
		if _, ok := lr.R.(*os.File); ok {
			p.onFile++
		}
	}
	return p.ResponseWriter.(io.ReaderFrom).ReadFrom(r)
}

func TestSimDirectStreamBytesMoveMidResponse(t *testing.T) {
	const size = 256 << 20
	path := filepath.Join(t.TempDir(), "movie.mkv")
	if err := os.WriteFile(path, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Truncate(path, size); err != nil {
		t.Fatal(err)
	}
	done := make(chan *sendfileProbe, 1)
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p := &sendfileProbe{ResponseWriter: w}
		_ = ServeDirectPlay(p, r, path)
		done <- p
	}))
	defer srv.Close()
	before := counterValue(t, directStreamBytesSent)
	resp, err := http.Get(srv.URL)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	if _, err := io.CopyN(io.Discard, resp.Body, 64<<20); err != nil {
		t.Fatal(err)
	}
	time.Sleep(500 * time.Millisecond)
	mid := counterValue(t, directStreamBytesSent) - before
	select {
	case <-done:
		t.Fatal("response ended early")
	default:
	}
	t.Logf("64 MiB read, response open: counter moved %.0f bytes", mid)
	if mid < 60<<20 {
		t.Errorf("counter moved %.0f bytes while the response ran", mid)
	}
	if _, err := io.Copy(io.Discard, resp.Body); err != nil {
		t.Fatal(err)
	}
	p := <-done
	total := counterValue(t, directStreamBytesSent) - before
	t.Logf("total %.0f of %d, slices %d, on file %d", total, size, p.slices, p.onFile)
	if total != size {
		t.Errorf("total = %.0f, want %d", total, size)
	}
	if p.slices == 0 || p.onFile != p.slices {
		t.Errorf("sendfile path lost: %d of %d slices on the file", p.onFile, p.slices)
	}
}
