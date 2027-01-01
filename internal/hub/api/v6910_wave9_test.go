package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/cookiejar"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
)

func TestAuditLogEndpoint(t *testing.T) {
	env := newTestEnv(t)
	setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	// Non-admin operator must receive 403 Forbidden.
	opPass := "op-" + "audit-" + "pass-1"
	opHash, err := auth.HashPassword(opPass)
	if err != nil {
		t.Fatalf("HashPassword: %v", err)
	}
	if _, err := env.app.Store().CreateUser(ctx, store.User{
		Username:     "audit-operator",
		PasswordHash: opHash,
		Role:         "operator",
	}); err != nil {
		t.Fatalf("CreateUser operator: %v", err)
	}
	opJar, _ := cookiejar.New(nil)
	opClient := &http.Client{Jar: opJar, Timeout: 5 * time.Second}
	resp, data := doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/auth/login", map[string]string{
		"username": "audit-operator",
		"password": opPass,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("operator login failed: %d %s", resp.StatusCode, data)
	}
	resp, data = doJSONReq(t, opClient, http.MethodGet, env.srv.URL+"/api/v1/audit", nil, nil)
	if resp.StatusCode != http.StatusForbidden {
		t.Fatalf("expected 403 for operator on GET /api/v1/audit, got %d %s", resp.StatusCode, data)
	}

	// Seed audit entries including a dynamically assembled synthetic credential to verify redaction.
	syntheticSecret := "sk-" + "1234567890" + "abcdefghijklmnop"
	detailWithSecret, _ := json.Marshal(map[string]any{
		"title":   "Renamed Session",
		"api_key": syntheticSecret,
	})
	seed := []store.AuditEntry{
		{ActorName: "admin", Action: "session.create", TargetType: "session", TargetID: "s-w9-1", Detail: json.RawMessage(`{"project":"alpha"}`), RemoteAddr: "127.0.0.1"},
		{ActorName: "admin", Action: "session.rename", TargetType: "session", TargetID: "s-w9-1", Detail: detailWithSecret, RemoteAddr: "127.0.0.1"},
		{ActorName: "admin", Action: "session.archive", TargetType: "session", TargetID: "s-w9-1", Detail: json.RawMessage(`{"archived":true}`), RemoteAddr: "127.0.0.1"},
		{ActorName: "admin", Action: "node.update_projects", TargetType: "node", TargetID: "n-w9-1", Detail: json.RawMessage(`{"count":2}`), RemoteAddr: "127.0.0.1"},
	}
	for _, entry := range seed {
		if err := env.app.Store().AppendAudit(ctx, entry); err != nil {
			t.Fatalf("AppendAudit %s: %v", entry.Action, err)
		}
	}

	// Admin filtered wildcard query with pagination and defense-in-depth redaction.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/audit?action=session.*&limit=2&offset=0", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 for admin GET /api/v1/audit, got %d %s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), syntheticSecret) {
		t.Fatalf("audit endpoint leaked unredacted credential in response: %s", data)
	}
	var out struct {
		Entries []store.AuditEntry `json:"entries"`
		Total   int                `json:"total"`
		Limit   int                `json:"limit"`
		Offset  int                `json:"offset"`
		HasMore bool               `json:"has_more"`
	}
	if err := json.Unmarshal(data, &out); err != nil {
		t.Fatalf("unmarshal audit response: %v", err)
	}
	if out.Total != 3 || len(out.Entries) != 2 || out.Limit != 2 || out.Offset != 0 || !out.HasMore {
		t.Fatalf("unexpected audit pagination response: %+v", out)
	}
	if out.Entries[0].Action != "session.archive" || out.Entries[1].Action != "session.rename" {
		t.Fatalf("unexpected audit ordering: %+v", out.Entries)
	}

	// Invalid pagination parameters must return 400 invalid_request.
	for _, q := range []string{"limit=0", "limit=999", "offset=-1", "limit=abc"} {
		resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/audit?"+q, nil, nil)
		if resp.StatusCode != http.StatusBadRequest || !strings.Contains(string(data), "invalid_request") {
			t.Fatalf("%s: expected 400 invalid_request, got %d %s", q, resp.StatusCode, data)
		}
	}
}
