package watchsync

import (
	"context"
	"slices"
	"testing"
	"time"

	"github.com/google/uuid"
)

func (*serviceFakeRepo) partyStore() partyScrobbleStore { return nil }

// Return the connections a pause or resume selected before a different
// worker claimed the Stop. The writes still go to PostgreSQL.
type staleScrobbleTargets struct {
	*PostgresRepository
	selected []Connection
}

func (r staleScrobbleTargets) ListScrobbleConnections(context.Context, ScrobbleEvent, bool) ([]Connection, error) {
	return r.selected, nil
}

type staleEventProvider struct {
	*orderedScrobblerStub
	setup func()
}

func (staleEventProvider) Key() string { return "trakt" }
func (p staleEventProvider) AuthMethod() string {
	if p.setup != nil {
		p.setup()
	}
	return AuthMethodAPIKey
}

func TestScrobbleStopClaimDB(t *testing.T) {
	ctx := t.Context()
	repo, conn, now := newSyncStateTestConnection(t)
	t.Run("wrapper forwards party delivery", func(t *testing.T) {
		event := ScrobbleEvent{PlaybackSessionID: uuid.NewString(), UserID: conn.UserID, ProfileID: conn.ProfileID,
			MediaItemID: testMovieMediaID, OccurredAt: now}
		if _, err := repo.pool.Exec(ctx, `INSERT INTO watch_provider_scrobble_sessions
			(playback_session_id,connection_id,media_item_id,party_provider_account_id,last_action)
			VALUES ($1,$2,$3,$4,'start')`, event.PlaybackSessionID, conn.ID, event.MediaItemID, conn.ProviderAccountID); err != nil {
			t.Fatal(err)
		}
		provider := staleEventProvider{orderedScrobblerStub: newOrderedScrobblerStub()}
		close(provider.release)
		service := NewService(struct{ Repository }{repo}, registryWith(t, provider))
		if err := service.ScrobbleStopConfirmed(ctx, event); err != nil || len(provider.started) != 1 {
			t.Fatalf("wrapped provider stop: calls=%d err=%v", len(provider.started), err)
		}
	})
	t.Run("stop during resume setup", func(t *testing.T) {
		event := ScrobbleEvent{PlaybackSessionID: uuid.NewString(), UserID: conn.UserID, ProfileID: conn.ProfileID,
			MediaItemID: testMovieMediaID, OccurredAt: now}
		provider := staleEventProvider{orderedScrobblerStub: newOrderedScrobblerStub(), setup: func() {
			_, claim, err := repo.PrepareConfirmedScrobbleStop(ctx, event, conn.ID, now.Add(-time.Minute))
			if err != nil {
				t.Error(err)
				return
			}
			if err := repo.CompleteConfirmedScrobbleStop(ctx, event.PlaybackSessionID, conn.ID, 42, "", claim, now); err != nil {
				t.Error(err)
			}
		}}
		close(provider.release)
		service := NewService(repo, registryWith(t, provider))
		if err := service.ScrobbleStart(ctx, event); err != nil {
			t.Fatal(err)
		}
		waitForScrobbleQueues(t, service)
		if len(provider.started) != 0 {
			t.Fatal("resume reached provider after confirmed stop")
		}
	})
	for _, kind := range []string{"ordinary", "party"} {
		t.Run(kind, func(t *testing.T) {
			event := ScrobbleEvent{PlaybackSessionID: uuid.NewString(), UserID: conn.UserID, ProfileID: conn.ProfileID,
				MediaItemID: testMovieMediaID, OccurredAt: now, PositionSeconds: 32}
			if err := repo.UpsertScrobbleSession(ctx, event, conn.ID, scrobbleActionStart); err != nil {
				t.Fatal(err)
			}
			if kind == "party" {
				if _, err := repo.pool.Exec(ctx, `UPDATE watch_provider_scrobble_sessions SET party_provider_account_id=$2
					WHERE playback_session_id=$1`, event.PlaybackSessionID, conn.ProviderAccountID); err != nil {
					t.Fatal(err)
				}
			}
			selected, err := repo.ListScrobbleConnections(ctx, event, false)
			if err != nil || len(selected) != 1 {
				t.Fatalf("initial selection: count=%d err=%v", len(selected), err)
			}
			_, claim, err := repo.PrepareConfirmedScrobbleStop(ctx, event, conn.ID, now.Add(-time.Minute))
			if err != nil || claim.IsZero() {
				t.Fatalf("claim stop: %v", err)
			}
			provider := staleEventProvider{orderedScrobblerStub: newOrderedScrobblerStub()}
			close(provider.release)
			service := NewService(staleScrobbleTargets{repo, selected}, registryWith(t, provider))
			late := func() {
				t.Helper()
				if err := service.ScrobblePause(ctx, event); err != nil {
					t.Fatal(err)
				}
				if err := service.ScrobbleStart(ctx, event); err != nil {
					t.Fatal(err)
				}
				waitForScrobbleQueues(t, service)
				if len(provider.started) != 0 {
					t.Error("a stale playback event reached the provider")
				}
			}
			late()
			if err := repo.CompleteConfirmedScrobbleStop(ctx, event.PlaybackSessionID, conn.ID, 42, "", claim, now); err != nil {
				t.Fatalf("recording stop after stale pause and resume: %v", err)
			}
			late()
			if state, _, err := repo.PrepareConfirmedScrobbleStop(ctx, event, conn.ID, now.Add(-time.Minute)); err != nil || state != confirmedStopAlreadySent {
				t.Fatalf("receipt lost after stale pause and resume: state=%v err=%v", state, err)
			}
		})
	}
}

// The sweep claims only plays that ended lately. It runs at every server start,
// so an older open session would be replayed as if it had just stopped, and a
// play another server still streams would be stopped at the provider.
func TestClaimEndedScrobbleSessionsDB(t *testing.T) {
	ctx := t.Context()
	repo, conn, _ := newSyncStateTestConnection(t)
	add := func(item, action, state string, endedAgo time.Duration) string {
		t.Helper()
		id := uuid.NewString()
		if _, err := repo.pool.Exec(ctx, `INSERT INTO watch_provider_scrobble_sessions
			(playback_session_id,connection_id,media_item_id,last_action,started_at,updated_at)
			VALUES ($1,$2,$3,$4,now()-$5::interval-interval '2 hours',now()-$5::interval)`,
			id, conn.ID, item, action, endedAgo); err != nil {
			t.Fatal(err)
		}
		if state == "" {
			return id
		}
		if _, err := repo.pool.Exec(ctx, `INSERT INTO playback_session_lifecycle
			(session_id,frontend,state,end_reason,seq,user_id,profile_id,media_file_id,requested_media_file_id,started_at,updated_at)
			VALUES ($1::uuid,'native',$2,CASE WHEN $2='stopped' THEN 'expired' END,nextval('playback_session_lifecycle_seq'),
			        $3,$4,1,1,now()-interval '3 hours',now()-$5::interval)`,
			id, state, conn.UserID, conn.ProfileID, endedAgo); err != nil {
			t.Fatal(err)
		}
		return id
	}
	const recent = 20 * time.Minute
	old := []string{
		add("from-before-lifecycles", "pause", "", 30*24*time.Hour),
		add("ended-yesterday", "pause", "stopped", 20*time.Hour),
		add("watched-again", "start", "stopped", 2*recent),
	}
	add("still-playing", "start", "playing", recent)
	add("start-not-recorded", "start", "", recent)
	add("just-ended", "start", "stopped", time.Second)
	add("stop-confirming", "stop_confirming", "stopped", recent)
	want := []string{
		add("watched-again", "start", "stopped", recent),
		add("undelivered-stop", "stop", "stopped", recent-time.Minute),
	}
	claim := func(mirrors ...string) []string {
		t.Helper()
		sessions, err := repo.ClaimEndedScrobbleSessions(ctx, mirrors)
		if err != nil {
			t.Fatal(err)
		}
		var ids []string
		for _, session := range sessions {
			if session.ConnectionID != conn.ID {
				continue
			}
			ids = append(ids, session.PlaybackSessionID)
			if ago := time.Since(session.EndedAt); len(mirrors) == 0 && (ago < recent-2*time.Minute || ago > recent+2*time.Minute) {
				t.Errorf("%s ended %s ago, want about %s", session.MediaItemID, ago, recent)
			}
		}
		return ids
	}
	if got := claim(); !slices.Equal(got, want) {
		t.Fatalf("claimed %v, want %v", got, want)
	}
	if got := claim(); len(got) != 0 {
		t.Fatalf("a second server claimed %v while the first is sending them", got)
	}
	// A provider that shows live sessions drops one only on its stop.
	if got := claim(conn.Provider); !slices.Equal(got, old) {
		t.Fatalf("claimed %v for a provider that mirrors sessions, want %v", got, old)
	}
}
