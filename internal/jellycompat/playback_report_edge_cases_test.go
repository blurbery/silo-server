package jellycompat

import (
	"context"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"

	"github.com/go-chi/chi/v5"
)

// edgeCase opens a real static stream as device-1 and returns helpers that
// negotiate and report on the same item.
type edgeCase struct {
	t                *testing.T
	handler          *PlaybackHandler
	itemID, sourceID string
	play             *PlaybackSession
}

func newEdgeCase(t *testing.T, ownID string) *edgeCase {
	t.Helper()
	handler, itemID, _ := newStaticDirectPlayHandler(t)
	handler.tm = keyedTranscodeManager()
	sourceID := NewResourceIDCodec().EncodeIntID(EncodedIDMediaSource, 42)
	query := "Static=true&MediaSourceId=" + url.QueryEscape(sourceID)
	if ownID != "" {
		query += "&PlaySessionId=" + ownID
	}
	req := httptest.NewRequest(http.MethodGet, "/Videos/"+itemID+"/stream?"+query, nil)
	req.Header.Set("Authorization", `MediaBrowser Client="c", Device="d", DeviceId="device-1", Version="1", Token="token-1"`)
	routeCtx := chi.NewRouteContext()
	routeCtx.URLParams.Add("id", itemID)
	ctx := context.WithValue(req.Context(), chi.RouteCtxKey, routeCtx)
	ctx = context.WithValue(ctx, compatSessionKey, &Session{Token: "token-1", StreamAppUserID: 1, ProfileID: "profile-1"})
	rec := httptest.NewRecorder()
	handler.HandleVideoStream(rec, req.WithContext(ctx))
	if rec.Code != http.StatusOK {
		t.Fatalf("stream status = %d, body = %s", rec.Code, rec.Body.String())
	}
	play, err := handler.playbackStore.FindUnidentifiedPlayback("token-1", itemID, sourceID)
	if err != nil || play == nil {
		t.Fatalf("no started play after the stream: %v", err)
	}
	return &edgeCase{t, handler, itemID, sourceID, play}
}

func (e *edgeCase) negotiate(id, device, variant string, after time.Duration) {
	e.t.Helper()
	if err := e.handler.playbackStore.PutNegotiated(PlaybackSession{
		ID: id, CompatToken: "token-1", ClientDeviceID: device, ItemID: "movie-1", RouteItemID: e.itemID,
		UserID: "user-1", MediaSources: e.play.MediaSources, NegotiationVariant: variant,
		CreatedAt: e.play.CreatedAt.Add(after),
	}); err != nil {
		e.t.Fatal(err)
	}
}

func (e *edgeCase) report(id, event string) {
	e.t.Helper()
	req := httptest.NewRequest(http.MethodPost, "/Sessions/Playing"+event, strings.NewReader(
		`{"PlaySessionId":"`+id+`","ItemId":"`+e.itemID+`","MediaSourceId":"`+e.sourceID+`","PositionTicks":600000000}`))
	req = req.WithContext(context.WithValue(req.Context(), compatSessionKey,
		&Session{Token: "token-1", StreamAppUserID: 1, ProfileID: "profile-1"}))
	rec := httptest.NewRecorder()
	e.handler.handlePlaybackReport(rec, req, event == "/Stopped")
	if rec.Code != http.StatusNoContent {
		e.t.Fatalf("status = %d, body = %s", rec.Code, rec.Body.String())
	}
}

func (e *edgeCase) live() bool {
	_, ok := e.handler.playbackStore.Get(e.play.ID)
	return ok
}

func TestReportEdgeCase1AnotherDeviceMovesAndStopsThePlay(t *testing.T) {
	e := newEdgeCase(t, "")
	mgr := e.handler.sessionMgr.(*testCompatSessionManager)
	e.negotiate("device-2-play", "device-2", "", time.Second)
	before := len(mgr.progressUpdates)
	e.report("device-2-play", "/Progress")
	if len(mgr.progressUpdates) != before {
		t.Errorf("device 2 moved device 1's play: %+v", mgr.progressUpdates)
	}
	e.report("device-2-play", "/Stopped")
	if !e.live() {
		t.Error("device 2's stop ended device 1's play")
	}
}

func TestReportEdgeCase2ClientsOwnIDIsReplaced(t *testing.T) {
	e := newEdgeCase(t, "own-id")
	e.negotiate("negotiated", "device-1", "", time.Second)
	e.report("negotiated", "/Progress")
	e.report("own-id", "/Stopped")
	if e.live() {
		t.Error("the stop under the client's own ID was dropped")
	}
}

func TestReportEdgeCase3LateReportTakesTheLinkBack(t *testing.T) {
	e := newEdgeCase(t, "")
	e.negotiate("B", "device-1", "tracks-b", time.Second)
	e.negotiate("C", "device-1", "tracks-c", 2*time.Second)
	e.report("C", "/Progress")
	e.negotiate("D", "device-1", "tracks-c", 3*time.Second)
	if _, ok := e.handler.playbackStore.Get("C"); ok {
		t.Fatal("setup: C should have been replaced by D")
	}
	e.report("B", "/Progress")
	e.report("B", "/Stopped")
	if !e.live() {
		t.Error("B's late stop ended the play")
	}
}
