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
	crew := raw.Crew
	if client, ok := s.tmdb.(TMDBSeriesCrewClient); ok && mediaType == MediaTypeSeries {
		wholeRun, err := client.GetSeriesCrew(ctx, raw.ID)
		if err != nil && ctx.Err() == nil {
			slog.WarnContext(ctx, "requests: series crew read failed; showing the latest season's crew", "component", "requests", "tmdb_id", raw.ID, "err", err)
		}
		if err == nil && len(wholeRun) > 0 {
			crew = nil
			for _, member := range raw.Crew {
				if member.Job == tmdb.CrewJobCreator {
					crew = append(crew, member)
				}
			}
			crew = append(crew, wholeRun...)
		}
	}
	var out []MediaCrewMember
	for _, member := range crew {
		out = append(out, MediaCrewMember(member))
	}
	return out
}
