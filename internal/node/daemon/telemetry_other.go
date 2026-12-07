//go:build !windows && !linux && !darwin && !freebsd && !openbsd && !netbsd

package daemon

func readMemoryStats() (total uint64, used uint64) {
	return 0, 0
}

func readDiskStats(_ string) (total uint64, used uint64) {
	return 0, 0
}
