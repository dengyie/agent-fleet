package api

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	hubsession "github.com/dengyie/agent-fleet/internal/hub/session"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

type sendMessageResponse struct {
	Status       string                 `json:"status"`
	OperationID  string                 `json:"operation_id,omitempty"`
	ReceiptState string                 `json:"receipt_state,omitempty"`
	CommandID    string                 `json:"command_id,omitempty"`
	QueueItemID  string                 `json:"queue_item_id,omitempty"`
	QueuedItem   *store.PromptQueueItem `json:"queued_item,omitempty"`
}

type expectedNodeConnContextKey struct{}

func withExpectedNodeConn(ctx context.Context, nc *realtime.NodeConn) context.Context {
	return context.WithValue(ctx, expectedNodeConnContextKey{}, nc)
}

func expectedNodeConn(ctx context.Context) *realtime.NodeConn {
	nc, _ := ctx.Value(expectedNodeConnContextKey{}).(*realtime.NodeConn)
	return nc
}

func capStatusEnabled(entry protocol.EngineCapabilityEntry, dim string, fallback bool) bool {
	ev, exists := entry.Capabilities[dim]
	if !exists {
		return fallback
	}
	switch ev.Status {
	case protocol.CapSupported, protocol.CapPartial:
		return true
	case protocol.CapUnsupported:
		return false
	default:
		return fallback
	}
}

func deriveSessionCapabilities(engine protocol.Engine, node *store.NodeRecord) protocol.SessionCapabilities {
	caps := protocol.SessionCapabilities{
		Send:       true,
		Queue:      true,
		Steer:      true,
		Stop:       true,
		Approve:    true,
		DiffReview: true,
	}
	if node == nil || len(node.Telemetry.EngineCapabilities) == 0 {
		return caps
	}
	entry, ok := node.Telemetry.EngineCapabilities[engine]
	if !ok {
		return caps
	}
	caps.Question = capStatusEnabled(entry, "generic_question", false)
	caps.Plan = capStatusEnabled(entry, "plan_checkpoint", false)
	caps.BackgroundTasks = capStatusEnabled(entry, "subagent_background", false)
	caps.Steer = capStatusEnabled(entry, "active_steer", caps.Steer)
	caps.Approve = capStatusEnabled(entry, "permission_approval", caps.Approve)
	caps.DiffReview = capStatusEnabled(entry, "per_turn_diff", caps.DiffReview)
	caps.Stop = capStatusEnabled(entry, "cancel_interrupt", caps.Stop)
	return caps
}

func (s *Server) handleListSessions(w http.ResponseWriter, r *http.Request) {
	principal, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	q := r.URL.Query()
	paginationValues, hasPagination := q["pagination"]
	if hasPagination && len(paginationValues) != 1 {
		writeError(w, http.StatusBadRequest, "invalid_pagination", "pagination must be supplied once")
		return
	}
	if strings.TrimSpace(q.Get("pagination")) == "cursor" {
		for _, key := range []string{"node_id", "source", "engine", "status", "include_archived"} {
			if _, ok := q[key]; ok {
				writeError(w, http.StatusBadRequest, "unsupported_cursor_filter", "cursor pagination does not accept server-side filters")
				return
			}
		}
		limit := 50
		if raw, ok := q["limit"]; ok {
			if len(raw) != 1 {
				writeError(w, http.StatusBadRequest, "invalid_limit", "limit must be supplied once")
				return
			}
			n, err := strconv.Atoi(strings.TrimSpace(q.Get("limit")))
			if err != nil || n < 1 || n > 200 {
				writeError(w, http.StatusBadRequest, "invalid_limit", "limit must be between 1 and 200")
				return
			}
			limit = n
		}
		if len(q["cursor"]) > 1 || (len(q["cursor"]) == 1 && strings.TrimSpace(q.Get("cursor")) == "") {
			writeError(w, http.StatusBadRequest, "invalid_cursor", "invalid session directory cursor")
			return
		}
		result, err := s.sessions.ListDirectoryCursor(r.Context(), principal, strings.TrimSpace(q.Get("cursor")), limit)
		if err != nil {
			writeSessionCursorError(w, err, "failed to list sessions")
			return
		}
		dtos := make([]SessionDTO, 0, len(result.Sessions))
		var archived int64
		for _, sess := range result.Sessions {
			dtos = append(dtos, toSessionDTO(sess))
			if sess.Archived {
				archived++
			}
		}
		writeJSON(w, http.StatusOK, map[string]any{"sessions": dtos, "archived_count": archived, "has_more": result.HasMore, "next_cursor": result.NextCursor})
		return
	}
	if hasPagination && strings.TrimSpace(q.Get("pagination")) != "" {
		writeError(w, http.StatusBadRequest, "invalid_pagination", "unsupported pagination mode")
		return
	}
	if _, ok := q["cursor"]; ok {
		writeError(w, http.StatusBadRequest, "invalid_cursor", "pagination=cursor is required")
		return
	}
	filter := store.SessionFilter{
		NodeID: strings.TrimSpace(q.Get("node_id")),
		Source: protocol.SessionSource(strings.TrimSpace(q.Get("source"))),
		Engine: protocol.Engine(strings.TrimSpace(q.Get("engine"))),
		Status: protocol.SessionStatus(strings.TrimSpace(q.Get("status"))),
	}
	if limitStr := strings.TrimSpace(q.Get("limit")); limitStr != "" {
		if n, err := strconv.Atoi(limitStr); err == nil && n > 0 {
			filter.Limit = n
		}
	}
	rawInc := strings.TrimSpace(q.Get("include_archived"))
	includeArchived := rawInc == "1" || strings.EqualFold(rawInc, "true")

	page, err := s.sessions.List(r.Context(), principal, hubsession.ListQuery{Filter: filter, IncludeArchived: includeArchived})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list sessions")
		return
	}
	dtos := make([]SessionDTO, 0, len(page.Sessions))
	for _, sess := range page.Sessions {
		dtos = append(dtos, toSessionDTO(sess))
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"sessions":       dtos,
		"archived_count": page.ArchivedCount,
	})
}

func (s *Server) handleArchiveSession(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "session id is required")
		return
	}

	var req struct {
		Archived        bool `json:"archived"`
		CleanupWorktree bool `json:"cleanup_worktree"`
		ForceCleanup    bool `json:"force_cleanup"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	updated, err := s.store.SetSessionArchived(r.Context(), id, req.Archived)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to update session archive state")
		return
	}

	var cleanupResult *protocol.WorktreeCleanupResponse
	if req.Archived && req.CleanupWorktree && updated.UseWorktree && updated.Status != protocol.StatusRunning && strings.TrimSpace(updated.NodeID) != "" {
		res := s.invokeWorktreeCleanup(r.Context(), updated, req.ForceCleanup, 15*time.Second)
		cleanupResult = &res
	}

	dto := toSessionDTO(updated)
	s.broker.Publish("session.updated", dto)
	auditDetail := map[string]any{
		"archived": req.Archived,
	}
	if cleanupResult != nil {
		auditDetail["worktree_cleanup"] = cleanupResult
	}
	s.recordAudit(r.Context(), r, &p.User, "session.archive", "session", id, auditDetail)
	resp := map[string]any{
		"session": dto,
	}
	if cleanupResult != nil {
		resp["worktree_cleanup"] = cleanupResult
	}
	writeJSON(w, http.StatusOK, resp)
}

func (s *Server) invokeWorktreeCleanup(ctx context.Context, sess store.SessionRecord, force bool, timeout time.Duration) protocol.WorktreeCleanupResponse {
	if !s.nodeHub.IsOnline(sess.NodeID) {
		return protocol.WorktreeCleanupResponse{
			Removed: false,
			Message: "target node is offline",
		}
	}
	rpcResp, err := s.nodeHub.CallNode(ctx, sess.NodeID, "session.cleanup_worktree", protocol.WorktreeCleanupRequest{
		SessionID: sess.ID,
		Project:   sess.Project,
		WorkDir:   sess.WorkDir,
		Force:     force,
	}, timeout)
	if err != nil {
		return protocol.WorktreeCleanupResponse{
			Removed: false,
			Message: sanitizePublicText(err.Error(), sess.WorkDir),
		}
	}
	if !rpcResp.OK {
		msg := sanitizePublicText(strings.TrimSpace(rpcResp.Error), sess.WorkDir)
		if msg == "" {
			msg = "worktree cleanup failed"
		}
		return protocol.WorktreeCleanupResponse{
			Removed: false,
			Message: msg,
		}
	}
	var out protocol.WorktreeCleanupResponse
	if len(rpcResp.Result) > 0 {
		if err := json.Unmarshal(rpcResp.Result, &out); err != nil {
			return protocol.WorktreeCleanupResponse{
				Removed: false,
				Message: "invalid worktree cleanup response from node",
			}
		}
	}
	out.Message = sanitizePublicText(out.Message, sess.WorkDir)
	return out
}

func (s *Server) handleCleanupSessionWorktree(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "session id is required")
		return
	}
	sess, err := s.store.GetSession(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}
	if !sess.UseWorktree {
		writeError(w, http.StatusBadRequest, "not_worktree", "session does not use a managed git worktree")
		return
	}
	if sess.Status == protocol.StatusRunning {
		writeError(w, http.StatusConflict, "session_running", "cannot clean up worktree while session is running")
		return
	}
	if strings.TrimSpace(sess.NodeID) == "" {
		writeError(w, http.StatusBadRequest, "missing_node", "session has no target node")
		return
	}
	if !s.nodeHub.IsOnline(sess.NodeID) {
		writeError(w, http.StatusConflict, "node_offline", "target node is offline")
		return
	}

	var req struct {
		Force bool `json:"force"`
	}
	if r.Body != nil {
		raw, err := io.ReadAll(io.LimitReader(r.Body, 4096))
		if err != nil {
			writeError(w, http.StatusBadRequest, "invalid_json", "failed to read request body")
			return
		}
		if len(strings.TrimSpace(string(raw))) > 0 {
			if err := json.Unmarshal(raw, &req); err != nil {
				writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
				return
			}
		}
	}

	rpcResp, err := s.nodeHub.CallNode(r.Context(), sess.NodeID, "session.cleanup_worktree", protocol.WorktreeCleanupRequest{
		SessionID: sess.ID,
		Project:   sess.Project,
		WorkDir:   sess.WorkDir,
		Force:     req.Force,
	}, 20*time.Second)
	if err != nil {
		switch {
		case errors.Is(err, realtime.ErrNodeOffline), errors.Is(err, realtime.ErrNodeClosed):
			writeError(w, http.StatusConflict, "node_offline", "target node is offline")
		case errors.Is(err, realtime.ErrRPCTimeout), errors.Is(err, context.DeadlineExceeded):
			writeError(w, http.StatusGatewayTimeout, "rpc_timeout", "node rpc timed out")
		default:
			writeError(w, http.StatusBadGateway, "rpc_error", sanitizePublicText(err.Error(), sess.WorkDir))
		}
		return
	}
	if !rpcResp.OK {
		msg := sanitizePublicText(strings.TrimSpace(rpcResp.Error), sess.WorkDir)
		if msg == "" {
			msg = "worktree cleanup failed"
		}
		writeError(w, http.StatusBadRequest, "worktree_cleanup_failed", msg)
		return
	}
	var out protocol.WorktreeCleanupResponse
	if len(rpcResp.Result) > 0 {
		if err := json.Unmarshal(rpcResp.Result, &out); err != nil {
			writeError(w, http.StatusBadGateway, "rpc_error", "invalid worktree cleanup response from node")
			return
		}
	}
	out.Message = sanitizePublicText(out.Message, sess.WorkDir)
	if out.Dirty && !out.Removed {
		writeJSON(w, http.StatusConflict, map[string]any{
			"error":            "worktree_dirty",
			"message":          out.Message,
			"worktree_cleanup": out,
		})
		return
	}
	s.recordAudit(r.Context(), r, &p.User, "session.worktree_cleanup", "session", sess.ID, map[string]any{
		"force":            req.Force,
		"worktree_cleanup": out,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"worktree_cleanup": out,
	})
}

func (s *Server) handleArchiveSessionsBatch(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		SessionIDs      []string `json:"session_ids"`
		OlderThanDays   int      `json:"older_than_days"`
		Engine          string   `json:"engine"`
		Status          string   `json:"status"`
		Archived        *bool    `json:"archived"`
		CleanupWorktree bool     `json:"cleanup_worktree"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	cleanIDs := make([]string, 0, len(req.SessionIDs))
	for _, rawID := range req.SessionIDs {
		if trimmed := strings.TrimSpace(rawID); trimmed != "" {
			cleanIDs = append(cleanIDs, trimmed)
		}
	}
	if len(cleanIDs) == 0 && req.OlderThanDays <= 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "either session_ids or older_than_days > 0 is required")
		return
	}

	var olderThan *time.Time
	if req.OlderThanDays > 0 {
		cutoff := time.Now().UTC().Add(-time.Duration(req.OlderThanDays) * 24 * time.Hour)
		olderThan = &cutoff
	}
	archived := true
	if req.Archived != nil {
		archived = *req.Archived
	}
	engine := strings.TrimSpace(req.Engine)
	status := strings.TrimSpace(req.Status)

	var (
		affected              int64
		worktreeCandidates    []store.SessionRecord
		worktreesCleaned      int
		worktreesAlreadyGone  int
		worktreesSkippedDirty int
		worktreesFailed       int
		err                   error
	)
	if archived && req.CleanupWorktree {
		affected, worktreeCandidates, err = s.store.BatchArchiveSessionsReturningWorktrees(r.Context(), cleanIDs, olderThan, engine, status, archived)
	} else {
		affected, err = s.store.BatchArchiveSessions(r.Context(), cleanIDs, olderThan, engine, status, archived)
	}
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to batch archive sessions")
		return
	}

	if archived && req.CleanupWorktree {
		for _, sess := range worktreeCandidates {
			if r.Context().Err() != nil {
				break
			}
			// Batch archive strictly runs with force=false so uncommitted work is never discarded.
			res := s.invokeWorktreeCleanup(r.Context(), sess, false, 10*time.Second)
			switch {
			case res.AlreadyGone:
				worktreesAlreadyGone++
			case res.Removed:
				worktreesCleaned++
			case res.Dirty:
				worktreesSkippedDirty++
			default:
				worktreesFailed++
			}
		}
	}

	s.broker.Publish("session.updated", map[string]any{
		"batch_archived": affected,
	})
	auditDetail := map[string]any{
		"session_ids":     cleanIDs,
		"older_than_days": req.OlderThanDays,
		"engine":          engine,
		"status":          status,
		"archived":        archived,
		"affected":        affected,
	}
	if req.CleanupWorktree {
		auditDetail["cleanup_worktree"] = true
		auditDetail["worktrees_cleaned"] = worktreesCleaned
		auditDetail["worktrees_already_gone"] = worktreesAlreadyGone
		auditDetail["worktrees_skipped_dirty"] = worktreesSkippedDirty
		auditDetail["worktrees_failed"] = worktreesFailed
	}
	s.recordAudit(r.Context(), r, &p.User, "session.archive_batch", "session", "", auditDetail)
	resp := map[string]any{
		"affected": affected,
	}
	if req.CleanupWorktree {
		resp["worktrees_cleaned"] = worktreesCleaned
		resp["worktrees_already_gone"] = worktreesAlreadyGone
		resp["worktrees_skipped_dirty"] = worktreesSkippedDirty
		resp["worktrees_failed"] = worktreesFailed
	}
	writeJSON(w, http.StatusOK, resp)
}

func (s *Server) handleCreateSession(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		NodeID        string                 `json:"node_id"`
		Source        protocol.SessionSource `json:"source"`
		Engine        protocol.Engine        `json:"engine"`
		Project       string                 `json:"project"`
		WorkDir       string                 `json:"work_dir"`
		Title         string                 `json:"title"`
		Prompt        string                 `json:"prompt"`
		UseWorktree   bool                   `json:"use_worktree"`
		AccountSlot   *int                   `json:"account_slot"`
		RotationGroup string                 `json:"rotation_group"`
		Model         string                 `json:"model"`
		Effort        string                 `json:"effort"`
		Mode          string                 `json:"mode"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	req.NodeID = strings.TrimSpace(req.NodeID)
	req.Project = strings.TrimSpace(req.Project)
	req.Title = strings.TrimSpace(req.Title)
	req.RotationGroup = strings.TrimSpace(req.RotationGroup)
	req.Model = strings.TrimSpace(req.Model)
	req.Effort = strings.TrimSpace(req.Effort)
	req.Mode = strings.TrimSpace(req.Mode)
	if req.NodeID == "" || req.Engine == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "node_id and engine are required")
		return
	}
	accountSlot := 0
	accountSlotExplicit := req.AccountSlot != nil
	if req.AccountSlot != nil {
		accountSlot = *req.AccountSlot
	}
	if accountSlot < 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "account_slot must be non-negative")
		return
	}
	if !utf8.ValidString(req.WorkDir) || len(req.WorkDir) > 4096 || strings.IndexFunc(req.WorkDir, unicode.IsControl) >= 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "work_dir must be at most 4096 UTF-8 bytes without control characters")
		return
	}
	req.WorkDir = strings.TrimSpace(req.WorkDir)
	if req.WorkDir != "" {
		// This is a node path: the Hub must not resolve it using its own OS.
		if !strings.HasPrefix(req.WorkDir, "/") && !isWindowsAbsolutePath(req.WorkDir) && !strings.HasPrefix(req.WorkDir, `\\`) {
			writeError(w, http.StatusBadRequest, "invalid_request", "work_dir must be an absolute node path")
			return
		}
		if req.UseWorktree {
			writeError(w, http.StatusBadRequest, "invalid_request", "work_dir and use_worktree cannot be combined")
			return
		}
	}
	if len([]rune(req.RotationGroup)) > 24 {
		writeError(w, http.StatusBadRequest, "invalid_request", "rotation_group must be at most 24 characters")
		return
	}
	nodeRec, err := s.store.GetNode(r.Context(), req.NodeID)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "node_not_found", "target node not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to look up node")
		return
	}

	source := req.Source
	if source == "" {
		source = protocol.SourceNativeAgent
	}
	title := req.Title
	if title == "" {
		if req.Project != "" {
			title = string(req.Engine) + " · " + req.Project
		} else {
			title = string(req.Engine)
		}
	}
	status := protocol.StatusIdle
	if strings.TrimSpace(req.Prompt) != "" {
		status = protocol.StatusRunning
	}

	now := time.Now().UTC()
	sess, err := s.store.UpsertSession(r.Context(), store.SessionRecord{
		ID:                  uuid.NewString(),
		NodeID:              req.NodeID,
		Source:              source,
		Engine:              req.Engine,
		Project:             req.Project,
		WorkDir:             req.WorkDir,
		AccountSlot:         accountSlot,
		AccountSlotExplicit: accountSlotExplicit,
		RotationGroup:       req.RotationGroup,
		Model:               req.Model,
		Effort:              req.Effort,
		Mode:                req.Mode,
		Title:               title,
		Status:              status,
		UseWorktree:         req.UseWorktree,
		Capabilities:        deriveSessionCapabilities(req.Engine, &nodeRec),
		CreatedAt:           now,
		UpdatedAt:           now,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create session")
		return
	}

	if strings.TrimSpace(req.Prompt) != "" {
		if lastSeq, appendErr := s.appendUserMessageEvent(r.Context(), sess.ID, req.Prompt); appendErr != nil {
			s.logger.Warn("failed to cache initial user message event", "session_id", sess.ID, "err", appendErr)
		} else {
			sess.LastSeq = lastSeq
		}
	}

	s.broker.Publish("session.updated", toSessionDTO(sess))
	auditDetail := map[string]any{
		"node_id": sess.NodeID,
		"engine":  sess.Engine,
		"project": sess.Project,
	}
	if req.RotationGroup != "" {
		auditDetail["rotation_group"] = req.RotationGroup
	}
	if req.Model != "" {
		auditDetail["model"] = req.Model
	}
	if req.Effort != "" {
		auditDetail["effort"] = req.Effort
	}
	if req.Mode != "" {
		auditDetail["mode"] = req.Mode
	}
	s.recordAudit(r.Context(), r, &p.User, "session.create", "session", sess.ID, auditDetail)

	resp := map[string]any{
		"session": toSessionDTO(sess),
	}

	if strings.TrimSpace(req.Prompt) != "" {
		argsBytes, _ := json.Marshal(protocol.SessionStartArgs{
			SessionID:                  sess.ID,
			Engine:                     sess.Engine,
			Project:                    sess.Project,
			WorkDir:                    sess.WorkDir,
			Prompt:                     req.Prompt,
			UseWorktree:                sess.UseWorktree,
			AccountSlot:                sess.AccountSlot,
			AccountSlotExplicit:        accountSlotExplicit,
			RotationGroup:              sess.RotationGroup,
			Model:                      sess.Model,
			Effort:                     sess.Effort,
			Mode:                       sess.Mode,
			StartSeq:                   sess.LastSeq,
			EnableBidirectionalControl: true,
		})
		cmdRec, _, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
			ClientToken: uuid.NewString(),
			NodeID:      sess.NodeID,
			SessionID:   sess.ID,
			Action:      "session.start",
			Args:        argsBytes,
			Status:      "pending",
			CreatedBy:   p.User.ID,
		})
		if err != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to create session start command")
			return
		}
		dispatched, dispatchErr := s.tryDispatchCommandDetailed(r.Context(), cmdRec)
		if dispatchErr != nil && errors.Is(dispatchErr, realtime.ErrProtocolCapabilityRequired) {
			// The capability gate rejects before writing any WSS frame. The
			// session was initially projected as running because a prompt was
			// supplied, so close that speculative lifecycle transition and leave
			// the newly created session retryable from idle.
			if err := s.store.UpdateSessionStatus(r.Context(), sess.ID, protocol.StatusIdle, sess.LastSeq); err != nil {
				s.logger.Warn("failed to restore idle session after deterministic dispatch rejection", "session_id", sess.ID, "err", err)
			} else {
				sess.Status = protocol.StatusIdle
				s.broker.Publish("session.updated", toSessionDTO(sess))
				resp["session"] = toSessionDTO(sess)
			}
		} else if !dispatched && dispatchErr == nil {
			now := time.Now().UTC()
			if err := s.store.UpdateCommandStatus(r.Context(), cmdRec.ID, "failed", "node_offline", "target node is offline", nil, &now); err != nil {
				s.logger.Warn("failed to mark offline session.start command failed", "command_id", cmdRec.ID, "err", err)
			}
			if err := s.store.UpdateSessionStatus(r.Context(), sess.ID, protocol.StatusIdle, sess.LastSeq); err != nil {
				s.logger.Warn("failed to restore idle session when target node is offline", "session_id", sess.ID, "err", err)
			} else {
				sess.Status = protocol.StatusIdle
				s.broker.Publish("session.updated", toSessionDTO(sess))
				resp["session"] = toSessionDTO(sess)
			}
		}
		_ = dispatched
		resp["command_id"] = cmdRec.ID
	}

	writeJSON(w, http.StatusOK, resp)
}

func (s *Server) handleGetSession(w http.ResponseWriter, r *http.Request) {
	principal, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	id := strings.TrimSpace(r.PathValue("id"))
	sess, err := s.sessions.Get(r.Context(), principal, id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"session": toSessionDTO(sess),
	})
}

func (s *Server) handleRenameSession(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusNotFound, "not_found", "session not found")
		return
	}

	var req struct {
		Title string `json:"title"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	title := strings.TrimSpace(req.Title)
	if title == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "title is required")
		return
	}
	if len([]rune(title)) > 200 {
		writeError(w, http.StatusBadRequest, "invalid_request", "title must be at most 200 characters")
		return
	}
	for _, ch := range title {
		if ch < 0x20 || ch == 0x7f {
			writeError(w, http.StatusBadRequest, "invalid_request", "title cannot contain control characters")
			return
		}
	}

	existing, err := s.store.GetSession(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	updated, err := s.store.UpdateSessionTitle(r.Context(), id, title)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to rename session")
		return
	}

	dto := toSessionDTO(updated)
	s.broker.Publish("session.updated", dto)
	s.recordAudit(r.Context(), r, &p.User, "session.rename", "session", updated.ID, map[string]any{
		"previous_title": existing.Title,
		"title":          updated.Title,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"session": dto,
	})
}

func (s *Server) handleGetSessionEvents(w http.ResponseWriter, r *http.Request) {
	principal, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	id := strings.TrimSpace(r.PathValue("id"))
	q := r.URL.Query()
	for _, key := range []string{"before_cursor", "after_cursor", "before_seq", "after_seq", "limit"} {
		if values, ok := q[key]; ok && len(values) != 1 {
			code := "invalid_cursor"
			message := "cursor parameter must be supplied once"
			if key == "limit" {
				code, message = "invalid_limit", "limit must be supplied once"
			}
			writeError(w, http.StatusBadRequest, code, message)
			return
		}
	}
	beforeCursor := strings.TrimSpace(q.Get("before_cursor"))
	afterCursor := strings.TrimSpace(q.Get("after_cursor"))
	_, hasBeforeSeq := q["before_seq"]
	_, hasAfterSeq := q["after_seq"]
	if (hasBeforeSeq || hasAfterSeq) && (q.Has("before_cursor") || q.Has("after_cursor")) {
		writeError(w, http.StatusBadRequest, "invalid_cursor", "opaque cursors cannot be mixed with legacy sequence cursors")
		return
	}
	_, hasBeforeCursor := q["before_cursor"]
	_, hasAfterCursor := q["after_cursor"]
	if hasBeforeCursor && beforeCursor == "" || hasAfterCursor && afterCursor == "" {
		writeError(w, http.StatusBadRequest, "invalid_cursor", "cursor must not be empty")
		return
	}
	if beforeCursor != "" && afterCursor != "" {
		writeError(w, http.StatusBadRequest, "invalid_cursor", "before_cursor and after_cursor cannot be combined")
		return
	}
	if beforeCursor != "" || afterCursor != "" || !hasBeforeSeq && !hasAfterSeq {
		limit := 100
		if _, ok := q["limit"]; ok {
			n, err := strconv.Atoi(strings.TrimSpace(q.Get("limit")))
			if err != nil || n < 1 || n > 200 {
				writeError(w, http.StatusBadRequest, "invalid_limit", "limit must be between 1 and 200")
				return
			}
			limit = n
		}
		page, err := s.sessions.CursorEvents(r.Context(), principal, strings.TrimSpace(r.PathValue("id")), hubsession.EventQuery{BeforeCursor: beforeCursor, AfterCursor: afterCursor, CursorMode: true, Limit: limit})
		if err != nil {
			writeSessionCursorError(w, err, "failed to query session events")
			return
		}
		events := page.Events
		if events == nil {
			events = []protocol.TranscriptEvent{}
		}
		response := map[string]any{"events": events, "has_more": page.HasMore, "before_cursor": page.BeforeCursor, "next_after_cursor": page.NextAfterCursor, "live_cursor": page.AfterCursor, "history_gap": page.HistoryGap}
		if page.EarliestCursor != "" {
			response["earliest_cursor"] = page.EarliestCursor
		}
		if page.ColdSource != "" {
			response["cold_source"] = page.ColdSource
		}
		writeJSON(w, http.StatusOK, response)
		return
	}
	limit := 100
	if raw := strings.TrimSpace(q.Get("limit")); raw != "" {
		n, err := strconv.Atoi(raw)
		if err != nil || n < 1 || n > 200 {
			writeError(w, http.StatusBadRequest, "invalid_limit", "limit must be between 1 and 200")
			return
		}
		limit = n
	}
	if hasBeforeSeq && strings.TrimSpace(q.Get("before_seq")) == "" || hasAfterSeq && strings.TrimSpace(q.Get("after_seq")) == "" || hasBeforeSeq && hasAfterSeq {
		writeError(w, http.StatusBadRequest, "invalid_cursor", "provide one non-empty legacy sequence cursor")
		return
	}

	var beforeSeq, afterSeq int64
	if raw := strings.TrimSpace(q.Get("before_seq")); raw != "" {
		parsed, err := strconv.ParseInt(raw, 10, 64)
		if err != nil || parsed < 0 {
			writeError(w, http.StatusBadRequest, "invalid_cursor", "before_seq must be a non-negative integer")
			return
		}
		beforeSeq = parsed
	}
	if raw := strings.TrimSpace(q.Get("after_seq")); raw != "" {
		parsed, err := strconv.ParseInt(raw, 10, 64)
		if err != nil || parsed < 0 {
			writeError(w, http.StatusBadRequest, "invalid_cursor", "after_seq must be a non-negative integer")
			return
		}
		afterSeq = parsed
	}

	page, err := s.sessions.Events(r.Context(), principal, id, hubsession.EventQuery{
		BeforeSeq: beforeSeq, AfterSeq: afterSeq, Limit: limit,
	})
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to query session events")
		return
	}
	events := page.Events
	if events == nil {
		events = []protocol.TranscriptEvent{}
	}
	resp := map[string]any{
		"events":      events,
		"has_more":    page.HasMore,
		"history_gap": page.HistoryGap,
	}
	if page.ColdSource != "" {
		resp["cold_source"] = page.ColdSource
	}
	writeJSON(w, http.StatusOK, resp)
}

func writeSessionCursorError(w http.ResponseWriter, err error, fallback string) {
	switch {
	case errors.Is(err, hubsession.ErrInvalidCursor), errors.Is(err, hubsession.ErrInvalid):
		writeError(w, http.StatusBadRequest, "invalid_cursor", "invalid session cursor")
	case errors.Is(err, hubsession.ErrCursorExpired), errors.Is(err, store.ErrCursorExpired):
		body := map[string]any{"error": "cursor_expired", "message": "session cursor expired; restart from the latest page", "history_gap": true}
		var expired *hubsession.ExpiredCursorError
		if errors.As(err, &expired) && expired.EarliestCursor != "" {
			body["earliest_cursor"] = expired.EarliestCursor
		}
		writeJSON(w, http.StatusGone, body)
	case errors.Is(err, store.ErrNotFound):
		writeError(w, http.StatusNotFound, "not_found", "session not found")
	case errors.Is(err, hubsession.ErrUnauthorized), errors.Is(err, store.ErrOperatorUnauthorized):
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
	default:
		writeError(w, http.StatusInternalServerError, "internal_error", fallback)
	}
}

func (s *Server) handleSendSessionMessage(w http.ResponseWriter, r *http.Request) {
	principal, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		Text          string `json:"text"`
		ClientToken   string `json:"client_token"`
		AccountSlot   *int   `json:"account_slot"`
		RotationGroup string `json:"rotation_group"`
		Model         string `json:"model"`
		Effort        string `json:"effort"`
		Mode          string `json:"mode"`
	}
	if err := decodeSessionMessageJSON(w, r, &req); err != nil {
		if errors.Is(err, errSessionMessagePayloadTooLarge) {
			writeError(w, http.StatusRequestEntityTooLarge, "payload_too_large", "session message request exceeds the allowed size")
		} else {
			writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		}
		return
	}
	if len([]byte(req.Text)) > 256*1024 {
		writeError(w, http.StatusRequestEntityTooLarge, "payload_too_large", "session message text exceeds 256 KiB")
		return
	}
	if !utf8.ValidString(req.Text) {
		writeError(w, http.StatusBadRequest, "invalid_request", "text must be valid UTF-8")
		return
	}
	if strings.TrimSpace(req.Text) == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "text is required")
		return
	}
	req.RotationGroup = strings.TrimSpace(req.RotationGroup)
	req.Model = strings.TrimSpace(req.Model)
	req.Effort = strings.TrimSpace(req.Effort)
	req.Mode = strings.TrimSpace(req.Mode)
	accountSlot := 0
	accountSlotExplicit := req.AccountSlot != nil
	if req.AccountSlot != nil {
		accountSlot = *req.AccountSlot
	}
	if accountSlot < 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "account_slot must be non-negative")
		return
	}
	if len([]rune(req.RotationGroup)) > 24 {
		writeError(w, http.StatusBadRequest, "invalid_request", "rotation_group must be at most 24 characters")
		return
	}

	receipt, err := s.sessions.Append(r.Context(), principal, strings.TrimSpace(r.PathValue("id")), hubsession.AppendRequest{
		Text: req.Text, ClientToken: req.ClientToken, AccountSlot: accountSlot, AccountSlotExplicit: accountSlotExplicit,
		RotationGroup: req.RotationGroup, Model: req.Model, Effort: req.Effort, Mode: req.Mode,
	})
	if err != nil {
		switch {
		case errors.Is(err, store.ErrNativeAccountPinned):
			writeError(w, http.StatusConflict, "session_account_pinned", "native session account cannot be changed")
		case errors.Is(err, store.ErrInvalidClientToken):
			writeError(w, http.StatusBadRequest, "invalid_client_token", "client_token must be 1-128 ASCII characters from [A-Za-z0-9._:-]")
		case errors.Is(err, store.ErrConflict):
			writeError(w, http.StatusConflict, "idempotency_conflict", "client_token is already bound to a different session message")
		case errors.Is(err, hubsession.ErrUnauthorized):
			writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		case errors.Is(err, store.ErrNotFound):
			writeError(w, http.StatusNotFound, "not_found", "session not found")
		case errors.Is(err, hubsession.ErrInvalid):
			writeError(w, http.StatusBadRequest, "invalid_request", "invalid session message request")
		default:
			s.logger.Warn("session message operation failed", "session_id", r.PathValue("id"), "err", err)
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to accept session message")
		}
		return
	}
	writeJSON(w, http.StatusOK, sendMessageResponse{
		Status: receipt.Status, OperationID: receipt.OperationID, ReceiptState: receipt.ReceiptState,
		CommandID: receipt.CommandID, QueueItemID: receipt.QueueItemID, QueuedItem: receipt.QueuedItem,
	})
}

var errSessionMessagePayloadTooLarge = errors.New("session message payload too large")

func decodeSessionMessageJSON(w http.ResponseWriter, r *http.Request, dst any) error {
	if r.Body == nil {
		return errors.New("empty request body")
	}
	const maxBodyBytes = 320 * 1024
	r.Body = http.MaxBytesReader(w, r.Body, maxBodyBytes)
	raw, err := io.ReadAll(r.Body)
	if err != nil {
		var tooLarge *http.MaxBytesError
		if errors.As(err, &tooLarge) {
			return errSessionMessagePayloadTooLarge
		}
		return err
	}
	if len(raw) > maxBodyBytes {
		return errSessionMessagePayloadTooLarge
	}
	if !utf8.Valid(raw) {
		return errors.New("request JSON is not valid UTF-8")
	}
	if err := json.Unmarshal(raw, dst); err != nil {
		return err
	}
	return nil
}

func commandHTTPStatus(dbStatus string) string {
	switch dbStatus {
	case "pending", "queued":
		return "queued"
	default:
		return "dispatched"
	}
}

func (s *Server) tryDispatchCommand(r *http.Request, cmdRec store.CommandRecord) bool {
	return s.tryDispatchCommandCtx(r.Context(), cmdRec)
}

func (s *Server) tryDispatchCommandWithArgs(r *http.Request, cmdRec store.CommandRecord, wireArgs json.RawMessage) bool {
	dispatched, _ := s.tryDispatchCommandDetailedWithArgs(r.Context(), cmdRec, wireArgs)
	return dispatched
}

func (s *Server) tryDispatchCommandCtx(ctx context.Context, cmdRec store.CommandRecord) bool {
	dispatched, _ := s.tryDispatchCommandDetailed(ctx, cmdRec)
	return dispatched
}

func (s *Server) tryDispatchCommandDetailed(ctx context.Context, cmdRec store.CommandRecord) (bool, error) {
	return s.tryDispatchCommandDetailedWithArgs(ctx, cmdRec, nil)
}

func (s *Server) tryDispatchCommandDetailedWithArgs(ctx context.Context, cmdRec store.CommandRecord, wireArgs json.RawMessage) (bool, error) {
	if cmdRec.NodeID == "" || !s.nodeHub.IsOnline(cmdRec.NodeID) {
		s.broker.Publish("command.updated", map[string]any{
			"command_id": cmdRec.ID,
			"session_id": cmdRec.SessionID,
			"node_id":    cmdRec.NodeID,
			"status":     cmdRec.Status,
		})
		return false, nil
	}
	claimed, err := s.store.ClaimSessionMessageDispatch(ctx, cmdRec.ID)
	if err != nil || !claimed {
		return false, err
	}
	nonce, err := randomHex(16)
	if err != nil {
		return false, err
	}
	now := time.Now().UTC()
	payloadArgs := cmdRec.Args
	if len(wireArgs) > 0 {
		payloadArgs = wireArgs
	}
	payload := protocol.CommandPayload{
		CommandID: cmdRec.ID,
		NodeID:    cmdRec.NodeID,
		SessionID: cmdRec.SessionID,
		Action:    cmdRec.Action,
		Args:      payloadArgs,
		Nonce:     nonce,
		IssuedAt:  now,
		ExpiresAt: now.Add(5 * time.Minute),
	}
	signedCmd, err := protocol.SignCommand(s.hubPrivKey, payload)
	if err != nil {
		s.logger.Warn("failed to sign command", "command_id", cmdRec.ID, "err", err)
		return false, err
	}
	var sendErr error
	if expected := expectedNodeConn(ctx); expected != nil {
		sendErr = s.nodeHub.SendCommandOnConnection(ctx, cmdRec.NodeID, expected, signedCmd)
	} else {
		sendErr = s.nodeHub.SendCommand(ctx, cmdRec.NodeID, signedCmd)
	}
	if err := sendErr; err != nil {
		s.logger.Warn("failed to send command to node", "command_id", cmdRec.ID, "node_id", cmdRec.NodeID, "err", err)
		if errors.Is(err, realtime.ErrNodeConnectionReplaced) {
			rollback := s.store.RollbackSessionMessageDispatchClaim
			if cmdRec.Action == "session.answer" {
				rollback = s.store.RollbackSessionAnswerDispatchClaim
			}
			if rolledBack, rollbackErr := rollback(context.WithoutCancel(ctx), cmdRec.ID); rollbackErr != nil {
				return false, rollbackErr
			} else if rolledBack {
				return false, err
			}
		}
		if errors.Is(err, realtime.ErrProtocolCapabilityRequired) {
			message := "node must support " + protocol.CapabilitySessionAccountSlotPresence + " for explicit AGY account_slot 0"
			if rejectErr := s.store.RejectCommandDispatch(context.WithoutCancel(ctx), cmdRec.ID, "node_capability_required", message); rejectErr != nil {
				return false, rejectErr
			}
			if current, getErr := s.store.GetCommand(context.WithoutCancel(ctx), cmdRec.ID); getErr == nil {
				s.broker.Publish("command.updated", map[string]any{
					"command_id": current.ID, "session_id": current.SessionID, "node_id": current.NodeID,
					"status": current.Status, "error_code": current.ErrorCode, "message": current.Message,
				})
			}
		}
		return false, err
	}
	if err := s.store.UpdateCommandStatus(context.WithoutCancel(ctx), cmdRec.ID, "dispatched", "", "", nil, nil); err != nil {
		return false, err
	}
	current, err := s.store.GetCommand(context.WithoutCancel(ctx), cmdRec.ID)
	if err != nil {
		return false, err
	}
	s.broker.Publish("command.updated", map[string]any{
		"command_id": cmdRec.ID,
		"session_id": cmdRec.SessionID,
		"node_id":    cmdRec.NodeID,
		"status":     current.Status,
	})
	return true, nil
}

func (s *Server) appendUserMessageEvent(ctx context.Context, sessID, text string) (int64, error) {
	return s.sessions.AppendUserMessageEvent(ctx, sessID, text)
}

func (s *Server) drainPromptQueue(ctx context.Context, sessionID string) {
	_, _ = s.drainPromptQueueOnce(ctx, sessionID)
}

func (s *Server) drainPromptQueueOnce(ctx context.Context, sessionID string) (string, bool) {
	unlock := s.drainLocks.lock(sessionID)
	defer unlock()

	sess, err := s.store.GetSession(ctx, sessionID)
	if err != nil {
		return "", false
	}
	if sess.Status != protocol.StatusIdle || sess.NodeID == "" || !s.nodeHub.IsOnline(sess.NodeID) {
		return "", false
	}

	item, ok, rejected, err := s.store.PopNextQueuedPromptWithRejected(ctx, sessionID)
	if err != nil {
		return "", false
	}
	for _, rejectedItem := range rejected {
		s.broker.Publish("queue.updated", map[string]any{
			"session_id": sessionID,
			"item":       rejectedItem,
		})
	}
	if !ok {
		return "", false
	}
	if item.OperationID == "" && sess.Engine == protocol.EngineAGY && sess.AccountSlot == 0 && sess.AccountSlotExplicit &&
		!s.nodeHub.SupportsProtocolCapability(sess.NodeID, protocol.CapabilitySessionAccountSlotPresence) {
		// Legacy queue rows do not carry frozen execution options. Restore the
		// row after popping it so an old daemon never receives an ambiguous
		// explicit slot-zero command. Durable session-message rows are gated by
		// their command's frozen options in the dispatch path below.
		if restoreErr := s.store.UpdatePromptQueueItem(context.WithoutCancel(ctx), sess.ID, item.ID, "queued", "", 0); restoreErr != nil {
			s.logger.Warn("failed to restore legacy queue item after capability gate", "queue_item_id", item.ID, "err", restoreErr)
		}
		return "", false
	}

	if item.OperationID == "" {
		if lastSeq, appendErr := s.appendUserMessageEvent(ctx, sess.ID, item.Prompt); appendErr == nil {
			sess.LastSeq = lastSeq
		} else {
			s.logger.Warn("failed to append queued user message event", "session_id", sess.ID, "err", appendErr)
		}
	}

	argsBytes, _ := json.Marshal(protocol.SessionSendArgs{
		SessionID:                  sess.ID,
		NativeID:                   sess.NativeID,
		Engine:                     sess.Engine,
		Project:                    sess.Project,
		Text:                       item.Prompt,
		AccountSlot:                sess.AccountSlot,
		AccountSlotExplicit:        sess.AccountSlotExplicit,
		RotationGroup:              sess.RotationGroup,
		Model:                      sess.Model,
		Effort:                     sess.Effort,
		Mode:                       sess.Mode,
		WorkDir:                    sess.WorkDir,
		StartSeq:                   sess.LastSeq,
		EnableBidirectionalControl: true,
	})
	clientToken := "queue-" + item.ID
	if item.OperationID != "" {
		clientToken = "session-op:" + item.OperationID
	}
	command := store.CommandRecord{
		ID:          uuid.NewString(),
		ClientToken: clientToken,
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.send",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   item.CreatedBy,
	}
	var cmdRec store.CommandRecord
	if item.OperationID != "" {
		if item.Command == nil {
			return "", false
		}
		cmdRec = *item.Command
	} else {
		cmdRec, _, err = s.store.CreateOrGetCommand(ctx, command)
	}
	if err != nil {
		s.logger.Warn("failed to create queued session.send command", "session_id", sess.ID, "queue_item_id", item.ID, "err", err)
		_ = s.store.UpdatePromptQueueItem(ctx, sess.ID, item.ID, "queued", "", 0)
		return "", false
	}

	if item.OperationID == "" {
		if err := s.store.UpdateSessionStatus(ctx, sess.ID, protocol.StatusRunning, sess.LastSeq); err != nil {
			s.logger.Warn("failed to update session running during legacy queue drain", "session_id", sess.ID, "err", err)
			_ = s.store.UpdatePromptQueueItem(ctx, sess.ID, item.ID, "queued", "", 0)
			return "", false
		}
	}
	if updated, err := s.store.GetSession(ctx, sess.ID); err == nil {
		s.broker.Publish("session.updated", toSessionDTO(updated))
	}

	dispatched, dispatchErr := s.tryDispatchCommandDetailed(ctx, cmdRec)
	if dispatchErr != nil {
		if errors.Is(dispatchErr, realtime.ErrProtocolCapabilityRequired) {
			if item.OperationID == "" {
				if err := s.store.UpdatePromptQueueItem(context.WithoutCancel(ctx), sess.ID, item.ID, "failed", "", 0); err != nil {
					s.logger.Warn("failed to preserve rejected legacy queue prompt", "queue_item_id", item.ID, "err", err)
				}
			}
			idleCtx := context.WithoutCancel(ctx)
			if err := s.store.UpdateSessionStatus(idleCtx, sess.ID, protocol.StatusIdle, sess.LastSeq); err != nil {
				s.logger.Warn("failed to restore idle session after capability rejection", "session_id", sess.ID, "err", err)
			} else if updated, getErr := s.store.GetSession(idleCtx, sess.ID); getErr == nil {
				s.broker.Publish("session.updated", toSessionDTO(updated))
			}
			// The rejected command was deliberately never written to the node, so
			// no command_result or stream-idle event will trigger the next drain.
			// Start another drain after this invocation releases its per-session
			// lock so later durable queue entries cannot starve behind this one.
			go s.drainPromptQueue(idleCtx, sess.ID)
			return "", false
		}
		if item.OperationID != "" {
			if err := s.store.SetSessionMessageReceiptState(context.WithoutCancel(ctx), item.OperationID, "dispatch_unknown"); err != nil {
				s.logger.Warn("failed to preserve ambiguous operation receipt", "operation_id", item.OperationID, "err", err)
			}
		} else if err := s.store.UpdatePromptQueueItem(context.WithoutCancel(ctx), sess.ID, item.ID, "dispatch_unknown", "", 0); err != nil {
			s.logger.Warn("failed to preserve ambiguous legacy queue status", "queue_item_id", item.ID, "err", err)
		}
		return "", false
	}
	if !dispatched {
		if currentCmd, getErr := s.store.GetCommand(ctx, cmdRec.ID); getErr == nil && currentCmd.Status != "pending" {
			// Another caller (e.g. reconnect replay) already claimed or progressed this command.
			// Do not clobber the active session back to idle.
			return item.ID, true
		}
		if err := s.store.UpdateSessionStatus(ctx, sess.ID, protocol.StatusIdle, sess.LastSeq); err != nil {
			s.logger.Warn("failed to restore idle session after confirmed pre-send failure", "session_id", sess.ID, "err", err)
		}
		if err := s.store.UpdatePromptQueueItem(ctx, sess.ID, item.ID, "queued", "", 0); err != nil {
			s.logger.Warn("failed to restore queued prompt after confirmed pre-send failure", "queue_item_id", item.ID, "err", err)
		}
		return "", false
	}

	s.broker.Publish("queue.updated", map[string]any{
		"session_id": sess.ID,
		"item":       item,
	})
	return item.ID, true
}

func (s *Server) handleListQueue(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if _, err := s.store.GetSession(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	items, err := s.store.ListPromptQueue(r.Context(), id)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list prompt queue")
		return
	}
	if items == nil {
		items = []store.PromptQueueItem{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"items": items,
	})
}

func (s *Server) handleEnqueuePrompt(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if _, err := s.store.GetSession(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	var req struct {
		Prompt   string `json:"prompt"`
		Position int    `json:"position"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if strings.TrimSpace(req.Prompt) == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "prompt is required")
		return
	}

	item, err := s.store.EnqueuePrompt(r.Context(), store.PromptQueueItem{
		SessionID: id,
		Position:  req.Position,
		Prompt:    req.Prompt,
		Status:    "queued",
		CreatedBy: p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to enqueue prompt")
		return
	}

	s.broker.Publish("queue.updated", map[string]any{
		"session_id": id,
		"item":       item,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"item": item,
	})
}

func (s *Server) handleUpdateQueueItem(w http.ResponseWriter, r *http.Request) {
	sessionID := strings.TrimSpace(r.PathValue("id"))
	itemID := strings.TrimSpace(r.PathValue("itemId"))
	if _, err := s.store.GetSession(r.Context(), sessionID); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	var req struct {
		Status   string `json:"status"`
		Prompt   string `json:"prompt"`
		Position int    `json:"position"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	if err := s.store.UpdatePromptQueueItem(r.Context(), sessionID, itemID, strings.TrimSpace(req.Status), req.Prompt, req.Position); err != nil {
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "queue_item_conflict", "accepted message cannot be modified or requeued")
			return
		}
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "queue item not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to update queue item")
		return
	}

	s.broker.Publish("queue.updated", map[string]any{
		"session_id": sessionID,
		"item_id":    itemID,
	})
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleDeleteQueueItem(w http.ResponseWriter, r *http.Request) {
	sessionID := strings.TrimSpace(r.PathValue("id"))
	itemID := strings.TrimSpace(r.PathValue("itemId"))
	if _, err := s.store.GetSession(r.Context(), sessionID); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	if err := s.store.DeletePromptQueueItem(r.Context(), sessionID, itemID); err != nil {
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "queue_item_conflict", "accepted message can no longer be cancelled")
			return
		}
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "queue_item_conflict", "accepted message cannot be modified or requeued")
			return
		}
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "queue item not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to delete queue item")
		return
	}

	s.broker.Publish("queue.updated", map[string]any{
		"session_id": sessionID,
		"item_id":    itemID,
		"deleted":    true,
	})
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleStopSession(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	sess, err := s.store.GetSession(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	s.clearPendingApprovals(sess.ID)
	s.clearPendingQuestions(sess.ID)
	if sess.NodeID == "" {
		_ = s.store.UpdateSessionStatus(r.Context(), sess.ID, protocol.StatusIdle, sess.LastSeq)
		writeJSON(w, http.StatusOK, map[string]any{"ok": true})
		return
	}

	argsBytes, _ := json.Marshal(map[string]any{
		"session_id": sess.ID,
		"native_id":  sess.NativeID,
		"engine":     sess.Engine,
	})
	cmdRec, _, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
		ClientToken: uuid.NewString(),
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.stop",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create stop command")
		return
	}

	s.tryDispatchCommand(r, cmdRec)
	s.recordAudit(r.Context(), r, &p.User, "session.stop", "session", sess.ID, map[string]string{
		"command_id": cmdRec.ID,
	})

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":         true,
		"command_id": cmdRec.ID,
	})
}

func (s *Server) handleSearchSessions(w http.ResponseWriter, r *http.Request) {
	q := strings.TrimSpace(r.URL.Query().Get("q"))
	limit := 50
	if raw := strings.TrimSpace(r.URL.Query().Get("limit")); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n > 0 {
			limit = n
		}
	}

	events, err := s.store.SearchCachedEvents(r.Context(), q, limit)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to search cached events")
		return
	}
	if events == nil {
		events = []protocol.TranscriptEvent{}
	}
	cleanEvents := make([]protocol.TranscriptEvent, 0, len(events))
	matchedSessions := make([]SessionDTO, 0)
	seenMatchedSessions := make(map[string]struct{})
	sessionCache := make(map[string]store.SessionRecord)
	for _, event := range events {
		sess, ok := sessionCache[event.SessionID]
		if !ok {
			var loadErr error
			sess, loadErr = s.store.GetSession(r.Context(), event.SessionID)
			if loadErr != nil {
				continue
			}
			sessionCache[event.SessionID] = sess
		}
		if clean, keep := sanitizeTranscriptEvent(sess, event); keep {
			cleanEvents = append(cleanEvents, clean)
			if _, seen := seenMatchedSessions[sess.ID]; !seen {
				seenMatchedSessions[sess.ID] = struct{}{}
				matchedSessions = append(matchedSessions, toSessionDTO(sess))
			}
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"events":   cleanEvents,
		"sessions": matchedSessions,
	})
}

func (s *Server) handleSystemInfo(w http.ResponseWriter, r *http.Request) {
	stats, err := s.store.CacheStats(r.Context())
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to query cache stats")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"version":     s.buildInfo.Version,
		"commit":      s.buildInfo.Commit,
		"cache_stats": stats,
		"cache_policy": map[string]any{
			"retention_days":         s.cfg.CacheRetentionDays,
			"max_events_per_session": s.cfg.CacheMaxEventsPerSession,
			"max_bytes":              s.cfg.CacheMaxBytes,
		},
	})
}

func (s *Server) handleGetCommand(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "command id is required")
		return
	}
	cmd, err := s.store.GetCommand(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "command not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load command")
		return
	}

	var session *store.SessionRecord
	if cmd.SessionID != "" {
		if loaded, loadErr := s.store.GetSession(r.Context(), cmd.SessionID); loadErr == nil {
			session = &loaded
		}
	}
	writeJSON(w, http.StatusOK, toCommandDTO(cmd, session))
}

func (s *Server) handleSearchSessionFiles(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	sess, err := s.store.GetSession(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}
	if strings.TrimSpace(sess.NodeID) == "" {
		writeError(w, http.StatusBadRequest, "missing_node", "session has no target node")
		return
	}
	if strings.TrimSpace(sess.WorkDir) == "" {
		writeJSON(w, http.StatusOK, map[string]any{
			"files":     []string{},
			"truncated": false,
		})
		return
	}

	q := r.URL.Query()
	req := protocol.FSSearchFilesRequest{
		WorkDir: sess.WorkDir,
		Query:   strings.TrimSpace(q.Get("q")),
		Limit:   clampQueryInt(q.Get("limit"), 30, 1, 100),
	}
	rpcResp, rpcErr := s.nodeHub.CallNode(r.Context(), sess.NodeID, "fs.search_files", req, 5*time.Second)
	if rpcErr != nil {
		switch {
		case errors.Is(rpcErr, realtime.ErrNodeOffline):
			writeError(w, http.StatusServiceUnavailable, "node_offline", "target node is offline")
		case errors.Is(rpcErr, realtime.ErrRPCTimeout), errors.Is(rpcErr, context.DeadlineExceeded):
			writeError(w, http.StatusGatewayTimeout, "rpc_timeout", "node rpc timed out")
		default:
			writeError(w, http.StatusBadGateway, "rpc_error", "file search failed")
		}
		return
	}
	if !rpcResp.OK {
		writeError(w, http.StatusBadGateway, "rpc_error", "file search failed")
		return
	}
	var result protocol.FSSearchFilesResponse
	if err := json.Unmarshal(rpcResp.Result, &result); err != nil {
		writeError(w, http.StatusBadGateway, "rpc_error", "file search failed")
		return
	}
	files := make([]string, 0, len(result.Files))
	for _, file := range result.Files {
		clean := sanitizePublicText(file, sess.WorkDir)
		if clean != "" && clean != localPathRedacted && !isNodeAbsolutePath(clean) {
			files = append(files, clean)
		}
	}
	writeJSON(w, http.StatusOK, map[string]any{"files": files, "truncated": result.Truncated})
}

func (s *Server) handleSteerSession(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	sess, err := s.store.GetSession(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}
	if sess.NodeID == "" {
		writeError(w, http.StatusBadRequest, "missing_node", "session has no target node")
		return
	}

	var req struct {
		Text        string `json:"text"`
		ClientToken string `json:"client_token"`
		Mode        string `json:"mode"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	req.Text = strings.TrimSpace(req.Text)
	req.ClientToken = strings.TrimSpace(req.ClientToken)
	req.Mode = strings.ToLower(strings.TrimSpace(req.Mode))
	if req.Text == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "text is required")
		return
	}
	if req.Mode == "" {
		req.Mode = "auto"
	}
	switch req.Mode {
	case "auto", "live_stdin", "queue_fallback":
	default:
		writeError(w, http.StatusBadRequest, "invalid_request", "mode must be 'auto', 'live_stdin', or 'queue_fallback'")
		return
	}

	if sess.Status != protocol.StatusRunning {
		writeError(w, http.StatusConflict, "session_not_running", "session is not currently running")
		return
	}

	clientToken := req.ClientToken
	if clientToken == "" {
		clientToken = uuid.NewString()
	}

	cmdID := uuid.NewString()
	argsBytes, err := json.Marshal(protocol.SessionSteerArgs{
		SessionID: sess.ID,
		CommandID: cmdID,
		Text:      req.Text,
		Mode:      req.Mode,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to encode steer command args")
		return
	}

	cmdRec, created, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
		ID:          cmdID,
		ClientToken: clientToken,
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.steer",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create steer command")
		return
	}
	if !created {
		if cmdRec.Status == "queued" && len(cmdRec.Output) > 0 {
			var existingItem store.PromptQueueItem
			if json.Unmarshal(cmdRec.Output, &existingItem) == nil && existingItem.ID != "" {
				writeJSON(w, http.StatusOK, map[string]any{
					"status":      "queued_priority",
					"command_id":  cmdRec.ID,
					"queued_item": existingItem,
				})
				return
			}
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"status":     "dispatched",
			"command_id": cmdRec.ID,
		})
		return
	}

	enqueueFallback := func() {
		item, enqErr := s.store.EnqueuePrompt(r.Context(), store.PromptQueueItem{
			SessionID: sess.ID,
			Position:  1,
			Prompt:    req.Text,
			Status:    "queued",
			CreatedBy: p.User.ID,
		})
		if enqErr != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to enqueue priority steer prompt")
			return
		}
		itemBytes, _ := json.Marshal(item)
		_ = s.store.UpdateCommandStatus(r.Context(), cmdRec.ID, "queued", "", "", itemBytes, nil)
		s.broker.Publish("queue.updated", map[string]any{
			"session_id": sess.ID,
			"item":       item,
		})
		s.recordAudit(r.Context(), r, &p.User, "session.steer", "session", sess.ID, map[string]any{
			"command_id":    cmdRec.ID,
			"mode":          req.Mode,
			"status":        "queued_priority",
			"queue_item_id": item.ID,
		})
		writeJSON(w, http.StatusOK, map[string]any{
			"status":      "queued_priority",
			"command_id":  cmdRec.ID,
			"queued_item": item,
		})
	}

	if req.Mode == "queue_fallback" || !s.nodeHub.IsOnline(sess.NodeID) {
		enqueueFallback()
		return
	}

	if !s.tryDispatchCommand(r, cmdRec) {
		enqueueFallback()
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "session.steer", "session", sess.ID, map[string]any{
		"command_id": cmdRec.ID,
		"mode":       req.Mode,
		"status":     "dispatched",
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"status":     "dispatched",
		"command_id": cmdRec.ID,
	})
}

func (s *Server) handleUpdateSessionRuntime(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	sess, err := s.store.GetSession(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	var req struct {
		AccountSlot   *int    `json:"account_slot"`
		RotationGroup *string `json:"rotation_group"`
		Model         *string `json:"model"`
		Effort        *string `json:"effort"`
		Mode          *string `json:"mode"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if req.RotationGroup != nil {
		trimmed := strings.TrimSpace(*req.RotationGroup)
		req.RotationGroup = &trimmed
	}
	if req.Model != nil {
		trimmed := strings.TrimSpace(*req.Model)
		req.Model = &trimmed
	}
	if req.Effort != nil {
		trimmed := strings.TrimSpace(*req.Effort)
		req.Effort = &trimmed
	}
	if req.Mode != nil {
		trimmed := strings.TrimSpace(*req.Mode)
		req.Mode = &trimmed
	}

	accountSlot := 0
	accountSlotExplicit := req.AccountSlot != nil
	if req.AccountSlot != nil {
		accountSlot = *req.AccountSlot
	}
	if accountSlot < 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "account_slot must be non-negative")
		return
	}
	if req.RotationGroup != nil && len([]rune(*req.RotationGroup)) > 24 {
		writeError(w, http.StatusBadRequest, "invalid_request", "rotation_group must be at most 24 characters")
		return
	}
	if !accountSlotExplicit && req.RotationGroup == nil && req.Model == nil && req.Effort == nil && req.Mode == nil {
		writeError(w, http.StatusBadRequest, "invalid_request", "at least one runtime field is required")
		return
	}

	patch := store.SessionRuntimePatch{
		AccountSlot:         req.AccountSlot,
		AccountSlotExplicit: accountSlotExplicit,
		RotationGroup:       req.RotationGroup,
		Model:               req.Model,
		Effort:              req.Effort,
		Mode:                req.Mode,
	}
	if err := s.store.PatchSessionRuntimeMeta(r.Context(), sess.ID, patch); err != nil {
		if errors.Is(err, store.ErrNativeAccountPinned) {
			writeError(w, http.StatusConflict, "session_account_pinned", "native session account cannot be changed")
			return
		}
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to update session runtime metadata")
		return
	}

	refreshed, err := s.store.GetSession(r.Context(), sess.ID)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to reload updated session")
		return
	}
	dto := toSessionDTO(refreshed)
	s.broker.Publish("session.updated", dto)
	auditDetail := map[string]any{}
	if req.AccountSlot != nil {
		auditDetail["account_slot"] = accountSlot
	}
	if req.RotationGroup != nil {
		auditDetail["rotation_group"] = *req.RotationGroup
	}
	if req.Model != nil {
		auditDetail["model"] = *req.Model
	}
	if req.Effort != nil {
		auditDetail["effort"] = *req.Effort
	}
	if req.Mode != nil {
		auditDetail["mode"] = *req.Mode
	}
	s.recordAudit(r.Context(), r, &p.User, "session.runtime_update", "session", sess.ID, auditDetail)
	writeJSON(w, http.StatusOK, map[string]any{
		"session": dto,
	})
}
