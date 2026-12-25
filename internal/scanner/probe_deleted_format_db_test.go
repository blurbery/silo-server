package scanner

import (
	"fmt"
	"testing"
	"time"
)

// Probe only. A book has two formats and one file is deleted. The title stays; does
// the place saved from the deleted file?
func TestProbePlaceOfDeletedFormatDB(t *testing.T) {
	lib := newBookInfoLibrary(t, "ebooks")
	lib.scanner = NewScanner(NewFileRepository(lib.pool), lib.scanner.ffprobePath, nil, 1, true, time.Hour)
	author := fmt.Sprintf("Author %d", lib.folder.ID)
	lib.epub("Both/both.epub", epubInfo("Both", author))
	lib.fb2("Both/both.fb2", "Both", author)
	lib.scan()
	row := bookCleanupRow{contentID: lib.id("Both/both.epub")}
	lib.wantValue("joined", "Both/both.fb2", "mi.content_id", row.contentID)
	if _, err := fmt.Sscan(lib.value("Both/both.epub", "mf.id"), &row.fileID); err != nil {
		t.Fatal(err)
	}
	seedBookCleanupProgress(t, lib.pool, bookCleanupRow{}, row)
	lib.remove("Both/both.epub")
	lib.scan()
	assertBookCleanupProgress(t, lib.pool, bookCleanupRow{}, row, true)
	if t.Failed() {
		t.Fatal("place lost before the hold ended")
	}
	ageMissingBookCleanupRows(t, lib.pool, lib.folder.ID)
	lib.scan()
	lib.wantValue("after the hold", "Both/both.fb2", "mi.content_id", row.contentID)
	assertBookCleanupProgress(t, lib.pool, bookCleanupRow{}, row, true)
}
