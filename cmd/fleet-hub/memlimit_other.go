//go:build !linux

package main

import "log/slog"

func configureAutoMemoryLimit(_ *slog.Logger) {}
