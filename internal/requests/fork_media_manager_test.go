package requests

import (
	"context"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Silo-Server/silo-server/internal/metadata/tmdb"
)

// mediaManagerServer answers the active list with whatever body holds, and
// counts the calls it sees.
type mediaManagerServer struct {
	*httptest.Server
	status atomic.Int32
	body   atomic.Value // string
	calls  chan *http.Request
}

func newMediaManagerServer(t *testing.T, body string) *mediaManagerServer {
	t.Helper()
	s := &mediaManagerServer{calls: make(chan *http.Request, 16)}
	s.status.Store(http.StatusOK)
	s.body.Store(body)
	s.Server = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		select {
		case s.calls <- r:
		default:
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(int(s.status.Load()))
		_, _ = w.Write([]byte(s.body.Load().(string)))
	}))
	t.Cleanup(s.Close)
	return s
}

func newTestMediaManager(t *testing.T, baseURL string) (*MediaManagerActive, *time.Time) {
	t.Helper()
	m, err := NewMediaManagerActive(baseURL, " key-1 ")
	if err != nil {
		t.Fatalf("NewMediaManagerActive: %v", err)
	}
	now := time.Date(2026, 12, 13, 12, 0, 0, 0, time.UTC)
	m.now = func() time.Time { return now }
	return m, &now
}

const activeListBody = `{"requests":[
	{"mediaType":"movie","tmdbId":603,"status":"PENDING"},
	{"mediaType":"tv","tmdbId":1399,"status":"COMPLETED"},
	{"mediaType":"movie","tmdbId":604,"status":"REQUESTED"},
	{"mediaType":"tv","tmdbId":1400,"status":"NEEDS_TVDBID"},
	{"mediaType":"music","tmdbId":5,"status":"PENDING"},
	{"mediaType":"movie","tmdbId":0,"status":"PENDING"}
]}`

func TestMediaManagerActiveFetchesTheList(t *testing.T) {
	srv := newMediaManagerServer(t, activeListBody)
	m, _ := newTestMediaManager(t, srv.URL+"/mm/")

	m.Refresh(context.Background())

	got := <-srv.calls
	if got.URL.Path != "/mm/api/v1/silo/requests/active" {
		t.Fatalf("path = %q, want the active list under the base path", got.URL.Path)
	}
	if auth := got.Header.Get("Authorization"); auth != "Bearer key-1" {
		t.Fatalf("Authorization = %q, want the trimmed key as a bearer token", auth)
	}
	for _, tc := range []struct {
		mediaType MediaType
		tmdbID    int
		want      ExternalRequest
	}{
		{MediaTypeMovie, 603, ExternalRequest{Active: true, Status: StatusQueued}},
		{MediaTypeSeries, 1399, ExternalRequest{Active: true, Status: StatusDownloading}},
		{MediaTypeMovie, 604, ExternalRequest{Active: true, Status: StatusDownloading}},
		{MediaTypeSeries, 1400, ExternalRequest{Active: true, Status: StatusQueued}},
		// tv maps to series only; the same id as a movie is another title.
		{MediaTypeMovie, 1399, ExternalRequest{}},
		{MediaTypeMovie, 5, ExternalRequest{}},
		{MediaTypeMovie, 0, ExternalRequest{}},
	} {
		if got := m.ActiveRequest(tc.mediaType, tc.tmdbID); got != tc.want {
			t.Errorf("ActiveRequest(%s, %d) = %+v, want %+v", tc.mediaType, tc.tmdbID, got, tc.want)
		}
	}
}

// A failed fetch keeps the last good list until it is stale; then Silo
// behaves as if Media Manager weren't configured.
func TestMediaManagerActiveFallsBackWhenUnreachable(t *testing.T) {
	srv := newMediaManagerServer(t, activeListBody)
	m, now := newTestMediaManager(t, srv.URL)

	if got := m.ActiveRequest(MediaTypeMovie, 603); got.Active {
		t.Fatalf("before any fetch: %+v, want inactive", got)
	}
	m.Refresh(context.Background())
	if !m.ActiveRequest(MediaTypeMovie, 603).Active {
		t.Fatal("after a good fetch: want 603 active")
	}

	for _, fail := range []struct {
		name   string
		status int
		body   string
	}{
		{"server error", http.StatusInternalServerError, `{"error":{"code":"INTERNAL_ERROR"}}`},
		{"unauthorized", http.StatusUnauthorized, `{"error":"Unauthorized"}`},
		{"bare array", http.StatusOK, `[{"mediaType":"movie","tmdbId":1,"status":"PENDING"}]`},
		{"no requests field", http.StatusOK, `{}`},
		{"not json", http.StatusOK, `<html>`},
	} {
		srv.status.Store(int32(fail.status))
		srv.body.Store(fail.body)
		m.Refresh(context.Background())
		if !m.ActiveRequest(MediaTypeMovie, 603).Active {
			t.Fatalf("%s: the last good list was dropped before it went stale", fail.name)
		}
		if m.ActiveRequest(MediaTypeMovie, 1).Active {
			t.Fatalf("%s: a failed response was used", fail.name)
		}
	}

	*now = now.Add(mediaManagerStaleAfter + time.Second)
	if got := m.ActiveRequest(MediaTypeMovie, 603); got.Active {
		t.Fatalf("stale list still used: %+v", got)
	}

	// Unreachable: the server is gone.
	srv.Close()
	m.Refresh(context.Background())
	if got := m.ActiveRequest(MediaTypeMovie, 603); got.Active {
		t.Fatalf("unreachable: %+v, want inactive", got)
	}
}

// An empty list is a good answer: it clears titles that are no longer active.
func TestMediaManagerActiveEmptyListClears(t *testing.T) {
	srv := newMediaManagerServer(t, activeListBody)
	m, _ := newTestMediaManager(t, srv.URL)
	m.Refresh(context.Background())
	srv.body.Store(`{"requests":[]}`)
	m.Refresh(context.Background())
	if m.ActiveRequest(MediaTypeMovie, 603).Active {
		t.Fatal("603 still active after an empty list")
	}
}

func TestMediaManagerActiveRunPollsUntilCancelled(t *testing.T) {
	srv := newMediaManagerServer(t, activeListBody)
	m, _ := newTestMediaManager(t, srv.URL)
	m.interval = time.Millisecond

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		m.Run(ctx)
		close(done)
	}()
	for range 2 {
		select {
		case <-srv.calls:
		case <-time.After(10 * time.Second):
			t.Fatal("Run did not poll")
		}
	}
	cancel()
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatal("Run did not return after cancel")
	}
	if !m.ActiveRequest(MediaTypeMovie, 603).Active {
		t.Fatal("Run's fetch was not kept")
	}
}

func TestNewMediaManagerActiveRejectsBadSettings(t *testing.T) {
	for _, tc := range []struct{ url, key string }{
		{"https://mm.example", ""},
		{"https://mm.example", "   "},
		{"", "key"},
		{"mm.example", "key"},
		{"ftp://mm.example", "key"},
		{"https://user:pass@mm.example", "key"},
		{"https://mm.example/?a=b", "key"},
	} {
		if _, err := NewMediaManagerActive(tc.url, tc.key); err == nil {
			t.Errorf("NewMediaManagerActive(%q, %q) succeeded, want an error", tc.url, tc.key)
		}
	}
}

type staticExternal map[int]ExternalRequest

func (s staticExternal) ActiveRequest(_ MediaType, tmdbID int) ExternalRequest { return s[tmdbID] }

func TestRequestStateForExternalRequest(t *testing.T) {
	open := EffectivePolicy{RequestsEnabled: true, Unlimited: true}
	ext := ExternalRequest{Active: true, Status: StatusDownloading}
	own := &Request{ID: "req-1", Status: StatusPending, Outcome: OutcomeActive, RequestedByUserID: 1}

	got := requestStateFor(testViewer(1), open, false, nil, ext)
	want := RequestState{Status: StatusDownloading, Requestable: false, Reason: ReasonRequestedElsewhere, State: StateProcessing}
	if got != want {
		t.Fatalf("external only: %+v, want %+v", got, want)
	}

	// Silo's own request wins: it carries the id and its own state.
	if got := requestStateFor(testViewer(1), open, false, own, ext); got.RequestID != "req-1" || got.Reason != "already_requested" || got.State != StatePending {
		t.Fatalf("own request: %+v, want Silo's request", got)
	}
	// A title in the library is available, whatever Media Manager lists.
	if got := requestStateFor(testViewer(1), open, true, nil, ext); got.Reason != "already_available" || got.Status != "" {
		t.Fatalf("available: %+v, want already_available", got)
	}
	// Not active in Media Manager: normal behavior.
	if got := requestStateFor(testViewer(1), open, false, nil, ExternalRequest{}); !got.Requestable || got.Reason != "" {
		t.Fatalf("not external: %+v, want requestable", got)
	}
	// It is processing even for a viewer who couldn't request it.
	for _, policy := range []EffectivePolicy{
		{RequestsEnabled: false},
		{RequestsEnabled: true, Blocked: true},
		{RequestsEnabled: true, MaxRequests: 1, Used: 1},
	} {
		if got := requestStateFor(testViewer(1), policy, false, nil, ext); got != want {
			t.Fatalf("policy %+v: %+v, want %+v", policy, got, want)
		}
	}
}

// The service reads the configured source on its user surfaces, and without
// one every title keeps its normal state.
func TestSearchShowsMediaManagerRequestsAsProcessing(t *testing.T) {
	store := newFakeStore()
	store.settings.RequestsEnabled = true
	tmdbClient := &fakeTMDBClient{page: &tmdb.MediaPage{
		Page: 1, TotalPages: 1, TotalResults: 2,
		Results: []tmdb.MediaResult{
			{ID: 603, MediaType: "movie", Title: "The Matrix"},
			{ID: 604, MediaType: "movie", Title: "The Matrix Reloaded"},
		},
	}}
	service := newTestServiceWithTMDB(store, tmdbClient)

	search := func() []MediaResult {
		t.Helper()
		page, err := service.Search(context.Background(), testViewer(1), "matrix", MediaTypeMovie, 1)
		if err != nil {
			t.Fatalf("Search: %v", err)
		}
		return page.Results
	}
	for _, r := range search() {
		if !r.Request.Requestable {
			t.Fatalf("no source configured: %d = %+v, want requestable", r.TMDBID, r.Request)
		}
	}

	service.SetExternalActiveTitles(staticExternal{603: {Active: true, Status: StatusQueued}})
	results := search()
	if s := results[0].Request; s.Requestable || s.Reason != ReasonRequestedElsewhere || s.State != StateProcessing || s.Status != StatusQueued || s.RequestID != "" {
		t.Fatalf("603 = %+v, want processing from Media Manager", s)
	}
	if s := results[1].Request; !s.Requestable {
		t.Fatalf("604 = %+v, want requestable", s)
	}
}
