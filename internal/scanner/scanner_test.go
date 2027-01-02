package scanner

import (
	"context"
	"os"
	"path/filepath"
	"sort"
	"testing"
)

// A show's extras folder can sort its clips into season folders. The same
// layout is a show of its own in a category or franchise folder.
func TestSeasonFoldersInsideShowExtras(t *testing.T) {
	t.Parallel()

	root := t.TempDir()
	roots := []string{root}
	// The value is the folder that owns the extra, or "" for an episode. Every
	// clip below a show's extras folder must get the same answer: one left as
	// an episode gives the show folder a second owner, and the scan then skips
	// the rest.
	tests := map[string]string{
		"Show/Season 01/Show S01E01.mkv":                          "",
		"Show/Extras/Season 01/Season 01 - Behind the Scenes.mkv": "Show",
		"Show/Extras/Season 01/Show S01E05 Deleted Scene.mkv":     "Show",
		"Show/Extras/Season 01/Featurettes/01 - Set Tour.mkv":     "Show",
		"Show/Extras/Season 02/Disc 1/01 - Making Of.mkv":         "Show",
		"Show/Specials/Show S00E01.mkv":                           "",
		// A mixed library reads a loose trailer as a film of its own.
		"Show/Teaser One-trailer.mkv":                             "Show",
		"Show/Specials/Extras/Season 01/Season 01 - Gag Reel.mkv": "Show/Specials",

		"Kids/Other Show S01E01.mkv":                 "",
		"Kids/Third Show/Season 01/Third S01E01.mkv": "",
		"Kids/Shorts/Season 01/Shorts S01E01.mkv":    "",
		"Kids/Shorts/Season 01/02 - Second.mkv":      "",

		"Web/Season 01/Web S01E01.mkv":                               "",
		"Web/Extras/Webisodes/Season 01/Disc 1/Webisodes S01E01.mkv": "",
		"Web/Extras/Season 01/Season 01 - Behind the Scenes.mkv":     "",

		"Toons/Other Show S01E01.mkv":              "",
		"Toons/Shorts/Season 01/Shorts S01E01.mkv": "",

		"Trek/Trek/Season 01/Trek S01E01.mkv":           "",
		"Trek/Trek Next/Season 01/Trek Next S01E01.mkv": "",
		"Trek/Shorts/Season 01/Shorts S01E01.mkv":       "",

		"Wars/Wars/Season 01/Wars S01E01.mkv":             "",
		"Wars/Spin-offs/Rogue/Season 01/Rogue S01E01.mkv": "",
		"Wars/Shorts/Season 01/Shorts S01E01.mkv":         "",
	}
	var paths []string
	for name := range tests {
		path := filepath.Join(root, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, nil, 0o644); err != nil {
			t.Fatal(err)
		}
		paths = append(paths, path)
	}
	for _, library := range []string{"series", "mixed"} {
		full := newExtrasClassifier(library, roots, roots, paths)
		for name, wantOwner := range tests {
			path := filepath.Join(root, filepath.FromSlash(name))
			for scan, classifier := range map[string]*extrasClassifier{
				"full scan":    full,
				"subtree scan": newExtrasClassifier(library, roots, []string{filepath.Dir(path)}, []string{path}),
				"file event":   newWatchExtrasClassifier(library, roots),
			} {
				owner := ""
				if extra, ok := classifier.classify(path); ok {
					owner, _ = filepath.Rel(root, extraParentLookupDir(extra))
				}
				if filepath.ToSlash(owner) != wantOwner {
					t.Errorf("%s library, %s: %s: owner = %q, want %q", library, scan, name, owner, wantOwner)
				}
			}
		}
	}
}

func TestCollectLogicalFilePaths_PreservesLogicalSymlinkRootPaths(t *testing.T) {
	t.Parallel()

	base := t.TempDir()
	physicalRoot := filepath.Join(base, "real")
	logicalRoot := filepath.Join(base, "library")
	seasonDir := filepath.Join(physicalRoot, "Season 1")

	if err := os.MkdirAll(seasonDir, 0o755); err != nil {
		t.Fatalf("mkdir season dir: %v", err)
	}
	filePath := filepath.Join(seasonDir, "Episode 01.mkv")
	if err := os.WriteFile(filePath, []byte("test"), 0o644); err != nil {
		t.Fatalf("write media file: %v", err)
	}
	if err := os.Symlink(physicalRoot, logicalRoot); err != nil {
		t.Skipf("symlinks not supported on this platform: %v", err)
	}

	files, walkFailures, err := collectLogicalFilePaths(t.Context(), []string{logicalRoot}, "series", nil)
	if err != nil {
		t.Fatalf("collect logical paths: %v", err)
	}
	if len(walkFailures) != 0 {
		t.Fatalf("walkFailures = %v, want none for a fully readable tree", walkFailures)
	}

	want := filepath.Join(logicalRoot, "Season 1", "Episode 01.mkv")
	if len(files) != 1 {
		t.Fatalf("files len = %d, want 1 (%v)", len(files), files)
	}
	if files[0] != want {
		t.Fatalf("files[0] = %q, want %q", files[0], want)
	}
}

func TestCollectLogicalFilePaths_DedupesSharedPhysicalDirsAndCycles(t *testing.T) {
	t.Parallel()

	base := t.TempDir()
	physicalRoot := filepath.Join(base, "real")
	aliasRoot := filepath.Join(base, "alias")
	loopPath := filepath.Join(physicalRoot, "loop")

	if err := os.MkdirAll(physicalRoot, 0o755); err != nil {
		t.Fatalf("mkdir root: %v", err)
	}
	filePath := filepath.Join(physicalRoot, "Movie.mkv")
	if err := os.WriteFile(filePath, []byte("test"), 0o644); err != nil {
		t.Fatalf("write media file: %v", err)
	}
	if err := os.Symlink(physicalRoot, aliasRoot); err != nil {
		t.Skipf("symlinks not supported on this platform: %v", err)
	}
	if err := os.Symlink(physicalRoot, loopPath); err != nil {
		t.Skipf("symlinks not supported on this platform: %v", err)
	}

	files, walkFailures, err := collectLogicalFilePaths(t.Context(), []string{physicalRoot, aliasRoot}, "movie", nil)
	if err != nil {
		t.Fatalf("collect logical paths: %v", err)
	}
	if len(walkFailures) != 0 {
		t.Fatalf("walkFailures = %v, want none for a fully readable tree", walkFailures)
	}

	sort.Strings(files)
	want := []string{filepath.Join(physicalRoot, "Movie.mkv")}
	if len(files) != len(want) {
		t.Fatalf("files len = %d, want %d (%v)", len(files), len(want), files)
	}
	for i := range want {
		if files[i] != want[i] {
			t.Fatalf("files[%d] = %q, want %q", i, files[i], want[i])
		}
	}
}

func TestFailedProbeRepairPreservesExistingProbe(t *testing.T) {
	if !shouldPreserveExistingProbeAfterProbeFailure([]string{"probe_repair"}, nil, false) {
		t.Fatal("migration-triggered repair failure would overwrite existing probe metadata")
	}
	if shouldPreserveExistingProbeAfterProbeFailure([]string{"probe_repair", "mtime_changed"}, nil, false) {
		t.Fatal("changed source must not preserve stale probe metadata")
	}
	if !shouldPreserveExistingProbeAfterProbeFailure([]string{"probe_repair", "root_assignment_changed", "group_assignment_changed"}, nil, false) {
		t.Fatal("identity-only changes must preserve probe metadata when repair probing fails")
	}
	if shouldPreserveExistingProbeAfterProbeFailure([]string{"probe_repair", "size_changed", "root_assignment_changed"}, nil, false) {
		t.Fatal("byte changes must not preserve stale probe metadata")
	}
	if !shouldPreserveExistingProbeAfterProbeFailure([]string{"probe_repair", "external_subtitle_changed"}, nil, false) {
		t.Fatal("subtitle-only changes must preserve probe metadata when repair probing fails")
	}
	if !shouldPreserveExistingProbeAfterProbeFailure([]string{"probe_repair", "external_subtitle_missing", "group_assignment_changed"}, nil, false) {
		t.Fatal("missing subtitle and identity changes must preserve probe metadata when repair probing fails")
	}
	if !shouldPreserveExistingProbeAfterProbeFailure([]string{"external_subtitle_changed"}, nil, true) {
		t.Fatal("a standing rejection must preserve probe metadata like a failed repair")
	}
}

// collectLogicalFilePaths walks the given roots and returns the media files
// found, plus how many entries the walk could not read or resolve.
//
// walkLogicalTree deliberately swallows per-entry Lstat/ReadDir failures so one
// bad file cannot abort a scan of a million. That makes the returned list
// non-authoritative wherever a failure occurred: a mount that dies partway
// through traversal yields a short list that looks exactly like a large
// deletion.
//
// The second return value is the logical path of every entry the walk could
// not read or resolve. Callers must treat those paths as unreconcilable —
// anything cataloged at or under one of them may exist without having been
// seen. Scoping the protection to those paths rather than to the whole root
// matters: a dangling symlink is permanent, and protecting its entire library
// root would suppress missing-file reconciliation there on every future scan.
func collectLogicalFilePaths(ctx context.Context, walkRoots []string, libraryType string, libraryRoots []string) ([]string, []string, error) {
	filePaths, walkFailures, _, err := collectLogicalFilePathsAndSidecars(ctx, walkRoots, libraryType, libraryRoots)
	return filePaths, walkFailures, err
}
