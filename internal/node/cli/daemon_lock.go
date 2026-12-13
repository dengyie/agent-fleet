package cli

import (
	"crypto/sha256"
	"encoding/hex"
	"path/filepath"
	"runtime"
	"strings"
)

// daemonInstanceLockKey derives the canonical config path and 16-char SHA-256
// hex identifier used to scope the single-instance OS lock per config file.
func daemonInstanceLockKey(cfgPath string) (canonicalPath, hashHex string) {
	cleaned := filepath.Clean(strings.TrimSpace(cfgPath))
	canonicalPath, err := filepath.Abs(cleaned)
	if err != nil {
		canonicalPath = cleaned
	}
	hashInput := canonicalPath
	if runtime.GOOS == "windows" {
		hashInput = strings.ToLower(hashInput)
	}
	sum := sha256.Sum256([]byte(hashInput))
	return canonicalPath, hex.EncodeToString(sum[:])[:16]
}
