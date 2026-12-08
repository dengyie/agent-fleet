package realtime

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"sync"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	subscriberBufferSize = 256
	replayBufferSize     = 1024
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
	ID        uint64
	Type      string
	Data      json.RawMessage
	SessionID string
	NodeID    string
	JobID     string
}

// SubscribeFilter constrains which realtime events are replayed and delivered to a subscriber.
// Non-empty fields are combined with logical AND:
//   - len(Topics) > 0: matches ev.Type when Topics[ev.Type] is true
//   - SessionID != "": matches ev.SessionID == SessionID
//   - NodeID != "": matches ev.NodeID == NodeID
//   - JobID != "": matches ev.JobID == JobID
//
// When LastEventID > 0, SubscribeWithOptions replays buffered events with ID > LastEventID
// that satisfy the filter before delivering live events.
type SubscribeFilter struct {
	Topics      map[string]bool
	SessionID   string
	NodeID      string
	JobID       string
	LastEventID uint64
}

func (f SubscribeFilter) matches(ev Event) bool {
	if len(f.Topics) > 0 && !f.Topics[ev.Type] {
		return false
	}
	if f.SessionID != "" && ev.SessionID != f.SessionID {
		return false
	}
	if f.NodeID != "" && ev.NodeID != f.NodeID {
		return false
	}
	if f.JobID != "" && ev.JobID != f.JobID {
		return false
	}
	return true
}

func cloneSubscribeFilter(filter SubscribeFilter) SubscribeFilter {
	if len(filter.Topics) == 0 {
		filter.Topics = nil
		return filter
	}
	cloned := make(map[string]bool, len(filter.Topics))
	for k, v := range filter.Topics {
		cloned[k] = v
	}
	filter.Topics = cloned
	return filter
}

type brokerSubscriber struct {
	id     string
	ch     chan Event
	filter SubscribeFilter
}

// Broker fans out realtime Hub events to active SSE subscribers without blocking publishers,
// and retains a bounded replay buffer for Last-Event-ID resumption.
type Broker struct {
	mu        sync.Mutex
	nextID    uint64
	ring      []Event
	ringHead  int
	ringCount int
	subs      map[string]*brokerSubscriber
}

// NewBroker creates an empty SSE event broker.
func NewBroker() *Broker {
	return &Broker{
		ring: make([]Event, replayBufferSize),
		subs: make(map[string]*brokerSubscriber),
	}
}

func (b *Broker) ensureInitializedLocked() {
	if len(b.ring) == 0 {
		b.ring = make([]Event, replayBufferSize)
	}
	if b.subs == nil {
		b.subs = make(map[string]*brokerSubscriber)
	}
}

func (b *Broker) appendRingLocked(ev Event) {
	capRing := len(b.ring)
	if capRing == 0 {
		return
	}
	if b.ringCount < capRing {
		idx := (b.ringHead + b.ringCount) % capRing
		b.ring[idx] = ev
		b.ringCount++
		return
	}
	b.ring[b.ringHead] = ev
	b.ringHead = (b.ringHead + 1) % capRing
}

// Subscribe registers a new live SSE subscriber and returns its ID, receive channel, and cleanup function.
func (b *Broker) Subscribe() (string, <-chan Event, func()) {
	id, ch, _, unsub := b.SubscribeWithOptions(SubscribeFilter{})
	return id, ch, unsub
}

// SubscribeWithOptions atomically registers a filtered SSE subscriber and returns any buffered
// matching replay events newer than filter.LastEventID (when LastEventID > 0).
func (b *Broker) SubscribeWithOptions(filter SubscribeFilter) (string, <-chan Event, []Event, func()) {
	id := uuid.NewString()
	ch := make(chan Event, subscriberBufferSize)
	normalized := cloneSubscribeFilter(filter)

	b.mu.Lock()
	b.ensureInitializedLocked()

	var replay []Event
	if normalized.LastEventID > 0 && b.ringCount > 0 {
		capRing := len(b.ring)
		for i := 0; i < b.ringCount; i++ {
			ev := b.ring[(b.ringHead+i)%capRing]
			if ev.ID > normalized.LastEventID && normalized.matches(ev) {
				replay = append(replay, ev)
			}
		}
	}

	b.subs[id] = &brokerSubscriber{
		id:     id,
		ch:     ch,
		filter: normalized,
	}
	b.mu.Unlock()

	var once sync.Once
	unsub := func() {
		once.Do(func() {
			b.mu.Lock()
			if sub, ok := b.subs[id]; ok {
				delete(b.subs, id)
				close(sub.ch)
			}
			b.mu.Unlock()
		})
	}
	return id, ch, replay, unsub
}

type eventRoutingMeta struct {
	ID        string `json:"id"`
	SessionID string `json:"session_id"`
	NodeID    string `json:"node_id"`
	JobID     string `json:"job_id"`
	Event     *struct {
		SessionID string `json:"session_id"`
		NodeID    string `json:"node_id"`
		JobID     string `json:"job_id"`
	} `json:"event"`
	Session *struct {
		ID     string `json:"id"`
		NodeID string `json:"node_id"`
	} `json:"session"`
	Job *struct {
		ID        string `json:"id"`
		NodeID    string `json:"node_id"`
		SessionID string `json:"session_id"`
	} `json:"job"`
}

func extractEventRoutingMeta(eventType string, raw json.RawMessage) (sessionID, nodeID, jobID string) {
	if len(raw) == 0 {
		return "", "", ""
	}
	var meta eventRoutingMeta
	if err := json.Unmarshal(raw, &meta); err != nil {
		return "", "", ""
	}
	sessionID = meta.SessionID
	nodeID = meta.NodeID
	jobID = meta.JobID

	if meta.Event != nil {
		if sessionID == "" {
			sessionID = meta.Event.SessionID
		}
		if nodeID == "" {
			nodeID = meta.Event.NodeID
		}
		if jobID == "" {
			jobID = meta.Event.JobID
		}
	}

	switch eventType {
	case "session.updated":
		if sessionID == "" {
			if meta.Session != nil && meta.Session.ID != "" {
				sessionID = meta.Session.ID
			} else if meta.ID != "" {
				sessionID = meta.ID
			}
		}
		if nodeID == "" && meta.Session != nil {
			nodeID = meta.Session.NodeID
		}
	case "workflow.updated":
		if meta.Job != nil {
			if jobID == "" {
				jobID = meta.Job.ID
			}
			if nodeID == "" {
				nodeID = meta.Job.NodeID
			}
			if sessionID == "" {
				sessionID = meta.Job.SessionID
			}
		} else if jobID == "" && meta.ID != "" {
			jobID = meta.ID
		}
	case "node.updated":
		if nodeID == "" && meta.ID != "" {
			nodeID = meta.ID
		}
	}

	return sessionID, nodeID, jobID
}

// Publish broadcasts an event of eventType with JSON-marshaled payload to matching subscribers.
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

	sessionID, nodeID, jobID := extractEventRoutingMeta(eventType, raw)

	b.mu.Lock()
	defer b.mu.Unlock()
	b.ensureInitializedLocked()

	b.nextID++
	ev := Event{
		ID:        b.nextID,
		Type:      eventType,
		Data:      raw,
		SessionID: sessionID,
		NodeID:    nodeID,
		JobID:     jobID,
	}
	b.appendRingLocked(ev)

	for _, sub := range b.subs {
		if !sub.filter.matches(ev) {
			continue
		}
		select {
		case sub.ch <- ev:
		default:
			// Drop oldest queued event when subscriber falls behind so publishers never stall.
			select {
			case <-sub.ch:
			default:
			}
			select {
			case sub.ch <- ev:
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

// OnlineNodeIDs returns a sorted slice copy of all currently registered online node IDs.
func (h *NodeHub) OnlineNodeIDs() []string {
	if h == nil {
		return nil
	}
	h.mu.RLock()
	ids := make([]string, 0, len(h.conns))
	for id := range h.conns {
		ids = append(ids, id)
	}
	h.mu.RUnlock()
	sort.Strings(ids)
	return ids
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
