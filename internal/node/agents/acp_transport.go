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
	"unicode/utf8"
)

const acpMaxFrameBytes = 1 << 20

// ACP has one outstanding host request per owned turn. Notifications and native
// requests are drained in wire order before the corresponding response returns.
// There is no background callback that can outlive the turn or reorder deltas.
type acpFrame struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id,omitempty"`
	Method  string          `json:"method,omitempty"`
	Params  json.RawMessage `json:"params,omitempty"`
	Result  json.RawMessage `json:"result,omitempty"`
	Error   json.RawMessage `json:"error,omitempty"`
}
type acpRead struct {
	frame acpFrame
	err   error
}
type acpWrite struct {
	data []byte
	done chan error
}
type acpTransport struct {
	input     io.ReadCloser
	output    io.WriteCloser
	frames    chan acpRead
	writes    chan acpWrite
	pending   chan struct{}
	done      chan struct{}
	closeOnce sync.Once
	nextID    uint64 // protected by sole pending slot
}

func acpError(code string) error { return errors.New("agy_acp_" + code) }

func newACPTransport(input io.ReadCloser, output io.WriteCloser) *acpTransport {
	t := &acpTransport{input: input, output: output, frames: make(chan acpRead, 8), writes: make(chan acpWrite, 1), pending: make(chan struct{}, 1), done: make(chan struct{})}
	go t.readLoop()
	go t.writeLoop()
	return t
}
func (t *acpTransport) Close() {
	t.closeOnce.Do(func() { close(t.done); _ = t.input.Close(); _ = t.output.Close() })
}
func (t *acpTransport) readLoop() {
	r := bufio.NewReaderSize(t.input, 32*1024)
	for {
		var line []byte
		var err error
		for {
			var part []byte
			part, err = r.ReadSlice('\n')
			if len(line)+len(part) > acpMaxFrameBytes {
				err = acpError("frame_too_large")
				break
			}
			line = append(line, part...)
			if !errors.Is(err, bufio.ErrBufferFull) {
				break
			}
		}
		var f acpFrame
		switch {
		case err != nil:
			if len(line) > 0 && errors.Is(err, io.EOF) {
				err = acpError("partial_frame")
			} else if !stringsACPError(err) {
				err = acpError("transport_closed")
			}
		case !utf8.Valid(line):
			err = acpError("invalid_frame")
		case json.Unmarshal(line, &f) != nil || f.JSONRPC != "2.0":
			err = acpError("invalid_frame")
		case len(f.ID) > 0 && !validACPRPCID(f.ID):
			err = acpError("invalid_request_id")
		case f.Method != "" && (len(f.Result) > 0 || len(f.Error) > 0):
			err = acpError("invalid_frame")
		case f.Method == "" && (len(f.ID) == 0 || (len(f.Result) == 0) == (len(f.Error) == 0)):
			err = acpError("invalid_frame")
		}
		select {
		case t.frames <- acpRead{f, err}:
		case <-t.done:
			return
		}
		if err != nil {
			return
		}
	}
}
func stringsACPError(err error) bool {
	return err != nil && strings.HasPrefix(err.Error(), "agy_acp_")
}
func (t *acpTransport) writeLoop() {
	for {
		select {
		case w := <-t.writes:
			n, err := t.output.Write(w.data)
			if err != nil || n != len(w.data) {
				err = acpError("write_failed")
			}
			w.done <- err
		case <-t.done:
			return
		}
	}
}
func (t *acpTransport) send(ctx context.Context, value any) error {
	raw, err := json.Marshal(value)
	if err != nil || len(raw)+1 > acpMaxFrameBytes {
		return acpError("frame_too_large")
	}
	w := acpWrite{append(raw, '\n'), make(chan error, 1)}
	select {
	case t.writes <- w:
	case <-ctx.Done():
		t.Close()
		return ctx.Err()
	case <-t.done:
		return acpError("transport_closed")
	}
	select {
	case err := <-w.done:
		if err != nil {
			t.Close()
		}
		return err
	case <-ctx.Done():
		t.Close()
		return ctx.Err()
	case <-t.done:
		return acpError("transport_closed")
	}
}
func (t *acpTransport) Notify(ctx context.Context, method string, params any) error {
	return t.send(ctx, map[string]any{"jsonrpc": "2.0", "method": method, "params": params})
}
func (t *acpTransport) Request(ctx context.Context, method string, params any, handle func(acpFrame) (any, error)) (json.RawMessage, error) {
	select {
	case t.pending <- struct{}{}:
	default:
		return nil, acpError("pending_limit")
	}
	defer func() { <-t.pending }()
	t.nextID++
	id := strconv.FormatUint(t.nextID, 10)
	if err := t.send(ctx, map[string]any{"jsonrpc": "2.0", "id": t.nextID, "method": method, "params": params}); err != nil {
		return nil, err
	}
	for {
		select {
		case r := <-t.frames:
			if r.err != nil {
				t.Close()
				return nil, r.err
			}
			f := r.frame
			if f.Method != "" {
				var result any
				var err error
				if handle != nil {
					result, err = handle(f)
				}
				if err != nil {
					t.Close()
					return nil, err
				}
				if len(f.ID) > 0 {
					if !validACPRPCID(f.ID) {
						t.Close()
						return nil, acpError("invalid_request_id")
					}
					reply := map[string]any{"jsonrpc": "2.0", "id": f.ID, "result": result}
					if handle == nil || result == nil {
						delete(reply, "result")
						reply["error"] = map[string]any{"code": -32601, "message": "Method not found"}
					}
					if err := t.send(ctx, reply); err != nil {
						return nil, err
					}
				}
				continue
			}
			if string(f.ID) != id {
				t.Close()
				return nil, acpError("response_id_mismatch")
			}
			if len(f.Error) > 0 {
				return nil, acpError("remote_error")
			}
			if len(f.Result) == 0 || bytes.Equal(f.Result, []byte("null")) {
				return nil, acpError("invalid_result")
			}
			return f.Result, nil
		case <-ctx.Done():
			t.Close()
			return nil, ctx.Err()
		case <-t.done:
			return nil, acpError("transport_closed")
		}
	}
}

func validACPRPCID(raw json.RawMessage) bool {
	if len(raw) == 0 || len(raw) > 258 {
		return false
	}
	var s string
	if json.Unmarshal(raw, &s) == nil {
		return validACPIdentity(s)
	}
	n, err := strconv.ParseInt(string(raw), 10, 64)
	return err == nil && n >= 0
}

// Receive handles one post-prompt native update/request without creating another
// prompt. An unsolicited response is a protocol violation, including duplicates.
func (t *acpTransport) Receive(ctx context.Context, handle func(acpFrame) (any, error)) error {
	select {
	case t.pending <- struct{}{}:
	default:
		return acpError("pending_limit")
	}
	defer func() { <-t.pending }()
	select {
	case r := <-t.frames:
		if r.err != nil {
			return r.err
		}
		if r.frame.Method == "" {
			return acpError("unexpected_response")
		}
		result, err := handle(r.frame)
		if err != nil {
			return err
		}
		if len(r.frame.ID) > 0 {
			if !validACPRPCID(r.frame.ID) {
				return acpError("invalid_request_id")
			}
			reply := map[string]any{"jsonrpc": "2.0", "id": r.frame.ID, "result": result}
			if result == nil {
				delete(reply, "result")
				reply["error"] = map[string]any{"code": -32601, "message": "Method not found"}
			}
			return t.send(ctx, reply)
		}
		return nil
	case <-ctx.Done():
		return ctx.Err()
	case <-t.done:
		return acpError("transport_closed")
	}
}
