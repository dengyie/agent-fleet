package muse

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
)

func TestMuseClientCRUDIdempotencySSRFAndApprovalRevision(t *testing.T) {
	ctx := context.Background()
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	t.Cleanup(func() { _ = st.Close() })

	key := make([]byte, 32)
	for i := range key {
		key[i] = byte(i + 11)
	}
	kr, err := hubcrypto.NewKeyRing(key)
	if err != nil {
		t.Fatalf("NewKeyRing: %v", err)
	}

	// 1. SSRF rejection when allowPrivate is false.
	strictSvc := NewService(st, kr, nil)
	synthCookie := "session_id=" + strings.Join([]string{"synth", "muse", "cookie", "01"}, "_")
	if _, err := strictSvc.AddOrUpdateAccount(ctx, "blocked-local", "muse", synthCookie, AccountConfig{
		BaseURL: "http://127.0.0.1:9999",
	}); !errors.Is(err, monitor.ErrSSRFBlocked) {
		t.Fatalf("expected SSRF error for loopback base_url, got %v", err)
	}
	if _, err := strictSvc.AddOrUpdateAccount(ctx, "blocked-meta", "muse", synthCookie, AccountConfig{
		BaseURL: "http://169.254.169.254/latest",
	}); !errors.Is(err, monitor.ErrSSRFBlocked) {
		t.Fatalf("expected SSRF error for metadata host, got %v", err)
	}

	// 2. Account CRUD lifecycle (cookies never leak in AccountDTO).
	var mockReqCount atomic.Int64
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mockReqCount.Add(1)
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"ok": true})
	}))
	defer srv.Close()

	svc := NewService(st, kr, nil)
	svc.SetAllowPrivateForTest(true)

	dto, err := svc.AddOrUpdateAccount(ctx, "wave3-acc", "muse", synthCookie, AccountConfig{
		BaseURL:     srv.URL,
		AutoApprove: false,
	})
	if err != nil {
		t.Fatalf("AddOrUpdateAccount: %v", err)
	}
	rawDTO, _ := json.Marshal(dto)
	if strings.Contains(string(rawDTO), synthCookie) {
		t.Fatalf("AccountDTO leaked cookie material: %s", rawDTO)
	}

	accounts, err := svc.ListAccounts(ctx)
	if err != nil || len(accounts) != 1 || accounts[0].ID != dto.ID {
		t.Fatalf("ListAccounts: got %+v, err=%v", accounts, err)
	}

	if err := svc.UpdateAccountConfig(ctx, dto.ID, AccountConfig{BaseURL: srv.URL, AutoApprove: true}, "active"); err != nil {
		t.Fatalf("UpdateAccountConfig: %v", err)
	}
	accounts, err = svc.ListAccounts(ctx)
	if err != nil || !accounts[0].AutoApprove {
		t.Fatalf("expected updated AutoApprove=true, got %+v (err=%v)", accounts, err)
	}

	// 3. Idempotency cache hit & conflict detection.
	tokenKey := dto.ID + "\x00tok-w3-1"
	svc.storeIdempotency(tokenKey, "sess-1", hashString("hello"), map[string]any{"message_id": "m-1"})
	if cached, hit, err := svc.checkIdempotency(tokenKey, "sess-1", hashString("hello")); err != nil || !hit || cached["message_id"] != "m-1" {
		t.Fatalf("expected idempotency hit for matching payload, got cached=%+v hit=%v err=%v", cached, hit, err)
	}
	if _, _, err := svc.checkIdempotency(tokenKey, "sess-1", hashString("different")); !errors.Is(err, ErrIdempotencyConflict) {
		t.Fatalf("expected ErrIdempotencyConflict for mismatched text, got %v", err)
	}
	if _, _, err := svc.checkIdempotency(tokenKey, "sess-2", hashString("hello")); !errors.Is(err, ErrIdempotencyConflict) {
		t.Fatalf("expected ErrIdempotencyConflict for mismatched session, got %v", err)
	}
	// Cached hit returns directly without hitting upstream client.
	before := mockReqCount.Load()
	got, err := svc.SendMessage(ctx, dto.ID, "sess-1", "hello", "tok-w3-1")
	if err != nil || got["message_id"] != "m-1" {
		t.Fatalf("SendMessage cached hit failed: got=%+v err=%v", got, err)
	}
	if mockReqCount.Load() != before {
		t.Fatalf("expected no upstream call on idempotency hit")
	}

	// 4. Approval revision tracking & deletion.
	svc.rememberApprovalRevision(dto.ID, "ap-w3-1", 42)
	if rev := svc.getApprovalRevision(dto.ID, "ap-w3-1"); rev != 42 {
		t.Fatalf("expected approval revision 42, got %d", rev)
	}
	if err := svc.DeleteAccount(ctx, dto.ID); err != nil {
		t.Fatalf("DeleteAccount: %v", err)
	}
	accounts, err = svc.ListAccounts(ctx)
	if err != nil || len(accounts) != 0 {
		t.Fatalf("expected 0 accounts after delete, got %+v (err=%v)", accounts, err)
	}
}
