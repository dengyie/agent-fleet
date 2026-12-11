//go:build !windows

package updater

func swapExecutableForUpdate(exePath, newBinPath string) error {
	return SwapExecutable(exePath, newBinPath)
}
