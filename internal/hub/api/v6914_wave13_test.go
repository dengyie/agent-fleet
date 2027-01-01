package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"testing"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestPinSessionEndpointAndAudit(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	sess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:       "sess-api-pin-1",
		NodeID:   nodeID,
		Source:   protocol.SourceNativeAgent,
		Engine:   protocol.EngineCodex,
		NativeID: "nat-api-pin-1",
		Title:    "Pin me via API",
		Status:   protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	resp, _ := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/no-such-session/pin", map[string]any{"pinned": true}, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 for missing session, got %d", resp.StatusCode)
	}

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/pin", map[string]any{"pinned": true}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /pin expected 200, got %d: %s", resp.StatusCode, data)
	}
	var out struct {
		Session struct {
			ID     string `json:"id"`
			Pinned bool   `json:"pinned"`
		} `json:"session"`
	}
	if err := json.Unmarshal(data, &out); err != nil {
		t.Fatalf("unmarshal pin response: %v", err)
	}
	if out.Session.ID != sess.ID || !out.Session.Pinned {
		t.Fatalf("unexpected pin response: %s", data)
	}

	auditRows, _, err := env.app.Store().ListAuditLogs(ctx, store.AuditLogFilter{Action: "session.pin", TargetID: sess.ID, Limit: 5})
	if err != nil {
		t.Fatalf("ListAuditLogs: %v", err)
	}
	if len(auditRows) != 1 {
		t.Fatalf("expected 1 session.pin audit row, got %d", len(auditRows))
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/pin", map[string]any{"pinned": false}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /pin false expected 200, got %d: %s", resp.StatusCode, data)
	}
	var unpinnedOut struct {
		Session struct {
			ID     string `json:"id"`
			Pinned bool   `json:"pinned"`
		} `json:"session"`
	}
	if err := json.Unmarshal(data, &unpinnedOut); err != nil {
		t.Fatalf("unmarshal unpin response: %v", err)
	}
	if unpinnedOut.Session.ID != sess.ID || unpinnedOut.Session.Pinned {
		t.Fatalf("expected pinned=false after unpin, got %s", data)
	}
	got, err := env.app.Store().GetSession(ctx, sess.ID)
	if err != nil {
		t.Fatalf("GetSession after unpin: %v", err)
	}
	if got.Pinned {
		t.Fatalf("expected stored Pinned=false after unpin, got %+v", got)
	}
}
