//go:build !windows

package cli

func initCLIConsole() func() {
	return func() {}
}
