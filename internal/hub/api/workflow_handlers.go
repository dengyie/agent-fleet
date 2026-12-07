package api

import (
	"errors"
	"net/http"
	"strconv"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/hub/workflow"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func (s *Server) handleListWorkflows(w http.ResponseWriter, r *http.Request) {
	status := strings.TrimSpace(r.URL.Query().Get("status"))
	limit := 50
	if raw := strings.TrimSpace(r.URL.Query().Get("limit")); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n > 0 {
			limit = n
		}
	}
	if limit > 200 {
		limit = 200
	}

	jobs, err := s.store.ListJobs(r.Context(), status, limit)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list workflows")
		return
	}
	if jobs == nil {
		jobs = []store.JobRecord{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"jobs": jobs,
	})
}

func (s *Server) handleCreateWorkflow(w http.ResponseWriter, r *http.Request) {
	if s.workflow == nil {
		writeError(w, http.StatusServiceUnavailable, "workflow_unavailable", "workflow engine is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req workflow.CreateJobRequest
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if strings.TrimSpace(req.CreatedBy) == "" {
		req.CreatedBy = p.User.ID
	}

	job, steps, err := s.workflow.CreateAndStartJob(r.Context(), req)
	if err != nil {
		if job.ID == "" {
			writeError(w, http.StatusBadRequest, "invalid_workflow", err.Error())
			return
		}
		writeError(w, http.StatusBadRequest, "workflow_dispatch_failed", err.Error())
		return
	}
	if steps == nil {
		steps = []store.JobStepRecord{}
	}

	s.recordAudit(r.Context(), r, &p.User, "workflow.create", "job", job.ID, map[string]string{
		"kind":  job.Kind,
		"title": job.Title,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"job":   job,
		"steps": steps,
	})
}

func (s *Server) handleGetWorkflow(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	job, steps, err := s.store.GetJob(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "workflow job not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load workflow job")
		return
	}
	if steps == nil {
		steps = []store.JobStepRecord{}
	}

	arts, err := s.store.ListArtifacts(r.Context(), id, "")
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load workflow artifacts")
		return
	}
	if arts == nil {
		arts = []store.ArtifactRecord{}
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"job":       job,
		"steps":     steps,
		"artifacts": arts,
	})
}

func (s *Server) handleAcceptWorkflow(w http.ResponseWriter, r *http.Request) {
	if s.workflow == nil {
		writeError(w, http.StatusServiceUnavailable, "workflow_unavailable", "workflow engine is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	job, err := s.workflow.AcceptJob(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "workflow job not found")
			return
		}
		writeError(w, http.StatusConflict, "invalid_state", err.Error())
		return
	}

	steps, _ := s.store.ListJobSteps(r.Context(), id)
	if steps == nil {
		steps = []store.JobStepRecord{}
	}

	s.recordAudit(r.Context(), r, &p.User, "workflow.accept", "job", job.ID, nil)
	writeJSON(w, http.StatusOK, map[string]any{
		"job":   job,
		"steps": steps,
	})
}

func (s *Server) handleRejectWorkflow(w http.ResponseWriter, r *http.Request) {
	if s.workflow == nil {
		writeError(w, http.StatusServiceUnavailable, "workflow_unavailable", "workflow engine is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	var req struct {
		Reason string `json:"reason"`
	}
	if err := decodeOptionalJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	job, err := s.workflow.RejectJob(r.Context(), id, req.Reason)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "workflow job not found")
			return
		}
		writeError(w, http.StatusConflict, "invalid_state", err.Error())
		return
	}

	steps, _ := s.store.ListJobSteps(r.Context(), id)
	if steps == nil {
		steps = []store.JobStepRecord{}
	}

	s.recordAudit(r.Context(), r, &p.User, "workflow.reject", "job", job.ID, map[string]string{
		"reason": strings.TrimSpace(req.Reason),
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"job":   job,
		"steps": steps,
	})
}

func (s *Server) handleCancelWorkflow(w http.ResponseWriter, r *http.Request) {
	if s.workflow == nil {
		writeError(w, http.StatusServiceUnavailable, "workflow_unavailable", "workflow engine is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	job, err := s.workflow.CancelJob(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "workflow job not found")
			return
		}
		writeError(w, http.StatusConflict, "invalid_state", err.Error())
		return
	}

	steps, _ := s.store.ListJobSteps(r.Context(), id)
	if steps == nil {
		steps = []store.JobStepRecord{}
	}

	s.recordAudit(r.Context(), r, &p.User, "workflow.cancel", "job", job.ID, nil)
	writeJSON(w, http.StatusOK, map[string]any{
		"job":   job,
		"steps": steps,
	})
}

func (s *Server) handleRetryWorkflow(w http.ResponseWriter, r *http.Request) {
	if s.workflow == nil {
		writeError(w, http.StatusServiceUnavailable, "workflow_unavailable", "workflow engine is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	job, steps, err := s.workflow.RetryJob(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "workflow job not found")
			return
		}
		writeError(w, http.StatusConflict, "invalid_state", err.Error())
		return
	}
	if steps == nil {
		steps = []store.JobStepRecord{}
	}

	s.recordAudit(r.Context(), r, &p.User, "workflow.retry", "job", job.ID, nil)
	writeJSON(w, http.StatusOK, map[string]any{
		"job":   job,
		"steps": steps,
	})
}

func (s *Server) handleGetWorkflowLogs(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if _, _, err := s.store.GetJob(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "workflow job not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load workflow job")
		return
	}

	logs := s.workflow.GetJobStepLogs(id)
	if logs == nil {
		logs = []protocol.WorkflowStepLogPayload{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"job_id": id,
		"logs":   logs,
	})
}
