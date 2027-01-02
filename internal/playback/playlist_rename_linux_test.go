package playback

import (
	"encoding/binary"
	"os"
	"path/filepath"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

func TestWatchDirRenameInotifyWakesAndCleansUp(t *testing.T) {
	dir := t.TempDir()
	slotsBefore := len(playlistWatches)
	stop := make(chan struct{})
	ready := watchDirRename(dir, "seg_00000.ts", stop, 5*time.Second)
	if ready == nil {
		t.Fatal("expected non-nil inotify wakeup channel on Linux")
	}

	// Atomic rename of target file wakes ready promptly.
	tmpFile := filepath.Join(dir, "seg_00000.ts.tmp")
	if err := os.WriteFile(tmpFile, []byte("payload"), 0o600); err != nil {
		t.Fatal(err)
	}
	start := time.Now()
	if err := os.Rename(tmpFile, filepath.Join(dir, "seg_00000.ts")); err != nil {
		t.Fatal(err)
	}
	select {
	case _, ok := <-ready:
		if !ok {
			t.Fatal("ready channel closed before wakeup")
		}
		if elapsed := time.Since(start); elapsed > 500*time.Millisecond {
			t.Fatalf("inotify wakeup took %s, want immediate", elapsed)
		}
	case <-time.After(time.Second):
		t.Fatal("timed out waiting for inotify rename wakeup")
	}

	// Closing stop terminates the watcher goroutine and releases its slot immediately.
	close(stop)
	select {
	case _, ok := <-ready:
		if ok {
			// Drain any buffered wakeup, then wait for close.
			select {
			case <-ready:
			case <-time.After(time.Second):
				t.Fatal("watcher did not close after stop")
			}
		}
	case <-time.After(time.Second):
		t.Fatal("watcher goroutine did not exit after stop")
	}
	if got := len(playlistWatches); got > slotsBefore {
		t.Fatalf("playlistWatches slot leak: before=%d after=%d", slotsBefore, got)
	}
}

func TestInotifyBufferHasNameMatchesTheWholeName(t *testing.T) {
	event := func(name string) []byte {
		padded := make([]byte, (len(name)/16+1)*16)
		copy(padded, name)
		buf := make([]byte, unix.SizeofInotifyEvent, unix.SizeofInotifyEvent+len(padded))
		binary.NativeEndian.PutUint32(buf[12:], uint32(len(padded)))
		return append(buf, padded...)
	}
	target := []byte("seg_00000.ts")
	others := append(event("other.ts"), event("seg_00000.ts.tmp")...)
	if inotifyBufferHasName(others, target) {
		t.Error("renames of other files matched the target")
	}
	if !inotifyBufferHasName(append(others, event("seg_00000.ts")...), target) {
		t.Error("the target's rename after others was missed")
	}
}
