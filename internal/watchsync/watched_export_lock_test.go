package watchsync

import (
	"context"
	"errors"
	"testing"
	"testing/synctest"
	"time"
)

func (*serviceFakeRepo) WithWatchedExportLock(ctx context.Context, _ string, fn func(context.Context) error) (bool, error) {
	return true, fn(ctx)
}

// The wait for a lock session ends at the fixed cap, and early enough to leave
// a run with a deadline the time its later flows need.
func TestWaitForLockSessionIsBounded(t *testing.T) {
	const limit = time.Minute
	for name, tc := range map[string]struct {
		budget time.Duration // the run's deadline; zero for none
		freed  time.Duration // when the session in use is freed; zero for never
		waited time.Duration
		want   error
	}{
		"freed in time":             {freed: 20 * time.Second, waited: 20 * time.Second},
		"cap without a deadline":    {waited: limit, want: errLockSessionsBusy},
		"reserve before a deadline": {budget: exportDrainReserve + 10*time.Second, waited: 10 * time.Second, want: errLockSessionsBusy},
		"already in the reserve":    {budget: exportDrainReserve / 2, want: errLockSessionsBusy},
	} {
		t.Run(name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				ctx := t.Context()
				if tc.budget > 0 {
					var cancel context.CancelFunc
					ctx, cancel = context.WithTimeout(ctx, tc.budget)
					defer cancel()
				}
				sessions := make(chan struct{}, 1)
				sessions <- struct{}{}
				if tc.freed > 0 {
					time.AfterFunc(tc.freed, func() { <-sessions })
				}
				start := time.Now()
				err := waitForLockSession(ctx, sessions, limit)
				if waited := time.Since(start); !errors.Is(err, tc.want) || waited != tc.waited {
					t.Fatalf("waited %v, err %v; want %v, %v", waited, err, tc.waited, tc.want)
				}
			})
		})
	}
}

// changedWhileWaitingRepo saves changed as the connection while a run waits
// for the export lock.
type changedWhileWaitingRepo struct {
	*serviceFakeRepo
	changed Connection
}

func (r changedWhileWaitingRepo) WithWatchedExportLock(ctx context.Context, _ string, fn func(context.Context) error) (bool, error) {
	r.withConnection(r.changed)
	return true, fn(ctx)
}

// A user who turns export off or switches account while a run waits for the
// lock must not have history sent under the settings the run started with.
func TestSyncReadsTheConnectionUnderTheExportLock(t *testing.T) {
	for name, change := range map[string]func(*Connection){
		"export turned off": func(conn *Connection) { conn.ExportWatchedEnabled = false },
		"account switched":  func(conn *Connection) { conn.ProviderAccountID = "another-account" },
	} {
		t.Run(name, func(t *testing.T) {
			drained, repo, _ := newDrainService(t, 1)
			conn := drainConn
			conn.AccessToken = "token"
			conn.ProviderAccountID = testProviderAccountID
			conn.ExportWatchedEnabled = true
			repo.withConnection(conn)
			changed := conn
			change(&changed)
			var sent []string
			service := NewService(changedWhileWaitingRepo{repo, changed}, registryWith(t, sentPlaysExporter{sent: &sent})).
				WithUserStoreProvider(drained.storeProvider)

			if err := service.SyncConnection(t.Context(), conn, "scheduled"); err != nil {
				t.Fatal(err)
			}
			if len(sent) != 0 {
				t.Fatalf("sent %v under the old settings", sent)
			}
		})
	}
}
