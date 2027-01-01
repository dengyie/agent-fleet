package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"slices"
	"testing"

	"github.com/dengyie/agent-fleet/internal/hub/store"
)

func TestAuditLogEndpointIncludesFacets(t *testing.T) {
	env := newTestEnv(t)
	setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	seed := []store.AuditEntry{
		{ActorName: "admin", Action: "session.create", TargetType: "session", TargetID: "s-1", Detail: json.RawMessage(`{}`)},
		{ActorName: "alice", Action: "session.rename", TargetType: "session", TargetID: "s-1", Detail: json.RawMessage(`{}`)},
		{ActorName: "admin", Action: "node.update_projects", TargetType: "node", TargetID: "n-1", Detail: json.RawMessage(`{}`)},
	}
	for _, entry := range seed {
		if err := env.app.Store().AppendAudit(ctx, entry); err != nil {
			t.Fatalf("AppendAudit %s: %v", entry.Action, err)
		}
	}

	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/audit?limit=10", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /api/v1/audit expected 200, got %d: %s", resp.StatusCode, data)
	}

	var out struct {
		Facets struct {
			Actions     []string `json:"actions"`
			TargetTypes []string `json:"target_types"`
			Actors      []string `json:"actors"`
		} `json:"facets"`
	}
	if err := json.Unmarshal(data, &out); err != nil {
		t.Fatalf("unmarshal audit response: %v", err)
	}
	for _, a := range []string{"node.update_projects", "session.create", "session.rename"} {
		found := false
		for _, got := range out.Facets.Actions {
			if got == a {
				found = true
				break
			}
		}
		if !found {
			t.Fatalf("expected facet action %q in %v", a, out.Facets.Actions)
		}
	}
	if !slices.IsSorted(out.Facets.TargetTypes) {
		t.Fatalf("expected sorted target_types facets, got %v", out.Facets.TargetTypes)
	}
	seenTargets := make(map[string]struct{}, len(out.Facets.TargetTypes))
	for _, tt := range out.Facets.TargetTypes {
		if _, dup := seenTargets[tt]; dup {
			t.Fatalf("duplicate target_types facet %q in %v", tt, out.Facets.TargetTypes)
		}
		seenTargets[tt] = struct{}{}
	}
	for _, want := range []string{"node", "session"} {
		if !slices.Contains(out.Facets.TargetTypes, want) {
			t.Fatalf("expected target_types facet %q in %v", want, out.Facets.TargetTypes)
		}
	}
	if len(out.Facets.Actors) < 2 {
		t.Fatalf("expected at least 2 actors in facets, got %v", out.Facets.Actors)
	}
}
