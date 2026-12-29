package agents

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"unicode/utf8"
)

const (
	// acpConnMaxFrameBytes matches t3code's 16 MiB stdout protocol line cap.
	acpConnMaxFrameBytes = 16 << 20
	acpMaxStderrTail     = 32 * 1024
	acpMaxPendingCalls   = 32
	acpMaxCanceledIDs    = 256
)

type acpCallReply struct {
	result json.RawMessage
	err    error
}

// acpConnOptions configures a persistent full-duplex ACP JSON-RPC 2.0 connection.
type acpConnOptions struct {
	// OnNotification handles server-sent JSON-RPC notifications in strict wire order.
	OnNotification func(f acpFrame)
	// OnRequest handles server-sent JSON-RPC requests (permission, elicitation, fs/read_text_file).
	// Returning (nil, nil) sends JSON-RPC -32601 Method not found.
	// Returning (nil, *acpRPCError) sends that structured JSON-RPC error response.
	OnRequest func(ctx context.Context, f acpFrame) (any, error)
	// OnAuthorizationURL is called when agy emits an OAuth link on stdout or via the BROWSER helper on stderr.
	// Returning a non-nil error terminates the connection cleanly (used to fail closed when sign-in is required).
	OnAuthorizationURL func(url string) error
	// OnClose is invoked once when the read loop terminates.
	OnClose func(err error)
}

type acpNotifItem struct {
	frame   acpFrame
	barrier chan struct{}
}

// acpConn is a persistent, concurrent, full-duplex NDJSON JSON-RPC 2.0 connection
// mirroring t3code's effect-acp client + AcpSessionRuntime transport layer.
type acpConn struct {
	input  io.ReadCloser
	output io.WriteCloser
	opts   acpConnOptions

	writeMu sync.Mutex

	pendingMu   sync.Mutex
	pending     map[string]chan acpCallReply
	canceledIDs map[string]struct{}
	nextID      atomic.Uint64

	stderrMu   sync.Mutex
	stderrTail []byte

	closeOnce sync.Once
	done      chan struct{}
	closeErr  error
	errMu     sync.Mutex

	reqCtx    context.Context
	reqCancel context.CancelFunc

	notifCh chan acpNotifItem
	notifWG sync.WaitGroup
	reqWG   sync.WaitGroup
}

func newACPConn(input io.ReadCloser, output io.WriteCloser, stderr io.ReadCloser, opts acpConnOptions) *acpConn {
	reqCtx, reqCancel := context.WithCancel(context.Background())
	c := &acpConn{
		input:       input,
		output:      output,
		opts:        opts,
		pending:     make(map[string]chan acpCallReply),
		canceledIDs: make(map[string]struct{}),
		done:        make(chan struct{}),
		reqCtx:      reqCtx,
		reqCancel:   reqCancel,
		notifCh:     make(chan acpNotifItem, 256),
	}

	c.notifWG.Add(1)
	go c.notificationLoop()
	go c.readLoop()
	if stderr != nil {
		go c.stderrLoop(stderr)
	}
	return c
}

// Closed returns a channel that is closed when the connection terminates.
func (c *acpConn) Closed() <-chan struct{} {
	return c.done
}

// CloseError returns the terminal transport error, if any.
func (c *acpConn) CloseError() error {
	c.errMu.Lock()
	defer c.errMu.Unlock()
	return c.closeErr
}

// StderrTail returns the bounded tail of stderr captured from the ACP child process.
func (c *acpConn) StderrTail() string {
	c.stderrMu.Lock()
	defer c.stderrMu.Unlock()
	return string(c.stderrTail)
}

// Close terminates the connection, closes stdio pipes, and unblocks all pending callers.
func (c *acpConn) Close() {
	c.closeWithError(acpError("transport_closed"))
}

func (c *acpConn) closeWithError(err error) {
	c.closeOnce.Do(func() {
		if err == nil {
			err = acpError("transport_closed")
		}
		c.errMu.Lock()
		c.closeErr = err
		c.errMu.Unlock()

		c.reqCancel()
		close(c.done)
		_ = c.input.Close()
		_ = c.output.Close()

		c.pendingMu.Lock()
		for id, ch := range c.pending {
			delete(c.pending, id)
			ch <- acpCallReply{err: err}
		}
		c.pendingMu.Unlock()

		if c.opts.OnClose != nil {
			c.opts.OnClose(err)
		}
	})
}

func (c *acpConn) sendRaw(value any) error {
	raw, err := json.Marshal(value)
	if err != nil || len(raw)+1 > acpConnMaxFrameBytes {
		return acpError("frame_too_large")
	}
	raw = append(raw, '\n')

	c.writeMu.Lock()
	defer c.writeMu.Unlock()

	select {
	case <-c.done:
		return c.CloseError()
	default:
	}

	n, err := c.output.Write(raw)
	if err != nil || n != len(raw) {
		c.closeWithError(acpError("write_failed"))
		return acpError("write_failed")
	}
	return nil
}

// Notify sends a JSON-RPC 2.0 notification (no response expected).
func (c *acpConn) Notify(ctx context.Context, method string, params any) error {
	if ctx != nil && ctx.Err() != nil {
		return ctx.Err()
	}
	return c.sendRaw(map[string]any{
		"jsonrpc": "2.0",
		"method":  method,
		"params":  params,
	})
}

// CallAsync sends a JSON-RPC 2.0 request and immediately returns a channel for its correlated
// response once the wire frame has been written to stdio. Used by mid-turn ACP prompt steering
// so the Steer RPC proves delivery without blocking on the steered turn's full completion.
func (c *acpConn) CallAsync(method string, params any) (<-chan acpCallReply, error) {
	numID := c.nextID.Add(1)
	idKey := strconv.FormatUint(numID, 10)
	replyCh := make(chan acpCallReply, 1)

	c.pendingMu.Lock()
	select {
	case <-c.done:
		c.pendingMu.Unlock()
		return nil, c.CloseError()
	default:
	}
	if len(c.pending) >= acpMaxPendingCalls {
		c.pendingMu.Unlock()
		return nil, acpError("pending_limit")
	}
	c.pending[idKey] = replyCh
	c.pendingMu.Unlock()

	if err := c.sendRaw(map[string]any{
		"jsonrpc": "2.0",
		"id":      numID,
		"method":  method,
		"params":  params,
	}); err != nil {
		c.pendingMu.Lock()
		delete(c.pending, idKey)
		c.pendingMu.Unlock()
		return nil, err
	}
	return replyCh, nil
}

// Call sends a JSON-RPC 2.0 request and awaits its correlated response.
// Multiple concurrent Calls (e.g., mid-turn prompt steer, set_model, cancel) are supported safely.
func (c *acpConn) Call(ctx context.Context, method string, params any) (json.RawMessage, error) {
	if ctx == nil {
		ctx = context.Background()
	}
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}

	numID := c.nextID.Add(1)
	idKey := strconv.FormatUint(numID, 10)
	replyCh := make(chan acpCallReply, 1)

	c.pendingMu.Lock()
	select {
	case <-c.done:
		c.pendingMu.Unlock()
		return nil, c.CloseError()
	default:
	}
	if len(c.pending) >= acpMaxPendingCalls {
		c.pendingMu.Unlock()
		return nil, acpError("pending_limit")
	}
	c.pending[idKey] = replyCh
	c.pendingMu.Unlock()

	if err := c.sendRaw(map[string]any{
		"jsonrpc": "2.0",
		"id":      numID,
		"method":  method,
		"params":  params,
	}); err != nil {
		c.pendingMu.Lock()
		delete(c.pending, idKey)
		c.pendingMu.Unlock()
		return nil, err
	}

	select {
	case rep := <-replyCh:
		if rep.err != nil {
			var rpcErr *acpRPCError
			if errors.As(rep.err, &rpcErr) && rpcErr.Method == "" {
				rpcErr.Method = method
			}
			return nil, rep.err
		}
		return rep.result, nil
	case <-ctx.Done():
		c.pendingMu.Lock()
		delete(c.pending, idKey)
		if c.canceledIDs == nil {
			c.canceledIDs = make(map[string]struct{})
		}
		if len(c.canceledIDs) >= acpMaxCanceledIDs {
			clear(c.canceledIDs)
		}
		c.canceledIDs[idKey] = struct{}{}
		c.pendingMu.Unlock()
		return nil, ctx.Err()
	case <-c.done:
		return nil, c.CloseError()
	}
}

func (c *acpConn) notificationLoop() {
	defer c.notifWG.Done()
	handleItem := func(item acpNotifItem) {
		if item.barrier != nil {
			close(item.barrier)
			return
		}
		if c.opts.OnNotification != nil {
			c.opts.OnNotification(item.frame)
		}
	}
	for {
		select {
		case item, ok := <-c.notifCh:
			if !ok {
				return
			}
			handleItem(item)
		case <-c.done:
			for {
				select {
				case item, ok := <-c.notifCh:
					if !ok {
						return
					}
					handleItem(item)
				default:
					return
				}
			}
		}
	}
}

// DrainNotifications blocks until all notifications enqueued prior to this call have been processed.
func (c *acpConn) DrainNotifications(ctx context.Context) {
	if ctx == nil {
		ctx = context.Background()
	}
	barrier := make(chan struct{})
	select {
	case c.notifCh <- acpNotifItem{barrier: barrier}:
	case <-ctx.Done():
		return
	case <-c.done:
		return
	}
	select {
	case <-barrier:
	case <-ctx.Done():
	case <-c.done:
	}
}

func (c *acpConn) readLoop() {
	r := bufio.NewReaderSize(c.input, 64*1024)
	authPrefix := []byte(AntigravityAuthStdoutPrefix)
	for {
		var line []byte
		var err error
		for {
			var part []byte
			part, err = r.ReadSlice('\n')
			if len(line)+len(part) > acpConnMaxFrameBytes {
				err = acpError("frame_too_large")
				break
			}
			line = append(line, part...)
			if !errors.Is(err, bufio.ErrBufferFull) {
				break
			}
		}
		if err != nil {
			if len(line) > 0 && errors.Is(err, io.EOF) {
				c.closeWithError(acpError("partial_frame"))
				return
			}
			if stringsACPError(err) {
				c.closeWithError(err)
				return
			}
			c.closeWithError(acpError("transport_closed"))
			return
		}

		// Mirror t3code's makeAntigravityStdoutTransform: intercept non-JSON Google auth URL banners.
		if bytes.HasPrefix(line, authPrefix) {
			rawURL := strings.TrimSpace(strings.TrimPrefix(string(line), AntigravityAuthStdoutPrefix))
			if authReq, parseErr := ParseAntigravityAuthorizationURL(rawURL, ""); parseErr == nil {
				if c.opts.OnAuthorizationURL != nil {
					if cbErr := c.opts.OnAuthorizationURL(authReq.AuthorizationURL); cbErr != nil {
						c.closeWithError(cbErr)
						return
					}
				} else {
					c.closeWithError(errors.New(AntigravitySignInRequiredMessage))
					return
				}
			} else {
				c.closeWithError(acpError("invalid_auth_url"))
				return
			}
			continue
		}

		trimmed := bytes.TrimSpace(line)
		if len(trimmed) == 0 {
			continue
		}
		if !utf8.Valid(trimmed) {
			c.closeWithError(acpError("invalid_frame"))
			return
		}

		var f acpFrame
		if json.Unmarshal(trimmed, &f) != nil || f.JSONRPC != "2.0" {
			c.closeWithError(acpError("invalid_frame"))
			return
		}
		if len(f.ID) > 0 && !validACPRPCID(f.ID) {
			c.closeWithError(acpError("invalid_request_id"))
			return
		}

		if f.Method != "" {
			if len(f.Result) > 0 || len(f.Error) > 0 {
				c.closeWithError(acpError("invalid_frame"))
				return
			}
			if len(f.ID) == 0 {
				// Notification: deliver in strict wire order.
				select {
				case c.notifCh <- acpNotifItem{frame: f}:
				case <-c.done:
					return
				}
			} else {
				// Server-initiated request: handle asynchronously so readLoop never deadlocks
				// while waiting on user approval/question or file read.
				c.reqWG.Add(1)
				go c.handleServerRequest(f)
			}
			continue
		}

		// Response frame.
		if len(f.ID) == 0 || (len(f.Result) == 0) == (len(f.Error) == 0) {
			c.closeWithError(acpError("invalid_frame"))
			return
		}
		idKey := string(bytes.TrimSpace(f.ID))
		c.pendingMu.Lock()
		ch, ok := c.pending[idKey]
		wasCanceled := false
		if ok {
			delete(c.pending, idKey)
		} else if _, found := c.canceledIDs[idKey]; found {
			delete(c.canceledIDs, idKey)
			wasCanceled = true
		}
		c.pendingMu.Unlock()
		if !ok {
			if wasCanceled {
				continue
			}
			// Unknown or duplicate response ID is a protocol violation.
			c.closeWithError(acpError("response_id_mismatch"))
			return
		}

		if len(f.Error) > 0 {
			var rpcErr acpRPCError
			if json.Unmarshal(f.Error, &rpcErr) != nil {
				ch <- acpCallReply{err: acpError("remote_error")}
			} else {
				ch <- acpCallReply{err: &rpcErr}
			}
			continue
		}
		if len(f.Result) == 0 {
			ch <- acpCallReply{err: acpError("invalid_result")}
			continue
		}
		ch <- acpCallReply{result: f.Result}
	}
}

func (c *acpConn) handleServerRequest(f acpFrame) {
	defer c.reqWG.Done()
	var result any
	var err error
	if c.opts.OnRequest != nil {
		result, err = c.opts.OnRequest(c.reqCtx, f)
	}

	reply := map[string]any{
		"jsonrpc": "2.0",
		"id":      f.ID,
	}
	if err != nil {
		var rpcErr *acpRPCError
		if errors.As(err, &rpcErr) {
			reply["error"] = map[string]any{
				"code":    rpcErr.Code,
				"message": rpcErr.Message,
			}
		} else {
			reply["error"] = map[string]any{
				"code":    -32603,
				"message": err.Error(),
			}
		}
	} else if c.opts.OnRequest == nil || result == nil {
		reply["error"] = map[string]any{
			"code":    -32601,
			"message": "Method not found",
		}
	} else {
		reply["result"] = result
	}
	_ = c.sendRaw(reply)
}

func (c *acpConn) stderrLoop(stderr io.ReadCloser) {
	defer stderr.Close()
	buf := make([]byte, 8*1024)
	var linePending strings.Builder
	for {
		n, err := stderr.Read(buf)
		if n > 0 {
			chunk := buf[:n]
			c.appendStderrTail(chunk)
			for _, b := range chunk {
				if b == '\n' {
					c.inspectStderrLine(strings.TrimRight(linePending.String(), "\r"))
					linePending.Reset()
				} else if linePending.Len() < agyMaxAuthURLLength+256 {
					linePending.WriteByte(b)
				}
			}
		}
		if err != nil {
			if linePending.Len() > 0 {
				c.inspectStderrLine(strings.TrimRight(linePending.String(), "\r"))
			}
			return
		}
	}
}

func (c *acpConn) appendStderrTail(chunk []byte) {
	c.stderrMu.Lock()
	defer c.stderrMu.Unlock()
	if len(chunk) >= acpMaxStderrTail {
		c.stderrTail = append(c.stderrTail[:0], chunk[len(chunk)-acpMaxStderrTail:]...)
		return
	}
	combined := len(c.stderrTail) + len(chunk)
	if combined > acpMaxStderrTail {
		drop := combined - acpMaxStderrTail
		c.stderrTail = append(c.stderrTail[drop:], chunk...)
	} else {
		c.stderrTail = append(c.stderrTail, chunk...)
	}
}

func (c *acpConn) inspectStderrLine(line string) {
	if len(line) > agyMaxAuthURLLength+256 {
		return
	}
	var rawURL string
	switch {
	case strings.HasPrefix(line, AntigravityAuthStdoutPrefix):
		rawURL = strings.TrimSpace(strings.TrimPrefix(line, AntigravityAuthStdoutPrefix))
	case strings.HasPrefix(line, AntigravityAuthBrowserMarker):
		var decoded string
		if json.Unmarshal([]byte(strings.TrimPrefix(line, AntigravityAuthBrowserMarker)), &decoded) == nil {
			rawURL = strings.TrimSpace(decoded)
		}
	default:
		return
	}
	if rawURL == "" {
		return
	}
	authReq, err := ParseAntigravityAuthorizationURL(rawURL, "")
	if err != nil {
		return
	}
	if c.opts.OnAuthorizationURL != nil {
		if cbErr := c.opts.OnAuthorizationURL(authReq.AuthorizationURL); cbErr != nil {
			c.closeWithError(cbErr)
		}
	} else {
		c.closeWithError(errors.New(AntigravitySignInRequiredMessage))
	}
}
