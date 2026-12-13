package updater_test

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/updater"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func signManifest(priv ed25519.PrivateKey, version, target, shaHex string, size int64, downloadURL string) string {
	canonical := fmt.Sprintf("%s|%s|%s|%d", version, target, shaHex, size)
	sig := ed25519.Sign(priv, []byte(canonical))
	return base64.StdEncoding.EncodeToString(sig)
}

func signManifestV2(priv ed25519.PrivateKey, version, target, shaHex string, size int64, downloadURL string) string {
	canonical := fmt.Sprintf("%s|%s|%s|%d|%s", version, target, shaHex, size, downloadURL)
	sig := ed25519.Sign(priv, []byte(canonical))
	return base64.StdEncoding.EncodeToString(sig)
}

func TestUpdaterRejectsTamperedManifestSignature(t *testing.T) {
	hubPub, hubPriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}

	payload := []byte("valid-binary-bytes")
	sum := sha256.Sum256(payload)
	shaHex := hex.EncodeToString(sum[:])
	target := updater.DefaultTarget()

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		manifest := protocol.ReleaseManifest{
			Version:     "1.2.3",
			Target:      target,
			SHA256:      shaHex,
			DownloadURL: "/api/v1/releases/agf/" + target + "/binary",
			// Tamper version after signing!
			Signature:   signManifest(hubPriv, "1.2.2", target, shaHex, int64(len(payload)), "/api/v1/releases/agf/"+target+"/binary"),
			SizeBytes:   int64(len(payload)),
			PublishedAt: time.Now().UTC(),
		}
		_ = json.NewEncoder(w).Encode(manifest)
	}))
	defer srv.Close()

	_, tmpPath, err := updater.VerifyAndDownload(context.Background(), srv.Client(), srv.URL, hubPub, target)
	if !errors.Is(err, protocol.ErrInvalidSignature) {
		t.Fatalf("expected ErrInvalidSignature, got err=%v tmpPath=%q", err, tmpPath)
	}
	if tmpPath != "" {
		t.Fatalf("expected empty tmpPath on failure, got %q", tmpPath)
	}
}

func TestUpdaterRejectsTamperedManifestDownloadURL(t *testing.T) {
	hubPub, hubPriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	payload := []byte("valid-binary-bytes")
	sum := sha256.Sum256(payload)
	shaHex := hex.EncodeToString(sum[:])
	target := updater.DefaultTarget()
	claimedURL := "/api/v1/releases/agf/" + target + "/binary"
	tamperedURL := "/attacker/" + target + "/binary"
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		manifest := protocol.ReleaseManifest{
			Version:     "1.2.3",
			Target:      target,
			SHA256:      shaHex,
			DownloadURL: tamperedURL,
			Signature:   signManifest(hubPriv, "1.2.3", target, shaHex, int64(len(payload)), claimedURL),
			SignatureV2: signManifestV2(hubPriv, "1.2.3", target, shaHex, int64(len(payload)), claimedURL),
			SizeBytes:   int64(len(payload)),
			PublishedAt: time.Now().UTC(),
		}
		_ = json.NewEncoder(w).Encode(manifest)
	}))
	defer srv.Close()

	_, tmpPath, err := updater.VerifyAndDownload(context.Background(), srv.Client(), srv.URL, hubPub, target)
	if !errors.Is(err, protocol.ErrInvalidSignature) {
		t.Fatalf("expected ErrInvalidSignature for tampered download_url, got err=%v tmpPath=%q", err, tmpPath)
	}
	if tmpPath != "" {
		t.Fatalf("expected empty tmpPath on failure, got %q", tmpPath)
	}
}

func TestManifestSignatureRolloutCompatibility(t *testing.T) {
	pub, priv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatal(err)
	}
	target := updater.DefaultTarget()
	binaryPath := "/api/v1/releases/agf/" + target + "/binary"
	for _, tc := range []struct {
		name    string
		url     string
		v2      bool
		corrupt bool
		wantErr bool
	}{
		{"legacy-relative", binaryPath, false, false, false},
		{"legacy-absolute", "HUB" + binaryPath, false, false, false},
		{"legacy-empty", "", false, false, false},
		{"legacy-other-origin", "https://untrusted.invalid" + binaryPath, false, false, true},
		{"legacy-other-path", "/untrusted/binary", false, false, true},
		{"legacy-query", binaryPath + "?redirect=untrusted", false, false, true},
		{"v2-signed-alternate", "https://signed.invalid/binary", true, false, false},
		{"invalid-v2-no-legacy-fallback", binaryPath, true, true, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var srv *httptest.Server
			srv = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/api/v1/releases/agf/"+target+"/manifest.json" {
					t.Errorf("unexpected download before verification: %s", r.URL)
					http.NotFound(w, r)
					return
				}
				manifest := protocol.ReleaseManifest{Version: "1.2.3", Target: target, SHA256: "digest", SizeBytes: 10, DownloadURL: strings.ReplaceAll(tc.url, "HUB", srv.URL)}
				manifest.Signature = signManifest(priv, manifest.Version, target, manifest.SHA256, manifest.SizeBytes, manifest.DownloadURL)
				if tc.v2 {
					manifest.SignatureV2 = signManifestV2(priv, manifest.Version, target, manifest.SHA256, manifest.SizeBytes, manifest.DownloadURL)
				}
				if tc.corrupt {
					manifest.SignatureV2 = "invalid"
				}
				_ = json.NewEncoder(w).Encode(manifest)
			}))
			defer srv.Close()
			_, err := updater.FetchManifest(context.Background(), srv.Client(), srv.URL, pub, target)
			if (err != nil) != tc.wantErr {
				t.Fatalf("FetchManifest error=%v, want error=%v", err, tc.wantErr)
			}
		})
	}
}

func TestLegacyManifestRejectsCrossOriginBinaryRedirect(t *testing.T) {
	pub, priv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatal(err)
	}
	payload := []byte("valid-binary")
	sum := sha256.Sum256(payload)
	digest := hex.EncodeToString(sum[:])
	target := updater.DefaultTarget()
	attackerHit := make(chan struct{}, 1)
	attacker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		attackerHit <- struct{}{}
		_, _ = w.Write(payload)
	}))
	defer attacker.Close()

	path := "/api/v1/releases/agf/" + target + "/binary"
	hub := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == path {
			http.Redirect(w, r, attacker.URL+"/binary", http.StatusFound)
			return
		}
		manifest := protocol.ReleaseManifest{
			Version:     "1.0.0",
			Target:      target,
			SHA256:      digest,
			DownloadURL: path,
			Signature:   signManifest(priv, "1.0.0", target, digest, int64(len(payload)), path),
			SizeBytes:   int64(len(payload)),
			PublishedAt: time.Now().UTC(),
		}
		_ = json.NewEncoder(w).Encode(manifest)
	}))
	defer hub.Close()

	_, tmpPath, err := updater.VerifyAndDownload(context.Background(), hub.Client(), hub.URL, pub, target)
	if err == nil {
		t.Fatal("cross-origin legacy binary redirect was accepted")
	}
	if tmpPath != "" {
		t.Fatalf("failed download returned temp path %q", tmpPath)
	}
	select {
	case <-attackerHit:
		t.Fatal("legacy binary download followed redirect to attacker origin")
	default:
	}
}

func TestUpdaterRejectsSHA256Mismatch(t *testing.T) {
	hubPub, hubPriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}

	claimed := []byte("expected-payload")
	actual := []byte("tampered-payload")
	claimedSum := sha256.Sum256(claimed)
	claimedHex := hex.EncodeToString(claimedSum[:])
	target := updater.DefaultTarget()

	var srv *httptest.Server
	srv = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/releases/agf/" + target + "/manifest.json":
			manifest := protocol.ReleaseManifest{
				Version:     "1.2.4",
				Target:      target,
				SHA256:      claimedHex,
				DownloadURL: srv.URL + "/api/v1/releases/agf/" + target + "/binary",
				Signature:   signManifest(hubPriv, "1.2.4", target, claimedHex, int64(len(claimed)), srv.URL+"/api/v1/releases/agf/"+target+"/binary"),
				SizeBytes:   int64(len(claimed)),
				PublishedAt: time.Now().UTC(),
			}
			_ = json.NewEncoder(w).Encode(manifest)
		case "/api/v1/releases/agf/" + target + "/binary":
			_, _ = w.Write(actual)
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	_, tmpPath, err := updater.VerifyAndDownload(context.Background(), srv.Client(), srv.URL, hubPub, target)
	if err == nil {
		t.Fatal("expected sha256 mismatch error, got nil")
	}
	if tmpPath != "" {
		t.Fatalf("expected empty tmpPath on sha256 mismatch, got %q", tmpPath)
	}
}

func TestUpdaterApplyAndAtomicSwapWithPrevBackup(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("Windows self-upgrade is asynchronous and is covered by swap_windows_test.go")
	}
	hubPub, hubPriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}

	dir := t.TempDir()
	exePath := filepath.Join(dir, "agf-test.exe")
	oldBytes := []byte("old-agf-binary-v1.0.0")
	if err := os.WriteFile(exePath, oldBytes, 0o755); err != nil {
		t.Fatalf("write old binary: %v", err)
	}

	newBytes := []byte("new-agf-binary-v1.1.0-signed")
	sum := sha256.Sum256(newBytes)
	shaHex := hex.EncodeToString(sum[:])
	target := updater.DefaultTarget()

	binaryHits := 0
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/releases/agf/" + target + "/manifest.json":
			manifest := protocol.ReleaseManifest{
				Version:     "1.1.0",
				Target:      target,
				SHA256:      shaHex,
				DownloadURL: "/api/v1/releases/agf/" + target + "/binary",
				Signature:   signManifest(hubPriv, "1.1.0", target, shaHex, int64(len(newBytes)), "/api/v1/releases/agf/"+target+"/binary"),
				SizeBytes:   int64(len(newBytes)),
				PublishedAt: time.Now().UTC(),
			}
			_ = json.NewEncoder(w).Encode(manifest)
		case "/api/v1/releases/agf/" + target + "/binary":
			binaryHits++
			_, _ = w.Write(newBytes)
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	// Same version should short-circuit without downloading binary.
	updated, manifest, err := updater.Apply(context.Background(), srv.Client(), srv.URL, hubPub, "1.1.0", exePath)
	if err != nil {
		t.Fatalf("Apply same version: %v", err)
	}
	if updated {
		t.Fatalf("expected updated=false when version matches")
	}
	if manifest.Version != "1.1.0" || binaryHits != 0 {
		t.Fatalf("expected 0 binary hits on up-to-date check, got hits=%d manifest=%+v", binaryHits, manifest)
	}

	// Older version should download, verify, backup .prev, and swap atomically.
	updated, manifest, err = updater.Apply(context.Background(), srv.Client(), srv.URL, hubPub, "1.0.0", exePath)
	if err != nil {
		t.Fatalf("Apply upgrade: %v", err)
	}
	if !updated || manifest.Version != "1.1.0" || binaryHits != 1 {
		t.Fatalf("unexpected Apply result: updated=%v version=%s binaryHits=%d", updated, manifest.Version, binaryHits)
	}

	gotNew, err := os.ReadFile(exePath)
	if err != nil {
		t.Fatalf("read swapped executable: %v", err)
	}
	if !bytes.Equal(gotNew, newBytes) {
		t.Fatalf("swapped executable bytes = %q, want %q", gotNew, newBytes)
	}

	gotPrev, err := os.ReadFile(exePath + ".prev")
	if err != nil {
		t.Fatalf("read .prev backup: %v", err)
	}
	if !bytes.Equal(gotPrev, oldBytes) {
		t.Fatalf(".prev backup bytes = %q, want %q", gotPrev, oldBytes)
	}

	if runtime.GOOS != "windows" {
		info, err := os.Stat(exePath)
		if err != nil {
			t.Fatalf("stat swapped executable: %v", err)
		}
		if info.Mode().Perm()&0o111 == 0 {
			t.Fatalf("expected executable permission on POSIX, got %v", info.Mode().Perm())
		}
	}
}

func TestSelfRestartExitCodeAndWindowsUpgradeFlagPath(t *testing.T) {
	t.Setenv(updater.WindowsSupervisedEnv, "")
	if got := updater.SelfRestartExitCode(); got != 0 {
		t.Fatalf("SelfRestartExitCode() with env unset = %d, want 0", got)
	}

	t.Setenv(updater.WindowsSupervisedEnv, "1")
	want := 0
	if runtime.GOOS == "windows" {
		want = updater.WindowsSupervisedUpgradeExitCode
	}
	if got := updater.SelfRestartExitCode(); got != want {
		t.Fatalf("SelfRestartExitCode() with env=1 = %d, want %d", got, want)
	}

	if got := updater.WindowsUpgradeFlagPath(""); got != "" {
		t.Fatalf("WindowsUpgradeFlagPath(\"\") = %q, want empty", got)
	}
	exe := filepath.Join(t.TempDir(), "agf.exe")
	if got := updater.WindowsUpgradeFlagPath(exe); got != filepath.Clean(exe)+".upgrading" {
		t.Fatalf("WindowsUpgradeFlagPath(%q) = %q, want %q", exe, got, filepath.Clean(exe)+".upgrading")
	}
}
