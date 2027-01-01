package api

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"runtime"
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

func (s *Server) handlePinSession(w http.ResponseWriter, r *http.Request) {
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
		Pinned bool `json:"pinned"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	updated, err := s.store.SetSessionPinned(r.Context(), id, req.Pinned)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to update session pin state")
		return
	}

	dto := toSessionDTO(updated)
	s.broker.Publish("session.updated", dto)
	s.recordAudit(r.Context(), r, &p.User, "session.pin", "session", updated.ID, map[string]any{
		"pinned": updated.Pinned,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"session": dto,
	})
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
	var mem runtime.MemStats
	runtime.ReadMemStats(&mem)
	uptimeSec := int64(time.Since(s.startedAt).Seconds())
	if uptimeSec < 0 {
		uptimeSec = 0
	}
	onlineNodes := 0
	if s.nodeHub != nil {
		onlineNodes = len(s.nodeHub.OnlineNodeIDs())
	}
	sseSubscribers := 0
	if s.broker != nil {
		sseSubscribers = s.broker.SubscriberCount()
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"version":     s.buildInfo.Version,
		"commit":      s.buildInfo.Commit,
		"build_date":  s.buildInfo.BuildDate,
		"cache_stats": stats,
		"cache_policy": map[string]any{
			"retention_days":         s.cfg.CacheRetentionDays,
			"max_events_per_session": s.cfg.CacheMaxEventsPerSession,
			"max_bytes":              s.cfg.CacheMaxBytes,
		},
		"runtime": map[string]any{
			"uptime_seconds":   uptimeSec,
			"goroutines":       runtime.NumGoroutine(),
			"heap_alloc_bytes": mem.HeapAlloc,
			"go_version":       runtime.Version(),
			"online_nodes":     onlineNodes,
			"active_terminals": s.activeTerminalCount(),
			"sse_subscribers":  sseSubscribers,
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
