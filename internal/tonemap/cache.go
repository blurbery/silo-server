package tonemap

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"

	"golang.org/x/sync/singleflight"
)

const (
	// GPUCacheDirEnv overrides the persistent GPU shader, kernel, and
	// preflight cache directory when set to a non-empty path.
	GPUCacheDirEnv = "SILO_GPU_CACHE_DIR"

	gpuCacheDirName     = "silo-gpu-cache"
	gpuCacheStateSubdir = "gpu-cache"
)

// defaultSiloStateDir is the persistent data volume path in non-omnibus
// container images where the service user's HOME is /nonexistent. Replaced in
// tests.
var defaultSiloStateDir = "/var/lib/silo"

var gpuCacheState struct {
	mu          sync.Mutex
	defaultSet  bool
	defaultDir  string
	overrideDir map[string]string
}

// GPUCacheDir returns a guaranteed-writable persistent directory for GPU
// shader, kernel, and preflight caches, creating it with os.MkdirAll on first
// use. It honors SILO_GPU_CACHE_DIR, then os.UserCacheDir()/silo-gpu-cache
// when HOME/XDG_CACHE_HOME points to a usable writable location, then
// /var/lib/silo/gpu-cache when /var/lib/silo already exists and is writable
// (non-omnibus container persistence), and finally falls back to
// filepath.Join(os.TempDir(), "silo-gpu-cache") (or a per-UID sibling when
// that shared directory is not writable by the current user). It returns ""
// only if no candidate directory can be created and written to.
func GPUCacheDir() string {
	if override := strings.TrimSpace(os.Getenv(GPUCacheDirEnv)); override != "" {
		// FFmpeg runs in its session's output directory, so a relative path
		// would name a different folder there.
		clean, err := filepath.Abs(override)
		if err != nil {
			return ""
		}
		gpuCacheState.mu.Lock()
		if cached, ok := gpuCacheState.overrideDir[clean]; ok {
			gpuCacheState.mu.Unlock()
			return cached
		}
		gpuCacheState.mu.Unlock()

		resolved := ""
		if ensureWritableDir(clean) {
			resolved = clean
		}
		gpuCacheState.mu.Lock()
		if gpuCacheState.overrideDir == nil {
			gpuCacheState.overrideDir = make(map[string]string)
		}
		if resolved != "" {
			gpuCacheState.overrideDir[clean] = resolved
		}
		gpuCacheState.mu.Unlock()
		return resolved
	}

	gpuCacheState.mu.Lock()
	if gpuCacheState.defaultSet {
		dir := gpuCacheState.defaultDir
		gpuCacheState.mu.Unlock()
		return dir
	}
	gpuCacheState.mu.Unlock()

	resolved := resolveDefaultGPUCacheDir()

	gpuCacheState.mu.Lock()
	if !gpuCacheState.defaultSet {
		gpuCacheState.defaultDir = resolved
		gpuCacheState.defaultSet = true
	}
	dir := gpuCacheState.defaultDir
	gpuCacheState.mu.Unlock()
	return dir
}

// GPUCacheSubdir creates and returns a named subdirectory under GPUCacheDir,
// or "" if the base or subdirectory cannot be created.
func GPUCacheSubdir(name string) string {
	base := GPUCacheDir()
	if base == "" {
		return ""
	}
	sub := filepath.Join(base, name)
	if err := os.MkdirAll(sub, 0o750); err != nil {
		return ""
	}
	return sub
}

// LibplaceboShaderCachePath returns the pre-created libplacebo shader cache
// directory with a trailing path separator so vf_libplacebo writes cache
// objects inside that directory rather than prefixing filenames in its parent.
func LibplaceboShaderCachePath() string {
	sub := GPUCacheSubdir("libplacebo")
	if sub == "" {
		return ""
	}
	if strings.HasSuffix(sub, string(os.PathSeparator)) {
		return sub
	}
	return sub + string(os.PathSeparator)
}

func resolveDefaultGPUCacheDir() string {
	candidates := defaultGPUCacheCandidates()
	for _, candidate := range candidates {
		if ensureWritableDir(candidate) {
			return candidate
		}
	}
	return ""
}

func defaultGPUCacheCandidates() []string {
	var candidates []string
	xdg := strings.TrimSpace(os.Getenv("XDG_CACHE_HOME"))
	if xdg != "" {
		cleanXDG := filepath.Clean(xdg)
		// If PrepareFFmpegEnvironment already pointed XDG_CACHE_HOME at
		// <dir>/xdg inside our GPU cache dir, reuse <dir> instead of nesting.
		parent := filepath.Dir(cleanXDG)
		if filepath.Base(cleanXDG) == "xdg" && (filepath.Base(parent) == gpuCacheDirName || filepath.Base(parent) == gpuCacheStateSubdir) {
			candidates = append(candidates, parent)
		} else {
			candidates = append(candidates, filepath.Join(cleanXDG, gpuCacheDirName))
		}
	} else if isUsableHomeDir(os.Getenv("HOME")) {
		if userCache, err := os.UserCacheDir(); err == nil && strings.TrimSpace(userCache) != "" {
			candidates = append(candidates, filepath.Join(userCache, gpuCacheDirName))
		}
	}
	if stateDir := strings.TrimSpace(defaultSiloStateDir); stateDir != "" {
		if info, err := os.Stat(stateDir); err == nil && info.IsDir() {
			candidates = append(candidates, filepath.Join(stateDir, gpuCacheStateSubdir))
		}
	}
	tmpBase := filepath.Join(os.TempDir(), gpuCacheDirName)
	candidates = append(candidates, tmpBase)
	if uid := os.Getuid(); uid >= 0 {
		candidates = append(candidates, fmt.Sprintf("%s-%d", tmpBase, uid))
	}
	return candidates
}

// isUsableHomeDir reports whether a HOME value is suitable for deriving a
// persistent cache directory. Container images commonly leave HOME unset, "/",
// or "/nonexistent".
func isUsableHomeDir(home string) bool {
	home = strings.TrimSpace(home)
	if home == "" {
		return false
	}
	clean := filepath.Clean(home)
	return clean != "/" && clean != "/nonexistent"
}

func ensureWritableDir(dir string) bool {
	if strings.TrimSpace(dir) == "" {
		return false
	}
	dir = filepath.Clean(dir)
	if err := os.MkdirAll(dir, 0o750); err != nil { // #nosec G703 -- operator-configured or system cache directory.
		return false
	}
	probe, err := os.CreateTemp(dir, ".silo-cache-probe-*")
	if err != nil {
		return false
	}
	name := probe.Name()
	_ = probe.Close()
	_ = os.Remove(name) // #nosec G703 -- temp file just created in the verified cache directory.
	return true
}

func resetGPUCacheDirForTest() {
	gpuCacheState.mu.Lock()
	gpuCacheState.defaultSet = false
	gpuCacheState.defaultDir = ""
	gpuCacheState.overrideDir = nil
	gpuCacheState.mu.Unlock()
}

// escapeFFmpegFilterOptionValue escapes a path or value placed directly into an
// unquoted FFmpeg -vf/-filter_complex option value (two-level av_get_token:
// filtergraph separators , ; [ ] ' \ and option separator : ' \).
func escapeFFmpegFilterOptionValue(value string) string {
	var b strings.Builder
	b.Grow(len(value))
	for i := 0; i < len(value); i++ {
		switch value[i] {
		case '\\':
			b.WriteString(`\\\\`)
		case ':':
			b.WriteString(`\\:`)
		case '\'':
			b.WriteString(`\\\'`)
		case ',', ';', '[', ']':
			b.WriteByte('\\')
			b.WriteByte(value[i])
		default:
			b.WriteByte(value[i])
		}
	}
	return b.String()
}

// libplaceboShaderCacheProbe records which FFmpeg binaries confirmed
// libplacebo's shader_cache option. A stock build refuses a graph that names it,
// so a binary without an answer doesn't get it.
var libplaceboShaderCacheProbe = struct {
	sync.Mutex
	entries map[string]bool
	group   singleflight.Group
}{entries: make(map[string]bool)}

// hasLibplaceboShaderCacheOption inspects `ffmpeg -h filter=libplacebo` output
// for the `shader_cache <string>` AVOption.
func hasLibplaceboShaderCacheOption(output []byte) bool {
	for line := range bytes.Lines(output) {
		fields := bytes.Fields(line)
		if len(fields) > 1 && string(fields[0]) == "shader_cache" && string(fields[1]) == "<string>" {
			return true
		}
	}
	return false
}

// libplaceboShaderCacheKey names ffmpegPath's binary in the current probe
// generation.
func libplaceboShaderCacheKey(ffmpegPath string) (string, bool) {
	_, identity, ok := FFmpegBinaryIdentity(ffmpegPath)
	return strconv.FormatUint(probeCacheGeneration(), 10) + "\x00" + identity, ok
}

// ObserveLibplaceboHelp returns a function that records shader_cache support
// from ffmpegPath's `-h filter=libplacebo` output, so callers such as
// supportsVulkanQueue can share the check without an extra FFmpeg invocation.
// Call it before the command runs: the binary can be replaced meanwhile, and
// the output describes the one that was there.
func ObserveLibplaceboHelp(ffmpegPath string) func(output []byte) bool {
	key, cacheable := libplaceboShaderCacheKey(ffmpegPath)
	return func(output []byte) bool {
		supported := hasLibplaceboShaderCacheOption(output)
		if cacheable {
			libplaceboShaderCacheProbe.Lock()
			libplaceboShaderCacheProbe.entries[key] = supported
			libplaceboShaderCacheProbe.Unlock()
		}
		return supported
	}
}

// probeLibplaceboShaderCache checks whether ffmpegPath's libplacebo filter
// supports the shader_cache option, caching per (probe generation, FFmpeg
// binary identity) when cacheable.
func probeLibplaceboShaderCache(ctx context.Context, run CommandRunner, ffmpegPath string, cacheResult bool) bool {
	key, cacheable := libplaceboShaderCacheKey(ffmpegPath)
	if cacheResult && cacheable {
		if supported, ok := recordedLibplaceboShaderCache(key); ok {
			return supported
		}
		val, _, _ := libplaceboShaderCacheProbe.group.Do(key, func() (any, error) {
			if supported, ok := recordedLibplaceboShaderCache(key); ok {
				return supported, nil
			}
			out, err := runBounded(ctx, run, ffmpegPath, ffmpegHideBannerArg, "-h", "filter="+HardwareFilterLibplacebo)
			if err != nil {
				return false, err
			}
			supported := hasLibplaceboShaderCacheOption(out)
			// The key holds the generation, so an answer that outlives an
			// invalidation is never read.
			libplaceboShaderCacheProbe.Lock()
			libplaceboShaderCacheProbe.entries[key] = supported
			libplaceboShaderCacheProbe.Unlock()
			return supported, nil
		})
		supported, _ := val.(bool)
		return supported
	}
	out, err := runBounded(ctx, run, ffmpegPath, ffmpegHideBannerArg, "-h", "filter="+HardwareFilterLibplacebo)
	if err != nil {
		return false
	}
	return hasLibplaceboShaderCacheOption(out)
}

func recordedLibplaceboShaderCache(key string) (supported, ok bool) {
	libplaceboShaderCacheProbe.Lock()
	defer libplaceboShaderCacheProbe.Unlock()
	supported, ok = libplaceboShaderCacheProbe.entries[key]
	return supported, ok
}

// activeLibplaceboShaderCachePath is the shader cache folder for graphs
// ffmpegPath's binary runs, or "" when that binary hasn't confirmed the option.
func activeLibplaceboShaderCachePath(ffmpegPath string) string {
	key, ok := libplaceboShaderCacheKey(ffmpegPath)
	if !ok {
		return ""
	}
	if supported, _ := recordedLibplaceboShaderCache(key); !supported {
		return ""
	}
	return LibplaceboShaderCachePath()
}

// FileStatKey returns a stable OS-level identity string (device, inode, and
// metadata-change timestamp where supported) for info, or "" when unavailable.
// Callers combine it with path, size, and mtime to detect in-place executable
// or media replacements.
func FileStatKey(info os.FileInfo) string {
	id := extractFileStatIdentity(info)
	if id.dev == 0 && id.ino == 0 && id.ctime == 0 {
		return ""
	}
	return fmt.Sprintf("%d:%d:%d", id.dev, id.ino, id.ctime)
}

func resetLibplaceboShaderCacheState() {
	libplaceboShaderCacheProbe.Lock()
	libplaceboShaderCacheProbe.entries = make(map[string]bool)
	libplaceboShaderCacheProbe.Unlock()
}
