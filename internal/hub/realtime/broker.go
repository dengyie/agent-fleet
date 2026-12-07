package realtime

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sync"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	subscriberBufferSize = 128
	defaultWriteTimeout  = 10 * time.Second
	defaultRPCTimeout    = 10 * time.Second
)

var (
	ErrNodeOffline = errors.New("node is offline")
	ErrRPCTimeout  = errors.New("node rpc timed out")
	ErrNodeClosed  = errors.New("node connection closed")
)

// Event represents a server-sent event broadcast to connected operator UIs.
type Event struct {
	Type string
	Data json.RawMessage
}

// Broker fans out realtime Hub events to active SSE subscribers without blocking publishers.
type Broker struct {
	mu   sync.RWMutex
	subs map[string]chan Event
}

// NewBroker creates an empty SSE event broker.
func NewBroker() *Broker {
	return &Broker{
		subs: make(map[string]chan Event),
	}
}

// Subscribe registers a new SSE subscriber and returns its ID, receive channel, and cleanup function.
func (b *Broker) Subscribe() (string, <-chan Event, func()) {
	id := uuid.NewString()
	ch := make(chan Event, subscriberBufferSize)

	b.mu.Lock()
	b.subs[id] = ch
	b.mu.Unlock()

	var once sync.Once
	unsub := func() {
		once.Do(func() {
			b.mu.Lock()
			if existing, ok := b.subs[id]; ok {
				delete(b.subs, id)
				close(existing)
			}
			b.mu.Unlock()
		})
	}
	return id, ch, unsub
}

// Publish broadcasts an event of eventType with JSON-marshaled payload to all subscribers.
func (b *Broker) Publish(eventType string, payload any) {
	if b == nil || eventType == "" {
		return
	}
	var raw json.RawMessage
	switch v := payload.(type) {
	case nil:
		raw = json.RawMessage(`{}`)
	case json.RawMessage:
		if len(v) == 0 {
			raw = json.RawMessage(`{}`)
		} else {
			raw = v
		}
	default:
		encoded, err := json.Marshal(v)
		if err != nil {
			return
		}
		raw = encoded
	}

	ev := Event{
		Type: eventType,
		Data: raw,
	}

	b.mu.RLock()
	defer b.mu.RUnlock()
	for _, ch := range b.subs {
		select {
		case ch <- ev:
		default:
			// Drop oldest queued event when subscriber falls behind so publishers never stall.
			select {
			case <-ch:
			default:
			}
			select {
			case ch <- ev:
			default:
			}
		}
	}
}

// NodeConn represents an active WebSocket session for a single enrolled node.
type NodeConn struct {
	NodeID string
	conn   *websocket.Conn
	cancel context.CancelFunc

	writeMu sync.Mutex

	rpcMu      sync.Mutex
	pendingRPC map[string]chan protocol.RPCResponse
	closed     bool
}

// SendFrame serializes and writes a protocol frame to the node connection.
func (nc *NodeConn) SendFrame(ctx context.Context, frame protocol.Frame) error {
	if nc == nil || nc.conn == nil {
		return ErrNodeClosed
	}
	data, err := protocol.EncodeFrame(frame)
	if err != nil {
		return err
	}

	writeCtx, cancel := context.WithTimeout(ctx, defaultWriteTimeout)
	defer cancel()

	nc.writeMu.Lock()
	defer nc.writeMu.Unlock()
	return nc.conn.Write(writeCtx, websocket.MessageText, data)
}

// ResolveRPC delivers an RPC response to the caller waiting on frameID.
func (nc *NodeConn) ResolveRPC(frameID string, resp protocol.RPCResponse) bool {
	if nc == nil || frameID == "" {
		return false
	}
	nc.rpcMu.Lock()
	ch, ok := nc.pendingRPC[frameID]
	if ok {
		delete(nc.pendingRPC, frameID)
	}
	nc.rpcMu.Unlock()
	if !ok {
		return false
	}
	select {
	case ch <- resp:
	default:
	}
	return true
}

func (nc *NodeConn) registerRPC(frameID string) (chan protocol.RPCResponse, error) {
	nc.rpcMu.Lock()
	defer nc.rpcMu.Unlock()
	if nc.closed {
		return nil, ErrNodeClosed
	}
	ch := make(chan protocol.RPCResponse, 1)
	nc.pendingRPC[frameID] = ch
	return ch, nil
}

func (nc *NodeConn) removeRPC(frameID string) {
	nc.rpcMu.Lock()
	delete(nc.pendingRPC, frameID)
	nc.rpcMu.Unlock()
}

func (nc *NodeConn) closeConn(status websocket.StatusCode, reason string) {
	nc.rpcMu.Lock()
	if !nc.closed {
		nc.closed = true
		for id, ch := range nc.pendingRPC {
			select {
			case ch <- protocol.RPCResponse{OK: false, Error: ErrNodeClosed.Error()}:
			default:
			}
			delete(nc.pendingRPC, id)
		}
	}
	nc.rpcMu.Unlock()

	if nc.cancel != nil {
		nc.cancel()
	}
	if nc.conn != nil {
		_ = nc.conn.Close(status, reason)
	}
}

// NodeHub tracks online node WebSocket connections and dispatches signed commands and RPCs.
type NodeHub struct {
	mu    sync.RWMutex
	conns map[string]*NodeConn
}

// NewNodeHub creates an empty NodeHub.
func NewNodeHub() *NodeHub {
	return &NodeHub{
		conns: make(map[string]*NodeConn),
	}
}

// Register installs a node's active WebSocket connection, closing any previous connection for nodeID.
func (h *NodeHub) Register(nodeID string, conn *websocket.Conn, cancel context.CancelFunc) *NodeConn {
	nc := &NodeConn{
		NodeID:     nodeID,
		conn:       conn,
		cancel:     cancel,
		pendingRPC: make(map[string]chan protocol.RPCResponse),
	}

	h.mu.Lock()
	prev := h.conns[nodeID]
	h.conns[nodeID] = nc
	h.mu.Unlock()

	if prev != nil {
		prev.closeConn(websocket.StatusGoingAway, "replaced by newer connection")
	}
	return nc
}

// Unregister removes nc for nodeID if it is still the active connection.
func (h *NodeHub) Unregister(nodeID string, nc *NodeConn) {
	h.mu.Lock()
	cur, ok := h.conns[nodeID]
	if ok && cur == nc {
		delete(h.conns, nodeID)
	}
	h.mu.Unlock()

	if nc != nil {
		nc.closeConn(websocket.StatusNormalClosure, "")
	}
}

// IsOnline reports whether nodeID currently has an active WebSocket connection.
func (h *NodeHub) IsOnline(nodeID string) bool {
	if h == nil || nodeID == "" {
		return false
	}
	h.mu.RLock()
	_, ok := h.conns[nodeID]
	h.mu.RUnlock()
	return ok
}

func (h *NodeHub) get(nodeID string) *NodeConn {
	if h == nil || nodeID == "" {
		return nil
	}
	h.mu.RLock()
	nc := h.conns[nodeID]
	h.mu.RUnlock()
	return nc
}

// SendFrame transmits an arbitrary protocol frame to an online node.
func (h *NodeHub) SendFrame(ctx context.Context, nodeID string, frame protocol.Frame) error {
	nc := h.get(nodeID)
	if nc == nil {
		return ErrNodeOffline
	}
	return nc.SendFrame(ctx, frame)
}

// SendCommand transmits a signed command frame to an online node.
func (h *NodeHub) SendCommand(ctx context.Context, nodeID string, cmd protocol.SignedCommand) error {
	frame, err := protocol.NewFrame(protocol.FrameCommand, cmd.Payload.CommandID, cmd)
	if err != nil {
		return fmt.Errorf("build command frame: %w", err)
	}
	return h.SendFrame(ctx, nodeID, frame)
}

// CallNode issues a synchronous RPC request over the node's WebSocket and waits for the matching response.
func (h *NodeHub) CallNode(ctx context.Context, nodeID, method string, params any, timeout time.Duration) (protocol.RPCResponse, error) {
	nc := h.get(nodeID)
	if nc == nil {
		return protocol.RPCResponse{}, ErrNodeOffline
	}
	if timeout <= 0 {
		timeout = defaultRPCTimeout
	}

	var rawParams json.RawMessage
	if params != nil {
		b, err := json.Marshal(params)
		if err != nil {
			return protocol.RPCResponse{}, fmt.Errorf("marshal rpc params: %w", err)
		}
		rawParams = b
	}

	frameID := uuid.NewString()
	frame, err := protocol.NewFrame(protocol.FrameRPCRequest, frameID, protocol.RPCRequest{
		Method: method,
		Params: rawParams,
	})
	if err != nil {
		return protocol.RPCResponse{}, fmt.Errorf("build rpc frame: %w", err)
	}

	respCh, err := nc.registerRPC(frameID)
	if err != nil {
		return protocol.RPCResponse{}, err
	}
	defer nc.removeRPC(frameID)

	if err := nc.SendFrame(ctx, frame); err != nil {
		return protocol.RPCResponse{}, err
	}

	timer := time.NewTimer(timeout)
	defer timer.Stop()

	select {
	case resp := <-respCh:
		return resp, nil
	case <-timer.C:
		return protocol.RPCResponse{}, ErrRPCTimeout
	case <-ctx.Done():
		return protocol.RPCResponse{}, ctx.Err()
	}
}

// ResolveRPC delivers an incoming RPC response frame to a pending CallNode invocation.
func (h *NodeHub) ResolveRPC(nodeID, frameID string, resp protocol.RPCResponse) bool {
	nc := h.get(nodeID)
	if nc == nil {
		return false
	}
	return nc.ResolveRPC(frameID, resp)
}

// Disconnect forcibly closes an online node's connection.
func (h *NodeHub) Disconnect(nodeID, reason string) {
	h.mu.Lock()
	nc, ok := h.conns[nodeID]
	if ok {
		delete(h.conns, nodeID)
	}
	h.mu.Unlock()

	if nc != nil {
		nc.closeConn(websocket.StatusGoingAway, reason)
	}
}

// CloseAll closes all active node WebSocket connections during Hub shutdown.
func (h *NodeHub) CloseAll() {
	h.mu.Lock()
	all := make([]*NodeConn, 0, len(h.conns))
	for id, nc := range h.conns {
		all = append(all, nc)
		delete(h.conns, id)
	}
	h.mu.Unlock()

	for _, nc := range all {
		nc.closeConn(websocket.StatusGoingAway, "hub shutting down")
	}
}
