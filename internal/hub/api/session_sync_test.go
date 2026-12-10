package api_test

import (
	"context"
	"encoding/json"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"net/http"
	"strings"
	"testing"
	"time"
)

func TestNativeObservationSurvivesNodeSyncAndPublicProjection(t *testing.T) {
	env := newTestEnv(t)
	node, _, send, events := setupAdminAndNodeWS(t, env)
	start := time.Date(2026, 12, 9, 1, 0, 0, 0, time.UTC)
	end := start.Add(time.Minute)
	send(protocol.FrameSessionSync, "metadata-sync-frame", protocol.SessionSyncPayload{NodeID: node, Sessions: []protocol.SessionSyncEntry{{NativeID: "metadata-sync", Engine: protocol.EngineCodex, Title: "VM native title", Model: "observed-model", Effort: "high", RotationGroup: "owner-slot", ClientVersion: "0.160", StartedAt: &start, EndedAt: &end, CaptureQuality: "bounded_recent", WorkDir: privateSessionRoot, Evidence: protocol.SessionMetadataEvidence{Title: "native_metadata", ClientVersion: "native_metadata", StartedAt: "native_metadata", EndedAt: "native_metadata", Model: "native_transcript"}}}})
	waitForSSE(t, events, "session.updated", "metadata-sync")
	list, err := env.app.Store().ListSessions(context.Background(), store.SessionFilter{NodeID: node})
	if err != nil {
		t.Fatal(err)
	}
	if len(list) != 1 || list[0].ClientVersion != "0.160" || list[0].Effort != "high" || list[0].RotationGroup != "owner-slot" {
		t.Fatalf("wire metadata not persisted: %+v", list)
	}
	resp, body := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+list[0].ID, nil, nil)
	if resp.StatusCode != 200 || strings.Contains(string(body), privateSessionRoot) {
		t.Fatalf("public observation response=%d %s", resp.StatusCode, body)
	}
	var result struct {
		Session struct {
			ClientVersion string                           `json:"client_version"`
			Duration      int64                            `json:"duration_seconds"`
			Capture       string                           `json:"capture_quality"`
			Evidence      protocol.SessionMetadataEvidence `json:"evidence"`
		} `json:"session"`
	}
	if err := json.Unmarshal(body, &result); err != nil {
		t.Fatal(err)
	}
	if result.Session.ClientVersion != "0.160" || result.Session.Duration != 60 || result.Session.Capture != "bounded_recent" || result.Session.Evidence.Model != "native_transcript" {
		t.Fatalf("DTO observation lost: %s", body)
	}
}
