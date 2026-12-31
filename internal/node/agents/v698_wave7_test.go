package agents

import (
	"encoding/json"
	"testing"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestWave7JSONLCursorRoundTripAndTurnTimeline(t *testing.T) {
	// 1. JSONL source cursor round-trip and invalid rejection.
	fp := "0123456789abcdef"
	cursor := encodeJSONLSourceCursor(fp, 256, 4096, 3)
	gotFP, gotPrefix, gotOffset, gotOrdinal, err := decodeJSONLSourceCursor(cursor)
	if err != nil {
		t.Fatalf("decodeJSONLSourceCursor valid: %v", err)
	}
	if gotFP != fp || gotPrefix != 256 || gotOffset != 4096 || gotOrdinal != 3 {
		t.Fatalf("unexpected decoded cursor: %q %d %d %d", gotFP, gotPrefix, gotOffset, gotOrdinal)
	}
	for _, bad := range []string{
		"",
		"j2.0123456789abcdef.1.1.0",
		"j1.short.1.1.0",
		"j1.zzzzzzzzzzzzzzzz.1.1.0",
		encodeJSONLSourceCursor(fp, 300, 10, 0),
		encodeJSONLSourceCursor(fp, 16, 10, 1000),
	} {
		if _, _, _, _, err := decodeJSONLSourceCursor(bad); err == nil {
			t.Fatalf("expected error for invalid cursor %q", bad)
		}
	}

	// 2. turnTimelineCollector observes plan, subagent, tool_call, and test_summary.
	collector := newTurnTimelineCollector()
	emitObj := func(kind string, obj map[string]any) {
		raw, _ := json.Marshal(obj)
		collector.observe(protocol.TranscriptEvent{Kind: kind, Payload: raw})
	}
	emitObj("turn.started", map[string]any{"turn_id": "nt-7"})
	emitObj("plan_update", map[string]any{
		"items": []any{
			map[string]any{"id": "p1", "label": "Split adapter", "status": "completed"},
		},
	})
	emitObj("subagent_event", map[string]any{
		"subagent_id": "sa-1",
		"name":        "auditor",
		"role":        "research",
		"status":      "completed",
		"summary":     "all clear",
	})
	emitObj("tool_call", map[string]any{
		"call_id": "call-1",
		"command": "go test ./internal/node/agents",
	})
	emitObj("tool_result", map[string]any{
		"call_id":   "call-1",
		"exit_code": 0,
		"output":    "--- PASS: TestA (0.01s)\n--- PASS: TestB (0.02s)\n--- SKIP: TestC (0.00s)\n",
	})

	snap := collector.snapshot("fallback")
	if snap.nativeTurnID != "nt-7" {
		t.Fatalf("expected nativeTurnID nt-7, got %q", snap.nativeTurnID)
	}
	if len(snap.plan) != 1 || snap.plan[0].Status != "completed" {
		t.Fatalf("unexpected plan snapshot: %+v", snap.plan)
	}
	if len(snap.subagents) != 1 || snap.subagents[0].Name != "auditor" {
		t.Fatalf("unexpected subagents snapshot: %+v", snap.subagents)
	}
	if snap.testSummary == nil || snap.testSummary.Passed != 2 || snap.testSummary.Skipped != 1 || snap.testSummary.Status != "passed" {
		t.Fatalf("unexpected test summary: %+v", snap.testSummary)
	}

	// 3. parseTestRunnerSummary covers pytest, vitest, playwright, and failed go test.
	cases := []struct {
		name    string
		command string
		output  string
		exit    int64
		passed  int
		failed  int
		skipped int
		status  string
	}{
		{"pytest", "pytest -q", "12 passed, 2 skipped in 0.4s", 0, 12, 0, 2, "passed"},
		{"vitest", "npx vitest run", "Tests  8 passed | 1 failed (9)", 1, 8, 1, 0, "failed"},
		{"playwright", "npx playwright test", "74 passed (1.8m)", 0, 74, 0, 0, "passed"},
		{"go_fail", "go test ./...", "--- PASS: TestOne\n--- FAIL: TestTwo\n", 1, 1, 1, 0, "failed"},
	}
	for _, tc := range cases {
		sum := parseTestRunnerSummary(tc.command, tc.output, true, tc.exit, tc.exit != 0, "")
		if sum == nil || sum.Passed != tc.passed || sum.Failed != tc.failed || sum.Skipped != tc.skipped || sum.Status != tc.status {
			t.Fatalf("%s: unexpected summary %+v", tc.name, sum)
		}
	}
}
