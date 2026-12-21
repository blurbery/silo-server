package adminjob

import (
	"context"
	"fmt"
	"time"

	"github.com/Silo-Server/silo-server/internal/models"
)

// maxStaleClaims is how many claims of one job may end with its worker gone
// before recovery fails the job instead of requeueing it. A job that kills its
// server, by exhausting memory or panicking, would otherwise kill every server
// that claims it, forever. The row cannot tell a crash from a restart or a
// deploy, so the limit leaves room for four of those during one long job.
const maxStaleClaims = 5

// unboundedRecoveryJobTypes are exempt from maxStaleClaims. A storage
// transition resumes from its checkpoints and has to settle a commit it could
// not confirm. An image cache cleanup also gains a claim each time it yields,
// so its claims do not count lost workers. An administrator can cancel both.
var unboundedRecoveryJobTypes = []string{JobTypeStorageTransition, JobTypeImageCacheCleanup}

// FailStaleAtClaimLimit fails running jobs whose worker stopped heartbeating
// on their last allowed claim (maxStaleClaims) and returns them. Run it before
// RequeueStaleRunning with the same cutoff, which requeues the rest. Backup
// restores are left to RequeueStaleRunning, which never requeues them. A job
// with a requested cancellation is left to be requeued: its next claim records
// the cancellation without running it.
func (r *Repository) FailStaleAtClaimLimit(ctx context.Context, before, expiresAt time.Time) ([]*models.AdminJob, error) {
	rows, err := r.pool.Query(ctx, `
		UPDATE admin_jobs
		SET status = $2,
			message = 'Stopped after repeated interruptions',
			error_message = 'the server running this job stopped responding ' || claim_generation || ' times before it finished',
			completed_at = NOW(),
			expires_at = $4,
			updated_at = NOW()
		WHERE status = $1
		  AND claim_generation >= $5
		  AND NOT cancel_requested
		  AND job_type <> ALL($6)
		  AND COALESCE(heartbeat_at, started_at, requested_at) < $3
		RETURNING `+adminJobColumns,
		StatusRunning, StatusFailed, before, expiresAt, maxStaleClaims,
		append([]string{JobTypeBackupRestore}, unboundedRecoveryJobTypes...),
	)
	if err != nil {
		return nil, fmt.Errorf("failing repeatedly interrupted admin jobs: %w", err)
	}
	defer rows.Close()
	return scanAdminJobs(rows)
}
