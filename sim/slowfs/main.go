// slowfs mounts a loopback FUSE filesystem that imitates a slow library share,
// such as a NAS whose disks are waking up: opening a directory takes a fixed
// number of milliseconds. Every other call is as fast as the backing disk.
//
// The delay is read from <control>/ms_per_listing on every call (absent or 0:
// none), so a run can switch it while Silo is running. Every directory opening
// is logged with its start and end time, so a run can be lined up with the
// database's statement log.
package main

import (
	"context"
	"flag"
	"fmt"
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

func delay() time.Duration {
	b, err := os.ReadFile(filepath.Join(control, "ms_per_listing"))
	if err != nil {
		return 0
	}
	ms, _ := strconv.Atoi(strings.TrimSpace(string(b)))
	return time.Duration(ms) * time.Millisecond
}

type slowNode struct {
	fs.LoopbackNode
}

func (n *slowNode) OpendirHandle(ctx context.Context, flags uint32) (fs.FileHandle, uint32, syscall.Errno) {
	path := n.Path(n.Root())
	start := time.Now()
	fmt.Printf("%d start %s\n", start.UnixMilli(), path)
	time.Sleep(delay())
	fh, fuseFlags, errno := n.LoopbackNode.OpendirHandle(ctx, flags)
	fmt.Printf("%d end %s\n", time.Now().UnixMilli(), path)
	return fh, fuseFlags, errno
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

	cacheTimeout := 100 * time.Millisecond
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
