package workflow

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	KindTask   = "task"
	KindPreset = "preset"
	KindDAG    = "dag"

	PresetDevReviewTestAccept = "dev-review-test-accept"

	maxLoggedJobs     = 64
	maxStepLogsPerJob = 1000
)

// Dispatcher sends an executable workflow step to a target node/session and returns the tracking command ID.
type Dispatcher interface {
	DispatchStep(ctx context.Context, job store.JobRecord, step store.JobStepRecord, promptWithContext string) (commandID string, err error)
	CancelStep(ctx context.Context, nodeID, commandID, jobID, stepID string) error
}

// StepSpec defines a single node in a custom DAG workflow creation request.
type StepSpec struct {
	StepKey   string   `json:"step_key"`
	Name      string   `json:"name"`
	NodeID    string   `json:"node_id,omitempty"`
	Engine    string   `json:"engine,omitempty"`
	Project   string   `json:"project,omitempty"`
	Prompt    string   `json:"prompt"`
	DependsOn []string `json:"depends_on,omitempty"`
}

// CreateJobRequest describes a task, preset workflow, or custom DAG workflow to create and start.
type CreateJobRequest struct {
	Title     string     `json:"title"`
	Kind      string     `json:"kind"`
	Preset    string     `json:"preset,omitempty"`
	NodeID    string     `json:"node_id,omitempty"`
	Engine    string     `json:"engine,omitempty"`
	Project   string     `json:"project,omitempty"`
	Prompt    string     `json:"prompt,omitempty"`
	Steps     []StepSpec `json:"steps,omitempty"`
	CreatedBy string     `json:"created_by,omitempty"`
}

// WorkflowUpdatedEvent is broadcast via SSE whenever a job or its steps change state.
type WorkflowUpdatedEvent struct {
	Job   store.JobRecord       `json:"job"`
	Steps []store.JobStepRecord `json:"steps"`
}

type jobLockEntry struct {
	mu   sync.Mutex
	refs int
}

type earlyCommandResult struct {
	status string
	output json.RawMessage
	errMsg string
}

// Engine coordinates DAG validation, step scheduling, command result handling, and operator transitions.
type Engine struct {
	db         *store.Store
	dispatcher Dispatcher
	broker     *realtime.Broker

	locksMu  sync.Mutex
	jobLocks map[string]*jobLockEntry

	inFlightMu   sync.Mutex
	inFlightCmds map[string]struct{}
	earlyResults map[string]earlyCommandResult

	logMu        sync.RWMutex
	stepLogs     map[string][]protocol.WorkflowStepLogPayload
	stepLogOrder []string

	terminalHookMu sync.RWMutex
	terminalHook   func(context.Context, store.JobRecord)
}

// NewEngine constructs a workflow Engine backed by db, dispatcher, and realtime broker.
func NewEngine(db *store.Store, dispatcher Dispatcher, broker *realtime.Broker) *Engine {
	return &Engine{
		db:           db,
		dispatcher:   dispatcher,
		broker:       broker,
		jobLocks:     make(map[string]*jobLockEntry),
		inFlightCmds: make(map[string]struct{}),
		earlyResults: make(map[string]earlyCommandResult),
		stepLogs:     make(map[string][]protocol.WorkflowStepLogPayload),
	}
}

// SetTerminalHook registers a callback invoked asynchronously whenever a workflow job
// transitions to a terminal execution state ("succeeded", "failed", or "cancelled").
func (e *Engine) SetTerminalHook(fn func(context.Context, store.JobRecord)) {
	if e == nil {
		return
	}
	e.terminalHookMu.Lock()
	e.terminalHook = fn
	e.terminalHookMu.Unlock()
}

func (e *Engine) notifyTerminalHook(job store.JobRecord) {
	if e == nil {
		return
	}
	e.terminalHookMu.RLock()
	fn := e.terminalHook
	e.terminalHookMu.RUnlock()
	if fn == nil {
		return
	}
	go func(j store.JobRecord) {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		fn(ctx, j)
	}(job)
}

// AppendStepLog stores a bounded per-job workflow step log entry in memory (max 1000 entries/job across 64 jobs).
func (e *Engine) AppendStepLog(ev protocol.WorkflowStepLogPayload) {
	if e == nil {
		return
	}
	jobID := strings.TrimSpace(ev.JobID)
	if jobID == "" {
		return
	}
	ev.JobID = jobID
	if ev.EmittedAt.IsZero() {
		ev.EmittedAt = time.Now().UTC()
	}
	ev.Text = protocol.RedactText(ev.Text)

	e.logMu.Lock()
	defer e.logMu.Unlock()

	if e.stepLogs == nil {
		e.stepLogs = make(map[string][]protocol.WorkflowStepLogPayload)
	}
	if _, exists := e.stepLogs[jobID]; !exists {
		for len(e.stepLogOrder) >= maxLoggedJobs {
			oldest := e.stepLogOrder[0]
			e.stepLogOrder = e.stepLogOrder[1:]
			delete(e.stepLogs, oldest)
		}
		e.stepLogOrder = append(e.stepLogOrder, jobID)
	}

	logs := e.stepLogs[jobID]
	if len(logs) >= maxStepLogsPerJob {
		keep := maxStepLogsPerJob - 1
		copy(logs, logs[len(logs)-keep:])
		logs = logs[:keep]
	}
	logs = append(logs, ev)
	e.stepLogs[jobID] = logs
}

// GetJobStepLogs returns a snapshot copy of buffered step logs for jobID.
func (e *Engine) GetJobStepLogs(jobID string) []protocol.WorkflowStepLogPayload {
	if e == nil {
		return []protocol.WorkflowStepLogPayload{}
	}
	jobID = strings.TrimSpace(jobID)
	if jobID == "" {
		return []protocol.WorkflowStepLogPayload{}
	}
	e.logMu.RLock()
	logs := e.stepLogs[jobID]
	if len(logs) == 0 {
		e.logMu.RUnlock()
		return []protocol.WorkflowStepLogPayload{}
	}
	out := make([]protocol.WorkflowStepLogPayload, len(logs))
	copy(out, logs)
	e.logMu.RUnlock()
	return out
}

func (e *Engine) lockJob(jobID string) func() {
	e.locksMu.Lock()
	entry, ok := e.jobLocks[jobID]
	if !ok {
		entry = &jobLockEntry{}
		e.jobLocks[jobID] = entry
	}
	entry.refs++
	e.locksMu.Unlock()

	entry.mu.Lock()
	return func() {
		entry.mu.Unlock()
		e.locksMu.Lock()
		entry.refs--
		if entry.refs <= 0 {
			delete(e.jobLocks, jobID)
		}
		e.locksMu.Unlock()
	}
}

// CreateAndStartJob validates the request, persists the job and steps, and dispatches all root steps.
func (e *Engine) CreateAndStartJob(ctx context.Context, req CreateJobRequest) (store.JobRecord, []store.JobStepRecord, error) {
	if e.db == nil {
		return store.JobRecord{}, nil, errors.New("workflow store is not configured")
	}
	if e.dispatcher == nil {
		return store.JobRecord{}, nil, errors.New("workflow dispatcher is not configured")
	}

	jobRec, stepRecs, err := buildJobAndSteps(req)
	if err != nil {
		return store.JobRecord{}, nil, err
	}

	createdJob, createdSteps, err := e.db.CreateJobWithSteps(ctx, jobRec, stepRecs)
	if err != nil {
		return store.JobRecord{}, nil, err
	}

	unlock := e.lockJob(createdJob.ID)
	defer unlock()

	if err := e.dispatchReadySteps(ctx, createdJob, createdSteps); err != nil {
		updatedJob, updatedSteps, getErr := e.db.GetJob(ctx, createdJob.ID)
		if getErr != nil {
			return createdJob, createdSteps, err
		}
		return updatedJob, updatedSteps, err
	}

	updatedJob, updatedSteps, err := e.db.GetJob(ctx, createdJob.ID)
	if err != nil {
		return createdJob, createdSteps, err
	}
	e.publishUpdated(updatedJob, updatedSteps)
	return updatedJob, updatedSteps, nil
}

// OnCommandResult reconciles a finished command result with its workflow step and advances downstream steps.
func (e *Engine) OnCommandResult(ctx context.Context, commandID string, status string, output json.RawMessage, errMsg string) (bool, error) {
	if e.db == nil {
		return false, errors.New("workflow store is not configured")
	}

	step, err := e.db.GetJobStepByCommandID(ctx, commandID)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			e.inFlightMu.Lock()
			if _, pending := e.inFlightCmds[commandID]; pending {
				if e.earlyResults == nil {
					e.earlyResults = make(map[string]earlyCommandResult)
				}
				e.earlyResults[commandID] = earlyCommandResult{
					status: status,
					output: output,
					errMsg: errMsg,
				}
				e.inFlightMu.Unlock()
				return true, nil
			}
			e.inFlightMu.Unlock()

			// Re-query once to avoid missing a commit that landed right as the in-flight entry was cleared.
			step, err = e.db.GetJobStepByCommandID(ctx, commandID)
			if err != nil {
				if errors.Is(err, store.ErrNotFound) {
					return false, nil
				}
				return false, err
			}
		} else {
			return false, err
		}
	}

	unlock := e.lockJob(step.JobID)
	defer unlock()

	if err := e.applyCommandResultLocked(ctx, step.JobID, step.ID, status, output, errMsg); err != nil {
		return true, err
	}
	return true, nil
}

func (e *Engine) applyCommandResultLocked(ctx context.Context, jobID, stepID, status string, output json.RawMessage, errMsg string) error {
	job, steps, err := e.db.GetJob(ctx, jobID)
	if err != nil {
		return err
	}

	// Re-locate the step inside the lock and ignore duplicate or post-termination deliveries.
	var currentStep *store.JobStepRecord
	for i := range steps {
		if steps[i].ID == stepID {
			currentStep = &steps[i]
			break
		}
	}
	if currentStep == nil {
		return nil
	}
	if isTerminalJobStatus(job.Status) || isTerminalStepStatus(currentStep.Status) {
		return nil
	}

	now := time.Now().UTC()
	summary, artifactIDs := extractStepOutput(output)
	e.recordStepUsage(ctx, job, *currentStep, output)
	succeeded := isSucceededStatus(status)

	if !succeeded {
		msg := strings.TrimSpace(errMsg)
		if msg == "" {
			msg = summary
		}
		if msg == "" {
			msg = fmt.Sprintf("step %s failed (%s)", currentStep.StepKey, status)
		}
		if err := e.db.UpdateJobStep(ctx, currentStep.ID, "failed", "", output, artifactIDs, msg, nil, &now); err != nil {
			return err
		}
		if err := e.failJobAndSkipPending(ctx, job, steps, *currentStep, msg, now); err != nil {
			return err
		}
		return nil
	}

	if err := e.db.UpdateJobStep(ctx, currentStep.ID, "succeeded", "", output, artifactIDs, "", nil, &now); err != nil {
		return err
	}

	// Reload steps with the updated output, artifact IDs, and succeeded status.
	steps, err = e.db.ListJobSteps(ctx, job.ID)
	if err != nil {
		return err
	}

	if allStepsSucceeded(steps) {
		valState := ""
		if hasValidationStep(steps) {
			valState = "passed"
		}
		if err := e.db.UpdateJobStates(ctx, job.ID, "succeeded", "succeeded", valState, "pending", "", &now); err != nil {
			return err
		}
		updatedJob, updatedSteps, err := e.db.GetJob(ctx, job.ID)
		if err != nil {
			return err
		}
		e.publishUpdated(updatedJob, updatedSteps)
		e.notifyTerminalHook(updatedJob)
		return nil
	}

	if err := e.dispatchReadySteps(ctx, job, steps); err != nil {
		return err
	}

	updatedJob, updatedSteps, err := e.db.GetJob(ctx, job.ID)
	if err != nil {
		return err
	}
	e.publishUpdated(updatedJob, updatedSteps)
	return nil
}

// AcceptJob records explicit operator acceptance for a job whose execution has succeeded.
func (e *Engine) AcceptJob(ctx context.Context, jobID string) (store.JobRecord, error) {
	if e.db == nil {
		return store.JobRecord{}, errors.New("workflow store is not configured")
	}

	unlock := e.lockJob(jobID)
	defer unlock()

	job, steps, err := e.db.GetJob(ctx, jobID)
	if err != nil {
		return store.JobRecord{}, err
	}
	if job.Status == "rejected" || job.AcceptanceState == "rejected" {
		return store.JobRecord{}, fmt.Errorf("job %s has already been rejected", jobID)
	}
	if job.ExecutionState != "succeeded" {
		return store.JobRecord{}, fmt.Errorf("job %s cannot be accepted while execution_state is %q", jobID, job.ExecutionState)
	}

	now := time.Now().UTC()
	if err := e.db.UpdateJobStates(ctx, jobID, "completed", "succeeded", "", "accepted", "", &now); err != nil {
		return store.JobRecord{}, err
	}
	updatedJob, updatedSteps, err := e.db.GetJob(ctx, jobID)
	if err != nil {
		return store.JobRecord{}, err
	}
	if len(updatedSteps) == 0 {
		updatedSteps = steps
	}
	e.publishUpdated(updatedJob, updatedSteps)
	return updatedJob, nil
}

// RejectJob records explicit operator rejection with a reason for a completed execution.
func (e *Engine) RejectJob(ctx context.Context, jobID, reason string) (store.JobRecord, error) {
	if e.db == nil {
		return store.JobRecord{}, errors.New("workflow store is not configured")
	}

	unlock := e.lockJob(jobID)
	defer unlock()

	job, _, err := e.db.GetJob(ctx, jobID)
	if err != nil {
		return store.JobRecord{}, err
	}
	if job.Status == "completed" || job.AcceptanceState == "accepted" {
		return store.JobRecord{}, fmt.Errorf("job %s has already been accepted", jobID)
	}
	if job.Status == "cancelled" {
		return store.JobRecord{}, fmt.Errorf("job %s has been cancelled", jobID)
	}
	if job.Status == "running" || job.ExecutionState == "running" {
		return store.JobRecord{}, fmt.Errorf("job %s is still running; cancel it before rejecting", jobID)
	}

	now := time.Now().UTC()
	if err := e.db.UpdateJobStates(ctx, jobID, "rejected", "", "", "rejected", strings.TrimSpace(reason), &now); err != nil {
		return store.JobRecord{}, err
	}
	updatedJob, updatedSteps, err := e.db.GetJob(ctx, jobID)
	if err != nil {
		return store.JobRecord{}, err
	}
	e.publishUpdated(updatedJob, updatedSteps)
	e.notifyTerminalHook(updatedJob)
	return updatedJob, nil
}

// CancelJob cancels all pending or running steps in the job and transitions the job to cancelled.
func (e *Engine) CancelJob(ctx context.Context, jobID string) (store.JobRecord, error) {
	if e.db == nil {
		return store.JobRecord{}, errors.New("workflow store is not configured")
	}

	unlock := e.lockJob(jobID)
	defer unlock()

	job, steps, err := e.db.GetJob(ctx, jobID)
	if err != nil {
		return store.JobRecord{}, err
	}
	if job.Status == "completed" || job.AcceptanceState == "accepted" {
		return store.JobRecord{}, fmt.Errorf("completed job %s cannot be cancelled", jobID)
	}
	if job.Status == "cancelled" {
		return job, nil
	}

	now := time.Now().UTC()
	for _, st := range steps {
		if st.Status == "pending" || st.Status == "running" {
			if st.CommandID != "" && e.dispatcher != nil {
				nodeID := strings.TrimSpace(st.NodeID)
				if nodeID == "" {
					nodeID = strings.TrimSpace(job.NodeID)
				}
				if nodeID != "" {
					_ = e.dispatcher.CancelStep(ctx, nodeID, st.CommandID, job.ID, st.ID)
				}
			}
			if err := e.db.UpdateJobStep(ctx, st.ID, "cancelled", "", nil, nil, "cancelled by operator", nil, &now); err != nil {
				return store.JobRecord{}, err
			}
		}
	}

	if err := e.db.UpdateJobStates(ctx, jobID, "cancelled", "cancelled", "", "", "", &now); err != nil {
		return store.JobRecord{}, err
	}
	updatedJob, updatedSteps, err := e.db.GetJob(ctx, jobID)
	if err != nil {
		return store.JobRecord{}, err
	}
	e.publishUpdated(updatedJob, updatedSteps)
	e.notifyTerminalHook(updatedJob)
	return updatedJob, nil
}

// RetryJob resets failed, cancelled, or skipped steps back to pending and dispatches any ready steps.
func (e *Engine) RetryJob(ctx context.Context, jobID string) (store.JobRecord, []store.JobStepRecord, error) {
	if e.db == nil {
		return store.JobRecord{}, nil, errors.New("workflow store is not configured")
	}
	if e.dispatcher == nil {
		return store.JobRecord{}, nil, errors.New("workflow dispatcher is not configured")
	}

	unlock := e.lockJob(jobID)
	defer unlock()

	job, steps, err := e.db.GetJob(ctx, jobID)
	if err != nil {
		return store.JobRecord{}, nil, err
	}
	if job.Status == "running" {
		return store.JobRecord{}, nil, fmt.Errorf("job %s is already running", jobID)
	}
	if job.Status == "completed" || job.AcceptanceState == "accepted" {
		return store.JobRecord{}, nil, fmt.Errorf("completed job %s cannot be retried", jobID)
	}

	resetCount := 0
	for _, st := range steps {
		if st.Status == "failed" || st.Status == "cancelled" || st.Status == "skipped" {
			if err := e.db.UpdateJobStep(ctx, st.ID, "pending", "", nil, nil, "", nil, nil); err != nil {
				return store.JobRecord{}, nil, err
			}
			resetCount++
		}
	}
	if resetCount == 0 && allStepsSucceeded(steps) {
		return store.JobRecord{}, nil, fmt.Errorf("job %s has no failed or cancelled steps to retry", jobID)
	}

	if err := e.db.UpdateJobStates(ctx, jobID, "running", "running", "pending", "pending", "", nil); err != nil {
		return store.JobRecord{}, nil, err
	}

	job, steps, err = e.db.GetJob(ctx, jobID)
	if err != nil {
		return store.JobRecord{}, nil, err
	}

	if err := e.dispatchReadySteps(ctx, job, steps); err != nil {
		updatedJob, updatedSteps, getErr := e.db.GetJob(ctx, jobID)
		if getErr != nil {
			return job, steps, err
		}
		return updatedJob, updatedSteps, err
	}

	updatedJob, updatedSteps, err := e.db.GetJob(ctx, jobID)
	if err != nil {
		return store.JobRecord{}, nil, err
	}
	e.publishUpdated(updatedJob, updatedSteps)
	return updatedJob, updatedSteps, nil
}

type dispatchOutcome struct {
	step      store.JobStepRecord
	commandID string
	err       error
}

func (e *Engine) dispatchReadySteps(ctx context.Context, job store.JobRecord, steps []store.JobStepRecord) error {
	stepsByKey := make(map[string]store.JobStepRecord, len(steps))
	for _, st := range steps {
		stepsByKey[st.StepKey] = st
	}

	var ready []store.JobStepRecord
	for _, st := range steps {
		if st.Status != "pending" {
			continue
		}
		if dependenciesSucceeded(st.DependsOn, stepsByKey) {
			ready = append(ready, st)
		}
	}
	if len(ready) == 0 {
		return nil
	}

	// Pre-assign command IDs in memory and track them as in-flight so fast
	// OnCommandResult callbacks never race ahead of DispatchStep returning or
	// violate job_steps.command_id's foreign key to commands(id).
	preAssigned := make([]string, len(ready))
	e.inFlightMu.Lock()
	if e.inFlightCmds == nil {
		e.inFlightCmds = make(map[string]struct{})
	}
	for i := range ready {
		// Always allocate a fresh command ID per dispatch attempt so retries never reuse a prior attempt's commands.id.
		ready[i].CommandID = uuid.NewString()
		preAssigned[i] = ready[i].CommandID
		e.inFlightCmds[preAssigned[i]] = struct{}{}
	}
	e.inFlightMu.Unlock()

	outcomes := make([]dispatchOutcome, len(ready))
	var wg sync.WaitGroup
	for i, st := range ready {
		wg.Add(1)
		go func(idx int, step store.JobStepRecord) {
			defer wg.Done()
			prompt := buildStepPromptWithContext(step, stepsByKey)
			cmdID, err := e.dispatcher.DispatchStep(ctx, job, step, prompt)
			if err == nil && strings.TrimSpace(cmdID) == "" {
				err = fmt.Errorf("dispatcher returned empty command ID for step %q", step.StepKey)
			}
			outcomes[idx] = dispatchOutcome{
				step:      step,
				commandID: cmdID,
				err:       err,
			}
		}(i, st)
	}
	wg.Wait()

	now := time.Now().UTC()
	var firstErr error
	var failedStep store.JobStepRecord
	for _, out := range outcomes {
		if out.err != nil {
			if firstErr == nil {
				firstErr = out.err
				failedStep = out.step
			}
			_ = e.db.UpdateJobStep(ctx, out.step.ID, "failed", "", nil, nil, out.err.Error(), &now, &now)
			continue
		}
		if err := e.db.UpdateJobStep(ctx, out.step.ID, "running", out.commandID, nil, nil, "", &now, nil); err != nil {
			if firstErr == nil {
				firstErr = err
				failedStep = out.step
			}
		}
	}

	type pendingEarlyResult struct {
		stepID string
		result earlyCommandResult
	}
	var poppedEarly []pendingEarlyResult
	e.inFlightMu.Lock()
	for _, out := range outcomes {
		if out.err != nil {
			continue
		}
		if res, ok := e.earlyResults[out.step.CommandID]; ok {
			poppedEarly = append(poppedEarly, pendingEarlyResult{stepID: out.step.ID, result: res})
		} else if out.commandID != out.step.CommandID {
			if res, ok := e.earlyResults[out.commandID]; ok {
				poppedEarly = append(poppedEarly, pendingEarlyResult{stepID: out.step.ID, result: res})
			}
		}
	}
	for _, cmdID := range preAssigned {
		delete(e.inFlightCmds, cmdID)
		delete(e.earlyResults, cmdID)
	}
	e.inFlightMu.Unlock()

	if firstErr != nil {
		latestSteps, err := e.db.ListJobSteps(ctx, job.ID)
		if err != nil {
			latestSteps = steps
		}
		_ = e.failJobAndSkipPending(ctx, job, latestSteps, failedStep, firstErr.Error(), now)
		return firstErr
	}

	if job.Status != "running" || job.ExecutionState != "running" {
		if err := e.db.UpdateJobStates(ctx, job.ID, "running", "running", "", "", "", nil); err != nil {
			return err
		}
	}

	for _, early := range poppedEarly {
		if err := e.applyCommandResultLocked(ctx, job.ID, early.stepID, early.result.status, early.result.output, early.result.errMsg); err != nil {
			return err
		}
	}
	return nil
}

func (e *Engine) failJobAndSkipPending(ctx context.Context, job store.JobRecord, steps []store.JobStepRecord, failedStep store.JobStepRecord, errMsg string, now time.Time) error {
	for _, st := range steps {
		if st.ID == failedStep.ID {
			continue
		}
		switch st.Status {
		case "pending":
			if err := e.db.UpdateJobStep(ctx, st.ID, "skipped", "", nil, nil, "skipped due to upstream failure", nil, &now); err != nil {
				return err
			}
		case "running":
			targetNode := strings.TrimSpace(st.NodeID)
			if targetNode == "" {
				targetNode = strings.TrimSpace(job.NodeID)
			}
			if e.dispatcher != nil && targetNode != "" && strings.TrimSpace(st.CommandID) != "" {
				_ = e.dispatcher.CancelStep(ctx, targetNode, st.CommandID, job.ID, st.ID)
			}
			if err := e.db.UpdateJobStep(ctx, st.ID, "cancelled", st.CommandID, nil, nil, "cancelled due to sibling step failure", nil, &now); err != nil {
				return err
			}
		}
	}

	valState := ""
	if isValidationStep(failedStep) {
		valState = "failed"
	}
	if err := e.db.UpdateJobStates(ctx, job.ID, "failed", "failed", valState, "", errMsg, &now); err != nil {
		return err
	}

	updatedJob, updatedSteps, err := e.db.GetJob(ctx, job.ID)
	if err != nil {
		return err
	}
	e.publishUpdated(updatedJob, updatedSteps)
	e.notifyTerminalHook(updatedJob)
	return nil
}

func (e *Engine) publishUpdated(job store.JobRecord, steps []store.JobStepRecord) {
	if e.broker == nil {
		return
	}
	e.broker.Publish("workflow.updated", WorkflowUpdatedEvent{
		Job:   job,
		Steps: steps,
	})
}

func buildJobAndSteps(req CreateJobRequest) (store.JobRecord, []store.JobStepRecord, error) {
	kind := strings.ToLower(strings.TrimSpace(req.Kind))
	if kind == "" {
		kind = KindTask
	}

	title := strings.TrimSpace(req.Title)
	if title == "" {
		switch {
		case strings.TrimSpace(req.Preset) != "":
			title = strings.TrimSpace(req.Preset)
		case strings.TrimSpace(req.Prompt) != "":
			title = "Task"
		default:
			title = "Workflow Job"
		}
	}

	var (
		steps   []store.JobStepRecord
		payload []byte
		err     error
	)

	switch kind {
	case KindTask:
		steps = []store.JobStepRecord{
			{
				StepIndex: 0,
				StepKey:   "run",
				Name:      "Run",
				NodeID:    req.NodeID,
				Engine:    req.Engine,
				Project:   req.Project,
				Prompt:    req.Prompt,
			},
		}
	case KindPreset:
		preset := strings.ToLower(strings.TrimSpace(req.Preset))
		if preset == "" {
			return store.JobRecord{}, nil, errors.New("preset is required when kind is \"preset\"")
		}
		if preset != PresetDevReviewTestAccept {
			return store.JobRecord{}, nil, fmt.Errorf("unsupported workflow preset %q", req.Preset)
		}
		steps = buildDevReviewTestAcceptSteps(req)
		payload, _ = json.Marshal(map[string]string{"preset": preset})
	case KindDAG:
		steps, err = buildValidatedDAGSteps(req)
		if err != nil {
			return store.JobRecord{}, nil, err
		}
	default:
		return store.JobRecord{}, nil, fmt.Errorf("unsupported job kind %q", req.Kind)
	}

	job := store.JobRecord{
		Title:           title,
		Kind:            kind,
		Status:          "pending",
		ExecutionState:  "pending",
		ValidationState: "pending",
		AcceptanceState: "pending",
		NodeID:          req.NodeID,
		PayloadJSON:     payload,
		CreatedBy:       req.CreatedBy,
	}
	return job, steps, nil
}

func buildDevReviewTestAcceptSteps(req CreateJobRequest) []store.JobStepRecord {
	basePrompt := strings.TrimSpace(req.Prompt)
	devPrompt := "Implement the requested task."
	reviewPrompt := "Review the changes produced in the dev step for correctness, edge cases, and code quality."
	testPrompt := "Run tests and validate all requirements for the changes."
	if basePrompt != "" {
		devPrompt = basePrompt
		reviewPrompt = "Review the implementation for: " + basePrompt
		testPrompt = "Test and validate the implementation for: " + basePrompt
	}

	return []store.JobStepRecord{
		{
			StepIndex: 0,
			StepKey:   "dev",
			Name:      "Develop",
			NodeID:    req.NodeID,
			Engine:    req.Engine,
			Project:   req.Project,
			Prompt:    devPrompt,
		},
		{
			StepIndex: 1,
			StepKey:   "review",
			Name:      "Review",
			NodeID:    req.NodeID,
			Engine:    req.Engine,
			Project:   req.Project,
			Prompt:    reviewPrompt,
			DependsOn: []string{"dev"},
		},
		{
			StepIndex: 2,
			StepKey:   "test",
			Name:      "Test",
			NodeID:    req.NodeID,
			Engine:    req.Engine,
			Project:   req.Project,
			Prompt:    testPrompt,
			DependsOn: []string{"review"},
		},
	}
}

// buildValidatedDAGSteps validates step keys, dependency references, and performs cycle detection via Kahn's algorithm.
func buildValidatedDAGSteps(req CreateJobRequest) ([]store.JobStepRecord, error) {
	if len(req.Steps) == 0 {
		return nil, errors.New("dag job must contain at least one step")
	}

	specsByKey := make(map[string]StepSpec, len(req.Steps))
	orderedKeys := make([]string, 0, len(req.Steps))

	for i, sp := range req.Steps {
		key := strings.TrimSpace(sp.StepKey)
		if key == "" {
			return nil, fmt.Errorf("step at index %d has empty step_key", i)
		}
		if _, exists := specsByKey[key]; exists {
			return nil, fmt.Errorf("duplicate step_key %q", key)
		}
		sp.StepKey = key
		if strings.TrimSpace(sp.Name) == "" {
			sp.Name = key
		}
		if sp.NodeID == "" {
			sp.NodeID = req.NodeID
		}
		if sp.Engine == "" {
			sp.Engine = req.Engine
		}
		if sp.Project == "" {
			sp.Project = req.Project
		}
		specsByKey[key] = sp
		orderedKeys = append(orderedKeys, key)
	}

	inDegree := make(map[string]int, len(orderedKeys))
	dependents := make(map[string][]string, len(orderedKeys))
	cleanDeps := make(map[string][]string, len(orderedKeys))

	for _, key := range orderedKeys {
		sp := specsByKey[key]
		seenDeps := make(map[string]struct{}, len(sp.DependsOn))
		var deps []string
		for _, rawDep := range sp.DependsOn {
			dep := strings.TrimSpace(rawDep)
			if dep == "" {
				return nil, fmt.Errorf("step %q contains an empty dependency key", key)
			}
			if dep == key {
				return nil, fmt.Errorf("workflow DAG contains a cycle: step %q depends on itself", key)
			}
			if _, exists := specsByKey[dep]; !exists {
				return nil, fmt.Errorf("step %q depends on unknown step %q", key, dep)
			}
			if _, dup := seenDeps[dep]; dup {
				continue
			}
			seenDeps[dep] = struct{}{}
			deps = append(deps, dep)
			inDegree[key]++
			dependents[dep] = append(dependents[dep], key)
		}
		cleanDeps[key] = deps
	}

	// Kahn's topological sort algorithm.
	queue := make([]string, 0, len(orderedKeys))
	for _, key := range orderedKeys {
		if inDegree[key] == 0 {
			queue = append(queue, key)
		}
	}

	sortedKeys := make([]string, 0, len(orderedKeys))
	for len(queue) > 0 {
		cur := queue[0]
		queue = queue[1:]
		sortedKeys = append(sortedKeys, cur)

		for _, next := range dependents[cur] {
			inDegree[next]--
			if inDegree[next] == 0 {
				queue = append(queue, next)
			}
		}
	}

	if len(sortedKeys) != len(orderedKeys) {
		return nil, errors.New("workflow DAG contains a cycle")
	}

	steps := make([]store.JobStepRecord, len(sortedKeys))
	for idx, key := range sortedKeys {
		sp := specsByKey[key]
		steps[idx] = store.JobStepRecord{
			StepIndex: idx,
			StepKey:   sp.StepKey,
			Name:      sp.Name,
			NodeID:    sp.NodeID,
			Engine:    sp.Engine,
			Project:   sp.Project,
			Prompt:    sp.Prompt,
			DependsOn: cleanDeps[key],
		}
	}
	return steps, nil
}

func dependenciesSucceeded(deps []string, stepsByKey map[string]store.JobStepRecord) bool {
	for _, depKey := range deps {
		dep, ok := stepsByKey[depKey]
		if !ok || dep.Status != "succeeded" {
			return false
		}
	}
	return true
}

func allStepsSucceeded(steps []store.JobStepRecord) bool {
	if len(steps) == 0 {
		return false
	}
	for _, st := range steps {
		if st.Status != "succeeded" {
			return false
		}
	}
	return true
}

func isValidationStep(step store.JobStepRecord) bool {
	key := strings.ToLower(strings.TrimSpace(step.StepKey))
	return key == "test" || key == "validate" ||
		strings.HasPrefix(key, "test_") || strings.HasPrefix(key, "test-") ||
		strings.HasPrefix(key, "validate_") || strings.HasPrefix(key, "validate-")
}

func hasValidationStep(steps []store.JobStepRecord) bool {
	for _, st := range steps {
		if isValidationStep(st) {
			return true
		}
	}
	return false
}

func isSucceededStatus(status string) bool {
	switch strings.ToLower(strings.TrimSpace(status)) {
	case "succeeded", "completed":
		return true
	default:
		return false
	}
}

func isTerminalJobStatus(status string) bool {
	switch status {
	case "failed", "cancelled", "completed", "rejected":
		return true
	default:
		return false
	}
}

func isTerminalStepStatus(status string) bool {
	switch status {
	case "succeeded", "failed", "cancelled", "skipped":
		return true
	default:
		return false
	}
}

type stepOutputEnvelope struct {
	Summary      string   `json:"summary"`
	Message      string   `json:"message"`
	Result       string   `json:"result"`
	Error        string   `json:"error"`
	ArtifactIDs  []string `json:"artifact_ids"`
	ArtifactID   string   `json:"artifact_id"`
	Model        string   `json:"model"`
	Provider     string   `json:"provider"`
	InputTokens  int64    `json:"input_tokens"`
	OutputTokens int64    `json:"output_tokens"`
	TokensIn     int64    `json:"tokens_in"`
	TokensOut    int64    `json:"tokens_out"`
	TotalTokens  int64    `json:"total_tokens"`
	CostUSD      float64  `json:"cost_usd"`
	Usage        *struct {
		Model        string  `json:"model"`
		Provider     string  `json:"provider"`
		InputTokens  int64   `json:"input_tokens"`
		OutputTokens int64   `json:"output_tokens"`
		TokensIn     int64   `json:"tokens_in"`
		TokensOut    int64   `json:"tokens_out"`
		TotalTokens  int64   `json:"total_tokens"`
		CostUSD      float64 `json:"cost_usd"`
	} `json:"usage"`
	Artifacts []struct {
		ID string `json:"id"`
	} `json:"artifacts"`
}

func (e *Engine) recordStepUsage(ctx context.Context, job store.JobRecord, step store.JobStepRecord, raw json.RawMessage) {
	if e.db == nil || len(raw) == 0 {
		return
	}
	var env stepOutputEnvelope
	if err := json.Unmarshal(raw, &env); err != nil {
		return
	}
	tokensIn := env.InputTokens
	if tokensIn == 0 {
		tokensIn = env.TokensIn
	}
	tokensOut := env.OutputTokens
	if tokensOut == 0 {
		tokensOut = env.TokensOut
	}
	totalTokens := env.TotalTokens
	costUSD := env.CostUSD
	model := strings.TrimSpace(env.Model)
	provider := strings.TrimSpace(env.Provider)
	if env.Usage != nil {
		if tokensIn == 0 {
			tokensIn = env.Usage.InputTokens
			if tokensIn == 0 {
				tokensIn = env.Usage.TokensIn
			}
		}
		if tokensOut == 0 {
			tokensOut = env.Usage.OutputTokens
			if tokensOut == 0 {
				tokensOut = env.Usage.TokensOut
			}
		}
		if totalTokens == 0 {
			totalTokens = env.Usage.TotalTokens
		}
		if costUSD == 0 {
			costUSD = env.Usage.CostUSD
		}
		if model == "" {
			model = strings.TrimSpace(env.Usage.Model)
		}
		if provider == "" {
			provider = strings.TrimSpace(env.Usage.Provider)
		}
	}
	if tokensIn == 0 && tokensOut == 0 && totalTokens > 0 {
		tokensOut = totalTokens
	}
	if tokensIn <= 0 && tokensOut <= 0 && costUSD <= 0 {
		return
	}
	if provider == "" {
		provider = strings.TrimSpace(step.Engine)
	}
	if provider == "" {
		provider = "workflow"
	}
	nodeID := strings.TrimSpace(step.NodeID)
	if nodeID == "" {
		nodeID = strings.TrimSpace(job.NodeID)
	}
	_ = e.db.RecordUsage(ctx, store.UsageRecord{
		SessionID: job.SessionID,
		NodeID:    nodeID,
		Provider:  provider,
		Model:     model,
		TokensIn:  tokensIn,
		TokensOut: tokensOut,
		CostUSD:   costUSD,
	})
}

func extractStepOutput(raw json.RawMessage) (string, []string) {
	trimmed := strings.TrimSpace(string(raw))
	if trimmed == "" || trimmed == "{}" || trimmed == "null" {
		return "", nil
	}

	var env stepOutputEnvelope
	if err := json.Unmarshal(raw, &env); err != nil {
		return trimmed, nil
	}

	summary := strings.TrimSpace(env.Summary)
	if summary == "" {
		summary = strings.TrimSpace(env.Message)
	}
	if summary == "" {
		summary = strings.TrimSpace(env.Result)
	}
	if summary == "" {
		summary = strings.TrimSpace(env.Error)
	}
	if summary == "" {
		summary = trimmed
	}

	seen := make(map[string]struct{})
	var artifactIDs []string
	addID := func(id string) {
		id = strings.TrimSpace(id)
		if id == "" {
			return
		}
		if _, ok := seen[id]; ok {
			return
		}
		seen[id] = struct{}{}
		artifactIDs = append(artifactIDs, id)
	}

	for _, id := range env.ArtifactIDs {
		addID(id)
	}
	addID(env.ArtifactID)
	for _, a := range env.Artifacts {
		addID(a.ID)
	}

	return summary, artifactIDs
}

func buildStepPromptWithContext(step store.JobStepRecord, stepsByKey map[string]store.JobStepRecord) string {
	if len(step.DependsOn) == 0 {
		return step.Prompt
	}

	var lines []string
	for _, depKey := range step.DependsOn {
		dep, ok := stepsByKey[depKey]
		if !ok {
			continue
		}
		summary, _ := extractStepOutput(dep.OutputJSON)
		var parts []string
		if summary != "" {
			parts = append(parts, "summary: "+summary)
		}
		if len(dep.ArtifactIDs) > 0 {
			parts = append(parts, "artifacts: ["+strings.Join(dep.ArtifactIDs, ", ")+"]")
		}
		if len(parts) == 0 {
			parts = append(parts, "status: "+dep.Status)
		}
		label := dep.StepKey
		if dep.Name != "" && dep.Name != dep.StepKey {
			label = fmt.Sprintf("%s (%s)", dep.StepKey, dep.Name)
		}
		lines = append(lines, fmt.Sprintf("- %s: %s", label, strings.Join(parts, " | ")))
	}

	if len(lines) == 0 {
		return step.Prompt
	}
	header := "[Upstream Step Results]\n" + strings.Join(lines, "\n")
	if strings.TrimSpace(step.Prompt) == "" {
		return header
	}
	return header + "\n\n" + step.Prompt
}
