package api

import (
	"errors"
	"io"
	"mime"
	"net/http"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/artifacts"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
)

const artifactMultipartOverhead = 1 << 20 // 1 MiB for multipart headers/fields

func (s *Server) handleListArtifacts(w http.ResponseWriter, r *http.Request) {
	jobID := strings.TrimSpace(r.URL.Query().Get("job_id"))
	sessionID := strings.TrimSpace(r.URL.Query().Get("session_id"))

	arts, err := s.store.ListArtifacts(r.Context(), jobID, sessionID)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list artifacts")
		return
	}
	if arts == nil {
		arts = []store.ArtifactRecord{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"artifacts": arts,
	})
}

func (s *Server) handleUploadArtifact(w http.ResponseWriter, r *http.Request) {
	if s.artifacts == nil {
		writeError(w, http.StatusServiceUnavailable, "artifacts_unavailable", "artifact store is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	r.Body = http.MaxBytesReader(w, r.Body, artifacts.DefaultMaxBytes+artifactMultipartOverhead)
	if err := r.ParseMultipartForm(4 << 20); err != nil {
		var maxErr *http.MaxBytesError
		if errors.As(err, &maxErr) {
			writeError(w, http.StatusRequestEntityTooLarge, "too_large", "artifact exceeds maximum upload size")
			return
		}
		writeError(w, http.StatusBadRequest, "invalid_multipart", "invalid multipart upload payload")
		return
	}
	if r.MultipartForm != nil {
		defer r.MultipartForm.RemoveAll()
	}

	file, header, err := r.FormFile("file")
	if err != nil {
		var maxErr *http.MaxBytesError
		if errors.As(err, &maxErr) {
			writeError(w, http.StatusRequestEntityTooLarge, "too_large", "artifact exceeds maximum upload size")
			return
		}
		writeError(w, http.StatusBadRequest, "invalid_request", "multipart field 'file' is required")
		return
	}
	defer file.Close()

	name := strings.TrimSpace(r.FormValue("name"))
	if name == "" && header != nil {
		name = filepath.Base(strings.TrimSpace(header.Filename))
	}
	if name == "" || name == "." || name == "/" || name == `\` {
		name = "artifact.bin"
	}

	jobID := strings.TrimSpace(r.FormValue("job_id"))
	sessionID := strings.TrimSpace(r.FormValue("session_id"))
	if jobID != "" {
		if _, _, err := s.store.GetJob(r.Context(), jobID); err != nil {
			if errors.Is(err, store.ErrNotFound) {
				writeError(w, http.StatusNotFound, "not_found", "target workflow job not found")
				return
			}
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to verify target workflow job")
			return
		}
	}
	if sessionID != "" {
		if _, err := s.store.GetSession(r.Context(), sessionID); err != nil {
			if errors.Is(err, store.ErrNotFound) {
				writeError(w, http.StatusNotFound, "not_found", "target session not found")
				return
			}
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to verify target session")
			return
		}
	}

	var mimeType string
	if header != nil {
		mimeType = strings.TrimSpace(header.Header.Get("Content-Type"))
	}
	if mimeType == "" {
		mimeType = mime.TypeByExtension(filepath.Ext(name))
	}
	if mimeType == "" {
		mimeType = "application/octet-stream"
	}

	var ttl time.Duration
	if rawTTL := strings.TrimSpace(r.FormValue("ttl_seconds")); rawTTL != "" {
		if secs, convErr := strconv.ParseInt(rawTTL, 10, 64); convErr == nil && secs > 0 {
			ttl = time.Duration(secs) * time.Second
		}
	}

	rec, err := s.artifacts.Put(r.Context(), name, mimeType, jobID, sessionID, file, ttl)
	if err != nil {
		if errors.Is(err, artifacts.ErrTooLarge) {
			writeError(w, http.StatusRequestEntityTooLarge, "too_large", err.Error())
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to store artifact")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "artifact.upload", "artifact", rec.ID, map[string]any{
		"name":       rec.Name,
		"size_bytes": rec.SizeBytes,
		"job_id":     rec.JobID,
		"session_id": rec.SessionID,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"artifact": rec,
	})
}

func (s *Server) handlePreviewArtifact(w http.ResponseWriter, r *http.Request) {
	if s.artifacts == nil {
		writeError(w, http.StatusServiceUnavailable, "artifacts_unavailable", "artifact store is not configured")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	maxBytes := artifacts.DefaultPreviewBytes
	if raw := strings.TrimSpace(r.URL.Query().Get("max_bytes")); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n > 0 {
			if n > 1<<20 {
				n = 1 << 20
			}
			maxBytes = n
		}
	}

	rec, data, truncated, err := s.artifacts.Preview(r.Context(), id, maxBytes)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "artifact not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to preview artifact")
		return
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"artifact":  rec,
		"content":   string(data),
		"truncated": truncated,
	})
}

func (s *Server) handleDownloadArtifact(w http.ResponseWriter, r *http.Request) {
	if s.artifacts == nil {
		writeError(w, http.StatusServiceUnavailable, "artifacts_unavailable", "artifact store is not configured")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	rec, rc, err := s.artifacts.Open(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "artifact not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to open artifact")
		return
	}
	defer rc.Close()

	contentType := strings.TrimSpace(rec.MimeType)
	if contentType == "" {
		contentType = "application/octet-stream"
	}
	w.Header().Set("Content-Type", contentType)
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Cache-Control", "private, no-transform")

	safeName := filepath.Base(strings.TrimSpace(rec.Name))
	if safeName == "" || safeName == "." || safeName == "/" || safeName == `\` {
		safeName = "artifact.bin"
	}
	w.Header().Set("Content-Disposition", mime.FormatMediaType("attachment", map[string]string{
		"filename": safeName,
	}))
	if rec.SizeBytes >= 0 {
		w.Header().Set("Content-Length", strconv.FormatInt(rec.SizeBytes, 10))
	}

	w.WriteHeader(http.StatusOK)
	_, _ = io.Copy(w, rc)
}
