package store

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestPhase2JobsStepsAndRefCountedArtifacts(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-p2",
		Name:      "worker-1",
		PublicKey: "pk-p2",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	sess, err := s.UpsertSession(ctx, SessionRecord{
		ID:     "sess-p2",
		NodeID: node.ID,
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode,
		Title:  "Workflow session",
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	cmd, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
		ClientToken: "cmd-tok-p2",
		NodeID:      node.ID,
		SessionID:   sess.ID,
		Action:      "session.send",
	})
	if err != nil {
		t.Fatalf("CreateOrGetCommand: %v", err)
	}

	job, steps, err := s.CreateJobWithSteps(ctx, JobRecord{
		Title:           "Deploy Pipeline",
		Kind:            "workflow",
		NodeID:          node.ID,
		SessionID:       sess.ID,
		PayloadJSON:     json.RawMessage(`{"env":"staging"}`),
	}, []JobStepRecord{
		{
			StepKey: "build",
			Name:    "Build",
			NodeID:  node.ID,
			Engine:  "codex",
			Project: "agent-fleet",
			Prompt:  "run build",
		},
		{
			StepKey:   "test",
			Name:      "Test",
			NodeID:    node.ID,
			Engine:    "claude_code",
			Project:   "agent-fleet",
			Prompt:    "run tests",
			DependsOn: []string{"build"},
		},
	})
	if err != nil {
		t.Fatalf("CreateJobWithSteps: %v", err)
	}
	if len(steps) != 2 || steps[0].StepIndex != 0 || steps[1].StepIndex != 1 {
		t.Fatalf("unexpected steps created: %+v", steps)
	}
	if job.ExecutionState != "pending" || job.ValidationState != "pending" || job.AcceptanceState != "pending" {
		t.Fatalf("unexpected initial job states: %+v", job)
	}

	gotJob, gotSteps, err := s.GetJob(ctx, job.ID)
	if err != nil {
		t.Fatalf("GetJob: %v", err)
	}
	if gotJob.Title != "Deploy Pipeline" || len(gotSteps) != 2 || len(gotSteps[1].DependsOn) != 1 || gotSteps[1].DependsOn[0] != "build" {
		t.Fatalf("GetJob mismatch: job=%+v steps=%+v", gotJob, gotSteps)
	}
	if _, _, err := s.GetJob(ctx, "missing-job"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for missing job, got %v", err)
	}

	started := time.Now().UTC().Add(-time.Minute)
	finished := time.Now().UTC()
	if err := s.UpdateJobStep(
		ctx,
		steps[0].ID,
		"succeeded",
		cmd.ID,
		json.RawMessage(`{"ok":true}`),
		[]string{"art-1", "art-2"},
		"",
		&started,
		&finished,
	); err != nil {
		t.Fatalf("UpdateJobStep: %v", err)
	}

	byCmd, err := s.GetJobStepByCommandID(ctx, cmd.ID)
	if err != nil {
		t.Fatalf("GetJobStepByCommandID: %v", err)
	}
	if byCmd.ID != steps[0].ID || byCmd.Status != "succeeded" || len(byCmd.ArtifactIDs) != 2 {
		t.Fatalf("GetJobStepByCommandID mismatch: %+v", byCmd)
	}
	if _, err := s.GetJobStepByCommandID(ctx, "no-such-cmd"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for missing command step, got %v", err)
	}

	if err := s.UpdateJobStates(ctx, job.ID, "running", "running", "pending", "", "", nil); err != nil {
		t.Fatalf("UpdateJobStates partial: %v", err)
	}
	if err := s.UpdateJobStates(ctx, job.ID, "completed", "succeeded", "passed", "accepted", "", &finished); err != nil {
		t.Fatalf("UpdateJobStates final: %v", err)
	}
	if err := s.UpdateJobStates(ctx, "missing-job", "failed", "", "", "", "boom", nil); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound updating missing job, got %v", err)
	}

	completedJobs, err := s.ListJobs(ctx, "completed", 10)
	if err != nil || len(completedJobs) != 1 || completedJobs[0].AcceptanceState != "accepted" || completedJobs[0].FinishedAt == nil {
		t.Fatalf("ListJobs mismatch: %+v (%v)", completedJobs, err)
	}

	// Ref-counted artifact deletion test: two rows share the same sha256.
	now := time.Now().UTC()
	expSoon := now.Add(time.Minute)
	expLater := now.Add(2 * time.Hour)
	sharedHash := "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	uniqueHash := "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

	a1, err := s.CreateArtifact(ctx, ArtifactRecord{
		JobID:       job.ID,
		SessionID:   sess.ID,
		Name:        "log-1.txt",
		MimeType:    "text/plain",
		SizeBytes:   12,
		StoragePath: "aa/" + sharedHash,
		SHA256:      sharedHash,
		ExpiresAt:   &expSoon,
	})
	if err != nil {
		t.Fatalf("CreateArtifact a1: %v", err)
	}
	a2, err := s.CreateArtifact(ctx, ArtifactRecord{
		JobID:       job.ID,
		Name:        "log-2.txt",
		SizeBytes:   12,
		StoragePath: "aa/" + sharedHash,
		SHA256:      sharedHash,
		ExpiresAt:   &expLater,
	})
	if err != nil {
		t.Fatalf("CreateArtifact a2: %v", err)
	}
	a3, err := s.CreateArtifact(ctx, ArtifactRecord{
		SessionID:   sess.ID,
		Name:        "trace.json",
		SizeBytes:   20,
		StoragePath: "bb/" + uniqueHash,
		SHA256:      uniqueHash,
		ExpiresAt:   &expSoon,
	})
	if err != nil {
		t.Fatalf("CreateArtifact a3: %v", err)
	}

	gotA1, err := s.GetArtifact(ctx, a1.ID)
	if err != nil || gotA1.SHA256 != sharedHash {
		t.Fatalf("GetArtifact a1 mismatch: %+v (%v)", gotA1, err)
	}
	byJob, err := s.ListArtifacts(ctx, job.ID, "")
	if err != nil || len(byJob) != 2 {
		t.Fatalf("ListArtifacts by job expected 2, got %d (%v)", len(byJob), err)
	}
	bySess, err := s.ListArtifacts(ctx, "", sess.ID)
	if err != nil || len(bySess) != 2 {
		t.Fatalf("ListArtifacts by session expected 2, got %d (%v)", len(bySess), err)
	}

	// Expire a1 and a3, keeping a2 alive. Only uniqueHash should be returned for unlinking.
	gc1, err := s.DeleteExpiredArtifacts(ctx, now.Add(30*time.Minute))
	if err != nil {
		t.Fatalf("DeleteExpiredArtifacts pass 1: %v", err)
	}
	if len(gc1) != 1 || gc1[0] != uniqueHash {
		t.Fatalf("expected only %s unreferenced in pass 1, got %v", uniqueHash, gc1)
	}
	if _, err := s.GetArtifact(ctx, a1.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected a1 deleted, got %v", err)
	}
	if _, err := s.GetArtifact(ctx, a3.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected a3 deleted, got %v", err)
	}
	if _, err := s.GetArtifact(ctx, a2.ID); err != nil {
		t.Fatalf("expected a2 still present, got %v", err)
	}

	// Expire a2 as well -> sharedHash is now unreferenced.
	gc2, err := s.DeleteExpiredArtifacts(ctx, now.Add(3*time.Hour))
	if err != nil {
		t.Fatalf("DeleteExpiredArtifacts pass 2: %v", err)
	}
	if len(gc2) != 1 || gc2[0] != sharedHash {
		t.Fatalf("expected %s unreferenced in pass 2, got %v", sharedHash, gc2)
	}
}

func TestPhase2AssistantMemoriesSchedulesSettingsUsage(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-asst",
		Name:      "asst-box",
		PublicKey: "pk-asst",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	asstSess, err := s.UpsertSession(ctx, SessionRecord{
		ID:     "asst-1",
		Source: protocol.SourceAssistant,
		Engine: protocol.EngineGeneric,
		Title:  "Fleet Assistant",
	})
	if err != nil {
		t.Fatalf("UpsertSession assistant: %v", err)
	}
	_, err = s.UpsertSession(ctx, SessionRecord{
		ID:     "native-1",
		NodeID: node.ID,
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode,
		Title:  "Native Session",
	})
	if err != nil {
		t.Fatalf("UpsertSession native: %v", err)
	}

	base := time.Now().UTC().Add(-10 * time.Minute)
	for i, content := range []string{"hello", "hi there", "check nodes"} {
		role := "user"
		if i == 1 {
			role = "assistant"
		}
		if _, err := s.AppendAssistantMessage(ctx, AssistantMessageRecord{
			SessionID:    asstSess.ID,
			Role:         role,
			Content:      content,
			MetadataJSON: json.RawMessage(`{"idx":1}`),
			CreatedAt:    base.Add(time.Duration(i) * time.Second),
		}); err != nil {
			t.Fatalf("AppendAssistantMessage %d: %v", i, err)
		}
	}

	allMsgs, err := s.ListAssistantMessages(ctx, asstSess.ID, 0)
	if err != nil || len(allMsgs) != 3 || allMsgs[0].Content != "hello" || allMsgs[2].Content != "check nodes" {
		t.Fatalf("ListAssistantMessages all mismatch: %+v (%v)", allMsgs, err)
	}
	latestMsgs, err := s.ListAssistantMessages(ctx, asstSess.ID, 2)
	if err != nil || len(latestMsgs) != 2 || latestMsgs[0].Content != "hi there" || latestMsgs[1].Content != "check nodes" {
		t.Fatalf("ListAssistantMessages limit mismatch: %+v (%v)", latestMsgs, err)
	}

	asstSessions, err := s.ListAssistantSessions(ctx, 10)
	if err != nil || len(asstSessions) != 1 || asstSessions[0].ID != asstSess.ID {
		t.Fatalf("ListAssistantSessions mismatch: %+v (%v)", asstSessions, err)
	}

	// Memories
	m1, err := s.UpsertMemory(ctx, MemoryRecord{
		Scope:   "project",
		ScopeID: "agent-fleet",
		Key:     "deploy_target",
		Content: "Use 100% canary rollout",
		Tags:    []string{"ops", "release"},
	})
	if err != nil {
		t.Fatalf("UpsertMemory m1: %v", err)
	}
	m1Updated, err := s.UpsertMemory(ctx, MemoryRecord{
		Scope:   "project",
		ScopeID: "agent-fleet",
		Key:     "deploy_target",
		Content: "Use 50%_canary rollout",
		Tags:    []string{"ops", "canary"},
	})
	if err != nil {
		t.Fatalf("UpsertMemory update: %v", err)
	}
	if m1Updated.ID != m1.ID {
		t.Fatalf("expected upsert to preserve memory ID %s, got %s", m1.ID, m1Updated.ID)
	}

	foundMem, err := s.ListMemories(ctx, "project", "agent-fleet", "50%_canary")
	if err != nil || len(foundMem) != 1 || len(foundMem[0].Tags) != 2 {
		t.Fatalf("ListMemories LIKE query mismatch: %+v (%v)", foundMem, err)
	}
	if err := s.DeleteMemory(ctx, m1.ID); err != nil {
		t.Fatalf("DeleteMemory: %v", err)
	}
	if err := s.DeleteMemory(ctx, m1.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound deleting missing memory, got %v", err)
	}

	// Schedules
	dueAt := time.Now().UTC().Add(-time.Minute)
	futureAt := time.Now().UTC().Add(time.Hour)
	sch1, err := s.CreateSchedule(ctx, ScheduleRecord{
		Name:      "nightly-gc",
		CronExpr:  "0 2 * * *",
		Action:    "artifacts.gc",
		Payload:   json.RawMessage(`{"dry_run":false}`),
		NodeID:    node.ID,
		Enabled:   true,
		NextRunAt: &dueAt,
	})
	if err != nil {
		t.Fatalf("CreateSchedule sch1: %v", err)
	}
	if _, err := s.CreateSchedule(ctx, ScheduleRecord{
		Name:     "nightly-gc",
		CronExpr: "0 3 * * *",
		Action:   "noop",
	}); !errors.Is(err, ErrConflict) {
		t.Fatalf("expected ErrConflict on duplicate schedule name, got %v", err)
	}

	_, err = s.CreateSchedule(ctx, ScheduleRecord{
		Name:      "disabled-job",
		CronExpr:  "0 * * * *",
		Action:    "noop",
		Enabled:   false,
		NextRunAt: &dueAt,
	})
	if err != nil {
		t.Fatalf("CreateSchedule disabled: %v", err)
	}

	due, err := s.ListDueSchedules(ctx, time.Now().UTC())
	if err != nil || len(due) != 1 || due[0].ID != sch1.ID {
		t.Fatalf("ListDueSchedules mismatch: %+v (%v)", due, err)
	}

	runAt := time.Now().UTC()
	if err := s.MarkScheduleRun(ctx, sch1.ID, runAt, &futureAt); err != nil {
		t.Fatalf("MarkScheduleRun: %v", err)
	}
	dueAfter, err := s.ListDueSchedules(ctx, time.Now().UTC())
	if err != nil || len(dueAfter) != 0 {
		t.Fatalf("expected 0 due schedules after MarkScheduleRun, got %+v (%v)", dueAfter, err)
	}

	newCron := "30 2 * * *"
	newEnabled := false
	if err := s.UpdateSchedule(ctx, sch1.ID, SchedulePatch{
		CronExpr: &newCron,
		Enabled:  &newEnabled,
	}); err != nil {
		t.Fatalf("UpdateSchedule: %v", err)
	}
	gotSch, err := s.GetSchedule(ctx, sch1.ID)
	if err != nil || gotSch.CronExpr != newCron || gotSch.Enabled || gotSch.LastRunAt == nil {
		t.Fatalf("GetSchedule mismatch: %+v (%v)", gotSch, err)
	}

	allSchedules, err := s.ListSchedules(ctx)
	if err != nil || len(allSchedules) != 2 {
		t.Fatalf("ListSchedules expected 2, got %d (%v)", len(allSchedules), err)
	}
	if err := s.DeleteSchedule(ctx, sch1.ID); err != nil {
		t.Fatalf("DeleteSchedule: %v", err)
	}
	if _, err := s.GetSchedule(ctx, sch1.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound after DeleteSchedule, got %v", err)
	}

	// Settings
	if err := s.SetSetting(ctx, "assistant.model", json.RawMessage(`{"model":"claude-sonnet"}`), false); err != nil {
		t.Fatalf("SetSetting 1: %v", err)
	}
	if err := s.SetSetting(ctx, "assistant.model", json.RawMessage(`{"ciphertext":"abc"}`), true); err != nil {
		t.Fatalf("SetSetting 2: %v", err)
	}
	gotSet, err := s.GetSetting(ctx, "assistant.model")
	if err != nil || !gotSet.Encrypted || string(gotSet.ValueJSON) != `{"ciphertext":"abc"}` {
		t.Fatalf("GetSetting mismatch: %+v (%v)", gotSet, err)
	}
	if _, err := s.GetSetting(ctx, "missing.key"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for missing setting, got %v", err)
	}

	// Usage
	if err := s.RecordUsage(ctx, UsageRecord{
		SessionID: asstSess.ID,
		NodeID:    node.ID,
		Provider:  "anthropic",
		Model:     "claude-sonnet-4",
		TokensIn:  1200,
		TokensOut: 450,
		CostUSD:   0.015,
	}); err != nil {
		t.Fatalf("RecordUsage: %v", err)
	}
	var usageCount int
	if err := s.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM usage_ledger WHERE session_id = ?`, asstSess.ID).Scan(&usageCount); err != nil || usageCount != 1 {
		t.Fatalf("expected 1 usage_ledger row, got %d (%v)", usageCount, err)
	}
}
