package handlers

import (
	"context"
	"errors"
	"net/http"
	"os"
	"sync"
	"time"

	apimw "github.com/Silo-Server/silo-server/internal/api/middleware"
	"github.com/Silo-Server/silo-server/internal/fspath"
	"github.com/Silo-Server/silo-server/internal/models"
	"github.com/Silo-Server/silo-server/internal/playback"
	"github.com/Silo-Server/silo-server/internal/streamtoken"
)

const (
	maxLiveSessionFiles = 4096
	liveSessionFileTTL  = time.Minute
)

type liveSessionFileKey struct {
	mgr       *playback.SessionManager
	sessionID string
}

type liveSessionFile struct {
	file      models.MediaFile
	expiresAt time.Time
}

// liveSessionFiles keeps the catalog row a live session plays for a short
// time, so a player's burst of range requests reads it once. It holds and
// returns copies: a request marks its own file missing.
var liveSessionFiles = struct {
	sync.Mutex
	entries map[liveSessionFileKey]liveSessionFile
}{entries: make(map[liveSessionFileKey]liveSessionFile)}

// cachedLiveSessionFile returns the row kept for the session's file. A row
// whose path is gone is dropped, so a file the scanner moved is read again
// from the catalog rather than ending the play.
func cachedLiveSessionFile(ctx context.Context, mgr SessionManagerInterface, sessionID string, mediaFileID int) (*models.MediaFile, bool) {
	concrete, ok := mgr.(*playback.SessionManager)
	if !ok {
		return nil, false
	}
	liveSessionFiles.Lock()
	entry, ok := liveSessionFiles.entries[liveSessionFileKey{concrete, sessionID}]
	liveSessionFiles.Unlock()
	if !ok || entry.file.ID != mediaFileID || time.Now().After(entry.expiresAt) {
		return nil, false
	}
	if _, err := fspath.StatContext(ctx, entry.file.FilePath); os.IsNotExist(err) {
		evictLiveSessionFile(mgr, sessionID)
		return nil, false
	}
	return &entry.file, true
}

func primeLiveSessionFile(mgr SessionManagerInterface, sessionID string, file *models.MediaFile) {
	concrete, ok := mgr.(*playback.SessionManager)
	if !ok || sessionID == "" || file == nil || file.MissingSince != nil {
		return
	}
	liveSessionFiles.Lock()
	defer liveSessionFiles.Unlock()
	if len(liveSessionFiles.entries) >= maxLiveSessionFiles {
		clear(liveSessionFiles.entries)
	}
	liveSessionFiles.entries[liveSessionFileKey{concrete, sessionID}] = liveSessionFile{file: *file, expiresAt: time.Now().Add(liveSessionFileTTL)}
}

func evictLiveSessionFile(mgr SessionManagerInterface, sessionID string) {
	if concrete, ok := mgr.(*playback.SessionManager); ok {
		liveSessionFiles.Lock()
		delete(liveSessionFiles.entries, liveSessionFileKey{concrete, sessionID})
		liveSessionFiles.Unlock()
	}
}

func (h *StreamHandler) rejectLiveStreamMismatch(w http.ResponseWriter, r *http.Request, liveSession *playback.Session, sessionID string, userID int) bool {
	if h.StreamDeny.Denied(r.Context(), sessionID) {
		writeDeniedPlaybackSession(w, r, h.PlanStoreV3, sessionID)
		return true
	}
	if liveSession.UserID != userID {
		writeError(w, http.StatusForbidden, "forbidden", "Session belongs to another user")
		return true
	}
	if !requireNativeSessionAPIEgressV3(w, liveSession) {
		return true
	}
	return !requireOwningProfile(w, r, liveSession)
}

func (h *StreamHandler) resolveLiveStreamSession(w http.ResponseWriter, r *http.Request, liveSession *playback.Session, sessionID string, userID int) (*playback.Session, *models.MediaFile, error, bool) {
	profileID := apimw.GetProfileID(r.Context())
	profileMismatch := profileID != "" && liveSession.ProfileID != "" && profileID != liveSession.ProfileID
	egressStatus := nativeAPIEgressStatusV3(liveSession.RoutingWorkload, liveSession.RoutingExecution, liveSession.RoutingEgress)
	if (liveSession.UserID != userID || egressStatus != 0 || profileMismatch) &&
		h.rejectLiveStreamMismatch(w, r, liveSession, sessionID, userID) {
		return nil, nil, nil, false
	}
	// Before the cached path is checked: an ended session must be refused even
	// when its storage has stopped answering.
	if h.StreamDeny.Denied(r.Context(), sessionID) {
		writeDeniedPlaybackSession(w, r, h.PlanStoreV3, sessionID)
		return nil, nil, nil, false
	}
	if cachedFile, ok := cachedLiveSessionFile(r.Context(), h.sessionMgr, sessionID, liveSession.MediaFileID); ok {
		return liveSession, cachedFile, nil, true
	}
	var (
		file    *models.MediaFile
		fileErr error
	)
	if h.fileResolver != nil {
		file, fileErr = h.fileResolver.GetByID(r.Context(), liveSession.MediaFileID)
	}
	if fileErr == nil && file != nil && file.MissingSince == nil {
		primeLiveSessionFile(h.sessionMgr, sessionID, file)
	}
	return liveSession, file, fileErr, true
}

func (h *StreamHandler) loadReconstructCardForStream(w http.ResponseWriter, r *http.Request, sessionID string, userID int) (*playback.RecipeCard, *streamtoken.Claims, bool) {
	loadCard, verifiedClaims := h.verifiedStreamCard(r.URL.Query().Get(streamTokenParam), sessionID)
	if loadCard == nil {
		var recipeErr error
		loadCard, recipeErr = h.storedSessionRecipeV3(r.Context(), sessionID, userID)
		if recipeErr != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "Failed to load playback session")
			return nil, verifiedClaims, false
		}
	}
	if !requireNativeRecipeAPIEgressV3(w, loadCard) {
		return nil, verifiedClaims, false
	}
	return loadCard, verifiedClaims, true
}

func (h *StreamHandler) resolveReconstructedStreamSession(w http.ResponseWriter, r *http.Request, sessionID string, userID int, getErr error, claims *streamtoken.Claims) (*playback.Session, *streamtoken.Claims, *models.MediaFile, error, bool) {
	if h.StreamDeny.Denied(r.Context(), sessionID) {
		writeDeniedPlaybackSession(w, r, h.PlanStoreV3, sessionID)
		return nil, claims, nil, nil, false
	}
	// Reconstruct from recipe card on a not-found miss (e.g. after restart).
	var loadCard *playback.RecipeCard
	if errors.Is(getErr, playback.ErrSessionNotFound) {
		var ok bool
		loadCard, claims, ok = h.loadReconstructCardForStream(w, r, sessionID, userID)
		if !ok {
			return nil, claims, nil, nil, false
		}
	}
	session, status, _ := h.TM.LoadOrReconstructSessionDetail(r.Context(), h.sessionMgr.GetSession, sessionID, userID, loadCard)
	switch status {
	case playback.SessionMissing:
		writePlaybackSessionNotFound(w)
		return nil, claims, nil, nil, false
	case playback.SessionLoadFailed:
		writeError(w, http.StatusInternalServerError, "internal_error", "Failed to load playback session")
		return nil, claims, nil, nil, false
	case playback.SessionForbidden:
		writeError(w, http.StatusForbidden, "forbidden", "Session belongs to another user")
		return nil, claims, nil, nil, false
	case playback.SessionUnauthorized:
		writeError(w, http.StatusUnauthorized, "unauthorized", "Authentication required")
		return nil, claims, nil, nil, false
	}
	if !requireNativeSessionAPIEgressV3(w, session) {
		return nil, claims, nil, nil, false
	}
	if !requireOwningProfile(w, r, session) {
		return nil, claims, nil, nil, false
	}
	file, fileErr := h.fileResolver.GetByID(r.Context(), session.MediaFileID)
	return session, claims, file, fileErr, true
}
