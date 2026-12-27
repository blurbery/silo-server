package tasks

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"os"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/Silo-Server/silo-server/internal/markers"
	"github.com/Silo-Server/silo-server/internal/scanner"
)

type sim7191Provider struct {
	t                  *testing.T
	id                 string
	blocked            markers.MarkerKind
	offers             []int
	refusals, accepted int
	waited, resume     time.Duration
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
	if p.accepted == 3 {
		p.resume = p.waited + 24*time.Hour
		return markers.SubmissionResult{}, &markers.RetryAfterError{Provider: p.id, RetryAfter: 24 * time.Hour}
	}
	p.accepted++
	return markers.SubmissionResult{ID: fmt.Sprintf("fixture-%d", r.EpisodeNumber), Status: markers.SubmissionStatusAccepted}, nil
}

func TestSim7191(t *testing.T) {
	phase := os.Getenv("SIM7191_PHASE")
	if phase != "before" && phase != "previous" && phase != "after" {
		t.Fatal("set SIM7191_PHASE to before, previous or after")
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
					"DELETE FROM marker_contributions WHERE provider=$1",
					"DELETE FROM marker_provider_config WHERE provider=$1",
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
					} else if phase == "after" {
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
		})
	}
}
