package catalog

import (
	"context"
	"fmt"
	"os"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/Silo-Server/silo-server/internal/userstore/pgstore"
)

// Sizes of the seeded library and of the heavy profile, which has both a
// progress row and a finished history row for each watched episode.
const (
	benchSeries        = 25_000
	benchTouchedSeries = 6_000
	benchPageSize      = 60
	benchWarmRuns      = 5
	benchPageLimit     = time.Second
	benchRatioLimit    = 3
	// Pages faster than this are noise, so their ratio to Date Viewed is only
	// logged.
	benchRatioFloor = 50 * time.Millisecond
)

// benchSeedSQL fills the library set-based. It runs with triggers and foreign
// keys off (session_replication_role = replica), which needs a superuser.
// $LIBRARY and $USER are replaced by the seeded row's IDs.
//
//   - Series have 8 to 88 episodes, 48 on average, in seasons of 12: about
//     1.2 million episodes. One in fifty has no file.
//   - heavy watched 6,000 series spread over the catalog: every second one to
//     the end, the others about two fifths of the way with the next episode
//     part way through. That is about 200,000 finished episodes, each with a
//     progress row and a history row. It hid 2,000 of them.
//   - small watched 20 series the same way.
//   - 100 other profiles watched 300 episodes each, so that the statistics and
//     the generic plan describe an average profile far smaller than heavy.
var benchSeedSQL = []string{
	`INSERT INTO media_items (content_id, type, title, genres, year, overview, created_at)
	 SELECT 'series-tvdb-' || s, 'series', md5(s::text) || ' show', '{}', 1980 + s % 45, repeat(md5(s::text), 10), now() - s * interval '1 minute'
	 FROM generate_series(1, $SERIES) s`,
	`INSERT INTO media_item_libraries (content_id, media_folder_id)
	 SELECT 'series-tvdb-' || s, $LIBRARY FROM generate_series(1, $SERIES) s`,
	`INSERT INTO episodes (content_id, series_id, season_number, episode_number, title, overview, air_date, runtime)
	 SELECT 'episode-tvdb-' || s || '-' || (1 + (n - 1) / 12) || '-' || (1 + (n - 1) % 12), 'series-tvdb-' || s,
	        1 + (n - 1) / 12, 1 + (n - 1) % 12, 'Episode ' || n, repeat(md5((s * 100 + n)::text), 8), date '2000-01-01' + n * 7, 40
	 FROM generate_series(1, $SERIES) s CROSS JOIN LATERAL generate_series(1, 8 + (s * 37) % 81) n`,
	`INSERT INTO episode_libraries (episode_id, media_folder_id)
	 SELECT content_id, $LIBRARY FROM episodes WHERE (hashtext(content_id) & 2147483647) % 50 <> 0`,
	`CREATE TEMP TABLE bench_watched AS
	 SELECT w.profile_id, e.content_id,
	        w.ordinal % 2 = 0 OR e.rank <= ceil(e.total * 0.39) AS finished
	 FROM (
	 	SELECT 'bench-heavy' AS profile_id, k AS ordinal, 'series-tvdb-' || (k * 4) AS series_id FROM generate_series(1, $TOUCHED) k
	 	UNION ALL
	 	SELECT 'bench-small', k, 'series-tvdb-' || (k * 1000 + 1) FROM generate_series(1, 20) k
	 ) w
	 JOIN (
	 	SELECT content_id, series_id,
	 	       row_number() OVER (PARTITION BY series_id ORDER BY season_number, episode_number) AS rank,
	 	       count(*) OVER (PARTITION BY series_id) AS total
	 	FROM episodes
	 ) e ON e.series_id = w.series_id
	 WHERE w.ordinal % 2 = 0 OR e.rank <= ceil(e.total * 0.39) + 1`,
	`INSERT INTO bench_watched
	 SELECT 'bench-light-' || p, 'episode-tvdb-' || (p * 200 + k / 8) || '-1-' || (1 + k % 8), TRUE
	 FROM generate_series(1, 100) p CROSS JOIN generate_series(0, 299) k`,
	`INSERT INTO user_profiles (id, user_id, name)
	 SELECT DISTINCT profile_id, $USER, profile_id FROM bench_watched`,
	`INSERT INTO user_watch_progress (user_id, profile_id, media_item_id, position_seconds, duration_seconds, completed, updated_at)
	 SELECT $USER, profile_id, content_id, CASE WHEN finished THEN 0 ELSE 600 END, 2400, finished,
	        now() - ((hashtext(content_id) & 2147483647) % 1000000) * interval '1 minute'
	 FROM bench_watched`,
	`INSERT INTO user_watch_history (id, user_id, profile_id, media_item_id, watched_at, completed)
	 SELECT profile_id || content_id, $USER, profile_id, content_id,
	        now() - ((hashtext(content_id) & 2147483647) % 1000000) * interval '1 minute', TRUE
	 FROM bench_watched WHERE finished`,
	`INSERT INTO user_history_hidden_items (user_id, profile_id, media_item_id, hidden_before)
	 SELECT $USER, profile_id, content_id, now() FROM bench_watched
	 WHERE profile_id = 'bench-heavy' AND finished ORDER BY md5(content_id) LIMIT 2000`,
	// VACUUM sets the visibility maps index-only scans need, as autovacuum
	// does on a live server.
	`VACUUM (ANALYZE) media_items`,
	`VACUUM (ANALYZE) media_item_libraries`,
	`VACUUM (ANALYZE) episodes`,
	`VACUUM (ANALYZE) episode_libraries`,
	`VACUUM (ANALYZE) user_watch_progress`,
	`VACUUM (ANALYZE) user_watch_history`,
	`VACUUM (ANALYZE) user_history_hidden_items`,
}

// TestProgressSortBench times the progress sort of a large TV library against
// the Date Viewed and Plays sorts. It leaves its rows behind: run it against a
// disposable database.
//
//	PROGRESS_BENCH=1 go test ./internal/catalog/ -run TestProgressSortBench -v -timeout 60m
func TestProgressSortBench(t *testing.T) {
	if os.Getenv("PROGRESS_BENCH") != "1" {
		t.Skip("set PROGRESS_BENCH=1 to run the progress sort benchmark")
	}
	pool := newBatchEquivTestPool(t)
	library, userID := benchSeed(t, pool)

	for _, mode := range []string{"force_custom_plan", "force_generic_plan"} {
		// The same code runs on a pool pinned to each kind of plan, since the
		// server's cached statements can settle on either.
		cfg := pool.Config()
		cfg.ConnConfig.RuntimeParams["plan_cache_mode"] = mode
		// Silo's own pool runs with JIT off (internal/database/postgres.go).
		cfg.ConnConfig.RuntimeParams["jit"] = "off"
		pinned, err := pgxpool.NewWithConfig(t.Context(), cfg)
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(pinned.Close)
		for _, profile := range []string{"bench-heavy", "bench-small"} {
			t.Run(mode+"/"+profile, func(t *testing.T) {
				benchProfile(t, pinned, mode, AccessFilter{UserID: userID, ProfileID: profile, AllowedLibraryIDs: []int{library}}, library)
			})
		}
	}
}

func benchSeed(t *testing.T, pool *pgxpool.Pool) (library, userID int) {
	t.Helper()
	ctx := t.Context()
	if err := pool.QueryRow(ctx, `INSERT INTO media_folders (type, name, enabled) VALUES ('series', 'progress-bench', true) RETURNING id`).Scan(&library); err != nil {
		t.Fatal(err)
	}
	if err := pool.QueryRow(ctx, `INSERT INTO users (username, role) VALUES ('progress-bench', 'user') RETURNING id`).Scan(&userID); err != nil {
		t.Fatal(err)
	}
	conn, err := pool.Acquire(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Release()
	if _, err := conn.Exec(ctx, "SET session_replication_role = replica"); err != nil {
		t.Fatal(err)
	}
	defer func() { _, _ = conn.Exec(context.WithoutCancel(ctx), "RESET session_replication_role") }()
	replace := strings.NewReplacer("$LIBRARY", strconv.Itoa(library), "$USER", strconv.Itoa(userID),
		"$SERIES", strconv.Itoa(benchSeries), "$TOUCHED", strconv.Itoa(benchTouchedSeries))
	for _, sql := range benchSeedSQL {
		started := time.Now()
		tag, err := conn.Exec(ctx, replace.Replace(sql))
		if err != nil {
			t.Fatalf("%s\n%v", sql, err)
		}
		t.Logf("seed %-10s %10d rows: %.60s", time.Since(started).Round(time.Millisecond), tag.RowsAffected(), strings.TrimSpace(sql))
	}
	var episodes, progress, history int
	if err := conn.QueryRow(ctx, `SELECT (SELECT count(*) FROM episodes),
		(SELECT count(*) FROM user_watch_progress WHERE profile_id = 'bench-heavy'),
		(SELECT count(*) FROM user_watch_history WHERE profile_id = 'bench-heavy')`).Scan(&episodes, &progress, &history); err != nil {
		t.Fatal(err)
	}
	t.Logf("%d series, %d episodes; heavy profile: %d progress rows, %d history rows, %d series", benchSeries, episodes, progress, history, benchTouchedSeries)
	return library, userID
}

// benchProfile times each sort's pages for one profile, explains them, and
// holds the progress pages to the limits.
func benchProfile(t *testing.T, pool *pgxpool.Pool, mode string, access AccessFilter, library int) {
	ctx := t.Context()
	executor := &QueryExecutor{Pool: pool}
	pages := []struct {
		name  string
		index int // items before the page; the cursor is read by the jump code
		order string
	}{
		{"first page", 0, "desc"},
		{"first page ascending", 0, "asc"},
		{"page after 1800", 1800, "desc"},
		{"page after 20000", 20000, "desc"},
	}
	for _, page := range pages {
		medians := map[string]time.Duration{}
		for _, field := range []string{querySortDateViewed, querySortPlays, querySortProgress} {
			// The web app lists a TV library without a media scope.
			def := QueryDefinition{LibraryIDs: []int{library}, Sort: QuerySort{Field: field, Order: page.order}}
			after, err := executor.SeekCursor(ctx, def, access, page.index)
			if err != nil {
				t.Fatalf("%s %s: seek: %v", field, page.name, err)
			}
			var result QueryCursorPage
			medians[field] = benchMedian(t, func() error {
				var err error
				result, err = executor.PreviewCursorPage(ctx, def, access, benchPageSize, after, false)
				return err
			})
			t.Logf("%-12s %-22s median %s", field, page.name, medians[field].Round(100*time.Microsecond))
			if len(result.Items) != benchPageSize {
				t.Fatalf("%s %s returned %d items, want %d", field, page.name, len(result.Items), benchPageSize)
			}
			benchExplain(t, pool, mode, executor, def, access, after, field+" "+page.name)
			if field == querySortProgress && page.index == 0 {
				benchCards(t, pool, access, result)
			}
		}
		progress, viewed := medians[querySortProgress], medians[querySortDateViewed]
		if progress > benchPageLimit {
			t.Errorf("progress %s took %s, over the limit of %s", page.name, progress, benchPageLimit)
		}
		ratio := float64(progress) / float64(viewed)
		t.Logf("progress %s is %.2f times date viewed", page.name, ratio)
		if ratio > benchRatioLimit && progress > benchRatioFloor {
			t.Errorf("progress %s took %.1f times date viewed (%s against %s), over the limit of %d", page.name, ratio, progress, viewed, benchRatioLimit)
		}
	}
}

// benchMedian returns the median of the warm runs, after one unmeasured run.
func benchMedian(t *testing.T, run func() error) time.Duration {
	t.Helper()
	if err := run(); err != nil {
		t.Fatal(err)
	}
	times := make([]time.Duration, benchWarmRuns)
	for i := range times {
		started := time.Now()
		if err := run(); err != nil {
			t.Fatal(err)
		}
		times[i] = time.Since(started)
	}
	slices.Sort(times)
	return times[len(times)/2]
}

// benchExplain logs the plan of the page's own statement under mode.
func benchExplain(t *testing.T, pool *pgxpool.Pool, mode string, executor *QueryExecutor, def QueryDefinition, access AccessFilter, after *QueryCursor, name string) {
	t.Helper()
	ctx := t.Context()
	plan, _, _, err := executor.forCursorPage().prepareCursorPagePlan(def, access, benchPageSize, after)
	if err != nil {
		t.Fatal(err)
	}
	sql, args, err := plan.cursorSQL(after)
	if err != nil {
		t.Fatal(err)
	}
	conn, err := pool.Acquire(ctx)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Release()
	literals := make([]string, len(args))
	for i, arg := range args {
		literals[i] = benchLiteral(t, arg)
	}
	execute := "EXECUTE progress_bench"
	if len(literals) > 0 {
		execute += "(" + strings.Join(literals, ", ") + ")"
	}
	if _, err := conn.Exec(ctx, "PREPARE progress_bench AS "+sql, pgx.QueryExecModeSimpleProtocol); err != nil {
		t.Fatalf("%v\n%s", err, sql)
	}
	defer func() { _, _ = conn.Exec(context.WithoutCancel(ctx), "DEALLOCATE progress_bench") }()
	rows, err := conn.Query(ctx, "EXPLAIN (ANALYZE, BUFFERS) "+execute, pgx.QueryExecModeSimpleProtocol)
	if err != nil {
		t.Fatal(err)
	}
	lines, err := pgx.CollectRows(rows, pgx.RowTo[string])
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("EXPLAIN %s, %s, profile %s\n%s", name, mode, access.ProfileID, strings.Join(lines, "\n"))
}

// benchLiteral renders a bound argument as SQL text for EXECUTE, whose
// parameters already have the types the statement gives them.
func benchLiteral(t *testing.T, arg any) string {
	t.Helper()
	quote := func(s string) string { return "'" + strings.ReplaceAll(s, "'", "''") + "'" }
	switch value := arg.(type) {
	case int:
		return strconv.Itoa(value)
	case string:
		return quote(value)
	case *string:
		if value == nil {
			return "NULL"
		}
		return quote(*value)
	case []int:
		return quote("{" + strings.Trim(strings.ReplaceAll(fmt.Sprint(value), " ", ","), "[]") + "}")
	case []string:
		quoted := make([]string, len(value))
		for i, s := range value {
			quoted[i] = strconv.Quote(s)
		}
		return quote("{" + strings.Join(quoted, ",") + "}")
	default:
		t.Fatalf("no SQL literal for %T argument %v", arg, arg)
		return ""
	}
}

// benchCards times the lookups that give a page's cards their number, and
// checks that the last card's share is the one the page's cursor sorted by.
func benchCards(t *testing.T, pool *pgxpool.Pool, access AccessFilter, page QueryCursorPage) {
	t.Helper()
	ctx := t.Context()
	provided, err := pgstore.NewPostgresProvider(pool).ForUser(ctx, access.UserID)
	if err != nil {
		t.Fatal(err)
	}
	store := provided.(*pgstore.PostgresUserStore)
	ids := make([]string, len(page.Items))
	for i, item := range page.Items {
		ids[i] = item.ContentID
	}
	progress := benchMedian(t, func() error {
		_, err := store.SeriesEpisodeWatchCounts(ctx, access.ProfileID, ids)
		return err
	})
	plays := benchMedian(t, func() error {
		_, err := store.SeriesPlayCounts(ctx, access.ProfileID, ids)
		return err
	})
	viewed := benchMedian(t, func() error {
		_, err := store.SeriesLatestViewedAt(ctx, access.ProfileID, ids)
		return err
	})
	t.Logf("cards for %d shows: progress %s, plays %s, date viewed %s (medians)", len(ids), progress, plays, viewed)

	counts, err := store.SeriesEpisodeWatchCounts(ctx, access.ProfileID, ids)
	if err != nil {
		t.Fatal(err)
	}
	if page.Next == nil {
		t.Fatal("first page has no next page")
	}
	last := counts[ids[len(ids)-1]]
	share, started := last.ProgressRatio()
	sorted := page.Next.Keys[0].Value
	if started != (sorted != nil) {
		t.Fatalf("last card has a share: %v, but the sort has one: %v (%+v)", started, sorted != nil, last)
	}
	if started {
		if value, err := strconv.ParseFloat(*sorted, 64); err != nil || value != share {
			t.Fatalf("last card shows %v, but the sort ordered it by %s (err %v)", share, *sorted, err)
		}
	}
}
