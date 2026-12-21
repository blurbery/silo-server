package metadata

import (
	"context"
	"fmt"
	"os"
	"strconv"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func imageCacheQueueTestPool(t *testing.T) *pgxpool.Pool {
	t.Helper()
	dsn := os.Getenv("SILO_TEST_DATABASE_URL")
	if dsn == "" {
		t.Skip("SILO_TEST_DATABASE_URL is not set")
	}
	pool, err := pgxpool.New(context.Background(), dsn)
	if err != nil {
		t.Fatalf("connect test database: %v", err)
	}
	t.Cleanup(pool.Close)
	return pool
}

func readImageCacheJobState(t *testing.T, pool *pgxpool.Pool, contentID string) (string, int) {
	t.Helper()
	var status string
	var attempts int
	if err := pool.QueryRow(context.Background(), `
		SELECT status, attempt_count
		FROM metadata_image_cache_jobs
		WHERE target_type = 'item'
		  AND target_content_id = $1
		  AND image_type = 'poster'
		  AND target_language = ''
	`, contentID).Scan(&status, &attempts); err != nil {
		t.Fatalf("read job state: %v", err)
	}
	return status, attempts
}

// TestPruneKeepsJobsOfSettledArtworkDB: an old succeeded job outlives the
// retention while its target still serves the cached copy of its source, so the
// next refresh queues nothing. A job is pruned, and the artwork cached again,
// once the target moved to another source, lost its copy or is gone, and for a
// plain URL, whose bytes can change under the same name.
func TestPruneKeepsJobsOfSettledArtworkDB(t *testing.T) {
	pool := imageCacheQueueTestPool(t)
	ctx := t.Context()
	repo := NewImageCacheJobRepository(pool)
	series := fmt.Sprintf("zz-prune-settled-%d", time.Now().UnixNano())
	season, episode := series+"-s1", series+"-e1"
	const sidecar = "file:///media/Show/fanart1.jpg?v=10-20"

	exec := func(sql string, args ...any) {
		t.Helper()
		if _, err := pool.Exec(ctx, sql, args...); err != nil {
			t.Fatal(err)
		}
	}
	var personID, backdropID int64
	t.Cleanup(func() {
		bg := context.Background()
		_, _ = pool.Exec(bg, `DELETE FROM metadata_image_cache_jobs WHERE series_id = $1`, series)
		_, _ = pool.Exec(bg, `DELETE FROM media_items WHERE content_id = $1`, series)
		_, _ = pool.Exec(bg, `DELETE FROM people WHERE id = $1`, personID)
	})
	exec(`
		INSERT INTO media_items (content_id, type, title,
			poster_source_path, poster_path, backdrop_source_path, backdrop_path,
			logo_source_path, logo_path, banner_source_path, banner_path,
			clearart_source_path, clearart_path)
		VALUES ($1, 'series', $1,
			'tmdb://poster/a.jpg', 'cached/poster.webp', 'tmdb://backdrop/new.jpg', 'cached/backdrop.webp',
			'tmdb://logo/a.png', 'tmdb://logo/a.png', 'https://image.example.test/banner.jpg', 'cached/banner.webp',
			'nfo+https://image.example.test/clearart.png', 'cached/clearart.webp')`, series)
	exec(`
		INSERT INTO media_item_localizations (content_id, language, logo_source_path, logo_path)
		VALUES ($1, 'fr', 'tmdb://logo/fr.png', 'cached/logo-fr.webp')`, series)
	exec(`
		INSERT INTO seasons (content_id, series_id, season_number, poster_source_path, poster_path, backdrop_source_path, backdrop_path)
		VALUES ($1, $2, 1, 'tvdb://season/a.jpg', 'cached/season.webp', 'tvdb://season/b.jpg', 'cached/season-backdrop.webp')`, season, series)
	exec(`
		INSERT INTO season_localizations (season_content_id, language, poster_source_path, poster_path)
		VALUES ($1, 'fr', 'tvdb://season/fr.jpg', 'cached/season-fr.webp')`, season)
	exec(`
		INSERT INTO episodes (content_id, series_id, season_id, season_number, episode_number, still_source_path, still_path)
		VALUES ($1, $2, $3, 1, 1, 'tvdb://still/a.jpg', 'cached/still.webp')`, episode, series, season)
	if err := pool.QueryRow(ctx, `
		INSERT INTO media_item_backdrops (content_id, ordinal, source_path, path)
		VALUES ($1, 1, $2, 'cached/extra.webp') RETURNING id`, series, sidecar).Scan(&backdropID); err != nil {
		t.Fatal(err)
	}
	if err := pool.QueryRow(ctx, `
		INSERT INTO people (id, name, photo_source_path, photo_path)
		VALUES ((SELECT COALESCE(MAX(id), 0) + 1 FROM people), $1, 'tmdb://profile/a.jpg', 'cached/photo.webp')
		RETURNING id`, series).Scan(&personID); err != nil {
		t.Fatal(err)
	}

	one := 1
	cases := []struct {
		name string
		kept bool
		job  EnqueueImageCacheJobInput
	}{
		{"item", true, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetItem, TargetContentID: series, ImageType: ImageCacheImagePoster, SourcePath: "tmdb://poster/a.jpg"}},
		{"item localization", true, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetItemLocalization, TargetContentID: series, TargetLanguage: "fr", ImageType: ImageCacheImageLogo, SourcePath: "tmdb://logo/fr.png"}},
		{"item backdrop", true, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetItemBackdrop, TargetContentID: strconv.FormatInt(backdropID, 10), ImageType: ImageCacheImageBackdrop, SourcePath: sidecar}},
		{"season poster", true, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetSeason, TargetContentID: season, ImageType: ImageCacheImagePoster, SourcePath: "tvdb://season/a.jpg", SeasonNumber: &one}},
		{"season backdrop", true, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetSeason, TargetContentID: season, ImageType: ImageCacheImageBackdrop, SourcePath: "tvdb://season/b.jpg", SeasonNumber: &one}},
		{"season localization", true, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetSeasonLocalization, TargetContentID: season, TargetLanguage: "fr", ImageType: ImageCacheImagePoster, SourcePath: "tvdb://season/fr.jpg", SeasonNumber: &one}},
		{"episode", true, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetEpisode, TargetContentID: episode, ImageType: ImageCacheImageStill, SourcePath: "tvdb://still/a.jpg", SeasonNumber: &one, EpisodeNumber: &one}},
		{"person", true, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetPerson, TargetContentID: strconv.FormatInt(personID, 10), ImageType: ImageCacheImageProfile, SourcePath: "tmdb://profile/a.jpg"}},
		{"source moved on", false, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetItem, TargetContentID: series, ImageType: ImageCacheImageBackdrop, SourcePath: "tmdb://backdrop/old.jpg"}},
		{"no cached copy", false, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetItem, TargetContentID: series, ImageType: ImageCacheImageLogo, SourcePath: "tmdb://logo/a.png"}},
		{"provider URL", false, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetItem, TargetContentID: series, ImageType: ImageCacheImageBanner, SourcePath: "https://image.example.test/banner.jpg"}},
		{"NFO URL", false, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetItem, TargetContentID: series, ImageType: ImageCacheImageClearArt, SourcePath: "nfo+https://image.example.test/clearart.png"}},
		{"target gone", false, EnqueueImageCacheJobInput{TargetType: ImageCacheTargetItem, TargetContentID: series + "-gone", ImageType: ImageCacheImagePoster, SourcePath: "tmdb://poster/a.jpg"}},
	}
	jobs := make([]EnqueueImageCacheJobInput, len(cases))
	pruned := 0
	for i, tc := range cases {
		jobs[i] = tc.job
		jobs[i].SeriesID = series
		if !tc.kept {
			pruned++
		}
	}
	if _, err := repo.EnqueueBatch(ctx, jobs); err != nil {
		t.Fatal(err)
	}
	// Far in the past, so the prune reads no other job in a shared database.
	before := time.Date(2001, 1, 2, 0, 0, 0, 0, time.UTC)
	exec(`UPDATE metadata_image_cache_jobs SET status = 'succeeded', completed_at = $2 WHERE series_id = $1`, series, before.Add(-time.Hour))

	if n, err := repo.DeleteSucceededBefore(ctx, before, 1000); err != nil || n != pruned {
		t.Fatalf("pruned %d jobs, %v; want %d", n, err, pruned)
	}
	// Kept jobs must leave the head of the queue, or they would fill every
	// later batch and nothing behind them would ever be pruned.
	var due int
	if err := pool.QueryRow(ctx, `SELECT count(*) FROM metadata_image_cache_jobs WHERE series_id = $1 AND completed_at < $2`, series, before).Scan(&due); err != nil || due != 0 {
		t.Fatalf("%d kept jobs are still due for a check, %v; want none", due, err)
	}

	if _, err := repo.EnqueueBatch(ctx, jobs); err != nil {
		t.Fatal(err)
	}
	for i, tc := range cases {
		var status string
		if err := pool.QueryRow(ctx, `
			SELECT status FROM metadata_image_cache_jobs
			WHERE target_type = $1 AND target_content_id = $2 AND image_type = $3 AND target_language = $4`,
			jobs[i].TargetType, jobs[i].TargetContentID, jobs[i].ImageType, jobs[i].TargetLanguage).Scan(&status); err != nil {
			t.Fatalf("%s: %v", tc.name, err)
		}
		if (status == ImageCacheStatusSucceeded) != tc.kept {
			t.Errorf("%s: job is %s after a refresh, want its copy kept: %v", tc.name, status, tc.kept)
		}
	}
}
