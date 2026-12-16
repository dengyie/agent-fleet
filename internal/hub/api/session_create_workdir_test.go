package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestCreateSessionForwardsSelectedWorkDirToNodeAndKeepsItPrivate(t *testing.T) {
	for _, tc := range []struct {
		name, workDir string
		engine        protocol.Engine
		initialPrompt bool
	}{
		{"posix-start", "/workspace/agent-fleet/subdir", protocol.EngineClaudeCode, true},
		{"windows-start", `C:\Users\alice\agent-fleet\子目录`, protocol.EngineCodex, true},
		{"unc-start", `\\server\share\agent-fleet`, protocol.EngineAGY, true},
		{"posix-idle", "/workspace/agent-fleet/subdir", protocol.EngineClaudeCode, false},
		{"windows-idle", `C:\Users\alice\agent-fleet\子目录`, protocol.EngineCodex, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			env := newTestEnv(t)
			nodeID, wsConn, _, sseEvents := setupAdminAndNodeWS(t, env)

			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			receivedCmds := make(chan protocol.SignedCommand, 2)
			nonceCache := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
			go func() {
				for {
					_, raw, err := wsConn.Read(ctx)
					if err != nil {
						return
					}
					frame, err := protocol.DecodeFrame(raw)
					if err != nil || frame.Type != protocol.FrameCommand {
						continue
					}
					sc, err := protocol.DecodePayload[protocol.SignedCommand](frame)
					if err != nil {
						continue
					}
					if err := protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nonceCache); err != nil {
						continue
					}
					receivedCmds <- sc
				}
			}()

			workDir := tc.workDir
			request := map[string]any{
				"node_id":  nodeID,
				"engine":   tc.engine,
				"project":  "agent-fleet",
				"work_dir": "  " + workDir + "  ",
			}
			if tc.initialPrompt {
				request["prompt"] = "start in selected directory"
			}
			resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", request, nil)
			if resp.StatusCode != http.StatusOK {
				t.Fatalf("create session failed: %d %s", resp.StatusCode, data)
			}
			var createOut struct {
				Session struct {
					ID                  string `json:"id"`
					Project             string `json:"project"`
					FileSearchAvailable bool   `json:"file_search_available"`
				} `json:"session"`
				CommandID string `json:"command_id"`
			}
			if err := json.Unmarshal(data, &createOut); err != nil {
				t.Fatalf("decode create response: %v", err)
			}
			if createOut.Session.Project != "agent-fleet" || !createOut.Session.FileSearchAvailable || strings.Contains(string(data), `"work_dir"`) {
				t.Fatalf("public response must contain project and file capability without work_dir: %s", data)
			}
			updated := waitForSSE(t, sseEvents, "session.updated", createOut.Session.ID)
			if strings.Contains(updated, "workspace") || strings.Contains(updated, "alice") || strings.Contains(updated, "server") {
				t.Fatalf("public session update leaked node directory: %s", updated)
			}
			stored, err := env.app.Store().GetSession(context.Background(), createOut.Session.ID)
			if err != nil {
				t.Fatalf("load created session: %v", err)
			}
			if stored.WorkDir != workDir {
				t.Fatalf("stored work_dir=%q, want %q", stored.WorkDir, workDir)
			}
			action := "session.start"
			if !tc.initialPrompt {
				if createOut.CommandID != "" {
					t.Fatalf("idle creation unexpectedly returned command_id: %s", data)
				}
				resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+stored.ID+"/messages", map[string]any{
					"text": "first later message", "client_token": "selected-directory-first-message",
				}, nil)
				if resp.StatusCode != http.StatusOK {
					t.Fatalf("first later message failed: %d %s", resp.StatusCode, data)
				}
				var receipt struct {
					CommandID string `json:"command_id"`
				}
				if err := json.Unmarshal(data, &receipt); err != nil {
					t.Fatal(err)
				}
				createOut.CommandID = receipt.CommandID
				action = "session.send"
			}
			if createOut.CommandID == "" {
				t.Fatalf("missing command_id: %s", data)
			}

			select {
			case sc := <-receivedCmds:
				if sc.Payload.CommandID != createOut.CommandID || sc.Payload.Action != action {
					t.Fatalf("unexpected command: %+v", sc.Payload)
				}
				var args protocol.SessionStartArgs
				if err := json.Unmarshal(sc.Payload.Args, &args); err != nil {
					t.Fatalf("unmarshal SessionStartArgs: %v", err)
				}
				if args.WorkDir != workDir {
					t.Fatalf("session.start work_dir=%q, want %q", args.WorkDir, workDir)
				}
			case <-time.After(4 * time.Second):
				t.Fatal("timed out waiting for signed session.start command")
			}
		})
	}
}

func TestCreateSessionRejectsInvalidWorkDirWithoutSideEffects(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	for _, tc := range []struct {
		name, workDir string
		worktree      bool
	}{
		{"relative", "private-directory-marker/relative", false},
		{"drive-relative", `C:private-directory-marker`, false},
		{"drive-root-relative", `\private-directory-marker`, false},
		{"nul", "/private-directory-marker/\x00file", false},
		{"newline", "/private-directory-marker/\nfile", false},
		{"tab", "/private-directory-marker/\tfile", false},
		{"too-large", "/private-directory-marker/" + strings.Repeat("x", 4096), false},
		{"worktree-conflict", "/private-directory-marker", true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			resp, body := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
				"node_id": nodeID, "engine": "codex", "project": "agent-fleet", "work_dir": tc.workDir,
				"use_worktree": tc.worktree, "prompt": "must not run",
			}, nil)
			if resp.StatusCode != http.StatusBadRequest || !strings.Contains(string(body), `"error":"invalid_request"`) || strings.Contains(string(body), "private-directory-marker") {
				t.Fatalf("expected private bounded 400: %d %s", resp.StatusCode, body)
			}
		})
	}
	resp, body := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(body), `"sessions":[]`) {
		t.Fatalf("invalid requests created sessions: %d %s", resp.StatusCode, body)
	}
}
