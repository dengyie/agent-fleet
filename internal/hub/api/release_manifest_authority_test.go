package api_test

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/dengyie/agent-fleet/internal/hub"
	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	"github.com/dengyie/agent-fleet/internal/node/updater"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestReleaseManifestDownloadURLIgnoresRequestAuthority(t *testing.T) {
	const binaryPath = "/api/v1/releases/agf/linux-amd64/binary"
	for _, publicURL := range []string{"", "https://fleet.example.com/"} {
		t.Run(publicURL, func(t *testing.T) {
			cfg := config.Default()
			cfg.DataDir = t.TempDir()
			cfg.PublicURL = publicURL
			cfg.ReleasesDir = filepath.Join(cfg.DataDir, "releases")
			if err := os.MkdirAll(cfg.ReleasesDir, 0o700); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(filepath.Join(cfg.ReleasesDir, "agf-linux-amd64"), []byte("staged-release"), 0o600); err != nil {
				t.Fatal(err)
			}
			app, err := hub.NewApp(cfg, api.BuildInfo{Version: "test-release"}, nil)
			if err != nil {
				t.Fatal(err)
			}
			defer app.Close()
			for _, forwarded := range []bool{false, true} {
				req := httptest.NewRequest(http.MethodGet, "http://attacker.invalid/api/v1/releases/agf/linux-amd64/manifest.json", nil)
				if forwarded {
					req.Header.Set("X-Forwarded-Host", "other-attacker.invalid, fleet.example.com")
					req.Header.Set("X-Forwarded-Proto", "https")
				}
				response := httptest.NewRecorder()
				app.Server().ServeHTTP(response, req)
				if response.Code != http.StatusOK {
					t.Fatalf("manifest status=%d body=%s", response.Code, response.Body.String())
				}
				var manifest protocol.ReleaseManifest
				if err := json.Unmarshal(response.Body.Bytes(), &manifest); err != nil {
					t.Fatal(err)
				}
				want := binaryPath
				if publicURL != "" {
					want = "https://fleet.example.com" + binaryPath
				}
				if manifest.DownloadURL != want {
					t.Fatalf("request authority entered signed download URL (forwarded=%v): got %q want %q", forwarded, manifest.DownloadURL, want)
				}
				if err := updater.VerifyManifest(app.HubPublicKey(), manifest, "linux-amd64"); err != nil {
					t.Fatalf("new updater rejected manifest: %v", err)
				}
				legacySig, err := base64.StdEncoding.DecodeString(manifest.Signature)
				if err != nil {
					t.Fatal(err)
				}
				legacyPayload := fmt.Sprintf("%s|%s|%s|%d", manifest.Version, manifest.Target, manifest.SHA256, manifest.SizeBytes)
				if !ed25519.Verify(app.HubPublicKey(), []byte(legacyPayload), legacySig) {
					t.Fatal("legacy updater signature compatibility lost")
				}
			}
		})
	}
}
