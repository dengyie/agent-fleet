package daemon_test

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	nodecfg "github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/daemon"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestCollectTelemetryIncludesProjectRoots(t *testing.T) {
	base := t.TempDir()
	projA := filepath.Join(base, "repo-a")
	projB := filepath.Join(base, "nested", "..", "repo-b")
	if err := os.MkdirAll(projA, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(base, "repo-b"), 0o755); err != nil {
		t.Fatal(err)
	}

	cfg := &nodecfg.NodeConfig{
		HubURL:   "https://hub.example.com",
		NodeID:   "node-roots-1",
		NodeName: "roots-box",
		Projects: []nodecfg.ProjectConfig{
			{Name: "alpha", Path: projA},
			{Name: "beta", Path: projB},
		},
	}

	tel := daemon.CollectTelemetry(context.Background(), cfg, "0.4.0-test", time.Now().Add(-2*time.Second))
	if len(tel.Projects) != 2 || tel.Projects[0] != "alpha" || tel.Projects[1] != "beta" {
		t.Fatalf("unexpected tel.Projects = %+v", tel.Projects)
	}
	wantB, err := filepath.Abs(filepath.Join(base, "repo-b"))
	if err != nil {
		t.Fatal(err)
	}
	if len(tel.ProjectRoots) != 2 {
		t.Fatalf("expected 2 ProjectRoots, got %+v", tel.ProjectRoots)
	}
	if tel.ProjectRoots[0].Name != "alpha" || tel.ProjectRoots[0].Path != projA {
		t.Fatalf("unexpected ProjectRoots[0] = %+v, want alpha => %q", tel.ProjectRoots[0], projA)
	}
	if tel.ProjectRoots[1].Name != "beta" || tel.ProjectRoots[1].Path != wantB {
		t.Fatalf("unexpected ProjectRoots[1] = %+v, want beta => %q", tel.ProjectRoots[1], wantB)
	}
}

func TestDaemonUpdateProjectsPersistsAndUpdatesLiveState(t *testing.T) {
	dir := t.TempDir()
	proj1 := filepath.Join(dir, "repo-one")
	proj2 := filepath.Join(dir, "repo-two")
	sshDir := filepath.Join(dir, "user", ".ssh")
	notADir := filepath.Join(dir, "plain.txt")
	for _, d := range []string{
		filepath.Join(proj1, "sub1"),
		filepath.Join(proj2, "sub2"),
		sshDir,
	} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(notADir, []byte("hello"), 0o600); err != nil {
		t.Fatal(err)
	}

	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "claude")
	t.Setenv("AGF_CLAUDE_HOME", filepath.Join(dir, "claude-home"))
	t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
	t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
	t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))
	t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(dir, "agy-slots"))
	t.Setenv("AGF_AGY_DEFAULT_HOME", filepath.Join(dir, "agy-default"))
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "agy-native"))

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

	cfgPath := filepath.Join(dir, "node.yaml")
	initialCfg := &nodecfg.NodeConfig{
		HubURL:         "https://hub.invalid",
		NodeID:         "node-w64",
		NodeName:       "w64-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		Projects:       []nodecfg.ProjectConfig{{Name: "one", Path: proj1}},
		ProxyMode:      nodecfg.ProxyModeDirect,
	}

	nonces := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
	wsDone := make(chan error, 1)

	mux := http.NewServeMux()
	mux.HandleFunc("/api/v1/node/ws", func(w http.ResponseWriter, r *http.Request) {
		if err := verifyRequestHandshake(r, nodePub, "node-w64", nonces); err != nil {
			http.Error(w, err.Error(), http.StatusUnauthorized)
			return
		}
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			wsDone <- err
			return
		}
		defer conn.CloseNow()

		ctx, cancel := context.WithTimeout(r.Context(), 12*time.Second)
		defer cancel()

		// 1. Verify initial FrameHello includes ProjectRoots for "one".
		_, rawHello, err := conn.Read(ctx)
		if err != nil {
			wsDone <- err
			return
		}
		helloFrame, err := protocol.DecodeFrame(rawHello)
		if err != nil || helloFrame.Type != protocol.FrameHello {
			wsDone <- errors.New("expected initial FrameHello")
			return
		}
		helloPayload, err := protocol.DecodePayload[protocol.HelloPayload](helloFrame)
		if err != nil {
			wsDone <- err
			return
		}
		if len(helloPayload.Telemetry.ProjectRoots) != 1 || helloPayload.Telemetry.ProjectRoots[0].Name != "one" {
			t.Errorf("unexpected initial hello ProjectRoots: %+v", helloPayload.Telemetry.ProjectRoots)
		}

		sendUpdateCmd := func(id string, args protocol.NodeProjectsUpdateArgs, nonce string) (protocol.CommandResult, *daemon.HeartbeatPayload) {
			rawArgs, _ := json.Marshal(args)
			signed, _ := protocol.SignCommand(hubPriv, protocol.CommandPayload{
				CommandID: id,
				NodeID:    "node-w64",
				Action:    "node.update_projects",
				Args:      rawArgs,
				Nonce:     nonce,
				IssuedAt:  time.Now().UTC(),
				ExpiresAt: time.Now().UTC().Add(time.Minute),
			})
			f, _ := protocol.NewFrame(protocol.FrameCommand, "f-"+id, signed)
			b, _ := protocol.EncodeFrame(f)
			if werr := conn.Write(ctx, websocket.MessageText, b); werr != nil {
				t.Fatalf("write cmd %s: %v", id, werr)
			}

			var result *protocol.CommandResult
			var hb *daemon.HeartbeatPayload
			for result == nil {
				_, msg, rerr := conn.Read(ctx)
				if rerr != nil {
					t.Fatalf("read response for %s: %v", id, rerr)
				}
				rf, _ := protocol.DecodeFrame(msg)
				switch rf.Type {
				case protocol.FrameHeartbeat:
					decodedHB, derr := protocol.DecodePayload[daemon.HeartbeatPayload](rf)
					if derr == nil {
						hb = &decodedHB
					}
				case protocol.FrameCommandResult:
					res, derr := protocol.DecodePayload[protocol.CommandResult](rf)
					if derr == nil && res.CommandID == id {
						result = &res
					}
				}
			}
			return *result, hb
		}

		sendRPC := func(id, method string, params any) protocol.RPCResponse {
			rawParams, _ := json.Marshal(params)
			f, _ := protocol.NewFrame(protocol.FrameRPCRequest, id, protocol.RPCRequest{
				Method: method,
				Params: rawParams,
			})
			b, _ := protocol.EncodeFrame(f)
			if werr := conn.Write(ctx, websocket.MessageText, b); werr != nil {
				t.Fatalf("write rpc %s: %v", method, werr)
			}
			for {
				_, msg, rerr := conn.Read(ctx)
				if rerr != nil {
					t.Fatalf("read rpc %s: %v", method, rerr)
				}
				rf, _ := protocol.DecodeFrame(msg)
				if rf.Type == protocol.FrameRPCResponse && rf.ID == id {
					resp, _ := protocol.DecodePayload[protocol.RPCResponse](rf)
					return resp
				}
			}
		}

		// 2. Reject non-existent, sensitive, non-dir, and invalid-name projects without mutating node.yaml.
		badInputs := []protocol.NodeProjectsUpdateArgs{
			{Projects: []protocol.ProjectRoot{{Name: "missing", Path: filepath.Join(dir, "does-not-exist")}}},
			{Projects: []protocol.ProjectRoot{{Name: "secret", Path: sshDir}}},
			{Projects: []protocol.ProjectRoot{{Name: "file", Path: notADir}}},
			{Projects: []protocol.ProjectRoot{{Name: "../bad", Path: proj2}}},
			{Projects: []protocol.ProjectRoot{{Name: "dup", Path: proj1}, {Name: "dup", Path: proj2}}},
		}
		for i, bad := range badInputs {
			res, _ := sendUpdateCmd("cmd-bad-"+string(rune('0'+i)), bad, "nonce-bad-"+string(rune('0'+i)))
			if res.Status != "failed" {
				t.Fatalf("bad case %d: expected failed status, got %+v", i, res)
			}
			diskCfg, lerr := nodecfg.Load(cfgPath)
			if lerr != nil {
				t.Fatalf("Load after rejected update: %v", lerr)
			}
			diskProjs := diskCfg.GetProjects()
			if len(diskProjs) != 1 || diskProjs[0].Name != "one" || diskProjs[0].Path != proj1 {
				t.Fatalf("bad case %d mutated node.yaml: %+v", i, diskProjs)
			}
		}

		// 3. Valid update -> succeeds, pushes immediate heartbeat, persists node.yaml, updates fs.list_dir.
		okRes, hb := sendUpdateCmd("cmd-ok-1", protocol.NodeProjectsUpdateArgs{
			Projects: []protocol.ProjectRoot{
				{Name: "two", Path: proj2},
			},
		}, "nonce-ok-1")
		if okRes.Status != "succeeded" {
			t.Fatalf("expected valid node.update_projects to succeed, got %+v", okRes)
		}
		var out struct {
			Projects     []string               `json:"projects"`
			ProjectRoots []protocol.ProjectRoot `json:"project_roots"`
		}
		if err := json.Unmarshal(okRes.Output, &out); err != nil {
			t.Fatalf("unmarshal update output: %v", err)
		}
		if len(out.Projects) != 1 || out.Projects[0] != "two" {
			t.Fatalf("unexpected output projects: %+v", out.Projects)
		}
		if len(out.ProjectRoots) != 1 || out.ProjectRoots[0].Name != "two" || out.ProjectRoots[0].Path != proj2 {
			t.Fatalf("unexpected output project_roots: %+v", out.ProjectRoots)
		}
		if hb == nil {
			t.Fatal("expected immediate FrameHeartbeat after node.update_projects")
		}
		if len(hb.Telemetry.Projects) != 1 || hb.Telemetry.Projects[0] != "two" ||
			len(hb.Telemetry.ProjectRoots) != 1 || hb.Telemetry.ProjectRoots[0].Path != proj2 {
			t.Fatalf("unexpected heartbeat telemetry after update: %+v", hb.Telemetry)
		}

		// Verify node.yaml on disk was updated.
		diskCfg, err := nodecfg.Load(cfgPath)
		if err != nil {
			t.Fatalf("Load node.yaml after update: %v", err)
		}
		diskProjs := diskCfg.GetProjects()
		if len(diskProjs) != 1 || diskProjs[0].Name != "two" || diskProjs[0].Path != proj2 {
			t.Fatalf("unexpected persisted projects in node.yaml: %+v", diskProjs)
		}

		// Verify fs.list_dir now sees repo-two (and rejects old repo-one).
		listResp := sendRPC("rpc-list-two", "fs.list_dir", protocol.FSListDirRequest{})
		if !listResp.OK {
			t.Fatalf("fs.list_dir after update failed: %s", listResp.Error)
		}
		var dirOut protocol.FSListDirResponse
		if err := json.Unmarshal(listResp.Result, &dirOut); err != nil {
			t.Fatal(err)
		}
		if dirOut.Path != proj2 || len(dirOut.Entries) != 1 || dirOut.Entries[0].Name != "sub2" {
			t.Fatalf("expected fs.list_dir to switch to proj2, got %+v", dirOut)
		}
		oldListResp := sendRPC("rpc-list-old", "fs.list_dir", protocol.FSListDirRequest{Path: proj1})
		if oldListResp.OK || !strings.Contains(oldListResp.Error, "allowlist") {
			t.Fatalf("expected old project path to be rejected after allowlist update, got %+v", oldListResp)
		}

		// Verify live Manager.resolveRunWorkDir uses the shared NodeConfig pointer immediately.
		sendAgentCmd := func(id, sessionID, project, nonce string) protocol.CommandResult {
			rawArgs, _ := json.Marshal(protocol.SessionStartArgs{
				SessionID: sessionID,
				Engine:    protocol.EngineClaudeCode,
				Project:   project,
				Prompt:    "hello",
			})
			signed, _ := protocol.SignCommand(hubPriv, protocol.CommandPayload{
				CommandID: id,
				NodeID:    "node-w64",
				SessionID: sessionID,
				Action:    "session.start",
				Args:      rawArgs,
				Nonce:     nonce,
				IssuedAt:  time.Now().UTC(),
				ExpiresAt: time.Now().UTC().Add(time.Minute),
			})
			f, _ := protocol.NewFrame(protocol.FrameCommand, "f-"+id, signed)
			b, _ := protocol.EncodeFrame(f)
			if werr := conn.Write(ctx, websocket.MessageText, b); werr != nil {
				t.Fatalf("write session.start %s: %v", id, werr)
			}
			for {
				_, msg, rerr := conn.Read(ctx)
				if rerr != nil {
					t.Fatalf("read session.start %s: %v", id, rerr)
				}
				rf, _ := protocol.DecodeFrame(msg)
				if rf.Type == protocol.FrameCommandResult {
					res, derr := protocol.DecodePayload[protocol.CommandResult](rf)
					if derr == nil && res.CommandID == id {
						return res
					}
				}
			}
		}

		oldSessRes := sendAgentCmd("cmd-sess-old", "sess-w64-old", "one", "nonce-sess-old")
		if oldSessRes.Status != "failed" || oldSessRes.ErrorCode != "project_not_allowed" {
			t.Fatalf("expected session.start for removed project 'one' to fail with project_not_allowed, got %+v", oldSessRes)
		}
		newSessRes := sendAgentCmd("cmd-sess-new", "sess-w64-new", "two", "nonce-sess-new")
		if newSessRes.Status != "succeeded" {
			t.Fatalf("expected session.start for added project 'two' to succeed, got %+v", newSessRes)
		}
		var sessOut struct {
			WorkDir string `json:"work_dir"`
		}
		if err := json.Unmarshal(newSessRes.Output, &sessOut); err != nil {
			t.Fatalf("unmarshal session.start output: %v", err)
		}
		if sessOut.WorkDir != proj2 {
			t.Fatalf("expected session.start work_dir=%q, got %q", proj2, sessOut.WorkDir)
		}

		wsDone <- nil
	})

	srv := httptest.NewServer(mux)
	defer srv.Close()

	initialCfg.HubURL = srv.URL
	if err := nodecfg.Save(cfgPath, initialCfg); err != nil {
		t.Fatal(err)
	}

	d, err := daemon.New(initialCfg, "0.4.0-test")
	if err != nil {
		t.Fatal(err)
	}
	d.SetConfigPath(cfgPath)

	runCtx, cancelRun := context.WithCancel(context.Background())
	runErrCh := make(chan error, 1)
	go func() {
		runErrCh <- d.Run(runCtx)
	}()

	select {
	case err := <-wsDone:
		if err != nil {
			t.Fatalf("ws wave64 test failed: %v", err)
		}
	case <-time.After(12 * time.Second):
		t.Fatal("timed out waiting for wave64 daemon ws test")
	}

	cancelRun()
	if err := <-runErrCh; err != nil {
		t.Fatalf("daemon.Run error: %v", err)
	}

	// Verify shared config pointer & ResolveProject on fresh load as well as Manager/Daemon updates.
	loaded, err := nodecfg.Load(cfgPath)
	if err != nil {
		t.Fatal(err)
	}
	resolved, err := loaded.ResolveProject("two")
	if err != nil || resolved != proj2 {
		t.Fatalf("ResolveProject(two) = (%q, %v), want (%q, nil)", resolved, err, proj2)
	}
	if _, err := loaded.ResolveProject("one"); !errors.Is(err, nodecfg.ErrProjectNotAllowed) {
		t.Fatalf("expected ResolveProject(one) to fail with ErrProjectNotAllowed, got %v", err)
	}
}

func TestDaemonUpdateProjectsRollsBackOnSaveFailure(t *testing.T) {
	dir := t.TempDir()
	proj1 := filepath.Join(dir, "repo-one")
	proj2 := filepath.Join(dir, "repo-two")
	for _, d := range []string{proj1, proj2} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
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
		if err := verifyRequestHandshake(r, nodePub, "node-w64-rb", nonces); err != nil {
			http.Error(w, err.Error(), http.StatusUnauthorized)
			return
		}
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			wsDone <- err
			return
		}
		defer conn.CloseNow()

		ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
		defer cancel()

		// Read FrameHello.
		if _, _, err := conn.Read(ctx); err != nil {
			wsDone <- err
			return
		}

		rawArgs, _ := json.Marshal(protocol.NodeProjectsUpdateArgs{
			Projects: []protocol.ProjectRoot{{Name: "two", Path: proj2}},
		})
		signed, _ := protocol.SignCommand(hubPriv, protocol.CommandPayload{
			CommandID: "cmd-save-fail",
			NodeID:    "node-w64-rb",
			Action:    "node.update_projects",
			Args:      rawArgs,
			Nonce:     "nonce-save-fail",
			IssuedAt:  time.Now().UTC(),
			ExpiresAt: time.Now().UTC().Add(time.Minute),
		})
		f, _ := protocol.NewFrame(protocol.FrameCommand, "f-save-fail", signed)
		b, _ := protocol.EncodeFrame(f)
		if werr := conn.Write(ctx, websocket.MessageText, b); werr != nil {
			wsDone <- werr
			return
		}

		for {
			_, msg, rerr := conn.Read(ctx)
			if rerr != nil {
				wsDone <- rerr
				return
			}
			rf, _ := protocol.DecodeFrame(msg)
			if rf.Type == protocol.FrameCommandResult {
				res, derr := protocol.DecodePayload[protocol.CommandResult](rf)
				if derr == nil && res.CommandID == "cmd-save-fail" {
					if res.Status != "failed" || res.ErrorCode != "config_save_failed" {
						t.Errorf("expected config_save_failed, got %+v", res)
					}
					break
				}
			}
		}

		// Verify in-memory allowlist rolled back to "one".
		rpcFrame, _ := protocol.NewFrame(protocol.FrameRPCRequest, "rpc-rb-list", protocol.RPCRequest{
			Method: "fs.list_dir",
			Params: json.RawMessage(`{}`),
		})
		rpcBytes, _ := protocol.EncodeFrame(rpcFrame)
		if werr := conn.Write(ctx, websocket.MessageText, rpcBytes); werr != nil {
			wsDone <- werr
			return
		}
		for {
			_, msg, rerr := conn.Read(ctx)
			if rerr != nil {
				wsDone <- rerr
				return
			}
			rf, _ := protocol.DecodeFrame(msg)
			if rf.Type == protocol.FrameRPCResponse && rf.ID == "rpc-rb-list" {
				resp, _ := protocol.DecodePayload[protocol.RPCResponse](rf)
				if !resp.OK {
					t.Errorf("expected fs.list_dir after rollback to succeed, got %s", resp.Error)
				}
				var dirOut protocol.FSListDirResponse
				if uerr := json.Unmarshal(resp.Result, &dirOut); uerr != nil || dirOut.Path != proj1 {
					t.Errorf("expected rollback to keep proj1=%q, got %+v (err=%v)", proj1, dirOut, uerr)
				}
				break
			}
		}
		wsDone <- nil
	})

	srv := httptest.NewServer(mux)
	defer srv.Close()

	cfg := &nodecfg.NodeConfig{
		HubURL:         srv.URL,
		NodeID:         "node-w64-rb",
		NodeName:       "w64-rb-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		Projects:       []nodecfg.ProjectConfig{{Name: "one", Path: proj1}},
		ProxyMode:      nodecfg.ProxyModeDirect,
	}
	d, err := daemon.New(cfg, "0.4.0-test")
	if err != nil {
		t.Fatal(err)
	}
	// Point configPath at an existing directory so os.Rename fails deterministically cross-platform.
	badConfigDir := filepath.Join(dir, "existing-dir-target")
	if err := os.MkdirAll(badConfigDir, 0o755); err != nil {
		t.Fatal(err)
	}
	d.SetConfigPath(badConfigDir)

	runCtx, cancelRun := context.WithCancel(context.Background())
	runErrCh := make(chan error, 1)
	go func() {
		runErrCh <- d.Run(runCtx)
	}()

	select {
	case err := <-wsDone:
		if err != nil {
			t.Fatalf("ws rollback test failed: %v", err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("timed out waiting for rollback test")
	}

	cancelRun()
	if err := <-runErrCh; err != nil {
		t.Fatalf("daemon.Run error: %v", err)
	}
}
