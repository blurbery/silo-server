package tasks

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/Silo-Server/silo-server/internal/markers"
	"github.com/Silo-Server/silo-server/internal/models"
	"github.com/Silo-Server/silo-server/internal/scanner"
)

type sim7191Provider struct {
	t                  *testing.T
	id                 string
	blocked            markers.MarkerKind
	offers             []int
	refusals, accepted int
	waited, resume     time.Duration
	uncapped           bool
}

func (p *sim7191Provider) ID() string { return p.id }
func (*sim7191Provider) FetchMarkers(context.Context, markers.Request) (markers.Result, error) {
	return markers.Result{}, nil
}
func (*sim7191Provider) FetchUserStats(context.Context) (markers.UserStats, error) {
	return markers.UserStats{}, nil
}

func (p *sim7191Provider) SubmitMarker(_ context.Context, r markers.SubmissionRequest) (markers.SubmissionResult, error) {
	if p.waited < p.resume {
		p.t.Fatalf("next submission after %s, required %s", p.waited, p.resume)
	}
	p.offers = append(p.offers, r.EpisodeNumber)
	if r.EpisodeNumber == 2 && r.Segment == p.blocked {
		p.refusals++
		p.resume = p.waited + 5*time.Minute
		return markers.SubmissionResult{}, &markers.RetryAfterError{Provider: p.id, RetryAfter: 5 * time.Minute}
	}
	if p.accepted == 3 && !p.uncapped {
		p.resume = p.waited + 24*time.Hour
		return markers.SubmissionResult{}, &markers.RetryAfterError{Provider: p.id, RetryAfter: 24 * time.Hour}
	}
	p.accepted++
	return markers.SubmissionResult{ID: fmt.Sprintf("fixture-%d", r.EpisodeNumber), Status: markers.SubmissionStatusAccepted}, nil
}

// Fail a lookup only after the intro has been refused, before any credits go out.
type sim7191Lookup struct {
	ContributionCandidateSource
	ContributionFileLoader
	provider *sim7191Provider
	stage    string
	failure  error
}

func (s *sim7191Lookup) CandidateLocalMarkerFiles(ctx context.Context, kind markers.MarkerKind, providers []markers.AutoContributor, after *markers.ContributionCandidate, limit int) ([]markers.ContributionCandidate, error) {
	if s.stage == "candidates" && kind == markers.MarkerKindCredits {
		return nil, s.failure
	}
	return s.ContributionCandidateSource.CandidateLocalMarkerFiles(ctx, kind, providers, after, limit)
}

func (s *sim7191Lookup) GetByIDs(ctx context.Context, ids []int) ([]*models.MediaFile, error) {
	if s.stage == "files" && s.provider.refusals > 0 {
		return nil, s.failure
	}
	return s.ContributionFileLoader.GetByIDs(ctx, ids)
}

func TestSim7191(t *testing.T) {
	phase := os.Getenv("SIM7191_PHASE")
	withReview := phase == "review" || phase == "after"
	if phase != "before" && phase != "previous" && !withReview {
		t.Fatal("set SIM7191_PHASE to before, previous, review or after")
	}
	dsn := os.Getenv("SILO_TEST_DATABASE_URL")
	if dsn == "" {
		t.Fatal("expected a disposable migrated Silo database")
	}
	pool, err := pgxpool.New(t.Context(), dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer pool.Close()

	for _, scenario := range []struct {
		label   string
		blocked markers.MarkerKind
	}{
		{"credits", markers.MarkerKindCredits},
		{"intro", markers.MarkerKindIntro},
	} {
		t.Run(scenario.label, func(t *testing.T) {
			ctx := t.Context()
			id := fmt.Sprintf("sim7191-%d", time.Now().UnixNano())
			var folder int
			if err := pool.QueryRow(ctx, "INSERT INTO media_folders (type,name) VALUES ('shows',$1) RETURNING id", id).Scan(&folder); err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() {
				for _, q := range []string{
					"DELETE FROM marker_contributions WHERE provider=$1 OR provider=$1 || '-other'",
					"DELETE FROM marker_provider_config WHERE provider=$1 OR provider=$1 || '-other'",
					"DELETE FROM media_files WHERE media_folder_id IN (SELECT id FROM media_folders WHERE name=$1)",
					"DELETE FROM episodes WHERE series_id=$1",
					"DELETE FROM media_items WHERE content_id=$1",
					"DELETE FROM media_folders WHERE name=$1",
				} {
					if _, err := pool.Exec(context.Background(), q, id); err != nil {
						t.Error(err)
					}
				}
			})
			exec := func(q string, args ...any) {
				t.Helper()
				if _, err := pool.Exec(ctx, q, args...); err != nil {
					t.Fatal(err)
				}
			}
			exec(`INSERT INTO media_items (content_id,type,title,status,genres,tmdb_id)
				VALUES ($1,'series','Fixture','matched','{}'::text[],'7191')`, id)
			for n := 1; n <= 12; n++ {
				ep := fmt.Sprintf("%s-e%d", id, n)
				exec(`INSERT INTO episodes (content_id,series_id,season_number,episode_number,title)
					VALUES ($1,$2,1,$3,'Fixture episode')`, ep, id, n)
				exec(`INSERT INTO media_files (media_folder_id,file_path,episode_id,file_size,duration,
					credits_start,credits_end,credits_markers_source,credits_markers_confidence,credits_markers_algorithm)
					VALUES ($1,$2,$3,1048576,1800,1700,1790,'scanner',0.98,'credits-audio:video:v2')`, folder, "/fixture/"+ep+".mkv", ep)
				if n == 2 && scenario.blocked == markers.MarkerKindIntro {
					exec(`UPDATE media_files SET intro_start=0,intro_end=60,intro_markers_source='scanner',
						intro_markers_confidence=0.98,intro_markers_algorithm='chromaprint:v5' WHERE episode_id=$1`, ep)
				}
			}

			p := &sim7191Provider{t: t, id: id, blocked: scenario.blocked}
			reg := markers.NewRegistry(nil)
			if err := reg.Register(p); err != nil {
				t.Fatal(err)
			}
			cfg := markers.NewProviderConfigStore(pool)
			if err := cfg.Ensure(ctx, markers.ProviderConfig{Provider: id, ContributeEnabled: true, ContributeAutoLocal: true, ContributeMinConfidence: 0.9}); err != nil {
				t.Fatal(err)
			}
			store := markers.NewContributionStore(pool)
			service := markers.NewContributionService(reg, markers.NewDBExternalIDResolver(pool), cfg, store, slog.New(slog.NewTextHandler(io.Discard, nil)))
			task := NewContributeMarkersTask(service, store, scanner.NewFileRepository(pool))
			task.wait = func(ctx context.Context, d time.Duration) error { p.waited += d; return ctx.Err() }
			if withReview && scenario.blocked == markers.MarkerKindIntro {
				for _, stage := range []string{"candidates", "files", "wait"} {
					p.offers = nil
					p.refusals, p.resume = 0, 0
					lookup := &sim7191Lookup{store, task.files, p, stage, errors.New("fixture lookup failed")}
					testTask := NewContributeMarkersTask(service, lookup, lookup)
					testCtx, cancel := context.WithCancel(ctx)
					testTask.wait = func(ctx context.Context, d time.Duration) error {
						if stage != "wait" || d != 5*time.Minute {
							t.Fatalf("unexpected wait %v in %s", d, stage)
						}
						cancel()
						return ctx.Err()
					}
					progress := &fakeProgress{}
					runErr := testTask.Execute(testCtx, progress)
					cancel()
					wantErr := lookup.failure
					if stage == "wait" {
						wantErr = context.Canceled
					}
					if !errors.Is(runErr, wantErr) || p.refusals != 1 || len(p.offers) != 1 {
						t.Fatalf("interrupted at %s: offers=%v err=%v", stage, p.offers, runErr)
					}
					t.Logf("phase=%s interrupted=%s result=%s", phase, stage, progress.resultData)
					if phase == "after" {
						checkOutstandingDelay(t, progress, 1)
					} else if len(progress.resultData) != 0 {
						t.Fatalf("expected missing delay before fix: %s", progress.resultData)
					}
				}
			}
			for day := 1; day <= 7; day++ {
				p.offers = nil
				p.accepted, p.refusals, p.waited, p.resume = 0, 0, 0, 0
				progress := &fakeProgress{}
				runErr := task.Execute(ctx, progress)
				var counts map[string]int
				if err := json.Unmarshal(progress.resultData, &counts); err != nil {
					t.Fatalf("task error %v, result error %v", runErr, err)
				}
				var total int
				if err := pool.QueryRow(ctx, `SELECT count(DISTINCT media_file_id) FROM marker_contributions
					WHERE provider=$1 AND segment_kind='credits' AND status='accepted' AND claim_active`, id).Scan(&total); err != nil {
					t.Fatal(err)
				}
				t.Logf("phase=%s refused=%s run=%d offers=%v waited=%s submitted=%d failed=%d retry_seconds=%d accepted_credits=%d run_failed=%t",
					phase, scenario.label, day, p.offers, p.waited, counts["submitted"], counts["failed"], counts["retry_after_seconds"], total, runErr != nil)

				wantTotal, wantFailed, wantRetry, wantWait := 0, 0, 300, time.Duration(0)
				if phase == "before" {
					if scenario.blocked == markers.MarkerKindCredits {
						wantTotal = 1
					}
				} else {
					wantTotal = min(3*day, 12)
					if scenario.blocked == markers.MarkerKindCredits {
						wantTotal = min(wantTotal, 11)
					}
					wantFailed, wantRetry = 1, 0
					if day < 4 {
						wantRetry = 86400
					}
					if day <= 4 {
						wantWait = 5 * time.Minute
					} else if withReview {
						// Only the refused marker remains. Report the provider's
						// outstanding delay without waiting for a nonexistent file.
						wantRetry = 300
					}
				}
				wantErr := phase != "before" && day > 4
				if total != wantTotal || p.refusals != 1 || p.accepted != counts["submitted"] || counts["failed"] != wantFailed || counts["retry_after_seconds"] != wantRetry || p.waited != wantWait || (runErr != nil) != wantErr {
					t.Fatalf("unexpected run %d: total=%d want %d, refusals=%d, accepted=%d, result=%v, error=%v", day, total, wantTotal, p.refusals, p.accepted, counts, runErr)
				}
			}
			if withReview && scenario.blocked == markers.MarkerKindCredits {
				// Seed actual claims for the second provider, then put it first.
				other := &sim7191Provider{t: t, id: id + "-other", blocked: markers.MarkerKindIntro, uncapped: true}
				if err := cfg.Ensure(ctx, markers.ProviderConfig{Provider: other.id, ContributeEnabled: true, ContributeAutoLocal: true, ContributeMinConfidence: 0.9}); err != nil {
					t.Fatal(err)
				}
				if err := reg.SetProviders([]markers.Provider{other}); err != nil {
					t.Fatal(err)
				}
				if err := task.Execute(ctx, &fakeProgress{}); err != nil || other.accepted != 12 {
					t.Fatalf("seeded %d credits: %v", other.accepted, err)
				}
				if err := reg.Register(p); err != nil {
					t.Fatal(err)
				}
				p.offers = nil
				p.refusals, p.resume = 0, 0
				progress := &fakeProgress{}
				runErr := task.Execute(ctx, progress)
				counts := checkOutstandingDelay(t, progress, 1)
				t.Logf("phase=%s providers=2 offers=%v run_failed=%t result=%s", phase, p.offers, runErr != nil, progress.resultData)
				if (runErr != nil) != (phase == "after") || p.refusals != 1 || len(p.offers) != 1 || other.accepted != 12 || counts["submitted"] != 0 || counts["skipped"] != 1 {
					t.Fatalf("unexpected two-provider result: %v, error=%v", counts, runErr)
				}
			}
		})
	}
}
