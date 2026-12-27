package metadata

import (
	"context"
	"fmt"
	"maps"
	"os"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/Silo-Server/silo-server/internal/catalog"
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

func TestImageCacheRefreshAfterCleanupDB(t *testing.T) {
	pool := imageCacheQueueTestPool(t)
	ctx := context.Background()
	id := fmt.Sprintf("artwork-retention-%d", time.Now().UnixNano())
	t.Cleanup(func() {
		_, _ = pool.Exec(ctx, `DELETE FROM metadata_image_cache_jobs WHERE target_content_id = $1`, id)
		_, _ = pool.Exec(ctx, `DELETE FROM media_items WHERE content_id = $1`, id)
	})
	exec := func(query string) {
		t.Helper()
		if _, err := pool.Exec(ctx, query, id); err != nil {
			t.Fatal(err)
		}
	}
	items := catalog.NewItemRepository(pool)
	jobs := NewImageCacheJobRepository(pool)
	service := &MetadataService{}
	service.SetAutoCacheImages(true)
	service.SetImageCacheJobEnqueuer(jobs)

	// Observe what a worker would actually fetch for this title.
	refresh := func(ctx context.Context) map[string]string {
		t.Helper()
		item, err := items.GetByID(ctx, id)
		if err != nil {
			t.Fatal(err)
		}
		if err := service.enqueueItemImages(ctx, item, nil, nil); err != nil {
			t.Fatal(err)
		}
		claimed, err := jobs.claimDueForTarget(ctx, "worker", id, 10)
		if err != nil {
			t.Fatal(err)
		}
		sources := make(map[string]string)
		for _, job := range claimed {
			sources[job.ImageType] = job.SourcePath
			if err := jobs.MarkSucceeded(ctx, job.ID, "worker"); err != nil {
				t.Fatal(err)
			}
		}
		return sources
	}

	exec(`INSERT INTO media_items (content_id, type, title,
			poster_source_path, backdrop_source_path, logo_source_path, banner_source_path)
		VALUES ($1, 'movie', $1, 'tmdb://poster/old.jpg', 'tmdb://backdrop/a.jpg',
			'file:///media/Movie/logo.png?v=10-20', 'file:///media/Movie/banner.jpg?v=30-40')`)
	if got := refresh(ctx); len(got) != 4 {
		t.Fatalf("initial refresh queued %v, want all four images", got)
	}

	// The movie still shows three stored images. Its banner was removed.
	exec(`UPDATE media_items SET poster_path = 'cached/poster.webp', backdrop_path = 'cached/backdrop.webp',
		logo_path = 'cached/logo.webp', banner_source_path = '' WHERE content_id = $1`)
	exec(`UPDATE metadata_image_cache_jobs SET completed_at = NOW() - interval '31 days',
		updated_at = NOW() - interval '31 days' WHERE target_content_id = $1`)
	if _, err := jobs.DeleteSucceededBefore(ctx, time.Now().Add(-30*24*time.Hour), 1000); err != nil {
		t.Fatal(err)
	}
	var obsolete bool
	if err := pool.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM metadata_image_cache_jobs
		WHERE target_content_id = $1 AND image_type = 'banner')`, id).Scan(&obsolete); err != nil {
		t.Fatal(err)
	}
	if obsolete {
		t.Error("cleanup kept the removed banner's job")
	}
	if got := refresh(ctx); len(got) != 0 {
		t.Fatalf("refresh after cleanup queued unchanged artwork: %v", got)
	}
	reread := map[string]string{ImageCacheImageLogo: "file:///media/Movie/logo.png?v=10-20"}
	if got := refresh(WithExplicitReread(ctx)); !maps.Equal(got, reread) {
		t.Fatalf("explicit reread queued %v, want only the local logo", got)
	}

	exec(`UPDATE media_items SET poster_source_path = 'tmdb://poster/new.jpg',
		backdrop_path = backdrop_source_path WHERE content_id = $1`)
	changed := map[string]string{
		ImageCacheImagePoster:   "tmdb://poster/new.jpg",
		ImageCacheImageBackdrop: "tmdb://backdrop/a.jpg",
	}
	if got := refresh(ctx); !maps.Equal(got, changed) {
		t.Fatalf("refresh queued %v, want the new poster and missing backdrop", got)
	}
}
