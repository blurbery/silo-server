package scanner

import (
	"cmp"
	"context"
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/Silo-Server/silo-server/internal/catalog"
	"github.com/Silo-Server/silo-server/internal/models"
)

func TestBookScanCleanupScopeDB(t *testing.T) {
	for _, tc := range []struct {
		kind, scan string
	}{
		{"audiobooks", "subtree"},
		{"audiobooks", "file"},
		{"audiobooks", "disc file"},
		{"ebooks", "subtree"},
		{"ebooks", "file"},
		{"audiobooks", "vanished"},
		{"audiobooks", "vanished with parent"},
		{"audiobooks", "vanished directory"},
		{"ebooks", "vanished"},
		{"audiobooks", "full"},
		{"ebooks", "full"},
	} {
		t.Run(tc.kind+"/"+tc.scan, func(t *testing.T) {
			checkBookScanCleanupScope(t, tc.kind, tc.scan)
		})
	}
}

func checkBookScanCleanupScope(t *testing.T, libraryKind, scan string) {
	pool := newScannerTestPool(t)
	folder, root := newBookCleanupFolder(t, pool, libraryKind)
	probe := fakeAudiobookFFprobe(t)
	scope := filepath.Join(root, "Scanned")
	outside := filepath.Join(root, "Scanned-sibling")
	audio := seedMissingBookForScope(t, pool, folder.ID, "audiobook", filepath.Join(outside, "Held.m4b"))
	protected := filepath.Join(outside, "Protected")
	ebook := seedMissingBookForScope(t, pool, folder.ID, "ebook", filepath.Join(protected, "Book.epub"))
	addBookCleanupRoot(t, pool, folder, protected)
	if scan == "full" {
		// The previously protected root is reachable again.
		if err := writeBookFile(filepath.Join(protected, "other.txt"), []byte("mounted")); err != nil {
			t.Fatal(err)
		}
	}

	// Build the same orphan states as a prior scan: one held by
	// the removal grace, the other under a protected prefix.
	grace := time.Hour
	library := catalog.NewLibraryItemRepository(pool).WithRemovalGrace(grace)
	removed, deleted, _, err := library.ReconcileFolderMembership(t.Context(), folder.ID, []string{protected})
	if err != nil || removed != 2 || deleted != 0 {
		t.Fatalf("initial cleanup: removed %d memberships and %d items, error %v", removed, deleted, err)
	}
	itemType, ext := "audiobook", ".m4b"
	data := []byte("audio")
	if libraryKind == "ebooks" {
		itemType, ext = "ebook", ".epub"
		data = readBookCleanupEPUB(t)
	}
	present := filepath.Join(scope, "Present"+ext)
	if scan == "disc file" {
		present = filepath.Join(scope, "CD1", "Present"+ext)
	}
	if err := writeBookFile(present, data); err != nil {
		t.Fatal(err)
	}
	untouched := seedMissingBookForScope(t, pool, folder.ID, itemType, filepath.Join(outside, "Still linked"+ext))
	goneDir := scope
	// In the audio vanished-file case the parent gets scanned too
	// when it exists; use a deleted parent to exercise the exact sweep.
	if scan == "vanished" || scan == "vanished directory" {
		goneDir = filepath.Join(root, "Gone directory")
	}
	gone := seedMissingBookForScope(t, pool, folder.ID, itemType, filepath.Join(goneDir, "Gone"+ext))
	var sibling bookCleanupRow
	if scan == "vanished with parent" {
		sibling = seedMissingBookForScope(t, pool, folder.ID, itemType, filepath.Join(goneDir, "Also gone"+ext))
	}
	if scan != "vanished" {
		// A missing file in scope selects the orphan. The sibling
		// under the unreachable root must still protect the item.
		if _, err := pool.Exec(t.Context(), `
			INSERT INTO media_files (content_id, media_folder_id, file_path, file_size, missing_since)
			VALUES ($1, $2, $3, 4, now())
		`, ebook.contentID, folder.ID, filepath.Join(scope, "Other copy.epub")); err != nil {
			t.Fatal(err)
		}
	}
	ageMissingBookCleanupRows(t, pool, folder.ID)
	if libraryKind == "audiobooks" && scan == "subtree" {
		// An old path in scope selects the orphan. The recently missing
		// copy outside the scope still grants the item its removal grace.
		if _, err := pool.Exec(t.Context(), `
			UPDATE media_files SET missing_since = now() WHERE id = $1;
		`, audio.fileID); err != nil {
			t.Fatal(err)
		}
		if _, err := pool.Exec(t.Context(), `
			INSERT INTO media_files (content_id, media_folder_id, file_path, file_size, missing_since)
			VALUES ($1, $2, $3, 4, now() - interval '2 hours')
		`, audio.contentID, folder.ID, filepath.Join(scope, "Old copy.m4b")); err != nil {
			t.Fatal(err)
		}
	}
	seedBookCleanupProgress(t, pool, audio, ebook)

	s := NewScanner(NewFileRepository(pool), probe, nil, 1, true, grace)
	switch scan {
	case "subtree":
		_, err = s.ScanSubtree(t.Context(), folder, scope)
	case "file", "disc file":
		err = s.ScanFile(t.Context(), present, folder)
	case "vanished", "vanished with parent":
		err = s.ScanFile(t.Context(), gone.path, folder)
	case "vanished directory":
		_, err = s.ScanSubtree(t.Context(), folder, goneDir)
	case "full":
		_, err = s.ScanFolder(t.Context(), folder)
	}
	if err != nil {
		t.Fatal(err)
	}
	partial := scan != "full"
	fileOnly := libraryKind == "ebooks" && scan == "file"
	assertBookCleanupRows(t, pool, gone, fileOnly, fileOnly)
	if sibling.fileID != 0 {
		assertBookCleanupRows(t, pool, sibling, false, false)
	}
	assertBookCleanupRows(t, pool, audio, partial, false)
	assertBookCleanupRows(t, pool, ebook, partial, false)
	assertBookCleanupRows(t, pool, untouched, partial, partial)
	assertBookCleanupProgress(t, pool, audio, ebook, partial)
}

// Removing a folder from a book library hides its books, though their files are
// still on disk. Their items and progress are held and come back with the folder,
// or with the same files in another one. A folder replaced by one without books,
// or by one that is offline, changes nothing yet.
func TestRemovedBookFolderDB(t *testing.T) {
	for _, kind := range []string{"ebooks", "audiobooks"} {
		t.Run(kind, func(t *testing.T) {
			lib, savePaths, scan := newRemovedFolderLibrary(t, kind)

			shelf, copied := t.TempDir(), t.TempDir()
			name := "book.epub"
			inDir := func(dir string) string { return "../" + filepath.Base(dir) + "/Book/" + name }
			if kind == "ebooks" {
				lib.epub(inDir(shelf), epubInfo("Book", "Author"))
			} else {
				name = "book.mp3"
				lib.audio(inDir(shelf), `"album":"Book","artist":"Author"`)
			}
			copyTo := func(dir string) {
				t.Helper()
				if err := os.CopyFS(dir, os.DirFS(filepath.Join(shelf, "Book"))); err != nil {
					t.Fatal(err)
				}
				info, err := os.Stat(filepath.Join(shelf, "Book", name))
				if err != nil {
					t.Fatal(err)
				}
				if err := os.Chtimes(filepath.Join(dir, name), info.ModTime(), info.ModTime()); err != nil {
					t.Fatal(err)
				}
			}
			copyTo(lib.path("Kept")) // a second copy, which is a book of its own
			scan(lib.root, shelf)
			id, kept := lib.id(inDir(shelf)), lib.id("Kept/"+name)
			if id == kept {
				t.Fatalf("both copies are item %s", id)
			}
			var audio, ebook bookCleanupRow
			row := bookCleanupRow{contentID: id}
			if _, err := fmt.Sscan(lib.value(inDir(shelf), "mf.id"), &row.fileID); err != nil {
				t.Fatal(err)
			}
			if kind == "ebooks" {
				ebook = row
			} else {
				audio = row
			}
			seedBookCleanupProgress(t, lib.pool, audio, ebook)
			check := func(step string, want bool) {
				t.Helper()
				var item, file, membership bool
				if err := lib.pool.QueryRow(t.Context(), `
					SELECT EXISTS (SELECT 1 FROM media_items WHERE content_id = $1),
					       EXISTS (SELECT 1 FROM media_files WHERE content_id = $1 AND missing_since IS NULL),
					       EXISTS (SELECT 1 FROM media_item_libraries WHERE content_id = $1 AND media_folder_id = $2)
				`, id, lib.folder.ID).Scan(&item, &file, &membership); err != nil {
					t.Fatal(err)
				}
				if !item || file != want || membership != want {
					t.Fatalf("%s: item/present file/membership = %v/%v/%v, want true/%v/%v", step, item, file, membership, want, want)
				}
				assertBookCleanupProgress(t, lib.pool, audio, ebook, kind == "ebooks")
			}

			scan(lib.root, t.TempDir())
			check("replaced by an empty folder", true)
			scan(lib.root, filepath.Join(t.TempDir(), "offline"))
			check("replaced by an offline folder", true)
			savePaths(lib.root, shelf)
			lib.folder.Paths = []string{lib.root}
			lib.scan()
			check("put back while the scan ran", true)

			scan(lib.root)
			check("removed", false)
			lib.rename("Kept", "Renamed")
			lib.scan()
			lib.wantValue("renamed beside a removed copy", "Renamed/"+name, "mi.content_id", kept)
			scan(lib.root, shelf)
			check("put back", true)

			copyTo(filepath.Join(copied, "Book"))
			scan(lib.root, copied)
			check("replaced by a copy", true)
			lib.wantValue("replaced by a copy", inDir(copied), "mi.content_id", id)
		})
	}
}

// A title with a file in a removed folder and another in a folder the library keeps
// stays listed: only the file in the removed folder is hidden, until that folder is back.
func TestBookAlsoInRemovedFolderStaysListedDB(t *testing.T) {
	for _, kind := range []string{"ebooks", "audiobooks"} {
		t.Run(kind, func(t *testing.T) {
			lib, _, scan := newRemovedFolderLibrary(t, kind)
			shelf := t.TempDir()
			removed, kept := "../"+filepath.Base(shelf)+"/Book/", "Kept/"
			if kind == "ebooks" { // two formats of one book share an item
				author := fmt.Sprintf("Author %d", lib.folder.ID)
				removed, kept = removed+"book.epub", kept+"book.fb2"
				lib.epub(removed, epubInfo("Book", author))
				lib.fb2(kept, "Book", author)
				scan(lib.root, shelf)
			} else { // an admin merged two folders into one item
				removed, kept = removed+"one.mp3", kept+"two.mp3"
				lib.audio(removed, `"title":"Book"`)
				lib.audio(kept, `"title":"Book"`)
				scan(lib.root, shelf)
				id, other := lib.id(removed), lib.id(kept)
				for _, table := range []string{"media_files", "media_item_roots", "book_info_files"} {
					lib.exec(`UPDATE `+table+` SET content_id = $1 WHERE content_id = $2`, id, other)
				}
				lib.exec(`DELETE FROM media_items WHERE content_id = $1`, other)
			}
			id := lib.id(removed)
			check := func(step string, wantRemoved bool) {
				t.Helper()
				lib.wantValue(step, kept, "mi.content_id", id)
				lib.wantValue(step, kept, `EXISTS (SELECT 1 FROM media_item_libraries l
					WHERE l.content_id = mi.content_id AND l.media_folder_id = mf.media_folder_id)`, "true")
				lib.wantValue(step, kept, `SELECT o.missing_since IS NULL FROM media_files o
					WHERE o.content_id = mi.content_id AND o.id <> mf.id`, fmt.Sprint(wantRemoved))
			}
			check("before", true)
			scan(lib.root)
			check("removed", false)
			scan(lib.root, shelf)
			check("put back", true)
		})
	}
}

// Two libraries overlap, and the folder both have is removed from the one that indexed
// it last, which owns its file rows. The other library's book stays there and readable,
// also when a copy of the folder takes its place. After the other library's next scan
// only that one lists the book.
func TestRemovedFolderStaysInOverlappingLibraryDB(t *testing.T) {
	for _, kind := range []string{"ebooks", "audiobooks"} {
		t.Run(kind, func(t *testing.T) {
			outer, _, scanOuter := newRemovedFolderLibrary(t, kind)
			inner, _, scanInner := newRemovedFolderLibrary(t, kind)
			shelf, name := outer.path("Shelf"), "Shelf/Book/book.epub"
			author := fmt.Sprintf("Author %d", outer.folder.ID)
			if kind == "ebooks" {
				outer.epub(name, epubInfo("Book", author))
				inner.epub("Other/other.epub", epubInfo("Other", author))
			} else { // tagged so that both libraries share one item
				name = "Shelf/Book/book.mp3"
				outer.audio(name, `"album":"Book","artist":"`+author+`","narrator":"Narrator","date":"2015"`)
				inner.audio("Other/other.mp3", `"album":"Other","artist":"`+author+`"`)
			}
			scanOuter(outer.root)
			var id string
			var fileID int
			check := func(step string, wantOwner int, wantInner bool) {
				t.Helper()
				var gotID string
				var gotFile, owner int
				var present, inOuter, inInner bool
				if err := outer.pool.QueryRow(t.Context(), `
					SELECT content_id, id, media_folder_id, missing_since IS NULL,
					       EXISTS (SELECT 1 FROM media_item_libraries l WHERE l.content_id = mf.content_id AND l.media_folder_id = $2),
					       EXISTS (SELECT 1 FROM media_item_libraries l WHERE l.content_id = mf.content_id AND l.media_folder_id = $3)
					FROM media_files mf WHERE file_path = $1
				`, outer.path(name), outer.folder.ID, inner.folder.ID).Scan(&gotID, &gotFile, &owner, &present, &inOuter, &inInner); err != nil {
					t.Fatalf("%s: %v", step, err)
				}
				if id == "" {
					id, fileID = gotID, gotFile
				}
				if gotID != id || gotFile != fileID || owner != wantOwner || !present || !inOuter || inInner != wantInner {
					t.Fatalf("%s: item %s, file %d, owner %d, present/outer/inner = %v/%v/%v, want item %s, file %d, owner %d, true/true/%v",
						step, gotID, gotFile, owner, present, inOuter, inInner, id, fileID, wantOwner, wantInner)
				}
			}
			check("first library", outer.folder.ID, false)
			scanInner(inner.root, shelf)
			check("both libraries", inner.folder.ID, true)
			scanInner(inner.root)
			check("removed from one", inner.folder.ID, true)
			if kind == "ebooks" {
				copied := t.TempDir()
				if err := os.CopyFS(copied, os.DirFS(shelf)); err != nil {
					t.Fatal(err)
				}
				info, err := os.Stat(outer.path(name))
				if err != nil {
					t.Fatal(err)
				}
				if err := os.Chtimes(filepath.Join(copied, "Book", filepath.Base(name)), info.ModTime(), info.ModTime()); err != nil {
					t.Fatal(err)
				}
				scanInner(inner.root, copied)
				check("replaced by a copy", inner.folder.ID, true)
			}
			scanOuter(outer.root)
			check("other library scanned", outer.folder.ID, true)
			scanInner(inner.folder.Paths...)
			check("both scanned", outer.folder.ID, false)
		})
	}
}

// newRemovedFolderLibrary returns a library whose scans empty the trash after an
// hour. savePaths stores its paths, and scan stores them and then scans it.
func newRemovedFolderLibrary(t *testing.T, kind string) (lib *bookInfoLibrary, savePaths, scan func(paths ...string)) {
	t.Helper()
	lib = newBookInfoLibrary(t, kind)
	lib.scanner = NewScanner(NewFileRepository(lib.pool), lib.scanner.ffprobePath, nil, 1, true, time.Hour)
	t.Cleanup(func() {
		_, _ = lib.pool.Exec(context.Background(), `DELETE FROM media_folder_paths WHERE media_folder_id = $1`, lib.folder.ID)
	})
	savePaths = func(paths ...string) {
		t.Helper()
		lib.exec(`DELETE FROM media_folder_paths WHERE media_folder_id = $1`, lib.folder.ID)
		lib.exec(`INSERT INTO media_folder_paths (media_folder_id, path) SELECT $1, unnest($2::text[])`, lib.folder.ID, paths)
	}
	return lib, savePaths, func(paths ...string) {
		t.Helper()
		savePaths(paths...)
		lib.folder.Paths = paths
		lib.scan()
	}
}

func newBookCleanupFolder(t *testing.T, pool *pgxpool.Pool, kind string) (*models.MediaFolder, string) {
	t.Helper()
	root := t.TempDir()
	id := seedDeadRootTestFolder(t, pool, kind, fmt.Sprintf("book-cleanup-%d", time.Now().UnixNano()))
	folder := &models.MediaFolder{ID: id, Type: kind, Enabled: true}
	t.Cleanup(func() {
		_, _ = pool.Exec(context.Background(), `
			DELETE FROM media_items WHERE content_id IN (
				SELECT content_id FROM media_item_libraries WHERE media_folder_id = $1
			)
		`, id)
	})
	addBookCleanupRoot(t, pool, folder, root)
	return folder, root
}

func addBookCleanupRoot(t *testing.T, pool *pgxpool.Pool, folder *models.MediaFolder, path string) {
	t.Helper()
	folder.Paths = append(folder.Paths, path)
	if _, err := pool.Exec(t.Context(), `
		INSERT INTO media_folder_paths (media_folder_id, path) VALUES ($1, $2)
	`, folder.ID, path); err != nil {
		t.Fatal(err)
	}
}

func ageMissingBookCleanupRows(t *testing.T, pool *pgxpool.Pool, folderID int) {
	t.Helper()
	if _, err := pool.Exec(t.Context(), `
		UPDATE media_files SET missing_since = now() - interval '2 hours'
		WHERE media_folder_id = $1
	`, folderID); err != nil {
		t.Fatal(err)
	}
}

func readBookCleanupEPUB(t *testing.T) []byte {
	t.Helper()
	data, err := os.ReadFile(writeTestEPUB(t, nil))
	if err != nil {
		t.Fatal(err)
	}
	return data
}

type bookCleanupRow struct {
	contentID string
	path      string
	fileID    int
}

func seedMissingBookForScope(t *testing.T, pool *pgxpool.Pool, folderID int, itemType, path string) bookCleanupRow {
	t.Helper()
	row := bookCleanupRow{contentID: fmt.Sprintf("book-cleanup-%d-%s", folderID, filepath.Join(filepath.Base(filepath.Dir(path)), filepath.Base(path))), path: path}
	t.Cleanup(func() {
		_, _ = pool.Exec(context.Background(), `DELETE FROM media_items WHERE content_id = $1`, row.contentID)
	})
	if _, err := pool.Exec(t.Context(), `
		WITH item AS (
			INSERT INTO media_items (content_id, type, title, status) VALUES ($1, $2, $1, 'local')
			RETURNING content_id
		)
		INSERT INTO media_item_libraries (content_id, media_folder_id) SELECT content_id, $3 FROM item
	`, row.contentID, itemType, folderID); err != nil {
		t.Fatal(err)
	}
	if err := pool.QueryRow(t.Context(), `
		INSERT INTO media_files (content_id, media_folder_id, file_path, file_size, missing_since)
		VALUES ($1, $2, $3, 4, now()) RETURNING id
	`, row.contentID, folderID, path).Scan(&row.fileID); err != nil {
		t.Fatal(err)
	}
	return row
}

func seedBookCleanupProgress(t *testing.T, pool *pgxpool.Pool, audio, ebook bookCleanupRow) {
	t.Helper()
	var userID int
	if err := pool.QueryRow(t.Context(), `
		INSERT INTO users (username, role) VALUES ($1, 'user') RETURNING id
	`, cmp.Or(audio.contentID, ebook.contentID)).Scan(&userID); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		_, _ = pool.Exec(context.Background(), `DELETE FROM users WHERE id = $1`, userID)
	})
	if _, err := pool.Exec(t.Context(), `
		WITH watched AS (
			INSERT INTO user_watch_progress (user_id, profile_id, media_item_id, position_seconds)
			SELECT $1, 'reader', $2, 60 WHERE $2 <> ''
		), reading AS (
			INSERT INTO ebook_reader_progress (user_id, profile_id, content_id, file_id, location, progress)
			SELECT $1, 'reader', $3, $4, 'page 2', 0.5 WHERE $3 <> ''
		)
		INSERT INTO ebook_reader_annotations (id, user_id, profile_id, content_id, kind, location)
		SELECT $3, $1, 'reader', $3, 'bookmark', 'page 2' WHERE $3 <> ''
	`, userID, audio.contentID, ebook.contentID, ebook.fileID); err != nil {
		t.Fatal(err)
	}
}

func assertBookCleanupRows(t *testing.T, pool *pgxpool.Pool, row bookCleanupRow, wantKept, wantMembership bool) {
	t.Helper()
	var item, file, membership bool
	if err := pool.QueryRow(t.Context(), `
		SELECT EXISTS (SELECT 1 FROM media_items WHERE content_id = $1),
		       EXISTS (SELECT 1 FROM media_files WHERE id = $2 AND content_id = $1 AND missing_since IS NOT NULL),
		       EXISTS (SELECT 1 FROM media_item_libraries WHERE content_id = $1)
	`, row.contentID, row.fileID).Scan(&item, &file, &membership); err != nil {
		t.Fatal(err)
	}
	if item != wantKept || file != wantKept || membership != wantMembership {
		t.Errorf("%s item/file/membership = %v/%v/%v, want %v/%v/%v", row.contentID, item, file, membership, wantKept, wantKept, wantMembership)
	}
}

func assertBookCleanupProgress(t *testing.T, pool *pgxpool.Pool, audio, ebook bookCleanupRow, wantReading bool) {
	t.Helper()
	var watched, read, annotated bool
	if err := pool.QueryRow(t.Context(), `
		SELECT EXISTS (SELECT 1 FROM user_watch_progress WHERE media_item_id = $1),
		       EXISTS (SELECT 1 FROM ebook_reader_progress WHERE content_id = $2),
		       EXISTS (SELECT 1 FROM ebook_reader_annotations WHERE content_id = $2)
	`, audio.contentID, ebook.contentID).Scan(&watched, &read, &annotated); err != nil {
		t.Fatal(err)
	}
	wantWatch := audio.contentID != ""
	if watched != wantWatch || read != wantReading || annotated != wantReading {
		t.Errorf("watch progress = %v, reader progress = %v, annotation = %v; want %v, %v, %v",
			watched, read, annotated, wantWatch, wantReading, wantReading)
	}
}
