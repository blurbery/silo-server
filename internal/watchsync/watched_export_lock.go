package watchsync

import (
	"context"
	"errors"
	"time"
)

// maxExportSessionWait bounds how long an export waits for one of this
// server's lock sessions. A scheduled sync has no deadline and goes through
// its connections one at a time, so a long wait would hold up all the others.
const maxExportSessionWait = time.Minute

// errLockSessionsBusy means other connections kept all of this server's
// sessions for a lock class in use for as long as the caller could wait. It
// says nothing about whether the caller's own lock is held.
var errLockSessionsBusy = errors.New("every lock session is in use")

// waitForLockSession takes one of sessions, waiting at most limit. It stops
// waiting exportDrainReserve before ctx's deadline, so the wait never uses up
// the time a run keeps for the flows after its export; a caller already within
// the reserve still gets a session that is free now.
func waitForLockSession(ctx context.Context, sessions chan<- struct{}, limit time.Duration) error {
	select {
	case sessions <- struct{}{}:
		return nil
	default:
	}
	if deadline, ok := ctx.Deadline(); ok {
		limit = min(limit, time.Until(deadline)-exportDrainReserve)
	}
	timer := time.NewTimer(limit)
	defer timer.Stop()
	select {
	case sessions <- struct{}{}:
		return nil
	case <-timer.C:
		return errLockSessionsBusy
	case <-ctx.Done():
		return ctx.Err()
	}
}

// WithWatchedExportLock runs fn while holding a cluster-wide advisory lock for
// the connection's watched export. It reports false, without running fn, when
// another run holds the lock. When exports of other connections use all of
// this server's lock sessions, it waits a limited time for one and then
// returns errLockSessionsBusy without running fn.
func (r *PostgresRepository) WithWatchedExportLock(ctx context.Context, connectionID string, fn func(context.Context) error) (bool, error) {
	return r.withConnectionLock(ctx, &r.watchedExportLock, connectionID, false, fn)
}

// exportWatchedOnce runs ExportWatched unless another run is already exporting
// the connection's watch history, on this server or another. Runs on different
// servers can overlap, and an export stays pending until the provider has
// answered, so two runs draining one backlog would send the same plays twice.
//
// A skipped export sends nothing and is not retried in this run. Its plays
// stay in local history for the connection's next sync, unless the run holding
// the lock sends them.
func (s *Service) exportWatchedOnce(ctx context.Context, conn Connection, cfg ServerConfig, exporter WatchedExporter) (ExportWatchedResult, []string, error) {
	var result ExportWatchedResult
	var warnings []string
	locked, err := s.repo.WithWatchedExportLock(ctx, conn.ID, func(ctx context.Context) error {
		// The user can change the connection while the run waits for a session.
		current, err := s.reloadConnection(ctx, conn)
		if err != nil {
			return err
		}
		if current.ProviderAccountID != conn.ProviderAccountID {
			warnings = append(warnings, "the connection moved to another provider account before watch history was sent; skipped sending it in this run")
			return nil
		}
		if !current.ExportWatchedEnabled {
			return nil
		}
		result, err = s.ExportWatched(ctx, current, cfg, exporter)
		return err
	})
	switch {
	case errors.Is(err, errLockSessionsBusy):
		return result, []string{"this server is busy sending watch history for other connections; skipped sending this connection's in this run"}, nil
	case err == nil && !locked:
		warnings = append(warnings, "another sync is already sending this connection's watch history; skipped sending it in this run")
	}
	return result, warnings, err
}
