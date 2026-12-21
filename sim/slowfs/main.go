// slowfs mounts a loopback FUSE filesystem that imitates a slow network share.
// Listing a folder below one chosen top-level folder takes a fixed time; the
// chosen folder itself, every other folder, stat and reads stay fast. It never
// changes a file.
//
// Both settings are read from a control directory on every call, so a run can
// change them while Silo is running:
//
//	<control>/slow_under   top-level folder whose subfolders list slowly
//	<control>/ms_per_dir   milliseconds each such listing takes (absent or 0: none)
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

type slowNode struct {
	fs.LoopbackNode
}

func (n *slowNode) OpendirHandle(ctx context.Context, flags uint32) (fs.FileHandle, uint32, syscall.Errno) {
	rel := n.Path(n.Root())
	if top := readControl("slow_under"); top != "" && strings.HasPrefix(rel, top+"/") {
		if ms, _ := strconv.Atoi(readControl("ms_per_dir")); ms > 0 {
			time.Sleep(time.Duration(ms) * time.Millisecond)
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
		_ = server.Unmount()
	}()
	server.Wait()
}
