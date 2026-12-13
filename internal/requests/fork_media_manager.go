package requests

// Fork carry: titles Media Manager already has an active request for show as
// processing, so they can't be requested again in Silo. Media Manager keeps
// the one request per title; Silo only reads its list of active titles
// (GET /api/v1/silo/requests/active) and keeps it in memory. Nothing is
// stored, and when Media Manager isn't configured or can't be reached, request
// states are what they would be without it.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"
)

// ReasonRequestedElsewhere is the request-state reason for a title that has no
// Silo request but is active in Media Manager. It is not already_requested:
// clients offer a follow toggle for that reason, and following needs a Silo
// request.
const ReasonRequestedElsewhere = "requested_elsewhere"

// ExternalRequest is another system's active request for a title.
type ExternalRequest struct {
	Active bool
	// Status is the Silo status closest to the external request's progress:
	// downloading once it reached the download client, queued before.
	Status Status
}

// ExternalActiveTitles reports titles another system is already requesting.
type ExternalActiveTitles interface {
	ActiveRequest(mediaType MediaType, tmdbID int) ExternalRequest
}

// SetExternalActiveTitles makes titles the source reports active show as
// processing when Silo has no request of its own for them.
func (s *Service) SetExternalActiveTitles(source ExternalActiveTitles) {
	s.externalActive = source
}

func (s *Service) externalRequest(mediaType MediaType, tmdbID int) ExternalRequest {
	if s.externalActive == nil {
		return ExternalRequest{}
	}
	return s.externalActive.ActiveRequest(mediaType, tmdbID)
}

// externalRequestState is the state of a title only another system is
// requesting: processing and not requestable. There is no Silo request to
// name or follow.
func externalRequestState(ext ExternalRequest) RequestState {
	return RequestState{
		Status:      ext.Status,
		Requestable: false,
		Reason:      ReasonRequestedElsewhere,
		State:       StateProcessing,
	}
}

const (
	// MediaManagerPollInterval is how often the active list is fetched.
	MediaManagerPollInterval = time.Minute
	// mediaManagerStaleAfter is how long the last good list is used while
	// fetches fail. Past it, no title counts as active in Media Manager.
	mediaManagerStaleAfter = 5 * time.Minute
	mediaManagerTimeout    = 15 * time.Second
	mediaManagerMaxBody    = 8 << 20
	mediaManagerActivePath = "/api/v1/silo/requests/active"
)

type externalKey struct {
	mediaType MediaType
	tmdbID    int
}

// MediaManagerActive polls Media Manager's active request list and answers
// ActiveRequest from memory.
type MediaManagerActive struct {
	endpoint string
	apiKey   string
	client   *http.Client
	interval time.Duration
	now      func() time.Time

	mu        sync.RWMutex
	titles    map[externalKey]Status
	fetchedAt time.Time
	failing   bool
}

// NewMediaManagerActive validates the base URL and API key. The base URL is
// Media Manager's address, for example https://mm.example; the API key is a
// Media Manager API key, sent as a bearer token.
func NewMediaManagerActive(baseURL, apiKey string) (*MediaManagerActive, error) {
	apiKey = strings.TrimSpace(apiKey)
	if apiKey == "" {
		return nil, errors.New("media manager: API key is empty")
	}
	parsed, err := url.Parse(strings.TrimSpace(baseURL))
	if err != nil || (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Host == "" {
		return nil, errors.New("media manager: URL must be an absolute http or https URL")
	}
	if parsed.User != nil || parsed.RawQuery != "" || parsed.Fragment != "" {
		return nil, errors.New("media manager: URL must not carry credentials, a query or a fragment")
	}
	parsed.Path = strings.TrimRight(parsed.Path, "/") + mediaManagerActivePath
	parsed.RawPath = ""
	return &MediaManagerActive{
		endpoint: parsed.String(),
		apiKey:   apiKey,
		client:   &http.Client{Timeout: mediaManagerTimeout},
		interval: MediaManagerPollInterval,
		now:      time.Now,
	}, nil
}

// ActiveRequest reports whether Media Manager has an active request for the
// title, from the last list fetched within mediaManagerStaleAfter.
func (m *MediaManagerActive) ActiveRequest(mediaType MediaType, tmdbID int) ExternalRequest {
	m.mu.RLock()
	defer m.mu.RUnlock()
	if m.titles == nil || m.now().Sub(m.fetchedAt) > mediaManagerStaleAfter {
		return ExternalRequest{}
	}
	status, ok := m.titles[externalKey{mediaType: mediaType, tmdbID: tmdbID}]
	if !ok {
		return ExternalRequest{}
	}
	return ExternalRequest{Active: true, Status: status}
}

// Run fetches the list now and then every interval until ctx ends.
func (m *MediaManagerActive) Run(ctx context.Context) {
	ticker := time.NewTicker(m.interval)
	defer ticker.Stop()
	for {
		m.Refresh(ctx)
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
	}
}

// Refresh fetches the list once. A failure keeps the previous list, which
// ActiveRequest stops using once it is stale. A failure is logged when
// fetching starts failing, and a recovery when it works again.
func (m *MediaManagerActive) Refresh(ctx context.Context) {
	titles, err := m.fetch(ctx)
	if err != nil {
		if ctx.Err() != nil {
			return
		}
		m.mu.Lock()
		first := !m.failing
		m.failing = true
		m.mu.Unlock()
		if first {
			slog.WarnContext(ctx, "requests: media manager active list fetch failed; its titles show as processing until the last list is stale",
				"component", "requests", "stale_after", mediaManagerStaleAfter.String(), "error", err)
		}
		return
	}
	m.mu.Lock()
	recovered := m.failing
	m.titles = titles
	m.fetchedAt = m.now()
	m.failing = false
	m.mu.Unlock()
	if recovered {
		slog.InfoContext(ctx, "requests: media manager active list fetch recovered", "component", "requests", "titles", len(titles))
	}
}

type mediaManagerActiveResponse struct {
	Requests *[]struct {
		MediaType string `json:"mediaType"`
		TMDBID    int    `json:"tmdbId"`
		Status    string `json:"status"`
	} `json:"requests"`
}

func (m *MediaManagerActive) fetch(ctx context.Context) (map[externalKey]Status, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, m.endpoint, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+m.apiKey)
	req.Header.Set("Accept", "application/json")
	resp, err := m.client.Do(req)
	if err != nil {
		return nil, err
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusOK {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, mediaManagerMaxBody))
		return nil, fmt.Errorf("media manager answered HTTP %d", resp.StatusCode)
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, mediaManagerMaxBody+1))
	if err != nil {
		return nil, err
	}
	if len(body) > mediaManagerMaxBody {
		return nil, fmt.Errorf("media manager active list is larger than %d bytes", mediaManagerMaxBody)
	}
	var decoded mediaManagerActiveResponse
	if err := json.Unmarshal(body, &decoded); err != nil {
		return nil, fmt.Errorf("decode media manager active list: %w", err)
	}
	if decoded.Requests == nil {
		return nil, errors.New("media manager active list has no requests field")
	}
	titles := make(map[externalKey]Status, len(*decoded.Requests))
	for _, r := range *decoded.Requests {
		var mediaType MediaType
		switch r.MediaType {
		case string(MediaTypeMovie):
			mediaType = MediaTypeMovie
		case "tv":
			mediaType = MediaTypeSeries
		default:
			continue
		}
		if r.TMDBID <= 0 {
			continue
		}
		titles[externalKey{mediaType: mediaType, tmdbID: r.TMDBID}] = mediaManagerStatus(r.Status)
	}
	return titles, nil
}

// mediaManagerStatus maps a Media Manager request status to a Silo status:
// sent to Radarr or Sonarr (COMPLETED, or the legacy REQUESTED) reads as
// downloading, anything earlier as queued.
func mediaManagerStatus(status string) Status {
	switch status {
	case "COMPLETED", "REQUESTED":
		return StatusDownloading
	default:
		return StatusQueued
	}
}
