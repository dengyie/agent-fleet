package agents

import (
	"context"
	"encoding/json"
	"io"
	"strings"
	"testing"
	"time"
)

// The peer writes literal wire frames, independently of product DTOs.
func TestACPTransportOrderedFrames(t *testing.T) {
	input, peerOut := io.Pipe()
	peerIn, output := io.Pipe()
	tr := newACPTransport(input, output)
	defer tr.Close()
	go func() {
		defer peerOut.Close()
		defer peerIn.Close()
		buf := make([]byte, 4096)
		n, _ := peerIn.Read(buf)
		if !strings.Contains(string(buf[:n]), `"method":"initialize"`) {
			return
		}
		io.WriteString(peerOut, "{\"jsonrpc\":\"2.0\",\"method\":\"session/update\",\"params\":{\"n\":1}}\n{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"protocolVersion\":1}}\n")
	}()
	seen := false
	got, err := tr.Request(context.Background(), "initialize", map[string]any{}, func(f acpFrame) (any, error) { seen = f.Method == "session/update"; return nil, nil })
	if err != nil || !seen || !strings.Contains(string(got), `"protocolVersion":1`) {
		t.Fatalf("result=%s seen=%v err=%v", got, seen, err)
	}
}

func TestACPTransportRejectsMalformedPeer(t *testing.T) {
	cases := map[string]string{
		"unknown_id":    "{\"jsonrpc\":\"2.0\",\"id\":2,\"result\":{}}\n",
		"string_id":     "{\"jsonrpc\":\"2.0\",\"id\":\"1\",\"result\":{}}\n",
		"bad_version":   "{\"jsonrpc\":\"1.0\",\"id\":1,\"result\":{}}\n",
		"partial":       "{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{}}",
		"oversized":     strings.Repeat("x", (1<<20)+1) + "\n",
		"invalid_utf8":  "\xff\n",
		"double_result": "{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{},\"error\":{\"code\":1}}\n",
	}
	for name, wire := range cases {
		t.Run(name, func(t *testing.T) {
			tr := newACPTransport(io.NopCloser(strings.NewReader(wire)), nopWriteCloser{io.Discard})
			defer tr.Close()
			ctx, cancel := context.WithTimeout(context.Background(), time.Second)
			defer cancel()
			_, err := tr.Request(ctx, "initialize", nil, nil)
			if err == nil || strings.Contains(err.Error(), wire) {
				t.Fatalf("unsafe result %v", err)
			}
		})
	}
}

type nopWriteCloser struct{ io.Writer }

func (nopWriteCloser) Close() error { return nil }

func TestACPTransportCancellationAndPendingBound(t *testing.T) {
	input, peer := io.Pipe()
	defer peer.Close()
	tr := newACPTransport(input, nopWriteCloser{io.Discard})
	defer tr.Close()
	ctx, cancel := context.WithCancel(context.Background())
	started := make(chan struct{})
	done := make(chan error, 1)
	go func() { close(started); _, err := tr.Request(ctx, "session/prompt", nil, nil); done <- err }()
	<-started
	// Wait for the sole pending slot rather than racing the goroutine scheduler.
	deadline := time.Now().Add(time.Second)
	for len(tr.pending) == 0 && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	if _, err := tr.Request(context.Background(), "another", nil, nil); err == nil {
		t.Fatal("unbounded pending")
	}
	cancel()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("missing cancellation")
		}
	case <-time.After(time.Second):
		t.Fatal("stalled cancellation")
	}
}

func TestACPTransportClientRequestLiteralResponse(t *testing.T) {
	input, peerOut := io.Pipe()
	peerIn, output := io.Pipe()
	tr := newACPTransport(input, output)
	defer tr.Close()
	errCh := make(chan error, 1)
	go func() {
		defer peerOut.Close()
		defer peerIn.Close()
		dec := json.NewDecoder(peerIn)
		var frame map[string]any
		if err := dec.Decode(&frame); err != nil {
			errCh <- err
			return
		}
		io.WriteString(peerOut, "{\"jsonrpc\":\"2.0\",\"id\":\"permission-1\",\"method\":\"session/request_permission\",\"params\":{}}\n")
		if err := dec.Decode(&frame); err != nil {
			errCh <- err
			return
		}
		if frame["id"] != "permission-1" || frame["result"] == nil {
			errCh <- io.ErrUnexpectedEOF
			return
		}
		io.WriteString(peerOut, "{\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{}}\n")
		errCh <- nil
	}()
	_, err := tr.Request(context.Background(), "session/prompt", nil, func(acpFrame) (any, error) {
		return map[string]any{"outcome": map[string]any{"outcome": "cancelled"}}, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := <-errCh; err != nil {
		t.Fatal(err)
	}
}
