package daemon

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	randv2 "math/rand/v2"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/sandbox"
	"github.com/dengyie/agent-fleet/internal/node/terminal"
	"github.com/dengyie/agent-fleet/internal/node/updater"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	heartbeatInterval        = 30 * time.Second
	wsPingInterval           = 20 * time.Second
	wsPingTimeout            = 15 * time.Second
	initialBackoff           = 1 * time.Second
	maxBackoff               = 5 * time.Minute
	authErrorBackoff         = 60 * time.Second
	writeTimeout             = 20 * time.Second
	dialTimeout              = 15 * time.Second
	defaultHistLimit         = 50
	maxHistLimit             = 200
	maxPendingOutboundFrames = 256
	maxSessionsPerSyncFrame  = 25
)

type pendingOutboundFrame struct {
	frameType protocol.FrameType
	frameID   string
	payload   any
	onSent    func()
}

// HeartbeatPayload is the JSON body for POST /api/v1/node/heartbeat and FrameHeartbeat.
type HeartbeatPayload struct {
	NodeID    string                 `json:"node_id"`
	NodeName  string                 `json:"node_name"`
	Telemetry protocol.NodeTelemetry `json:"telemetry"`
}

// Daemon manages the outbound Hub WebSocket connection, heartbeats, and signed command dispatch.
type Daemon struct {
	cfg          *config.NodeConfig
	agentVersion string
	startedAt    time.Time

	privKey    ed25519.PrivateKey
	hubPubKey  ed25519.PublicKey
	transport  *Transport
	nonceCache *protocol.NonceCache
	agentMgr   *agents.Manager
	termMgr    *terminal.Manager
	agyLogin   *agents.AGYLoginManager
	syncer     *agents.Syncer
	logger     *slog.Logger

	syncMu     sync.Mutex
	activeConn *sessionConn
	activeCtx  context.Context

	cmdWG sync.WaitGroup

	pendingMu     sync.Mutex
	pendingFrames []pendingOutboundFrame
	flushing      bool

	wfMu            sync.Mutex
	workflowCancels map[string]context.CancelFunc

	selfRestartMu    sync.Mutex
	selfRestartDelay time.Duration
	selfRestartExit  func(int)

	cfgMu      sync.Mutex
	configPath string

	wsPingInterval     time.Duration
	wsPingTimeout      time.Duration
	healthyResetWindow time.Duration
}

// New constructs a Daemon from a validated NodeConfig.
func New(cfg *config.NodeConfig, agentVersion string) (*Daemon, error) {
	if cfg == nil {
		return nil, errors.New("nil node config")
	}
	cfgCopy := cfg.Clone()
	cfgCopy.ApplyDefaults()
	if err := cfgCopy.Validate(); err != nil {
		return nil, err
	}
	if cfgCopy.HubURL == "" {
		return nil, errors.New("hub_url is required")
	}
	if cfgCopy.NodeID == "" {
		return nil, errors.New("node_id is required")
	}
	if cfgCopy.PrivateKeyPath == "" {
		return nil, errors.New("private_key_path is required")
	}
	if cfgCopy.HubPublicKey == "" {
		return nil, errors.New("hub_public_key is required")
	}

	privKey, err := protocol.LoadPrivateKey(cfgCopy.PrivateKeyPath)
	if err != nil {
		return nil, fmt.Errorf("load node private key %s: %w", cfgCopy.PrivateKeyPath, err)
	}
	hubPubKey, err := protocol.DecodePublicKey(cfgCopy.HubPublicKey)
	if err != nil {
		return nil, fmt.Errorf("decode hub_public_key: %w", err)
	}

	initialPolicy := cfgCopy.GetAGYPolicy()
	agents.SetAGYMaxConcurrentActiveSlots(initialPolicy.MaxConcurrentActiveSlots)
	agents.SetAGYQuotaProbeJitterSeconds(initialPolicy.QuotaProbeJitterSeconds)

	agentMgr := agents.NewManager(cfgCopy)
	d := &Daemon{
		cfg:                cfgCopy,
		agentVersion:       agentVersion,
		startedAt:          time.Now().UTC(),
		privKey:            privKey,
		hubPubKey:          hubPubKey,
		transport:          NewTransport(cfgCopy.ProxyMode),
		nonceCache:         protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces),
		agentMgr:           agentMgr,
		agyLogin:           agents.NewAGYLoginManager(),
		logger:             slog.Default(),
		workflowCancels:    make(map[string]context.CancelFunc),
		selfRestartDelay:   1500 * time.Millisecond,
		wsPingInterval:     wsPingInterval,
		wsPingTimeout:      wsPingTimeout,
		healthyResetWindow: 60 * time.Second,
	}
	d.termMgr = terminal.NewManager(cfgCopy, agents.ValidateContainedWorkDir, d.emitTerminalOutput, d.emitTerminalExit)
	d.agyLogin.SetSlotEvictor(agentMgr.EvictAGYSlot)
	d.syncer = agents.NewSyncer(agentMgr, cfgCopy.NodeID, nil)
	d.syncer.SetEmitFunc(d.emitSessionSync)
	return d, nil
}

// SetConfigPath records the node.yaml path used to persist remote project updates.
func (d *Daemon) SetConfigPath(path string) {
	d.cfgMu.Lock()
	d.configPath = strings.TrimSpace(path)
	d.cfgMu.Unlock()
}

// SetSelfRestartHook overrides the post-upgrade exit delay and exit function (for deterministic tests).
func (d *Daemon) SetSelfRestartHook(delay time.Duration, exitFn func(int)) {
	d.selfRestartMu.Lock()
	defer d.selfRestartMu.Unlock()
	d.selfRestartDelay = delay
	d.selfRestartExit = exitFn
}

// Close releases persistent agent runtimes owned by the daemon. Run calls this
// on its normal shutdown path; callers that construct a daemon for a bounded
// operation can use it as an idempotent cleanup guard as well.
func (d *Daemon) Close() {
	if d == nil {
		return
	}
	if d.termMgr != nil {
		d.termMgr.CloseAll()
	}
	if d.agentMgr != nil {
		d.agentMgr.Close()
	}
}

func (d *Daemon) wsKeepaliveIntervals() (time.Duration, time.Duration) {
	interval := d.wsPingInterval
	if interval <= 0 {
		interval = wsPingInterval
	}
	timeout := d.wsPingTimeout
	if timeout <= 0 {
		timeout = wsPingTimeout
	}
	return interval, timeout
}

// Transport returns the daemon's proxy-aware transport.
func (d *Daemon) Transport() *Transport {
	return d.transport
}

// Run maintains a persistent outbound WebSocket connection to the Hub until ctx is canceled.
func (d *Daemon) Run(ctx context.Context) error {
	defer func() {
		d.cmdWG.Wait()
		d.Close()
	}()
	backoff := initialBackoff

	for {
		if ctx.Err() != nil {
			return nil
		}

		connectedAt := time.Now()
		err := d.runSession(ctx)
		if ctx.Err() != nil {
			return nil
		}

		// Reset backoff if the session stayed healthy for a meaningful window.
		resetWindow := d.healthyResetWindow
		if resetWindow <= 0 {
			resetWindow = 60 * time.Second
		}
		if time.Since(connectedAt) >= resetWindow {
			backoff = initialBackoff
		}
		if d.transport != nil && d.transport.Mode() == config.ProxyModeAuto && d.transport.EffectiveMode() == config.ProxyModeSystem && err != nil && time.Since(connectedAt) < 10*time.Minute {
			d.transport.ResetPreferred()
		}
		backoff = applyWSDialBackoffPolicy(backoff, err)

		wait := jitteredBackoff(backoff)
		if err != nil {
			d.logger.Warn("hub websocket disconnected; reconnecting", "err", err, "retry_in", wait.String())
		} else {
			d.logger.Info("hub websocket closed; reconnecting", "retry_in", wait.String())
		}

		timer := time.NewTimer(wait)
		select {
		case <-ctx.Done():
			timer.Stop()
			return nil
		case <-timer.C:
		}

		backoff *= 2
		if backoff > maxBackoff {
			backoff = maxBackoff
		}
	}
}

// RunOnceHeartbeat collects telemetry and posts a signed heartbeat to POST /api/v1/node/heartbeat.
func (d *Daemon) RunOnceHeartbeat(ctx context.Context) error {
	headers, err := d.signedHandshakeHeaders()
	if err != nil {
		return err
	}
	payload := d.buildHeartbeatPayload(ctx)
	endpoint := d.cfg.HubURL + "/api/v1/node/heartbeat"
	_, err = d.transport.DoJSON(ctx, http.MethodPost, endpoint, payload, nil, headers)
	return err
}

func (d *Daemon) runSession(ctx context.Context) error {
	wsURL, err := buildWSURL(d.cfg.HubURL, "/api/v1/node/ws")
	if err != nil {
		return err
	}
	headers, err := d.signedHandshakeHeaders()
	if err != nil {
		return err
	}

	dialCtx, cancelDial := context.WithTimeout(ctx, dialTimeout)
	conn, resp, err := d.transport.DialWS(dialCtx, wsURL, headers)
	cancelDial()
	if err != nil {
		if resp != nil && (resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusForbidden || resp.StatusCode == http.StatusNotFound) {
			return &wsDialHTTPStatusError{
				statusCode: resp.StatusCode,
				err:        fmt.Errorf("dial ws %s: %w", wsURL, err),
			}
		}
		return fmt.Errorf("dial ws %s: %w", wsURL, err)
	}
	defer conn.CloseNow()

	// Allow moderately sized command/history frames without hitting default 32KB limit.
	conn.SetReadLimit(4 << 20)

	sc := &sessionConn{conn: conn}

	hello := protocol.HelloPayload{
		NodeID:    d.cfg.NodeID,
		NodeName:  d.cfg.NodeName,
		Telemetry: CollectTelemetry(ctx, d.cfg, d.agentVersion, d.startedAt),
		ProtocolCapabilities: map[string]protocol.CapabilityEvidence{
			protocol.CapabilitySessionAccountSlotPresence: {Status: protocol.CapSupported, Source: "protocol_contract"},
		},
	}
	if d.termMgr != nil {
		hello.ActiveTerminals = d.termMgr.ListRunning()
	}
	if err := sc.sendFrame(ctx, protocol.FrameHello, uuid.NewString(), hello); err != nil {
		return fmt.Errorf("send hello: %w", err)
	}

	d.logger.Info("connected to hub", "hub_url", d.cfg.HubURL, "node_id", d.cfg.NodeID, "proxy_mode", d.transport.EffectiveMode())

	sessCtx, cancelSess := context.WithCancel(ctx)
	defer cancelSess()

	d.setActiveSession(sessCtx, sc)
	defer d.setActiveSession(nil, nil)

	if err := d.flushPendingFrames(sessCtx, sc); err != nil {
		return fmt.Errorf("flush pending frames: %w", err)
	}

	var wg sync.WaitGroup
	errCh := make(chan error, 1)

	// Periodic local session discovery & AGY slot sync loop.
	wg.Add(1)
	go func() {
		defer wg.Done()
		_ = d.syncer.Run(sessCtx)
	}()

	// Periodic heartbeat loop.
	wg.Add(1)
	go func() {
		defer wg.Done()
		ticker := time.NewTicker(heartbeatInterval)
		defer ticker.Stop()
		for {
			select {
			case <-sessCtx.Done():
				return
			case <-ticker.C:
				if err := d.sendHeartbeat(sessCtx, sc); err != nil {
					select {
					case errCh <- fmt.Errorf("send heartbeat: %w", err):
					default:
					}
					cancelSess()
					return
				}
			}
		}
	}()

	// Periodic RFC 6455 WebSocket protocol-level ping keepalive.
	pingInterval, pingTimeout := d.wsKeepaliveIntervals()
	wg.Add(1)
	go func() {
		defer wg.Done()
		ticker := time.NewTicker(pingInterval)
		defer ticker.Stop()
		for {
			select {
			case <-sessCtx.Done():
				return
			case <-ticker.C:
				pingCtx, cancelPing := context.WithTimeout(sessCtx, pingTimeout)
				err := conn.Ping(pingCtx)
				cancelPing()
				if err != nil {
					if sessCtx.Err() != nil {
						return
					}
					select {
					case errCh <- fmt.Errorf("websocket ping: %w", err):
					default:
					}
					cancelSess()
					return
				}
			}
		}
	}()

	// Inbound read loop.
	wg.Add(1)
	go func() {
		defer wg.Done()
		for {
			_, data, err := conn.Read(sessCtx)
			if err != nil {
				select {
				case errCh <- err:
				default:
				}
				cancelSess()
				return
			}
			frame, err := protocol.DecodeFrame(data)
			if err != nil {
				d.logger.Warn("ignoring malformed frame", "err", err)
				continue
			}
			d.handleFrame(ctx, sessCtx, sc, &wg, frame)
		}
	}()

	var sessionErr error
	select {
	case <-ctx.Done():
		_ = conn.Close(websocket.StatusNormalClosure, "daemon shutting down")
	case sessionErr = <-errCh:
	}

	cancelSess()
	wg.Wait()
	return sessionErr
}

func (d *Daemon) handleFrame(runCtx, sessCtx context.Context, sc *sessionConn, wg *sync.WaitGroup, frame protocol.Frame) {
	switch frame.Type {
	case protocol.FramePing:
		if err := sc.sendFrame(sessCtx, protocol.FramePong, frame.ID, nil); err != nil {
			d.logger.Warn("failed to send pong", "err", err)
		}
	case protocol.FramePong:
		// Keepalive acknowledged.
	case protocol.FrameCommand:
		signedCmd, err := protocol.DecodePayload[protocol.SignedCommand](frame)
		if err != nil {
			d.logger.Warn("failed to decode command frame", "err", err)
			return
		}
		d.cmdWG.Add(1)
		go func() {
			defer d.cmdWG.Done()
			d.handleCommand(runCtx, sessCtx, sc, frame.ID, signedCmd)
		}()
	case protocol.FrameRPCRequest:
		rpcReq, err := protocol.DecodePayload[protocol.RPCRequest](frame)
		if err != nil {
			d.logger.Warn("failed to decode rpc request", "err", err)
			_ = sc.sendFrame(sessCtx, protocol.FrameRPCResponse, frame.ID, protocol.RPCResponse{
				OK:    false,
				Error: err.Error(),
			})
			return
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			d.handleRPC(sessCtx, sc, frame.ID, rpcReq)
		}()
	default:
		d.logger.Debug("unhandled frame type", "type", frame.Type)
	}
}

func (d *Daemon) handleCommand(runCtx, ackCtx context.Context, sc *sessionConn, frameID string, signedCmd protocol.SignedCommand) {
	cmdID := signedCmd.Payload.CommandID
	if err := d.verifySignedCommand(signedCmd); err != nil {
		d.logger.Warn("rejected command", "command_id", cmdID, "action", signedCmd.Payload.Action, "err", err)
		if sc != nil && ackCtx != nil {
			_ = sc.sendFrame(ackCtx, protocol.FrameCommandAck, frameID, protocol.CommandAck{
				CommandID: cmdID,
				Status:    "rejected",
				Reason:    err.Error(),
				At:        time.Now().UTC(),
			})
		}
		_, _ = d.sendActiveOrQueue(protocol.FrameCommandResult, frameID, protocol.CommandResult{
			CommandID:  cmdID,
			SessionID:  signedCmd.Payload.SessionID,
			Status:     "rejected",
			ErrorCode:  "verification_failed",
			Message:    protocol.RedactText(err.Error()),
			FinishedAt: time.Now().UTC(),
		}, true)
		return
	}

	if sc != nil && ackCtx != nil {
		if err := sc.sendFrame(ackCtx, protocol.FrameCommandAck, frameID, protocol.CommandAck{
			CommandID: cmdID,
			Status:    "accepted",
			At:        time.Now().UTC(),
		}); err != nil {
			d.logger.Warn("failed to send command ack; continuing command execution", "command_id", cmdID, "err", err)
		}
	}

	result := d.dispatchCommand(runCtx, signedCmd.Payload)
	result.CommandID = cmdID
	if result.SessionID == "" {
		result.SessionID = signedCmd.Payload.SessionID
	}
	result.FinishedAt = time.Now().UTC()
	result.Output = protocol.RedactJSON(result.Output)
	result.Message = protocol.RedactText(result.Message)

	var onSent func()
	if signedCmd.Payload.Action == "node.upgrade" && result.Status == "succeeded" {
		var upOut struct {
			Updated bool `json:"updated"`
		}
		if json.Unmarshal(result.Output, &upOut) == nil && upOut.Updated {
			onSent = d.scheduleSelfRestart
		}
	}

	if _, err := d.sendActiveOrQueueWithHook(protocol.FrameCommandResult, frameID, result, true, onSent); err != nil {
		d.logger.Warn("failed to send command result", "command_id", cmdID, "err", err)
	}
}

func isRunningUnderGoTest() bool {
	if flag.Lookup("test.v") != nil {
		return true
	}
	exe := strings.ToLower(filepath.Base(os.Args[0]))
	return strings.HasSuffix(exe, ".test") || strings.HasSuffix(exe, ".test.exe")
}

func (d *Daemon) scheduleSelfRestart() {
	if d.cfg.DisableSelfRestart {
		return
	}
	d.selfRestartMu.Lock()
	delay := d.selfRestartDelay
	exitFn := d.selfRestartExit
	d.selfRestartMu.Unlock()

	if exitFn == nil {
		if isRunningUnderGoTest() {
			return
		}
		exitFn = os.Exit
	}
	if delay <= 0 {
		delay = 1500 * time.Millisecond
	}
	go func() {
		timer := time.NewTimer(delay)
		defer timer.Stop()
		<-timer.C
		exitFn(updater.SelfRestartExitCode())
	}()
}

func (d *Daemon) verifySignedCommand(signedCmd protocol.SignedCommand) error {
	if err := protocol.VerifyCommand(d.hubPubKey, signedCmd, time.Now().UTC(), d.nonceCache); err != nil {
		return err
	}
	if signedCmd.Payload.NodeID != d.cfg.NodeID {
		return fmt.Errorf("command node_id %q does not match local node_id %q", signedCmd.Payload.NodeID, d.cfg.NodeID)
	}
	return nil
}

func (d *Daemon) setActiveSession(ctx context.Context, sc *sessionConn) {
	d.syncMu.Lock()
	d.activeCtx = ctx
	d.activeConn = sc
	d.syncMu.Unlock()
}

func (d *Daemon) emitSessionSync(payload protocol.SessionSyncPayload) error {
	if d == nil {
		return errors.New("daemon is nil")
	}
	if payload.NodeID == "" && d.cfg != nil {
		payload.NodeID = d.cfg.NodeID
	}
	sendChunk := func(chunk protocol.SessionSyncPayload) error {
		sentNow, err := d.sendActiveOrQueue(protocol.FrameSessionSync, uuid.NewString(), chunk, false)
		if err != nil {
			if !errors.Is(err, context.Canceled) && d.logger != nil {
				d.logger.Warn("failed to send session_sync", "err", err)
			}
			return err
		}
		if !sentNow {
			return errors.New("session_sync skipped: no active hub connection")
		}
		return nil
	}
	if len(payload.Sessions) <= maxSessionsPerSyncFrame {
		return sendChunk(payload)
	}
	total := len(payload.Sessions)
	for start := 0; start < total; start += maxSessionsPerSyncFrame {
		d.syncMu.Lock()
		ctx := d.activeCtx
		sc := d.activeConn
		d.syncMu.Unlock()
		if sc == nil || ctx == nil || ctx.Err() != nil {
			if ctx != nil && ctx.Err() != nil {
				return ctx.Err()
			}
			return errors.New("session_sync aborted: no active hub connection")
		}

		end := start + maxSessionsPerSyncFrame
		if end > total {
			end = total
		}
		chunk := protocol.SessionSyncPayload{
			NodeID:   payload.NodeID,
			Sessions: payload.Sessions[start:end],
		}
		if end == total {
			chunk.AGYSlots = payload.AGYSlots
		}
		if err := sendChunk(chunk); err != nil {
			return err
		}
	}
	return nil
}

func (d *Daemon) emitTerminalOutput(payload protocol.TerminalOutputPayload) {
	d.emitActiveFrame(protocol.FrameTerminalOutput, payload, "terminal.output")
}

func (d *Daemon) emitTerminalExit(payload protocol.TerminalExitPayload) {
	d.emitActiveFrame(protocol.FrameTerminalExit, payload, "terminal.exit")
}

func (d *Daemon) emitActiveFrame(frameType protocol.FrameType, payload any, label string) {
	if _, err := d.sendActiveOrQueue(frameType, uuid.NewString(), payload, false); err != nil && !errors.Is(err, context.Canceled) {
		d.logger.Warn("failed to send "+label, "err", err)
	}
}

func (d *Daemon) sendActiveOrQueue(frameType protocol.FrameType, frameID string, payload any, durable bool) (sentNow bool, err error) {
	return d.sendActiveOrQueueWithHook(frameType, frameID, payload, durable, nil)
}

func (d *Daemon) sendActiveOrQueueWithHook(frameType protocol.FrameType, frameID string, payload any, durable bool, onSent func()) (sentNow bool, err error) {
	if durable {
		d.pendingMu.Lock()
		if d.flushing || len(d.pendingFrames) > 0 {
			d.enqueuePendingFrameLocked(pendingOutboundFrame{
				frameType: frameType,
				frameID:   frameID,
				payload:   payload,
				onSent:    onSent,
			})
			shouldTrigger := !d.flushing && len(d.pendingFrames) > 0
			d.pendingMu.Unlock()
			if shouldTrigger {
				d.syncMu.Lock()
				curCtx, curConn := d.activeCtx, d.activeConn
				d.syncMu.Unlock()
				if curConn != nil && curCtx != nil && curCtx.Err() == nil {
					d.triggerPendingFlush(curCtx, curConn)
				}
			}
			return false, nil
		}
		d.pendingMu.Unlock()
	}

	d.syncMu.Lock()
	ctx := d.activeCtx
	sc := d.activeConn
	d.syncMu.Unlock()

	failedConn := sc
	var sendErr error
	if sc != nil && ctx != nil && ctx.Err() == nil {
		sendErr = sc.sendFrame(ctx, frameType, frameID, payload)
		if sendErr == nil {
			if onSent != nil {
				onSent()
			}
			return true, nil
		}
	}

	if !durable {
		return false, sendErr
	}

	d.pendingMu.Lock()
	d.enqueuePendingFrameLocked(pendingOutboundFrame{
		frameType: frameType,
		frameID:   frameID,
		payload:   payload,
		onSent:    onSent,
	})
	shouldTrigger := !d.flushing
	d.pendingMu.Unlock()

	if shouldTrigger {
		d.syncMu.Lock()
		curCtx, curConn := d.activeCtx, d.activeConn
		d.syncMu.Unlock()
		if curConn != nil && curConn != failedConn && curCtx != nil && curCtx.Err() == nil {
			d.triggerPendingFlush(curCtx, curConn)
		}
	}
	return false, nil
}

func (d *Daemon) triggerPendingFlush(sessCtx context.Context, sc *sessionConn) {
	if sc == nil || sessCtx == nil || sessCtx.Err() != nil {
		return
	}
	d.pendingMu.Lock()
	if d.flushing || len(d.pendingFrames) == 0 {
		d.pendingMu.Unlock()
		return
	}
	d.pendingMu.Unlock()
	go func() {
		_ = d.flushPendingFrames(sessCtx, sc)
	}()
}

func (d *Daemon) enqueuePendingFrameLocked(frame pendingOutboundFrame) {
	if len(d.pendingFrames) >= maxPendingOutboundFrames {
		d.pendingFrames = dropOnePendingFrame(d.pendingFrames)
	}
	d.pendingFrames = append(d.pendingFrames, frame)
}

func dropOnePendingFrame(frames []pendingOutboundFrame) []pendingOutboundFrame {
	if len(frames) == 0 {
		return frames
	}
	dropIdx := -1
	for i, existing := range frames {
		if existing.frameType != protocol.FrameCommandResult {
			dropIdx = i
			break
		}
	}
	if dropIdx < 0 {
		dropIdx = 0
	}
	return append(frames[:dropIdx], frames[dropIdx+1:]...)
}

func (d *Daemon) flushPendingFrames(sessCtx context.Context, sc *sessionConn) error {
	if sc == nil || sessCtx == nil {
		return nil
	}
	d.pendingMu.Lock()
	if d.flushing {
		d.pendingMu.Unlock()
		return nil
	}
	d.flushing = true
	d.pendingMu.Unlock()

	defer func() {
		d.pendingMu.Lock()
		d.flushing = false
		d.pendingMu.Unlock()
	}()

	for {
		d.pendingMu.Lock()
		if len(d.pendingFrames) == 0 {
			d.flushing = false
			d.pendingMu.Unlock()
			return nil
		}
		batch := d.pendingFrames
		d.pendingFrames = nil
		d.pendingMu.Unlock()

		for i, f := range batch {
			if err := sc.sendFrame(sessCtx, f.frameType, f.frameID, f.payload); err != nil {
				d.pendingMu.Lock()
				remaining := make([]pendingOutboundFrame, 0, len(batch)-i+len(d.pendingFrames))
				remaining = append(remaining, batch[i:]...)
				remaining = append(remaining, d.pendingFrames...)
				for len(remaining) > maxPendingOutboundFrames {
					remaining = dropOnePendingFrame(remaining)
				}
				d.pendingFrames = remaining
				d.flushing = false
				d.pendingMu.Unlock()
				return err
			}
			if f.onSent != nil {
				f.onSent()
			}
		}
	}
}

func (d *Daemon) dispatchCommand(ctx context.Context, cmd protocol.CommandPayload) protocol.CommandResult {
	switch cmd.Action {
	case "ping":
		out, _ := json.Marshal(map[string]any{
			"pong":    true,
			"node_id": d.cfg.NodeID,
			"ts":      time.Now().UTC(),
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "echo":
		out := cmd.Args
		if len(out) == 0 {
			out = json.RawMessage(`{}`)
		}
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "session.start":
		var args protocol.SessionStartArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.start args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		return d.runAgentTurn(ctx, cmd.CommandID, agents.RunOptions{
			SessionID:                  args.SessionID,
			NativeID:                   args.NativeID,
			Engine:                     args.Engine,
			Project:                    args.Project,
			WorkDir:                    args.WorkDir,
			Prompt:                     args.Prompt,
			UseWorktree:                args.UseWorktree,
			AccountSlot:                args.AccountSlot,
			AccountSlotExplicit:        args.AccountSlotExplicit,
			RotationGroup:              args.RotationGroup,
			Model:                      args.Model,
			Effort:                     args.Effort,
			Mode:                       args.Mode,
			StartSeq:                   args.StartSeq,
			CommandID:                  cmd.CommandID,
			EnableBidirectionalControl: args.EnableBidirectionalControl,
		})
	case "session.send":
		var args protocol.SessionSendArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.send args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		prompt := args.Text
		if strings.TrimSpace(prompt) == "" {
			prompt = args.Prompt
		}
		return d.runAgentTurn(ctx, cmd.CommandID, agents.RunOptions{
			SessionID:                  args.SessionID,
			NativeID:                   args.NativeID,
			Engine:                     args.Engine,
			Project:                    args.Project,
			WorkDir:                    args.WorkDir,
			Prompt:                     prompt,
			AccountSlot:                args.AccountSlot,
			AccountSlotExplicit:        args.AccountSlotExplicit,
			RotationGroup:              args.RotationGroup,
			Model:                      args.Model,
			Effort:                     args.Effort,
			Mode:                       args.Mode,
			StartSeq:                   args.StartSeq,
			CommandID:                  cmd.CommandID,
			EnableBidirectionalControl: args.EnableBidirectionalControl,
		})
	case "session.stop":
		var args protocol.SessionStopArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.stop args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		stopped := d.agentMgr.StopSession(args.SessionID)
		out, _ := json.Marshal(map[string]any{"stopped": stopped})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "session.approve":
		var args protocol.ApprovalDecisionArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.approve args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		if err := d.agentMgr.ApproveSession(ctx, args); err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "approval_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(map[string]any{"ok": true})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "session.answer":
		var args protocol.QuestionAnswerArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.answer args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		if err := d.agentMgr.AnswerQuestion(ctx, args); err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "question_answer_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(map[string]any{"ok": true})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "session.steer":
		var args protocol.SessionSteerArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.steer args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		if args.CommandID == "" {
			args.CommandID = cmd.CommandID
		}
		steerRes, err := d.agentMgr.SteerSession(ctx, args)
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "steer_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(steerRes)
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "session.read_history":
		resp, err := d.readHistory(ctx, cmd.Args)
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "invalid_args",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(resp)
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "node.update_projects":
		return d.handleUpdateProjects(ctx, cmd.Args)
	case "node.upgrade":
		var args struct {
			Target      string `json:"target"`
			ManifestURL string `json:"manifest_url"`
		}
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid node.upgrade args", err)
			}
		}
		target := strings.TrimSpace(args.Target)
		if target == "" {
			target = updater.DefaultTarget()
		}
		exePath, err := os.Executable()
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "upgrade_failed",
				Message:   fmt.Sprintf("resolve executable: %v", err),
			}
		}
		updated, manifest, err := updater.ApplyTarget(
			ctx,
			d.transport.DownloadHTTPClient(5*time.Minute),
			d.cfg.HubURL,
			d.hubPubKey,
			target,
			d.agentVersion,
			exePath,
		)
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "upgrade_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(map[string]any{
			"updated": updated,
			"version": manifest.Version,
			"target":  manifest.Target,
			"sha256":  manifest.SHA256,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "workflow.run_step":
		return d.runWorkflowStep(ctx, cmd)
	case "workflow.cancel_step":
		var args protocol.WorkflowCancelStepArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid workflow.cancel_step args", err)
			}
		}
		targetCmdID := strings.TrimSpace(args.CommandID)
		if targetCmdID == "" {
			return invalidArgsResult("invalid workflow.cancel_step args", errors.New("command_id is required"))
		}
		d.wfMu.Lock()
		cancelFn, ok := d.workflowCancels[targetCmdID]
		d.wfMu.Unlock()
		cancelled := false
		if ok && cancelFn != nil {
			cancelFn()
			cancelled = true
		}
		out, _ := json.Marshal(map[string]any{
			"cancelled":  cancelled,
			"command_id": targetCmdID,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "service.inspect":
		var args ServiceActionArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid service.inspect args", err)
			}
		}
		out, err := InspectService(ctx, args)
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "service_inspect_failed",
				Message:   err.Error(),
			}
		}
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "service.restart":
		var args ServiceActionArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid service.restart args", err)
			}
		}
		out, err := RestartService(ctx, args)
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "service_restart_failed",
				Message:   err.Error(),
			}
		}
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.refresh_quota":
		var args protocol.AGYRefreshQuotaArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.refresh_quota args", err)
			}
		}
		var (
			slots []protocol.AGYSlotSummary
			err   error
		)
		if args.SlotExplicit || args.Slot != 0 {
			slots, err = agents.RefreshAGYQuotaSlot(ctx, args.Slot)
		} else {
			slots, err = agents.RefreshAGYQuotaAuto(ctx, agents.GetAGYQuotaProbeJitterSeconds())
		}
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_quota_failed",
				Message:   err.Error(),
			}
		}
		d.publishAGYSlotSync(ctx, slots)
		out, _ := json.Marshal(map[string]any{"agy_slots": slots})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.set_group":
		var args protocol.AGYSetGroupArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.set_group args", err)
			}
		}
		var setErr error
		if strings.TrimSpace(args.Group) == "" {
			setErr = agents.ClearSlotRotationGroup(args.Slot)
		} else {
			setErr = agents.SetSlotRotationGroup(args.Slot, args.Group)
		}
		if setErr != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "invalid_args",
				Message:   setErr.Error(),
			}
		}
		slots := agents.ListAGYSlots()
		d.publishAGYSlotSync(ctx, slots)
		out, _ := json.Marshal(map[string]any{"agy_slots": slots})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.login.start":
		var args protocol.AGYLoginStartArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.login.start args", err)
			}
		}
		if d.agyLogin == nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_login_failed",
				Message:   "AGY login manager not initialized",
			}
		}
		err := d.agyLogin.Start(ctx, args.Slot, args.SessionToken, func(ev protocol.AGYLoginEventPayload) {
			if ev.NodeID == "" {
				ev.NodeID = d.cfg.NodeID
			}
			ev.Email = protocol.RedactText(ev.Email)
			ev.Message = protocol.RedactText(ev.Message)
			for i := range ev.AGYSlots {
				ev.AGYSlots[i].AccountHint = protocol.RedactText(ev.AGYSlots[i].AccountHint)
			}
			if _, sendErr := d.sendActiveOrQueue(protocol.FrameAGYLoginEvent, uuid.NewString(), ev, true); sendErr != nil && ctx.Err() == nil {
				d.logger.Warn("failed to send agy.login.event", "slot", ev.Slot, "event", ev.Event, "err", sendErr)
			}
			if ev.Event == "completed" && len(ev.AGYSlots) > 0 {
				d.publishAGYSlotSync(ctx, ev.AGYSlots)
			}
		})
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_login_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(map[string]any{
			"started":       true,
			"slot":          args.Slot,
			"session_token": args.SessionToken,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.login.respond":
		var args protocol.AGYLoginRespondArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.login.respond args", err)
			}
		}
		if d.agyLogin == nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_login_failed",
				Message:   "AGY login manager not initialized",
			}
		}
		if err := d.agyLogin.Respond(args.SessionToken, args.Response); err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_login_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(map[string]any{
			"submitted":     true,
			"slot":          args.Slot,
			"session_token": args.SessionToken,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.login.cancel":
		var args protocol.AGYLoginCancelArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.login.cancel args", err)
			}
		}
		cancelled := false
		if d.agyLogin != nil {
			cancelled = d.agyLogin.Cancel(args.SessionToken)
		}
		out, _ := json.Marshal(map[string]any{
			"cancelled":     cancelled,
			"session_token": args.SessionToken,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.logout":
		var args protocol.AGYLogoutArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.logout args", err)
			}
		}
		if d.agyLogin == nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_logout_failed",
				Message:   "AGY login manager not initialized",
			}
		}
		if err := d.agyLogin.Logout(ctx, args.Slot); err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_logout_failed",
				Message:   err.Error(),
			}
		}
		slots := agents.ListAGYSlots()
		d.publishAGYSlotSync(ctx, slots)
		out, _ := json.Marshal(map[string]any{
			"logged_out": true,
			"slot":       args.Slot,
			"agy_slots":  slots,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.set_slot_config":
		var args protocol.AGYSetSlotConfigArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.set_slot_config args", err)
			}
		}
		if err := agents.ApplyAGYSlotConfig(args); err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "invalid_args",
				Message:   protocol.RedactText(err.Error()),
			}
		}
		if d.agentMgr != nil {
			d.agentMgr.EvictAGYSlot(args.Slot)
		}
		slots := agents.ListAGYSlots()
		d.publishAGYSlotSync(ctx, slots)
		var slotSummary *protocol.AGYSlotSummary
		for i := range slots {
			if slots[i].Slot == args.Slot {
				s := slots[i]
				s.AccountHint = protocol.RedactText(s.AccountHint)
				slotSummary = &s
				break
			}
		}
		out, _ := json.Marshal(map[string]any{
			"slot":      args.Slot,
			"slot_info": slotSummary,
			"agy_slots": slots,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.set_policy":
		return d.handleAGYSetPolicy(ctx, cmd.Args)
	default:
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: "unsupported_action",
			Message:   fmt.Sprintf("unsupported action %q", cmd.Action),
		}
	}
}

func (d *Daemon) runAgentTurn(ctx context.Context, commandID string, opts agents.RunOptions) protocol.CommandResult {
	if opts.OnApprovalRequest == nil {
		opts.OnApprovalRequest = func(req protocol.ApprovalRequestPayload) {
			if req.NodeID == "" {
				req.NodeID = d.cfg.NodeID
			}
			if req.SessionID == "" {
				req.SessionID = opts.SessionID
			}
			if _, err := d.sendActiveOrQueue(protocol.FrameApprovalRequest, uuid.NewString(), req, true); err != nil && ctx.Err() == nil {
				d.logger.Warn("failed to send approval_request", "session_id", req.SessionID, "request_id", req.RequestID, "err", err)
			}
		}
	}
	if opts.OnQuestionRequest == nil {
		opts.OnQuestionRequest = func(req protocol.QuestionRequestPayload) {
			if req.NodeID == "" {
				req.NodeID = d.cfg.NodeID
			}
			if req.SessionID == "" {
				req.SessionID = opts.SessionID
			}
			if req.CommandID == "" {
				req.CommandID = commandID
			}
			if _, err := d.sendActiveOrQueue(protocol.FrameQuestionRequest, uuid.NewString(), req, true); err != nil && ctx.Err() == nil {
				d.logger.Warn("failed to send question_request", "session_id", req.SessionID, "request_id", req.RequestID, "err", err)
			}
		}
	}
	emit := func(ev protocol.TranscriptEvent) {
		if _, err := d.sendActiveOrQueue(protocol.FrameStreamEvent, uuid.NewString(), ev, false); err != nil && ctx.Err() == nil && !errors.Is(err, context.Canceled) {
			d.logger.Warn("failed to send stream_event", "session_id", opts.SessionID, "err", err)
		}
	}
	onTurn := func(turn protocol.TurnDiffPayload) {
		if turn.CommandID == "" {
			turn.CommandID = commandID
		}
		if _, err := d.sendActiveOrQueue(protocol.FrameTurnResult, uuid.NewString(), turn, true); err != nil && ctx.Err() == nil {
			d.logger.Warn("failed to send turn_result", "session_id", opts.SessionID, "err", err)
		}
	}

	res, err := d.agentMgr.RunTurn(ctx, opts, emit, onTurn)
	if opts.Engine == protocol.EngineAGY && d.syncer != nil {
		slot := res.AccountSlot
		if slot == 0 && opts.AccountSlot > 0 {
			slot = opts.AccountSlot
		}
		d.syncer.TriggerPostTurnAGYQuotaRefresh(slot)
	}
	out, _ := json.Marshal(map[string]any{
		"native_id":    res.NativeID,
		"work_dir":     res.WorkDir,
		"summary":      res.Summary,
		"account_slot": res.AccountSlot,
	})

	if err != nil {
		if errors.Is(err, context.Canceled) {
			return protocol.CommandResult{
				Status:    "cancelled",
				ErrorCode: "cancelled",
				Message:   err.Error(),
				Output:    out,
			}
		}
		errCode := "agent_failed"
		if errors.Is(err, config.ErrProjectNotAllowed) {
			errCode = "project_not_allowed"
		} else if errors.Is(err, agents.ErrApprovalDenied) {
			errCode = "approval_denied"
		} else if errors.Is(err, agents.ErrApprovalTimedOut) {
			errCode = "approval_timed_out"
		} else if errors.Is(err, agents.ErrQuestionDismissed) {
			errCode = "question_dismissed"
		} else if errors.Is(err, agents.ErrQuestionTimedOut) {
			errCode = "question_timed_out"
		}
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: errCode,
			Message:   err.Error(),
			Output:    out,
		}
	}

	return protocol.CommandResult{
		Status: "succeeded",
		Output: out,
	}
}

type workflowRunStepArgs struct {
	JobID     string   `json:"job_id"`
	StepID    string   `json:"step_id"`
	StepKey   string   `json:"step_key"`
	SessionID string   `json:"session_id,omitempty"`
	Engine    string   `json:"engine,omitempty"`
	Project   string   `json:"project,omitempty"`
	WorkDir   string   `json:"work_dir,omitempty"`
	Prompt    string   `json:"prompt,omitempty"`
	Command   string   `json:"command,omitempty"`
	Args      []string `json:"args,omitempty"`
}

func (d *Daemon) runWorkflowStep(ctx context.Context, cmd protocol.CommandPayload) protocol.CommandResult {
	var args workflowRunStepArgs
	if len(cmd.Args) > 0 {
		if err := json.Unmarshal(cmd.Args, &args); err != nil {
			return invalidArgsResult("invalid workflow.run_step args", err)
		}
	}

	stepCtx, cancelStep := context.WithCancel(ctx)
	if strings.TrimSpace(cmd.CommandID) != "" {
		d.wfMu.Lock()
		d.workflowCancels[cmd.CommandID] = cancelStep
		d.wfMu.Unlock()
		defer func() {
			d.wfMu.Lock()
			delete(d.workflowCancels, cmd.CommandID)
			d.wfMu.Unlock()
			cancelStep()
		}()
	} else {
		defer cancelStep()
	}

	sessionID := strings.TrimSpace(args.SessionID)
	if sessionID == "" {
		sessionID = strings.TrimSpace(cmd.SessionID)
	}

	if command := strings.TrimSpace(args.Command); command != "" {
		return d.runWorkflowSandboxStep(stepCtx, cmd.CommandID, args, command)
	}

	hasSessionID := sessionID != ""
	var diffStat []protocol.DiffFileStat
	var stepLogSeq atomic.Int64

	emit := func(ev protocol.TranscriptEvent) {
		if stream, text, ok := extractWorkflowStepLog(ev); ok {
			d.emitWorkflowStepLog(ctx, args, cmd.CommandID, stepLogSeq.Add(1), stream, text)
		}
		if !hasSessionID {
			return
		}
		if _, err := d.sendActiveOrQueue(protocol.FrameStreamEvent, uuid.NewString(), ev, false); err != nil && ctx.Err() == nil && !errors.Is(err, context.Canceled) {
			d.logger.Warn("failed to send workflow stream_event", "session_id", sessionID, "err", err)
		}
	}
	onTurn := func(turn protocol.TurnDiffPayload) {
		diffStat = turn.Files
		if !hasSessionID {
			return
		}
		if turn.CommandID == "" {
			turn.CommandID = cmd.CommandID
		}
		if _, err := d.sendActiveOrQueue(protocol.FrameTurnResult, uuid.NewString(), turn, true); err != nil && ctx.Err() == nil {
			d.logger.Warn("failed to send workflow turn_result", "session_id", sessionID, "err", err)
		}
	}

	res, err := d.agentMgr.RunTurn(stepCtx, agents.RunOptions{
		SessionID: sessionID,
		Engine:    protocol.Engine(strings.TrimSpace(args.Engine)),
		Project:   strings.TrimSpace(args.Project),
		WorkDir:   strings.TrimSpace(args.WorkDir),
		Prompt:    args.Prompt,
		CommandID: cmd.CommandID,
	}, emit, onTurn)

	if diffStat == nil {
		diffStat = []protocol.DiffFileStat{}
	}
	exitCode := 0
	if err != nil {
		if errors.Is(err, context.Canceled) {
			exitCode = -1
		} else {
			exitCode = 1
		}
	}

	out, _ := json.Marshal(map[string]any{
		"job_id":    args.JobID,
		"step_id":   args.StepID,
		"step_key":  args.StepKey,
		"native_id": res.NativeID,
		"work_dir":  res.WorkDir,
		"summary":   res.Summary,
		"exit_code": exitCode,
		"diff_stat": diffStat,
	})
	out = protocol.RedactJSON(out)

	if err != nil {
		if errors.Is(err, context.Canceled) {
			return protocol.CommandResult{
				Status:    "cancelled",
				ErrorCode: "cancelled",
				Message:   err.Error(),
				Output:    out,
			}
		}
		errCode := "agent_failed"
		if errors.Is(err, config.ErrProjectNotAllowed) {
			errCode = "project_not_allowed"
		} else if errors.Is(err, agents.ErrApprovalDenied) {
			errCode = "approval_denied"
		} else if errors.Is(err, agents.ErrApprovalTimedOut) {
			errCode = "approval_timed_out"
		} else if errors.Is(err, agents.ErrQuestionDismissed) {
			errCode = "question_dismissed"
		} else if errors.Is(err, agents.ErrQuestionTimedOut) {
			errCode = "question_timed_out"
		}
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: errCode,
			Message:   err.Error(),
			Output:    out,
		}
	}

	return protocol.CommandResult{
		Status: "succeeded",
		Output: out,
	}
}

func (d *Daemon) runWorkflowSandboxStep(ctx context.Context, commandID string, args workflowRunStepArgs, command string) protocol.CommandResult {
	workDir, err := d.resolveWorkflowProjectDir(args.Project, args.WorkDir)
	if err != nil {
		errCode := "invalid_args"
		if errors.Is(err, config.ErrProjectNotAllowed) {
			errCode = "project_not_allowed"
		}
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: errCode,
			Message:   err.Error(),
		}
	}

	var stepLogSeq atomic.Int64
	sbRes, runErr := sandbox.Run(ctx, sandbox.Options{
		WorkDir: workDir,
		Command: command,
		Args:    args.Args,
		OnChunk: func(stream, text string) {
			d.emitWorkflowStepLog(ctx, args, commandID, stepLogSeq.Add(1), stream, text)
		},
	})

	diffCtx, diffCancel := context.WithTimeout(context.Background(), 15*time.Second)
	diffFiles, _, _ := agents.CaptureTurnDiff(diffCtx, workDir)
	diffCancel()
	if diffFiles == nil {
		diffFiles = []protocol.DiffFileStat{}
	}

	summary := buildSandboxSummary(sbRes, runErr)
	out, _ := json.Marshal(map[string]any{
		"job_id":         args.JobID,
		"step_id":        args.StepID,
		"step_key":       args.StepKey,
		"summary":        protocol.RedactText(summary),
		"exit_code":      sbRes.ExitCode,
		"stdout":         sbRes.Stdout,
		"stderr":         sbRes.Stderr,
		"timed_out":      sbRes.TimedOut,
		"sandboxed_with": sbRes.SandboxedWith,
		"diff_stat":      diffFiles,
	})
	out = protocol.RedactJSON(out)

	if runErr != nil {
		if errors.Is(runErr, context.Canceled) {
			return protocol.CommandResult{
				Status:    "cancelled",
				ErrorCode: "cancelled",
				Message:   runErr.Error(),
				Output:    out,
			}
		}
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: "sandbox_failed",
			Message:   runErr.Error(),
			Output:    out,
		}
	}
	if sbRes.TimedOut {
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: "timeout",
			Message:   "command timed out",
			Output:    out,
		}
	}
	if sbRes.ExitCode != 0 {
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: "exit_nonzero",
			Message:   fmt.Sprintf("command exited with code %d", sbRes.ExitCode),
			Output:    out,
		}
	}
	return protocol.CommandResult{
		Status: "succeeded",
		Output: out,
	}
}

func (d *Daemon) resolveWorkflowProjectDir(project, workDir string) (string, error) {
	if strings.TrimSpace(project) != "" {
		projDir, err := d.cfg.ResolveProject(project)
		if err != nil {
			return "", err
		}
		canonical, err := agents.CanonicalExistingDirectory(projDir)
		if err != nil {
			return "", fmt.Errorf("%w: project %q is not a resolvable directory", config.ErrProjectNotAllowed, project)
		}
		return canonical, nil
	}
	if strings.TrimSpace(workDir) != "" {
		absWork, err := filepath.Abs(filepath.Clean(workDir))
		if err != nil {
			return "", fmt.Errorf("resolve work_dir %q: %w", workDir, err)
		}
		for _, p := range d.cfg.GetProjects() {
			projDir, err := d.cfg.ResolveProject(p.Name)
			if err != nil {
				continue
			}
			if resolved, resolveErr := agents.ResolveWorkspaceWithinRoot(projDir, absWork); resolveErr == nil {
				return resolved, nil
			}
		}
		return "", fmt.Errorf("%w: work_dir %q does not match any allowlisted project", config.ErrProjectNotAllowed, workDir)
	}
	return d.cfg.ResolveProject("")
}

func buildSandboxSummary(res sandbox.Result, runErr error) string {
	if runErr != nil {
		return runErr.Error()
	}
	if res.TimedOut {
		return "command timed out"
	}
	if res.ExitCode != 0 {
		if errOut := strings.TrimSpace(res.Stderr); errOut != "" {
			return errOut
		}
		if out := strings.TrimSpace(res.Stdout); out != "" {
			return out
		}
		return fmt.Sprintf("command exited with code %d", res.ExitCode)
	}
	if out := strings.TrimSpace(res.Stdout); out != "" {
		return out
	}
	if errOut := strings.TrimSpace(res.Stderr); errOut != "" {
		return errOut
	}
	return "command succeeded"
}

func (d *Daemon) emitWorkflowStepLog(
	ctx context.Context,
	args workflowRunStepArgs,
	commandID string,
	seq int64,
	stream string,
	text string,
) {
	redacted := protocol.RedactText(text)
	if redacted == "" {
		return
	}
	payload := protocol.WorkflowStepLogPayload{
		JobID:     args.JobID,
		StepID:    args.StepID,
		StepKey:   args.StepKey,
		CommandID: commandID,
		Seq:       seq,
		Stream:    stream,
		Text:      redacted,
		EmittedAt: time.Now().UTC(),
	}
	if _, err := d.sendActiveOrQueue(protocol.FrameWorkflowStepLog, uuid.NewString(), payload, false); err != nil && ctx.Err() == nil && !errors.Is(err, context.Canceled) {
		d.logger.Warn("failed to send workflow.step_log", "job_id", args.JobID, "step_id", args.StepID, "err", err)
	}
}

func extractWorkflowStepLog(ev protocol.TranscriptEvent) (stream, text string, ok bool) {
	var obj map[string]any
	if len(ev.Payload) > 0 {
		_ = json.Unmarshal(ev.Payload, &obj)
	}
	extractStr := func(keys ...string) string {
		for _, k := range keys {
			if v, exists := obj[k]; exists {
				if s, isStr := v.(string); isStr && strings.TrimSpace(s) != "" {
					return s
				}
			}
		}
		return ""
	}
	switch ev.Kind {
	case "assistant_delta", "assistant_message":
		txt := extractStr("text", "delta", "content")
		if txt == "" {
			return "", "", false
		}
		return "assistant", txt, true
	case "tool_use", "tool_call":
		toolName := extractStr("tool_name", "name", "tool")
		if toolName == "" {
			toolName = "tool"
		}
		var detail string
		for _, k := range []string{"arguments", "input", "command"} {
			if v, exists := obj[k]; exists && v != nil {
				if s, isStr := v.(string); isStr {
					detail = s
				} else if b, merr := json.Marshal(v); merr == nil {
					detail = string(b)
				}
				break
			}
		}
		if detail != "" {
			return "tool", fmt.Sprintf("%s: %s", toolName, detail), true
		}
		return "tool", toolName, true
	case "tool_result":
		var out string
		for _, k := range []string{"result", "output", "content", "error"} {
			if v, exists := obj[k]; exists && v != nil {
				if s, isStr := v.(string); isStr {
					out = s
				} else if b, merr := json.Marshal(v); merr == nil {
					out = string(b)
				}
				break
			}
		}
		if out == "" {
			out = "tool_result"
		}
		return "tool", out, true
	case "error":
		msg := extractStr("message", "error", "text")
		if msg == "" && len(ev.Payload) > 0 {
			msg = string(ev.Payload)
		}
		if msg == "" {
			return "", "", false
		}
		return "stderr", msg, true
	case "info":
		msg := extractStr("message", "text", "status")
		if msg == "" && len(ev.Payload) > 0 {
			msg = string(ev.Payload)
		}
		if msg == "" {
			return "", "", false
		}
		return "info", msg, true
	default:
		return "", "", false
	}
}

func invalidArgsResult(prefix string, err error) protocol.CommandResult {
	return protocol.CommandResult{
		Status:    "failed",
		ErrorCode: "invalid_args",
		Message:   fmt.Sprintf("%s: %v", prefix, err),
	}
}

func (d *Daemon) handleRPC(ctx context.Context, sc *sessionConn, frameID string, req protocol.RPCRequest) {
	var resp protocol.RPCResponse
	switch req.Method {
	case "ping":
		out, _ := json.Marshal(map[string]any{
			"pong":    true,
			"node_id": d.cfg.NodeID,
			"ts":      time.Now().UTC(),
		})
		resp = protocol.RPCResponse{OK: true, Result: protocol.RedactJSON(out)}
	case "session.read_history":
		hist, err := d.readHistory(ctx, req.Params)
		if err != nil {
			resp = protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
		} else {
			out, _ := json.Marshal(hist)
			resp = protocol.RPCResponse{OK: true, Result: protocol.RedactJSON(out)}
		}
	case "service.inspect":
		var args ServiceActionArgs
		if len(req.Params) > 0 {
			if err := json.Unmarshal(req.Params, &args); err != nil {
				resp = protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
				break
			}
		}
		out, err := InspectService(ctx, args)
		if err != nil {
			resp = protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
		} else {
			resp = protocol.RPCResponse{OK: true, Result: protocol.RedactJSON(out)}
		}
	case "fs.list_dir":
		var args protocol.FSListDirRequest
		if len(req.Params) > 0 {
			if err := json.Unmarshal(req.Params, &args); err != nil {
				resp = protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
				break
			}
		}
		res, err := agents.ListDir(d.cfg, args)
		if err != nil {
			resp = protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
		} else {
			out, _ := json.Marshal(res)
			resp = protocol.RPCResponse{OK: true, Result: protocol.RedactJSON(out)}
		}
	case "fs.search_files":
		resp = handleJSONRPC(req.Params, func(args protocol.FSSearchFilesRequest) (protocol.FSSearchFilesResponse, error) {
			return agents.SearchFiles(d.cfg, args)
		})
	case "git.status":
		resp = handleJSONRPC(req.Params, func(args protocol.GitStatusRequest) (protocol.GitStatusResponse, error) {
			return agents.GitStatus(ctx, d.cfg, args)
		})
	case "git.checkout":
		resp = handleJSONRPC(req.Params, func(args protocol.GitCheckoutRequest) (protocol.GitCheckoutResponse, error) {
			return agents.GitCheckout(ctx, d.cfg, args)
		})
	case "git.commit":
		resp = handleJSONRPC(req.Params, func(args protocol.GitCommitRequest) (protocol.GitCommitResponse, error) {
			return agents.GitCommit(ctx, d.cfg, args)
		})
	case "git.push":
		resp = handleJSONRPC(req.Params, func(args protocol.GitPushRequest) (protocol.GitPushResponse, error) {
			return agents.GitPush(ctx, d.cfg, args)
		})
	case "git.revert_checkpoint":
		resp = handleJSONRPC(req.Params, func(args protocol.GitRevertRequest) (protocol.GitRevertResponse, error) {
			return agents.RevertToCheckpoint(ctx, d.cfg, args.WorkDir, args.SessionID, args.TargetRef, args.ConfirmRevert)
		})
	case "session.cleanup_worktree":
		resp = handleJSONRPC(req.Params, func(args protocol.WorktreeCleanupRequest) (protocol.WorktreeCleanupResponse, error) {
			return agents.RemoveWorktree(ctx, d.cfg, args)
		})
	case "terminal.open":
		resp = handleJSONRPC(req.Params, func(args protocol.TerminalOpenRequest) (protocol.TerminalOpenResponse, error) {
			return d.termMgr.Open(ctx, args)
		})
	case "terminal.input":
		resp = handleJSONRPC(req.Params, func(args protocol.TerminalInputRequest) (map[string]any, error) {
			if err := d.termMgr.WriteInput(args.TerminalID, args.DataB64); err != nil {
				return nil, err
			}
			return map[string]any{"ok": true}, nil
		})
	case "terminal.resize":
		resp = handleJSONRPC(req.Params, func(args protocol.TerminalResizeRequest) (map[string]any, error) {
			if err := d.termMgr.Resize(args.TerminalID, args.Cols, args.Rows); err != nil {
				return nil, err
			}
			return map[string]any{"ok": true}, nil
		})
	case "terminal.close":
		resp = handleJSONRPC(req.Params, func(args protocol.TerminalCloseRequest) (map[string]any, error) {
			if err := d.termMgr.Close(args.TerminalID); err != nil {
				return nil, err
			}
			return map[string]any{"ok": true}, nil
		})
	case "terminal.snapshot":
		resp = handleJSONRPC(req.Params, func(args protocol.TerminalSnapshotRequest) (protocol.TerminalSnapshotResponse, error) {
			return d.termMgr.Snapshot(args.TerminalID)
		})
	default:
		resp = protocol.RPCResponse{
			OK:    false,
			Error: fmt.Sprintf("unsupported rpc method %q", req.Method),
		}
	}

	if err := sc.sendFrame(ctx, protocol.FrameRPCResponse, frameID, resp); err != nil {
		d.logger.Warn("failed to send rpc response", "method", req.Method, "err", err)
	}
}

func (d *Daemon) readHistory(ctx context.Context, raw json.RawMessage) (protocol.ReadHistoryResponse, error) {
	var req protocol.ReadHistoryRequest
	if len(raw) > 0 {
		if err := json.Unmarshal(raw, &req); err != nil {
			return protocol.ReadHistoryResponse{}, fmt.Errorf("invalid read_history params: %w", err)
		}
	}
	if req.Engine == "" && strings.TrimSpace(req.NativeID) == "" {
		if req.Limit <= 0 {
			req.Limit = defaultHistLimit
		}
		if req.Limit > maxHistLimit {
			req.Limit = maxHistLimit
		}
		return protocol.ReadHistoryResponse{
			SessionID: req.SessionID,
			Events:    []protocol.TranscriptEvent{},
			HasMore:   false,
		}, nil
	}
	return d.agentMgr.ReadHistory(ctx, req)
}

func (d *Daemon) signedHandshakeHeaders() (http.Header, error) {
	ts := time.Now().UTC()
	nonce, err := randomNonceHex(16)
	if err != nil {
		return nil, fmt.Errorf("generate nonce: %w", err)
	}
	sig, err := protocol.SignHandshake(d.privKey, d.cfg.NodeID, ts, nonce)
	if err != nil {
		return nil, fmt.Errorf("sign handshake: %w", err)
	}
	h := make(http.Header, 4)
	h.Set("X-Node-ID", d.cfg.NodeID)
	h.Set("X-Node-Timestamp", strconv.FormatInt(ts.Unix(), 10))
	h.Set("X-Node-Nonce", nonce)
	h.Set("X-Node-Signature", sig)
	return h, nil
}

type sessionConn struct {
	mu   sync.Mutex
	conn *websocket.Conn
}

func (s *sessionConn) sendFrame(ctx context.Context, frameType protocol.FrameType, id string, payload any) error {
	f, err := protocol.NewFrame(frameType, id, payload)
	if err != nil {
		return err
	}
	data, err := protocol.EncodeFrame(f)
	if err != nil {
		return err
	}
	writeCtx, cancel := context.WithTimeout(ctx, writeTimeout)
	defer cancel()

	s.mu.Lock()
	defer s.mu.Unlock()
	return s.conn.Write(writeCtx, websocket.MessageText, data)
}

func buildWSURL(hubURL, path string) (string, error) {
	u, err := url.Parse(strings.TrimRight(hubURL, "/"))
	if err != nil {
		return "", fmt.Errorf("invalid hub_url %q: %w", hubURL, err)
	}
	switch strings.ToLower(u.Scheme) {
	case "http":
		u.Scheme = "ws"
	case "https":
		u.Scheme = "wss"
	case "ws", "wss":
	default:
		return "", fmt.Errorf("unsupported hub_url scheme %q", u.Scheme)
	}
	u.Path = strings.TrimRight(u.Path, "/") + path
	return u.String(), nil
}

func randomNonceHex(nBytes int) (string, error) {
	buf := make([]byte, nBytes)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	return hex.EncodeToString(buf), nil
}

func jitteredBackoff(base time.Duration) time.Duration {
	// +/- 25% jitter around base
	factor := 0.75 + randv2.Float64()*0.5
	d := time.Duration(float64(base) * factor)
	if d < 250*time.Millisecond {
		return 250 * time.Millisecond
	}
	return d
}

type wsDialHTTPStatusError struct {
	statusCode int
	err        error
}

func (e *wsDialHTTPStatusError) Error() string {
	return e.err.Error()
}

func (e *wsDialHTTPStatusError) Unwrap() error {
	return e.err
}

func applyWSDialBackoffPolicy(backoff time.Duration, err error) time.Duration {
	if isWSDialAuthOrMissingError(err) && backoff < authErrorBackoff {
		return authErrorBackoff
	}
	return backoff
}

func isWSDialAuthOrMissingError(err error) bool {
	if err == nil {
		return false
	}
	var statusErr *wsDialHTTPStatusError
	if errors.As(err, &statusErr) {
		switch statusErr.statusCode {
		case http.StatusUnauthorized, http.StatusForbidden, http.StatusNotFound:
			return true
		}
	}
	lower := strings.ToLower(err.Error())
	return strings.Contains(lower, "bad status") ||
		strings.Contains(lower, "401") ||
		strings.Contains(lower, "403") ||
		strings.Contains(lower, "404")
}

func (d *Daemon) buildHeartbeatPayload(ctx context.Context) HeartbeatPayload {
	return HeartbeatPayload{
		NodeID:    d.cfg.NodeID,
		NodeName:  d.cfg.NodeName,
		Telemetry: CollectTelemetry(ctx, d.cfg, d.agentVersion, d.startedAt),
	}
}

func (d *Daemon) sendHeartbeat(ctx context.Context, sc *sessionConn) error {
	if sc == nil {
		return nil
	}
	return sc.sendFrame(ctx, protocol.FrameHeartbeat, uuid.NewString(), d.buildHeartbeatPayload(ctx))
}

func (d *Daemon) handleUpdateProjects(ctx context.Context, rawArgs json.RawMessage) protocol.CommandResult {
	var args protocol.NodeProjectsUpdateArgs
	if len(rawArgs) > 0 {
		if err := json.Unmarshal(rawArgs, &args); err != nil {
			return invalidArgsResult("invalid node.update_projects args", err)
		}
	}

	nextProjects, err := validateAndResolveProjectUpdates(args.Projects)
	if err != nil {
		return invalidArgsResult("invalid node.update_projects args", err)
	}

	d.cfgMu.Lock()
	prevProjects := d.cfg.GetProjects()
	if err := d.cfg.SetProjects(nextProjects); err != nil {
		d.cfgMu.Unlock()
		return invalidArgsResult("invalid projects", err)
	}
	if cfgPath := strings.TrimSpace(d.configPath); cfgPath != "" {
		if err := config.Save(cfgPath, d.cfg); err != nil {
			_ = d.cfg.SetProjects(prevProjects)
			d.cfgMu.Unlock()
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "config_save_failed",
				Message:   fmt.Sprintf("save node config: %v", err),
			}
		}
	}
	projects := d.cfg.ProjectNames()
	roots := CollectProjectRoots(d.cfg)
	d.cfgMu.Unlock()

	d.emitActiveHeartbeat(ctx, "node.update_projects")

	if projects == nil {
		projects = []string{}
	}
	if roots == nil {
		roots = []protocol.ProjectRoot{}
	}
	out, _ := json.Marshal(map[string]any{
		"projects":      projects,
		"project_roots": roots,
	})
	return protocol.CommandResult{
		Status: "succeeded",
		Output: out,
	}
}

func validateAndResolveProjectUpdates(in []protocol.ProjectRoot) ([]config.ProjectConfig, error) {
	if len(in) == 0 {
		return nil, nil
	}
	next := make([]config.ProjectConfig, 0, len(in))
	seen := make(map[string]struct{}, len(in))
	for _, item := range in {
		name := strings.TrimSpace(item.Name)
		if name == "" {
			return nil, errors.New("project name must not be empty")
		}
		if strings.ContainsAny(name, `/\`) || name == "." || name == ".." {
			return nil, fmt.Errorf("invalid project name %q", item.Name)
		}
		if _, exists := seen[name]; exists {
			return nil, fmt.Errorf("duplicate project %q", name)
		}
		seen[name] = struct{}{}

		rawPath := strings.TrimSpace(item.Path)
		if rawPath == "" {
			return nil, fmt.Errorf("project %q path must not be empty", name)
		}
		expanded := config.ExpandTilde(rawPath)
		absPath, err := filepath.Abs(filepath.Clean(expanded))
		if err != nil {
			return nil, fmt.Errorf("resolve project %q path: %w", name, err)
		}
		if agents.IsSensitivePath(absPath) {
			return nil, fmt.Errorf("project %q path %q is sensitive and denied", name, item.Path)
		}
		if evalPath, evalErr := filepath.EvalSymlinks(absPath); evalErr == nil && agents.IsSensitivePath(evalPath) {
			return nil, fmt.Errorf("project %q path %q is sensitive and denied", name, item.Path)
		}
		info, err := os.Stat(absPath)
		if err != nil {
			return nil, fmt.Errorf("stat project %q path %q: %w", name, absPath, err)
		}
		if !info.IsDir() {
			return nil, fmt.Errorf("project %q path %q is not a directory", name, absPath)
		}
		next = append(next, config.ProjectConfig{
			Name: name,
			Path: absPath,
		})
	}
	return next, nil
}

func (d *Daemon) publishAGYSlotSync(ctx context.Context, slots []protocol.AGYSlotSummary) {
	if d.syncer != nil && d.syncer.SyncOnce(ctx) {
		return
	}
	var sessions []protocol.SessionSyncEntry
	if d.agentMgr != nil {
		sessions = d.agentMgr.DiscoverSessions(ctx)
	}
	for i := range slots {
		slots[i].AccountHint = protocol.RedactText(slots[i].AccountHint)
	}
	_ = d.emitSessionSync(protocol.SessionSyncPayload{
		NodeID:   d.cfg.NodeID,
		Sessions: sessions,
		AGYSlots: slots,
	})
}

func (d *Daemon) handleAGYSetPolicy(ctx context.Context, rawArgs json.RawMessage) protocol.CommandResult {
	var args protocol.AGYSetPolicyArgs
	if len(rawArgs) > 0 {
		if err := json.Unmarshal(rawArgs, &args); err != nil {
			return invalidArgsResult("invalid agy.set_policy args", err)
		}
	}

	d.cfgMu.Lock()
	prevPolicy := d.cfg.GetAGYPolicy()
	if err := d.cfg.SetAGYPolicy(args); err != nil {
		d.cfgMu.Unlock()
		return invalidArgsResult("invalid agy.set_policy args", err)
	}
	if cfgPath := strings.TrimSpace(d.configPath); cfgPath != "" {
		if err := config.Save(cfgPath, d.cfg); err != nil {
			auto := prevPolicy.AutoQuotaProbe
			interval := prevPolicy.QuotaProbeIntervalMinutes
			jitter := prevPolicy.QuotaProbeJitterSeconds
			maxSlots := prevPolicy.MaxConcurrentActiveSlots
			_ = d.cfg.SetAGYPolicy(protocol.AGYSetPolicyArgs{
				AutoQuotaProbe:            &auto,
				QuotaProbeIntervalMinutes: &interval,
				QuotaProbeJitterSeconds:   &jitter,
				MaxConcurrentActiveSlots:  &maxSlots,
			})
			d.cfgMu.Unlock()
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "config_save_failed",
				Message:   fmt.Sprintf("save node config: %v", err),
			}
		}
	}
	policy := d.cfg.GetAGYPolicy()
	d.cfgMu.Unlock()

	agents.SetAGYMaxConcurrentActiveSlots(policy.MaxConcurrentActiveSlots)
	agents.SetAGYQuotaProbeJitterSeconds(policy.QuotaProbeJitterSeconds)

	d.emitActiveHeartbeat(ctx, "agy.set_policy")

	out, _ := json.Marshal(map[string]any{
		"agy_policy": policy,
	})
	return protocol.CommandResult{
		Status: "succeeded",
		Output: out,
	}
}

func (d *Daemon) emitActiveHeartbeat(ctx context.Context, source string) {
	hb := d.buildHeartbeatPayload(ctx)
	if _, err := d.sendActiveOrQueue(protocol.FrameHeartbeat, uuid.NewString(), hb, false); err != nil && ctx.Err() == nil && !errors.Is(err, context.Canceled) {
		d.logger.Warn("failed to send heartbeat after "+source, "err", err)
	}
}

func handleJSONRPC[Req any, Resp any](raw json.RawMessage, fn func(Req) (Resp, error)) protocol.RPCResponse {
	var req Req
	if len(raw) > 0 {
		if err := json.Unmarshal(raw, &req); err != nil {
			return protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
		}
	}
	res, err := fn(req)
	if err != nil {
		return protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
	}
	out, _ := json.Marshal(res)
	return protocol.RPCResponse{OK: true, Result: protocol.RedactJSON(out)}
}
