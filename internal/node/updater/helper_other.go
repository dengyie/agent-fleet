//go:build !windows

package updater

import "errors"

// RunUpgradeHelper is only valid on Windows, where the running executable is
// locked by the OS. It remains a stub on other platforms so the hidden CLI
// command stays cross-platform and cannot accidentally mutate a POSIX install.
func RunUpgradeHelper([]string) error {
	return errors.New("upgrade helper is only supported on Windows")
}
