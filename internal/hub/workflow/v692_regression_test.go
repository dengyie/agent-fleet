package workflow

import (
	"context"
	"encoding/json"
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
)

type fastResultDispatcher struct {
	db     *store.Store
	nodeID string
	eng    *Engine
}

func (d *fastResultDispatcher) DispatchStep(ctx context.Context, _ store.JobRecord, step store.JobStepRecord, _ string) (string, error) {
	cmdID := step.CommandID
	if _, _, err := d.db.CreateOrGetCommand(ctx, store.CommandRecord{
		ID:          cmdID,
		ClientToken: cmdID,
		NodeID:      d.nodeID,
		Action:      "workflow.run_step",
		Status:      "running",
	}); err != nil {
		return "", err
	}
	// Fire OnCommandResult synchronously before DispatchStep returns.
	// Must neither drop the result nor deadlock on the parent's job lock.
	handled, err := d.eng.OnCommandResult(ctx, cmdID, "succeeded", json.RawMessage(`{"summary":"instant"}`), "")
	if err != nil {
		return "", err
	}
	if !handled {
		return "", errors.New("expected instant OnCommandResult to be handled")
	}
	return cmdID, nil
}

func (d *fastResultDispatcher) CancelStep(_ context.Context, _, _, _, _ string) error {
	return nil
}

func TestDispatchReadyStepsFastCommandResultRace(t *testing.T) {
	db, broker, _, eng, nodeID := setupTestEnv(t)
	eng.dispatcher = &fastResultDispatcher{db: db, nodeID: nodeID, eng: eng}

	ctx := context.Background()
	job, steps, err := eng.CreateAndStartJob(ctx, CreateJobRequest{
		Title:  "Fast Result Job",
		Kind:   KindTask,
		NodeID: nodeID,
		Steps: []StepSpec{
			{StepKey: "only", Name: "Instant Step", Prompt: "run fast"},
		},
	})
	if err != nil {
		t.Fatalf("CreateAndStartJob: %v", err)
	}
	if job.Status != "succeeded" || job.ExecutionState != "succeeded" {
		t.Fatalf("expected job succeeded after fast synchronous result, got status=%s exec=%s", job.Status, job.ExecutionState)
	}
	if len(steps) != 1 || steps[0].Status != "succeeded" {
		t.Fatalf("expected step succeeded, got %+v", steps)
	}
	_ = broker
}

type partialFailDispatcher struct {
	db           *store.Store
	nodeID       string
	stepAEntered chan struct{}
	mu           sync.Mutex
	cancels      []cancelCall
	dispatched   atomic.Int32
}

func (d *partialFailDispatcher) DispatchStep(ctx context.Context, _ store.JobRecord, step store.JobStepRecord, _ string) (string, error) {
	d.dispatched.Add(1)
	if step.StepKey == "B" {
		<-d.stepAEntered
		return "", errors.New("step B dispatch boom")
	}
	cmdID := step.CommandID
	if _, _, err := d.db.CreateOrGetCommand(ctx, store.CommandRecord{
		ID:          cmdID,
		ClientToken: cmdID,
		NodeID:      d.nodeID,
		Action:      "workflow.run_step",
		Status:      "running",
	}); err != nil {
		return "", err
	}
	close(d.stepAEntered)
	return cmdID, nil
}

func (d *partialFailDispatcher) CancelStep(_ context.Context, nodeID, commandID, jobID, stepID string) error {
	d.mu.Lock()
	d.cancels = append(d.cancels, cancelCall{
		NodeID:    nodeID,
		CommandID: commandID,
		JobID:     jobID,
		StepID:    stepID,
	})
	d.mu.Unlock()
	return nil
}

func TestParallelFailureCancelsRunningSibling(t *testing.T) {
	db, _, _, eng, nodeID := setupTestEnv(t)
	disp := &partialFailDispatcher{
		db:           db,
		nodeID:       nodeID,
		stepAEntered: make(chan struct{}),
	}
	eng.dispatcher = disp

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	job, steps, err := eng.CreateAndStartJob(ctx, CreateJobRequest{
		Title:  "Parallel Partial Failure",
		Kind:   KindDAG,
		NodeID: nodeID,
		Steps: []StepSpec{
			{StepKey: "A", Name: "Step A", Prompt: "run A"},
			{StepKey: "B", Name: "Step B", Prompt: "fail B"},
		},
	})
	if err == nil {
		t.Fatal("expected CreateAndStartJob error when step B fails to dispatch")
	}
	if job.Status != "failed" {
		t.Fatalf("expected job failed, got %s", job.Status)
	}
	statusByKey := make(map[string]string, len(steps))
	var stepAID, stepACmdID string
	for _, st := range steps {
		statusByKey[st.StepKey] = st.Status
		if st.StepKey == "A" {
			stepAID = st.ID
			stepACmdID = st.CommandID
		}
	}
	if statusByKey["A"] != "cancelled" || statusByKey["B"] != "failed" {
		t.Fatalf("unexpected step statuses: %+v", statusByKey)
	}
	disp.mu.Lock()
	cancels := append([]cancelCall(nil), disp.cancels...)
	disp.mu.Unlock()
	if len(cancels) != 1 || cancels[0].StepID != stepAID || cancels[0].CommandID != stepACmdID {
		t.Fatalf("expected CancelStep for running sibling A (%s/%s), got %+v", stepAID, stepACmdID, cancels)
	}
}
