//go:build darwin

package daemon

import "golang.org/x/sys/unix"

func readMemoryStats() (total uint64, used uint64) {
	if totalBytes, err := unix.SysctlUint64("hw.memsize"); err == nil {
		return totalBytes, 0
	}
	return 0, 0
}
