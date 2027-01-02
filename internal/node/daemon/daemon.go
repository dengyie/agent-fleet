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
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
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
		Telemetry: CollectTelemetryWithManager(ctx, d.cfg, d.agentMgr, d.agentVersion, d.startedAt),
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
		Telemetry: CollectTelemetryWithManager(ctx, d.cfg, d.agentMgr, d.agentVersion, d.startedAt),
	}
}

func (d *Daemon) sendHeartbeat(ctx context.Context, sc *sessionConn) error {
	if sc == nil {
		return nil
	}
	return sc.sendFrame(ctx, protocol.FrameHeartbeat, uuid.NewString(), d.buildHeartbeatPayload(ctx))
}
