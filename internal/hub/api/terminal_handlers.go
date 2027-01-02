package api

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"net/http"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	maxTerminalInputBytes = 16 * 1024
	minTerminalCols       = 20
	maxTerminalCols       = 300
	minTerminalRows       = 5
	maxTerminalRows       = 120
)

type activeTerminalMeta struct {
	TerminalID string    `json:"terminal_id"`
	NodeID     string    `json:"node_id"`
	SessionID  string    `json:"session_id"`
	OperatorID string    `json:"operator_id,omitempty"`
	CwdLabel   string    `json:"cwd_label,omitempty"`
	Cols       int       `json:"cols"`
	Rows       int       `json:"rows"`
	Shell      string    `json:"shell,omitempty"`
	PTYMode    string    `json:"pty_mode,omitempty"`
	CreatedAt  time.Time `json:"created_at"`
	Pending    bool      `json:"-"`
}

func (s *Server) getActiveTerminal(terminalID string) (activeTerminalMeta, bool) {
	id := strings.TrimSpace(terminalID)
	if id == "" {
		return activeTerminalMeta{}, false
	}
	s.terminalsMu.RLock()
	meta, ok := s.activeTerminals[id]
	s.terminalsMu.RUnlock()
	return meta, ok
}

func (s *Server) cleanupNodeTerminals(nodeID, reason string) {
	if nodeID == "" {
		return
	}
	s.terminalsMu.Lock()
	var removed []activeTerminalMeta
	for tid, meta := range s.activeTerminals {
		if meta.NodeID == nodeID {
			removed = append(removed, meta)
			delete(s.activeTerminals, tid)
		}
	}
	s.terminalsMu.Unlock()

	for _, meta := range removed {
		s.broker.Publish("terminal.exit", map[string]any{
			"terminal_id": meta.TerminalID,
			"session_id":  meta.SessionID,
			"node_id":     nodeID,
			"exit_code":   -1,
			"reason":      reason,
		})
	}
}

const maxReconciledTerminalsPerHello = 64

func validReconciledTerminalID(tid string) bool {
	if len(tid) == 0 || len(tid) > 128 {
		return false
	}
	for i := 0; i < len(tid); i++ {
		c := tid[i]
		if (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '_' || c == ':' || c == '-' {
			continue
		}
		return false
	}
	return true
}

func (s *Server) reconcileNodeTerminals(ctx context.Context, nodeID string, active []protocol.TerminalOpenResponse) {
	if nodeID == "" {
		return
	}
	if len(active) > maxReconciledTerminalsPerHello {
		active = active[:maxReconciledTerminalsPerHello]
	}
	seen := make(map[string]struct{}, len(active))
	now := time.Now().UTC()
	var toRestore []activeTerminalMeta
	for _, item := range active {
		tid := strings.TrimSpace(item.TerminalID)
		sid := strings.TrimSpace(item.SessionID)
		if !validReconciledTerminalID(tid) || sid == "" {
			continue
		}
		sess, err := s.store.GetSessionForNode(ctx, sid, nodeID)
		if err != nil {
			continue
		}
		shellName := strings.TrimSpace(item.Shell)
		if shellName != "" {
			shellName = truncatePublicUTF8(sanitizePublicText(filepath.Base(shellName), sess.WorkDir), 128)
		}
		ptyMode := strings.TrimSpace(strings.ToLower(item.PTYMode))
		if ptyMode != "" && ptyMode != "pty" && ptyMode != "pipe" {
			ptyMode = "pipe"
		}
		seen[tid] = struct{}{}
		toRestore = append(toRestore, activeTerminalMeta{
			TerminalID: tid,
			NodeID:     nodeID,
			SessionID:  sid,
			CwdLabel:   truncatePublicUTF8(sanitizePublicText(item.CwdLabel, sess.WorkDir), 256),
			Cols:       item.Cols,
			Rows:       item.Rows,
			Shell:      shellName,
			PTYMode:    ptyMode,
			CreatedAt:  now,
		})
	}

	var collisions int
	s.terminalsMu.Lock()
	if s.activeTerminals == nil {
		s.activeTerminals = make(map[string]activeTerminalMeta)
	}
	var removed []activeTerminalMeta
	for tid, meta := range s.activeTerminals {
		if meta.NodeID != nodeID || meta.Pending {
			continue
		}
		if _, ok := seen[tid]; !ok {
			removed = append(removed, meta)
			delete(s.activeTerminals, tid)
		}
	}
	for _, meta := range toRestore {
		if existing, ok := s.activeTerminals[meta.TerminalID]; ok {
			if existing.NodeID != nodeID {
				collisions++
			}
			continue
		}
		s.activeTerminals[meta.TerminalID] = meta
	}
	s.terminalsMu.Unlock()

	for i := 0; i < collisions; i++ {
		s.recordNodeBoundaryViolation(nodeID, "terminal_id_collision")
	}

	for _, meta := range removed {
		s.broker.Publish("terminal.exit", map[string]any{
			"terminal_id": meta.TerminalID,
			"session_id":  meta.SessionID,
			"node_id":     nodeID,
			"exit_code":   -1,
			"reason":      "node_reconnected",
		})
	}
}

func writeTerminalRPCError(w http.ResponseWriter, err error, rpcResp protocol.RPCResponse, workDir string) {
	if err != nil {
		switch {
		case errors.Is(err, realtime.ErrNodeOffline), errors.Is(err, realtime.ErrNodeClosed):
			writeError(w, http.StatusConflict, "node_offline", "target node is offline")
		case errors.Is(err, realtime.ErrRPCTimeout), errors.Is(err, context.DeadlineExceeded):
			writeError(w, http.StatusGatewayTimeout, "rpc_timeout", "node rpc timed out")
		default:
			msg := sanitizePublicText(err.Error(), workDir)
			if msg == "" {
				msg = "terminal rpc failed"
			}
			writeError(w, http.StatusBadGateway, "rpc_error", msg)
		}
		return
	}

	rawErr := strings.TrimSpace(rpcResp.Error)
	switch {
	case strings.Contains(rawErr, "terminal_broker_disabled"):
		writeError(w, http.StatusForbidden, "terminal_broker_disabled", "terminal broker is disabled on target node")
	case strings.Contains(rawErr, "max_terminals_reached"):
		writeError(w, http.StatusConflict, "max_terminals_reached", "maximum active terminals reached on target node")
	case strings.Contains(rawErr, "terminal_not_found"):
		writeError(w, http.StatusNotFound, "terminal_not_found", "terminal not found on target node")
	case strings.Contains(rawErr, "terminal_not_running"):
		writeError(w, http.StatusConflict, "terminal_not_running", "terminal is no longer running")
	default:
		msg := sanitizePublicText(rawErr, workDir)
		if msg == "" {
			msg = "terminal operation failed"
		}
		writeError(w, http.StatusBadRequest, "terminal_error", msg)
	}
}

func (s *Server) handleOpenSessionTerminal(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	sess, ok := s.loadSessionForGitRPC(w, r)
	if !ok {
		return
	}
	if !s.nodeHub.IsOnline(sess.NodeID) {
		writeError(w, http.StatusConflict, "node_offline", "target node is offline")
		return
	}

	var req struct {
		Cols int `json:"cols"`
		Rows int `json:"rows"`
	}
	if err := decodeOptionalJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	preTID := "term-" + strings.ReplaceAll(uuid.NewString(), "-", "")[:16]
	provisional := activeTerminalMeta{
		TerminalID: preTID,
		NodeID:     sess.NodeID,
		SessionID:  sess.ID,
		OperatorID: p.User.ID,
		CreatedAt:  time.Now().UTC(),
		Pending:    true,
	}
	s.terminalsMu.Lock()
	if s.activeTerminals == nil {
		s.activeTerminals = make(map[string]activeTerminalMeta)
	}
	s.activeTerminals[preTID] = provisional
	s.terminalsMu.Unlock()

	resp, err := s.nodeHub.CallNode(r.Context(), sess.NodeID, "terminal.open", protocol.TerminalOpenRequest{
		TerminalID: preTID,
		SessionID:  sess.ID,
		WorkDir:    sess.WorkDir,
		Cols:       req.Cols,
		Rows:       req.Rows,
	}, 10*time.Second)
	if err != nil || !resp.OK {
		s.terminalsMu.Lock()
		delete(s.activeTerminals, preTID)
		s.terminalsMu.Unlock()
		writeTerminalRPCError(w, err, resp, sess.WorkDir)
		return
	}

	var openResp protocol.TerminalOpenResponse
	if err := json.Unmarshal(resp.Result, &openResp); err != nil || strings.TrimSpace(openResp.TerminalID) == "" {
		s.terminalsMu.Lock()
		delete(s.activeTerminals, preTID)
		s.terminalsMu.Unlock()
		writeError(w, http.StatusBadGateway, "rpc_error", "invalid terminal.open response from node")
		return
	}

	shellName := strings.TrimSpace(openResp.Shell)
	if shellName != "" {
		shellName = sanitizePublicText(filepath.Base(shellName), sess.WorkDir)
	}
	meta := activeTerminalMeta{
		TerminalID: strings.TrimSpace(openResp.TerminalID),
		NodeID:     sess.NodeID,
		SessionID:  sess.ID,
		OperatorID: p.User.ID,
		CwdLabel:   sanitizePublicText(openResp.CwdLabel, sess.WorkDir),
		Cols:       openResp.Cols,
		Rows:       openResp.Rows,
		Shell:      shellName,
		PTYMode:    sanitizePublicText(openResp.PTYMode, sess.WorkDir),
		CreatedAt:  provisional.CreatedAt,
	}

	s.terminalsMu.Lock()
	if s.activeTerminals == nil {
		s.activeTerminals = make(map[string]activeTerminalMeta)
	}
	if meta.TerminalID == preTID {
		// Preserve deletion if an early FrameTerminalExit already arrived and evicted preTID.
		if _, stillActive := s.activeTerminals[preTID]; stillActive {
			s.activeTerminals[preTID] = meta
		}
	} else {
		delete(s.activeTerminals, preTID)
		s.activeTerminals[meta.TerminalID] = meta
	}
	s.terminalsMu.Unlock()

	s.recordAudit(r.Context(), r, &p.User, "terminal.open", "session", sess.ID, map[string]any{
		"terminal_id": meta.TerminalID,
		"node_id":     meta.NodeID,
		"cwd_label":   meta.CwdLabel,
		"cols":        meta.Cols,
		"rows":        meta.Rows,
		"shell":       meta.Shell,
		"pty_mode":    meta.PTYMode,
	})
	writeJSON(w, http.StatusOK, meta)
}

func (s *Server) handleListSessionTerminals(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "session id is required")
		return
	}
	if _, err := s.store.GetSession(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	s.terminalsMu.RLock()
	list := make([]activeTerminalMeta, 0)
	for _, meta := range s.activeTerminals {
		if meta.SessionID == id {
			list = append(list, meta)
		}
	}
	s.terminalsMu.RUnlock()

	sort.Slice(list, func(i, j int) bool {
		if !list[i].CreatedAt.Equal(list[j].CreatedAt) {
			return list[i].CreatedAt.Before(list[j].CreatedAt)
		}
		return list[i].TerminalID < list[j].TerminalID
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"terminals": list,
	})
}

func (s *Server) handleGetTerminalSnapshot(w http.ResponseWriter, r *http.Request) {
	tid := strings.TrimSpace(r.PathValue("tid"))
	meta, ok := s.getActiveTerminal(tid)
	if !ok {
		writeError(w, http.StatusNotFound, "not_found", "terminal not found")
		return
	}
	if !s.nodeHub.IsOnline(meta.NodeID) {
		writeError(w, http.StatusConflict, "node_offline", "target node is offline")
		return
	}

	resp, err := s.nodeHub.CallNode(r.Context(), meta.NodeID, "terminal.snapshot", protocol.TerminalSnapshotRequest{
		TerminalID: meta.TerminalID,
	}, 5*time.Second)
	if err != nil || !resp.OK {
		writeTerminalRPCError(w, err, resp, "")
		return
	}

	var snap protocol.TerminalSnapshotResponse
	if err := json.Unmarshal(resp.Result, &snap); err != nil {
		writeError(w, http.StatusBadGateway, "rpc_error", "invalid terminal.snapshot response from node")
		return
	}
	writeJSON(w, http.StatusOK, snap)
}

func (s *Server) handleTerminalInput(w http.ResponseWriter, r *http.Request) {
	tid := strings.TrimSpace(r.PathValue("tid"))
	meta, ok := s.getActiveTerminal(tid)
	if !ok {
		writeError(w, http.StatusNotFound, "not_found", "terminal not found")
		return
	}

	var req struct {
		DataB64 string `json:"data_b64"`
		Data    string `json:"data"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if req.DataB64 != "" && req.Data != "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "provide either data_b64 or data, not both")
		return
	}

	dataB64 := req.DataB64
	if dataB64 != "" {
		decoded, err := base64.StdEncoding.DecodeString(dataB64)
		if err != nil {
			writeError(w, http.StatusBadRequest, "invalid_request", "invalid base64 data_b64")
			return
		}
		if len(decoded) > maxTerminalInputBytes {
			writeError(w, http.StatusRequestEntityTooLarge, "payload_too_large", "terminal input exceeds 16 KiB")
			return
		}
	} else if req.Data != "" {
		if len(req.Data) > maxTerminalInputBytes {
			writeError(w, http.StatusRequestEntityTooLarge, "payload_too_large", "terminal input exceeds 16 KiB")
			return
		}
		dataB64 = base64.StdEncoding.EncodeToString([]byte(req.Data))
	} else {
		writeError(w, http.StatusBadRequest, "invalid_request", "data_b64 or data is required")
		return
	}

	if !s.nodeHub.IsOnline(meta.NodeID) {
		writeError(w, http.StatusConflict, "node_offline", "target node is offline")
		return
	}

	resp, err := s.nodeHub.CallNode(r.Context(), meta.NodeID, "terminal.input", protocol.TerminalInputRequest{
		TerminalID: meta.TerminalID,
		DataB64:    dataB64,
	}, 5*time.Second)
	if err != nil || !resp.OK {
		writeTerminalRPCError(w, err, resp, "")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleTerminalResize(w http.ResponseWriter, r *http.Request) {
	tid := strings.TrimSpace(r.PathValue("tid"))
	meta, ok := s.getActiveTerminal(tid)
	if !ok {
		writeError(w, http.StatusNotFound, "not_found", "terminal not found")
		return
	}

	var req struct {
		Cols int `json:"cols"`
		Rows int `json:"rows"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if req.Cols <= 0 || req.Rows <= 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "cols and rows must be positive integers")
		return
	}

	cols := clampIntBounds(req.Cols, minTerminalCols, maxTerminalCols)
	rows := clampIntBounds(req.Rows, minTerminalRows, maxTerminalRows)

	if !s.nodeHub.IsOnline(meta.NodeID) {
		writeError(w, http.StatusConflict, "node_offline", "target node is offline")
		return
	}

	resp, err := s.nodeHub.CallNode(r.Context(), meta.NodeID, "terminal.resize", protocol.TerminalResizeRequest{
		TerminalID: meta.TerminalID,
		Cols:       cols,
		Rows:       rows,
	}, 5*time.Second)
	if err != nil || !resp.OK {
		writeTerminalRPCError(w, err, resp, "")
		return
	}

	s.terminalsMu.Lock()
	if cur, exists := s.activeTerminals[meta.TerminalID]; exists {
		cur.Cols = cols
		cur.Rows = rows
		s.activeTerminals[meta.TerminalID] = cur
	}
	s.terminalsMu.Unlock()

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":   true,
		"cols": cols,
		"rows": rows,
	})
}

func (s *Server) handleCloseTerminal(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	tid := strings.TrimSpace(r.PathValue("tid"))
	meta, ok := s.getActiveTerminal(tid)
	if !ok {
		writeError(w, http.StatusNotFound, "not_found", "terminal not found")
		return
	}

	if s.nodeHub.IsOnline(meta.NodeID) {
		resp, err := s.nodeHub.CallNode(r.Context(), meta.NodeID, "terminal.close", protocol.TerminalCloseRequest{
			TerminalID: meta.TerminalID,
		}, 5*time.Second)
		if err != nil && !errors.Is(err, realtime.ErrNodeOffline) && !errors.Is(err, realtime.ErrNodeClosed) {
			writeTerminalRPCError(w, err, resp, "")
			return
		}
		if err == nil && !resp.OK && !strings.Contains(resp.Error, "terminal_not_found") {
			writeTerminalRPCError(w, nil, resp, "")
			return
		}
	}

	s.terminalsMu.Lock()
	delete(s.activeTerminals, meta.TerminalID)
	s.terminalsMu.Unlock()

	s.recordAudit(r.Context(), r, &p.User, "terminal.close", "session", meta.SessionID, map[string]any{
		"terminal_id": meta.TerminalID,
		"node_id":     meta.NodeID,
	})
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func clampIntBounds(v, minVal, maxVal int) int {
	if v < minVal {
		return minVal
	}
	if v > maxVal {
		return maxVal
	}
	return v
}
