//go:build windows

package cli

import (
	"errors"
	"fmt"
	"sync"

	"golang.org/x/sys/windows"
)

func acquireDaemonInstanceLock(cfgPath string) (func(), error) {
	canonicalPath, hashHex := daemonInstanceLockKey(cfgPath)
	name, err := windows.UTF16PtrFromString("Local\\AgentFleetDaemon-" + hashHex)
	if err != nil {
		return nil, fmt.Errorf("encode daemon instance lock name: %w", err)
	}
	handle, err := windows.CreateMutex(nil, false, name)
	if errors.Is(err, windows.ERROR_ALREADY_EXISTS) {
		if handle != 0 {
			_ = windows.CloseHandle(handle)
		}
		return nil, fmt.Errorf("agf daemon is already running for config %s", canonicalPath)
	}
	if err != nil {
		if handle != 0 {
			_ = windows.CloseHandle(handle)
		}
		return nil, fmt.Errorf("acquire daemon instance lock: %w", err)
	}
	var once sync.Once
	return func() {
		once.Do(func() {
			if handle != 0 {
				_ = windows.CloseHandle(handle)
			}
		})
	}, nil
}
