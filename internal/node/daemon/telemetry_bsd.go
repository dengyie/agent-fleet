//go:build freebsd || openbsd || netbsd

package daemon

func readMemoryStats() (total uint64, used uint64) {
	return 0, 0
}
