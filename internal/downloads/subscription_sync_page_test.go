package downloads

import (
	"context"
	"testing"

	"github.com/Silo-Server/silo-server/internal/catalog"
	"github.com/Silo-Server/silo-server/internal/models"
)

func TestLatestSeasonMonitorBeforeFirstEpisode(t *testing.T) {
	sub := Subscription{Mode: SubModeLatestSeason}
	if !sub.coversEpisode(&models.Episode{SeasonNumber: 1}) {
		t.Fatal("a monitor created before any files arrived skipped the first episode")
	}
	anchor := 2
	sub.TargetSeason = &anchor
	if sub.CoversSeason(1) || !sub.CoversSeason(2) || !sub.CoversSeason(3) {
		t.Fatal("an existing season anchor must still exclude earlier seasons")
	}
}

type syncEpisodePager struct {
	EpisodeResolver
	rows         []*models.Episode
	more         bool
	calls, limit int
}

func (p *syncEpisodePager) ListDownloadEpisodesPage(_ context.Context, _ string, _ *int, _ *catalog.EpisodePagePosition, limit int) ([]*models.Episode, bool, error) {
	p.calls++
	p.limit = limit
	return p.rows, p.more, nil
}
func (p *syncEpisodePager) ListBySeries(context.Context, string) ([]*models.Episode, error) {
	p.calls++
	return p.rows, nil
}

type syncAccess struct{ err error }

func (a *syncAccess) EnsureAccessible(context.Context, string, catalog.AccessFilter) error {
	return a.err
}

func (a *syncAccess) EnsureAccessibleIDs(_ context.Context, ids []string, _ catalog.AccessFilter) (map[string]bool, error) {
	if a.err != nil {
		return nil, a.err
	}
	allowed := make(map[string]bool, len(ids))
	for _, id := range ids {
		allowed[id] = true
	}
	return allowed, nil
}
