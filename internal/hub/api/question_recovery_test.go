package api_test

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/dengyie/agent-fleet/internal/hub"
	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestPendingQuestionSurvivesHubRestart(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "claude_code",
		"project": "agent-fleet",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session failed: %d %s", resp.StatusCode, data)
	}
	var created struct {
		Session store.SessionRecord `json:"session"`
	}
	if err := json.Unmarshal(data, &created); err != nil {
		t.Fatalf("decode created session: %v", err)
	}

	sendFrame(protocol.FrameQuestionRequest, "restart-question", protocol.QuestionRequestPayload{
		RequestID: "restart-question-request",
		SessionID: created.Session.ID,
		Header:    "Confirm deployment sk-proj-restartsecret123456",
		Prompt:    "Choose target API_KEY=restart-secret-123",
	})
	waitForSSE(t, sseEvents, "question.requested", "restart-question-request")

	// Stop the first Hub before reopening the same durable state.
	env.app.NodeHub().CloseAll()
	if err := env.app.Close(); err != nil {
		t.Fatalf("close original Hub app: %v", err)
	}

	// Construct a fresh Hub server over the same durable state. A new server has
	// an empty in-memory pendingQuestions map, so this exercises process restart
	// recovery while preserving the database and authenticated user session.
	cfg := config.Default()
	cfg.DataDir = env.dataDir
	cfg.WebDir = env.webDir
	cfg.CookieSecure = false
	restartedApp, err := hub.NewApp(cfg, api.BuildInfo{Version: "test-v6", Commit: "abc1234", BuildDate: "2026-12-07"}, nil)
	if err != nil {
		t.Fatalf("reopen Hub app: %v", err)
	}
	restartedSrv := httptest.NewServer(restartedApp.Server())
	t.Cleanup(func() {
		restartedSrv.Close()
		_ = restartedApp.Close()
	})

	resp, data = doJSONReq(t, env.client, http.MethodGet, restartedSrv.URL+"/api/v1/sessions/"+created.Session.ID+"/questions", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET questions after restart failed: %d %s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), "restartsecret123456") || strings.Contains(string(data), "restart-secret-123") {
		t.Fatalf("durable question exposed unredacted secrets: %s", strings.TrimSpace(string(data)))
	}
	var listed struct {
		Questions []protocol.QuestionRequestPayload `json:"questions"`
	}
	if err := json.Unmarshal(data, &listed); err != nil {
		t.Fatalf("decode restarted questions: %v", err)
	}
	if len(listed.Questions) != 1 || listed.Questions[0].RequestID != "restart-question-request" {
		t.Fatalf("expected pending question to survive Hub restart, got %s", strings.TrimSpace(string(data)))
	}
}
