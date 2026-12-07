package workflow

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

type dispatchedCall struct {
	JobID     string
	StepKey   string
	StepID    string
	CommandID string
	Prompt    string
}

type cancelCall struct {
	NodeID    string
	CommandID string
	JobID     string
	StepID    string
}

type fakeDispatcher struct {
	db     *store.Store
	nodeID string

	mu          sync.Mutex
	calls       []dispatchedCall
	cancelCalls []cancelCall
	seq         atomic.Int64

	onDispatch func(step store.JobStepRecord)
}

func newFakeDispatcher(db *store.Store, nodeID string) *fakeDispatcher {
	return &fakeDispatcher{
		db:     db,
		nodeID: nodeID,
	}
}

func (d *fakeDispatcher) DispatchStep(ctx context.Context, job store.JobRecord, step store.JobStepRecord, promptWithContext string) (string, error) {
	if d.onDispatch != nil {
		d.onDispatch(step)
	}

	n := d.seq.Add(1)
	cmdID := fmt.Sprintf("cmd-%s-%d", step.StepKey, n)

	nodeID := step.NodeID
	if nodeID == "" {
		nodeID = d.nodeID
	}
	if _, _, err := d.db.CreateOrGetCommand(ctx, store.CommandRecord{
		ID:          cmdID,
		ClientToken: cmdID,
		NodeID:      nodeID,
		Action:      "session.send",
		Status:      "running",
	}); err != nil {
		return "", err
	}

	d.mu.Lock()
	d.calls = append(d.calls, dispatchedCall{
		JobID:     job.ID,
		StepKey:   step.StepKey,
		StepID:    step.ID,
		CommandID: cmdID,
		Prompt:    promptWithContext,
	})
	d.mu.Unlock()

	return cmdID, nil
}

func (d *fakeDispatcher) CancelStep(_ context.Context, nodeID, commandID, jobID, stepID string) error {
	d.mu.Lock()
	d.cancelCalls = append(d.cancelCalls, cancelCall{
		NodeID:    nodeID,
		CommandID: commandID,
		JobID:     jobID,
		StepID:    stepID,
	})
	d.mu.Unlock()
	return nil
}

func (d *fakeDispatcher) CancelCalls() []cancelCall {
	d.mu.Lock()
	defer d.mu.Unlock()
	out := make([]cancelCall, len(d.cancelCalls))
	copy(out, d.cancelCalls)
	return out
}

func (d *fakeDispatcher) Calls() []dispatchedCall {
	d.mu.Lock()
	defer d.mu.Unlock()
	out := make([]dispatchedCall, len(d.calls))
	copy(out, d.calls)
	return out
}

func (d *fakeDispatcher) LatestCommandFor(stepKey string) (dispatchedCall, bool) {
	d.mu.Lock()
	defer d.mu.Unlock()
	for i := len(d.calls) - 1; i >= 0; i-- {
		if d.calls[i].StepKey == stepKey {
			return d.calls[i], true
		}
	}
	return dispatchedCall{}, false
}

func setupTestEnv(t *testing.T) (*store.Store, *realtime.Broker, *fakeDispatcher, *Engine, string) {
	t.Helper()
	db, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	t.Cleanup(func() {
		if err := db.Close(); err != nil {
			t.Errorf("close store: %v", err)
		}
	})

	nodeID := "node-wf-1"
	if _, err := db.UpsertNode(context.Background(), store.NodeRecord{
		ID:        nodeID,
		Name:      "worker-1",
		PublicKey: "pk-wf-1",
		Status:    "online",
	}); err != nil {
		t.Fatalf("upsert node: %v", err)
	}

	broker := realtime.NewBroker()
	disp := newFakeDispatcher(db, nodeID)
	eng := NewEngine(db, disp, broker)
	return db, broker, disp, eng, nodeID
}

func drainEvents(ch <-chan realtime.Event) []realtime.Event {
	var out []realtime.Event
	for {
		select {
		case ev := <-ch:
			out = append(out, ev)
		default:
			return out
		}
	}
}

func TestCreateAndStartJob_RejectsCyclicAndInvalidDAGs(t *testing.T) {
	_, _, _, eng, nodeID := setupTestEnv(t)
	ctx := context.Background()

	cases := []struct {
		name string
		req  CreateJobRequest
	}{
		{
			name: "two-node cycle A->B->A",
			req: CreateJobRequest{
				Title:  "Cyclic DAG",
				Kind:   KindDAG,
				NodeID: nodeID,
				Steps: []StepSpec{
					{StepKey: "A", Prompt: "step A", DependsOn: []string{"B"}},
					{StepKey: "B", Prompt: "step B", DependsOn: []string{"A"}},
				},
			},
		},
		{
			name: "three-node cycle with root",
			req: CreateJobRequest{
				Title:  "3-Cycle DAG",
				Kind:   KindDAG,
				NodeID: nodeID,
				Steps: []StepSpec{
					{StepKey: "root", Prompt: "root"},
					{StepKey: "A", Prompt: "A", DependsOn: []string{"root", "C"}},
					{StepKey: "B", Prompt: "B", DependsOn: []string{"A"}},
					{StepKey: "C", Prompt: "C", DependsOn: []string{"B"}},
				},
			},
		},
		{
			name: "self dependency",
			req: CreateJobRequest{
				Title:  "Self Cycle",
				Kind:   KindDAG,
				NodeID: nodeID,
				Steps: []StepSpec{
					{StepKey: "A", Prompt: "A", DependsOn: []string{"A"}},
				},
			},
		},
		{
			name: "unknown dependency",
			req: CreateJobRequest{
				Title:  "Missing Dep",
				Kind:   KindDAG,
				NodeID: nodeID,
				Steps: []StepSpec{
					{StepKey: "A", Prompt: "A", DependsOn: []string{"missing"}},
				},
			},
		},
		{
			name: "duplicate step_key",
			req: CreateJobRequest{
				Title:  "Duplicate Keys",
				Kind:   KindDAG,
				NodeID: nodeID,
				Steps: []StepSpec{
					{StepKey: "A", Prompt: "first"},
					{StepKey: "A", Prompt: "second"},
				},
			},
		},
		{
			name: "empty step_key",
			req: CreateJobRequest{
				Title:  "Empty Key",
				Kind:   KindDAG,
				NodeID: nodeID,
				Steps: []StepSpec{
					{StepKey: " ", Prompt: "blank"},
				},
			},
		},
		{
			name: "unknown preset",
			req: CreateJobRequest{
				Title:  "Bad Preset",
				Kind:   KindPreset,
				Preset: "unknown-preset",
				NodeID: nodeID,
			},
		},
		{
			name: "unknown kind",
			req: CreateJobRequest{
				Title:  "Bad Kind",
				Kind:   "unknown-kind",
				NodeID: nodeID,
			},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if _, _, err := eng.CreateAndStartJob(ctx, tc.req); err == nil {
				t.Fatalf("expected error for %s, got nil", tc.name)
			}
		})
	}
}

func TestDiamondDAG_ParallelDispatchAndUpstreamContextInjection(t *testing.T) {
	db, broker, disp, eng, nodeID := setupTestEnv(t)
	ctx := context.Background()

	_, evCh, unsub := broker.Subscribe()
	defer unsub()

	// Verify B and C are dispatched concurrently via a barrier inside DispatchStep.
	var bcEntered atomic.Int32
	bcBothArrived := make(chan struct{})
	disp.onDispatch = func(step store.JobStepRecord) {
		if step.StepKey == "B" || step.StepKey == "C" {
			if bcEntered.Add(1) == 2 {
				close(bcBothArrived)
			}
			select {
			case <-bcBothArrived:
			case <-time.After(2 * time.Second):
			}
		}
	}

	job, steps, err := eng.CreateAndStartJob(ctx, CreateJobRequest{
		Title:   "Diamond Build",
		Kind:    KindDAG,
		NodeID:  nodeID,
		Engine:  "codex",
		Project: "agent-fleet",
		Steps: []StepSpec{
			{StepKey: "A", Name: "Plan", Prompt: "Create design plan"},
			{StepKey: "B", Name: "Backend", Prompt: "Implement backend", DependsOn: []string{"A"}},
			{StepKey: "C", Name: "Frontend", Prompt: "Implement frontend", DependsOn: []string{"A"}},
			{StepKey: "D", Name: "Integrate", Prompt: "Integrate backend and frontend", DependsOn: []string{"B", "C"}},
		},
	})
	if err != nil {
		t.Fatalf("CreateAndStartJob: %v", err)
	}
	if len(steps) != 4 {
		t.Fatalf("expected 4 steps, got %d", len(steps))
	}
	if job.Status != "running" || job.ExecutionState != "running" {
		t.Fatalf("expected running job, got status=%s exec=%s", job.Status, job.ExecutionState)
	}

	// Only A should have dispatched initially.
	calls := disp.Calls()
	if len(calls) != 1 || calls[0].StepKey != "A" {
		t.Fatalf("expected only step A dispatched initially, got %+v", calls)
	}

	// Complete A -> B and C should dispatch concurrently.
	handled, err := eng.OnCommandResult(ctx, calls[0].CommandID, "succeeded", json.RawMessage(`{"summary":"design ready","artifact_ids":["art-a1"]}`), "")
	if err != nil || !handled {
		t.Fatalf("OnCommandResult(A): handled=%v err=%v", handled, err)
	}

	select {
	case <-bcBothArrived:
	case <-time.After(2 * time.Second):
		t.Fatal("expected B and C to dispatch concurrently")
	}

	calls = disp.Calls()
	if len(calls) != 3 {
		t.Fatalf("expected 3 dispatches (A, B, C), got %+v", calls)
	}
	callB, okB := disp.LatestCommandFor("B")
	callC, okC := disp.LatestCommandFor("C")
	if !okB || !okC {
		t.Fatalf("expected both B and C to be dispatched")
	}
	if !strings.Contains(callB.Prompt, "design ready") || !strings.Contains(callB.Prompt, "art-a1") {
		t.Fatalf("expected A context injected into B prompt, got %q", callB.Prompt)
	}

	// Complete B only -> D must NOT dispatch yet.
	handled, err = eng.OnCommandResult(ctx, callB.CommandID, "succeeded", json.RawMessage(`{"summary":"backend API ready","artifact_ids":["art-b1","art-b2"]}`), "")
	if err != nil || !handled {
		t.Fatalf("OnCommandResult(B): handled=%v err=%v", handled, err)
	}
	if _, okD := disp.LatestCommandFor("D"); okD {
		t.Fatal("step D dispatched before C succeeded")
	}

	// Complete C -> D MUST dispatch now with B and C summaries & artifact IDs injected.
	handled, err = eng.OnCommandResult(ctx, callC.CommandID, "succeeded", json.RawMessage(`{"summary":"frontend UI ready","artifact_ids":["art-c1"]}`), "")
	if err != nil || !handled {
		t.Fatalf("OnCommandResult(C): handled=%v err=%v", handled, err)
	}
	callD, okD := disp.LatestCommandFor("D")
	if !okD {
		t.Fatal("expected step D to dispatch after B and C succeeded")
	}
	for _, want := range []string{"backend API ready", "art-b1", "art-b2", "frontend UI ready", "art-c1", "Integrate backend and frontend"} {
		if !strings.Contains(callD.Prompt, want) {
			t.Fatalf("expected %q in D prompt, got:\n%s", want, callD.Prompt)
		}
	}

	// Complete D -> job transitions to succeeded.
	handled, err = eng.OnCommandResult(ctx, callD.CommandID, "succeeded", json.RawMessage(`{"summary":"integrated"}`), "")
	if err != nil || !handled {
		t.Fatalf("OnCommandResult(D): handled=%v err=%v", handled, err)
	}

	finalJob, finalSteps, err := db.GetJob(ctx, job.ID)
	if err != nil {
		t.Fatalf("GetJob: %v", err)
	}
	if finalJob.Status != "succeeded" || finalJob.ExecutionState != "succeeded" || finalJob.AcceptanceState != "pending" {
		t.Fatalf("unexpected final job states: %+v", finalJob)
	}
	for _, st := range finalSteps {
		if st.Status != "succeeded" {
			t.Fatalf("expected step %s succeeded, got %s", st.StepKey, st.Status)
		}
	}

	// Unknown command ID returns handled=false, err=nil.
	handled, err = eng.OnCommandResult(ctx, "unknown-cmd-id", "succeeded", nil, "")
	if err != nil || handled {
		t.Fatalf("expected handled=false, err=nil for unknown command, got handled=%v err=%v", handled, err)
	}

	events := drainEvents(evCh)
	if len(events) < 5 {
		t.Fatalf("expected workflow.updated SSE events, got %d", len(events))
	}
	for _, ev := range events {
		if ev.Type != "workflow.updated" {
			t.Fatalf("unexpected SSE event type %q", ev.Type)
		}
	}
}

func TestFailureShortCircuitAndRetryRecovery(t *testing.T) {
	db, _, disp, eng, nodeID := setupTestEnv(t)
	ctx := context.Background()

	job, _, err := eng.CreateAndStartJob(ctx, CreateJobRequest{
		Title:  "Diamond Retry",
		Kind:   KindDAG,
		NodeID: nodeID,
		Steps: []StepSpec{
			{StepKey: "A", Prompt: "step A"},
			{StepKey: "B", Prompt: "step B", DependsOn: []string{"A"}},
			{StepKey: "C", Prompt: "step C", DependsOn: []string{"A"}},
			{StepKey: "D", Prompt: "step D", DependsOn: []string{"B", "C"}},
		},
	})
	if err != nil {
		t.Fatalf("CreateAndStartJob: %v", err)
	}

	callA, _ := disp.LatestCommandFor("A")
	if _, err := eng.OnCommandResult(ctx, callA.CommandID, "succeeded", json.RawMessage(`{"summary":"A ok"}`), ""); err != nil {
		t.Fatalf("complete A: %v", err)
	}

	callB, _ := disp.LatestCommandFor("B")
	callC, _ := disp.LatestCommandFor("C")

	// C succeeds, B fails -> D must never dispatch and must be marked skipped.
	if _, err := eng.OnCommandResult(ctx, callC.CommandID, "succeeded", json.RawMessage(`{"summary":"C ok","artifact_ids":["art-c"]}`), ""); err != nil {
		t.Fatalf("complete C: %v", err)
	}
	if _, err := eng.OnCommandResult(ctx, callB.CommandID, "failed", nil, "unit test failure in B"); err != nil {
		t.Fatalf("fail B: %v", err)
	}

	if _, okD := disp.LatestCommandFor("D"); okD {
		t.Fatal("step D should not dispatch after B failed")
	}

	failedJob, failedSteps, err := db.GetJob(ctx, job.ID)
	if err != nil {
		t.Fatalf("GetJob: %v", err)
	}
	if failedJob.Status != "failed" || failedJob.ExecutionState != "failed" {
		t.Fatalf("expected failed job states, got status=%s exec=%s", failedJob.Status, failedJob.ExecutionState)
	}
	if !strings.Contains(failedJob.Error, "unit test failure in B") {
		t.Fatalf("expected error message propagated to job, got %q", failedJob.Error)
	}
	for _, st := range failedSteps {
		if st.StepKey == "D" && st.Status != "skipped" {
			t.Fatalf("expected step D skipped, got %s", st.Status)
		}
	}

	// RetryJob should keep A and C succeeded, reset B and D to pending, and re-dispatch ONLY B.
	callsBeforeRetry := len(disp.Calls())
	retriedJob, _, err := eng.RetryJob(ctx, job.ID)
	if err != nil {
		t.Fatalf("RetryJob: %v", err)
	}
	if retriedJob.Status != "running" || retriedJob.ExecutionState != "running" {
		t.Fatalf("expected running job after retry, got %+v", retriedJob)
	}
	callsAfterRetry := disp.Calls()[callsBeforeRetry:]
	if len(callsAfterRetry) != 1 || callsAfterRetry[0].StepKey != "B" {
		t.Fatalf("expected only step B re-dispatched on retry, got %+v", callsAfterRetry)
	}

	// Now B succeeds -> D dispatches and succeeds -> job finishes cleanly.
	if _, err := eng.OnCommandResult(ctx, callsAfterRetry[0].CommandID, "succeeded", json.RawMessage(`{"summary":"B fixed","artifact_ids":["art-b-retry"]}`), ""); err != nil {
		t.Fatalf("complete retried B: %v", err)
	}
	callD, okD := disp.LatestCommandFor("D")
	if !okD {
		t.Fatal("expected step D to dispatch after retried B succeeded")
	}
	if !strings.Contains(callD.Prompt, "B fixed") || !strings.Contains(callD.Prompt, "art-c") {
		t.Fatalf("expected upstream B & C context in D prompt, got:\n%s", callD.Prompt)
	}
	if _, err := eng.OnCommandResult(ctx, callD.CommandID, "succeeded", json.RawMessage(`{"summary":"D ok"}`), ""); err != nil {
		t.Fatalf("complete D: %v", err)
	}

	recoveredJob, _, err := db.GetJob(ctx, job.ID)
	if err != nil {
		t.Fatalf("GetJob after recovery: %v", err)
	}
	if recoveredJob.Status != "succeeded" || recoveredJob.ExecutionState != "succeeded" {
		t.Fatalf("expected succeeded job after retry recovery, got %+v", recoveredJob)
	}
}

func TestPresetDevReviewTestAccept_AndOperatorTransitions(t *testing.T) {
	db, _, disp, eng, nodeID := setupTestEnv(t)
	ctx := context.Background()

	// 1. Happy path: dev -> review -> test -> AcceptJob
	job1, steps1, err := eng.CreateAndStartJob(ctx, CreateJobRequest{
		Title:  "Auth Feature",
		Kind:   KindPreset,
		Preset: PresetDevReviewTestAccept,
		NodeID: nodeID,
		Engine: "claude_code",
		Prompt: "Implement JWT refresh rotation",
	})
	if err != nil {
		t.Fatalf("CreateAndStartJob preset: %v", err)
	}
	if len(steps1) != 3 || steps1[0].StepKey != "dev" || steps1[1].StepKey != "review" || steps1[2].StepKey != "test" {
		t.Fatalf("unexpected preset steps: %+v", steps1)
	}

	callDev, _ := disp.LatestCommandFor("dev")
	if _, err := eng.OnCommandResult(ctx, callDev.CommandID, "succeeded", json.RawMessage(`{"summary":"implemented refresh rotation","artifact_ids":["art-dev"]}`), ""); err != nil {
		t.Fatalf("complete dev: %v", err)
	}
	callReview, ok := disp.LatestCommandFor("review")
	if !ok {
		t.Fatal("expected review step to dispatch after dev")
	}
	if _, err := eng.OnCommandResult(ctx, callReview.CommandID, "succeeded", json.RawMessage(`{"summary":"LGTM, minor edge case fixed"}`), ""); err != nil {
		t.Fatalf("complete review: %v", err)
	}
	callTest, ok := disp.LatestCommandFor("test")
	if !ok {
		t.Fatal("expected test step to dispatch after review")
	}
	if _, err := eng.OnCommandResult(ctx, callTest.CommandID, "succeeded", json.RawMessage(`{"summary":"all 42 tests passed"}`), ""); err != nil {
		t.Fatalf("complete test: %v", err)
	}

	// Verify 3-state model before operator decision.
	awaitingAccept, _, err := db.GetJob(ctx, job1.ID)
	if err != nil {
		t.Fatalf("GetJob awaiting accept: %v", err)
	}
	if awaitingAccept.Status != "succeeded" ||
		awaitingAccept.ExecutionState != "succeeded" ||
		awaitingAccept.ValidationState != "passed" ||
		awaitingAccept.AcceptanceState != "pending" {
		t.Fatalf("unexpected 3-state values before accept: %+v", awaitingAccept)
	}

	acceptedJob, err := eng.AcceptJob(ctx, job1.ID)
	if err != nil {
		t.Fatalf("AcceptJob: %v", err)
	}
	if acceptedJob.AcceptanceState != "accepted" || acceptedJob.Status != "completed" {
		t.Fatalf("unexpected accepted job state: %+v", acceptedJob)
	}

	// 2. RejectJob path + validation_state=failed when test step fails
	job2, _, err := eng.CreateAndStartJob(ctx, CreateJobRequest{
		Title:  "Reject Path",
		Kind:   KindPreset,
		Preset: PresetDevReviewTestAccept,
		NodeID: nodeID,
		Prompt: "Add caching layer",
	})
	if err != nil {
		t.Fatalf("CreateAndStartJob job2: %v", err)
	}
	cDev2, _ := disp.LatestCommandFor("dev")
	_, _ = eng.OnCommandResult(ctx, cDev2.CommandID, "succeeded", json.RawMessage(`{"summary":"dev done"}`), "")
	cRev2, _ := disp.LatestCommandFor("review")
	_, _ = eng.OnCommandResult(ctx, cRev2.CommandID, "succeeded", json.RawMessage(`{"summary":"review ok"}`), "")
	cTest2, _ := disp.LatestCommandFor("test")
	_, _ = eng.OnCommandResult(ctx, cTest2.CommandID, "failed", nil, "integration test failed")

	valFailedJob, _, err := db.GetJob(ctx, job2.ID)
	if err != nil {
		t.Fatalf("GetJob job2 failed: %v", err)
	}
	if valFailedJob.ValidationState != "failed" || valFailedJob.ExecutionState != "failed" {
		t.Fatalf("expected validation_state=failed and execution_state=failed, got %+v", valFailedJob)
	}

	// Retry job2 so test passes, then RejectJob.
	if _, _, err := eng.RetryJob(ctx, job2.ID); err != nil {
		t.Fatalf("RetryJob job2: %v", err)
	}
	cTest2Retry, _ := disp.LatestCommandFor("test")
	_, _ = eng.OnCommandResult(ctx, cTest2Retry.CommandID, "succeeded", json.RawMessage(`{"summary":"tests passed"}`), "")

	rejectedJob, err := eng.RejectJob(ctx, job2.ID, "missing cache invalidation metrics")
	if err != nil {
		t.Fatalf("RejectJob: %v", err)
	}
	if rejectedJob.AcceptanceState != "rejected" || rejectedJob.Status != "rejected" || rejectedJob.Error != "missing cache invalidation metrics" {
		t.Fatalf("unexpected rejected job state: %+v", rejectedJob)
	}
	if _, err := eng.AcceptJob(ctx, job2.ID); err == nil {
		t.Fatal("expected AcceptJob to fail on already rejected job")
	}

	// 3. CancelJob path & single-task kind
	job3, steps3, err := eng.CreateAndStartJob(ctx, CreateJobRequest{
		Title:  "Single Task Cancel",
		NodeID: nodeID,
		Prompt: "Long running analysis",
	})
	if err != nil {
		t.Fatalf("CreateAndStartJob task: %v", err)
	}
	if job3.Kind != KindTask || len(steps3) != 1 || steps3[0].StepKey != "run" {
		t.Fatalf("expected single task step 'run', got kind=%s steps=%+v", job3.Kind, steps3)
	}

	cancelledJob, err := eng.CancelJob(ctx, job3.ID)
	if err != nil {
		t.Fatalf("CancelJob: %v", err)
	}
	if cancelledJob.Status != "cancelled" || cancelledJob.ExecutionState != "cancelled" {
		t.Fatalf("unexpected cancelled job state: %+v", cancelledJob)
	}
	_, cancelledSteps, err := db.GetJob(ctx, job3.ID)
	if err != nil {
		t.Fatalf("GetJob cancelled: %v", err)
	}
	if cancelledSteps[0].Status != "cancelled" {
		t.Fatalf("expected step cancelled, got %s", cancelledSteps[0].Status)
	}

	// Late command result after cancellation must not flip job back to succeeded.
	cTask, _ := disp.LatestCommandFor("run")
	if _, err := eng.OnCommandResult(ctx, cTask.CommandID, "succeeded", json.RawMessage(`{"summary":"late"}`), ""); err != nil {
		t.Fatalf("late OnCommandResult: %v", err)
	}
	afterLate, _, _ := db.GetJob(ctx, job3.ID)
	if afterLate.Status != "cancelled" {
		t.Fatalf("expected job to stay cancelled after late result, got %s", afterLate.Status)
	}

	// Verify CancelJob invoked CancelStep on the running step's command.
	cancels := disp.CancelCalls()
	if len(cancels) != 1 || cancels[0].CommandID != cTask.CommandID || cancels[0].JobID != job3.ID {
		t.Fatalf("expected CancelStep call for %s, got %+v", cTask.CommandID, cancels)
	}

	// Verify jobLocks map did not leak entries after operations completed.
	eng.locksMu.Lock()
	lockCount := len(eng.jobLocks)
	eng.locksMu.Unlock()
	if lockCount != 0 {
		t.Fatalf("expected jobLocks to evict idle entries, got %d", lockCount)
	}

	// Verify OnCommandResult records usage_ledger when step output contains token/cost metrics.
	jobUsage, _, err := eng.CreateAndStartJob(ctx, CreateJobRequest{
		Title:  "Usage Test",
		NodeID: nodeID,
		Engine: "codex",
		Prompt: "count tokens",
	})
	if err != nil {
		t.Fatalf("CreateAndStartJob usage: %v", err)
	}
	cUsage, _ := disp.LatestCommandFor("run")
	if _, err := eng.OnCommandResult(ctx, cUsage.CommandID, "succeeded", json.RawMessage(`{"summary":"done","model":"gpt-5","input_tokens":150,"output_tokens":45,"cost_usd":0.004}`), ""); err != nil {
		t.Fatalf("OnCommandResult usage: %v", err)
	}
	usageSummary, err := db.GetUsageSummary(ctx, 1)
	if err != nil {
		t.Fatalf("GetUsageSummary: %v", err)
	}
	if usageSummary.TotalTokensIn < 150 || usageSummary.TotalTokensOut < 45 || usageSummary.TotalCostUSD < 0.004 {
		t.Fatalf("expected recorded workflow usage in ledger, got %+v", usageSummary)
	}
	_ = jobUsage

	// Invalid job ID checks.
	if _, err := eng.AcceptJob(ctx, "missing-job"); !errors.Is(err, store.ErrNotFound) {
		t.Fatalf("expected ErrNotFound on AcceptJob, got %v", err)
	}
}

func TestStepLogBufferBoundsAndEviction(t *testing.T) {
	_, _, _, eng, _ := setupTestEnv(t)

	// Per-job cap at 1000 entries + secret redaction.
	for i := 1; i <= 1050; i++ {
		eng.AppendStepLog(protocol.WorkflowStepLogPayload{
			JobID:  "job-cap",
			StepID: "step-1",
			Seq:    int64(i),
			Stream: "stdout",
			Text:   "line API_KEY=secret123456",
		})
	}
	logs := eng.GetJobStepLogs("job-cap")
	if len(logs) != maxStepLogsPerJob {
		t.Fatalf("expected %d logs after cap, got %d", maxStepLogsPerJob, len(logs))
	}
	if logs[0].Seq != 51 || logs[len(logs)-1].Seq != 1050 {
		t.Fatalf("expected ring slice [51..1050], got [%d..%d]", logs[0].Seq, logs[len(logs)-1].Seq)
	}
	if strings.Contains(logs[0].Text, "secret123456") || !strings.Contains(logs[0].Text, "[REDACTED]") {
		t.Fatalf("expected secret redacted in step log, got %q", logs[0].Text)
	}

	// Cross-job cap at 64 jobs evicts oldest job buffers.
	for j := 1; j <= 70; j++ {
		eng.AppendStepLog(protocol.WorkflowStepLogPayload{
			JobID:  fmt.Sprintf("evict-job-%02d", j),
			StepID: "step-1",
			Seq:    1,
			Stream: "info",
			Text:   "hello",
		})
	}
	if got := eng.GetJobStepLogs("job-cap"); len(got) != 0 {
		t.Fatalf("expected job-cap evicted after 70 newer jobs, got %d", len(got))
	}
	if got := eng.GetJobStepLogs("evict-job-06"); len(got) != 0 {
		t.Fatalf("expected evict-job-06 evicted, got %d", len(got))
	}
	if got := eng.GetJobStepLogs("evict-job-70"); len(got) != 1 {
		t.Fatalf("expected evict-job-70 retained, got %d", len(got))
	}
}
