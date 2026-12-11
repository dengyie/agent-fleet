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
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/updater"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func signManifest(priv ed25519.PrivateKey, version, target, shaHex string, size int64) string {
	canonical := fmt.Sprintf("%s|%s|%s|%d", version, target, shaHex, size)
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
			Signature:   signManifest(hubPriv, "1.2.2", target, shaHex, int64(len(payload))),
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
				Signature:   signManifest(hubPriv, "1.2.4", target, claimedHex, int64(len(claimed))),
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
				Signature:   signManifest(hubPriv, "1.1.0", target, shaHex, int64(len(newBytes))),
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
