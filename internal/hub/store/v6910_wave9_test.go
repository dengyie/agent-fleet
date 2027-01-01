package store

import (
	"context"
	"encoding/json"
	"testing"
	"time"
)

func TestListAuditLogs(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	base := time.Now().UTC().Add(-10 * time.Minute)
	seed := []AuditEntry{
		{ActorName: "admin", Action: "auth.login", TargetType: "user", TargetID: "u-1", Detail: json.RawMessage(`{"method":"password"}`), RemoteAddr: "10.0.0.1", CreatedAt: base},
		{ActorName: "admin", Action: "session.create", TargetType: "session", TargetID: "s-1", Detail: json.RawMessage(`{"project":"alpha"}`), RemoteAddr: "10.0.0.1", CreatedAt: base.Add(time.Minute)},
		{ActorName: "alice", Action: "session.rename", TargetType: "session", TargetID: "s-1", Detail: json.RawMessage(`{"title":"Renamed Alpha"}`), RemoteAddr: "10.0.0.2", CreatedAt: base.Add(2 * time.Minute)},
		{ActorName: "admin", Action: "node.update_projects", TargetType: "node", TargetID: "n-1", Detail: json.RawMessage(`{"count":3}`), RemoteAddr: "10.0.0.1", CreatedAt: base.Add(3 * time.Minute)},
		{ActorName: "admin", Action: "agy.set_policy", TargetType: "node", TargetID: "n-1", Detail: json.RawMessage(`{"max_slots":2}`), RemoteAddr: "10.0.0.1", CreatedAt: base.Add(4 * time.Minute)},
	}
	for _, entry := range seed {
		if err := s.AppendAudit(ctx, entry); err != nil {
			t.Fatalf("AppendAudit %s: %v", entry.Action, err)
		}
	}

	// Default order is id DESC.
	all, total, err := s.ListAuditLogs(ctx, AuditLogFilter{})
	if err != nil {
		t.Fatalf("ListAuditLogs all: %v", err)
	}
	if total != 5 || len(all) != 5 {
		t.Fatalf("expected 5 entries total=5, got len=%d total=%d", len(all), total)
	}
	if all[0].Action != "agy.set_policy" || all[4].Action != "auth.login" {
		t.Fatalf("expected id DESC ordering, got first=%s last=%s", all[0].Action, all[4].Action)
	}

	// Exact action filter.
	exact, total, err := s.ListAuditLogs(ctx, AuditLogFilter{Action: "session.rename"})
	if err != nil || total != 1 || len(exact) != 1 || exact[0].ActorName != "alice" {
		t.Fatalf("exact action filter failed: len=%d total=%d err=%v", len(exact), total, err)
	}

	// Prefix wildcard filter.
	prefix, total, err := s.ListAuditLogs(ctx, AuditLogFilter{Action: "session.*"})
	if err != nil || total != 2 || len(prefix) != 2 {
		t.Fatalf("wildcard prefix filter failed: len=%d total=%d err=%v", len(prefix), total, err)
	}
	if prefix[0].Action != "session.rename" || prefix[1].Action != "session.create" {
		t.Fatalf("unexpected prefix entries: %+v", prefix)
	}

	// Combined filters & case-insensitive detail search.
	filtered, total, err := s.ListAuditLogs(ctx, AuditLogFilter{
		TargetType: "session",
		TargetID:   "s-1",
		ActorName:  "alice",
		Query:      "renamed alpha",
	})
	if err != nil || total != 1 || len(filtered) != 1 || filtered[0].Action != "session.rename" {
		t.Fatalf("combined filter failed: len=%d total=%d err=%v", len(filtered), total, err)
	}

	// Pagination.
	p1, total, err := s.ListAuditLogs(ctx, AuditLogFilter{Limit: 2, Offset: 0})
	if err != nil || total != 5 || len(p1) != 2 || p1[0].Action != "agy.set_policy" || p1[1].Action != "node.update_projects" {
		t.Fatalf("page 1 failed: %+v total=%d err=%v", p1, total, err)
	}
	p2, total, err := s.ListAuditLogs(ctx, AuditLogFilter{Limit: 2, Offset: 2})
	if err != nil || total != 5 || len(p2) != 2 || p2[0].Action != "session.rename" || p2[1].Action != "session.create" {
		t.Fatalf("page 2 failed: %+v total=%d err=%v", p2, total, err)
	}
	p3, total, err := s.ListAuditLogs(ctx, AuditLogFilter{Limit: 2, Offset: 4})
	if err != nil || total != 5 || len(p3) != 1 || p3[0].Action != "auth.login" {
		t.Fatalf("page 3 failed: %+v total=%d err=%v", p3, total, err)
	}
	empty, total, err := s.ListAuditLogs(ctx, AuditLogFilter{Limit: 2, Offset: 10})
	if err != nil || total != 5 || empty == nil || len(empty) != 0 {
		t.Fatalf("empty offset page failed: empty=%#v total=%d err=%v", empty, total, err)
	}
}
