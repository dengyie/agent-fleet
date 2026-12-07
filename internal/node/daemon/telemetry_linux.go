//go:build linux

package daemon

import (
	"bufio"
	"os"
	"strconv"
	"strings"
)

func readMemoryStats() (total uint64, used uint64) {
	return readLinuxMeminfo("/proc/meminfo")
}

func readLinuxMeminfo(path string) (total uint64, used uint64) {
	f, err := os.Open(path)
	if err != nil {
		return 0, 0
	}
	defer f.Close()

	var memTotalKB, memAvailKB, memFreeKB uint64
	var hasAvail bool

	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		fields := strings.Fields(scanner.Text())
		if len(fields) < 2 {
			continue
		}
		val, err := strconv.ParseUint(fields[1], 10, 64)
		if err != nil {
			continue
		}
		switch fields[0] {
		case "MemTotal:":
			memTotalKB = val
		case "MemAvailable:":
			memAvailKB = val
			hasAvail = true
		case "MemFree:":
			memFreeKB = val
		}
	}

	total = memTotalKB * 1024
	availKB := memFreeKB
	if hasAvail {
		availKB = memAvailKB
	}
	if memTotalKB >= availKB {
		used = (memTotalKB - availKB) * 1024
	}
	return total, used
}
