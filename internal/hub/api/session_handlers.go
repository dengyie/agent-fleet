package api

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

type sendMessageResponse struct {
	Status     string                 `json:"status"`
	CommandID  string                 `json:"command_id,omitempty"`
	QueuedItem *store.PromptQueueItem `json:"queued_item,omitempty"`
}

type hubSessionStartArgs struct {
	protocol.SessionStartArgs
	EnableBidirectionalControl bool `json:"enable_bidirectional_control,omitempty"`
}

type hubSessionSendArgs struct {
	protocol.SessionSendArgs
	EnableBidirectionalControl bool `json:"enable_bidirectional_control,omitempty"`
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

func toSessionDTO(sess store.SessionRecord) store.SessionRecord {
	return sess
}

func (s *Server) handleListSessions(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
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

	sessions, archivedCount, err := s.store.ListSessionsWithOptions(r.Context(), filter, includeArchived)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list sessions")
		return
	}
	dtos := make([]store.SessionRecord, 0, len(sessions))
	for _, sess := range sessions {
		dtos = append(dtos, toSessionDTO(sess))
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"sessions":       dtos,
		"archived_count": archivedCount,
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
		Archived bool `json:"archived"`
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

	dto := toSessionDTO(updated)
	s.broker.Publish("session.updated", dto)
	s.recordAudit(r.Context(), r, &p.User, "session.archive", "session", id, map[string]any{
		"archived": req.Archived,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"session": dto,
	})
}

func (s *Server) handleArchiveSessionsBatch(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		SessionIDs    []string `json:"session_ids"`
		OlderThanDays int      `json:"older_than_days"`
		Engine        string   `json:"engine"`
		Status        string   `json:"status"`
		Archived      *bool    `json:"archived"`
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

	affected, err := s.store.BatchArchiveSessions(r.Context(), cleanIDs, olderThan, engine, status, archived)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to batch archive sessions")
		return
	}

	s.broker.Publish("session.updated", map[string]any{
		"batch_archived": affected,
	})
	s.recordAudit(r.Context(), r, &p.User, "session.archive_batch", "session", "", map[string]any{
		"session_ids":     cleanIDs,
		"older_than_days": req.OlderThanDays,
		"engine":          engine,
		"status":          status,
		"archived":        archived,
		"affected":        affected,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"affected": affected,
	})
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
		Title         string                 `json:"title"`
		Prompt        string                 `json:"prompt"`
		UseWorktree   bool                   `json:"use_worktree"`
		AccountSlot   int                    `json:"account_slot"`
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
	if req.AccountSlot < 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "account_slot must be non-negative")
		return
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
		ID:            uuid.NewString(),
		NodeID:        req.NodeID,
		Source:        source,
		Engine:        req.Engine,
		Project:       req.Project,
		AccountSlot:   req.AccountSlot,
		RotationGroup: req.RotationGroup,
		Model:         req.Model,
		Effort:        req.Effort,
		Mode:          req.Mode,
		Title:         title,
		Status:        status,
		UseWorktree:   req.UseWorktree,
		Capabilities:  deriveSessionCapabilities(req.Engine, &nodeRec),
		CreatedAt:     now,
		UpdatedAt: now,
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

	s.broker.Publish("session.updated", sess)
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
		"session": sess,
	}

	if strings.TrimSpace(req.Prompt) != "" {
		argsBytes, _ := json.Marshal(hubSessionStartArgs{
			SessionStartArgs: protocol.SessionStartArgs{
				SessionID:     sess.ID,
				Engine:        sess.Engine,
				Project:       sess.Project,
				Prompt:        req.Prompt,
				UseWorktree:   sess.UseWorktree,
				AccountSlot:   sess.AccountSlot,
				RotationGroup: sess.RotationGroup,
				Model:         sess.Model,
				Effort:        sess.Effort,
				Mode:          sess.Mode,
				StartSeq:      sess.LastSeq,
			},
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
		s.tryDispatchCommand(r, cmdRec)
		resp["command_id"] = cmdRec.ID
	}

	writeJSON(w, http.StatusOK, resp)
}

func (s *Server) handleGetSession(w http.ResponseWriter, r *http.Request) {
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
	writeJSON(w, http.StatusOK, map[string]any{
		"session": sess,
	})
}

func (s *Server) handleGetSessionEvents(w http.ResponseWriter, r *http.Request) {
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

	q := r.URL.Query()
	limit := 100
	if raw := strings.TrimSpace(q.Get("limit")); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n > 0 {
			limit = n
		}
	}
	if limit > 1000 {
		limit = 1000
	}

	var beforeSeq, afterSeq int64
	if raw := strings.TrimSpace(q.Get("before_seq")); raw != "" {
		beforeSeq, _ = strconv.ParseInt(raw, 10, 64)
	}
	if raw := strings.TrimSpace(q.Get("after_seq")); raw != "" {
		afterSeq, _ = strconv.ParseInt(raw, 10, 64)
	}

	events, hasMore, err := s.store.ListCachedEvents(r.Context(), id, beforeSeq, afterSeq, limit)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to query cached events")
		return
	}

	var coldSource string
	shouldFetchCold := (beforeSeq > 0 && len(events) < limit && sess.NodeID != "" && s.nodeHub.IsOnline(sess.NodeID)) ||
		(beforeSeq == 0 && afterSeq == 0 && len(events) == 0 && sess.NodeID != "" && sess.NativeID != "" && s.nodeHub.IsOnline(sess.NodeID))
	if shouldFetchCold {
		need := limit - len(events)
		coldBefore := beforeSeq
		if len(events) > 0 {
			coldBefore = events[0].Seq
		}
		rpcResp, err := s.nodeHub.CallNode(r.Context(), sess.NodeID, "session.read_history", protocol.ReadHistoryRequest{
			SessionID:   sess.ID,
			NativeID:    sess.NativeID,
			Engine:      sess.Engine,
			AccountSlot: sess.AccountSlot,
			Project:     sess.Project,
			WorkDir:     sess.WorkDir,
			BeforeSeq:   coldBefore,
			Limit:       need,
		}, 10*time.Second)
		if err == nil && rpcResp.OK {
			var hist protocol.ReadHistoryResponse
			if json.Unmarshal(rpcResp.Result, &hist) == nil {
				for i := range hist.Events {
					if hist.Events[i].SessionID == "" {
						hist.Events[i].SessionID = sess.ID
					}
				}
				merged := mergeTranscriptEvents(hist.Events, events)
				if len(hist.Events) > 0 {
					if coldBefore == 0 {
						if cacheErr := s.store.ReplaceSessionEvents(r.Context(), sess.ID, merged); cacheErr != nil {
							s.logger.Warn("failed to replace cold history events", "session_id", sess.ID, "err", cacheErr)
						}
					} else {
						if cacheErr := s.store.AppendCachedEvents(r.Context(), hist.Events); cacheErr != nil {
							s.logger.Warn("failed to cache cold history events", "session_id", sess.ID, "err", cacheErr)
						}
					}
				}
				if coldBefore == 0 && len(hist.Events) > 0 {
					if reloaded, reloadMore, reloadErr := s.store.ListCachedEvents(r.Context(), id, beforeSeq, afterSeq, limit); reloadErr == nil {
						events = reloaded
						hasMore = reloadMore || hist.HasMore
					} else {
						events = merged
						hasMore = hist.HasMore
					}
				} else {
					events = merged
					hasMore = hist.HasMore
				}
				coldSource = "node"
			}
		} else if err != nil {
			s.logger.Warn("cold history rpc failed", "session_id", sess.ID, "node_id", sess.NodeID, "err", err)
		}
	}

	if events == nil {
		events = []protocol.TranscriptEvent{}
	}
	resp := map[string]any{
		"events":   events,
		"has_more": hasMore,
	}
	if coldSource != "" {
		resp["cold_source"] = coldSource
	}
	writeJSON(w, http.StatusOK, resp)
}

func mergeTranscriptEvents(older, newer []protocol.TranscriptEvent) []protocol.TranscriptEvent {
	byKey := make(map[string]protocol.TranscriptEvent, len(older)+len(newer))
	for _, ev := range older {
		key := ev.EventID
		if key == "" {
			key = "seq:" + strconv.FormatInt(ev.Seq, 10)
		}
		byKey[key] = ev
	}
	for _, ev := range newer {
		key := ev.EventID
		if key == "" {
			key = "seq:" + strconv.FormatInt(ev.Seq, 10)
		}
		byKey[key] = ev
	}
	out := make([]protocol.TranscriptEvent, 0, len(byKey))
	for _, ev := range byKey {
		out = append(out, ev)
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].Seq != out[j].Seq {
			return out[i].Seq < out[j].Seq
		}
		return out[i].EmittedAt.Before(out[j].EmittedAt)
	})
	return out
}

func (s *Server) handleSendSessionMessage(w http.ResponseWriter, r *http.Request) {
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
		Text          string `json:"text"`
		ClientToken   string `json:"client_token"`
		AccountSlot   int    `json:"account_slot"`
		RotationGroup string `json:"rotation_group"`
		Model         string `json:"model"`
		Effort        string `json:"effort"`
		Mode          string `json:"mode"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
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
	if req.AccountSlot < 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "account_slot must be non-negative")
		return
	}
	if len([]rune(req.RotationGroup)) > 24 {
		writeError(w, http.StatusBadRequest, "invalid_request", "rotation_group must be at most 24 characters")
		return
	}
	if req.AccountSlot > 0 || req.RotationGroup != "" || req.Model != "" || req.Effort != "" || req.Mode != "" {
		if err := s.store.UpdateSessionRuntimeMeta(r.Context(), sess.ID, req.AccountSlot, req.RotationGroup, req.Model, req.Effort, req.Mode); err != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to update session runtime metadata")
			return
		}
		if refreshed, err := s.store.GetSession(r.Context(), sess.ID); err == nil {
			sess = refreshed
		}
	}
	clientToken := strings.TrimSpace(req.ClientToken)
	if clientToken == "" {
		clientToken = uuid.NewString()
	}

	tokenCacheKey := sess.ID + ":" + clientToken
	s.msgTokenMu.Lock()
	if cached, exists := s.msgTokens[tokenCacheKey]; exists {
		s.msgTokenMu.Unlock()
		writeJSON(w, http.StatusOK, cached)
		return
	}
	s.msgTokenMu.Unlock()

	if sess.Archived {
		if unarchived, unarchErr := s.store.SetSessionArchived(r.Context(), sess.ID, false); unarchErr != nil {
			s.logger.Warn("failed to unarchive session before sending message", "session_id", sess.ID, "err", unarchErr)
		} else {
			sess = unarchived
			s.broker.Publish("session.updated", toSessionDTO(sess))
		}
	}

	if sess.Status == protocol.StatusRunning {
		if sess.NodeID != "" {
			argsBytes, _ := json.Marshal(map[string]any{"text": req.Text})
			cmdRec, created, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
				ClientToken: clientToken,
				NodeID:      sess.NodeID,
				SessionID:   sess.ID,
				Action:      "session.queue",
				Args:        argsBytes,
				Status:      "queued",
				CreatedBy:   p.User.ID,
			})
			if err != nil {
				writeError(w, http.StatusInternalServerError, "internal_error", "failed to record queued message")
				return
			}
			if !created {
				var existingItem store.PromptQueueItem
				if len(cmdRec.Output) > 0 && json.Unmarshal(cmdRec.Output, &existingItem) == nil && existingItem.ID != "" {
					writeJSON(w, http.StatusOK, sendMessageResponse{
						Status:     "queued",
						QueuedItem: &existingItem,
					})
					return
				}
				writeJSON(w, http.StatusOK, sendMessageResponse{
					Status:    commandHTTPStatus(cmdRec.Status),
					CommandID: cmdRec.ID,
				})
				return
			}

			item, err := s.store.EnqueuePrompt(r.Context(), store.PromptQueueItem{
				SessionID: sess.ID,
				Prompt:    req.Text,
				Status:    "queued",
				CreatedBy: p.User.ID,
			})
			if err != nil {
				writeError(w, http.StatusInternalServerError, "internal_error", "failed to enqueue prompt")
				return
			}
			itemBytes, _ := json.Marshal(item)
			_ = s.store.UpdateCommandStatus(r.Context(), cmdRec.ID, "queued", "", "", itemBytes, nil)
			s.broker.Publish("session.updated", sess)
			s.broker.Publish("queue.updated", map[string]any{
				"session_id": sess.ID,
				"item":       item,
			})

			resp := sendMessageResponse{Status: "queued", QueuedItem: &item}
			s.cacheMessageResponse(tokenCacheKey, resp)
			writeJSON(w, http.StatusOK, resp)
			return
		}

		item, err := s.store.EnqueuePrompt(r.Context(), store.PromptQueueItem{
			SessionID: sess.ID,
			Prompt:    req.Text,
			Status:    "queued",
			CreatedBy: p.User.ID,
		})
		if err != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to enqueue prompt")
			return
		}
		s.broker.Publish("session.updated", sess)
		s.broker.Publish("queue.updated", map[string]any{
			"session_id": sess.ID,
			"item":       item,
		})
		resp := sendMessageResponse{Status: "queued", QueuedItem: &item}
		s.cacheMessageResponse(tokenCacheKey, resp)
		writeJSON(w, http.StatusOK, resp)
		return
	}

	if sess.NodeID == "" {
		writeError(w, http.StatusBadRequest, "missing_node", "session has no target node")
		return
	}

	argsBytes, _ := json.Marshal(hubSessionSendArgs{
		SessionSendArgs: protocol.SessionSendArgs{
			SessionID:     sess.ID,
			NativeID:      sess.NativeID,
			Engine:        sess.Engine,
			Project:       sess.Project,
			Text:          req.Text,
			AccountSlot:   sess.AccountSlot,
			RotationGroup: sess.RotationGroup,
			Model:         sess.Model,
			Effort:        sess.Effort,
			Mode:          sess.Mode,
			WorkDir:       sess.WorkDir,
			StartSeq:      sess.LastSeq,
		},
		EnableBidirectionalControl: true,
	})
	cmdRec, created, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
		ClientToken: clientToken,
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.send",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create command")
		return
	}
	if !created {
		if cmdRec.Action == "session.queue" && len(cmdRec.Output) > 0 {
			var existingItem store.PromptQueueItem
			if json.Unmarshal(cmdRec.Output, &existingItem) == nil && existingItem.ID != "" {
				writeJSON(w, http.StatusOK, sendMessageResponse{
					Status:     "queued",
					QueuedItem: &existingItem,
				})
				return
			}
		}
		writeJSON(w, http.StatusOK, sendMessageResponse{
			Status:    commandHTTPStatus(cmdRec.Status),
			CommandID: cmdRec.ID,
		})
		return
	}

	if lastSeq, appendErr := s.appendUserMessageEvent(r.Context(), sess.ID, req.Text); appendErr != nil {
		s.logger.Warn("failed to append user message event", "session_id", sess.ID, "err", appendErr)
	} else {
		sess.LastSeq = lastSeq
	}

	prevStatus := sess.Status
	markedRunning := false
	if s.nodeHub.IsOnline(sess.NodeID) && prevStatus != protocol.StatusRunning {
		if err := s.store.UpdateSessionStatus(r.Context(), sess.ID, protocol.StatusRunning, sess.LastSeq); err == nil {
			markedRunning = true
			if updated, err := s.store.GetSession(r.Context(), sess.ID); err == nil {
				s.broker.Publish("session.updated", updated)
			}
		}
	}

	dispatched := s.tryDispatchCommand(r, cmdRec)
	if !dispatched && markedRunning {
		_ = s.store.UpdateSessionStatus(r.Context(), sess.ID, prevStatus, sess.LastSeq)
		if updated, err := s.store.GetSession(r.Context(), sess.ID); err == nil {
			s.broker.Publish("session.updated", updated)
		}
	}
	statusStr := "queued"
	if dispatched {
		statusStr = "dispatched"
	}
	resp := sendMessageResponse{
		Status:    statusStr,
		CommandID: cmdRec.ID,
	}
	s.cacheMessageResponse(tokenCacheKey, resp)
	writeJSON(w, http.StatusOK, resp)
}

func (s *Server) cacheMessageResponse(key string, resp sendMessageResponse) {
	s.msgTokenMu.Lock()
	if len(s.msgTokens) > 4096 {
		clear(s.msgTokens)
	}
	s.msgTokens[key] = resp
	s.msgTokenMu.Unlock()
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

func (s *Server) tryDispatchCommandCtx(ctx context.Context, cmdRec store.CommandRecord) bool {
	if cmdRec.NodeID == "" || !s.nodeHub.IsOnline(cmdRec.NodeID) {
		s.broker.Publish("command.updated", map[string]any{
			"command_id": cmdRec.ID,
			"session_id": cmdRec.SessionID,
			"node_id":    cmdRec.NodeID,
			"status":     cmdRec.Status,
		})
		return false
	}
	nonce, err := randomHex(16)
	if err != nil {
		return false
	}
	now := time.Now().UTC()
	payload := protocol.CommandPayload{
		CommandID: cmdRec.ID,
		NodeID:    cmdRec.NodeID,
		SessionID: cmdRec.SessionID,
		Action:    cmdRec.Action,
		Args:      cmdRec.Args,
		Nonce:     nonce,
		IssuedAt:  now,
		ExpiresAt: now.Add(5 * time.Minute),
	}
	signedCmd, err := protocol.SignCommand(s.hubPrivKey, payload)
	if err != nil {
		s.logger.Warn("failed to sign command", "command_id", cmdRec.ID, "err", err)
		return false
	}
	if err := s.nodeHub.SendCommand(ctx, cmdRec.NodeID, signedCmd); err != nil {
		s.logger.Warn("failed to send command to node", "command_id", cmdRec.ID, "node_id", cmdRec.NodeID, "err", err)
		return false
	}
	_ = s.store.UpdateCommandStatus(ctx, cmdRec.ID, "dispatched", "", "", nil, nil)
	s.broker.Publish("command.updated", map[string]any{
		"command_id": cmdRec.ID,
		"session_id": cmdRec.SessionID,
		"node_id":    cmdRec.NodeID,
		"status":     "dispatched",
	})
	return true
}

func (s *Server) appendUserMessageEvent(ctx context.Context, sessID, text string) (int64, error) {
	unlock := s.seqLocks.lock(sessID)
	defer unlock()

	sess, err := s.store.GetSession(ctx, sessID)
	if err != nil {
		return 0, err
	}
	nextSeq := sess.LastSeq + 1
	payloadBytes, _ := json.Marshal(map[string]string{"text": text})
	ev := protocol.TranscriptEvent{
		EventID:   uuid.NewString(),
		SessionID: sessID,
		Seq:       nextSeq,
		Kind:      "user_message",
		Payload:   payloadBytes,
		EmittedAt: time.Now().UTC(),
	}
	if err := s.store.AppendCachedEvents(ctx, []protocol.TranscriptEvent{ev}); err != nil {
		return sess.LastSeq, err
	}
	if err := s.store.UpdateSessionStatus(ctx, sessID, sess.Status, ev.Seq); err != nil {
		return sess.LastSeq, err
	}
	s.broker.Publish("session.event", map[string]any{
		"session_id": sessID,
		"event":      ev,
	})
	return ev.Seq, nil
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

	item, ok, err := s.store.PopNextQueuedPrompt(ctx, sessionID)
	if err != nil || !ok {
		return "", false
	}

	if lastSeq, appendErr := s.appendUserMessageEvent(ctx, sess.ID, item.Prompt); appendErr != nil {
		s.logger.Warn("failed to append queued user message event", "session_id", sess.ID, "err", appendErr)
	} else {
		sess.LastSeq = lastSeq
	}

	argsBytes, _ := json.Marshal(hubSessionSendArgs{
		SessionSendArgs: protocol.SessionSendArgs{
			SessionID:     sess.ID,
			NativeID:      sess.NativeID,
			Engine:        sess.Engine,
			Project:       sess.Project,
			Text:          item.Prompt,
			AccountSlot:   sess.AccountSlot,
			RotationGroup: sess.RotationGroup,
			Model:         sess.Model,
			Effort:        sess.Effort,
			Mode:          sess.Mode,
			WorkDir:       sess.WorkDir,
			StartSeq:      sess.LastSeq,
		},
		EnableBidirectionalControl: true,
	})
	cmdRec, _, err := s.store.CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "queue-" + item.ID,
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.send",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   item.CreatedBy,
	})
	if err != nil {
		s.logger.Warn("failed to create queued session.send command", "session_id", sess.ID, "queue_item_id", item.ID, "err", err)
		_ = s.store.UpdatePromptQueueItem(ctx, sess.ID, item.ID, "queued", "", 0)
		return "", false
	}

	if err := s.store.UpdateSessionStatus(ctx, sess.ID, protocol.StatusRunning, sess.LastSeq); err != nil {
		s.logger.Warn("failed to update session running during queue drain", "session_id", sess.ID, "err", err)
		_ = s.store.UpdatePromptQueueItem(ctx, sess.ID, item.ID, "queued", "", 0)
		return "", false
	}
	if updated, err := s.store.GetSession(ctx, sess.ID); err == nil {
		s.broker.Publish("session.updated", updated)
	}

	if !s.tryDispatchCommandCtx(ctx, cmdRec) {
		_ = s.store.UpdateSessionStatus(ctx, sess.ID, protocol.StatusIdle, sess.LastSeq)
		_ = s.store.UpdatePromptQueueItem(ctx, sess.ID, item.ID, "queued", "", 0)
		if updated, err := s.store.GetSession(ctx, sess.ID); err == nil {
			s.broker.Publish("session.updated", updated)
		}
		s.broker.Publish("queue.updated", map[string]any{
			"session_id": sess.ID,
			"item_id":    item.ID,
		})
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
	writeJSON(w, http.StatusOK, map[string]any{
		"events": events,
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

	var decodedOutput any
	if trimmed := strings.TrimSpace(string(cmd.Output)); trimmed != "" && trimmed != "null" {
		var v any
		if json.Unmarshal([]byte(trimmed), &v) == nil {
			decodedOutput = v
		} else {
			decodedOutput = trimmed
		}
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"command":    cmd,
		"id":         cmd.ID,
		"node_id":    cmd.NodeID,
		"session_id": cmd.SessionID,
		"action":     cmd.Action,
		"status":     cmd.Status,
		"error_code": cmd.ErrorCode,
		"message":    cmd.Message,
		"output":     decodedOutput,
	})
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
		writeJSON(w, http.StatusOK, protocol.FSSearchFilesResponse{
			WorkDir:   "",
			Files:     []string{},
			Truncated: false,
		})
		return
	}

	q := r.URL.Query()
	req := protocol.FSSearchFilesRequest{
		WorkDir: sess.WorkDir,
		Query:   strings.TrimSpace(q.Get("q")),
		Limit:   clampQueryInt(q.Get("limit"), 30, 1, 100),
	}
	s.proxyNodeRPC(w, r, sess.NodeID, "fs.search_files", req, 5*time.Second, json.RawMessage(`{"work_dir":"","files":[],"truncated":false}`))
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
		AccountSlot   int    `json:"account_slot"`
		RotationGroup string `json:"rotation_group"`
		Model         string `json:"model"`
		Effort        string `json:"effort"`
		Mode          string `json:"mode"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	req.RotationGroup = strings.TrimSpace(req.RotationGroup)
	req.Model = strings.TrimSpace(req.Model)
	req.Effort = strings.TrimSpace(req.Effort)
	req.Mode = strings.TrimSpace(req.Mode)

	if req.AccountSlot < 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "account_slot must be non-negative")
		return
	}
	if len([]rune(req.RotationGroup)) > 24 {
		writeError(w, http.StatusBadRequest, "invalid_request", "rotation_group must be at most 24 characters")
		return
	}
	if req.AccountSlot == 0 && req.RotationGroup == "" && req.Model == "" && req.Effort == "" && req.Mode == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "at least one runtime field is required")
		return
	}

	if err := s.store.UpdateSessionRuntimeMeta(r.Context(), sess.ID, req.AccountSlot, req.RotationGroup, req.Model, req.Effort, req.Mode); err != nil {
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
	s.recordAudit(r.Context(), r, &p.User, "session.runtime_update", "session", sess.ID, map[string]any{
		"account_slot":   req.AccountSlot,
		"rotation_group": req.RotationGroup,
		"model":          req.Model,
		"effort":         req.Effort,
		"mode":           req.Mode,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"session": dto,
	})
}
