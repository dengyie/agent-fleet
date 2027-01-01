package muse

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/coder/websocket"
	"github.com/google/uuid"
)

func (c *Client) RequestJSON(ctx context.Context, method, path string, params map[string]any, opts RequestOptions) (map[string]any, error) {
	if method != http.MethodGet && method != http.MethodPost && method != http.MethodPatch {
		return nil, fmt.Errorf("%w: unsupported method %q", ErrInvalidInput, method)
	}
	if !strings.HasPrefix(path, "/") || strings.Contains(path, "://") {
		return nil, fmt.Errorf("%w: invalid path %q", ErrInvalidInput, path)
	}
	maxBytes := opts.MaxResponseBytes
	if maxBytes <= 0 {
		maxBytes = MaxBodyBytes
	}
	if maxBytes > MaxBodyBytes {
		return nil, fmt.Errorf("%w: invalid response budget", ErrInvalidInput)
	}

	var body []byte
	reqPath := path
	if method == http.MethodGet && len(params) > 0 {
		q := url.Values{}
		for k, v := range params {
			if v == nil {
				continue
			}
			q.Set(k, fmt.Sprintf("%v", v))
		}
		if enc := q.Encode(); enc != "" {
			if strings.Contains(reqPath, "?") {
				reqPath += "&" + enc
			} else {
				reqPath += "?" + enc
			}
		}
	} else if method != http.MethodGet {
		if params == nil {
			params = map[string]any{}
		}
		encoded, err := json.Marshal(params)
		if err != nil {
			return nil, fmt.Errorf("marshal request params: %w", err)
		}
		body = encoded
	}

	if c.isCustomBase && c.isDirectHTTP() {
		return c.directHTTPJSON(ctx, method, reqPath, body, maxBytes)
	}

	vmID, authToken, notaryToken, wsURL, err := c.ensureCredentials(ctx)
	if err != nil {
		var directErr *directHTTPFallbackError
		if errors.As(err, &directErr) && c.isCustomBase {
			c.markDirectHTTP()
			return c.directHTTPJSON(ctx, method, reqPath, body, maxBytes)
		}
		return nil, err
	}
	return c.requestOverNoiseWS(ctx, wsURL, vmID, authToken, notaryToken, method, reqPath, body, opts.Service, opts.Subscription, maxBytes)
}

// FetchScreenshot retrieves a browser screenshot via the Muse gateway or custom REST endpoint,
// rejecting payloads larger than MaxBodyBytes (8 MiB).
func (c *Client) FetchScreenshot(ctx context.Context) ([]byte, string, error) {
	if c.isCustomBase && c.isDirectHTTP() {
		return c.fetchScreenshotHTTP(ctx)
	}

	vmID, authToken, notaryToken, wsURL, err := c.ensureCredentials(ctx)
	if err != nil {
		var directErr *directHTTPFallbackError
		if errors.As(err, &directErr) && c.isCustomBase {
			c.markDirectHTTP()
			return c.fetchScreenshotHTTP(ctx)
		}
		return nil, "", err
	}

	statusCode, headers, rawBody, err := c.rawOverNoiseWS(ctx, wsURL, vmID, authToken, notaryToken, http.MethodGet, "/api/browser/screenshot", nil, 0, false, MaxBodyBytes)
	if err != nil {
		return nil, "", err
	}
	if statusCode == http.StatusNotFound {
		statusCode, headers, rawBody, err = c.rawOverNoiseWS(ctx, wsURL, vmID, authToken, notaryToken, http.MethodGet, "/screenshot", nil, 0, false, MaxBodyBytes)
		if err != nil {
			return nil, "", err
		}
	}
	return decodeScreenshotPayload(statusCode, headers, rawBody)
}

func (c *Client) fetchScreenshotHTTP(ctx context.Context) ([]byte, string, error) {
	statusCode, headers, rawBody, err := c.directHTTPRaw(ctx, http.MethodGet, "/api/browser/screenshot", nil, MaxBodyBytes)
	if err != nil {
		return nil, "", err
	}
	if statusCode == http.StatusNotFound {
		statusCode, headers, rawBody, err = c.directHTTPRaw(ctx, http.MethodGet, "/screenshot", nil, MaxBodyBytes)
		if err != nil {
			return nil, "", err
		}
	}
	return decodeScreenshotPayload(statusCode, headers, rawBody)
}

func decodeScreenshotPayload(statusCode int, contentType string, rawBody []byte) ([]byte, string, error) {
	if len(rawBody) > MaxBodyBytes {
		return nil, "", ErrResponseTooLarge
	}
	if statusCode < 200 || statusCode >= 300 {
		return nil, "", &MuseError{Code: "muse_rejected", Detail: fmt.Sprintf("screenshot HTTP %d", statusCode), Status: 409}
	}
	trimmed := bytes.TrimSpace(rawBody)
	if strings.Contains(strings.ToLower(contentType), "application/json") || bytes.HasPrefix(trimmed, []byte("{")) {
		var obj map[string]any
		if err := json.Unmarshal(trimmed, &obj); err != nil {
			return nil, "", &MuseError{Code: "muse_protocol", Detail: "invalid screenshot JSON", Status: 502}
		}
		unwrapped, err := unwrapMuseEnvelope(obj, statusCode)
		if err != nil {
			return nil, "", err
		}
		b64 := stringVal(unwrapped, "data_base64")
		if b64 == "" {
			b64 = stringVal(unwrapped, "screenshot")
		}
		if b64 == "" {
			b64 = stringVal(unwrapped, "data")
		}
		if b64 == "" {
			return nil, "", &MuseError{Code: "muse_protocol", Detail: "missing screenshot payload", Status: 502}
		}
		decoded, err := base64.StdEncoding.DecodeString(b64)
		if err != nil {
			return nil, "", &MuseError{Code: "muse_protocol", Detail: "invalid screenshot base64", Status: 502}
		}
		if len(decoded) > MaxBodyBytes {
			return nil, "", ErrResponseTooLarge
		}
		mimeType := stringVal(unwrapped, "mime")
		if mimeType == "" {
			mimeType = stringVal(unwrapped, "mime_type")
		}
		if mimeType == "" {
			mimeType = detectImageMIME(decoded)
		}
		return decoded, mimeType, nil
	}
	mimeType := strings.TrimSpace(strings.Split(contentType, ";")[0])
	if !strings.HasPrefix(strings.ToLower(mimeType), "image/") {
		mimeType = detectImageMIME(rawBody)
	}
	return rawBody, mimeType, nil
}

func detectImageMIME(data []byte) string {
	switch {
	case bytes.HasPrefix(data, []byte{0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n'}):
		return "image/png"
	case bytes.HasPrefix(data, []byte{0xff, 0xd8, 0xff}):
		return "image/jpeg"
	case len(data) >= 6 && (string(data[:6]) == "GIF87a" || string(data[:6]) == "GIF89a"):
		return "image/gif"
	case len(data) >= 12 && string(data[:4]) == "RIFF" && string(data[8:12]) == "WEBP":
		return "image/webp"
	default:
		if len(data) == 0 {
			return "application/octet-stream"
		}
		return http.DetectContentType(data)
	}
}

type directHTTPFallbackError struct{}

func (e *directHTTPFallbackError) Error() string { return "fallback to direct http" }

func (c *Client) isDirectHTTP() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.directHTTP
}

func (c *Client) markDirectHTTP() {
	c.mu.Lock()
	c.directHTTP = true
	c.mu.Unlock()
}

func (c *Client) clearCredentials() {
	c.mu.Lock()
	c.creds = nil
	c.mu.Unlock()
}

func (c *Client) ensureCredentials(ctx context.Context) (vmID, authToken, notaryToken, gatewayWS string, err error) {
	c.mu.Lock()
	defer c.mu.Unlock()

	wsGateway := DefaultGatewayURL
	if c.isCustomBase {
		u, _ := url.Parse(c.baseURL)
		scheme := "ws"
		if u.Scheme == "https" {
			scheme = "wss"
		}
		wsGateway = scheme + "://" + u.Host + "/v1/noise"
	}

	if c.creds != nil && time.Now().Before(c.creds.expiresAt) {
		return c.creds.vmID, c.creds.token, c.creds.notaryToken, wsGateway, nil
	}

	sessMap, status, err := c.authHTTP(ctx, "/api/session?vm_state=live", nil)
	if err != nil {
		if c.isCustomBase && (status == http.StatusNotFound || status == http.StatusMethodNotAllowed || status == http.StatusNotImplemented) {
			return "", "", "", "", &directHTTPFallbackError{}
		}
		return "", "", "", "", err
	}
	if stringVal(sessMap, "status") != "assigned" {
		return "", "", "", "", &MuseError{Code: "muse_not_ready", Detail: "Muse VM is not assigned yet", Status: 409}
	}
	endpoint := stringVal(sessMap, "endpoint_url")
	vmID = stringVal(sessMap, "vm_id")
	vmName := stringVal(sessMap, "vm_name")
	if endpoint == "" || !vmIDRe.MatchString(vmID) || vmName == "" {
		return "", "", "", "", &MuseError{Code: "muse_protocol", Detail: "unrecognized Muse session environment", Status: 502}
	}
	parsedEndpoint, err := validateEndpointURL(endpoint, c.baseURL, c.isCustomBase)
	if err != nil {
		return "", "", "", "", err
	}
	if c.isCustomBase && parsedEndpoint != nil {
		wsGateway = parsedEndpoint.String()
		if !strings.HasSuffix(parsedEndpoint.Path, "/noise") && (parsedEndpoint.Path == "" || parsedEndpoint.Path == "/") {
			uCopy := *parsedEndpoint
			uCopy.Path = "/v1/noise"
			wsGateway = uCopy.String()
		}
	}

	tokMap, _, err := c.authHTTP(ctx, "/api/hatch/token", map[string]any{
		"vmAddress": endpoint,
		"vmName":    vmName,
	})
	if err != nil {
		return "", "", "", "", err
	}
	authToken = stringVal(tokMap, "token")
	notaryToken = stringVal(tokMap, "notary_token")
	if authToken == "" || len(authToken) > 8192 {
		return "", "", "", "", &MuseError{Code: "muse_protocol", Detail: "missing Muse gateway token", Status: 502}
	}
	if strings.HasPrefix(notaryToken, "delegation.") {
		return "", "", "", "", &MuseError{Code: "muse_confidential_vm", Detail: "confidential VM requires recovery key", Status: 409}
	}

	c.creds = &cachedCredentials{
		vmID:        vmID,
		token:       authToken,
		notaryToken: notaryToken,
		expiresAt:   time.Now().Add(credentialTTL),
	}
	return vmID, authToken, notaryToken, wsGateway, nil
}

func (c *Client) authHTTP(ctx context.Context, path string, body any) (map[string]any, int, error) {
	var bodyReader io.Reader
	method := http.MethodGet
	if body != nil {
		method = http.MethodPost
		raw, err := json.Marshal(body)
		if err != nil {
			return nil, 0, fmt.Errorf("marshal auth body: %w", err)
		}
		bodyReader = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.baseURL+path, bodyReader)
	if err != nil {
		return nil, 0, &MuseError{Code: "muse_auth_unavailable", Detail: "failed to construct auth request", Status: 502}
	}
	req.Header.Set("Cookie", c.cookieHeader)
	req.Header.Set("Origin", c.baseURL)
	req.Header.Set("Referer", c.baseURL+"/")
	req.Header.Set("Sec-Fetch-Site", "same-origin")
	req.Header.Set("Sec-Fetch-Mode", "cors")
	req.Header.Set("Sec-Fetch-Dest", "empty")
	req.Header.Set("Content-Type", "application/json")

	resp, err := c.httpClient.Do(req)
	if err != nil {
		return nil, 0, &MuseError{Code: "muse_auth_unavailable", Detail: "unable to contact Muse auth endpoint", Status: 502}
	}
	defer resp.Body.Close()

	if resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusForbidden {
		return nil, resp.StatusCode, &MuseError{Code: "muse_login_expired", Detail: "Muse session expired", Status: 409}
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, resp.StatusCode, &MuseError{Code: "muse_auth_unavailable", Detail: fmt.Sprintf("Muse auth HTTP %d", resp.StatusCode), Status: 502}
	}

	raw, err := io.ReadAll(io.LimitReader(resp.Body, maxAuthResponseBytes+1))
	if err != nil {
		return nil, resp.StatusCode, &MuseError{Code: "muse_auth_unavailable", Detail: "failed to read auth response", Status: 502}
	}
	if len(raw) > maxAuthResponseBytes {
		return nil, resp.StatusCode, &MuseError{Code: "muse_protocol", Detail: "Muse auth response too large", Status: 502}
	}
	var obj map[string]any
	if err := json.Unmarshal(raw, &obj); err != nil || obj == nil {
		return nil, resp.StatusCode, &MuseError{Code: "muse_protocol", Detail: "invalid Muse auth JSON", Status: 502}
	}
	return obj, resp.StatusCode, nil
}

func (c *Client) directHTTPJSON(ctx context.Context, method, path string, body []byte, maxBytes int) (map[string]any, error) {
	statusCode, _, raw, err := c.directHTTPRaw(ctx, method, path, body, maxBytes)
	if err != nil {
		return nil, err
	}
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 {
		trimmed = []byte("{}")
	}
	if statusCode == http.StatusUnauthorized || statusCode == http.StatusForbidden {
		return nil, &MuseError{Code: "muse_login_expired", Detail: "Muse session expired", Status: 409}
	}
	// Handle NDJSON subscription acks by parsing the first line.
	if idx := bytes.IndexByte(trimmed, '\n'); idx > 0 {
		trimmed = bytes.TrimSpace(trimmed[:idx])
	}
	var obj map[string]any
	if err := json.Unmarshal(trimmed, &obj); err != nil || obj == nil {
		return nil, &MuseError{Code: "muse_protocol", Detail: "invalid Muse JSON response", Status: 502}
	}
	return unwrapMuseEnvelope(obj, statusCode)
}

func (c *Client) directHTTPRaw(ctx context.Context, method, path string, body []byte, maxBytes int) (int, string, []byte, error) {
	var bodyReader io.Reader
	if body != nil {
		bodyReader = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.baseURL+path, bodyReader)
	if err != nil {
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "failed to build request", Status: 502}
	}
	req.Header.Set("Cookie", c.cookieHeader)
	req.Header.Set("Origin", c.baseURL)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept-Encoding", "identity")

	resp, err := c.httpClient.Do(req)
	if err != nil {
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse HTTP request failed", Status: 502}
	}
	defer resp.Body.Close()

	if resp.ContentLength > int64(maxBytes) {
		return resp.StatusCode, resp.Header.Get("Content-Type"), nil, ErrResponseTooLarge
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, int64(maxBytes)+1))
	if err != nil {
		return resp.StatusCode, resp.Header.Get("Content-Type"), nil, &MuseError{Code: "muse_transport", Detail: "failed to read response body", Status: 502}
	}
	if len(raw) > maxBytes {
		return resp.StatusCode, resp.Header.Get("Content-Type"), nil, ErrResponseTooLarge
	}
	return resp.StatusCode, resp.Header.Get("Content-Type"), raw, nil
}

func (c *Client) requestOverNoiseWS(
	ctx context.Context,
	wsBaseURL, vmID, authToken, notaryToken, method, path string,
	body []byte,
	service uint64,
	subscription bool,
	maxBytes int,
) (map[string]any, error) {
	statusCode, _, content, err := c.rawOverNoiseWS(ctx, wsBaseURL, vmID, authToken, notaryToken, method, path, body, service, subscription, maxBytes)
	if err != nil {
		return nil, err
	}
	trimmed := bytes.TrimSpace(content)
	if len(trimmed) == 0 {
		trimmed = []byte("{}")
	}
	if subscription && statusCode >= 200 && statusCode < 300 {
		if idx := bytes.IndexByte(trimmed, '\n'); idx > 0 {
			trimmed = bytes.TrimSpace(trimmed[:idx])
		}
	}
	var obj map[string]any
	if err := json.Unmarshal(trimmed, &obj); err != nil || obj == nil {
		return nil, &MuseError{Code: "muse_protocol", Detail: "invalid Muse JSON response", Status: 502}
	}
	return unwrapMuseEnvelope(obj, statusCode)
}

func (c *Client) rawOverNoiseWS(
	ctx context.Context,
	wsBaseURL, vmID, authToken, notaryToken, method, path string,
	body []byte,
	service uint64,
	subscription bool,
	maxBytes int,
) (int, string, []byte, error) {
	q := url.Values{}
	q.Set("vm_id", vmID)
	q.Set("auth_token", authToken)
	q.Set("app_id", "hatch-web")
	q.Set("request_id", uuid.NewString())
	if notaryToken != "" {
		q.Set("notary_token", notaryToken)
	}
	wsURL := wsBaseURL + "?" + q.Encode()

	dialCtx, cancel := context.WithTimeout(ctx, defaultHTTPTimeout)
	defer cancel()

	hdr := http.Header{}
	hdr.Set("Origin", c.baseURL)
	conn, _, err := websocket.Dial(dialCtx, wsURL, &websocket.DialOptions{
		HTTPClient: c.httpClient,
		HTTPHeader: hdr,
	})
	if err != nil {
		c.clearCredentials()
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse gateway connection failed", Status: 502}
	}
	defer func() {
		_ = conn.Close(websocket.StatusNormalClosure, "")
	}()
	conn.SetReadLimit(MaxWSFrameBytes)

	hs, err := NewMuseHandshake()
	if err != nil {
		return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "failed to init Noise handshake", Status: 502}
	}
	msg1, err := hs.MuseFirstMessage()
	if err != nil {
		return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "failed to create Noise msg1", Status: 502}
	}
	if err := conn.Write(dialCtx, websocket.MessageBinary, msg1); err != nil {
		c.clearCredentials()
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse handshake write failed", Status: 502}
	}

	msgType, msg2, err := conn.Read(dialCtx)
	if err != nil || msgType != websocket.MessageBinary {
		c.clearCredentials()
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse handshake read failed", Status: 502}
	}
	msg3, sendCipher, recvCipher, err := hs.MuseFinishHandshake(msg2)
	if err != nil {
		if errors.Is(err, ErrConfidentialVM) {
			return 0, "", nil, &MuseError{Code: "muse_confidential_vm", Detail: "confidential VM requires recovery key", Status: 409}
		}
		return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "Muse Noise handshake rejected", Status: 502}
	}
	if err := conn.Write(dialCtx, websocket.MessageBinary, msg3); err != nil {
		c.clearCredentials()
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse handshake msg3 write failed", Status: 502}
	}

	reqFrames, err := EncodeRequestFrames(method, path, body, service, sendCipher)
	if err != nil {
		return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "failed to encode request frames", Status: 502}
	}
	for _, frame := range reqFrames {
		if err := conn.Write(dialCtx, websocket.MessageBinary, frame); err != nil {
			c.clearCredentials()
			return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse request write failed", Status: 502}
		}
	}

	return readNoiseResponse(dialCtx, conn, recvCipher, subscription, maxBytes)
}

func readNoiseResponse(
	ctx context.Context,
	conn *websocket.Conn,
	recvCipher *CipherState,
	subscription bool,
	maxBytes int,
) (int, string, []byte, error) {
	decoder := NewFrameDecoder()
	var (
		content     bytes.Buffer
		status      = -1
		contentType string
	)
	for {
		msgType, encrypted, err := conn.Read(ctx)
		if err != nil {
			if errors.Is(ctx.Err(), context.DeadlineExceeded) {
				return 0, "", nil, &MuseError{Code: "muse_timeout", Detail: "Muse response timed out", Status: 504}
			}
			return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse response read failed", Status: 502}
		}
		if msgType != websocket.MessageBinary || len(encrypted) > MaxWSFrameBytes {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "invalid websocket frame", Status: 502}
		}
		plaintext, err := recvCipher.DecryptWithAD(nil, encrypted)
		if err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "Muse decryption failed", Status: 502}
		}
		assembled, err := decoder.Feed(plaintext)
		if err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		}
		if assembled == nil {
			continue
		}

		outer, err := ParseWireFields(assembled)
		if err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		}
		frameBytes, err := outer.OneBytes(1, nil)
		if err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		}
		frame, err := ParseWireFields(frameBytes)
		if err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		}
		streamID, err := frame.OneVarint(1, 0)
		if err != nil || streamID != 1 {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "unexpected stream id", Status: 502}
		}
		if _, hasReset := frame[5]; hasReset {
			return 0, "", nil, &MuseError{Code: "muse_stream_reset", Detail: "Muse reset stream", Status: 502}
		}

		var incoming []byte
		var ended uint64

		if respBytes, hasResp, err := frame.One(3); err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		} else if hasResp {
			respFields, err := ParseWireFields(respBytes.Bytes)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
			st, err := respFields.OneVarint(1, 0)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
			status = int(st)
			for _, rawHdr := range respFields[2] {
				hdrFields, err := ParseWireFields(rawHdr.Bytes)
				if err != nil {
					return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
				}
				hk, _ := hdrFields.OneBytes(1, nil)
				hv, _ := hdrFields.OneBytes(2, nil)
				lowerKey := strings.ToLower(string(hk))
				if lowerKey == "content-encoding" && len(hv) > 0 && string(hv) != "identity" {
					return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "unexpected content-encoding", Status: 502}
				}
				if lowerKey == "content-type" {
					contentType = string(hv)
				}
			}
			incoming, err = respFields.OneBytes(3, nil)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
			ended, err = respFields.OneVarint(4, 0)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
		} else if chunkVal, hasChunk, err := frame.One(4); err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		} else if hasChunk && status >= 0 {
			chunkFields, err := ParseWireFields(chunkVal.Bytes)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
			incoming, err = chunkFields.OneBytes(1, nil)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
			ended, err = chunkFields.OneVarint(2, 0)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
		} else {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "unexpected response frame", Status: 502}
		}

		if content.Len()+len(incoming) > maxBytes {
			return 0, "", nil, ErrResponseTooLarge
		}
		content.Write(incoming)

		if subscription && status >= 200 && status < 300 && len(bytes.TrimSpace(content.Bytes())) > 0 {
			scanner := bufio.NewScanner(bytes.NewReader(content.Bytes()))
			if scanner.Scan() {
				var probe map[string]any
				if json.Unmarshal(scanner.Bytes(), &probe) == nil && probe != nil {
					return status, contentType, scanner.Bytes(), nil
				}
			}
		}

		if ended != 0 {
			return status, contentType, content.Bytes(), nil
		}
	}
}

func unwrapMuseEnvelope(value map[string]any, status int) (map[string]any, error) {
	if status < 200 || status >= 300 {
		return nil, &MuseError{Code: "muse_rejected", Detail: fmt.Sprintf("Muse rejected request (status %d)", status), Status: 409}
	}
	if okVal, hasOK := value["ok"].(bool); hasOK && !okVal {
		return nil, &MuseError{Code: "muse_rejected", Detail: "Muse rejected operation", Status: 409}
	}
	if st, _ := value["status"].(string); st == "err" {
		return nil, &MuseError{Code: "muse_rejected", Detail: "Muse rejected operation", Status: 409}
	}
	if _, hasErr := value["error"]; hasErr {
		return nil, &MuseError{Code: "muse_rejected", Detail: "Muse returned error", Status: 409}
	}
	if okVal, hasOK := value["ok"].(bool); hasOK && okVal {
		if res, ok := value["result"].(map[string]any); ok {
			return res, nil
		}
		return value, nil
	}
	if typ, _ := value["type"].(string); typ == "res" {
		if st, _ := value["status"].(string); st == "ok" {
			if payload, ok := value["payload"].(map[string]any); ok {
				return payload, nil
			}
			return map[string]any{}, nil
		}
	}
	return value, nil
}
