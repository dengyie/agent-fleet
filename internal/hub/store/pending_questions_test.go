package store

import (
	"context"
	"encoding/json"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestPendingSessionQuestionGenerationAndAnswerRecoveryFilter(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	if _, err := st.UpsertNode(ctx, NodeRecord{ID: "node-question", Name: "node-question", PublicKey: "pk", Status: "online"}); err != nil {
		t.Fatal(err)
	}
	if _, err := st.UpsertSession(ctx, SessionRecord{ID: "session-question", NodeID: "node-question", Source: protocol.SourceAssistant, Engine: protocol.EngineClaudeCode, Title: "question"}); err != nil {
		t.Fatal(err)
	}
	question := protocol.QuestionRequestPayload{SessionID: "session-question", RequestID: "request-question", Prompt: "Pick", CreatedAt: time.Now().UTC()}
	firstGeneration, err := st.SavePendingSessionQuestion(ctx, question)
	if err != nil {
		t.Fatalf("save pending question: %v", err)
	}
	question.CreatedAt = question.CreatedAt.Add(time.Second)
	secondGeneration, err := st.SavePendingSessionQuestion(ctx, question)
	if err != nil || firstGeneration != secondGeneration {
		t.Fatalf("identical question changed generation: %q vs %q err=%v", firstGeneration, secondGeneration, err)
	}
	rows, err := st.ListPendingSessionQuestions(ctx)
	if err != nil || len(rows) != 1 || rows[0].Generation != firstGeneration {
		t.Fatalf("unexpected pending question rows: %+v err=%v", rows, err)
	}

	args, err := json.Marshal(map[string]any{
		"session_id": "session-question", "request_id": "request-question", "answer": "yes",
		"question_generation": firstGeneration,
	})
	if err != nil {
		t.Fatal(err)
	}
	if _, created, err := st.CreateSessionAnswerCommand(ctx, CommandRecord{
		ClientToken: "answer-question", NodeID: "node-question", SessionID: "session-question",
		Action: "session.answer", Args: args, Status: "pending",
	}, "request-question", firstGeneration); err != nil || !created {
		t.Fatalf("create answer command: created=%v err=%v", created, err)
	}
	rows, err = st.ListPendingSessionQuestions(ctx)
	if err != nil || len(rows) != 0 {
		t.Fatalf("answer generation remained recoverable: %+v err=%v", rows, err)
	}
	var remaining int
	if err := st.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM pending_session_questions WHERE session_id=?`, "session-question").Scan(&remaining); err != nil || remaining != 0 {
		t.Fatalf("answered question row was not deleted: remaining=%d err=%v", remaining, err)
	}
}

func TestPendingSessionQuestionRecoveryFiltersCommittedAnswerBeforeCleanup(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	if _, err := st.UpsertNode(ctx, NodeRecord{ID: "node-question-crash", Name: "node-question-crash", PublicKey: "pk", Status: "online"}); err != nil {
		t.Fatal(err)
	}
	if _, err := st.UpsertSession(ctx, SessionRecord{ID: "session-question-crash", NodeID: "node-question-crash", Source: protocol.SourceAssistant, Engine: protocol.EngineClaudeCode, Title: "question"}); err != nil {
		t.Fatal(err)
	}
	question := protocol.QuestionRequestPayload{SessionID: "session-question-crash", RequestID: "request-question", Prompt: "Pick"}
	generation, err := st.SavePendingSessionQuestion(ctx, question)
	if err != nil {
		t.Fatal(err)
	}
	args, _ := json.Marshal(map[string]any{"session_id": question.SessionID, "request_id": question.RequestID, "question_generation": generation})
	if _, _, err := st.CreateOrGetCommand(ctx, CommandRecord{
		ClientToken: "answer-before-cleanup", NodeID: "node-question-crash", SessionID: question.SessionID,
		Action: "session.answer", Args: args, Status: "pending",
	}); err != nil {
		t.Fatal(err)
	}
	rows, err := st.ListPendingSessionQuestions(ctx)
	if err != nil || len(rows) != 0 {
		t.Fatalf("committed matching answer did not suppress restart recovery: %+v err=%v", rows, err)
	}
	var durableCount int
	if err := st.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM pending_session_questions WHERE session_id=?`, question.SessionID).Scan(&durableCount); err != nil || durableCount != 1 {
		t.Fatalf("crash window was not represented in database: count=%d err=%v", durableCount, err)
	}
}

func TestPendingSessionQuestionAnswerGenerationDoesNotDeleteReplacement(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	if _, err := st.UpsertNode(ctx, NodeRecord{ID: "node-question-race", Name: "node-question-race", PublicKey: "pk", Status: "online"}); err != nil {
		t.Fatal(err)
	}
	if _, err := st.UpsertSession(ctx, SessionRecord{ID: "session-question-race", NodeID: "node-question-race", Source: protocol.SourceAssistant, Engine: protocol.EngineClaudeCode, Title: "question"}); err != nil {
		t.Fatal(err)
	}
	question := protocol.QuestionRequestPayload{SessionID: "session-question-race", RequestID: "request-question", Prompt: "Old"}
	oldGeneration, err := st.SavePendingSessionQuestion(ctx, question)
	if err != nil {
		t.Fatal(err)
	}
	question.Prompt = "Replacement"
	newGeneration, err := st.SavePendingSessionQuestion(ctx, question)
	if err != nil || oldGeneration == newGeneration {
		t.Fatalf("changed question did not get new generation: %q -> %q err=%v", oldGeneration, newGeneration, err)
	}
	args, _ := json.Marshal(map[string]any{"session_id": question.SessionID, "request_id": question.RequestID, "answer": "yes", "question_generation": oldGeneration})
	if _, created, err := st.CreateSessionAnswerCommand(ctx, CommandRecord{
		ClientToken: "answer-old-question", NodeID: "node-question-race", SessionID: question.SessionID,
		Action: "session.answer", Args: args, Status: "pending",
	}, question.RequestID, oldGeneration); err == nil || created {
		t.Fatalf("stale generation unexpectedly created answer command: created=%v err=%v", created, err)
	}
	rows, err := st.ListPendingSessionQuestions(ctx)
	if err != nil || len(rows) != 1 || rows[0].Generation != newGeneration {
		t.Fatalf("replacement question was lost: %+v err=%v", rows, err)
	}
}
