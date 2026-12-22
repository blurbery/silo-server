package tmdb

import (
	"context"
	"net/http"
	"slices"
	"sync/atomic"
	"testing"
)

// The detail lists a title's crew as people. A series' creators come first,
// and its directors and writers here are only the latest season's.
func TestGetMediaDetailCrew(t *testing.T) {
	tests := []struct {
		name      string
		mediaType string
		body      string
		want      []MediaCrewMember
	}{
		{
			name:      "movie lists directors then writers",
			mediaType: "movie",
			// A movie ignores created_by, a series field.
			body: `{"id": 1, "created_by": [{"id": 10, "name": "Show Creator"}], "credits": {"cast": [], "crew": [
				{"id": 30, "name": "Editor", "job": "Editor"},
				{"id": 31, "name": "Film Director", "job": "Screenplay", "profile_path": "/director.jpg"},
				{"id": 31, "name": "Film Director", "job": "Director", "profile_path": "/director.jpg"},
				{"id": 31, "name": "Film Director", "job": "Story", "profile_path": "/director.jpg"},
				{"id": 32, "name": "Novelist", "job": "Novel"}
			]}}`,
			want: []MediaCrewMember{
				{Name: "Film Director", Job: "Director", ProfilePath: "/director.jpg"},
				{Name: "Film Director", Job: "Screenplay", ProfilePath: "/director.jpg"},
			},
		},
		{
			name:      "series lists creators then its latest season's crew",
			mediaType: "series",
			body: `{"id": 1, "created_by": [{"id": 10, "name": "Show Creator", "profile_path": "/creator.jpg"}],
				"credits": {"cast": [], "crew": [{"id": 25, "name": "Season Director", "job": "Director", "profile_path": "/season.jpg"}]}}`,
			want: []MediaCrewMember{
				{Name: "Show Creator", Job: CrewJobCreator, ProfilePath: "/creator.jpg"},
				{Name: "Season Director", Job: "Director", ProfilePath: "/season.jpg"},
			},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			client := newTestClient(t, func(w http.ResponseWriter, _ *http.Request) {
				_, _ = w.Write([]byte(tt.body))
			})
			detail, err := client.GetMediaDetail(context.Background(), tt.mediaType, 1)
			if err != nil {
				t.Fatalf("GetMediaDetail: %v", err)
			}
			if !slices.Equal(detail.Crew, tt.want) {
				t.Errorf("crew = %+v, want %+v", detail.Crew, tt.want)
			}
		})
	}
}

// A series' whole-run crew is ordered by episode count within each group, and
// reading it after the cast must not ask TMDB for the credits again.
func TestGetSeriesCrewSharesTheCastFetch(t *testing.T) {
	var requests atomic.Int32
	client := newTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		requests.Add(1)
		if r.URL.Path != "/tv/1/aggregate_credits" {
			t.Errorf("unexpected request for %s", r.URL.Path)
		}
		_, _ = w.Write([]byte(`{"cast": [` + castAggregateEntries + `], "crew": [
			{"id": 20, "name": "Occasional Director", "jobs": [{"job": "Director", "episode_count": 2}]},
			{"id": 21, "name": "Regular Director", "profile_path": "/regular.jpg", "jobs": [{"job": "Director", "episode_count": 300}]},
			{"id": 22, "name": "Head Writer", "jobs": [{"job": "Story", "episode_count": 5}, {"job": "Writer", "episode_count": 400}]},
			{"id": 23, "name": "Producer", "jobs": [{"job": "Executive Producer", "episode_count": 999}]},
			{"id": 24, "name": "Source Author", "jobs": [{"job": "Novel", "episode_count": 999}]}
		]}`))
	})
	cast, err := client.GetSeriesCast(context.Background(), 1)
	if err != nil || len(cast) == 0 {
		t.Fatalf("GetSeriesCast = %+v, %v", cast, err)
	}
	crew, err := client.GetSeriesCrew(context.Background(), 1)
	if err != nil {
		t.Fatalf("GetSeriesCrew: %v", err)
	}
	want := []MediaCrewMember{
		{Name: "Regular Director", Job: "Director", ProfilePath: "/regular.jpg"},
		{Name: "Occasional Director", Job: "Director"},
		{Name: "Head Writer", Job: "Writer"},
	}
	if !slices.Equal(crew, want) {
		t.Errorf("crew = %+v, want %+v", crew, want)
	}
	if got := requests.Load(); got != 1 {
		t.Errorf("TMDB requests = %d, want 1", got)
	}
}
