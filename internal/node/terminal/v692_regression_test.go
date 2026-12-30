package terminal

import (
	"context"
	"encoding/base64"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestManagerOpenCustomTerminalIDAndDuplicateReject(t *testing.T) {
	workDir := t.TempDir()
	cfg := testEnabledConfig()
	mgr := NewManager(cfg, testAllowTempValidator(workDir), nil, nil)
	t.Cleanup(mgr.CloseAll)

	customID := "term-custom-v692"
	resp, err := mgr.Open(context.Background(), protocol.TerminalOpenRequest{
		TerminalID: customID,
		SessionID:  "sess-v692",
		WorkDir:    workDir,
		Cols:       80,
		Rows:       24,
	})
	if err != nil {
		t.Fatalf("Open with custom terminal_id: %v", err)
	}
	if resp.TerminalID != customID {
		t.Fatalf("TerminalID = %q, want %q", resp.TerminalID, customID)
	}

	if _, err := mgr.Open(context.Background(), protocol.TerminalOpenRequest{
		TerminalID: customID,
		SessionID:  "sess-v692",
		WorkDir:    workDir,
	}); err == nil {
		t.Fatal("expected duplicate terminal_id to be rejected")
	}
}

func TestManagerNaturalExitAndConcurrentCloseRace(t *testing.T) {
	workDir := t.TempDir()
	cfg := testEnabledConfig()
	exits := newExitCollector()
	mgr := NewManager(cfg, testAllowTempValidator(workDir), nil, exits.onExit)
	t.Cleanup(mgr.CloseAll)

	resp, err := mgr.Open(context.Background(), protocol.TerminalOpenRequest{
		SessionID: "sess-race",
		WorkDir:   workDir,
		Cols:      80,
		Rows:      24,
	})
	if err != nil {
		t.Fatalf("Open: %v", err)
	}

	// Trigger natural shell exit concurrently with mgr.Close.
	var wg sync.WaitGroup
	wg.Add(2)
	go func() {
		defer wg.Done()
		_ = mgr.WriteInput(resp.TerminalID, base64.StdEncoding.EncodeToString([]byte("exit\r")))
	}()
	go func() {
		defer wg.Done()
		time.Sleep(50 * time.Millisecond)
		_ = mgr.Close(resp.TerminalID)
	}()
	wg.Wait()

	if _, ok := exits.waitFor(resp.TerminalID, 15*time.Second); !ok {
		t.Fatalf("expected exit event for %s", resp.TerminalID)
	}
}
