// slowfs mounts a loopback FUSE filesystem that imitates a slow shared
// folder, such as Docker Desktop's file sharing on macOS:
//
//   - Opening a directory takes ms-per-entry milliseconds for each entry in
//     it, as if the host enumerated the whole folder first. A folder with a
//     few hundred entries takes seconds; a movie folder with one file takes
//     milliseconds. stat stays fast.
//   - While the hang file names an entry, stat and lookup of that entry block,
//     imitating a mount that stopped answering (a wedged NFS or SMB share).
//
// Both are read from a control directory on every call, so a run can switch
// them on and off while Silo is running:
//
//	<control>/ms_per_entry   integer milliseconds per entry (absent or 0: none)
//	<control>/hang           entry name whose stat and lookup block
package main

import (
	"context"
	"flag"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/hanwen/go-fuse/v2/fs"
	"github.com/hanwen/go-fuse/v2/fuse"
)

var control string

func readControl(name string) string {
	b, err := os.ReadFile(filepath.Join(control, name))
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(b))
}

// waitWhileHung blocks while the hang file names name, for at most ten
// minutes so a forgotten switch cannot wedge the runner.
func waitWhileHung(name string) {
	deadline := time.Now().Add(10 * time.Minute)
	logged := false
	for readControl("hang") == name && time.Now().Before(deadline) {
		if !logged {
			log.Printf("hang: blocking stat/lookup of %q", name)
			logged = true
		}
		time.Sleep(200 * time.Millisecond)
	}
}

type slowNode struct {
	fs.LoopbackNode
}

func (n *slowNode) backingPath() string {
	return filepath.Join(n.RootData.Path, n.Path(n.Root()))
}

func (n *slowNode) Lookup(ctx context.Context, name string, out *fuse.EntryOut) (*fs.Inode, syscall.Errno) {
	waitWhileHung(name)
	return n.LoopbackNode.Lookup(ctx, name, out)
}

func (n *slowNode) Getattr(ctx context.Context, f fs.FileHandle, out *fuse.AttrOut) syscall.Errno {
	if &n.Inode != n.Root() {
		waitWhileHung(filepath.Base(n.Path(n.Root())))
	}
	return n.LoopbackNode.Getattr(ctx, f, out)
}

func (n *slowNode) OpendirHandle(ctx context.Context, flags uint32) (fs.FileHandle, uint32, syscall.Errno) {
	if ms, _ := strconv.Atoi(readControl("ms_per_entry")); ms > 0 {
		if entries, err := os.ReadDir(n.backingPath()); err == nil && len(entries) > 0 {
			delay := time.Duration(ms*len(entries)) * time.Millisecond
			start := time.Now()
			time.Sleep(delay)
			if delay >= time.Second {
				log.Printf("opendir %q: %d entries, %v", n.Path(n.Root()), len(entries), time.Since(start).Round(time.Millisecond))
			}
		}
	}
	return n.LoopbackNode.OpendirHandle(ctx, flags)
}

func main() {
	backing := flag.String("backing", "", "directory to serve")
	mountpoint := flag.String("mount", "", "where to mount it")
	flag.StringVar(&control, "control", "", "control directory")
	flag.Parse()
	if *backing == "" || *mountpoint == "" || control == "" {
		log.Fatal("need -backing, -mount and -control")
	}

	var st syscall.Stat_t
	if err := syscall.Stat(*backing, &st); err != nil {
		log.Fatal(err)
	}
	root := &fs.LoopbackRoot{Path: *backing, Dev: uint64(st.Dev)}
	root.NewNode = func(rd *fs.LoopbackRoot, _ *fs.Inode, _ string, _ *syscall.Stat_t) fs.InodeEmbedder {
		return &slowNode{fs.LoopbackNode{RootData: rd}}
	}
	rootNode := root.NewNode(root, nil, "", &st)
	root.RootNode = rootNode

	cacheTimeout := 500 * time.Millisecond
	server, err := fs.Mount(*mountpoint, rootNode, &fs.Options{
		AttrTimeout:  &cacheTimeout,
		EntryTimeout: &cacheTimeout,
		MountOptions: fuse.MountOptions{FsName: "slowfs", Name: "slowfs"},
	})
	if err != nil {
		log.Fatal(err)
	}
	log.Printf("serving %s at %s", *backing, *mountpoint)

	sig := make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt, syscall.SIGTERM)
	go func() {
		<-sig
		_ = os.WriteFile(filepath.Join(control, "hang"), nil, 0o644)
		_ = server.Unmount()
	}()
	server.Wait()
}
