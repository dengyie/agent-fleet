package api

import (
	"fmt"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/realtime"
)

const sseKeepaliveInterval = 25 * time.Second

func (s *Server) handleStream(w http.ResponseWriter, r *http.Request) {
	flusher, ok := w.(http.Flusher)
	if !ok {
		writeError(w, http.StatusInternalServerError, "streaming_unsupported", "response writer does not support flushing")
		return
	}

	filter := parseSSEStreamFilter(r)
	_, ch, replay, lastSentID, unsubscribe := s.broker.SubscribeWithOptionsAndSequence(filter)
	defer unsubscribe()

	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-cache")
	w.Header().Set("Connection", "keep-alive")
	w.Header().Set("X-Accel-Buffering", "no")
	w.WriteHeader(http.StatusOK)
	_, _ = fmt.Fprint(w, ": connected\n\n")
	flusher.Flush()

	for _, ev := range replay {
		if ev.ID != 0 && ev.ID <= lastSentID {
			continue
		}
		if err := writeSSEFrame(w, ev); err != nil {
			return
		}
		if ev.ID > lastSentID {
			lastSentID = ev.ID
		}
	}
	if len(replay) > 0 {
		flusher.Flush()
	}

	ticker := time.NewTicker(sseKeepaliveInterval)
	defer ticker.Stop()

	for {
		select {
		case <-r.Context().Done():
			return
		case ev, ok := <-ch:
			if !ok {
				return
			}
			if ev.ID != 0 && ev.ID <= lastSentID {
				continue
			}
			if err := writeSSEFrame(w, ev); err != nil {
				return
			}
			if ev.ID > lastSentID {
				lastSentID = ev.ID
			}
			flusher.Flush()
		case <-ticker.C:
			if _, err := fmt.Fprint(w, ": keepalive\n\n"); err != nil {
				return
			}
			flusher.Flush()
		}
	}
}

func parseSSEStreamFilter(r *http.Request) realtime.SubscribeFilter {
	q := r.URL.Query()

	rawLastID := strings.TrimSpace(r.Header.Get("Last-Event-ID"))
	if rawLastID == "" {
		rawLastID = strings.TrimSpace(q.Get("last_event_id"))
	}
	var lastEventCursor string
	if rawLastID != "" {
		lastEventCursor = rawLastID
	}

	var topics map[string]bool
	if rawTopics := strings.TrimSpace(q.Get("topics")); rawTopics != "" {
		parsed := make(map[string]bool)
		for _, part := range strings.Split(rawTopics, ",") {
			topic := strings.TrimSpace(part)
			if topic != "" {
				parsed[topic] = true
			}
		}
		if len(parsed) > 0 {
			topics = parsed
		}
	}

	return realtime.SubscribeFilter{
		Topics:          topics,
		SessionID:       strings.TrimSpace(q.Get("session_id")),
		NodeID:          strings.TrimSpace(q.Get("node_id")),
		JobID:           strings.TrimSpace(q.Get("job_id")),
		LastEventCursor: lastEventCursor,
	}
}

func writeSSEFrame(w http.ResponseWriter, ev realtime.Event) error {
	if ev.ID == 0 {
		_, err := fmt.Fprintf(w, "event: %s\ndata: %s\n\n", ev.Type, ev.Data)
		return err
	}
	cursor := ev.Cursor
	if cursor == "" {
		cursor = strconv.FormatUint(ev.ID, 10)
	}
	_, err := fmt.Fprintf(w, "id: %s\nevent: %s\ndata: %s\n\n", cursor, ev.Type, ev.Data)
	return err
}
