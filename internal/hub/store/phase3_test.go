package store

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"math"
	"testing"
	"time"
)

func TestPhase3MuseAccountsCRUD(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	// Insert via UpsertMuseAccount (no ID provided).
	acc1, err := s.UpsertMuseAccount(ctx, MuseAccountRecord{
		Name:           "tg-main",
		Provider:       "telegram",
		CredentialsEnc: []byte("enc-token-1"),
		ConfigJSON:     json.RawMessage(`{"bot":"@fleet_bot"}`),
	})
	if err != nil {
		t.Fatalf("UpsertMuseAccount(insert): %v", err)
	}
	if acc1.ID == "" || acc1.Status != "active" {
		t.Fatalf("unexpected acc1: %+v", acc1)
	}

	// Upsert by name (empty ID) preserves ID and CreatedAt while updating payload.
	acc1Updated, err := s.UpsertMuseAccount(ctx, MuseAccountRecord{
		Name:           "tg-main",
		Provider:       "telegram",
		CredentialsEnc: []byte("enc-token-2"),
		ConfigJSON:     json.RawMessage(`{"bot":"@fleet_bot","mode":"webhook"}`),
		Status:         "paused",
	})
	if err != nil {
		t.Fatalf("UpsertMuseAccount(upsert by name): %v", err)
	}
	if acc1Updated.ID != acc1.ID {
		t.Fatalf("expected ID %q preserved, got %q", acc1.ID, acc1Updated.ID)
	}
	if !acc1Updated.CreatedAt.Equal(acc1.CreatedAt) {
		t.Fatalf("expected CreatedAt %v preserved, got %v", acc1.CreatedAt, acc1Updated.CreatedAt)
	}

	// Insert second account with explicit ID.
	acc2, err := s.UpsertMuseAccount(ctx, MuseAccountRecord{
		ID:             "muse-discord-1",
		Name:           "dc-ops",
		Provider:       "discord",
		CredentialsEnc: []byte("enc-dc-1"),
	})
	if err != nil {
		t.Fatalf("UpsertMuseAccount(acc2): %v", err)
	}

	// Upsert by explicit ID updates name and fields.
	acc2Updated, err := s.UpsertMuseAccount(ctx, MuseAccountRecord{
		ID:             "muse-discord-1",
		Name:           "dc-ops-v2",
		Provider:       "discord",
		CredentialsEnc: []byte("enc-dc-2"),
		ConfigJSON:     json.RawMessage(`{"guild":"123"}`),
		Status:         "active",
	})
	if err != nil {
		t.Fatalf("UpsertMuseAccount(upsert by id): %v", err)
	}
	if acc2Updated.Name != "dc-ops-v2" {
		t.Fatalf("expected updated name dc-ops-v2, got %q", acc2Updated.Name)
	}

	// Conflicting name on different explicit ID must return ErrConflict.
	if _, err := s.UpsertMuseAccount(ctx, MuseAccountRecord{
		ID:             "muse-conflict",
		Name:           "tg-main",
		Provider:       "telegram",
		CredentialsEnc: []byte("x"),
	}); !errors.Is(err, ErrConflict) {
		t.Fatalf("expected ErrConflict on duplicate name, got %v", err)
	}

	// GetMuseAccount + ListMuseAccounts.
	got, err := s.GetMuseAccount(ctx, acc1.ID)
	if err != nil {
		t.Fatalf("GetMuseAccount: %v", err)
	}
	if !bytes.Equal(got.CredentialsEnc, []byte("enc-token-2")) || got.Status != "paused" {
		t.Fatalf("GetMuseAccount mismatch: %+v", got)
	}
	if _, err := s.GetMuseAccount(ctx, "missing-muse"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound, got %v", err)
	}

	list, err := s.ListMuseAccounts(ctx)
	if err != nil {
		t.Fatalf("ListMuseAccounts: %v", err)
	}
	if len(list) != 2 {
		t.Fatalf("expected 2 muse accounts, got %d", len(list))
	}

	// UpdateMuseAccountConfig (config + status, and status-only).
	if err := s.UpdateMuseAccountConfig(ctx, acc1.ID, json.RawMessage(`{"bot":"@new_bot"}`), "active"); err != nil {
		t.Fatalf("UpdateMuseAccountConfig: %v", err)
	}
	got, err = s.GetMuseAccount(ctx, acc1.ID)
	if err != nil {
		t.Fatalf("GetMuseAccount after config update: %v", err)
	}
	if string(got.ConfigJSON) != `{"bot":"@new_bot"}` || got.Status != "active" {
		t.Fatalf("unexpected config/status after update: config=%s status=%s", got.ConfigJSON, got.Status)
	}
	if err := s.UpdateMuseAccountConfig(ctx, acc1.ID, nil, "disabled"); err != nil {
		t.Fatalf("UpdateMuseAccountConfig(status only): %v", err)
	}
	got, err = s.GetMuseAccount(ctx, acc1.ID)
	if err != nil {
		t.Fatalf("GetMuseAccount after status-only update: %v", err)
	}
	if string(got.ConfigJSON) != `{"bot":"@new_bot"}` || got.Status != "disabled" {
		t.Fatalf("expected config preserved and status disabled, got config=%s status=%s", got.ConfigJSON, got.Status)
	}
	if err := s.UpdateMuseAccountConfig(ctx, "missing-muse", json.RawMessage(`{}`), "active"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound on UpdateMuseAccountConfig, got %v", err)
	}

	// DeleteMuseAccount.
	if err := s.DeleteMuseAccount(ctx, acc2.ID); err != nil {
		t.Fatalf("DeleteMuseAccount: %v", err)
	}
	if err := s.DeleteMuseAccount(ctx, acc2.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound on second delete, got %v", err)
	}
}

func TestPhase3MonitorServicesAndIncidents(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node1, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-mon-1",
		Name:      "mon-node-1",
		PublicKey: "pk-mon-1",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode(node1): %v", err)
	}
	node2, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-mon-2",
		Name:      "mon-node-2",
		PublicKey: "pk-mon-2",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode(node2): %v", err)
	}

	// Upsert services.
	svc1, err := s.UpsertService(ctx, ServiceRecord{
		NodeID: node1.ID,
		Name:   "api-health",
		Kind:   "http",
		Target: "http://127.0.0.1:8080/healthz",
	})
	if err != nil {
		t.Fatalf("UpsertService(svc1): %v", err)
	}
	if svc1.ID == "" || svc1.Status != "unknown" {
		t.Fatalf("unexpected svc1: %+v", svc1)
	}

	// Upsert by (node_id, name) updates target while preserving ID.
	svc1Upsert, err := s.UpsertService(ctx, ServiceRecord{
		NodeID: node1.ID,
		Name:   "api-health",
		Kind:   "http",
		Target: "http://127.0.0.1:8080/readyz",
		Status: "healthy",
	})
	if err != nil {
		t.Fatalf("UpsertService(upsert): %v", err)
	}
	if svc1Upsert.ID != svc1.ID || svc1Upsert.Target != "http://127.0.0.1:8080/readyz" {
		t.Fatalf("unexpected upsert result: %+v", svc1Upsert)
	}

	svc2, err := s.UpsertService(ctx, ServiceRecord{
		NodeID: node2.ID,
		Name:   "redis",
		Kind:   "tcp",
		Target: "127.0.0.1:6379",
	})
	if err != nil {
		t.Fatalf("UpsertService(svc2): %v", err)
	}

	allServices, err := s.ListServices(ctx, "")
	if err != nil {
		t.Fatalf("ListServices(all): %v", err)
	}
	if len(allServices) != 2 {
		t.Fatalf("expected 2 services, got %d", len(allServices))
	}
	n1Services, err := s.ListServices(ctx, node1.ID)
	if err != nil {
		t.Fatalf("ListServices(node1): %v", err)
	}
	if len(n1Services) != 1 || n1Services[0].ID != svc1.ID {
		t.Fatalf("unexpected node1 services: %+v", n1Services)
	}

	// UpdateServiceHealth.
	checkedAt := time.Now().UTC().Truncate(time.Millisecond)
	if err := s.UpdateServiceHealth(ctx, svc1.ID, "down", json.RawMessage(`{"http_code":503}`), checkedAt); err != nil {
		t.Fatalf("UpdateServiceHealth: %v", err)
	}
	gotSvc, err := s.GetService(ctx, svc1.ID)
	if err != nil {
		t.Fatalf("GetService: %v", err)
	}
	if gotSvc.Status != "down" || string(gotSvc.MetaJSON) != `{"http_code":503}` || gotSvc.LastCheckedAt == nil || !gotSvc.LastCheckedAt.Equal(checkedAt) {
		t.Fatalf("GetService mismatch after health update: %+v", gotSvc)
	}
	if err := s.UpdateServiceHealth(ctx, "missing-svc", "healthy", nil, checkedAt); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound on UpdateServiceHealth, got %v", err)
	}

	// Incident lifecycle: none open -> create -> find open -> list -> resolve -> none open.
	if _, err := s.FindOpenIncidentByService(ctx, svc1.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound when no open incident exists, got %v", err)
	}

	openedAt := checkedAt
	inc1, err := s.CreateIncident(ctx, IncidentRecord{
		ServiceID: svc1.ID,
		NodeID:    node1.ID,
		Severity:  "critical",
		Title:     "api-health down",
		Summary:   "HTTP 503 from readyz",
		OpenedAt:  openedAt,
	})
	if err != nil {
		t.Fatalf("CreateIncident(inc1): %v", err)
	}
	if inc1.ID == "" || inc1.Status != "open" {
		t.Fatalf("unexpected inc1: %+v", inc1)
	}

	inc2, err := s.CreateIncident(ctx, IncidentRecord{
		ServiceID: svc2.ID,
		NodeID:    node2.ID,
		Severity:  "warning",
		Title:     "redis high latency",
		OpenedAt:  openedAt.Add(time.Second),
	})
	if err != nil {
		t.Fatalf("CreateIncident(inc2): %v", err)
	}

	foundOpen, err := s.FindOpenIncidentByService(ctx, svc1.ID)
	if err != nil {
		t.Fatalf("FindOpenIncidentByService: %v", err)
	}
	if foundOpen.ID != inc1.ID {
		t.Fatalf("expected open incident %q, got %q", inc1.ID, foundOpen.ID)
	}

	openList, err := s.ListIncidents(ctx, "open", 10)
	if err != nil {
		t.Fatalf("ListIncidents(open): %v", err)
	}
	if len(openList) != 2 || openList[0].ID != inc2.ID || openList[1].ID != inc1.ID {
		t.Fatalf("unexpected open incidents order/count: %+v", openList)
	}

	resolvedAt := openedAt.Add(2 * time.Minute)
	if err := s.ResolveIncident(ctx, inc1.ID, resolvedAt); err != nil {
		t.Fatalf("ResolveIncident: %v", err)
	}
	if err := s.ResolveIncident(ctx, "missing-inc", resolvedAt); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound on ResolveIncident, got %v", err)
	}

	if _, err := s.FindOpenIncidentByService(ctx, svc1.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound after ResolveIncident, got %v", err)
	}

	resolvedList, err := s.ListIncidents(ctx, "resolved", 10)
	if err != nil {
		t.Fatalf("ListIncidents(resolved): %v", err)
	}
	if len(resolvedList) != 1 || resolvedList[0].ID != inc1.ID || resolvedList[0].ResolvedAt == nil || !resolvedList[0].ResolvedAt.Equal(resolvedAt) {
		t.Fatalf("unexpected resolved incidents: %+v", resolvedList)
	}

	// DeleteService.
	if err := s.DeleteService(ctx, svc2.ID); err != nil {
		t.Fatalf("DeleteService: %v", err)
	}
	if err := s.DeleteService(ctx, svc2.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound on second DeleteService, got %v", err)
	}
}

func TestPhase3UsageSummaryAggregation(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	// Empty summary check.
	emptyReport, err := s.GetUsageSummary(ctx, 7)
	if err != nil {
		t.Fatalf("GetUsageSummary(empty): %v", err)
	}
	if emptyReport.Days != 7 || emptyReport.TotalRequests != 0 || len(emptyReport.ByDate) != 0 {
		t.Fatalf("unexpected empty report: %+v", emptyReport)
	}

	if _, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-u1",
		Name:      "usage-node-1",
		PublicKey: "pk-u1",
		Status:    "online",
	}); err != nil {
		t.Fatalf("UpsertNode(u1): %v", err)
	}
	if _, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-u2",
		Name:      "usage-node-2",
		PublicKey: "pk-u2",
		Status:    "online",
	}); err != nil {
		t.Fatalf("UpsertNode(u2): %v", err)
	}

	now := time.Now().UTC()
	day0 := now.Add(-2 * time.Hour)
	day1 := now.AddDate(0, 0, -2)
	tooOld := now.AddDate(0, 0, -10)

	records := []UsageRecord{
		{
			NodeID:     "node-u1",
			Provider:   "anthropic",
			Model:      "claude-sonnet-4",
			TokensIn:   1000,
			TokensOut:  500,
			CostUSD:    0.15,
			RecordedAt: day0,
		},
		{
			NodeID:     "node-u1",
			Provider:   "openai",
			Model:      "gpt-5",
			TokensIn:   2000,
			TokensOut:  1000,
			CostUSD:    0.30,
			RecordedAt: day0,
		},
		{
			NodeID:     "node-u2",
			Provider:   "anthropic",
			Model:      "claude-sonnet-4",
			TokensIn:   500,
			TokensOut:  250,
			CostUSD:    0.05,
			RecordedAt: day1,
		},
		{
			// Hub-local / empty node_id
			Provider:   "openai",
			Model:      "gpt-5-mini",
			TokensIn:   300,
			TokensOut:  100,
			CostUSD:    0.02,
			RecordedAt: day1,
		},
		{
			// Outside 7-day window; must be excluded
			NodeID:     "node-u1",
			Provider:   "anthropic",
			Model:      "claude-opus-4",
			TokensIn:   9999,
			TokensOut:  9999,
			CostUSD:    9.99,
			RecordedAt: tooOld,
		},
	}

	for i, rec := range records {
		if err := s.RecordUsage(ctx, rec); err != nil {
			t.Fatalf("RecordUsage[%d]: %v", i, err)
		}
	}

	report, err := s.GetUsageSummary(ctx, 7)
	if err != nil {
		t.Fatalf("GetUsageSummary(7): %v", err)
	}
	if report.TotalRequests != 4 {
		t.Fatalf("expected TotalRequests=4, got %d", report.TotalRequests)
	}
	if report.TotalTokensIn != 3800 || report.TotalTokensOut != 1850 {
		t.Fatalf("unexpected token totals: in=%d out=%d", report.TotalTokensIn, report.TotalTokensOut)
	}
	if math.Abs(report.TotalCostUSD-0.52) > 1e-9 {
		t.Fatalf("expected TotalCostUSD=0.52, got %v", report.TotalCostUSD)
	}

	assertBucket := func(buckets []UsageBucket, key string, reqs, in, out int64, cost float64) {
		t.Helper()
		for _, b := range buckets {
			if b.Key == key {
				if b.Requests != reqs || b.TokensIn != in || b.TokensOut != out || math.Abs(b.CostUSD-cost) > 1e-9 {
					t.Fatalf("bucket %q mismatch: got %+v want reqs=%d in=%d out=%d cost=%v", key, b, reqs, in, out, cost)
				}
				return
			}
		}
		t.Fatalf("bucket %q not found in %+v", key, buckets)
	}

	d0Key := day0.UTC().Format("2006-01-02")
	d1Key := day1.UTC().Format("2006-01-02")
	if len(report.ByDate) != 2 {
		t.Fatalf("expected 2 date buckets, got %+v", report.ByDate)
	}
	assertBucket(report.ByDate, d0Key, 2, 3000, 1500, 0.45)
	assertBucket(report.ByDate, d1Key, 2, 800, 350, 0.07)

	if len(report.ByNode) != 3 {
		t.Fatalf("expected 3 node buckets, got %+v", report.ByNode)
	}
	assertBucket(report.ByNode, "node-u1", 2, 3000, 1500, 0.45)
	assertBucket(report.ByNode, "node-u2", 1, 500, 250, 0.05)
	assertBucket(report.ByNode, "", 1, 300, 100, 0.02)

	if len(report.ByProvider) != 2 {
		t.Fatalf("expected 2 provider buckets, got %+v", report.ByProvider)
	}
	assertBucket(report.ByProvider, "anthropic", 2, 1500, 750, 0.20)
	assertBucket(report.ByProvider, "openai", 2, 2300, 1100, 0.32)

	if len(report.ByModel) != 3 {
		t.Fatalf("expected 3 model buckets, got %+v", report.ByModel)
	}
	assertBucket(report.ByModel, "claude-sonnet-4", 2, 1500, 750, 0.20)
	assertBucket(report.ByModel, "gpt-5", 1, 2000, 1000, 0.30)
	assertBucket(report.ByModel, "gpt-5-mini", 1, 300, 100, 0.02)
}
