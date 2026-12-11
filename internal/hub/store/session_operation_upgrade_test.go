package store

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"path/filepath"
	"testing"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

// These fixtures use the published schema-10 options shape and v1 digests, not
// the current options serializer. Presence backfill must never rewrite them.
func TestSchema11PreservesSchema10OperationDigestAndReplay(t *testing.T) {
	for _, profile := range []struct {
		slot    int
		options string
		digest  string
	}{
		{0, `{"account_slot":0,"rotation_group":"","model":"native-model","effort":"high","mode":"plan"}`, "b67e62df4aa964dbaded0fea00f0c452fb77df6461ec8dcc66052b142c952b7f"},
		{3, `{"account_slot":3,"rotation_group":"","model":"native-model","effort":"high","mode":"plan"}`, "9f513fea42b867f3828ad9150d5918941ee9688506e99f0baafebf58b8ec5ed3"},
	} {
		for _, receiptKind := range []string{"direct", "queued", "pruned-terminal"} {
			t.Run(fmt.Sprintf("slot-%d/%s", profile.slot, receiptKind), func(t *testing.T) {
				ctx := context.Background()
				dir := t.TempDir()
				db, err := sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(dir, "fleet.db"), "_pragma=foreign_keys(ON)"))
				if err != nil {
					t.Fatal(err)
				}
				defer db.Close()
				if err := applyMigrations(ctx, db, coreMigrations[:10], false); err != nil {
					t.Fatalf("apply schema 10: %v", err)
				}
				const token = "schema10-replay-token"
				const prompt = " preserve 原样\n"
				const now = "2026-12-12T00:00:00.000000000Z"
				exec := func(query string, args ...any) {
					t.Helper()
					if _, err := db.ExecContext(ctx, query, args...); err != nil {
						t.Fatalf("seed schema10 fixture: %v", err)
					}
				}
				exec(`INSERT INTO users(id,username,password_hash,role,disabled,created_at,updated_at) VALUES('operator','operator','hash','admin',0,?,?)`, now, now)
				exec(`INSERT INTO nodes(id,name,public_key,created_at,updated_at) VALUES('node','node','test-key',?,?)`, now, now)
				exec(`INSERT INTO sessions(id,node_id,source,engine,native_id,account_slot,created_at,updated_at) VALUES('session','node','native_agent','claude_code','native-upgrade',?,?,?)`, profile.slot, now, now)
				state, commandID, queueID := "dispatched", "command", ""
				switch receiptKind {
				case "queued":
					state, commandID, queueID = "queued", "", "queue"
					exec(`INSERT INTO prompt_queue(id,session_id,prompt,status,created_by,operation_id,created_at,updated_at) VALUES('queue','session',?,'queued','operator','operation',?,?)`, prompt, now, now)
				case "pruned-terminal":
					state = "succeeded"
				default:
					args, err := json.Marshal(map[string]any{"session_id": "session", "engine": "claude_code", "text": prompt, "account_slot": profile.slot})
					if err != nil {
						t.Fatal(err)
					}
					exec(`INSERT INTO commands(id,client_token,node_id,session_id,action,args_json,status,created_by,created_at,updated_at) VALUES('command','session-op:operation','node','session','session.send',?,'dispatched','operator',?,?)`, string(args), now, now)
				}
				tokenSum := sha256.Sum256([]byte("agent-fleet/session-message-token/v1\x00" + token))
				exec(`INSERT INTO session_message_operations(operation_id,token_hash,operator_id,session_id,operation_kind,request_digest,execution_options_json,receipt_state,command_id,queue_item_id,projection_pending,created_at,updated_at)
					VALUES('operation',?,'operator','session','append_user_turn',?,?,?,?,?,0,?,?)`,
					hex.EncodeToString(tokenSum[:]), profile.digest, profile.options, state, nullString(commandID), nullString(queueID), now, now)
				if err := db.Close(); err != nil {
					t.Fatal(err)
				}

				// Open performs the real 10 -> 11 migration and schema validation.
				st, err := Open(dir)
				if err != nil {
					t.Fatalf("open and migrate schema10 store: %v", err)
				}
				defer st.Close()
				version, err := schemaVersion(ctx, st.reader)
				if err != nil || version != 11 {
					t.Fatalf("upgraded schema=%d err=%v", version, err)
				}
				request := AcceptSessionMessageInput{OperatorID: "operator", SessionID: "session", ClientToken: token, Text: prompt}
				for _, options := range []SessionMessageOptions{{}, {AccountSlot: profile.slot}} {
					request.Options = options
					replay, err := AcceptSessionMessageOperation(ctx, st, request)
					if err != nil || replay.Created || replay.OperationID != "operation" || replay.CommandID != commandID || replay.QueueItemID != queueID || replay.ReceiptState != state {
						t.Fatalf("schema10 receipt failed replay after migration: %+v err=%v", replay, err)
					}
				}
				request.Text = "changed body"
				if _, err := AcceptSessionMessageOperation(ctx, st, request); !errors.Is(err, ErrConflict) {
					t.Fatalf("historical digest lost conflict binding: %v", err)
				}
				var options, digest string
				if err := st.reader.QueryRowContext(ctx, `SELECT execution_options_json,request_digest FROM session_message_operations WHERE operation_id='operation'`).Scan(&options, &digest); err != nil {
					t.Fatal(err)
				}
				if options != profile.options || digest != profile.digest {
					t.Fatalf("migration/replay rewrote historical options or digest: options=%q digest=%q", options, digest)
				}
				var operationCount, commandCount int
				if err := st.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM session_message_operations`).Scan(&operationCount); err != nil {
					t.Fatal(err)
				}
				if err := st.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM commands`).Scan(&commandCount); err != nil {
					t.Fatal(err)
				}
				wantCommands := 0
				if receiptKind == "direct" {
					wantCommands = 1
				}
				if operationCount != 1 || commandCount != wantCommands {
					t.Fatalf("replay repeated an accepted side effect: operations=%d commands=%d", operationCount, commandCount)
				}
				if receiptKind == "queued" {
					item, ok, err := st.PopNextQueuedPrompt(ctx, "session")
					if err != nil || !ok || item.Command == nil {
						t.Fatalf("claim pre-upgrade queue: %+v ok=%v err=%v", item, ok, err)
					}
					var args protocol.SessionSendArgs
					if err := json.Unmarshal(item.Command.Args, &args); err != nil || args.AccountSlot != profile.slot || args.Model != "native-model" || args.Text != prompt {
						t.Fatalf("pre-upgrade queue changed frozen options: %+v err=%v", args, err)
					}
				}
			})
		}
	}
}
