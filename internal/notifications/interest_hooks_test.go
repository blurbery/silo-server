package notifications

import (
	"context"
	"database/sql"
	"testing"
	"time"

	"github.com/Silo-Server/silo-server/internal/userdb"
	"github.com/Silo-Server/silo-server/internal/userstore"
	"github.com/Silo-Server/silo-server/internal/watchstate"
)

// openUserDB opens an in-memory SQLite user database with the user schema,
// closed when the test ends.
func openUserDB(t *testing.T) *sql.DB {
	t.Helper()
	db, err := sql.Open("sqlite3", ":memory:")
	if err != nil {
		t.Fatalf("open sqlite: %v", err)
	}
	t.Cleanup(func() { _ = db.Close() })
	if err := userdb.InitSchema(db); err != nil {
		t.Fatalf("init schema: %v", err)
	}
	return db
}

type preferenceTransactionTestProvider struct {
	store userstore.UserStore
}

func (p preferenceTransactionTestProvider) ForUser(context.Context, int) (userstore.UserStore, error) {
	return p.store, nil
}

func (preferenceTransactionTestProvider) Close() error { return nil }

type atomicProgressObserver struct{ calls int }

func (o *atomicProgressObserver) HandleWatchedCompleted(context.Context, int, string, []string) {
	o.calls++
}

func TestAtomicJellycompatProgressNotifiesOnlyAfterCommit(t *testing.T) {
	db := openUserDB(t)
	if _, err := db.Exec("CREATE TRIGGER fail_atomic_progress BEFORE INSERT ON watch_progress WHEN NEW.position_seconds = 321 BEGIN SELECT RAISE(ABORT, 'forced progress failure'); END"); err != nil {
		t.Fatal(err)
	}
	store := userdb.NewSQLiteUserStore(db)
	if err := store.CreateProfile(t.Context(), userstore.Profile{ID: "profile-1", Name: "Test"}); err != nil {
		t.Fatal(err)
	}
	updater := &InterestUpdater{pending: map[interestMutation]int{}}
	wrapped := &interestTrackingStore{UserStore: store, userID: 1, updater: updater}
	observer := &atomicProgressObserver{}
	service := watchstate.NewService(preferenceTransactionTestProvider{store: wrapped}).WithCompletionObserver(observer)
	date := time.Date(2024, 1, 2, 3, 4, 5, 0, time.UTC)
	edit := userstore.JellycompatProgressEdit{MediaItemID: "item-1", PositionSeconds: 321, DurationSeconds: 600, Completed: true, EventAt: date}
	if err := service.RecordJellycompatProgress(t.Context(), 1, "profile-1", edit, new(true)); err == nil {
		t.Fatal("progress failure ignored")
	}
	if observer.calls != 0 || len(updater.pending) != 0 {
		t.Fatal("failed edit notified observers")
	}
	edit.PositionSeconds = 123
	if err := service.RecordJellycompatProgress(t.Context(), 1, "profile-1", edit, new(true)); err != nil {
		t.Fatal(err)
	}
	if observer.calls != 1 || len(updater.pending) != 1 {
		t.Fatal("committed edit did not notify observers")
	}
	clear(updater.pending)
	edit.PositionSeconds = 321
	edit.Completed = false
	if err := service.RecordJellycompatProgress(t.Context(), 1, "profile-1", edit, new(false)); err == nil {
		t.Fatal("unplayed failure ignored")
	}
	if observer.calls != 1 || len(updater.pending) != 0 {
		t.Fatal("failed unplayed edit notified observers")
	}
	progress, err := store.GetProgress(t.Context(), "profile-1", "item-1")
	if err != nil || progress == nil || !progress.Completed || progress.PositionSeconds != 123 {
		t.Fatalf("failed edit changed progress: %+v %v", progress, err)
	}
	history, err := store.ListHistory(t.Context(), "profile-1", 10, 0)
	if err != nil || len(history) != 1 {
		t.Fatalf("failed edit changed history: %+v %v", history, err)
	}
}

// TestInterestTrackingStorePreservesWatchStateCapabilities pins the optional
// watch-state capabilities through the wrapper. These are type-asserted at
// their call sites (userstore.MarkWatchedBatch, AddVisibleHistory,
// VisibleHistoryTimestamps, jellycompat's rollup), and the decorator embeds
// the UserStore *interface* — which promotes only the methods in that
// interface. A capability the decorator does not forward explicitly is
// therefore invisible in production, and the caller silently degrades to its
// slow per-item fallback with no error and no test failure.
func TestInterestTrackingStorePreservesWatchStateCapabilities(t *testing.T) {
	db, err := sql.Open("sqlite3", ":memory:")
	if err != nil {
		t.Fatalf("open sqlite: %v", err)
	}
	t.Cleanup(func() { _ = db.Close() })
	if err := userdb.InitSchema(db); err != nil {
		t.Fatalf("init schema: %v", err)
	}

	inner := userdb.NewSQLiteUserStore(db)
	provider := WrapUserStoreProvider(
		preferenceTransactionTestProvider{store: inner},
		&System{},
	)
	wrapped, err := provider.ForUser(context.Background(), 1)
	if err != nil {
		t.Fatalf("ForUser: %v", err)
	}

	// Every capability the bare store advertises must survive wrapping,
	// otherwise the wrapped store is a silent performance downgrade.
	for _, capability := range []struct {
		name string
		has  func(userstore.UserStore) bool
	}{
		{"WatchedBatchWriter", func(s userstore.UserStore) bool {
			_, ok := s.(userstore.WatchedBatchWriter)
			return ok
		}},
		{"VisibleHistoryAdder", func(s userstore.UserStore) bool {
			_, ok := s.(userstore.VisibleHistoryAdder)
			return ok
		}},
		{"HistoryVisibilityStore", func(s userstore.UserStore) bool {
			_, ok := s.(userstore.HistoryVisibilityStore)
			return ok
		}},
	} {
		if !capability.has(inner) {
			t.Fatalf("test setup: bare store does not implement %s", capability.name)
		}
		if !capability.has(wrapped) {
			t.Errorf("interest-tracking wrapper dropped %s; callers silently fall back to the per-item path",
				capability.name)
		}
	}

	// SeriesEpisodeRollupStore is the exception: it must be advertised only
	// when the backing store can actually answer it. The per-user SQLite store
	// has no catalog tables, so claiming the capability would send every
	// jellycompat series request down a fast path that can only fail and log.
	if _, ok := userstore.UserStore(inner).(userstore.SeriesEpisodeRollupStore); ok {
		t.Fatal("test setup: SQLite store unexpectedly implements SeriesEpisodeRollupStore")
	}
	if _, ok := wrapped.(userstore.SeriesEpisodeRollupStore); ok {
		t.Error("wrapper advertises SeriesEpisodeRollupStore for a store that cannot perform the rollup")
	}
	if _, ok := userstore.UserStore(inner).(userstore.SupersededEpisodeProgressStore); ok {
		t.Fatal("test setup: SQLite store unexpectedly implements SupersededEpisodeProgressStore")
	}
	if _, ok := wrapped.(userstore.SupersededEpisodeProgressStore); ok {
		t.Error("wrapper advertises SupersededEpisodeProgressStore for a store that cannot perform the exact query")
	}

	// The forwarded batch write must actually reach the backing store.
	writer, ok := wrapped.(userstore.WatchedBatchWriter)
	if !ok {
		t.Fatal("wrapper dropped WatchedBatchWriter; cannot verify pass-through")
	}
	if err := wrapped.CreateProfile(context.Background(), userstore.Profile{ID: "p1", Name: "Test"}); err != nil {
		t.Fatalf("CreateProfile: %v", err)
	}
	watchedAt := time.Date(2026, 8, 15, 12, 0, 0, 0, time.UTC).Format(time.RFC3339)
	written, err := writer.MarkWatchedBatch(context.Background(), "p1",
		[]userstore.MarkWatchedTarget{
			{MediaItemID: "ep-1", DurationSeconds: 1200},
			{MediaItemID: "ep-2", DurationSeconds: 1500},
		},
		[]userstore.WatchHistoryEntry{
			{ProfileID: "p1", MediaItemID: "ep-1", WatchedAt: watchedAt, DurationSeconds: 1200, Completed: true, Source: userstore.WatchHistorySourceManual},
			{ProfileID: "p1", MediaItemID: "ep-2", WatchedAt: watchedAt, DurationSeconds: 1500, Completed: true, Source: userstore.WatchHistorySourceManual},
		},
	)
	if err != nil {
		t.Fatalf("MarkWatchedBatch through wrapper: %v", err)
	}
	if len(written) != 2 {
		t.Fatalf("MarkWatchedBatch returned %d entries, want 2", len(written))
	}
	for _, id := range []string{"ep-1", "ep-2"} {
		progress, err := wrapped.GetProgress(context.Background(), "p1", id)
		if err != nil || progress == nil || !progress.Completed {
			t.Fatalf("GetProgress(%s) = %+v (%v), want completed", id, progress, err)
		}
	}
}

// postgresCatalogCapableStore models the production Postgres store's three
// conditional capabilities so the notification decorator cannot silently
// drop the exact Continue Watching path while preserving the others.
type postgresCatalogCapableStore struct {
	userstore.UserStore
	userstore.DeviceRegistry
	rollupCalled        bool
	seriesSeasonCalled  bool
	seasonEpisodeCalled bool
	supersededCalled    bool
}

func (s *postgresCatalogCapableStore) SeriesEpisodeWatchCounts(_ context.Context, _ string, seriesIDs []string) (map[string]userstore.SeriesWatchCounts, error) {
	s.rollupCalled = true
	counts := make(map[string]userstore.SeriesWatchCounts, len(seriesIDs))
	for _, seriesID := range seriesIDs {
		counts[seriesID] = userstore.SeriesWatchCounts{TotalEpisodes: 2, WatchedCount: 1}
	}
	return counts, nil
}

var _ userstore.SeriesEpisodeRollupStore = (*postgresCatalogCapableStore)(nil)

func (s *postgresCatalogCapableStore) SeriesSeasonWatchCounts(context.Context, string, string) (map[int]userstore.SeriesWatchCounts, error) {
	s.seriesSeasonCalled = true
	return map[int]userstore.SeriesWatchCounts{1: {TotalEpisodes: 2, WatchedCount: 1}}, nil
}

func (s *postgresCatalogCapableStore) SeasonEpisodeWatchCounts(_ context.Context, _ string, seasonIDs []string) (map[string]userstore.SeriesWatchCounts, error) {
	s.seasonEpisodeCalled = true
	counts := make(map[string]userstore.SeriesWatchCounts, len(seasonIDs))
	for _, seasonID := range seasonIDs {
		counts[seasonID] = userstore.SeriesWatchCounts{TotalEpisodes: 2, WatchedCount: 1}
	}
	return counts, nil
}

func (s *postgresCatalogCapableStore) SeriesLatestViewedAt(context.Context, string, []string) (map[string]string, error) {
	return map[string]string{}, nil
}

func (s *postgresCatalogCapableStore) SupersededEpisodeProgressIDs(_ context.Context, _ string, _ []userstore.SupersededEpisodeCandidate) (map[string]struct{}, error) {
	s.supersededCalled = true
	return map[string]struct{}{"episode-1": {}}, nil
}

// completionCapableStore records both completion entry points so the decorator
// test exercises the production capability assertion and argument forwarding.
type completionCapableStore struct {
	call func(context.Context, string, string, []string) (map[string]bool, error)
}

func (s completionCapableStore) SeriesCompletion(ctx context.Context, profileID string, ids []string) (map[string]bool, error) {
	return s.call(ctx, "series", profileID, ids)
}

func (s completionCapableStore) SeasonCompletion(ctx context.Context, profileID string, ids []string) (map[string]bool, error) {
	return s.call(ctx, "season", profileID, ids)
}

func TestInterestTrackingStorePreservesCombinedPostgresCatalogCapabilities(t *testing.T) {
	db, err := sql.Open("sqlite3", ":memory:")
	if err != nil {
		t.Fatalf("open sqlite: %v", err)
	}
	t.Cleanup(func() { _ = db.Close() })
	if err := userdb.InitSchema(db); err != nil {
		t.Fatalf("init schema: %v", err)
	}

	base := userdb.NewSQLiteUserStore(db)
	registry, ok := any(base).(userstore.DeviceRegistry)
	if !ok {
		t.Fatal("test setup: SQLite store does not implement DeviceRegistry")
	}
	catalogStore := &postgresCatalogCapableStore{UserStore: base, DeviceRegistry: registry}
	completionCalled := false
	completionStore := completionCapableStore{call: func(_ context.Context, kind, profile string, ids []string) (map[string]bool, error) {
		completionCalled = kind == "series" && profile == "p1" && len(ids) == 1 && ids[0] == "series-1"
		return map[string]bool{"series-1": true}, nil
	}}
	inner := &struct {
		*postgresCatalogCapableStore
		userstore.EpisodeParentCompletionStore
		userstore.DeviceSettingsStore
	}{catalogStore, completionStore, nil}
	provider := WrapUserStoreProvider(preferenceTransactionTestProvider{store: inner}, &System{})
	wrapped, err := provider.ForUser(context.Background(), 1)
	if err != nil {
		t.Fatalf("ForUser: %v", err)
	}

	if _, ok := wrapped.(userstore.DeviceRegistry); !ok {
		t.Error("combined wrapper dropped DeviceRegistry")
	}
	if _, ok := wrapped.(userstore.DeviceSettingsStore); !ok {
		t.Fatal("combined wrapper dropped API v2 DeviceSettingsStore")
	}
	rollup, ok := wrapped.(userstore.SeriesEpisodeRollupStore)
	if !ok {
		t.Fatal("combined wrapper dropped SeriesEpisodeRollupStore")
	}
	if _, err := rollup.SeriesEpisodeWatchCounts(context.Background(), "p1", []string{"series-1"}); err != nil {
		t.Fatalf("SeriesEpisodeWatchCounts: %v", err)
	}
	seasonCounts, err := rollup.SeriesSeasonWatchCounts(context.Background(), "p1", "series-1")
	if err != nil || !catalogStore.seriesSeasonCalled || seasonCounts[1].WatchedCount != 1 {
		t.Fatalf("series season forwarding failed: %v, %v", seasonCounts, err)
	}
	episodeCounts, err := rollup.SeasonEpisodeWatchCounts(context.Background(), "p1", []string{"season-1"})
	if err != nil || !catalogStore.seasonEpisodeCalled || episodeCounts["season-1"].WatchedCount != 1 {
		t.Fatalf("season episode forwarding failed: %v, %v", episodeCounts, err)
	}
	exact, ok := wrapped.(userstore.SupersededEpisodeProgressStore)
	if !ok {
		t.Fatal("combined wrapper dropped SupersededEpisodeProgressStore")
	}
	got, err := exact.SupersededEpisodeProgressIDs(context.Background(), "p1", []userstore.SupersededEpisodeCandidate{{
		MediaItemID: "episode-1",
		UpdatedAt:   time.Now().UTC(),
	}})
	if err != nil {
		t.Fatalf("SupersededEpisodeProgressIDs: %v", err)
	}
	if _, ok := got["episode-1"]; !ok || len(got) != 1 {
		t.Fatalf("superseded = %v, want episode-1", got)
	}
	completion, ok := wrapped.(userstore.EpisodeParentCompletionStore)
	if !ok {
		t.Fatal("combined wrapper dropped EpisodeParentCompletionStore")
	}
	completed, err := completion.SeriesCompletion(context.Background(), "p1", []string{"series-1"})
	if err != nil || !completed["series-1"] || !completionCalled {
		t.Fatalf("completion forwarding failed: %v, %v", completed, err)
	}
	if !inner.rollupCalled || !inner.supersededCalled {
		t.Fatalf("capability forwarding calls: rollup=%v superseded=%v, want both true",
			inner.rollupCalled, inner.supersededCalled)
	}
}
