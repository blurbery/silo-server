package requests

import (
	"context"
	"errors"
	"slices"
	"testing"

	"github.com/Silo-Server/silo-server/internal/metadata/tmdb"
)

type crewTMDBClient struct {
	fakeTMDBClient
	crew    []tmdb.MediaCrewMember
	crewErr error
}

func (f *crewTMDBClient) GetSeriesCrew(context.Context, int) ([]tmdb.MediaCrewMember, error) {
	return f.crew, f.crewErr
}

func TestDetailCrew(t *testing.T) {
	raw := &tmdb.MediaDetail{ID: 1, Crew: []tmdb.MediaCrewMember{
		{Name: "Show Creator", Job: tmdb.CrewJobCreator},
		{Name: "Season Director", Job: "Director"},
	}}
	wholeRun := []tmdb.MediaCrewMember{{Name: "Regular Director", Job: "Director"}}
	plain := []MediaCrewMember{{Name: "Show Creator", Job: "Creator"}, {Name: "Season Director", Job: "Director"}}

	for _, tt := range []struct {
		name      string
		mediaType MediaType
		client    TMDBClient
		want      []MediaCrewMember
	}{
		{"series keeps creators and takes the whole run", MediaTypeSeries, &crewTMDBClient{crew: wholeRun},
			[]MediaCrewMember{{Name: "Show Creator", Job: "Creator"}, {Name: "Regular Director", Job: "Director"}}},
		{"series falls back when the read fails", MediaTypeSeries, &crewTMDBClient{crewErr: errors.New("tmdb: HTTP 503")}, plain},
		{"series falls back while there is no whole run", MediaTypeSeries, &crewTMDBClient{}, plain},
		{"movie keeps its own crew", MediaTypeMovie, &crewTMDBClient{crew: wholeRun}, plain},
	} {
		t.Run(tt.name, func(t *testing.T) {
			got := (&Service{tmdb: tt.client}).detailCrew(context.Background(), tt.mediaType, raw)
			if !slices.Equal(got, tt.want) {
				t.Errorf("crew = %+v, want %+v", got, tt.want)
			}
		})
	}
}
