package agents

import (
	"context"
	"errors"
	"io"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

type steerLifecycleAdapter struct {
	Adapter
	start func(RunOptions) (RunResult, error)
}

func (a steerLifecycleAdapter) StartOrSend(_ context.Context, opts RunOptions, _ EventEmitter) (RunResult, error) {
	return a.start(opts)
}

type steerLifecycleWriter func([]byte) (int, error)

func (w steerLifecycleWriter) Write(p []byte) (int, error) { return w(p) }

// A child can finish immediately after consuming stdin while the accepted
// steering event is still being sent. Final Turn publication must drain it.
func TestActiveSteerPublicationPrecedesTurnCompletion(t *testing.T) {
	for _, runErr := range []error{nil, errors.New("fixture adapter failed")} {
		name := "success"
		if runErr != nil {
			name = "failure"
		}
		t.Run(name, func(t *testing.T) {
			mgr := NewManager(&config.NodeConfig{
				Projects: []config.ProjectConfig{{Name: "proj", Path: t.TempDir()}},
			})
			ready := make(chan struct{})
			finishAdapter := make(chan struct{})
			adapterReturned := make(chan struct{})
			eventEntered := make(chan struct{})
			releaseEvent := make(chan struct{})
			eventPublished := make(chan struct{})
			turnPublished := make(chan protocol.TurnDiffPayload, 1)
			runDone := make(chan error, 1)
			steerDone := make(chan error, 1)
			var writes atomic.Int32
			var finishOnce, releaseOnce sync.Once
			t.Cleanup(func() {
				finishOnce.Do(func() { close(finishAdapter) })
				releaseOnce.Do(func() { close(releaseEvent) })
				select {
				case err := <-runDone:
					if !errors.Is(err, runErr) {
						t.Errorf("RunTurn error = %v, want %v", err, runErr)
					}
				case <-time.After(3 * time.Second):
					t.Error("RunTurn did not settle after event release")
				}
				select {
				case err := <-steerDone:
					if err != nil {
						t.Errorf("accepted steer failed: %v", err)
					}
				case <-time.After(3 * time.Second):
					t.Error("accepted steer did not settle after event release")
				}
			})
			mgr.adapters[protocol.EngineClaudeCode] = steerLifecycleAdapter{start: func(opts RunOptions) (RunResult, error) {
				opts.onLiveStdin(steerLifecycleWriter(func(p []byte) (int, error) {
					writes.Add(1)
					return len(p), nil
				}))
				close(ready)
				<-finishAdapter
				close(adapterReturned)
				return RunResult{}, runErr
			}}
			go func() {
				_, err := mgr.RunTurn(context.Background(), RunOptions{
					SessionID: "steer-lifetime", Engine: protocol.EngineClaudeCode, Project: "proj",
				}, func(ev protocol.TranscriptEvent) {
					if ev.Kind == "user_steer" {
						close(eventEntered)
						<-releaseEvent
						close(eventPublished)
					}
				}, func(turn protocol.TurnDiffPayload) { turnPublished <- turn })
				runDone <- err
			}()
			select {
			case <-ready:
			case <-time.After(3 * time.Second):
				t.Fatal("adapter did not start")
			}
			go func() {
				res, err := mgr.SteerSession(context.Background(), protocol.SessionSteerArgs{SessionID: "steer-lifetime", Text: "continue"})
				if err == nil && (!res.Delivered || res.Mode != "live_stdin") {
					err = errors.New("steer was not delivered")
				}
				steerDone <- err
			}()
			select {
			case <-eventEntered:
			case <-time.After(3 * time.Second):
				t.Fatal("steer event did not enter emitter")
			}
			finishOnce.Do(func() { close(finishAdapter) })
			<-adapterReturned
			deadline := time.After(3 * time.Second)
			for {
				select {
				case <-turnPublished:
					t.Fatal("final Turn was published before accepted steering event completed")
				case <-deadline:
					t.Fatal("turn did not close steering admission")
				default:
				}
				mgr.mu.Lock()
				handle := mgr.activeTurns["steer-lifetime"]
				mgr.mu.Unlock()
				closing := handle == nil
				if handle != nil {
					handle.mu.Lock()
					closing = handle.closing
					handle.mu.Unlock()
				}
				if closing {
					break
				}
				time.Sleep(time.Millisecond)
			}
			late, err := mgr.SteerSession(context.Background(), protocol.SessionSteerArgs{SessionID: "steer-lifetime", Text: "too late"})
			if err != nil || late.Delivered || late.Mode != "not_running" || writes.Load() != 1 {
				t.Fatalf("closing turn admitted a new steer: %+v, err=%v, writes=%d", late, err, writes.Load())
			}
			select {
			case <-turnPublished:
				t.Fatal("Turn publication did not wait for steering event")
			case <-runDone:
				t.Fatal("RunTurn completed before steering event")
			case <-time.After(20 * time.Millisecond):
			}
			releaseOnce.Do(func() { close(releaseEvent) })
			select {
			case turn := <-turnPublished:
				select {
				case <-eventPublished:
				default:
					t.Fatal("steer publication was not complete at final Turn")
				}
				wantStatus := "succeeded"
				if runErr != nil {
					wantStatus = "failed"
				}
				if turn.Status != wantStatus {
					t.Fatalf("turn status = %q, want %q", turn.Status, wantStatus)
				}
			case <-time.After(3 * time.Second):
				t.Fatal("final Turn was not published after event release")
			}
		})
	}
}

func TestActiveSteerFallbackReleasesLifetimeReference(t *testing.T) {
	for _, tc := range []struct {
		name  string
		stdin io.Writer
		mode  string
	}{
		{name: "no stdin"},
		{name: "explicit fallback", stdin: steerLifecycleWriter(func(p []byte) (int, error) { return len(p), nil }), mode: "queue_fallback"},
		{name: "closed stdin", stdin: steerLifecycleWriter(func([]byte) (int, error) { return 0, io.ErrClosedPipe })},
	} {
		t.Run(tc.name, func(t *testing.T) {
			mgr := NewManager(nil)
			handle := &activeTurnHandle{stdin: tc.stdin, emit: func(protocol.TranscriptEvent) { t.Error("fallback emitted a delivered event") }}
			mgr.activeTurns["fallback"] = handle
			res, err := mgr.SteerSession(context.Background(), protocol.SessionSteerArgs{SessionID: "fallback", Text: "continue", Mode: tc.mode})
			if err != nil || res.Delivered || res.Mode != "queue_fallback" {
				t.Fatalf("unexpected fallback: %+v, err=%v", res, err)
			}
			drained := make(chan struct{})
			go func() { handle.steerWG.Wait(); close(drained) }()
			select {
			case <-drained:
			case <-time.After(time.Second):
				t.Fatal("fallback retained a steering reference")
			}
		})
	}
}
