package daemon_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/node/agents"
	nodecfg "github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/daemon"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestDaemonAGYSetGroupRefreshQuotaAndRotationStart(t *testing.T) {
	dir := t.TempDir()
	projDir := filepath.Join(dir, "repo")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		t.Fatal(err)
	}
	slotsDir := filepath.Join(dir, "agy-slots")
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_DAEMON_AGY_HELPER", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsDir)
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "agy-native"))
	t.Setenv("AGF_CLAUDE_HOME", filepath.Join(dir, "claude-home"))
	t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
	t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
	t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))

	// Mark slot 3 logged in.
	cdir3, err := agents.AGYSlotCLIDir(3)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(cdir3, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cdir3, "antigravity-oauth-token"), []byte(`{"id_token_email":"slot3@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}

	nodePub, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatal(err)
	}
	hubPub, hubPriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatal(err)
	}
	keyPath := filepath.Join(dir, "node.key")
	if err := protocol.SavePrivateKey(keyPath, nodePriv); err != nil {
		t.Fatal(err)
	}

	nonces := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
	wsDone := make(chan error, 1)

	mux := http.NewServeMux()
	mux.HandleFunc("/api/v1/node/ws", func(w http.ResponseWriter, r *http.Request) {
		if err := verifyRequestHandshake(r, nodePub, "node-agy-1", nonces); err != nil {
			http.Error(w, err.Error(), http.StatusUnauthorized)
			return
		}
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			wsDone <- err
			return
		}
		defer conn.CloseNow()

		ctx, cancel := context.WithTimeout(r.Context(), 8*time.Second)
		defer cancel()

		// Read FrameHello and initial SessionSync.
		if _, _, err := conn.Read(ctx); err != nil {
			wsDone <- err
			return
		}

		sendCmd := func(id, action string, args any, nonce string) {
			rawArgs, _ := json.Marshal(args)
			signed, _ := protocol.SignCommand(hubPriv, protocol.CommandPayload{
				CommandID: id,
				NodeID:    "node-agy-1",
				SessionID: "sess-agy-rot",
				Action:    action,
				Args:      rawArgs,
				Nonce:     nonce,
				IssuedAt:  time.Now().UTC(),
				ExpiresAt: time.Now().UTC().Add(time.Minute),
			})
			f, _ := protocol.NewFrame(protocol.FrameCommand, "f-"+id, signed)
			b, _ := protocol.EncodeFrame(f)
			if err := conn.Write(ctx, websocket.MessageText, b); err != nil {
				t.Errorf("write %s: %v", action, err)
			}
		}

		// 1. Send agy.set_group for slot 3 -> "prod-team"
		sendCmd("cmd-set-grp", "agy.set_group", protocol.AGYSetGroupArgs{Slot: 3, Group: "prod-team"}, "n-1")

		var gotSetGroupRes, gotSetGroupSync bool
		for !gotSetGroupRes || !gotSetGroupSync {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, _ := protocol.DecodeFrame(msg)
			switch f.Type {
			case protocol.FrameCommandResult:
				res, _ := protocol.DecodePayload[protocol.CommandResult](f)
				if res.CommandID == "cmd-set-grp" {
					if res.Status != "succeeded" {
						t.Errorf("agy.set_group failed: %+v", res)
					}
					var out struct {
						AGYSlots []protocol.AGYSlotSummary `json:"agy_slots"`
					}
					if err := json.Unmarshal(res.Output, &out); err != nil || len(out.AGYSlots) != 11 || out.AGYSlots[3].RotationGroup != "prod-team" {
						t.Errorf("unexpected agy.set_group output: %s (err=%v)", string(res.Output), err)
					} else {
						if out.AGYSlots[0].RotationGroup != "" {
							t.Errorf("expected slot 0 RotationGroup empty, got %q", out.AGYSlots[0].RotationGroup)
						}
						for slot := 1; slot <= 10; slot++ {
							if slot == 3 {
								continue
							}
							if out.AGYSlots[slot].RotationGroup != agents.DefaultAGYRotationGroup {
								t.Errorf("expected untouched slot %d RotationGroup=%q, got %q", slot, agents.DefaultAGYRotationGroup, out.AGYSlots[slot].RotationGroup)
							}
						}
					}
					gotSetGroupRes = true
				}
			case protocol.FrameSessionSync:
				sp, _ := protocol.DecodePayload[protocol.SessionSyncPayload](f)
				if len(sp.AGYSlots) == 11 && sp.AGYSlots[3].RotationGroup == "prod-team" {
					gotSetGroupSync = true
				}
			}
		}

		// 2. Send agy.refresh_quota for slot 3
		sendCmd("cmd-ref-q", "agy.refresh_quota", protocol.AGYRefreshQuotaArgs{Slot: 3}, "n-2")

		var gotQuotaRes, gotQuotaSync bool
		for !gotQuotaRes || !gotQuotaSync {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, _ := protocol.DecodeFrame(msg)
			switch f.Type {
			case protocol.FrameCommandResult:
				res, _ := protocol.DecodePayload[protocol.CommandResult](f)
				if res.CommandID == "cmd-ref-q" {
					if res.Status != "succeeded" {
						t.Errorf("agy.refresh_quota failed: %+v", res)
					}
					var out struct {
						AGYSlots []protocol.AGYSlotSummary `json:"agy_slots"`
					}
					if err := json.Unmarshal(res.Output, &out); err != nil || len(out.AGYSlots) != 11 || out.AGYSlots[3].Quota == nil || out.AGYSlots[3].Quota.Status != "ok" {
						t.Errorf("unexpected agy.refresh_quota output: %s (err=%v)", string(res.Output), err)
					}
					gotQuotaRes = true
				}
			case protocol.FrameSessionSync:
				sp, _ := protocol.DecodePayload[protocol.SessionSyncPayload](f)
				if len(sp.AGYSlots) == 11 && sp.AGYSlots[3].Quota != nil && sp.AGYSlots[3].Quota.Status == "ok" {
					gotQuotaSync = true
				}
			}
		}

		// 3. Send session.start with rotation_group="prod-team" and verify it runs on slot 3.
		sendCmd("cmd-start-rot", "session.start", protocol.SessionStartArgs{
			SessionID:     "sess-agy-rot",
			Engine:        protocol.EngineAGY,
			Project:       "repo",
			RotationGroup: "prod-team",
			Prompt:        "hello rot",
		}, "n-3")

		for {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, _ := protocol.DecodeFrame(msg)
			if f.Type == protocol.FrameCommandResult {
				res, _ := protocol.DecodePayload[protocol.CommandResult](f)
				if res.CommandID == "cmd-start-rot" {
					if res.Status != "succeeded" {
						t.Errorf("session.start with rotation_group failed: %+v", res)
					}
					var out struct {
						NativeID string `json:"native_id"`
					}
					if err := json.Unmarshal(res.Output, &out); err != nil || out.NativeID != "agy-daemon-slot-3" {
						t.Errorf("expected native_id agy-daemon-slot-3, got %s (err=%v)", string(res.Output), err)
					}
					break
				}
			}
		}

		// 4. Send agy.set_group with empty Group ("") to opt-out slot 3 persistently while other isolated slots stay "default".
		sendCmd("cmd-clr-grp", "agy.set_group", protocol.AGYSetGroupArgs{Slot: 3, Group: ""}, "n-4")

		var gotClrGroupRes, gotClrGroupSync bool
		for !gotClrGroupRes || !gotClrGroupSync {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, _ := protocol.DecodeFrame(msg)
			switch f.Type {
			case protocol.FrameCommandResult:
				res, _ := protocol.DecodePayload[protocol.CommandResult](f)
				if res.CommandID == "cmd-clr-grp" {
					if res.Status != "succeeded" {
						t.Errorf("agy.set_group clear failed: %+v", res)
					}
					var out struct {
						AGYSlots []protocol.AGYSlotSummary `json:"agy_slots"`
					}
					if err := json.Unmarshal(res.Output, &out); err != nil || len(out.AGYSlots) != 11 || out.AGYSlots[3].RotationGroup != "" || out.AGYSlots[0].RotationGroup != "" {
						t.Errorf("unexpected agy.set_group clear output: %s (err=%v)", string(res.Output), err)
					} else {
						for slot := 1; slot <= 10; slot++ {
							if slot == 3 {
								continue
							}
							if out.AGYSlots[slot].RotationGroup != agents.DefaultAGYRotationGroup {
								t.Errorf("expected slot %d RotationGroup=%q after clearing slot 3, got %q", slot, agents.DefaultAGYRotationGroup, out.AGYSlots[slot].RotationGroup)
							}
						}
					}
					gotClrGroupRes = true
				}
			case protocol.FrameSessionSync:
				sp, _ := protocol.DecodePayload[protocol.SessionSyncPayload](f)
				if len(sp.AGYSlots) == 11 && sp.AGYSlots[3].RotationGroup == "" && sp.AGYSlots[1].RotationGroup == agents.DefaultAGYRotationGroup {
					gotClrGroupSync = true
				}
			}
		}

		wsDone <- nil
	})

	srv := httptest.NewServer(mux)
	defer srv.Close()

	cfg := &nodecfg.NodeConfig{
		HubURL:         srv.URL,
		NodeID:         "node-agy-1",
		NodeName:       "agy-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		Projects:       []nodecfg.ProjectConfig{{Name: "repo", Path: projDir}},
		ProxyMode:      nodecfg.ProxyModeDirect,
	}
	d, err := daemon.New(cfg, "0.2.0-test")
	if err != nil {
		t.Fatal(err)
	}

	runCtx, cancelRun := context.WithCancel(context.Background())
	runErrCh := make(chan error, 1)
	go func() {
		runErrCh <- d.Run(runCtx)
	}()

	select {
	case err := <-wsDone:
		if err != nil {
			t.Fatalf("ws test failed: %v", err)
		}
	case <-time.After(8 * time.Second):
		t.Fatal("timed out waiting for agy daemon ws tests")
	}

	cancelRun()
	if err := <-runErrCh; err != nil {
		t.Fatalf("daemon.Run error: %v", err)
	}
	reloaded := agents.LoadRotationGroups()
	if reloaded[3] != "" {
		t.Fatalf("expected slot 3 to remain opted-out (\"\") after reload, got %q", reloaded[3])
	}
	if reloaded[1] != agents.DefaultAGYRotationGroup {
		t.Fatalf("expected slot 1 to remain %q after reload, got %q", agents.DefaultAGYRotationGroup, reloaded[1])
	}
}
