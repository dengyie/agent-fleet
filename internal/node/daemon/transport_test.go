package daemon

import (
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
)

func TestTransportDownloadHTTPClientPreservesProxyAndTimeout(t *testing.T) {
	for _, mode := range []string{config.ProxyModeDirect, config.ProxyModeSystem, config.ProxyModeAuto} {
		t.Run("mode-"+mode, func(t *testing.T) {
			tr := NewTransport(mode)
			if mode == config.ProxyModeAuto {
				tr.remember(config.ProxyModeSystem)
			}

			stdClient := tr.HTTPClient()
			if stdClient.Timeout != 30*time.Second {
				t.Fatalf("HTTPClient().Timeout = %v, want 30s", stdClient.Timeout)
			}

			dlClient := tr.DownloadHTTPClient(5 * time.Minute)
			if dlClient.Timeout != 5*time.Minute {
				t.Fatalf("DownloadHTTPClient(5m).Timeout = %v, want 5m", dlClient.Timeout)
			}
			if dlClient.Transport != stdClient.Transport {
				t.Fatalf("DownloadHTTPClient did not preserve active proxy Transport pointer")
			}

			defaultDL := tr.DownloadHTTPClient(0)
			if defaultDL.Timeout != 5*time.Minute {
				t.Fatalf("DownloadHTTPClient(0).Timeout = %v, want 5m", defaultDL.Timeout)
			}
			if defaultDL.Transport != stdClient.Transport {
				t.Fatalf("DownloadHTTPClient(0) did not preserve active proxy Transport pointer")
			}

			if tr.HTTPClient().Timeout != 30*time.Second {
				t.Fatalf("HTTPClient().Timeout mutated to %v, want 30s", tr.HTTPClient().Timeout)
			}
		})
	}

	var nilTr *Transport
	if c := nilTr.DownloadHTTPClient(0); c == nil || c.Timeout != 5*time.Minute {
		t.Fatalf("nil Transport DownloadHTTPClient(0) = %+v, want 5m timeout", c)
	}
}
