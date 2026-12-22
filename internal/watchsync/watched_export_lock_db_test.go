package watchsync

import (
	"context"
	"slices"
	"sync"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/Silo-Server/silo-server/internal/userdb"
	"github.com/Silo-Server/silo-server/internal/userstore"
)

// sentPlaysExporter accepts every play and records its history ID. onSend runs
// before a call answers, while its plays are still pending.
type sentPlaysExporter struct {
	watchedExporterStub
	sent   *[]string
	onSend func()
}

func (sentPlaysExporter) AuthMethod() string { return AuthMethodAPIKey }

func (p sentPlaysExporter) ExportHistory(_ context.Context, _ ServerConfig, _ Connection, plays []LocalPlay) (ExportResult, error) {
	if p.onSend != nil {
		p.onSend()
	}
	result, err := sendAllPlays(0, plays)
	*p.sent = append(*p.sent, result.Sent...)
	return result, err
}

// enableWatchedExport turns on conn's watched export. Saving the connection
// again would keep the stored setting, as reconnecting an account does.
func enableWatchedExport(t *testing.T, repo *PostgresRepository, conn Connection) Connection {
	t.Helper()
	if _, err := repo.pool.Exec(t.Context(), `UPDATE watch_provider_connections SET export_watched_enabled = true WHERE id = $1::uuid`, conn.ID); err != nil {
		t.Fatal(err)
	}
	saved, ok, err := repo.GetConnectionByID(t.Context(), conn.ID)
	if err != nil || !ok {
		t.Fatalf("connection %s: found %v, err %v", conn.ID, ok, err)
	}
	return saved
}

// Every API server runs the scheduled sync. While one sends a connection's
// history, another leaves it alone instead of sending the same plays again,
// and sends later plays once the first has finished.
func TestScheduledSyncsSendAPlayOnceDB(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), time.Minute)
	defer cancel()
	repo, conn, now := newSyncStateTestConnection(t)
	conn = enableWatchedExport(t, repo, conn)
	db := openUserDB(t)
	addPlay := func(id string, watchedAt time.Time) {
		t.Helper()
		if err := userdb.AddHistory(db, userstore.WatchHistoryEntry{
			ID: id, ProfileID: conn.ProfileID, MediaItemID: testMovieMediaID,
			WatchedAt: watchedAt.Format(time.RFC3339), DurationSeconds: 7200, Completed: true,
			Source:   userstore.WatchHistorySourcePlayback,
			Identity: userstore.WatchIdentity{StableType: "movie", ProviderIDs: map[string]string{"tmdb": "603"}},
		}); err != nil {
			t.Fatal(err)
		}
	}
	store := staticStoreProvider{store: userdb.NewSQLiteUserStore(db)}
	addPlay("play-1", now.Add(-48*time.Hour))

	sending, answer, firstDone := make(chan struct{}), make(chan struct{}), make(chan struct{})
	release := sync.OnceFunc(func() { close(answer) })
	var firstSent, secondSent []string
	first := NewService(repo, registryWith(t, sentPlaysExporter{sent: &firstSent, onSend: func() {
		close(sending)
		<-answer
	}})).WithUserStoreProvider(store)
	// A repository of its own shares only the database, as another server does.
	second := NewService(NewPostgresRepository(repo.pool, repo.cipher), registryWith(t, sentPlaysExporter{sent: &secondSent})).
		WithUserStoreProvider(store)

	var firstErr error
	go func() {
		defer close(firstDone)
		firstErr = first.SyncConnection(ctx, conn, "scheduled")
	}()
	t.Cleanup(func() {
		release()
		<-firstDone
	})
	select {
	case <-sending:
	case <-firstDone:
		t.Fatalf("the first sync sent nothing: %v", firstErr)
	}

	if err := second.SyncConnection(ctx, conn, "scheduled"); err != nil {
		t.Fatal(err)
	}
	if len(secondSent) != 0 {
		t.Fatalf("a second server sent %v while the first was sending it", secondSent)
	}
	release()
	<-firstDone
	if firstErr != nil || !slices.Equal(firstSent, []string{"play-1"}) {
		t.Fatalf("first server sent %v, err %v; want play-1", firstSent, firstErr)
	}

	addPlay("play-2", now.Add(-24*time.Hour))
	if err := second.SyncConnection(ctx, conn, "scheduled"); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(secondSent, []string{"play-2"}) {
		t.Fatalf("second server sent %v after the first finished, want only play-2", secondSent)
	}
}

// Exports of other connections can use all of a server's lock sessions. A sync
// near its deadline (a manual one has one) then skips only its export: waiting
// would use up the time its other flows need and fail the run.
func TestSyncSkipsExportWhenLockSessionsAreBusyDB(t *testing.T) {
	base, conn, now := newSyncStateTestConnection(t)
	conn = enableWatchedExport(t, base, conn)
	cfg := base.pool.Config()
	cfg.MaxConns = 1 // one connection allows one lock session
	pool, err := pgxpool.NewWithConfig(t.Context(), cfg)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(pool.Close)
	repo := NewPostgresRepository(pool, base.cipher)
	db := openUserDB(t)
	if err := userdb.AddHistory(db, userstore.WatchHistoryEntry{
		ID: "play-1", ProfileID: conn.ProfileID, MediaItemID: testMovieMediaID,
		WatchedAt: now.Add(-48 * time.Hour).Format(time.RFC3339), DurationSeconds: 7200, Completed: true,
		Source:   userstore.WatchHistorySourcePlayback,
		Identity: userstore.WatchIdentity{StableType: "movie", ProviderIDs: map[string]string{"tmdb": "603"}},
	}); err != nil {
		t.Fatal(err)
	}
	var sent []string
	service := NewService(repo, registryWith(t, sentPlaysExporter{sent: &sent})).
		WithUserStoreProvider(staticStoreProvider{store: userdb.NewSQLiteUserStore(db)})

	held, err := repo.WithWatchedExportLock(t.Context(), "another connection", func(ctx context.Context) error {
		ctx, cancel := context.WithTimeout(ctx, exportDrainReserve/2)
		defer cancel()
		return service.SyncConnection(ctx, conn, "scheduled")
	})
	if err != nil || !held {
		t.Fatalf("sync with every lock session in use: held %v, err %v", held, err)
	}
	if len(sent) != 0 {
		t.Fatalf("sent %v without the connection's lock", sent)
	}
	runs, err := repo.ListSyncRuns(t.Context(), conn.ID, 1)
	if err != nil || len(runs) != 1 || runs[0].Status != string(SyncRunStatusSuccess) || runs[0].Warning == "" {
		t.Fatalf("sync runs = %+v, err %v; want a success that warns of the skipped export", runs, err)
	}

	if err := service.SyncConnection(t.Context(), conn, "scheduled"); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(sent, []string{"play-1"}) {
		t.Fatalf("next sync sent %v, want play-1", sent)
	}
}
