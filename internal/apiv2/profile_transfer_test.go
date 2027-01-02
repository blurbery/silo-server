package apiv2

import (
	"context"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/Silo-Server/silo-server/internal/access"
	"github.com/Silo-Server/silo-server/internal/backup"
)

type fakeProfileTransfer struct {
	exports   []string
	imports   []backup.ProfileImportScope
	exportErr error
	// busy refuses every transfer slot.
	busy bool
	// released, when set, hears that an admitted import gave its slots back.
	released chan struct{}
}

func (f *fakeProfileTransfer) Admit(ctx context.Context, _ int) (context.Context, func(), error) {
	if f.busy {
		return ctx, nil, backup.ErrProfileTransferBusy
	}
	return ctx, func() {
		if f.released != nil {
			close(f.released)
		}
	}, nil
}

func (f *fakeProfileTransfer) Capability() backup.ProfileExportCapability { panic("unused") }

func (f *fakeProfileTransfer) Export(_ context.Context, scope backup.ProfileImportScope) ([]byte, error) {
	f.exports = append(f.exports, scope.ProfileID)
	if f.exportErr != nil {
		return nil, f.exportErr
	}
	return []byte(`{"format":"silo-profile-export","version":1}`), nil
}

func (f *fakeProfileTransfer) Import(_ context.Context, scope backup.ProfileImportScope, _ []byte) (*backup.ProfileImportResult, error) {
	f.imports = append(f.imports, scope)
	return &backup.ProfileImportResult{}, nil
}

// TestProfileTransferActsOnTheVerifiedProfile: export and import read and
// write only the profile the session declared and verified, whatever the
// document names. A PIN-protected profile reached without its PIN (an API
// key is exempt from the gate's PIN check) cannot import.
func TestProfileTransferActsOnTheVerifiedProfile(t *testing.T) {
	f := &fakeProfileTransfer{}
	deps := requestDeps(fixtureRequests())
	deps.ProfileTransfer = f
	h := NewHandler(deps)
	doc := `{"format":"silo-profile-export","version":1,"profile_name":"p-kid","data":{},"items":[]}`

	if rec := do(t, h, http.MethodGet, Prefix+"/profile/export", "", with(bearer(memberToken), "X-Profile-Id", "p-owner")); rec.Code != http.StatusOK {
		t.Fatalf("export = %d %s", rec.Code, rec.Body.String())
	}
	if rec := do(t, h, http.MethodPost, Prefix+"/profile/import", doc, with(bearer(memberToken), "X-Profile-Id", "p-owner")); rec.Code != http.StatusOK {
		t.Fatalf("import = %d %s", rec.Code, rec.Body.String())
	}
	if len(f.exports) != 1 || f.exports[0] != "p-owner" || len(f.imports) != 1 || f.imports[0].ProfileID != "p-owner" || f.imports[0].UserID == 0 {
		t.Fatalf("exports %v imports %+v, want the session's p-owner", f.exports, f.imports)
	}

	requireProblem(t, do(t, h, http.MethodPost, Prefix+"/profile/import", doc, with(bearer(apiKeyToken), "X-Profile-Id", "p-locked")), TypeProfileVerificationRequired)
	if len(f.imports) != 1 {
		t.Fatalf("a refused import reached the service: %+v", f.imports)
	}

	// A busy server refuses the import before reading it.
	f.busy = true
	requireProblem(t, do(t, h, http.MethodPost, Prefix+"/profile/import", doc, with(bearer(memberToken), "X-Profile-Id", "p-owner")), TypeConflict)
	if len(f.imports) != 1 {
		t.Fatalf("an import refused for a busy server reached the service: %+v", f.imports)
	}
}

// TestSlowProfileImportOutlastsTheDefaultDeadlines: a document that takes
// longer to arrive than the default body-read deadline, than the listener's
// write timeout, or than an upload may pause, is still imported and answered.
func TestSlowProfileImportOutlastsTheDefaultDeadlines(t *testing.T) {
	t.Parallel()
	const short, pause = 150 * time.Millisecond, 300 * time.Millisecond
	for _, tc := range []struct {
		name                            string
		bodyRead, listenerTimeout, idle time.Duration
		pauses                          int
		chunked                         bool
	}{
		{name: "body-read deadline", bodyRead: short, pauses: 1},
		{name: "listener write timeout", listenerTimeout: short, pauses: 1},
		{name: "idle limit", idle: time.Second, pauses: 5},
		// net/http fills a whole read from one chunk before it returns.
		{name: "idle limit within one chunk", idle: time.Second, pauses: 10, chunked: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Parallel()
			f := &fakeProfileTransfer{}
			deps := requestDeps(fixtureRequests())
			deps.ProfileTransfer = f
			deps.bodyReadTimeout = tc.bodyRead
			deps.profileImportIdleTimeout = tc.idle
			srv := httptest.NewUnstartedServer(NewHandler(deps))
			srv.Config.WriteTimeout = tc.listenerTimeout
			srv.Start()
			defer srv.Close()
			conn, err := net.Dial("tcp", srv.Listener.Addr().String())
			if err != nil {
				t.Fatal(err)
			}
			defer func() { _ = conn.Close() }()
			_ = conn.SetDeadline(time.Now().Add(10 * time.Second))

			head, tail := `{"format":"silo-profile-export",`, `"version":1}`
			part := strings.Repeat(" ", 256<<10)
			size := len(head) + tc.pauses*len(part) + len(tail)
			framing := "Content-Length: " + strconv.Itoa(size) + "\r\n\r\n"
			if tc.chunked {
				framing = "Transfer-Encoding: chunked\r\n\r\n" + strconv.FormatInt(int64(size), 16) + "\r\n"
				tail += "\r\n0\r\n\r\n"
			}
			_, _ = io.WriteString(conn, "POST "+Prefix+"/profile/import HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer "+memberToken+
				"\r\nX-Profile-Id: p-owner\r\nContent-Type: application/json\r\n"+framing+head)
			for range tc.pauses {
				time.Sleep(pause) //nolint:forbidigo // the time an upload takes is what the deadlines cut off
				_, _ = io.WriteString(conn, part)
			}
			_, _ = io.WriteString(conn, tail)
			resp, err := http.ReadResponse(bufioReader(conn), nil)
			if err != nil {
				t.Fatalf("a slow import got no answer: %v", err)
			}
			defer func() { _ = resp.Body.Close() }()
			if body, _ := io.ReadAll(resp.Body); resp.StatusCode != http.StatusOK {
				t.Fatalf("a slow import = %d %s, want 200", resp.StatusCode, body)
			}
		})
	}
}

func TestProfileExportReportsDataTypeWithoutPrivateValues(t *testing.T) {
	// Use the same validation error an export gets for a malformed collection.
	_, err := backup.ParseProfileExport([]byte(`{"format":"silo-profile-export","version":2,
		"data":{"collections":{"collections":[{"id":"private-collection"}]}}}`))
	if err == nil || !strings.Contains(err.Error(), "private-collection") {
		t.Fatalf("expected a validation error naming the collection, got %v", err)
	}
	deps := requestDeps(fixtureRequests())
	deps.ProfileTransfer = &fakeProfileTransfer{exportErr: err}
	logs := captureLogs(t)
	rec := do(t, NewHandler(deps), http.MethodGet, Prefix+"/profile/export", "", with(bearer(memberToken), "X-Profile-Id", "p-owner"))
	problem := requireProblem(t, rec, TypeConflict)
	if !strings.Contains(problem.Detail, "collections") || !strings.Contains(logs.String(), "collections") {
		t.Errorf("missing data type in export failure: %q, %s", problem.Detail, logs)
	}
	if strings.Contains(rec.Body.String(), "private-collection") || strings.Contains(logs.String(), "private-collection") {
		t.Error("export failure exposed a collection ID")
	}
}

// TestStalledProfileImportGivesItsAccountBack: an upload that stops sending
// ends after the idle limit, not after the minutes a slow one may take.
func TestStalledProfileImportGivesItsAccountBack(t *testing.T) {
	t.Parallel()
	deps := requestDeps(fixtureRequests())
	f := &fakeProfileTransfer{released: make(chan struct{})}
	deps.ProfileTransfer = f
	deps.profileImportIdleTimeout = 150 * time.Millisecond
	srv := httptest.NewServer(NewHandler(deps))
	defer srv.Close()
	conn, err := net.Dial("tcp", srv.Listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = conn.Close() }()
	_ = conn.SetDeadline(time.Now().Add(10 * time.Second))
	_, _ = io.WriteString(conn, "POST "+Prefix+"/profile/import HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer "+memberToken+
		"\r\nX-Profile-Id: p-owner\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{")
	resp, err := http.ReadResponse(bufioReader(conn), nil)
	if err != nil {
		t.Fatalf("a stalled import got no answer: %v", err)
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusRequestTimeout {
		t.Fatalf("a stalled import = %d, want 408", resp.StatusCode)
	}
	select {
	case <-f.released:
	case <-time.After(10 * time.Second):
		t.Fatal("a stalled import kept its account and upload slot")
	}
}

// TestProfileImportWithoutTheServiceReadsNoBody: a server that can't import
// says so before the document arrives.
func TestProfileImportWithoutTheServiceReadsNoBody(t *testing.T) {
	t.Parallel()
	body := &countingBody{}
	req := httptest.NewRequest(http.MethodPost, Prefix+"/profile/import", body)
	for k, v := range with(with(bearer(memberToken), "X-Profile-Id", "p-owner"), "Content-Type", "application/json") {
		req.Header.Set(k, v)
	}
	rec := httptest.NewRecorder()
	NewHandler(requestDeps(fixtureRequests())).ServeHTTP(rec, req)
	requireProblem(t, rec, TypeDependencyUnavailable)
	if body.reads != 0 {
		t.Errorf("read the body %d times before refusing it", body.reads)
	}
}

type countingBody struct{ reads int }

func (b *countingBody) Read([]byte) (int, error) { b.reads++; return 0, io.EOF }

// A restricted profile can hide its last library. An empty allowlist must
// stay empty for exported catalog details, even when records can transfer.
func TestProfileTransferKeepsHiddenLibraryOutOfDetailAccess(t *testing.T) {
	scope := profileTransferScope(1, access.Scope{LibrariesRestricted: true, HiddenLibraryIDs: []int{7}})
	if scope.AllowedLibraryIDs == nil || len(scope.AllowedLibraryIDs) != 0 {
		t.Fatalf("detail libraries = %#v, want none", scope.AllowedLibraryIDs)
	}
}
