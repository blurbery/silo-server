package api

import (
	"context"
	"log/slog"
	"os"
	"strings"

	"github.com/Silo-Server/silo-server/internal/envutil"
	mediarequests "github.com/Silo-Server/silo-server/internal/requests"
)

// Fork carry: Media Manager's active requests show as processing in Silo
// (see internal/requests/fork_media_manager.go). Configured by environment,
// like the other secrets Silo reads at startup:
//
//	SILO_MEDIA_MANAGER_URL      Media Manager's base URL
//	SILO_MEDIA_MANAGER_API_KEY  a Media Manager API key (or _FILE: a file holding it)
//
// With the URL unset the feature is off. A bad setting is logged and leaves
// it off; it never stops startup.
const (
	envMediaManagerURL    = "SILO_MEDIA_MANAGER_URL"
	envMediaManagerAPIKey = "SILO_MEDIA_MANAGER_API_KEY" //nolint:gosec // an environment variable name, not a credential
)

// attachMediaManagerActive starts polling Media Manager's active request list
// for the life of ctx and makes svc show those titles as processing.
func attachMediaManagerActive(ctx context.Context, svc *mediarequests.Service, getenv func(string) string) {
	if svc == nil || ctx == nil {
		return
	}
	baseURL := strings.TrimSpace(getenv(envMediaManagerURL))
	if baseURL == "" {
		return
	}
	apiKey, _, err := envutil.LookupSecret(getenv, envMediaManagerAPIKey)
	if err != nil {
		slog.WarnContext(ctx, "requests: media manager processing state is off: API key not readable", "component", "requests", "error", err)
		return
	}
	active, err := mediarequests.NewMediaManagerActive(baseURL, apiKey)
	if err != nil {
		slog.WarnContext(ctx, "requests: media manager processing state is off", "component", "requests", "error", err)
		return
	}
	svc.SetExternalActiveTitles(active)
	go active.Run(ctx)
	slog.InfoContext(ctx, "requests: showing media manager's active requests as processing", "component", "requests",
		"interval", mediarequests.MediaManagerPollInterval.String())
}

// attachMediaManagerActiveFromEnv is the router's entry point.
func attachMediaManagerActiveFromEnv(ctx context.Context, svc *mediarequests.Service) {
	attachMediaManagerActive(ctx, svc, os.Getenv)
}
