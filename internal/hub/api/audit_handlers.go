package api

import (
	"net/http"
	"strconv"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func (s *Server) handleListAuditLogs(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	limit := 50
	if rawLimit := strings.TrimSpace(q.Get("limit")); rawLimit != "" {
		n, err := strconv.Atoi(rawLimit)
		if err != nil || n < 1 || n > 200 {
			writeError(w, http.StatusBadRequest, "invalid_request", "limit must be between 1 and 200")
			return
		}
		limit = n
	}

	offset := 0
	if rawOffset := strings.TrimSpace(q.Get("offset")); rawOffset != "" {
		n, err := strconv.Atoi(rawOffset)
		if err != nil || n < 0 {
			writeError(w, http.StatusBadRequest, "invalid_request", "offset must be non-negative")
			return
		}
		offset = n
	}

	filter := store.AuditLogFilter{
		Action:     strings.TrimSpace(q.Get("action")),
		ActorName:  strings.TrimSpace(q.Get("actor")),
		TargetType: strings.TrimSpace(q.Get("target_type")),
		TargetID:   strings.TrimSpace(q.Get("target_id")),
		Query:      strings.TrimSpace(q.Get("q")),
		Limit:      limit,
		Offset:     offset,
	}

	entries, total, err := s.store.ListAuditLogs(r.Context(), filter)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list audit logs")
		return
	}
	for i := range entries {
		if len(entries[i].Detail) > 0 {
			entries[i].Detail = protocol.RedactJSON(entries[i].Detail)
		}
	}

	facets, facetErr := s.store.ListAuditFacets(r.Context())
	if facetErr != nil {
		facets = store.AuditFacets{
			Actions:     []string{},
			TargetTypes: []string{},
			Actors:      []string{},
		}
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"entries":  entries,
		"total":    total,
		"limit":    limit,
		"offset":   offset,
		"has_more": offset+len(entries) < total,
		"facets":   facets,
	})
}
