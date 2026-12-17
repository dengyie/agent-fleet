package daemon

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/node/config"
)

const (
	defaultHTTPTimeout     = 30 * time.Second
	defaultDownloadTimeout = 5 * time.Minute
	maxErrorResponseBytes  = 8192
)

// HTTPError represents a non-2xx HTTP response returned by the Hub or an intermediary.
type HTTPError struct {
	StatusCode int
	Method     string
	URL        string
	Body       string
}

func (e *HTTPError) Error() string {
	if e.Body != "" {
		return fmt.Sprintf("%s %s returned HTTP %d: %s", e.Method, e.URL, e.StatusCode, e.Body)
	}
	return fmt.Sprintf("%s %s returned HTTP %d", e.Method, e.URL, e.StatusCode)
}

// Transport manages proxy-aware HTTP and WebSocket connections without
// mutating http.DefaultTransport.
type Transport struct {
	mode string

	mu        sync.RWMutex
	preferred string

	directHTTP *http.Client
	systemHTTP *http.Client
	directWS   *http.Client
	systemWS   *http.Client
}

// NewTransport creates a Transport configured for "auto", "direct", or "system".
func NewTransport(proxyMode string) *Transport {
	mode := strings.ToLower(strings.TrimSpace(proxyMode))
	switch mode {
	case config.ProxyModeDirect, config.ProxyModeSystem:
	default:
		mode = config.ProxyModeAuto
	}

	directTr := cloneBaseTransport()
	directTr.Proxy = nil

	systemTr := cloneBaseTransport()
	systemTr.Proxy = http.ProxyFromEnvironment

	return &Transport{
		mode:       mode,
		directHTTP: &http.Client{Transport: directTr, Timeout: defaultHTTPTimeout},
		systemHTTP: &http.Client{Transport: systemTr, Timeout: defaultHTTPTimeout},
		directWS:   &http.Client{Transport: directTr},
		systemWS:   &http.Client{Transport: systemTr},
	}
}

// Mode returns the configured proxy mode ("auto", "direct", or "system").
func (t *Transport) Mode() string {
	return t.mode
}

// HTTPClient returns an *http.Client configured according to the transport's active proxy strategy.
func (t *Transport) HTTPClient() *http.Client {
	if t == nil {
		return &http.Client{Timeout: defaultHTTPTimeout}
	}
	if t.EffectiveMode() == config.ProxyModeSystem {
		return t.systemHTTP
	}
	return t.directHTTP
}

// DownloadHTTPClient returns an *http.Client sharing the transport's active proxy
// Transport with a streaming download timeout (defaulting to 5 minutes when timeout <= 0).
func (t *Transport) DownloadHTTPClient(timeout time.Duration) *http.Client {
	if timeout <= 0 {
		timeout = defaultDownloadTimeout
	}
	if t == nil {
		return &http.Client{Timeout: timeout}
	}
	base := t.httpClientFor(t.EffectiveMode())
	if base == nil {
		return &http.Client{Timeout: timeout}
	}
	return &http.Client{
		Transport: base.Transport,
		Timeout:   timeout,
	}
}

// EffectiveMode returns the currently preferred transport mode ("direct" or "system")
// or "auto" if no connection has succeeded yet in auto mode.
func (t *Transport) EffectiveMode() string {
	if t.mode != config.ProxyModeAuto {
		return t.mode
	}
	t.mu.RLock()
	pref := t.preferred
	t.mu.RUnlock()
	if pref != "" {
		return pref
	}
	return config.ProxyModeAuto
}

// ResetPreferred clears any remembered proxy preference in auto mode so the
// next dial or HTTP request re-probes direct before falling back to system proxy.
func (t *Transport) ResetPreferred() {
	if t == nil || t.mode != config.ProxyModeAuto {
		return
	}
	t.mu.Lock()
	t.preferred = ""
	t.mu.Unlock()
}

// DialWS opens a WebSocket connection using the configured proxy strategy.
func (t *Transport) DialWS(ctx context.Context, urlStr string, headers http.Header) (*websocket.Conn, *http.Response, error) {
	candidates := t.candidates()
	var lastErr error
	var lastResp *http.Response

	for _, mode := range candidates {
		client := t.wsClientFor(mode)
		opts := &websocket.DialOptions{
			HTTPClient: client,
			HTTPHeader: headers.Clone(),
		}
		conn, resp, err := websocket.Dial(ctx, urlStr, opts)
		if err == nil {
			t.remember(mode)
			return conn, resp, nil
		}
		lastErr = err
		lastResp = resp

		if ctx.Err() != nil {
			return nil, resp, err
		}
		// If the Hub itself rejected the upgrade with a 4xx (other than 407 Proxy Auth),
		// transport succeeded so fallback will not help.
		if resp != nil && resp.StatusCode >= 400 && resp.StatusCode < 500 && resp.StatusCode != http.StatusProxyAuthRequired {
			t.remember(mode)
			return nil, resp, err
		}
	}

	return nil, lastResp, lastErr
}

// DoJSON sends an HTTP request with an optional JSON body and decodes an optional JSON response.
func (t *Transport) DoJSON(ctx context.Context, method, urlStr string, reqBody any, respBody any, headers http.Header) (int, error) {
	var bodyBytes []byte
	if reqBody != nil {
		b, err := json.Marshal(reqBody)
		if err != nil {
			return 0, fmt.Errorf("marshal request body: %w", err)
		}
		bodyBytes = b
	}

	candidates := t.candidates()
	var lastStatus int
	var lastErr error

	for _, mode := range candidates {
		status, err, transportOK := t.doJSONOnce(ctx, t.httpClientFor(mode), method, urlStr, bodyBytes, respBody, headers)
		if transportOK {
			t.remember(mode)
			return status, err
		}
		lastStatus = status
		lastErr = err
		if ctx.Err() != nil {
			return status, err
		}
	}

	return lastStatus, lastErr
}

func (t *Transport) doJSONOnce(
	ctx context.Context,
	client *http.Client,
	method string,
	urlStr string,
	bodyBytes []byte,
	respBody any,
	headers http.Header,
) (int, error, bool) {
	var bodyReader io.Reader
	if bodyBytes != nil {
		bodyReader = bytes.NewReader(bodyBytes)
	}

	req, err := http.NewRequestWithContext(ctx, method, urlStr, bodyReader)
	if err != nil {
		return 0, fmt.Errorf("build request: %w", err), true
	}
	for k, vals := range headers {
		for _, v := range vals {
			req.Header.Add(k, v)
		}
	}
	if bodyBytes != nil && req.Header.Get("Content-Type") == "" {
		req.Header.Set("Content-Type", "application/json")
	}
	if req.Header.Get("Accept") == "" {
		req.Header.Set("Accept", "application/json")
	}

	resp, err := client.Do(req)
	if err != nil {
		return 0, err, false
	}
	defer resp.Body.Close()

	if resp.StatusCode == http.StatusProxyAuthRequired {
		msg, _ := readLimitedBody(resp.Body, maxErrorResponseBytes)
		return resp.StatusCode, &HTTPError{
			StatusCode: resp.StatusCode,
			Method:     method,
			URL:        urlStr,
			Body:       msg,
		}, false
	}

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		msg, _ := readLimitedBody(resp.Body, maxErrorResponseBytes)
		return resp.StatusCode, &HTTPError{
			StatusCode: resp.StatusCode,
			Method:     method,
			URL:        urlStr,
			Body:       msg,
		}, true
	}

	if respBody != nil {
		raw, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
		if err != nil {
			return resp.StatusCode, fmt.Errorf("read response body: %w", err), true
		}
		if len(bytes.TrimSpace(raw)) > 0 {
			if err := json.Unmarshal(raw, respBody); err != nil {
				return resp.StatusCode, fmt.Errorf("decode response body: %w", err), true
			}
		}
	} else {
		_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))
	}

	return resp.StatusCode, nil, true
}

func (t *Transport) candidates() []string {
	if t.mode == config.ProxyModeDirect {
		return []string{config.ProxyModeDirect}
	}
	if t.mode == config.ProxyModeSystem {
		return []string{config.ProxyModeSystem}
	}

	t.mu.RLock()
	pref := t.preferred
	t.mu.RUnlock()

	if pref == config.ProxyModeSystem {
		return []string{config.ProxyModeSystem, config.ProxyModeDirect}
	}
	return []string{config.ProxyModeDirect, config.ProxyModeSystem}
}

func (t *Transport) remember(mode string) {
	if t.mode != config.ProxyModeAuto {
		return
	}
	t.mu.Lock()
	t.preferred = mode
	t.mu.Unlock()
}

func (t *Transport) httpClientFor(mode string) *http.Client {
	if mode == config.ProxyModeSystem {
		return t.systemHTTP
	}
	return t.directHTTP
}

func (t *Transport) wsClientFor(mode string) *http.Client {
	if mode == config.ProxyModeSystem {
		return t.systemWS
	}
	return t.directWS
}

func cloneBaseTransport() *http.Transport {
	if base, ok := http.DefaultTransport.(*http.Transport); ok && base != nil {
		return base.Clone()
	}
	return &http.Transport{}
}

func readLimitedBody(r io.Reader, limit int64) (string, error) {
	b, err := io.ReadAll(io.LimitReader(r, limit))
	if err != nil {
		return "", err
	}
	return strings.TrimSpace(string(b)), nil
}

// IsHTTPStatus checks whether err is an *HTTPError with the given status code.
func IsHTTPStatus(err error, code int) bool {
	var he *HTTPError
	return errors.As(err, &he) && he.StatusCode == code
}
