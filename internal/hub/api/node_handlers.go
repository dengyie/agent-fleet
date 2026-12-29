package api

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const enrollTokenTTL = 15 * time.Minute

type nodeDTO struct {
	ID         string                 `json:"id"`
	Name       string                 `json:"name"`
	PublicKey  string                 `json:"public_key,omitempty"`
	Status     string                 `json:"status"`
	Telemetry  protocol.NodeTelemetry `json:"telemetry"`
	LastSeenAt *time.Time             `json:"last_seen_at,omitempty"`
	CreatedAt  time.Time              `json:"created_at"`
	UpdatedAt  time.Time              `json:"updated_at"`
}

func toNodeDTO(n store.NodeRecord, online bool) nodeDTO {
	status := n.Status
	if online {
		status = "online"
	} else if status == "" {
		status = "offline"
	}
	return nodeDTO{
		ID:         n.ID,
		Name:       n.Name,
		PublicKey:  n.PublicKey,
		Status:     status,
		Telemetry:  n.Telemetry,
		LastSeenAt: n.LastSeenAt,
		CreatedAt:  n.CreatedAt,
		UpdatedAt:  n.UpdatedAt,
	}
}

func (s *Server) handleNodeEnroll(w http.ResponseWriter, r *http.Request) {
	if !s.allowRateLimited(r, "node_enroll", 30, time.Minute) {
		w.Header().Set("Retry-After", "60")
		writeError(w, http.StatusTooManyRequests, "rate_limited", "too many enroll attempts, please retry later")
		return
	}
	var req protocol.EnrollRequest
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid enrollment JSON")
		return
	}
	req.Token = strings.TrimSpace(req.Token)
	req.NodeName = strings.TrimSpace(req.NodeName)
	req.PublicKey = strings.TrimSpace(req.PublicKey)

	if req.Token == "" || req.NodeName == "" || req.PublicKey == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "token, node_name, and public_key are required")
		return
	}
	if _, err := protocol.DecodePublicKey(req.PublicKey); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_public_key", "public_key must be a valid base64 Ed25519 public key")
		return
	}

	now := time.Now().UTC()
	if _, err := s.store.ConsumeEnrollToken(r.Context(), auth.HashToken(req.Token), now); err != nil {
		if errors.Is(err, store.ErrEnrollTokenInvalid) {
			writeError(w, http.StatusUnauthorized, "invalid_enroll_token", err.Error())
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to validate enroll token")
		return
	}

	node := store.NodeRecord{
		ID:        uuid.NewString(),
		Name:      req.NodeName,
		PublicKey: req.PublicKey,
		Status:    "offline",
		Telemetry: protocol.NodeTelemetry{
			OS:       req.OS,
			Arch:     req.Arch,
			Projects: req.Projects,
		},
		CreatedAt: now,
		UpdatedAt: now,
	}

	var keyRotated bool
	if existing, err := s.store.GetNodeByName(r.Context(), req.NodeName); err == nil {
		node.ID = existing.ID
		node.CreatedAt = existing.CreatedAt
		node.LastSeenAt = existing.LastSeenAt
		keyRotated = existing.PublicKey != req.PublicKey
	} else if !errors.Is(err, store.ErrNotFound) {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to check existing node")
		return
	}

	saved, err := s.store.UpsertNode(r.Context(), node)
	if err != nil {
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "conflict", err.Error())
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to save enrolled node")
		return
	}
	if keyRotated {
		s.nodeHub.Disconnect(saved.ID, "node_reenrolled_key_rotated")
	}

	s.broker.Publish("node.updated", toNodeDTO(saved, s.nodeHub.IsOnline(saved.ID)))
	s.recordAudit(r.Context(), r, nil, "node.enroll", "node", saved.ID, map[string]string{
		"node_name": saved.Name,
	})

	writeJSON(w, http.StatusOK, protocol.EnrollResponse{
		NodeID:       saved.ID,
		NodeName:     saved.Name,
		HubPublicKey: protocol.EncodePublicKey(s.hubPubKey),
	})
}

func (s *Server) handleListNodes(w http.ResponseWriter, r *http.Request) {
	nodes, err := s.store.ListNodes(r.Context())
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list nodes")
		return
	}
	out := make([]nodeDTO, 0, len(nodes))
	for _, n := range nodes {
		out = append(out, toNodeDTO(n, s.nodeHub.IsOnline(n.ID)))
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"nodes": out,
	})
}

func (s *Server) handleGetNode(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "node id is required")
		return
	}
	node, err := s.store.GetNode(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "node not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load node")
		return
	}
	writeJSON(w, http.StatusOK, toNodeDTO(node, s.nodeHub.IsOnline(node.ID)))
}

var knownCapabilityEngines = []protocol.Engine{
	protocol.EngineClaudeCode,
	protocol.EngineCodex,
	protocol.EngineZCode,
	protocol.EngineHermes,
	protocol.EngineAGY,
	protocol.EnginePi,
}

var knownCapabilityDimensions = []string{
	"native_terminal",
	"slot_isolation",
	"exact_resume",
	"streaming_text",
	"tool_timeline",
	"permission_approval",
	"generic_question",
	"active_steer",
	"cancel_interrupt",
	"model_mode_control",
	"usage_cost",
	"plan_checkpoint",
	"subagent_background",
	"per_turn_diff",
	"file_broker",
	"terminal_broker",
	"capture_quality",
}

func fallbackWireProtocol(engine protocol.Engine) string {
	switch engine {
	case protocol.EngineAGY, protocol.EngineClaudeCode:
		return "stream_json"
	case protocol.EngineCodex:
		return "jsonl"
	default:
		return "cli"
	}
}

func buildFallbackEngineCapabilities(node store.NodeRecord) map[protocol.Engine]protocol.EngineCapabilityEntry {
	enginesSet := make(map[protocol.Engine]bool, len(knownCapabilityEngines)+len(node.Telemetry.Engines))
	for _, eng := range knownCapabilityEngines {
		enginesSet[eng] = node.Telemetry.Engines[eng]
	}
	for eng, installed := range node.Telemetry.Engines {
		enginesSet[eng] = installed
	}

	checkedAt := node.Telemetry.CollectedAt
	if checkedAt.IsZero() {
		checkedAt = node.UpdatedAt
	}
	if checkedAt.IsZero() {
		checkedAt = time.Now().UTC()
	}

	out := make(map[protocol.Engine]protocol.EngineCapabilityEntry, len(enginesSet))
	for eng, installed := range enginesSet {
		caps := make(map[string]protocol.CapabilityEvidence, len(knownCapabilityDimensions))
		for _, dim := range knownCapabilityDimensions {
			caps[dim] = protocol.CapabilityEvidence{
				Status: protocol.CapUnknown,
				Source: "hub_fallback",
				Reason: "node telemetry has not reported detailed engine_capabilities yet",
			}
		}
		out[eng] = protocol.EngineCapabilityEntry{
			Engine:       eng,
			Installed:    installed,
			Protocol:     fallbackWireProtocol(eng),
			Capabilities: caps,
			CheckedAt:    checkedAt,
		}
	}
	return out
}

func (s *Server) handleGetNodeCapabilities(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "node id is required")
		return
	}
	node, err := s.store.GetNode(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "node not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load node")
		return
	}

	status := node.Status
	if s.nodeHub.IsOnline(node.ID) {
		status = "online"
	} else if status == "" {
		status = "offline"
	}

	engines := node.Telemetry.Engines
	if engines == nil {
		engines = map[protocol.Engine]bool{}
	}
	engineCaps := node.Telemetry.EngineCapabilities
	if len(engineCaps) == 0 {
		engineCaps = buildFallbackEngineCapabilities(node)
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"node_id":             node.ID,
		"status":              status,
		"os":                  node.Telemetry.OS,
		"arch":                node.Telemetry.Arch,
		"agent_version":       node.Telemetry.AgentVersion,
		"engines":             engines,
		"engine_capabilities": engineCaps,
	})
}

func (s *Server) handleCreateEnrollToken(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		Label string `json:"label"`
	}
	if err := decodeOptionalJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	rawToken, err := auth.GenerateToken(32)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to generate enroll token")
		return
	}

	expiresAt := time.Now().UTC().Add(enrollTokenTTL)
	rec, err := s.store.CreateEnrollToken(r.Context(), auth.HashToken(rawToken), strings.TrimSpace(req.Label), p.User.ID, expiresAt)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to persist enroll token")
		return
	}

	cmd := "agf node init --hub " + s.baseURL(r) + " --token " + rawToken + " --name <node-name>"
	s.recordAudit(r.Context(), r, &p.User, "node.enroll_token", "enroll_token", rec.ID, map[string]string{
		"label": rec.Label,
	})

	writeJSON(w, http.StatusOK, map[string]any{
		"token":      rawToken,
		"expires_at": expiresAt,
		"command":    cmd,
	})
}

func (s *Server) handleDeleteNode(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "node id is required")
		return
	}

	s.nodeHub.Disconnect(id, "node deleted")
	if err := s.store.DeleteNode(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "node not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to delete node")
		return
	}

	s.broker.Publish("node.updated", map[string]any{
		"id":      id,
		"deleted": true,
	})
	s.recordAudit(r.Context(), r, &p.User, "node.delete", "node", id, nil)

	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleUpdateNodeProjects(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "node id is required")
		return
	}

	node, err := s.store.GetNode(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "node not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load node")
		return
	}

	var req struct {
		Projects []protocol.ProjectRoot `json:"projects"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	normalized := make([]protocol.ProjectRoot, 0, len(req.Projects))
	seen := make(map[string]struct{}, len(req.Projects))
	for _, entry := range req.Projects {
		name := strings.TrimSpace(entry.Name)
		rootPath := strings.TrimSpace(entry.Path)
		if name == "" || strings.ContainsAny(name, `/\`) || name == "." || name == ".." || rootPath == "" {
			writeError(w, http.StatusBadRequest, "invalid_request", "each project entry requires a valid unique name (no slashes, '.' or '..') and non-empty path")
			return
		}
		if _, dup := seen[name]; dup {
			writeError(w, http.StatusBadRequest, "invalid_request", "duplicate project name: "+name)
			return
		}
		seen[name] = struct{}{}
		normalized = append(normalized, protocol.ProjectRoot{
			Name: name,
			Path: rootPath,
		})
	}

	argsBytes, err := json.Marshal(protocol.NodeProjectsUpdateArgs{
		Projects: normalized,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to encode project update command args")
		return
	}

	cmdRec, _, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
		ClientToken: "projects-" + uuid.NewString(),
		NodeID:      node.ID,
		Action:      "node.update_projects",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create node.update_projects command")
		return
	}

	dispatched := s.tryDispatchCommand(r, cmdRec)
	status := commandHTTPStatus(cmdRec.Status)
	if dispatched {
		status = "dispatched"
	}

	s.recordAudit(r.Context(), r, &p.User, "node.update_projects", "node", node.ID, map[string]any{
		"command_id": cmdRec.ID,
		"dispatched": dispatched,
		"projects":   normalized,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"command_id": cmdRec.ID,
		"status":     status,
	})
}

func (s *Server) handleListNodeFS(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "node id is required")
		return
	}
	node, err := s.store.GetNode(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "node not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load node")
		return
	}

	q := r.URL.Query()
	rawInc := strings.TrimSpace(q.Get("include_files"))
	includeFiles := rawInc == "1" || strings.EqualFold(rawInc, "true")
	req := protocol.FSListDirRequest{
		Path:         strings.TrimSpace(q.Get("path")),
		IncludeFiles: includeFiles,
		Limit:        clampQueryInt(q.Get("limit"), 150, 1, 300),
	}
	s.proxyNodeRPC(w, r, node.ID, "fs.list_dir", req, 10*time.Second, json.RawMessage(`{"path":"","roots":[],"entries":[]}`))
}

func (s *Server) proxyNodeRPC(w http.ResponseWriter, r *http.Request, nodeID, method string, params any, timeout time.Duration, emptyFallback json.RawMessage) {
	resp, err := s.nodeHub.CallNode(r.Context(), nodeID, method, params, timeout)
	if err != nil {
		switch {
		case errors.Is(err, realtime.ErrNodeOffline):
			writeError(w, http.StatusServiceUnavailable, "node_offline", "target node is offline")
		case errors.Is(err, realtime.ErrRPCTimeout), errors.Is(err, context.DeadlineExceeded):
			writeError(w, http.StatusGatewayTimeout, "rpc_timeout", "node rpc timed out")
		default:
			writeError(w, http.StatusBadGateway, "rpc_error", err.Error())
		}
		return
	}
	if !resp.OK {
		msg := strings.TrimSpace(resp.Error)
		if msg == "" {
			writeError(w, http.StatusBadGateway, "rpc_error", method+" failed")
			return
		}
		writeError(w, http.StatusBadRequest, "rpc_error", msg)
		return
	}
	raw := resp.Result
	if len(raw) == 0 {
		raw = emptyFallback
	}
	if len(raw) == 0 {
		raw = json.RawMessage(`{}`)
	}
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(raw)
}

func clampQueryInt(raw string, defaultVal, minVal, maxVal int) int {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return defaultVal
	}
	n, err := strconv.Atoi(trimmed)
	if err != nil {
		return defaultVal
	}
	if n < minVal {
		return minVal
	}
	if n > maxVal {
		return maxVal
	}
	return n
}
