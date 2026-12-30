//go:build !windows

package updater

// CleanupStaleHelpers is a no-op on non-Windows platforms.
func CleanupStaleHelpers(_ string) {}
