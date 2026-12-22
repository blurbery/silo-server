package requests

import (
	"context"
	"log/slog"

	"github.com/Silo-Server/silo-server/internal/metadata/tmdb"
)

// Fork carry: the title detail's crew, as people with photos.

// TMDBSeriesCrewClient returns a series' directors and writers across its
// whole run. Detected by type assertion on the service's TMDBClient, like
// TMDBSeriesCastClient, whose fetch it shares.
type TMDBSeriesCrewClient interface {
	GetSeriesCrew(ctx context.Context, id int) ([]tmdb.MediaCrewMember, error)
}

// detailCrew returns a title's crew. TMDB's plain credits list only a series'
// latest season, so a series takes its directors and writers from the whole
// run when that is available and keeps its creators either way. Call it after
// seriesCast, which has then already fetched the credits.
func (s *Service) detailCrew(ctx context.Context, mediaType MediaType, raw *tmdb.MediaDetail) []MediaCrewMember {
	var wholeRun []tmdb.MediaCrewMember
	if mediaType == MediaTypeSeries {
		wholeRun = s.seriesCrew(ctx, raw.ID)
	}
	var out []MediaCrewMember
	for _, member := range raw.Crew {
		if len(wholeRun) == 0 || member.Job == tmdb.CrewJobCreator {
			out = append(out, MediaCrewMember(member))
		}
	}
	for _, member := range wholeRun {
		out = append(out, MediaCrewMember(member))
	}
	return out
}

// seriesCrew returns a series' whole-run directors and writers, or nil when
// the TMDB client cannot supply them.
func (s *Service) seriesCrew(ctx context.Context, tmdbID int) []tmdb.MediaCrewMember {
	client, ok := s.tmdb.(TMDBSeriesCrewClient)
	if !ok {
		return nil
	}
	crew, err := client.GetSeriesCrew(ctx, tmdbID)
	if err != nil {
		if ctx.Err() == nil {
			slog.WarnContext(ctx, "requests: series crew read failed; showing the latest season's crew", "component", "requests", "tmdb_id", tmdbID, "err", err)
		}
		return nil
	}
	return crew
}
