package updater

import (
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	defaultHTTPTimeout    = 60 * time.Second
	maxManifestBytes      = 1 << 20   // 1 MiB
	maxErrorResponseBytes = 8 * 1024  // 8 KiB
	maxBinarySizeBytes    = 512 << 20 // 512 MiB safety cap

	// WindowsSupervisedEnv is set by the Task Scheduler VBS supervisor when
	// launching `agf daemon` on Windows so remote upgrades coordinate via the
	// sentinel flag and exit code rather than spawning an unmanaged relaunch.
	WindowsSupervisedEnv = "AGF_WINDOWS_SUPERVISED"

	// WindowsSupervisedUpgradeExitCode tells the Windows Task Scheduler VBS
	// supervisor to wait for the in-flight binary replacement and relaunch agf.
	WindowsSupervisedUpgradeExitCode = 75
)

// DefaultTarget returns the release target identifier for the current OS and architecture.
func DefaultTarget() string {
	return runtime.GOOS + "-" + runtime.GOARCH
}

// SelfRestartExitCode returns the exit code the daemon should pass to os.Exit
// after scheduling a self-upgrade restart.
func SelfRestartExitCode() int {
	if runtime.GOOS == "windows" && os.Getenv(WindowsSupervisedEnv) == "1" {
		return WindowsSupervisedUpgradeExitCode
	}
	return 0
}

// WindowsUpgradeFlagPath returns the sentinel file path created while a
// supervised Windows upgrade helper is swapping exePath.
func WindowsUpgradeFlagPath(exePath string) string {
	trimmed := strings.TrimSpace(exePath)
	if trimmed == "" {
		return ""
	}
	return filepath.Clean(trimmed) + ".upgrading"
}

// FetchManifest downloads and verifies the signed release manifest for target from the Hub.
func FetchManifest(
	ctx context.Context,
	httpClient *http.Client,
	hubURL string,
	hubPub ed25519.PublicKey,
	target string,
) (protocol.ReleaseManifest, error) {
	base := strings.TrimRight(strings.TrimSpace(hubURL), "/")
	if base == "" {
		return protocol.ReleaseManifest{}, errors.New("hub_url is required")
	}
	target = strings.TrimSpace(target)
	if target == "" {
		target = DefaultTarget()
	}
	if len(hubPub) != ed25519.PublicKeySize {
		return protocol.ReleaseManifest{}, protocol.ErrInvalidKey
	}

	client := ensureHTTPClient(httpClient)
	manifestURL := base + "/api/v1/releases/agf/" + url.PathEscape(target) + "/manifest.json"
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, manifestURL, nil)
	if err != nil {
		return protocol.ReleaseManifest{}, fmt.Errorf("build manifest request: %w", err)
	}
	req.Header.Set("Accept", "application/json")

	resp, err := client.Do(req)
	if err != nil {
		return protocol.ReleaseManifest{}, fmt.Errorf("fetch manifest %s: %w", manifestURL, err)
	}
	defer resp.Body.Close()

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		msg, _ := io.ReadAll(io.LimitReader(resp.Body, maxErrorResponseBytes))
		return protocol.ReleaseManifest{}, fmt.Errorf("manifest request returned HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(msg)))
	}

	raw, err := io.ReadAll(io.LimitReader(resp.Body, maxManifestBytes))
	if err != nil {
		return protocol.ReleaseManifest{}, fmt.Errorf("read manifest body: %w", err)
	}

	var manifest protocol.ReleaseManifest
	if err := json.Unmarshal(raw, &manifest); err != nil {
		return protocol.ReleaseManifest{}, fmt.Errorf("decode manifest json: %w", err)
	}

	if err := VerifyManifest(hubPub, manifest, target); err != nil {
		return protocol.ReleaseManifest{}, err
	}
	if _, err := resolveDownloadURL(base, manifest); err != nil {
		return protocol.ReleaseManifest{}, err
	}
	return manifest, nil
}

// VerifyManifest checks manifest fields and the Hub signature, preferring v2
// without falling back on failure. Legacy signatures do not authenticate the
// URL; FetchManifest and downloadAndVerifyBinary also enforce the fixed Hub
// download endpoint through resolveDownloadURL before using a legacy manifest.
func VerifyManifest(hubPub ed25519.PublicKey, manifest protocol.ReleaseManifest, expectedTarget string) error {
	if len(hubPub) != ed25519.PublicKeySize {
		return protocol.ErrInvalidKey
	}
	if strings.TrimSpace(manifest.Version) == "" {
		return errors.New("release manifest missing version")
	}
	if strings.TrimSpace(manifest.Target) == "" {
		return errors.New("release manifest missing target")
	}
	if expectedTarget != "" && manifest.Target != expectedTarget {
		return fmt.Errorf("release manifest target %q does not match expected %q", manifest.Target, expectedTarget)
	}
	if strings.TrimSpace(manifest.SHA256) == "" {
		return errors.New("release manifest missing sha256")
	}
	if manifest.SizeBytes <= 0 || manifest.SizeBytes > maxBinarySizeBytes {
		return fmt.Errorf("release manifest invalid size_bytes %d", manifest.SizeBytes)
	}

	signature := manifest.Signature
	canonical := fmt.Sprintf("%s|%s|%s|%d", manifest.Version, manifest.Target, manifest.SHA256, manifest.SizeBytes)
	if manifest.SignatureV2 != "" {
		signature = manifest.SignatureV2
		canonical += "|" + manifest.DownloadURL
	}
	sigBytes, err := base64.StdEncoding.DecodeString(strings.TrimSpace(signature))
	if err != nil || len(sigBytes) != ed25519.SignatureSize {
		return protocol.ErrInvalidSignature
	}

	if !ed25519.Verify(hubPub, []byte(canonical), sigBytes) {
		return protocol.ErrInvalidSignature
	}
	return nil
}

// Check fetches and verifies the release manifest and reports whether a different version is available.
func Check(
	ctx context.Context,
	httpClient *http.Client,
	hubURL string,
	hubPub ed25519.PublicKey,
	target string,
	currentVersion string,
) (bool, protocol.ReleaseManifest, error) {
	manifest, err := FetchManifest(ctx, httpClient, hubURL, hubPub, target)
	if err != nil {
		return false, protocol.ReleaseManifest{}, err
	}
	cur := strings.TrimSpace(currentVersion)
	if cur != "" && manifest.Version == cur {
		return false, manifest, nil
	}
	return true, manifest, nil
}

// VerifyAndDownload fetches and verifies the signed release manifest, downloads the binary,
// and verifies both its byte length and SHA-256 digest before returning the temp file path.
func VerifyAndDownload(
	ctx context.Context,
	httpClient *http.Client,
	hubURL string,
	hubPub ed25519.PublicKey,
	target string,
) (protocol.ReleaseManifest, string, error) {
	if strings.TrimSpace(target) == "" {
		target = DefaultTarget()
	}
	manifest, err := FetchManifest(ctx, httpClient, hubURL, hubPub, target)
	if err != nil {
		return protocol.ReleaseManifest{}, "", err
	}
	tmpPath, err := downloadAndVerifyBinary(ctx, httpClient, hubURL, manifest)
	if err != nil {
		return protocol.ReleaseManifest{}, "", err
	}
	return manifest, tmpPath, nil
}

func downloadAndVerifyBinary(
	ctx context.Context,
	httpClient *http.Client,
	hubURL string,
	manifest protocol.ReleaseManifest,
) (string, error) {
	dlURL, err := resolveDownloadURL(hubURL, manifest)
	if err != nil {
		return "", err
	}

	client := ensureHTTPClient(httpClient)
	if manifest.SignatureV2 == "" {
		// The legacy signature authenticates only the binary metadata and the
		// configured endpoint. Do not let an HTTP redirect turn that endpoint
		// into an unsigned cross-origin download (or any other URL).
		legacyClient := *client
		legacyClient.CheckRedirect = func(_ *http.Request, _ []*http.Request) error {
			return errors.New("legacy release binary redirects are not allowed")
		}
		client = &legacyClient
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, dlURL, nil)
	if err != nil {
		return "", fmt.Errorf("build download request: %w", err)
	}

	resp, err := client.Do(req)
	if err != nil {
		return "", fmt.Errorf("download binary %s: %w", dlURL, err)
	}
	defer resp.Body.Close()

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		msg, _ := io.ReadAll(io.LimitReader(resp.Body, maxErrorResponseBytes))
		return "", fmt.Errorf("download binary returned HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(msg)))
	}

	tmp, err := os.CreateTemp("", "agf-update-*")
	if err != nil {
		return "", fmt.Errorf("create temp download file: %w", err)
	}
	tmpPath := tmp.Name()
	cleanup := func() {
		_ = tmp.Close()
		_ = os.Remove(tmpPath)
	}

	hasher := sha256.New()
	mw := io.MultiWriter(tmp, hasher)
	limited := io.LimitReader(resp.Body, manifest.SizeBytes+1)

	written, err := io.Copy(mw, limited)
	if err != nil {
		cleanup()
		return "", fmt.Errorf("stream release binary: %w", err)
	}
	if written != manifest.SizeBytes {
		cleanup()
		return "", fmt.Errorf("downloaded size mismatch: got %d bytes, want %d bytes", written, manifest.SizeBytes)
	}

	actualSHA := hex.EncodeToString(hasher.Sum(nil))
	if !strings.EqualFold(actualSHA, strings.TrimSpace(manifest.SHA256)) {
		cleanup()
		return "", fmt.Errorf("sha256 mismatch: got %s, want %s", actualSHA, manifest.SHA256)
	}

	if runtime.GOOS != "windows" {
		if err := tmp.Chmod(0o755); err != nil {
			cleanup()
			return "", fmt.Errorf("chmod downloaded binary: %w", err)
		}
	}
	if err := tmp.Close(); err != nil {
		_ = os.Remove(tmpPath)
		return "", fmt.Errorf("close downloaded binary: %w", err)
	}
	return tmpPath, nil
}

// swapExecutableFiles backs up exePath to exePath+".prev" and atomically moves newBinPath into place.
//
// On Windows this function is called by the detached helper process after the
// parent agf process has exited. Keeping the file operation separate from the
// platform entry point prevents the running agf image from being renamed.
func swapExecutableFiles(exePath, newBinPath string) error {
	if strings.TrimSpace(exePath) == "" {
		return errors.New("executable path is required")
	}
	if strings.TrimSpace(newBinPath) == "" {
		return errors.New("new binary path is required")
	}

	absExe, err := filepath.Abs(filepath.Clean(exePath))
	if err != nil {
		return fmt.Errorf("resolve executable path: %w", err)
	}
	absNew, err := filepath.Abs(filepath.Clean(newBinPath))
	if err != nil {
		return fmt.Errorf("resolve new binary path: %w", err)
	}
	if _, err := os.Stat(absNew); err != nil {
		return fmt.Errorf("stat new binary %s: %w", absNew, err)
	}

	dir := filepath.Dir(absExe)
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return fmt.Errorf("ensure executable dir: %w", err)
	}

	// Stage into the destination directory first so cross-volume renames never leave exePath missing.
	stagedPath, err := stageInDir(dir, filepath.Base(absExe), absNew)
	if err != nil {
		return err
	}

	backupPath := absExe + ".prev"
	_ = os.Remove(backupPath)

	hadOriginal := false
	if _, statErr := os.Stat(absExe); statErr == nil {
		hadOriginal = true
		if err := os.Rename(absExe, backupPath); err != nil {
			_ = os.Remove(stagedPath)
			return fmt.Errorf("backup executable to %s: %w", backupPath, err)
		}
	}

	if err := os.Rename(stagedPath, absExe); err != nil {
		if hadOriginal {
			_ = os.Rename(backupPath, absExe)
		}
		_ = os.Remove(stagedPath)
		return fmt.Errorf("install new executable %s: %w", absExe, err)
	}

	if runtime.GOOS != "windows" {
		_ = os.Chmod(absExe, 0o755)
	}
	if absNew != stagedPath {
		_ = os.Remove(absNew)
	}
	return nil
}

// windowsUpgradeHelperArgs is shared by the Windows launcher and its parser so
// the helper process has an explicit, testable lifecycle contract.
func windowsUpgradeHelperArgs(parentPID int, exePath, newBinPath, helperPath, doneFile string, restartArgs []string) []string {
	args := []string{
		"__upgrade-helper",
		"--parent-pid", fmt.Sprintf("%d", parentPID),
		"--exe", exePath,
		"--new", newBinPath,
		"--helper", helperPath,
	}
	if strings.TrimSpace(doneFile) != "" {
		args = append(args, "--done-file", doneFile)
	}
	for _, arg := range restartArgs {
		args = append(args, "--restart-arg", arg)
	}
	return args
}

func stageInDir(dir, baseName, srcPath string) (string, error) {
	staged, err := os.CreateTemp(dir, "."+baseName+".new-*")
	if err != nil {
		return "", fmt.Errorf("create staging binary in %s: %w", dir, err)
	}
	stagedPath := staged.Name()
	cleanup := func() {
		_ = staged.Close()
		_ = os.Remove(stagedPath)
	}

	src, err := os.Open(srcPath)
	if err != nil {
		cleanup()
		return "", fmt.Errorf("open new binary %s: %w", srcPath, err)
	}
	if _, err := io.Copy(staged, src); err != nil {
		_ = src.Close()
		cleanup()
		return "", fmt.Errorf("copy new binary to staging: %w", err)
	}
	_ = src.Close()

	if runtime.GOOS != "windows" {
		if err := staged.Chmod(0o755); err != nil {
			cleanup()
			return "", fmt.Errorf("chmod staging binary: %w", err)
		}
	}
	if err := staged.Close(); err != nil {
		_ = os.Remove(stagedPath)
		return "", fmt.Errorf("close staging binary: %w", err)
	}
	return stagedPath, nil
}

// Apply checks for an update for the current platform, verifies and downloads it, and swaps exePath.
func Apply(
	ctx context.Context,
	httpClient *http.Client,
	hubURL string,
	hubPub ed25519.PublicKey,
	currentVersion string,
	exePath string,
) (bool, protocol.ReleaseManifest, error) {
	return ApplyTarget(ctx, httpClient, hubURL, hubPub, DefaultTarget(), currentVersion, exePath)
}

// ApplyTarget checks for an update for target, verifies and downloads it, and swaps exePath.
func ApplyTarget(
	ctx context.Context,
	httpClient *http.Client,
	hubURL string,
	hubPub ed25519.PublicKey,
	target string,
	currentVersion string,
	exePath string,
) (bool, protocol.ReleaseManifest, error) {
	if strings.TrimSpace(exePath) == "" {
		resolved, err := os.Executable()
		if err != nil {
			return false, protocol.ReleaseManifest{}, fmt.Errorf("resolve executable path: %w", err)
		}
		exePath = resolved
	}
	if strings.TrimSpace(target) == "" {
		target = DefaultTarget()
	}

	hasUpdate, manifest, err := Check(ctx, httpClient, hubURL, hubPub, target, currentVersion)
	if err != nil {
		return false, protocol.ReleaseManifest{}, err
	}
	if !hasUpdate {
		return false, manifest, nil
	}

	tmpBinPath, err := downloadAndVerifyBinary(ctx, httpClient, hubURL, manifest)
	if err != nil {
		return false, manifest, err
	}
	if err := SwapExecutable(exePath, tmpBinPath); err != nil {
		_ = os.Remove(tmpBinPath)
		return false, manifest, err
	}
	return true, manifest, nil
}

func resolveDownloadURL(hubURL string, manifest protocol.ReleaseManifest) (string, error) {
	base := strings.TrimRight(strings.TrimSpace(hubURL), "/")
	baseParsed, err := url.Parse(base)
	if err != nil || baseParsed.Scheme == "" || baseParsed.Host == "" {
		return "", fmt.Errorf("invalid hub_url %q", hubURL)
	}

	rawDL := strings.TrimSpace(manifest.DownloadURL)
	if rawDL == "" {
		return base + "/api/v1/releases/agf/" + url.PathEscape(manifest.Target) + "/binary", nil
	}

	ref, err := url.Parse(rawDL)
	if err != nil {
		return "", fmt.Errorf("invalid manifest download_url %q: %w", rawDL, err)
	}
	resolved := baseParsed.ResolveReference(ref)
	if manifest.SignatureV2 == "" {
		// A legacy signature authenticates the target, digest and size only.
		// Derive the only permitted download location from the configured Hub;
		// stripping v2 can never turn an unsigned URL into a redirect authority.
		expected := base + "/api/v1/releases/agf/" + url.PathEscape(manifest.Target) + "/binary"
		if resolved.String() != expected {
			return "", errors.New("legacy release manifest must use the configured Hub binary endpoint")
		}
	}
	switch strings.ToLower(resolved.Scheme) {
	case "http", "https":
		return resolved.String(), nil
	default:
		return "", fmt.Errorf("unsupported download_url scheme %q", resolved.Scheme)
	}
}

func ensureHTTPClient(c *http.Client) *http.Client {
	if c != nil {
		return c
	}
	return &http.Client{Timeout: defaultHTTPTimeout}
}
