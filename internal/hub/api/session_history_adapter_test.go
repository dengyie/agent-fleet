package api

import (
	"context"
	"testing"

	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	hubsession "github.com/dengyie/agent-fleet/internal/hub/session"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestCursorHistoryRejectsLegacySequenceAsUnboundedContinuation(t *testing.T) {
	server := &Server{nodeHub: realtime.NewNodeHub()}
	result, err := server.ReadSessionHistory(context.Background(), store.SessionRecord{
		ID: "session-1", NodeID: "offline-node", NativeID: "native-1", Engine: protocol.EngineClaudeCode,
	}, hubsession.HistoryQuery{BeforeSeq: 42, RequireExactContinuation: true, Limit: 10})
	if err != nil {
		t.Fatal(err)
	}
	if !result.Available || !result.HistoryGap || result.ExactContinuation || result.NextSourceCursor != "" || len(result.Events) != 0 {
		t.Fatalf("legacy sequence was not reported as a bounded history gap: %+v", result)
	}
}
