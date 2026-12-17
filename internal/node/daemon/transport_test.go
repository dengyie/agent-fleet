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

func TestTransportResetPreferred(t *testing.T) {
	autoTr := NewTransport(config.ProxyModeAuto)
	autoTr.remember(config.ProxyModeSystem)
	if got := autoTr.EffectiveMode(); got != config.ProxyModeSystem {
		t.Fatalf("EffectiveMode before reset = %q, want %q", got, config.ProxyModeSystem)
	}
	autoTr.ResetPreferred()
	if got := autoTr.EffectiveMode(); got != config.ProxyModeAuto {
		t.Fatalf("EffectiveMode after reset = %q, want %q", got, config.ProxyModeAuto)
	}
	if cands := autoTr.candidates(); len(cands) != 2 || cands[0] != config.ProxyModeDirect {
		t.Fatalf("candidates after reset = %v, want [direct system]", cands)
	}

	autoTr.remember(config.ProxyModeDirect)
	autoTr.ResetPreferred()
	if got := autoTr.EffectiveMode(); got != config.ProxyModeAuto {
		t.Fatalf("EffectiveMode after direct reset = %q, want %q", got, config.ProxyModeAuto)
	}

	for _, fixedMode := range []string{config.ProxyModeDirect, config.ProxyModeSystem} {
		tr := NewTransport(fixedMode)
		tr.ResetPreferred()
		if got := tr.Mode(); got != fixedMode {
			t.Fatalf("Mode after ResetPreferred = %q, want %q", got, fixedMode)
		}
		if got := tr.EffectiveMode(); got != fixedMode {
			t.Fatalf("EffectiveMode after ResetPreferred = %q, want %q", got, fixedMode)
		}
	}

	var nilTr *Transport
	nilTr.ResetPreferred()
}
