//go:build linux

package main

import (
	"log/slog"
	"os"
	"runtime/debug"
	"strconv"
	"strings"
)

func configureAutoMemoryLimit(logger *slog.Logger) {
	if strings.TrimSpace(os.Getenv("GOMEMLIMIT")) != "" {
		return
	}
	raw, err := os.ReadFile("/sys/fs/cgroup/memory.max")
	if err != nil {
		return
	}
	val := strings.TrimSpace(string(raw))
	if val == "" || val == "max" {
		return
	}
	limit, err := strconv.ParseInt(val, 10, 64)
	if err != nil || limit < 128*1024*1024 {
		return
	}
	softLimit := int64(float64(limit) * 0.75)
	debug.SetMemoryLimit(softLimit)
	if logger != nil {
		logger.Info("configured cgroup soft memory limit", "cgroup_max_bytes", limit, "gomemlimit_bytes", softLimit)
	}
}
