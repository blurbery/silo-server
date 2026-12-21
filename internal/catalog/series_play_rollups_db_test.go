package catalog

import (
	"context"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/Silo-Server/silo-server/internal/models"
)

// TestSeriesCreditedWithEpisodePlaysDB checks the queries that judge a series
// by plays and resume points stored under its episodes: Hidden Gems, Forgotten
// Favorites, the plays sort and the in_progress rule.
func TestSeriesCreditedWithEpisodePlaysDB(t *testing.T) {
	pool := newBatchEquivTestPool(t)
	ctx := context.Background()
	prefix := fmt.Sprintf("series-plays-%d", time.Now().UnixNano())
	id := func(name string) string { return prefix + "-" + name }

	var library, userID int
	if err := pool.QueryRow(ctx, `INSERT INTO media_folders (type, name, enabled) VALUES ('mixed', $1, true) RETURNING id`, prefix).Scan(&library); err != nil {
		t.Fatalf("seed folder: %v", err)
	}
	if err := pool.QueryRow(ctx, `INSERT INTO users (username, role) VALUES ($1, 'user') RETURNING id`, prefix).Scan(&userID); err != nil {
		t.Fatalf("seed user: %v", err)
	}
	profile := id("profile")
	t.Cleanup(func() {
		batchEquivExec(t, pool, `DELETE FROM media_items WHERE content_id LIKE $1`, prefix+"%")
		batchEquivExec(t, pool, `DELETE FROM users WHERE id = $1`, userID)
		batchEquivExec(t, pool, `DELETE FROM media_folders WHERE id = $1`, library)
	})
	batchEquivExec(t, pool, `INSERT INTO user_profiles (id, user_id, name) VALUES ($1, $2, 'viewer')`, profile, userID)
	addTitle := func(name, itemType string) {
		batchEquivExec(t, pool, `INSERT INTO media_items (content_id, type, title, genres, year, tmdb_vote_average, tmdb_vote_count) VALUES ($1, $2, $3, '{}', 2000, 8.5, 1000)`, id(name), itemType, name)
		batchEquivExec(t, pool, `INSERT INTO media_item_libraries (content_id, media_folder_id) VALUES ($1, $2)`, id(name), library)
	}
	addTitle("film", "movie")
	for _, show := range []string{"binged", "cleared", "never", "sampled", "stale"} {
		addTitle(show, "series")
		for n := 1; n <= 3; n++ {
			episode := id(fmt.Sprintf("%s-e%d", show, n))
			batchEquivExec(t, pool, `INSERT INTO episodes (content_id, series_id, season_number, episode_number, title) VALUES ($1, $2, 1, $3, 'Episode')`, episode, id(show), n)
			// The third episode of sampled has lost its file.
			if show != "sampled" || n < 3 {
				batchEquivExec(t, pool, `INSERT INTO episode_libraries (episode_id, media_folder_id) VALUES ($1, $2)`, episode, library)
			}
		}
	}
	play := func(name, ago string) {
		batchEquivExec(t, pool, `INSERT INTO user_watch_history (id, user_id, profile_id, media_item_id, watched_at, completed) VALUES ($1, $2, $3, $4, NOW() - $5::text::interval, TRUE)`,
			id("play-"+name+"-"+ago), userID, profile, id(name), ago)
	}
	hide := func(name, ago string) {
		batchEquivExec(t, pool, `INSERT INTO user_history_hidden_items (user_id, profile_id, media_item_id, hidden_before) VALUES ($1, $2, $3, NOW() - $4::text::interval)`,
			userID, profile, id(name), ago)
	}
	progress := func(name string, position int, completed bool) {
		batchEquivExec(t, pool, `INSERT INTO user_watch_progress (user_id, profile_id, media_item_id, position_seconds, duration_seconds, completed, updated_at) VALUES ($1, $2, $3, $4, 3000, $5, NOW() - INTERVAL '2 hours')`,
			userID, profile, id(name), position, completed)
	}
	// Three episodes once each: three plays.
	for _, episode := range []string{"binged-e1", "binged-e2", "binged-e3"} {
		play(episode, "2 hours")
	}
	// Three plays, two of them in history: the first episode's completed
	// progress row is the latest play its history rows record, while the
	// second's history was removed before it was finished again.
	play("sampled-e1", "3 days")
	play("sampled-e1", "2 hours")
	progress("sampled-e1", 0, true)
	play("sampled-e2", "3 days")
	hide("sampled-e2", "2 days")
	progress("sampled-e2", 0, true)
	progress("sampled-e3", 600, false)
	// Marked unwatched after three plays and a resume point.
	for _, episode := range []string{"cleared-e1", "cleared-e2", "cleared-e3"} {
		play(episode, "2 hours")
		hide(episode, "1 hour")
	}
	progress("cleared-e1", 600, false)
	// Last finished an episode two years ago; part way through the next one.
	play("stale-e1", "2 years")
	progress("stale-e2", 600, false)
	play("film", "2 hours")
	progress("film", 600, false)

	names := func(items []*models.MediaItem) []string {
		got := make([]string, 0, len(items))
		for _, item := range items {
			got = append(got, strings.TrimPrefix(item.ContentID, prefix+"-"))
		}
		return got
	}
	check := func(what string, items []*models.MediaItem, err error, want ...string) {
		t.Helper()
		if err != nil {
			t.Errorf("%s: %v", what, err)
		} else if got := names(items); !slices.Equal(got, want) {
			t.Errorf("%s = %v, want %v", what, got, want)
		}
	}
	viewer := AccessFilter{AllowedLibraryIDs: []int{library}, UserID: userID, ProfileID: profile}

	// Every title rates the same, so the rows list by content ID.
	discovery := NewDiscoveryRepository(pool)
	gems := UnplayedFilter{MinRating: 7.5, MinVotes: 100, MaxPlays: 2, Limit: 10, UserID: userID, ProfileID: profile, LibraryID: &library, Filter: viewer}
	items, err := discovery.ListUnplayedHighRated(ctx, gems)
	check("hidden gems, two plays allowed", items, err, "cleared", "film", "never", "sampled", "stale")
	gems.MaxPlays = 0
	items, err = discovery.ListUnplayedHighRated(ctx, gems)
	check("hidden gems, never played", items, err, "cleared", "never")
	items, err = discovery.ListForgottenFavorites(ctx, ForgottenFavoritesFilter{LookbackDays: 365, MinVotes: 100, Limit: 10, UserID: userID, ProfileID: profile, LibraryID: &library, Filter: viewer})
	check("forgotten favorites", items, err, "cleared", "never", "stale")

	resolver := NewCatalogResolver(NewBrowseRepository(pool), NewItemRepository(pool)).
		WithUserStoreProvider(postgresCatalogStateProvider{})
	browse := func(def QueryDefinition) ([]*models.MediaItem, error) {
		def.LibraryIDs = []int{library}
		result, err := resolver.Resolve(ctx, CatalogRequest{Source: CatalogSourceQuery, Query: def, Limit: 10}, viewer)
		if err != nil {
			return nil, err
		}
		return result.Items, nil
	}
	// binged and sampled tie on three plays, and film and stale on one; ties
	// list by title.
	items, err = browse(QueryDefinition{Sort: QuerySort{Field: "plays", Order: "desc"}})
	check("plays, most first", items, err, "binged", "sampled", "film", "stale", "cleared", "never")
	items, err = browse(QueryDefinition{Sort: QuerySort{Field: "plays", Order: "asc"}})
	check("plays, fewest first", items, err, "film", "stale", "binged", "sampled", "cleared", "never")

	inProgress := func(value bool) QueryDefinition {
		return QueryDefinition{
			Groups: []QueryGroup{{Match: "all", Rules: []QueryRule{{Field: "in_progress", Op: "is", Value: value}}}},
			Sort:   QuerySort{Field: "title", Order: "asc"},
		}
	}
	items, err = browse(inProgress(true))
	check("in progress", items, err, "film", "stale")
	items, err = browse(inProgress(false))
	check("not in progress", items, err, "binged", "cleared", "never", "sampled")
	either := inProgress(true)
	either.Groups[0].Match = "any"
	either.Groups[0].Rules = append(either.Groups[0].Rules, QueryRule{Field: "title", Op: "is", Value: "never"})
	items, err = browse(either)
	check("in progress or titled never", items, err, "film", "never", "stale")
	movies := inProgress(true)
	movies.MediaScope = "movie"
	items, err = browse(movies)
	check("movies in progress", items, err, "film")
}
