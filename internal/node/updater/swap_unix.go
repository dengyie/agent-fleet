//go:build !windows

package updater

// SwapExecutable replaces an executable in place. POSIX permits renaming an
// executable while it is running, so no helper process is required.
func SwapExecutable(exePath, newBinPath string) error {
	return swapExecutableFiles(exePath, newBinPath)
}
