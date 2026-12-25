package opensubtitles

import (
	"net/http"
	"net/http/httptest"
	"net/url"
	"sync/atomic"
	"testing"

	"github.com/Silo-Server/silo-server/internal/subtitles"
)

func TestLoginRefusesRedirectOffTheAPIHost(t *testing.T) {
	var otherHits atomic.Int32
	other := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		otherHits.Add(1)
		_, _ = w.Write([]byte(`{"token":"off-host","status":200}`))
	}))
	defer other.Close()
	// A 307 makes Go resend the POST body, which holds the login.
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, other.URL+r.URL.RequestURI(), http.StatusTemporaryRedirect)
	}))
	defer api.Close()

	p := New(Config{Username: "user", Password: "synthetic", BaseURL: api.URL})
	if _, err := p.Search(t.Context(), subtitles.SearchRequest{IMDbID: "tt0000001"}); err == nil {
		t.Fatal("login followed an off-host redirect")
	}
	if n := otherHits.Load(); n != 0 {
		t.Fatalf("off-host server received %d requests", n)
	}
}

func TestSearchSendsSeriesIDAsParentForEpisodes(t *testing.T) {
	var got url.Values
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		got = r.URL.Query()
		_, _ = w.Write([]byte(`{"data":[]}`))
	}))
	defer api.Close()

	tests := []struct {
		name         string
		req          subtitles.SearchRequest
		imdb, parent string
	}{
		{"episode", subtitles.SearchRequest{IMDbID: "tt0108778", Season: 5, Episode: 14}, "", "108778"},
		{"movie", subtitles.SearchRequest{IMDbID: "tt0133093"}, "133093", ""},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if _, err := New(Config{BaseURL: api.URL}).Search(t.Context(), tt.req); err != nil {
				t.Fatal(err)
			}
			if imdb, parent := got.Get("imdb_id"), got.Get("parent_imdb_id"); imdb != tt.imdb || parent != tt.parent {
				t.Fatalf("imdb_id = %q, parent_imdb_id = %q; want %q, %q", imdb, parent, tt.imdb, tt.parent)
			}
		})
	}
}
