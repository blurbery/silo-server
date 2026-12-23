package cache

import (
	"runtime"
	"strconv"
	"testing"
	"time"
)

func TestBoundedTTLCacheEvictsLeastRecentlyUsed(t *testing.T) {
	c := NewBoundedTTLCache[int](3)
	defer c.Close()

	c.Set("a", 1, time.Hour)
	c.Set("b", 2, time.Hour)
	c.Set("c", 3, time.Hour)
	// A read and an overwrite both count as a use, so "b" is now the oldest.
	if _, ok := c.Get("a"); !ok {
		t.Fatal(`Get("a") missed before the cache was full`)
	}
	c.Set("c", 30, time.Hour)
	c.Set("d", 4, time.Hour)

	if _, ok := c.Get("b"); ok {
		t.Fatal(`least recently used "b" was not evicted`)
	}
	for key, want := range map[string]int{"a": 1, "c": 30, "d": 4} {
		if got, ok := c.Get(key); !ok || got != want {
			t.Fatalf("Get(%q) = (%d, %v), want %d", key, got, ok, want)
		}
	}

	// Entries removed by expiry or invalidation must leave the use order too,
	// or a later eviction would pick a key that is already gone and let the
	// cache grow past its limit.
	c.Set("d", 4, -time.Second)
	c.sweep()
	c.Invalidate("a")
	c.InvalidatePrefix("c")
	if got := c.order.Len(); got != 0 {
		t.Fatalf("use order holds %d keys after every entry was removed, want 0", got)
	}
	for _, key := range []string{"e", "f", "g", "h"} {
		c.Set(key, 0, time.Hour)
	}
	if got := len(c.entries); got != 3 {
		t.Fatalf("cache holds %d entries, want its limit of 3", got)
	}
	if _, ok := c.Get("e"); ok {
		t.Fatal(`oldest entry "e" was not evicted after the cache refilled`)
	}
}

// TestSweepReleasesABurst: once a burst of keys has expired, the memory it
// took is free and the entries still live are kept.
func TestSweepReleasesABurst(t *testing.T) {
	c := newTTLCacheWithSweepInterval[[8]int64](time.Hour)
	defer c.Close()
	heap := func() int64 {
		runtime.GC()
		var m runtime.MemStats
		runtime.ReadMemStats(&m)
		return int64(m.HeapAlloc)
	}
	before := heap()
	for i := range 50_000 {
		c.Set(strconv.Itoa(i), [8]int64{}, 0)
	}
	c.Set("live", [8]int64{7}, time.Hour)
	full := heap() - before
	c.sweep()
	if v, ok := c.Get("live"); !ok || v[0] != 7 {
		t.Fatalf("the live entry = %v, %v after the sweep", v, ok)
	}
	if left := heap() - before; left > full/10 {
		t.Fatalf("the cache still holds %d of %d bytes after its keys expired", left, full)
	}
}
