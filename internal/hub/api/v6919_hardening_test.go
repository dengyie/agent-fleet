package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"sync"
	"testing"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestAuditRedactsSecretsAtRest(t *testing.T) {
	env := newTestEnv(t)
	nodeA, _, _, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	sessA, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:       "sess-a-audit",
		NodeID:   nodeA,
		Source:   protocol.SourceNativeAgent,
		Engine:   protocol.EngineCodex,
		NativeID: "nat-a-audit",
		Title:    "Node A Session",
		Status:   protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession sessA: %v", err)
	}

	// Verify valid JSON audit redaction on session rename via HTTP (at rest, before read-time redaction).
	secretMarker := "sk-" + "ant-" + "api03-" + strings.Repeat("Ab12", 10)
	resp, data := doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+sessA.ID, map[string]string{
		"title": "Renamed " + secretMarker,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PATCH rename expected 200, got %d: %s", resp.StatusCode, data)
	}
	// Searching audit logs for the secret substring must return 0 matches because recordAudit redacted at rest.
	rows, total, err := env.app.Store().ListAuditLogs(ctx, store.AuditLogFilter{
		Action: "session.rename",
		Query:  secretMarker,
		Limit:  10,
	})
	if err != nil {
		t.Fatalf("ListAuditLogs: %v", err)
	}
	if total != 0 || len(rows) != 0 {
		raw, _ := json.Marshal(rows)
		t.Fatalf("expected secret redacted at rest and unsearchable, got total=%d rows=%s", total, raw)
	}
}

func TestPendingApprovalsConcurrentAccess(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	sess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:       "sess-race-approval",
		NodeID:   nodeID,
		Source:   protocol.SourceNativeAgent,
		Engine:   protocol.EngineCodex,
		NativeID: "nat-race-approval",
		Title:    "Race Approval",
		Status:   protocol.StatusRunning,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			reqID := "req-" + string(rune('a'+idx))
			_ = env.app.Store().SavePendingApproval(ctx, protocol.ApprovalRequestPayload{
				SessionID: sess.ID,
				RequestID: reqID,
				ToolName:  "bash",
				Summary:   "echo ok",
			})
			_, _ = env.app.Store().ListPendingApprovals(ctx)
			_ = env.app.Store().DeletePendingApproval(ctx, sess.ID, reqID)
		}(i)
	}
	wg.Wait()
	left, err := env.app.Store().ListPendingApprovals(ctx)
	if err != nil {
		t.Fatalf("ListPendingApprovals: %v", err)
	}
	if len(left) != 0 {
		t.Fatalf("expected 0 leftover pending approvals, got %d", len(left))
	}
}
