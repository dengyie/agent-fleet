package store

import (
	"context"
	"encoding/json"
	"reflect"
	"testing"
)

func TestListAuditFacets(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	empty, err := s.ListAuditFacets(ctx)
	if err != nil {
		t.Fatalf("ListAuditFacets empty: %v", err)
	}
	if empty.Actions == nil || empty.TargetTypes == nil || empty.Actors == nil {
		t.Fatalf("expected non-nil empty facet slices, got %#v", empty)
	}
	if len(empty.Actions) != 0 || len(empty.TargetTypes) != 0 || len(empty.Actors) != 0 {
		t.Fatalf("expected empty facets, got %#v", empty)
	}

	seed := []AuditEntry{
		{ActorName: "bob", Action: "session.rename", TargetType: "session", Detail: json.RawMessage(`{}`)},
		{ActorName: "admin", Action: "session.create", TargetType: "session", Detail: json.RawMessage(`{}`)},
		{ActorName: "", Action: "agy.set_policy", TargetType: "node", Detail: json.RawMessage(`{}`)},
		{ActorName: "admin", Action: "session.rename", TargetType: "", Detail: json.RawMessage(`{}`)},
	}
	for _, entry := range seed {
		if err := s.AppendAudit(ctx, entry); err != nil {
			t.Fatalf("AppendAudit %s: %v", entry.Action, err)
		}
	}

	got, err := s.ListAuditFacets(ctx)
	if err != nil {
		t.Fatalf("ListAuditFacets seeded: %v", err)
	}
	wantActions := []string{"agy.set_policy", "session.create", "session.rename"}
	wantTargets := []string{"node", "session"}
	wantActors := []string{"admin", "bob"}
	if !reflect.DeepEqual(got.Actions, wantActions) {
		t.Fatalf("actions = %v, want %v", got.Actions, wantActions)
	}
	if !reflect.DeepEqual(got.TargetTypes, wantTargets) {
		t.Fatalf("target_types = %v, want %v", got.TargetTypes, wantTargets)
	}
	if !reflect.DeepEqual(got.Actors, wantActors) {
		t.Fatalf("actors = %v, want %v", got.Actors, wantActors)
	}
}
