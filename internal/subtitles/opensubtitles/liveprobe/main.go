// Command opensubtitlesprobe searches the live OpenSubtitles service through
// Silo's own provider and prints counts only.
//
// It imports internal packages, so copy it into a silo-server checkout and run
// it from the checkout root:
//
//	mkdir -p internal/subtitles/opensubtitles/liveprobe
//	cp main.go internal/subtitles/opensubtitles/liveprobe/
//	go run ./internal/subtitles/opensubtitles/liveprobe
//
// Silo ships an application API key and the provider sends it with every
// search, so no secret is needed. OPENSUBTITLES_API_KEY replaces that key when
// it is set. No account is used. Neither key is ever printed.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/Silo-Server/silo-server/internal/subtitles"
	"github.com/Silo-Server/silo-server/internal/subtitles/opensubtitles"
)

const liveBaseURL = "https://api.opensubtitles.com/api/v1"

type probe struct {
	name string
	req  subtitles.SearchRequest
}

// The IMDb ID of an episode search is the show's, as Silo's resolver sends it.
var probes = []probe{
	{"Breaking Bad S01E01", episode("Breaking Bad", "tt0903747", 1, 1, "en")},
	{"Game of Thrones S03E09", episode("Game of Thrones", "tt0944947", 3, 9, "en", "es")},
	{"Friends S05E14", episode("Friends", "tt0108778", 5, 14, "de", "fr")},
	{"The Office (US) S02E01", episode("The Office", "tt0386676", 2, 1, "it", "nl")},
	{"Dark S01E01", episode("Dark", "tt5753856", 1, 1, "de", "en")},
	{"control, movie: The Matrix", subtitles.SearchRequest{Title: "The Matrix", IMDbID: "tt0133093", Year: 1999, Languages: []string{"en"}}},
}

func episode(title, imdb string, season, number int, languages ...string) subtitles.SearchRequest {
	return subtitles.SearchRequest{Title: title, IMDbID: imdb, Season: season, Episode: number, Languages: languages}
}

// answer is the part of a search reply the probe counts.
type answer struct {
	TotalCount int `json:"total_count"`
	Data       []struct {
		Attributes struct {
			Files   []json.RawMessage `json:"files"`
			Feature struct {
				IMDbID        int `json:"imdb_id"`
				ParentIMDbID  int `json:"parent_imdb_id"`
				SeasonNumber  int `json:"season_number"`
				EpisodeNumber int `json:"episode_number"`
			} `json:"feature_details"`
		} `json:"attributes"`
	} `json:"data"`
}

// relay passes the provider's request to the live service and keeps what was
// asked and answered. The provider drops the season and episode of each
// result, so they are read here.
type relay struct {
	apiKey    string // replaces the provider's key when set
	client    *http.Client
	sent      url.Values
	redirects int
	status    int
	body      []byte
}

func (r *relay) ServeHTTP(w http.ResponseWriter, in *http.Request) {
	r.sent = in.URL.Query()
	if in.Method != http.MethodGet || in.URL.Path != "/subtitles" {
		http.Error(w, "the probe only relays searches", http.StatusBadGateway)
		return
	}
	out, err := http.NewRequestWithContext(in.Context(), http.MethodGet, liveBaseURL+"/subtitles?"+in.URL.RawQuery, nil)
	if err != nil {
		http.Error(w, "build request", http.StatusBadGateway)
		return
	}
	for _, name := range []string{"Api-Key", "User-Agent", "Accept", "Content-Type"} {
		out.Header.Set(name, in.Header.Get(name))
	}
	if r.apiKey != "" {
		out.Header.Set("Api-Key", r.apiKey)
	}
	resp, err := r.client.Do(out)
	if err != nil {
		http.Error(w, "live request failed", http.StatusBadGateway)
		return
	}
	defer resp.Body.Close()
	r.status = resp.StatusCode
	if r.body, err = io.ReadAll(io.LimitReader(resp.Body, 16<<20)); err != nil {
		http.Error(w, "read live reply", http.StatusBadGateway)
		return
	}
	w.WriteHeader(resp.StatusCode)
	_, _ = io.Copy(w, bytes.NewReader(r.body))
}

func run(p probe, apiKey string) error {
	r := &relay{apiKey: apiKey}
	// Same redirect rule as the provider's own client.
	r.client = &http.Client{Timeout: 15 * time.Second, CheckRedirect: func(req *http.Request, via []*http.Request) error {
		r.redirects++
		return subtitles.SameOriginRedirects(req, via)
	}}
	server := httptest.NewServer(r)
	defer server.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	results, err := opensubtitles.New(opensubtitles.Config{BaseURL: server.URL}).Search(ctx, p.req)

	fmt.Printf("%s\n  sent: %s\n", p.name, r.sent.Encode())
	if err != nil {
		// The error text can hold the service's reply, so only the status is shown.
		fmt.Printf("  FAILED, HTTP status %d\n", r.status)
		return errors.New("search failed")
	}
	var got answer
	if err := json.Unmarshal(r.body, &got); err != nil {
		fmt.Println("  FAILED, reply was not the expected JSON")
		return errors.New("reply not understood")
	}
	want, _ := strconv.Atoi(strings.TrimPrefix(p.req.IMDbID, "tt"))
	var rightNumber, rightTitle int
	for _, d := range got.Data {
		f := d.Attributes.Feature
		if len(d.Attributes.Files) == 0 {
			continue // the provider skips these too
		}
		if p.req.Season == 0 {
			if f.IMDbID == want {
				rightTitle++
			}
			continue
		}
		if f.SeasonNumber == p.req.Season && f.EpisodeNumber == p.req.Episode {
			rightNumber++
			if f.ParentIMDbID == want {
				rightTitle++
			}
		}
	}
	fmt.Printf("  results from Silo's provider: %d (service total %d, redirects %d)\n", len(results), got.TotalCount, r.redirects)
	if p.req.Season == 0 {
		fmt.Printf("  for the right movie: %d\n", rightTitle)
		return nil
	}
	fmt.Printf("  for the right season and episode number: %d\n", rightNumber)
	fmt.Printf("  for the right show, season and episode: %d\n", rightTitle)
	return nil
}

func main() {
	apiKey := os.Getenv("OPENSUBTITLES_API_KEY")
	fmt.Printf("own API key set: %t\n", apiKey != "")
	failed := 0
	for i, p := range probes {
		if i > 0 {
			time.Sleep(2 * time.Second)
		}
		if run(p, apiKey) != nil {
			failed++
		}
	}
	fmt.Printf("searches: %d, failed: %d\n", len(probes), failed)
	if failed > 0 {
		os.Exit(1)
	}
}
