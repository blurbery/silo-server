package tonemap

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"
)

// TestValidateSourceCacheInvalidatesExecutorAndSourceFacts verifies cache keys bind every frozen input.
func TestValidateSourceCacheInvalidatesExecutorAndSourceFacts(t *testing.T) {
	resetSourcePreflightCache(t)
	request := sourcePreflightTestRequest(t)
	version := "ffmpeg version 1"
	var conversions atomic.Int32
	runner := sourcePreflightTestRunner(&conversions, func() string { return version }, nil)
	validate := func(label string, request SourcePreflightRequest) {
		t.Helper()
		before := conversions.Load()
		if err := ValidateSourceWithRunner(context.Background(), request, runner); err != nil {
			t.Fatalf("%s: %v", label, err)
		}
		if got := conversions.Load(); got != before+3 {
			t.Fatalf("%s conversion calls = %d, want %d", label, got, before+3)
		}
	}

	validate("initial", request)
	request.RecipeVersion = "2"
	validate("recipe", request)
	replacementFFmpeg := request.FFmpegPath + "-replacement"
	if err := os.WriteFile(replacementFFmpeg, []byte("replacement"), 0o700); err != nil {
		t.Fatal(err)
	}
	request.FFmpegPath = replacementFFmpeg
	validate("binary", request)
	version = "ffmpeg version 2"
	info, err := os.Stat(request.FFmpegPath)
	if err != nil {
		t.Fatal(err)
	}
	changed := info.ModTime().Add(2 * time.Second)
	if err := os.Chtimes(request.FFmpegPath, changed, changed); err != nil {
		t.Fatal(err)
	}
	validate("version", request)
	request.HardwareDevice = "/dev/dri/renderD129"
	validate("device", request)
	request.DriverFingerprint = "driver-2"
	validate("driver", request)
	request.SourceRevision.FileHash = "replacement-hash"
	validate("file revision", request)
	request.SourceRevision.ProbeUpdatedUnixNano++
	validate("rescan", request)
	request.SourceRevision.StreamSignature = "replacement-stream"
	validate("stream signature", request)
	request.SoftwareVideoDecode = true
	validate("software decode", request)
}

func TestValidateSourceClassifiesDeterministicRejection(t *testing.T) {
	resetSourcePreflightCache(t)
	request := sourcePreflightTestRequest(t)
	runner := func(_ context.Context, name string, args ...string) ([]byte, error) {
		if len(args) == 1 && args[0] == "-version" {
			return []byte("ffmpeg version deterministic"), nil
		}
		if strings.Contains(name, "ffprobe") {
			return []byte(`{"frames":[{"color_range":"tv","color_space":"bt709","color_transfer":"bt709","color_primaries":"bt709"}]}`), nil
		}
		return nil, nil
	}
	err := ValidateSourceWithRunner(context.Background(), request, runner)
	if !errors.Is(err, ErrSourcePreflightRejected) || errors.Is(err, ErrSourcePreflightUnavailable) {
		t.Fatalf("deterministic mismatch = %v, want ErrSourcePreflightRejected only", err)
	}
}

// TestValidateSourceChecksEverySampleOutput verifies every representative conversion is inspected.
func TestValidateSourceChecksEverySampleOutput(t *testing.T) {
	resetSourcePreflightCache(t)
	request := sourcePreflightTestRequest(t)
	var conversions atomic.Int32
	var outputInspections atomic.Int32
	runner := func(_ context.Context, name string, args ...string) ([]byte, error) {
		joined := strings.Join(args, " ")
		if len(args) == 1 && args[0] == "-version" {
			return []byte("ffmpeg version 1"), nil
		}
		if strings.Contains(name, "ffprobe") {
			if !strings.Contains(joined, "stream=codec_name") {
				return []byte(`{"frames":[{"color_range":"tv","color_space":"bt2020nc","color_transfer":"smpte2084","color_primaries":"bt2020"}]}`), nil
			}
			n := outputInspections.Add(1)
			sideData := "[]"
			if n == 2 {
				sideData = `[{"side_data_type":"Mastering display metadata"}]`
			}
			return []byte(`{"streams":[{"codec_name":"h264","pix_fmt":"yuv420p","color_range":"tv","color_space":"bt709","color_transfer":"bt709","color_primaries":"bt709","side_data_list":[]}],"frames":[{"color_range":"tv","color_space":"bt709","color_transfer":"bt709","color_primaries":"bt709","side_data_list":` + sideData + `}]}`), nil
		}
		conversions.Add(1)
		return nil, nil
	}
	err := ValidateSourceWithRunner(context.Background(), request, runner)
	if !errors.Is(err, ErrSourcePreflightRejected) {
		t.Fatalf("preflight = %v, want ErrSourcePreflightRejected for HDR metadata in a later sample", err)
	}
	if conversions.Load() < 2 || outputInspections.Load() < 2 {
		t.Fatalf("conversions=%d output inspections=%d, want at least two of each", conversions.Load(), outputInspections.Load())
	}
}

// sourcePreflightTestRequest returns a stable request fixture.
func sourcePreflightTestRequest(t *testing.T) SourcePreflightRequest {
	t.Helper()
	dir := t.TempDir()
	path := dir + "/source.mkv"
	if err := os.WriteFile(path, []byte("source"), 0o600); err != nil {
		t.Fatal(err)
	}
	ffmpegPath := dir + "/ffmpeg"
	if err := os.WriteFile(ffmpegPath, []byte("ffmpeg"), 0o700); err != nil {
		t.Fatal(err)
	}
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	return SourcePreflightRequest{
		FFmpegPath: ffmpegPath, FFprobePath: "/usr/bin/ffprobe", InputPath: path,
		DurationSeconds: 100, SourceBitDepth: 10, Mode: ModeSoftware, Backend: BackendSoftware,
		Filter: SoftwareFilterHable, Kind: SourcePQ, RecipeVersion: "1", DriverFingerprint: "driver-1",
		SourceRevision: SourceRevision{
			MediaFileID: 1, FileSize: info.Size(), FileModifiedUnixNano: normalizeRevisionTime(info.ModTime()).UnixNano(),
			FileHash: "hash", ProbeUpdatedUnixNano: 1, StreamSignature: "stream",
		},
	}
}

// sourcePreflightTestRunner returns a deterministic injectable command runner.
func sourcePreflightTestRunner(conversions *atomic.Int32, version func() string, conversionErr error) CommandRunner {
	return func(_ context.Context, name string, args ...string) ([]byte, error) {
		joined := strings.Join(args, " ")
		if len(args) == 1 && args[0] == "-version" {
			return []byte(version()), nil
		}
		if strings.Contains(name, "ffprobe") {
			if !strings.Contains(joined, "stream=codec_name") {
				return []byte(`{"frames":[{"color_range":"tv","color_space":"bt2020nc","color_transfer":"smpte2084","color_primaries":"bt2020"}]}`), nil
			}
			return []byte(`{"streams":[{"codec_name":"h264","pix_fmt":"yuv420p","color_range":"tv","color_space":"bt709","color_transfer":"bt709","color_primaries":"bt709","side_data_list":[]}],"frames":[{"color_range":"tv","color_space":"bt709","color_transfer":"bt709","color_primaries":"bt709","side_data_list":[]}]}`), nil
		}
		conversions.Add(1)
		return nil, conversionErr
	}
}

// resetSourcePreflightCache clears shared preflight state and isolates the disk
// cache under a test-local directory.
func resetSourcePreflightCache(t *testing.T) {
	t.Helper()
	t.Setenv(GPUCacheDirEnv, filepath.Join(t.TempDir(), "gpu-cache"))
	resetGPUCacheDirForTest()
	t.Cleanup(resetGPUCacheDirForTest)
	InvalidatePreflightCache()
}

// TestValidateSourceRequiresRPUForDolbyVisionKind verifies that a Dolby
// Vision base is accepted only when the decoded frames carry the RPU the
// executor applies and the PQ transfer that admitted the source.
func TestValidateSourceRequiresRPUForDolbyVisionKind(t *testing.T) {
	tests := []struct {
		name     string
		frame    string
		accepted bool
	}{
		{name: "RPU present", frame: `{"color_range":"tv","color_space":"bt2020nc","color_transfer":"smpte2084","color_primaries":"bt2020","side_data_list":[{"side_data_type":"Dolby Vision RPU Data"},{"side_data_type":"Dolby Vision Metadata"}]}`, accepted: true},
		{name: "RPU with untagged transfer", frame: `{"color_range":"tv","color_space":"bt2020nc","color_transfer":"unknown","color_primaries":"bt2020","side_data_list":[{"side_data_type":"Dolby Vision RPU Data"},{"side_data_type":"Dolby Vision Metadata"}]}`},
		{name: "PQ tags without RPU", frame: `{"color_range":"tv","color_space":"bt2020nc","color_transfer":"smpte2084","color_primaries":"bt2020","side_data_list":[]}`},
		{name: "raw RPU buffer only", frame: `{"color_range":"tv","color_space":"bt2020nc","color_transfer":"smpte2084","color_primaries":"bt2020","side_data_list":[{"side_data_type":"Dolby Vision RPU Data"}]}`},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			resetSourcePreflightCache(t)
			request := sourcePreflightTestRequest(t)
			request.Kind, request.Filter = SourceDolbyVision, SoftwareFilterBT2390
			var mu sync.Mutex
			var conversionFilters []string
			runner := func(_ context.Context, name string, args ...string) ([]byte, error) {
				joined := strings.Join(args, " ")
				if len(args) == 1 && args[0] == "-version" {
					return []byte("ffmpeg version dv"), nil
				}
				if strings.Contains(name, "ffprobe") {
					if strings.Contains(joined, "format=start_time") {
						return []byte(`{"format":{"start_time":"0.000000"}}`), nil
					}
					if !strings.Contains(joined, "stream=codec_name") {
						if !strings.Contains(joined, "frame_side_data=side_data_type") {
							t.Fatalf("frame inspection does not request side data: %q", joined)
						}
						return []byte(`{"frames":[` + tt.frame + `]}`), nil
					}
					return []byte(`{"streams":[{"codec_name":"h264","pix_fmt":"yuv420p","color_range":"tv","color_space":"bt709","color_transfer":"bt709","color_primaries":"bt709","side_data_list":[]}],"frames":[{"color_range":"tv","color_space":"bt709","color_transfer":"bt709","color_primaries":"bt709","side_data_list":[]}]}`), nil
				}
				mu.Lock()
				conversionFilters = append(conversionFilters, joined)
				mu.Unlock()
				return nil, nil
			}
			err := ValidateSourceWithRunner(context.Background(), request, runner)
			if tt.accepted {
				if err != nil {
					t.Fatalf("ValidateSource() = %v, want accepted", err)
				}
				for _, filter := range conversionFilters {
					if !strings.Contains(filter, "apply_dovi=1") {
						t.Fatalf("conversion %q does not apply the RPU", filter)
					}
				}
				return
			}
			if !errors.Is(err, ErrSourcePreflightRejected) {
				t.Fatalf("ValidateSource() = %v, want rejection", err)
			}
		})
	}
}

func TestValidateSourcePersistsPositiveVerdictOnDisk(t *testing.T) {
	resetSourcePreflightCache(t)
	request := sourcePreflightTestRequest(t)
	var conversions atomic.Int32
	runner := sourcePreflightTestRunner(&conversions, func() string { return "ffmpeg version disk-cache" }, nil)

	if err := ValidateSourceWithRunner(context.Background(), request, runner); err != nil {
		t.Fatalf("initial ValidateSource() = %v", err)
	}
	if conversions.Load() != 3 {
		t.Fatalf("initial conversions = %d, want 3", conversions.Load())
	}

	// Simulate a process restart by clearing only the in-memory cache.
	sourcePreflightCache.Lock()
	sourcePreflightCache.entries = make(map[string]sourcePreflightCacheEntry)
	sourcePreflightCache.nextAccess = 0
	sourcePreflightCache.Unlock()

	if err := ValidateSourceWithRunner(context.Background(), request, runner); err != nil {
		t.Fatalf("disk-cached ValidateSource() = %v", err)
	}
	if conversions.Load() != 3 {
		t.Fatalf("disk cache missed: conversions = %d, want 3", conversions.Load())
	}

	// A replaced binary is checked again even when it reports the same version.
	if err := os.WriteFile(request.FFmpegPath, []byte("patched ffmpeg"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := ValidateSourceWithRunner(context.Background(), request, runner); err != nil {
		t.Fatalf("ValidateSource() with a replaced FFmpeg = %v", err)
	}
	if conversions.Load() != 6 {
		t.Fatalf("conversions after replacing FFmpeg = %d, want 6", conversions.Load())
	}

	// InvalidatePreflightCache must clear the durable disk cache too.
	InvalidatePreflightCache()
	if err := ValidateSourceWithRunner(context.Background(), request, runner); err != nil {
		t.Fatalf("post-invalidate ValidateSource() = %v", err)
	}
	if conversions.Load() != 9 {
		t.Fatalf("post-invalidate conversions = %d, want 9", conversions.Load())
	}
}

func TestValidateSourceRunsSamplesInParallelAndCapsIndexedProbeBudget(t *testing.T) {
	resetSourcePreflightCache(t)

	for _, tc := range []struct {
		name     string
		ext      string
		wantCaps bool
	}{
		{name: "mkv uses narrow probe caps", ext: ".mkv", wantCaps: true},
		{name: "ts keeps wide probe budget", ext: ".ts", wantCaps: false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			resetSourcePreflightCache(t)
			request := sourcePreflightTestRequest(t)
			if tc.ext != ".mkv" {
				tsPath := strings.TrimSuffix(request.InputPath, ".mkv") + tc.ext
				if err := os.Rename(request.InputPath, tsPath); err != nil {
					t.Fatal(err)
				}
				request.InputPath = tsPath
			}

			var mu sync.Mutex
			var startTimeArgs, sourceFrameArgs string
			inFlight := make(chan struct{}, 3)
			allStarted := make(chan struct{})
			var active atomic.Int32

			runner := func(ctx context.Context, name string, args ...string) ([]byte, error) {
				joined := strings.Join(args, " ")
				if len(args) == 1 && args[0] == "-version" {
					return []byte("ffmpeg version parallel"), nil
				}
				if strings.Contains(name, "ffprobe") {
					if strings.Contains(joined, "format=start_time") {
						mu.Lock()
						startTimeArgs = joined
						mu.Unlock()
						return []byte(`{"format":{"start_time":"0.000000"}}`), nil
					}
					if !strings.Contains(joined, "stream=codec_name") {
						mu.Lock()
						if sourceFrameArgs == "" {
							sourceFrameArgs = joined
						}
						mu.Unlock()
						inFlight <- struct{}{}
						if active.Add(1) == 3 {
							close(allStarted)
						}
						select {
						case <-allStarted:
						case <-ctx.Done():
							return nil, ctx.Err()
						}
						return []byte(`{"frames":[{"color_range":"tv","color_space":"bt2020nc","color_transfer":"smpte2084","color_primaries":"bt2020"}]}`), nil
					}
					return []byte(`{"streams":[{"codec_name":"h264","pix_fmt":"yuv420p","color_range":"tv","color_space":"bt709","color_transfer":"bt709","color_primaries":"bt709","side_data_list":[]}],"frames":[{"color_range":"tv","color_space":"bt709","color_transfer":"bt709","color_primaries":"bt709","side_data_list":[]}]}`), nil
				}
				return nil, nil
			}

			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			if err := ValidateSourceWithRunner(ctx, request, runner); err != nil {
				t.Fatalf("ValidateSourceWithRunner() = %v (parallel barrier would time out if serial)", err)
			}
			hasStartCaps := strings.Contains(startTimeArgs, "-analyzeduration 500000 -probesize 500000")
			hasFrameCaps := strings.Contains(sourceFrameArgs, "-analyzeduration 500000 -probesize 500000")
			if hasStartCaps != tc.wantCaps || hasFrameCaps != tc.wantCaps {
				t.Fatalf("caps start=%v frame=%v, want %v (start=%q frame=%q)", hasStartCaps, hasFrameCaps, tc.wantCaps, startTimeArgs, sourceFrameArgs)
			}
		})
	}
}

// The samples at 50% and 90% both lie after this stream's last keyframe. The
// middle one moves back to that keyframe, and the last one must search from
// there: nothing after the middle decodes.
func TestSourcePreflightFindsTheLastKeyframeForEverySample(t *testing.T) {
	ffmpeg, err := exec.LookPath("ffmpeg")
	if err != nil {
		t.Skip("ffmpeg is not installed")
	}
	ffprobe, err := exec.LookPath("ffprobe")
	if err != nil {
		t.Skip("ffprobe is not installed")
	}
	source := filepath.Join(t.TempDir(), "sparse.ts")
	if out, err := exec.CommandContext(t.Context(), ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=96x54:rate=25:duration=20",
		"-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "1000", "-sc_threshold", "0", "-force_key_frames", "0,6",
		"-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc", source).CombinedOutput(); err != nil {
		t.Skipf("ffmpeg can't make the test file (%v): %s", err, out)
	}
	request := sourcePreflightTestRequest(t)
	request.InputPath, request.FFprobePath, request.DurationSeconds = source, ffprobe, 20
	// FFprobe really reads the source. The conversion and its check are stubbed.
	runner := func(ctx context.Context, name string, args ...string) ([]byte, error) {
		if name == ffprobe && slices.Contains(args, source) {
			return exec.CommandContext(ctx, name, args...).Output()
		}
		if name == ffprobe {
			return []byte(`{"streams":[{"codec_name":"h264","pix_fmt":"yuv420p","color_range":"tv","color_space":"bt709","color_transfer":"bt709","color_primaries":"bt709","side_data_list":[]}],"frames":[{"color_range":"tv","color_space":"bt709","color_transfer":"bt709","color_primaries":"bt709","side_data_list":[]}]}`), nil
		}
		return nil, nil
	}
	if err := runSourcePreflight(t.Context(), request, runner); err != nil {
		t.Fatalf("a valid stream with a late last keyframe was refused: %v", err)
	}
}

// A hardware re-probe clears the saved verdicts while a check can still be
// running. That check's verdict is from before the clear and must not be kept.
func TestSourcePreflightInvalidatedWhileRunningIsNotKept(t *testing.T) {
	resetSourcePreflightCache(t)
	request := sourcePreflightTestRequest(t)
	var conversions atomic.Int32
	check := sourcePreflightTestRunner(&conversions, func() string { return "ffmpeg version invalidated" }, nil)
	invalidate := sync.OnceFunc(InvalidatePreflightCache)
	runner := func(ctx context.Context, name string, args ...string) ([]byte, error) {
		if name == request.FFmpegPath && !slices.Contains(args, "-version") {
			invalidate()
		}
		return check(ctx, name, args...)
	}
	for run, want := range []int32{3, 6, 6} {
		if err := ValidateSourceWithRunner(t.Context(), request, runner); err != nil {
			t.Fatal(err)
		}
		if got := conversions.Load(); got != want {
			t.Fatalf("conversions after run %d = %d, want %d", run+1, got, want)
		}
	}
}

// Two viewers wait for one check. It goes on when the first leaves, and ends
// with the second: nobody is left to use it.
func TestSourcePreflightEndsWithItsLastWaiter(t *testing.T) {
	resetSourcePreflightCache(t)
	request := sourcePreflightTestRequest(t)
	var conversions atomic.Int32
	check := sourcePreflightTestRunner(&conversions, func() string { return "ffmpeg version waiters" }, nil)
	synctest.Test(t, func(t *testing.T) {
		var running, stopped atomic.Int32
		runner := func(ctx context.Context, name string, args ...string) ([]byte, error) {
			if name == request.FFmpegPath && !slices.Contains(args, "-version") {
				running.Add(1)
				<-ctx.Done()
				stopped.Add(1)
				return nil, ctx.Err()
			}
			return check(ctx, name, args...)
		}
		leave := make([]context.CancelFunc, 2)
		left := make(chan error, 2)
		for i := range leave {
			var ctx context.Context
			ctx, leave[i] = context.WithCancel(t.Context())
			go func() { left <- ValidateSourceWithRunner(ctx, request, runner) }()
		}
		synctest.Wait()
		for i, want := range []int32{0, 3} {
			leave[i]()
			if err := <-left; !errors.Is(err, context.Canceled) {
				t.Errorf("viewer %d left with %v, want context.Canceled", i+1, err)
			}
			synctest.Wait()
			if running.Load() != 3 || stopped.Load() != want {
				t.Errorf("after viewer %d left, %d of %d conversions had stopped, want %d of 3", i+1, stopped.Load(), running.Load(), want)
			}
		}
	})
}
