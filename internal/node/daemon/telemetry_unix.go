//go:build linux || darwin || freebsd || openbsd || netbsd

package daemon

import "golang.org/x/sys/unix"

func readDiskStats(path string) (total uint64, used uint64) {
	var stat unix.Statfs_t
	if err := unix.Statfs(path, &stat); err != nil {
		return 0, 0
	}
	bsize := uint64(stat.Bsize)
	total = stat.Blocks * bsize
	free := stat.Bavail * bsize
	if total >= free {
		used = total - free
	}
	return total, used
}
