package cli

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/daemon"
)

// AuthSession stores the CLI login secret and associated Hub metadata.
type AuthSession struct {
	HubURL       string         `json:"hub_url"`
	DeviceSecret string         `json:"device_secret"`
	User         map[string]any `json:"user,omitempty"`
	AuthorizedAt time.Time      `json:"authorized_at,omitempty"`
}

type cliStartResponse struct {
	OK              bool   `json:"ok"`
	ExpiresIn       int    `json:"expires_in"`
	Interval        int    `json:"interval"`
	VerificationURI string `json:"verification_uri"`
	Error           string `json:"error,omitempty"`
}

type cliPollResponse struct {
	OK    bool           `json:"ok"`
	State string         `json:"state"`
	User  map[string]any `json:"user,omitempty"`
	Error string         `json:"error,omitempty"`
}

type authMeResponse struct {
	Authenticated bool           `json:"authenticated"`
	NeedsSetup    bool           `json:"needs_setup"`
	User          map[string]any `json:"user,omitempty"`
}

// DefaultAuthPath returns ~/.config/agent-fleet/cli-auth.json.
func DefaultAuthPath() string {
	return filepath.Join(config.DefaultConfigDir(), "cli-auth.json")
}

// LoadAuth reads the persisted CLI auth session from path.
func LoadAuth(path string) (*AuthSession, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var sess AuthSession
	if err := json.Unmarshal(data, &sess); err != nil {
		return nil, fmt.Errorf("parse cli auth %s: %w", path, err)
	}
	sess.HubURL = strings.TrimRight(strings.TrimSpace(sess.HubURL), "/")
	return &sess, nil
}

// SaveAuth atomically writes the CLI auth session with 0600 permissions on POSIX.
func SaveAuth(path string, sess *AuthSession) error {
	if sess == nil {
		return errors.New("nil auth session")
	}
	data, err := json.MarshalIndent(sess, "", "  ")
	if err != nil {
		return fmt.Errorf("marshal cli auth: %w", err)
	}
	data = append(data, '\n')

	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return fmt.Errorf("create auth dir: %w", err)
	}
	if runtime.GOOS != "windows" {
		_ = os.Chmod(dir, 0o700)
	}

	tmp, err := os.CreateTemp(dir, ".cli-auth.json.tmp-*")
	if err != nil {
		return fmt.Errorf("create temp auth file: %w", err)
	}
	tmpName := tmp.Name()
	cleanup := func() {
		_ = tmp.Close()
		_ = os.Remove(tmpName)
	}

	if runtime.GOOS != "windows" {
		if err := tmp.Chmod(0o600); err != nil {
			cleanup()
			return fmt.Errorf("chmod temp auth file: %w", err)
		}
	}
	if _, err := tmp.Write(data); err != nil {
		cleanup()
		return fmt.Errorf("write temp auth file: %w", err)
	}
	if err := tmp.Close(); err != nil {
		_ = os.Remove(tmpName)
		return fmt.Errorf("close temp auth file: %w", err)
	}
	if err := os.Rename(tmpName, path); err != nil {
		_ = os.Remove(tmpName)
		return fmt.Errorf("rename auth file: %w", err)
	}
	return nil
}

// RunLogin executes the Hub CLI device-authorization flow and persists cli-auth.json.
func RunLogin(ctx context.Context, hubURL, authPath, proxyMode string, out io.Writer) error {
	hubURL = strings.TrimRight(strings.TrimSpace(hubURL), "/")
	if hubURL == "" {
		return errors.New("hub URL is required (use --hub or configure hub_url in node.yaml)")
	}
	if authPath == "" {
		authPath = DefaultAuthPath()
	}

	secret, err := generateDeviceSecret()
	if err != nil {
		return fmt.Errorf("generate device secret: %w", err)
	}

	tr := daemon.NewTransport(proxyMode)
	reqBody := map[string]string{"device_secret": secret}

	var startResp cliStartResponse
	if _, err := tr.DoJSON(ctx, http.MethodPost, hubURL+"/api/v1/auth/cli/start", reqBody, &startResp, nil); err != nil {
		return fmt.Errorf("start cli login: %w", err)
	}
	if !startResp.OK {
		if startResp.Error != "" {
			return fmt.Errorf("start cli login failed: %s", startResp.Error)
		}
		return errors.New("start cli login failed")
	}

	interval := time.Duration(startResp.Interval) * time.Second
	if interval <= 0 {
		interval = 2 * time.Second
	}
	expiresIn := time.Duration(startResp.ExpiresIn) * time.Second
	if expiresIn <= 0 {
		expiresIn = 300 * time.Second
	}

	fmt.Fprintf(out, "Authorize this CLI session in your browser:\n  %s\n\nWaiting for authorization...\n", startResp.VerificationURI)

	deadline := time.Now().Add(expiresIn)
	ticker := time.NewTicker(interval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			cancelCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			_, _ = tr.DoJSON(cancelCtx, http.MethodPost, hubURL+"/api/v1/auth/cli/cancel", reqBody, nil, nil)
			cancel()
			return ctx.Err()
		case <-ticker.C:
			if time.Now().After(deadline) {
				cancelCtx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
				_, _ = tr.DoJSON(cancelCtx, http.MethodPost, hubURL+"/api/v1/auth/cli/cancel", reqBody, nil, nil)
				cancel()
				return errors.New("login timed out before authorization completed")
			}

			var pollResp cliPollResponse
			if _, err := tr.DoJSON(ctx, http.MethodPost, hubURL+"/api/v1/auth/cli/poll", reqBody, &pollResp, nil); err != nil {
				if ctx.Err() != nil {
					continue
				}
				return fmt.Errorf("poll cli login: %w", err)
			}

			switch pollResp.State {
			case "authorized":
				sess := &AuthSession{
					HubURL:       hubURL,
					DeviceSecret: secret,
					User:         pollResp.User,
					AuthorizedAt: time.Now().UTC(),
				}
				if err := SaveAuth(authPath, sess); err != nil {
					return err
				}
				fmt.Fprintf(out, "Logged in to %s", hubURL)
				if label := formatUserLabel(pollResp.User); label != "" {
					fmt.Fprintf(out, " as %s", label)
				}
				fmt.Fprintln(out)
				return nil
			case "expired":
				return errors.New("login session expired")
			case "revoked":
				return errors.New("login session was revoked")
			case "pending", "":
				continue
			default:
				return fmt.Errorf("unexpected login state %q", pollResp.State)
			}
		}
	}
}

// RunLogout revokes the saved CLI session on the Hub and deletes cli-auth.json.
func RunLogout(ctx context.Context, authPath, proxyMode string, out io.Writer) error {
	if authPath == "" {
		authPath = DefaultAuthPath()
	}
	sess, err := LoadAuth(authPath)
	if err != nil {
		if os.IsNotExist(err) {
			fmt.Fprintln(out, "Not logged in.")
			return nil
		}
		return err
	}

	if sess.HubURL != "" && sess.DeviceSecret != "" {
		tr := daemon.NewTransport(proxyMode)
		headers := sessionCookieHeader(sess.DeviceSecret)
		body := map[string]string{"device_secret": sess.DeviceSecret}
		cancelCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
		_, _ = tr.DoJSON(cancelCtx, http.MethodPost, sess.HubURL+"/api/v1/auth/cli/cancel", body, nil, headers)
		cancel()
	}

	if err := os.Remove(authPath); err != nil && !os.IsNotExist(err) {
		return fmt.Errorf("remove auth file %s: %w", authPath, err)
	}
	fmt.Fprintln(out, "Logged out.")
	return nil
}

// RunWhoami queries GET /api/v1/auth/me using the persisted af_session cookie.
func RunWhoami(ctx context.Context, authPath, hubURLOverride, proxyMode string, out io.Writer) error {
	if authPath == "" {
		authPath = DefaultAuthPath()
	}
	sess, err := LoadAuth(authPath)
	if err != nil {
		if os.IsNotExist(err) {
			return errors.New("not logged in; run 'agf login --hub <url>'")
		}
		return err
	}

	hubURL := strings.TrimRight(strings.TrimSpace(hubURLOverride), "/")
	if hubURL == "" {
		hubURL = sess.HubURL
	}
	if hubURL == "" {
		return errors.New("no hub URL found in cli-auth.json")
	}

	tr := daemon.NewTransport(proxyMode)
	var me authMeResponse
	if _, err := tr.DoJSON(ctx, http.MethodGet, hubURL+"/api/v1/auth/me", nil, &me, sessionCookieHeader(sess.DeviceSecret)); err != nil {
		return fmt.Errorf("query /api/v1/auth/me: %w", err)
	}
	if !me.Authenticated {
		return errors.New("not authenticated (session expired or revoked)")
	}

	label := formatUserLabel(me.User)
	if label == "" {
		label = "authenticated user"
	}
	fmt.Fprintf(out, "User: %s\nHub:  %s\n", label, hubURL)
	if role, ok := me.User["role"].(string); ok && role != "" {
		fmt.Fprintf(out, "Role: %s\n", role)
	}
	return nil
}

// RunStatus prints both CLI auth status and local node configuration status.
func RunStatus(ctx context.Context, cfgPath, authPath, proxyMode string, out io.Writer) error {
	if cfgPath == "" {
		cfgPath = config.DefaultConfigPath()
	}
	if authPath == "" {
		authPath = DefaultAuthPath()
	}

	fmt.Fprintln(out, "=== CLI Auth ===")
	sess, authErr := LoadAuth(authPath)
	switch {
	case os.IsNotExist(authErr):
		fmt.Fprintln(out, "Status: not logged in")
	case authErr != nil:
		fmt.Fprintf(out, "Status: error reading %s (%v)\n", authPath, authErr)
	default:
		fmt.Fprintf(out, "Hub:    %s\n", sess.HubURL)
		tr := daemon.NewTransport(proxyMode)
		var me authMeResponse
		checkCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
		_, err := tr.DoJSON(checkCtx, http.MethodGet, sess.HubURL+"/api/v1/auth/me", nil, &me, sessionCookieHeader(sess.DeviceSecret))
		cancel()
		if err != nil {
			fmt.Fprintf(out, "Auth:   unreachable (%v)\n", err)
		} else if !me.Authenticated {
			fmt.Fprintln(out, "Auth:   expired or revoked")
		} else {
			label := formatUserLabel(me.User)
			if label == "" {
				label = "authenticated"
			}
			fmt.Fprintf(out, "Auth:   authenticated (%s)\n", label)
		}
	}

	fmt.Fprintln(out, "\n=== Node Config ===")
	cfg, cfgErr := config.Load(cfgPath)
	switch {
	case os.IsNotExist(cfgErr):
		fmt.Fprintf(out, "Config: not initialized (%s)\n", cfgPath)
	case cfgErr != nil:
		fmt.Fprintf(out, "Config: error loading %s (%v)\n", cfgPath, cfgErr)
	default:
		fmt.Fprintf(out, "Config:     %s\n", cfgPath)
		fmt.Fprintf(out, "Hub URL:    %s\n", cfg.HubURL)
		fmt.Fprintf(out, "Node ID:    %s\n", cfg.NodeID)
		fmt.Fprintf(out, "Node Name:  %s\n", cfg.NodeName)
		fmt.Fprintf(out, "Proxy Mode: %s\n", cfg.ProxyMode)
		fmt.Fprintf(out, "Projects:   %d\n", len(cfg.Projects))
		for _, p := range cfg.Projects {
			fmt.Fprintf(out, "  - %s => %s\n", p.Name, p.Path)
		}
	}
	return nil
}

func sessionCookieHeader(secret string) http.Header {
	h := make(http.Header, 1)
	h.Set("Cookie", "af_session="+secret)
	return h
}

func generateDeviceSecret() (string, error) {
	buf := make([]byte, 32)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	return hex.EncodeToString(buf), nil
}

func formatUserLabel(user map[string]any) string {
	if len(user) == 0 {
		return ""
	}
	for _, key := range []string{"email", "username", "name", "id"} {
		if v, ok := user[key].(string); ok && strings.TrimSpace(v) != "" {
			return v
		}
	}
	return ""
}
